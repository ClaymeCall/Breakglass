"""Permanent grant history: an append-only JSON-lines file, one line per finished request.

Why a text file and not a database: see docs/design-notes.md (measured: a page of results costs a few milliseconds up to tens of
thousands of rows, and a text log is an obvious audit record that `grep`, `tail` and a plain backup understand).

Rules:
  * a line is written once a request reaches a FINAL status (every status except 'delivered', which means "granted and
    still running"); `O_APPEND` + `fsync`, mode 600
  * a garbled or torn line is skipped and counted, never fatal; a new line is never glued to a torn one
  * the same request id may appear more than once; the LAST line wins
  * the reader caches the parsed file and re-reads it only when it changed (inode, size, mtime)
"""
import json
import os
import re
import threading
from urllib.parse import parse_qsl

FINAL_STATUSES = ('completed', 'ended', 'revoked', 'superseded', 'denied', 'cancelled', 'expired', 'failed')
GRANTED = ('completed', 'ended', 'revoked', 'superseded')          # a certificate was issued and delivered
NOT_GRANTED = ('denied', 'cancelled', 'expired', 'failed')
GROUPS = {'granted': GRANTED, 'notgranted': NOT_GRANTED}
FIELDS = ('id', 'status', 'by', 'minutes', 'reason', 'cert_id', 'created', 'at')
ID = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$')
PAGE_SIZES = (5, 50)
MAX_QUERY = 100
MAX_EPOCH = 4102444800                                              # 2100-01-01


def clean(row):
    """The persisted shape of a history row, or None if it is not one."""
    if not isinstance(row, dict) or not isinstance(row.get('id'), str) or not ID.match(row['id']):
        return None
    if not isinstance(row.get('status'), str) or not isinstance(row.get('at'), int) or isinstance(row.get('at'), bool):
        return None
    out = {k: row[k] for k in FIELDS if k in row and row[k] is not None}
    if not isinstance(out.get('reason', ''), str):
        out['reason'] = str(out['reason'])
    for k in ('minutes', 'created'):
        if k in out and (not isinstance(out[k], int) or isinstance(out[k], bool)):
            del out[k]
    for k in ('by', 'cert_id'):
        if k in out and not isinstance(out[k], str):
            del out[k]
    return out


def parse_query(qs):
    """Query string -> keyword arguments of History.query. Raises ValueError with a message for the client."""
    allowed = {'status', 'q', 'from', 'to', 'page', 'per'}
    got = {}
    for k, v in parse_qsl(qs, keep_blank_values=True, max_num_fields=12):
        if k not in allowed:
            raise ValueError('unknown parameter %r' % k[:20])
        if k in got:
            raise ValueError('parameter %r given twice' % k)
        got[k] = v

    def num(name, lo, hi, default=None):
        if name not in got or got[name] == '':
            return default
        if not re.fullmatch(r'\d{1,12}', got[name]) or not lo <= int(got[name]) <= hi:
            raise ValueError('%s must be a whole number %d..%d' % (name, lo, hi))
        return int(got[name])

    status = got.get('status') or None
    if status and status not in FINAL_STATUSES and status not in GROUPS:
        raise ValueError('status must be one of: ' + ', '.join(sorted(GROUPS) + list(FINAL_STATUSES)))
    q = got.get('q', '').strip() or None
    if q and (len(q) > MAX_QUERY or not q.isprintable()):
        raise ValueError('q must be at most %d printable characters' % MAX_QUERY)
    since, until = num('from', 0, MAX_EPOCH), num('to', 0, MAX_EPOCH)
    if since is not None and until is not None and since > until:
        raise ValueError('from must not be after to')
    return {'status': status, 'q': q, 'since': since, 'until': until,
            'page': num('page', 1, 1_000_000, 1), 'per': num('per', PAGE_SIZES[0], PAGE_SIZES[1], 20)}


class History:
    def __init__(self, path, log=print):
        self.path, self.log = path, log
        self.lock = threading.Lock()
        self._key = None
        self._rows, self._bad = [], 0

    # ------------------------------------------------------------ write
    def append(self, row):
        """Append one finished request. Returns True when written; False (and a log line) if it cannot be."""
        row = clean(row)
        if row is None:
            self.log('HISTORY refused a malformed row')
            return False
        line = (json.dumps(row, separators=(',', ':')) + '\n').encode()
        with self.lock:
            try:
                os.makedirs(os.path.dirname(self.path), exist_ok=True)
                fd = os.open(self.path, os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
                try:
                    size = os.fstat(fd).st_size
                    if size and os.pread(fd, 1, size - 1) != b'\n':       # a torn last line: start a fresh one
                        line = b'\n' + line
                    os.write(fd, line)
                    os.fsync(fd)
                finally:
                    os.close(fd)
            except OSError as e:
                self.log('HISTORY WRITE FAILED (%s): %s' % (row['id'], e.strerror))
                return False
        return True

    def backfill(self, rows, exclude_ids=()):
        """Write rows that are final but not in the record yet (idempotent). Returns how many were written."""
        known = {r['id'] for r in self._load()[0]}
        n = 0
        for r in rows:
            r = clean(r)
            if r and r['id'] not in known and r['id'] not in exclude_ids and r['status'] != 'delivered':
                n += self.append(r)
        # a legacy 'delivered' row of a grant that is not the live one has finished long ago
        for r in rows:
            r = clean(r)
            if r and r['status'] == 'delivered' and r['id'] not in known and r['id'] not in exclude_ids:
                n += self.append(dict(r, status='completed'))
        return n

    # ------------------------------------------------------------ read
    def _load(self):
        """(rows newest first, number of bad lines); re-read only when the file changed."""
        try:
            st = os.stat(self.path)
        except OSError:
            return [], 0
        key = (st.st_ino, st.st_size, st.st_mtime_ns)
        with self.lock:
            if key == self._key:
                return self._rows, self._bad
            rows, bad = {}, 0
            try:
                with open(self.path, 'rb') as f:
                    for raw in f:
                        raw = raw.strip()
                        if not raw:
                            continue
                        try:
                            r = clean(json.loads(raw))
                        except (ValueError, UnicodeDecodeError, RecursionError):
                            r = None
                        if r is None:
                            bad += 1
                        else:
                            rows[r['id']] = r                          # the last line of an id wins
            except OSError:
                return [], 0
            self._rows = sorted(rows.values(), key=lambda r: (r['at'], r['id']), reverse=True)
            self._bad, self._key = bad, key
            return self._rows, self._bad

    def query(self, status=None, q=None, since=None, until=None, page=1, per=20):
        rows, bad = self._load()
        wanted = set(GROUPS.get(status, (status,))) if status else None
        needle = q.lower() if q else None
        sel = [r for r in rows
               if (wanted is None or r['status'] in wanted)
               and (needle is None or needle in r.get('reason', '').lower())
               and (since is None or r['at'] >= since) and (until is None or r['at'] <= until)]
        pages = max(1, -(-len(sel) // per))
        page = min(max(1, page), pages)
        return {'rows': sel[(page - 1) * per: page * per], 'total': len(sel), 'page': page, 'pages': pages, 'per': per,
                'bad_lines': bad, 'all': len(rows)}

    def snapshot(self):
        """(open file object, size) for a download: exactly the bytes present now, even if a line is appended meanwhile."""
        try:
            f = open(self.path, 'rb')
        except OSError:
            return None, 0
        return f, os.fstat(f.fileno()).st_size
