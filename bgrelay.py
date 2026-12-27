"""Breakglass relay: the trusted go-between that runs on the TARGET host (as root).

It never creates access by itself. It
  * forwards the agent's requests to the approver (internal API) together with the agent's own public key,
  * fetches the certificate the approver signed after the user approved, VERIFIES it, and delivers it to the agent
    through a delivery adapter (bgdelivery),
  * enforces early revocation: rewrites the sshd revocation list (KRL), closes running break-glass sessions registered
    by bg-shell, removes the delivered certificate, and only then tells the approver the revocation is enforced,
  * watches that sshd really uses the revocation list (a revocation that sshd ignores must never be reported as done).

Everything site-specific (addresses, paths, principal, adapter) comes from the relay configuration (bgconfig).
The agent-facing actions are exposed through Relay.actions() for the spool framework (bgspool).
"""
import hashlib
import json
import os
import re
import signal
import tempfile
import threading
import time
import urllib.error
import urllib.request

import bgdelivery

CERT_ID = re.compile(r'^[A-Za-z0-9_.-]{1,120}$')
REQUEST_ID = re.compile(r'^r[0-9a-f]{8}$')
REASON_MAX = 200


class Relay:
    def __init__(self, cfg, delivery=None, log=print, runner=bgdelivery.run, sleep=time.sleep):
        self.cfg = cfg
        self.delivery = delivery or bgdelivery.make(cfg, runner)
        self.log = log
        self.run = runner
        self.sleep = sleep
        c = cfg
        self.approver_url = c.approver.url
        self.public_url = c.approver.public_url
        self.ca_pub = c.ca.public_key
        self.principal, self.source, self.force_cmd = c.ca.principal, c.ca.source_address, c.ca.force_command
        self.max_minutes = c.ca.max_minutes
        # ssh-keygen backdates the start by 1 min and rounds it down to the minute: a request for N minutes is issued as
        # N min + 1 min + 0..59 s long (a 61 min 14 s certificate for a 60 min request was seen in production).
        self.lifetime_max = (self.max_minutes + 2) * 60
        self.krl = c.sshd.revoked_krl
        self.sshd_t = [c.sshd.sshd_bin, '-T']
        self.sessions = c.sessions.dir
        self.target = c.relay.target_name
        self.sync_lock = threading.Lock()
        self.krl_ids = None                 # ids in the KRL we last wrote (None = not written since start)
        self.krl_state = {'ok': None, 'at': 0.0}
        self.degraded_done = set()          # cert ids already killed/removed while sshd ignored the KRL
        self.rejected_seen = set()          # (cert hash, failed checks) already logged

    # ------------------------------------------------------------ approver
    def approver(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(self.approver_url + path, data=data, method=method,
                                   headers={'Content-Type': 'application/json'})
        with urllib.request.urlopen(r, timeout=self.cfg.approver.timeout) as resp:
            return json.loads(resp.read(65536).decode())

    def approver_post_ok(self, path):
        """POST to the approver; (json, None) or (None, 'why not') for a refusal such as 409."""
        try:
            return self.approver('POST', path, {}), None
        except urllib.error.HTTPError as e:
            try:
                return None, json.loads(e.read(300).decode()).get('error', 'refused')
            except Exception:
                return None, 'refused (%d)' % e.code

    # ------------------------------------------------------------ revocation list
    def write_krl(self, ids):
        """Rebuild the KRL from scratch (revoke by certificate key id, scoped to the CA) and swap it in atomically:
        sshd refuses ALL public-key logins if RevokedKeys points at an unreadable file, so never write in place."""
        d = os.path.dirname(self.krl)
        fd, spec = tempfile.mkstemp(prefix='.krl-spec-', dir=d)
        tmp = self.krl + '.new'
        try:
            os.unlink(tmp)                  # leftover of an interrupted run: ssh-keygen must start from nothing
        except OSError:
            pass
        try:
            with os.fdopen(fd, 'w') as f:
                for i in ids:
                    f.write('id: %s\n' % i)
            rc, out = self.run(['ssh-keygen', '-k', '-f', tmp, '-s', self.ca_pub, spec])
            if rc != 0:
                raise RuntimeError('ssh-keygen -k failed: ' + out)
            os.chmod(tmp, 0o644)
            os.rename(tmp, self.krl)
        finally:
            for p in (spec, tmp):
                try:
                    os.unlink(p)
                except OSError:
                    pass
        self.krl_ids = list(ids)
        self.log('KRL written: %d revoked certificate id(s)' % len(ids))

    def krl_active(self):
        """True only if the running sshd configuration really uses our KRL. A drop-in that vanished, an earlier
        `RevokedKeys` or a failed reload all leave sshd happily accepting revoked certificates (seen 2026-12-26)."""
        rc, out = self.run(self.sshd_t)
        return rc == 0 and any(l.split() == ['revokedkeys', self.krl] for l in out.splitlines())

    def watch_krl(self, interval=60):
        """Once a minute: does sshd still use our KRL? Logs on every change, so a drop-in that disappears leaves a
        timestamp in the journal."""
        t = time.time()
        if t - self.krl_state['at'] < interval:
            return
        self.krl_state['at'] = t
        ok = self.krl_active()
        if ok != self.krl_state['ok']:
            if ok:
                self.log('KRL WATCH: sshd uses %s' % self.krl + (' again' if self.krl_state['ok'] is False else ''))
            else:
                self.log('ERROR KRL WATCH: sshd is NOT using %s (sshd -T has no matching RevokedKeys; is the sshd '
                         'drop-in there and sshd reloaded?). Revoked certificates would still be accepted.' % self.krl)
            self.krl_state['ok'] = ok

    # ------------------------------------------------------------ sessions
    def kill_sessions(self):
        """Terminate running break-glass sessions registered by bg-shell (command pid + its descendants + the sshd
        session process). A registration is trusted only while the recorded start times still match: guards against
        pid reuse."""
        victims, sshds, files = {}, set(), []     # victims: an ordered dict, parents before children (see below)
        try:
            names = os.listdir(self.sessions)
        except OSError:
            return 0
        for n in names:
            path = os.path.join(self.sessions, n)
            files.append(path)
            try:
                pid = int(n)
                with open(path) as f:
                    start, ppid, pstart = [int(x) for x in f.read().split()]
            except (ValueError, OSError):
                continue
            st = proc_stat(pid)
            if not st or st[1] != start:
                continue
            for v in [pid] + descendants(pid):
                victims.setdefault(v, None)
            pst = proc_stat(ppid)
            if pst and pst[1] == pstart and ppid > 1:
                try:
                    with open('/proc/%d/cmdline' % ppid, 'rb') as f:
                        if b'sshd' in f.read():
                            sshds.add(ppid)
                except OSError:
                    pass
        # The shell that runs a script must get its signal BEFORE the commands it started: if a child dies first, the shell
        # wakes up and can run the NEXT command of the script (as root, after the revocation) before its own signal lands.
        for group in (victims, sshds):
            for pid in group:
                try:
                    os.kill(pid, signal.SIGTERM)
                except OSError:
                    pass
        deadline = time.time() + 3
        while time.time() < deadline and any(proc_stat(p) for p in victims):
            time.sleep(0.2)
        for pid in list(victims) + list(sshds):
            if proc_stat(pid):
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
        for path in files:
            try:
                os.unlink(path)
            except OSError:
                pass
        self.log('SESSIONS terminated: %d process(es)' % len(victims))
        return len(victims)

    # ------------------------------------------------------------ revocation sync
    def remove_installed_cert(self, revoked):
        """Delete the delivered certificate if it is one of the revoked ones (cosmetic: the KRL is what enforces)."""
        cert = self.delivery.read_cert()
        if not cert:
            return False
        with tempfile.TemporaryDirectory() as d:
            cp = os.path.join(d, 'c-cert.pub')
            with open(cp, 'w') as f:
                f.write(cert.strip() + '\n')
            _, desc = self.run(['ssh-keygen', '-L', '-f', cp])
        m = re.search(r'Key ID: "([^"]+)"', desc)
        if m and m.group(1) in revoked:
            self.delivery.remove()
            self.log('CERT removed from the agent: %s' % m.group(1))
            return True
        return False

    def sync_revocations(self):
        """Make the host match the approver's revocation list. Order matters: KRL first (no new logins), then kill what is
        already running, then tell the approver it is enforced. Returns {'enforced': [ids], 'killed': n, 'degraded': bool}."""
        with self.sync_lock:
            feed = self.approver('GET', '/internal/revocations')['revoked']
            feed = [r for r in feed if isinstance(r.get('cert_id'), str) and CERT_ID.match(r['cert_id'])]
            ids = sorted({r['cert_id'] for r in feed})
            if self.krl_ids != ids or not os.path.exists(self.krl):
                self.write_krl(ids)
            todo = [r for r in feed if not r.get('applied')]
            res = {'enforced': [], 'killed': 0, 'degraded': False}
            if not todo:
                return res
            res['degraded'] = not self.krl_active()
            todo_ids = {r['cert_id'] for r in todo}
            if res['degraded']:
                # Do what we can (close sessions, remove the cert) once, but do NOT report the revocation as enforced:
                # the host would still accept a copy of the certificate.
                fresh = todo_ids - self.degraded_done
                if fresh:
                    self.log('ERROR sshd is NOT using %s (sshd -T shows no matching RevokedKeys): revoked certificates are '
                             'still accepted until they expire. Closing sessions only: %s' % (self.krl, ', '.join(sorted(fresh))))
                    if any(r.get('kill') and r['cert_id'] in fresh for r in todo):
                        res['killed'] = self.kill_sessions()
                    self.remove_installed_cert(fresh)
                    self.degraded_done.update(fresh)
                return res
            if any(r.get('kill') for r in todo):
                res['killed'] = self.kill_sessions()
            self.remove_installed_cert(todo_ids)
            res['enforced'] = sorted(todo_ids)
            self.approver('POST', '/internal/revocations/applied', {'cert_ids': res['enforced']})
            self.log('REVOCATION enforced: %s' % ', '.join(res['enforced']))
            return res

    # ------------------------------------------------------------ agent actions
    def act_request(self, req):
        minutes, reason = req.get('minutes'), req.get('reason')
        if not isinstance(minutes, int) or isinstance(minutes, bool) or not 1 <= minutes <= self.max_minutes:
            return 'rejected', 'minutes must be an integer 1..%d' % self.max_minutes
        if not isinstance(reason, str) or not 1 <= len(reason) <= REASON_MAX or not reason.isprintable():
            return 'rejected', 'reason must be 1..%d printable characters' % REASON_MAX
        try:
            pub = self.delivery.read_pubkey()
        except bgdelivery.DeliveryError:
            return 'error', 'cannot read the break-glass public key'
        try:
            out = self.approver('POST', '/internal/request', {'minutes': minutes, 'reason': reason, 'pubkey': pub})
        except urllib.error.HTTPError as e:
            return 'rejected', 'approver refused: ' + e.read(300).decode('utf-8', 'replace')
        except Exception as e:
            return 'error', 'approver unreachable: %r' % (e,)
        where = (' at ' + self.public_url) if self.public_url else ''
        return 'ok', 'request %s is waiting for approval%s' % (out.get('id'), where)

    def act_cancel(self, req):
        out, err = self.approver_post_ok('/internal/cancel')
        if err:
            return 'ok', 'nothing to cancel: ' + err
        if out.get('was') == 'delivering':
            try:
                self.sync_revocations()
            except Exception as e:
                self.log('sync after cancel failed: %r' % (e,))
            return 'ok', 'delivery cancelled; the certificate was revoked'
        return 'ok', 'request cancelled; nothing was granted'

    def act_end(self, req):
        out, err = self.approver_post_ok('/internal/end')
        if err:
            return 'ok', 'nothing to end: ' + err
        try:
            res = self.sync_revocations()
        except Exception as e:
            return 'error', 'grant is marked ended but enforcement failed (it will retry): %r' % (e,)
        if res['degraded']:
            return 'error', ("sessions closed and the certificate removed, but %s's sshd is NOT using the "
                             'revocation list (RevokedKeys missing from the sshd config): a copy of the certificate would '
                             'still work until it expires. The administrator must fix sshd; see the runbook' % self.target)
        if res['enforced']:
            return 'ok', ('grant ended and enforced on %s (certificate revoked, %d process(es) terminated); '
                          'ask again if you need more access' % (self.target, res['killed']))
        return 'ok', 'grant ending; enforcement on %s follows within seconds' % self.target

    def act_status(self, req):
        """Read-only: where the agent's request / grant stands. `detail` is a compact JSON document (see the approver's
        agent_status). Optional `request_id` adds how that request ended."""
        rid = req.get('request_id')
        if rid is not None and not (isinstance(rid, str) and REQUEST_ID.match(rid)):
            return 'rejected', 'request_id must look like r1234abcd'
        try:
            out = self.approver('GET', '/internal/status' + ('?id=' + rid if rid else ''))
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return 'error', 'the approver is too old to report status; upgrade it'
            return 'error', 'approver refused (%d)' % e.code
        except Exception as e:
            return 'error', 'approver unreachable: %r' % (e,)
        return 'ok', json.dumps(out, separators=(',', ':'))

    def actions(self):
        """Agent-facing actions for the spool framework: name -> (function, allowed extra request keys)."""
        return {'request': (self.act_request, {'minutes', 'reason'}),
                'cancel': (self.act_cancel, set()),
                'end': (self.act_end, set()),
                'status': (self.act_status, {'request_id'})}

    # ------------------------------------------------------------ delivery
    def install_cert(self, cert):
        """Only a certificate that is exactly what we asked for may reach the agent."""
        import calendar
        pub = self.delivery.read_pubkey()
        with tempfile.TemporaryDirectory() as d:
            cp, pp = os.path.join(d, 'c-cert.pub'), os.path.join(d, 'k.pub')
            with open(cp, 'w') as f:
                f.write(cert.strip() + '\n')
            with open(pp, 'w') as f:
                f.write(pub.strip() + '\n')
            _, desc = self.run(['ssh-keygen', '-L', '-f', cp])
            _, ca = self.run(['ssh-keygen', '-lf', self.ca_pub])
            _, key = self.run(['ssh-keygen', '-lf', pp])
        ca_fp, key_fp = ca.split()[1], key.split()[1]
        m = re.search(r'Valid: from (\S+) to (\S+)', desc)
        t0, t1 = [calendar.timegm(time.strptime(x, '%Y-%m-%dT%H:%M:%S')) for x in m.groups()]
        checks = {
            'signing-ca': ('Signing CA: ED25519 ' + ca_fp) in desc,
            'key-matches-agent': ('Public key: ED25519-CERT ' + key_fp) in desc,
            'principal': bool(re.search(r'Principals:\s+' + re.escape(self.principal) + r'\s+Critical', desc)),
            'force-command': ('force-command ' + self.force_cmd) in desc,
            'source-address': ('source-address ' + self.source) in desc,
            'user-cert': 'user certificate' in desc,
            'lifetime<=%dmin' % (self.lifetime_max // 60): t1 - t0 <= self.lifetime_max,
        }
        failed = [k for k, v in checks.items() if not v]
        if failed:
            seen = (hashlib.sha256(cert.encode()).hexdigest()[:12], tuple(failed))
            if seen not in self.rejected_seen:                 # once per certificate, not every round
                self.rejected_seen.add(seen)
                self.log('CERT REJECTED, not installed; failed checks: %s; lifetime %d min' % (', '.join(failed), (t1 - t0) // 60))
            return False
        try:
            self.delivery.install(cert)
        except bgdelivery.DeliveryError as e:
            seen = (hashlib.sha256(cert.encode()).hexdigest()[:12], 'install', str(e))
            if seen not in self.rejected_seen:                 # a persisting failure is logged once, not every round
                self.rejected_seen.add(seen)
                self.log('CERT INSTALL FAILED: %s' % e)
            return False
        self.log('CERT INSTALLED rc=0')
        return True

    def deliver_once(self):
        a = self.approver('GET', '/internal/approved')
        if a.get('cert') and self.install_cert(a['cert']):
            self.approver('POST', '/internal/delivered', {'id': a['id']})

    def loop(self):
        """Delivery, revocation sync and the sshd watchdog, forever. A persisting failure is logged once."""
        last = {}
        while True:
            for step, fn in (('deliver', self.deliver_once), ('revocations', self.sync_revocations), ('krl-watch', self.watch_krl)):
                try:
                    fn()
                    last.pop(step, None)
                except Exception as e:
                    if last.get(step) != repr(e):
                        last[step] = repr(e)
                        self.log('ERROR %s step: %r' % (step, e))
            self.sleep(self.cfg.relay.poll_seconds)

    def start(self):
        """Create the KRL if missing (sshd's RevokedKeys needs the file before it is enabled) and start the loop."""
        try:
            if not os.path.exists(self.krl):
                self.write_krl([])
        except Exception as e:
            self.log('ERROR cannot create %s: %r' % (self.krl, e))
        threading.Thread(target=self.loop, daemon=True).start()


def make_logger(cfg):
    """Logger function for cfg.relay.log: syslog (default, tag from the config) or stderr with a timestamp."""
    if cfg.relay.log == 'stderr':
        import sys

        def log(msg):
            print('%s %s: %s' % (time.strftime('%Y-%m-%dT%H:%M:%S'), cfg.relay.syslog_tag, msg), file=sys.stderr, flush=True)
        return log
    import syslog
    syslog.openlog(cfg.relay.syslog_tag, 0, syslog.LOG_DAEMON)
    return lambda msg: syslog.syslog(syslog.LOG_INFO, msg)


def proc_stat(pid):
    """(ppid, starttime) of a live process, else None. Parsed after the last ')' because comm may hold spaces."""
    try:
        with open('/proc/%d/stat' % pid) as f:
            rest = f.read().rsplit(') ', 1)[1].split()
        return int(rest[1]), int(rest[19])
    except (OSError, IndexError, ValueError):
        return None


def descendants(root):
    """Every process below `root`, breadth first: each one comes AFTER its parent."""
    kids = {}
    for n in os.listdir('/proc'):
        if n.isdigit():
            st = proc_stat(int(n))
            if st:
                kids.setdefault(st[0], []).append(int(n))
    out, seen, todo = [], set(), [root]
    while todo:
        for c in kids.get(todo.pop(0), []):
            if c not in seen:
                seen.add(c)
                out.append(c)
                todo.append(c)
    return out
