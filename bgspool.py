"""Spool framework: carry out a FIXED set of actions requested by an untrusted agent through a directory.

  agent writes   <queue_dir>/<id>.json        (the only thing it can do)
  this program   validates and acts, as root on the host
  agent reads    <results_dir>/<id>.json      (mounted read-only for the agent)

Request files are untrusted input: opened with O_NOFOLLOW relative to the queue directory fd, regular files only,
size-capped, parsed as JSON only, unknown keys rejected, the id must equal the file name, one result per id (never
overwritten), a rate limit applies. Actions are registered by the caller as Python functions: nothing from a request is
ever passed to a shell or used as a path. A copy of every consumed request is kept in processed_dir for audit.
"""
import json
import os
import re
import stat
import time

NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\.json$')
TMP_PREFIX = '.tmp-'          # a client writes <queue>/.tmp-<id> and renames it to <id>.json: the rename must find it
TMP_GRACE = 60                # seconds a temporary file is left alone; a stale one is discarded like any other odd name
TMP_CHECK_MAX = 200           # temporary files examined per round (a flood of them cannot slow the loop)
ID = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$')


class Spool:
    def __init__(self, cfg, actions, log=print, readonly=()):
        s = cfg.spool
        self.readonly = set(readonly)               # action names that only read: own rate limit, no audit copy
        self.ro_per_hour = getattr(s, 'readonly_per_hour', 1200)
        self.ro_history = []
        self.queue, self.results, self.processed = s.queue_dir, s.results_dir, s.processed_dir
        self.max_bytes = s.max_bytes
        self.per_hour = s.requests_per_hour
        self.result_ttl = s.result_ttl_days * 86400
        self.processed_ttl = s.processed_ttl_days * 86400
        self.poll = s.poll_ms / 1000.0
        self.actions = actions
        self.log = log
        self.history = []                    # timestamps of handled requests (rate limit)

    def check_dirs(self):
        for d in (self.queue, self.results, self.processed):
            if not os.path.isdir(d):
                raise SystemExit('missing directory ' + d)

    def write_result(self, rid, action, status, detail):
        body = json.dumps({'id': rid, 'action': action, 'status': status, 'detail': detail,
                           'finished': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}, indent=1).encode()
        final = os.path.join(self.results, rid + '.json')
        tmp = os.path.join(self.results, '.tmp-' + rid)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
        with os.fdopen(fd, 'wb') as f:
            f.write(body)
        os.rename(tmp, final)

    def in_progress(self, qfd, name):
        """True for a client's temporary file that is young enough to still be written or about to be renamed. Judged by
        stat() alone (never opened, never followed): a symlink, a FIFO or a directory with such a name is left alone only
        while young too. An mtime in the future counts as stale, so a planted file cannot be kept forever."""
        if not name.startswith(TMP_PREFIX) or NAME.match(name):
            return False
        try:
            st = os.stat(name, dir_fd=qfd, follow_symlinks=False)
        except FileNotFoundError:
            return True                                   # renamed or removed meanwhile: nothing to discard
        except OSError:
            return False
        return 0 <= time.time() - st.st_mtime < TMP_GRACE

    def handle(self, qfd, name, grace=True):
        if grace and self.in_progress(qfd, name):
            return
        # 1. name check; anything odd is logged and discarded without being read
        if not NAME.match(name):
            self.log('DISCARD odd filename %r' % name)
            os.unlink(name, dir_fd=qfd)
            return
        # 2. read safely: no symlinks, regular file, small
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=qfd)
        except OSError as e:
            self.log('DISCARD %s: cannot open safely (%s)' % (name, e.strerror))
            try:
                os.unlink(name, dir_fd=qfd)
            except OSError:
                pass
            return
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_size > self.max_bytes:
                self.log('DISCARD %s: not a small regular file' % name)
                os.unlink(name, dir_fd=qfd)
                return
            raw = os.read(fd, self.max_bytes + 1)
        finally:
            os.close(fd)
        os.unlink(name, dir_fd=qfd)               # consume it either way; a copy goes to processed_dir below

        stem = name[:-5]
        try:
            peek = json.loads(raw.decode('utf-8'))
        except (ValueError, UnicodeDecodeError):
            peek = None
        # A valid read-only request (status polling) leaves no audit copy: a waiting agent would write hundreds.
        quiet = (isinstance(peek, dict) and peek.get('action') in self.readonly and peek.get('id') == stem
                 and ID.match(stem) is not None)
        if not quiet:
            try:
                with open(os.path.join(self.processed, '%d-%s' % (time.time(), name)), 'wb') as f:
                    f.write(raw)
            except OSError:
                pass

        def reject(rid, why):
            self.log('REJECT %s: %s' % (name, why))
            if os.path.exists(os.path.join(self.results, rid + '.json')):
                return                              # never overwrite an existing result
            self.write_result(rid, None, 'rejected', why)

        try:
            req = json.loads(raw.decode('utf-8'))
        except (ValueError, UnicodeDecodeError):
            return reject(stem, 'not valid JSON')
        if not isinstance(req, dict) or not isinstance(req.get('id'), str) or not ID.match(req['id']):
            return reject(stem, 'missing or invalid "id"')
        if req['id'] != stem:
            return reject(stem, '"id" must equal the file name')
        action = req.get('action')
        if action not in self.actions:
            return reject(stem, 'unknown action; allowed: ' + ', '.join(sorted(self.actions)))
        func, allowed_keys = self.actions[action]
        extra = set(req) - {'id', 'action'} - allowed_keys
        if extra:
            return reject(stem, 'unexpected keys: ' + ', '.join(sorted(extra)[:5]))
        now = time.time()
        ro = action in self.readonly
        hist, limit = (self.ro_history, self.ro_per_hour) if ro else (self.history, self.per_hour)
        hist[:] = [t for t in hist if now - t < 3600]
        if len(hist) >= limit:
            return reject(stem, 'rate limit: %d %srequests/hour' % (limit, 'read-only ' if ro else ''))
        hist.append(now)
        if os.path.exists(os.path.join(self.results, stem + '.json')):
            return reject(stem + '-dup%d' % now, 'a result for this id already exists')
        self.log('RUN %s action=%s' % (name, action))
        try:
            status, detail = func(req)
        except Exception as e:                      # never let one request kill the daemon
            status, detail = 'error', 'internal error: %r' % (e,)
        self.log('DONE %s action=%s status=%s' % (name, action, status))
        self.write_result(stem, action, status, detail)

    def cleanup(self):
        now = time.time()
        for d, ttl in ((self.results, self.result_ttl), (self.processed, self.processed_ttl)):
            for n in os.listdir(d):
                p = os.path.join(d, n)
                try:
                    if now - os.lstat(p).st_mtime > ttl:
                        os.unlink(p)
                except OSError:
                    pass

    def poll_once(self, qfd):
        """Handle up to 20 queued files (sorted). Errors in one file never stop the others."""
        todo, checked = [], 0
        for name in sorted(os.listdir(qfd)):
            if name.startswith(TMP_PREFIX):
                if checked >= TMP_CHECK_MAX:                # a flood of temporary files: no grace, discarded like any odd name
                    todo.append((name, False))
                    continue
                checked += 1
                if self.in_progress(qfd, name):             # a client is mid-write: not ours yet, and it must not use up the round
                    continue
            todo.append((name, True))
        for name, grace in todo[:20]:
            try:
                self.handle(qfd, name, grace)
            except Exception as e:
                self.log('ERROR handling %r: %r' % (name, e))

    def run_forever(self):
        self.check_dirs()
        qfd = os.open(self.queue, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        last_clean = 0.0
        while True:
            try:
                self.poll_once(qfd)
                if time.time() - last_clean > 3600:
                    self.cleanup()
                    last_clean = time.time()
            except Exception as e:
                self.log('ERROR loop: %r' % (e,))
            time.sleep(self.poll)
