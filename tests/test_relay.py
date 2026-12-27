"""Tests for the relay (bgrelay + bgdelivery file adapter) against a real unprivileged sshd that honours RevokedKeys and
runs the real bg-shell as the certificate's forced command. Neutral names throughout (no lab values).

    python3 -m unittest discover -s tests -v      (needs ssh-keygen + sshd, Python 3.11+, the `webauthn` package)

The approver runs in-process (its real HTTP handlers on ephemeral ports).
"""
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
import bgconfig  # noqa: E402
import bgrelay  # noqa: E402

TMP = tempfile.mkdtemp(prefix='relay-test-')
os.environ.pop('BREAKGLASS_CONFIG', None)
os.environ.update({
    'BREAKGLASS_PATHS_STATE_DIR': TMP + '/approver',
    'BREAKGLASS_WEB_RP_ID': 'approve.test', 'BREAKGLASS_WEB_ORIGIN': 'https://approve.test',
    'BREAKGLASS_CA_SOURCE_ADDRESS': '127.0.0.1', 'BREAKGLASS_CA_PRINCIPAL': 'breakglass-agent',
    'BREAKGLASS_CA_KEY_ID_PREFIX': 'bg', 'BREAKGLASS_CA_FORCE_COMMAND': TMP + '/bg-shell',
})
os.makedirs(TMP + '/approver/ca')
os.makedirs(TMP + '/approver/data')

spec = importlib.util.spec_from_file_location('approver_for_relay', os.path.join(ROOT, 'approver.py'))
A = importlib.util.module_from_spec(spec)
spec.loader.exec_module(A)
A.notify_async = lambda *a, **k: None

AGENT_DIR = TMP + '/agent-home'                    # stands in for the agent's ~/.ssh as seen by the relay
os.makedirs(AGENT_DIR)
os.chmod(AGENT_DIR, 0o755)                           # the file adapter refuses a certificate directory others can write
AGENT_PUB = AGENT_DIR + '/breakglass.pub'
CERT = AGENT_DIR + '/breakglass-cert.pub'
R = None                                           # the Relay under test, built in Rig.setUpClass


def alive(pid):
    st = bgrelay.proc_stat(pid)
    if not st:
        return False
    with open('/proc/%d/stat' % pid) as f:
        return f.read().rsplit(') ', 1)[1].split()[0] != 'Z'      # a zombie is dead, just not reaped yet


def keygen(path):
    subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-f', path], check=True)


def free_port():
    import socket
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    p = s.getsockname()[1]
    s.close()
    return p


class Rig(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        global R
        keygen(TMP + '/approver/ca/ca_key')
        shutil.copy(TMP + '/approver/ca/ca_key.pub', TMP + '/ca.pub')
        keygen(TMP + '/agent')                                 # the agent's key
        shutil.copy(TMP + '/agent.pub', AGENT_PUB)
        cls.pub = ThreadingHTTPServer(('127.0.0.1', 0), A.Public)
        cls.int = ThreadingHTTPServer(('127.0.0.1', 0), A.Internal)
        for srv in (cls.pub, cls.int):
            threading.Thread(target=srv.serve_forever, daemon=True).start()
        # the real bg-shell; its site settings come from an env file, like in production
        src = open(os.path.join(ROOT, 'bg-shell')).read()
        assert '/etc/breakglass/bg-shell.conf' in src
        with open(TMP + '/bg-shell', 'w') as f:
            f.write(src.replace('/etc/breakglass/bg-shell.conf', TMP + '/bg-shell.conf'))
        os.chmod(TMP + '/bg-shell', 0o755)
        with open(TMP + '/bg-shell.conf', 'w') as f:
            f.write('LOGDIR=%s/log\nRUNDIR=%s/run\nTAG=relaytest\n' % (TMP, TMP))
        os.chmod(TMP + '/bg-shell.conf', 0o644)
        # sshd: trusts the CA, honours the KRL, principal from a file
        keygen(TMP + '/host')
        with open(TMP + '/principals', 'w') as f:
            f.write('breakglass-agent\n')
        cls.port = free_port()
        cls.krl = TMP + '/revoked.krl'
        with open(TMP + '/sshd_config', 'w') as f:
            f.write('Port %d\nListenAddress 127.0.0.1\nHostKey %s/host\nPidFile %s/sshd.pid\n'
                    'TrustedUserCAKeys %s/ca.pub\nRevokedKeys %s\nAuthorizedPrincipalsFile %s/principals\n'
                    'PasswordAuthentication no\nUsePAM no\nStrictModes no\n' % (cls.port, TMP, TMP, TMP, cls.krl, TMP))
        cls.logs = []
        cfg = bgconfig.load(kind='relay', environ={
            'BREAKGLASS_RELAY_APPROVER_URL': 'http://127.0.0.1:%d' % cls.int.server_address[1],
            'BREAKGLASS_RELAY_APPROVER_PUBLIC_URL': 'https://approve.test',
            'BREAKGLASS_RELAY_CA_PUBLIC_KEY': TMP + '/ca.pub', 'BREAKGLASS_RELAY_CA_SOURCE_ADDRESS': '127.0.0.1',
            'BREAKGLASS_RELAY_CA_PRINCIPAL': 'breakglass-agent', 'BREAKGLASS_RELAY_CA_FORCE_COMMAND': TMP + '/bg-shell',
            'BREAKGLASS_RELAY_SSHD_REVOKED_KRL': cls.krl, 'BREAKGLASS_RELAY_SESSIONS_DIR': TMP + '/run/sessions',
            'BREAKGLASS_RELAY_DELIVERY_TYPE': 'file', 'BREAKGLASS_RELAY_DELIVERY_PUBKEY_PATH': AGENT_PUB,
            'BREAKGLASS_RELAY_DELIVERY_CERT_PATH': CERT, 'BREAKGLASS_RELAY_RELAY_TARGET_NAME': 'box-1',
        })
        R = bgrelay.Relay(cfg, log=cls.logs.append)
        R.sshd_t = ['/usr/sbin/sshd', '-T', '-f', TMP + '/sshd_config']
        R.write_krl([])                                         # what the relay does at startup
        cls.sshd = subprocess.Popen(['/usr/sbin/sshd', '-D', '-e', '-f', TMP + '/sshd_config'],
                                    stdout=subprocess.DEVNULL, stderr=open(TMP + '/sshd.log', 'w'),
                                    start_new_session=True)
        time.sleep(1)

    @classmethod
    def tearDownClass(cls):
        cls.sshd.terminate()
        cls.pub.shutdown()
        cls.int.shutdown()
        shutil.rmtree(TMP, ignore_errors=True)

    def setUp(self):
        if os.path.exists(A.STATE):
            os.unlink(A.STATE)
        R.krl_ids = None
        R.degraded_done.clear()
        R.rejected_seen.clear()
        R.krl_state.update(ok=None, at=0.0)
        R.sshd_t = ['/usr/sbin/sshd', '-T', '-f', TMP + '/sshd_config']
        for p in (CERT, CERT + '.tmp'):
            if os.path.exists(p):
                os.unlink(p)
        shutil.rmtree(R.sessions, ignore_errors=True)
        R.write_krl([])

    # -- helpers
    def request_and_approve(self, minutes=10, reason='rig'):
        status, detail = R.act_request({'minutes': minutes, 'reason': reason})
        self.assertEqual(status, 'ok', detail)
        with A.LOCK:
            s = A.load()
            A.grant(s, s['pending'])
            A.save(s)
        return s['active']['cert_id']

    def deliver(self):
        """One delivery round of the relay: fetch the approved certificate, verify it, install it through the adapter."""
        R.deliver_once()
        if os.path.exists(CERT):
            self.cert_copy = open(CERT).read()               # what a misbehaving agent could keep

    def ssh(self, cmd, **kw):
        argv = ['ssh', '-p', str(self.port), '-i', TMP + '/agent', '-o', 'CertificateFile=' + CERT,
                '-o', 'IdentitiesOnly=yes', '-o', 'StrictHostKeyChecking=no', '-o', 'UserKnownHostsFile=/dev/null',
                '-o', 'BatchMode=yes', '-o', 'LogLevel=ERROR', '127.0.0.1', cmd]
        return subprocess.run(argv, capture_output=True, text=True, timeout=20, **kw)

    def state(self):
        with A.LOCK:
            return A.load()

    # -- tests
    def test_grant_works_before_any_revocation(self):
        self.request_and_approve()
        self.deliver()
        self.assertEqual(self.state()['active']['status'], 'active')
        r = self.ssh('echo ROOT-OK')
        self.assertEqual((r.returncode, r.stdout.strip()), (0, 'ROOT-OK'), r.stderr)

    def test_end_root_revokes_kills_session_and_blocks_new_logins(self):
        cid = self.request_and_approve()
        self.deliver()
        # a long-running root command is in flight
        argv = ['ssh', '-p', str(self.port), '-i', TMP + '/agent', '-o', 'CertificateFile=' + CERT,
                '-o', 'IdentitiesOnly=yes', '-o', 'StrictHostKeyChecking=no', '-o', 'UserKnownHostsFile=/dev/null',
                '-o', 'BatchMode=yes', '-o', 'LogLevel=ERROR', '127.0.0.1', 'echo started; sleep 300; echo SURVIVED']
        long = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: long.poll() is None and long.kill())
        # find OUR sleeper as a descendant of OUR registered session (never by a system-wide search: parallel runs and a leaked
        # sleep from an aborted run would be found too); a loaded machine can take many seconds to get here
        sleeper = []
        for _ in range(150):
            regs = os.listdir(R.sessions) if os.path.isdir(R.sessions) else []
            if len(regs) == 1:
                sleeper = [p for p in bgrelay.descendants(int(regs[0])) if b'300' in open('/proc/%d/cmdline' % p, 'rb').read()]
                if sleeper:
                    break
            time.sleep(0.1)
        self.assertEqual(len(os.listdir(R.sessions)), 1, 'bg-shell registered the session')
        self.assertTrue(sleeper, 'command is running')

        status, detail = R.act_end({})
        self.assertEqual(status, 'ok', detail)
        self.assertIn('enforced', detail)

        out, err = long.communicate(timeout=15)             # connection dropped, command did not survive
        self.assertNotIn('SURVIVED', out)
        self.assertNotEqual(long.returncode, 0)
        for _ in range(100):                                # the kill is asynchronous: poll, do not guess a delay
            if not [pid for pid in sleeper if alive(pid)]:
                break
            time.sleep(0.1)
        self.assertEqual([pid for pid in sleeper if alive(pid)], [], 'the running root command was killed')

        # new logins with the same certificate are refused by sshd (no reload happened)
        self.assertFalse(os.path.exists(CERT), 'certificate removed from the agent')
        with open(CERT, 'w') as f:                      # even if the agent kept a copy
            f.write(self.cert_copy)
        r = self.ssh('echo ROOT-OK')
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn('ROOT-OK', r.stdout)
        self.assertIn('revoked', open(TMP + '/sshd.log').read())
        q = subprocess.run(['ssh-keygen', '-Q', '-f', R.krl, CERT], capture_output=True, text=True)
        self.assertIn('REVOKED', q.stdout)

        s = self.state()
        self.assertIsNone(s['active'])
        self.assertEqual(s['history'][-1]['status'], 'ended')
        self.assertEqual(s['history'][-1]['by'], 'agent')
        self.assertEqual(s['history'][-1]['cert_id'], cid)

    def test_user_revoke_is_picked_up_by_the_loop(self):
        cid = self.request_and_approve()
        self.deliver()
        with A.LOCK:
            s = A.load()
            self.assertEqual(A.end_grant(s, 'user')[0], 200)
            A.save(s)
        self.assertEqual(self.state()['active']['status'], 'revoking')
        res = R.sync_revocations()                            # one iteration of deliver_loop
        self.assertEqual(res['enforced'], [cid])
        s = self.state()
        self.assertIsNone(s['active'])
        self.assertEqual(s['history'][-1]['status'], 'revoked')
        self.assertEqual(s['history'][-1]['by'], 'user')
        self.assertEqual(R.sync_revocations()['enforced'], [])    # nothing left to do

    def test_cancel_root_during_delivery_revokes_the_signed_certificate(self):
        cid = self.request_and_approve()                      # signed, not delivered yet
        status, detail = R.act_cancel({})
        self.assertEqual(status, 'ok', detail)
        self.assertIn('revoked', detail)
        s = self.state()
        self.assertIsNone(s['pending'])
        self.assertIsNone(s['active'])
        # a certificate that raced through before the cancel is useless
        cert = self._sign_copy(cid)
        self.assertIn('REVOKED', subprocess.run(['ssh-keygen', '-Q', '-f', R.krl, cert], capture_output=True, text=True).stdout)

    def test_cancel_root_with_pending_request_and_with_nothing(self):
        self.assertEqual(R.act_cancel({})[1].split(':')[0], 'nothing to cancel')
        R.act_request({'minutes': 5, 'reason': 'x'})
        status, detail = R.act_cancel({})
        self.assertEqual((status, detail), ('ok', 'request cancelled; nothing was granted'))
        self.assertIsNone(self.state()['pending'])
        self.assertEqual(R.act_end({})[1].split(':')[0], 'nothing to end')

    def test_new_grant_works_after_a_revocation(self):
        self.request_and_approve(reason='first')
        self.deliver()
        R.act_end({})
        time.sleep(1.1)                                       # key ids carry a one-second timestamp
        self.request_and_approve(reason='second')
        self.deliver()
        r = self.ssh('echo ROOT-OK')
        self.assertEqual((r.returncode, r.stdout.strip()), (0, 'ROOT-OK'), r.stderr)

    def test_krl_is_rebuilt_not_appended_and_pruned_ids_drop_out(self):
        R.write_krl(['a-1', 'b-2'])
        R.write_krl(['b-2'])
        self.assertEqual(R.krl_ids, ['b-2'])
        self.assertTrue(os.path.getsize(R.krl) > 0)
        self.assertEqual(oct(os.stat(R.krl).st_mode & 0o777), '0o644')
        self.assertEqual([n for n in os.listdir(os.path.dirname(R.krl)) if n.startswith('.krl-spec') or n.endswith('.new')], [])

    def test_hostile_cert_ids_never_reach_the_spec_file(self):
        orig = R.approver

        def evil(method, path, body=None):
            if path == '/internal/revocations':
                return {'revoked': [{'cert_id': 'ok-1', 'kill': False, 'applied': True},
                                    {'cert_id': 'x\nid: y', 'kill': False, 'applied': True},
                                    {'cert_id': '../../etc', 'kill': False, 'applied': True}]}
            return orig(method, path, body)
        R.approver = evil
        try:
            R.krl_ids = None
            R.sync_revocations()
        finally:
            R.approver = orig
        self.assertEqual(R.krl_ids, ['ok-1'])

    def test_rejected_certificate_names_the_failed_check_once(self):
        """install_cert must say WHICH check failed (a silent 'rejected' once left a delivery stuck for hours)."""
        d = tempfile.mkdtemp(dir=TMP)
        shutil.copy(TMP + '/agent.pub', d + '/k.pub')
        subprocess.run(['ssh-keygen', '-q', '-s', TMP + '/approver/ca/ca_key', '-I', 'bad-one', '-n', 'breakglass-agent',
                        '-V', '+5m', '-O', 'clear', '-O', 'source-address=10.9.9.9', d + '/k.pub'], check=True)
        cert = open(d + '/k-cert.pub').read()
        lines = []
        real_log = R.log
        R.log = lines.append
        R.rejected_seen.clear()
        try:
            self.assertFalse(R.install_cert(cert))
            self.assertFalse(R.install_cert(cert))
        finally:
            R.log = real_log
        self.assertEqual(len(lines), 1, lines)
        self.assertIn('source-address', lines[0])
        self.assertIn('force-command', lines[0])
        self.assertNotIn('principal', lines[0])
        self.assertFalse(os.path.exists(CERT))

    def _cert_valid_for(self, seconds):
        """A web-CA certificate whose validity is exactly `seconds` long, starting on a minute boundary like ssh-keygen's."""
        d = tempfile.mkdtemp(dir=TMP)
        shutil.copy(TMP + '/agent.pub', d + '/k.pub')
        t0 = int(time.time() // 60 * 60) - 60
        fmt = lambda x: time.strftime('%Y%m%d%H%M%S', time.localtime(x))
        subprocess.run(['ssh-keygen', '-q', '-s', TMP + '/approver/ca/ca_key', '-I', 'life-%d' % seconds,
                        '-n', 'breakglass-agent', '-V', '%s:%s' % (fmt(t0), fmt(t0 + seconds)), '-O', 'clear',
                        '-O', 'source-address=127.0.0.1', '-O', 'force-command=' + TMP + '/bg-shell',
                        '-O', 'permit-pty', d + '/k.pub'], check=True)
        return open(d + '/k-cert.pub').read()

    def test_maximum_grant_is_accepted_as_ssh_keygen_really_issues_it(self):
        """Regression: a 120 min request yields 121 min + 0..59 s; the old '<= 121 min' check rejected it forever and
        the delivery hung."""
        for secs in (120 * 60, 121 * 60 + 14, 121 * 60 + 59, 122 * 60):
            lines = []
            real_log, R.log = R.log, lines.append
            R.rejected_seen.clear()
            if os.path.exists(CERT):
                os.unlink(CERT)
            try:
                self.assertTrue(R.install_cert(self._cert_valid_for(secs)), (secs, lines))
            finally:
                R.log = real_log
            self.assertTrue(os.path.exists(CERT), secs)

    def test_overlong_certificate_is_still_rejected(self):
        for secs in (122 * 60 + 1, 180 * 60, 24 * 3600):
            lines = []
            real_log, R.log = R.log, lines.append
            R.rejected_seen.clear()
            if os.path.exists(CERT):
                os.unlink(CERT)
            try:
                self.assertFalse(R.install_cert(self._cert_valid_for(secs)), secs)
            finally:
                R.log = real_log
            self.assertIn('lifetime<=122min', lines[0])
            self.assertFalse(os.path.exists(CERT))

    def test_revocation_is_not_reported_enforced_when_sshd_ignores_the_krl(self):
        """Regression (2026-12-26): the RevokedKeys drop-in vanished, sshd accepted a revoked certificate, and the
        actor still told the approver 'enforced'. Now it must say so and leave the grant unconfirmed."""
        with open(TMP + '/sshd_config_norevoke', 'w') as f:
            f.write(open(TMP + '/sshd_config').read().replace('RevokedKeys %s\n' % R.krl, ''))
        R.sshd_t = ['/usr/sbin/sshd', '-T', '-f', TMP + '/sshd_config_norevoke']
        self.assertFalse(R.krl_active())
        cid = self.request_and_approve()
        self.deliver()
        status, detail = R.act_end({})
        self.assertEqual(status, 'error', detail)
        self.assertIn('NOT using the revocation list', detail)
        self.assertFalse(os.path.exists(CERT), 'the cert is still removed from the agent')
        s = self.state()
        self.assertEqual(s['active']['status'], 'revoking')          # not confirmed: the page must not say "Revoked"
        self.assertFalse(s['revocations'][0]['applied'])
        for _ in range(3):                                            # the 3 s loop must not redo the work or flap
            self.assertFalse(R.sync_revocations()['enforced'])
        self.assertEqual(self.state()['active']['status'], 'revoking')
        # the drop-in comes back: the next sync confirms
        R.sshd_t = ['/usr/sbin/sshd', '-T', '-f', TMP + '/sshd_config']
        self.assertTrue(R.krl_active())
        self.assertEqual(R.sync_revocations()['enforced'], [cid])
        self.assertIsNone(self.state()['active'])

    def test_watchdog_logs_every_change_of_sshd_honouring_the_krl(self):
        with open(TMP + '/sshd_config_norevoke', 'w') as f:
            f.write(open(TMP + '/sshd_config').read().replace('RevokedKeys %s\n' % R.krl, ''))
        good = ['/usr/sbin/sshd', '-T', '-f', TMP + '/sshd_config']
        bad = ['/usr/sbin/sshd', '-T', '-f', TMP + '/sshd_config_norevoke']
        lines = []
        real_log, R.log = R.log, lines.append
        R.krl_state.update(ok=None, at=0.0)
        try:
            for cfg, expect in ((good, 1), (good, 1), (bad, 2), (bad, 2), (good, 3)):
                R.sshd_t = cfg
                R.krl_state['at'] = 0.0                     # let the check run now
                R.watch_krl()
                self.assertEqual(len(lines), expect, (cfg, lines))   # logs on change only
            R.krl_state['at'] = time.time()                  # inside the interval: no check at all
            R.sshd_t = bad
            R.watch_krl()
            self.assertEqual(len(lines), 3)
        finally:
            R.log = real_log
            R.sshd_t = good
        self.assertIn('sshd uses', lines[0])
        self.assertIn('ERROR KRL WATCH', lines[1])
        self.assertIn('again', lines[2])

    def test_stale_session_registration_is_not_killed(self):
        """A registration whose start time no longer matches (pid reuse) must not take a process down."""
        p = subprocess.Popen(['sleep', '60'])
        try:
            os.makedirs(R.sessions, exist_ok=True)
            with open(os.path.join(R.sessions, str(p.pid)), 'w') as f:
                f.write('1 1 1\n')                            # wrong start times
            self.assertEqual(R.kill_sessions(), 0)
            self.assertIsNone(p.poll())
            self.assertEqual(os.listdir(R.sessions), [])      # and the stale file is swept
        finally:
            p.kill()
            p.wait()

    # -- certificate helpers for assertions
    def _sign_copy(self, cert_id):
        # the signed cert of a cancelled delivery is gone from state by design; re-sign with the same key id
        d = tempfile.mkdtemp(dir=TMP)
        shutil.copy(TMP + '/agent.pub', d + '/k.pub')
        subprocess.run(['ssh-keygen', '-q', '-s', TMP + '/approver/ca/ca_key', '-I', cert_id, '-n', 'breakglass-agent',
                        '-V', '+5m', d + '/k.pub'], check=True)
        return d + '/k-cert.pub'


    def test_stderr_logger_has_timestamp_and_tag(self):
        import io, contextlib
        cfg = bgconfig.load(kind='relay', environ=dict(R.cfg and {
            'BREAKGLASS_RELAY_APPROVER_URL': 'http://127.0.0.1:1', 'BREAKGLASS_RELAY_CA_PUBLIC_KEY': TMP + '/ca.pub',
            'BREAKGLASS_RELAY_CA_SOURCE_ADDRESS': '127.0.0.1', 'BREAKGLASS_RELAY_DELIVERY_TYPE': 'file',
            'BREAKGLASS_RELAY_DELIVERY_PUBKEY_PATH': AGENT_PUB, 'BREAKGLASS_RELAY_DELIVERY_CERT_PATH': CERT,
            'BREAKGLASS_RELAY_RELAY_LOG': 'stderr', 'BREAKGLASS_RELAY_RELAY_SYSLOG_TAG': 'relay-x'}))
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            bgrelay.make_logger(cfg)('hello')
        self.assertRegex(buf.getvalue(), r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d relay-x: hello\n$')

    def test_a_persisting_install_failure_is_logged_once(self):
        import bgdelivery
        st, msg = R.act_request({'minutes': 5, 'reason': 'install failure'})
        s = A.load()
        A.grant(s, s['pending'])
        A.save(s)

        def broken(cert):
            raise bgdelivery.DeliveryError('disk full')
        real, R.delivery.install = R.delivery.install, broken
        try:
            for _ in range(4):
                R.deliver_once()
        finally:
            R.delivery.install = real
        self.assertEqual(len([l for l in self.logs if 'CERT INSTALL FAILED: disk full' in l]), 1)
        self.assertFalse(os.path.exists(CERT))
        R.deliver_once()                                        # the problem went away: it installs and logs the usual line
        self.assertTrue(os.path.exists(CERT))
        self.assertIn('CERT INSTALLED rc=0', self.logs)

    # -- the read-only `status` action the `breakglass wait` command is built on

    def test_status_reports_idle_waiting_active_and_outcome(self):
        import json as _j
        status, detail = R.act_status({})
        self.assertEqual(status, 'ok')
        self.assertEqual({k: v for k, v in _j.loads(detail).items() if k != 'now'}, {'request': None, 'grant': None, 'outcome': None})
        s = A.load()
        st, msg = R.act_request({'minutes': 5, 'reason': 'status check'})
        self.assertEqual(st, 'ok')
        rid = msg.split()[1]
        d = _j.loads(R.act_status({'request_id': rid})[1])
        self.assertEqual((d['request']['id'], d['request']['status']), (rid, 'pending'))
        self.assertEqual(R.act_cancel({})[0], 'ok')
        d = _j.loads(R.act_status({'request_id': rid})[1])
        self.assertEqual((d['request'], d['outcome']['status'], d['outcome']['by']), (None, 'cancelled', 'agent'))

    def test_status_rejects_a_malformed_request_id_without_calling_the_approver(self):
        called = []
        real, R.approver = R.approver, lambda *a, **k: called.append(a)
        try:
            for bad in ('../x', 'r1', 5, '', 'r12345678 ', 'R12345678'):
                self.assertEqual(R.act_status({'request_id': bad})[0], 'rejected', bad)
            self.assertEqual(called, [])
        finally:
            R.approver = real

    def test_status_against_an_old_approver_and_an_unreachable_one(self):
        import urllib.error
        real = R.approver

        def old(*a, **k):
            raise urllib.error.HTTPError('u', 404, 'nf', {}, None)

        def down(*a, **k):
            raise ConnectionRefusedError()
        try:
            R.approver = old
            self.assertIn('too old', R.act_status({})[1])
            R.approver = down
            self.assertEqual(R.act_status({})[0], 'error')
        finally:
            R.approver = real

    def test_status_is_registered_with_only_the_request_id_key(self):
        self.assertEqual(R.actions()['status'][1], {'request_id'})


class KillOrder(unittest.TestCase):
    """A session is signalled parents first. Otherwise the shell that runs `a; sleep 300; b` wakes up when its child dies and
    can run `b` (as root, after the revocation) before its own signal arrives."""

    def make_tree(self):
        # sh -> sleep, sh -> subshell -> sleep, sleep : three levels
        p = subprocess.Popen(['sh', '-c', 'sleep 300 & ( sleep 300 & sleep 300 & wait ) & wait'], start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(self.reap, p)
        for _ in range(100):
            if len(bgrelay.descendants(p.pid)) >= 4:
                return p
            time.sleep(0.05)
        self.fail('the process tree did not come up')

    def reap(self, p):
        try:
            os.killpg(p.pid, 9)
        except OSError:
            pass
        try:
            p.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass

    def test_descendants_come_after_their_parents(self):
        p = self.make_tree()
        order = bgrelay.descendants(p.pid)
        parent = {v: bgrelay.proc_stat(v)[0] for v in order}
        self.assertEqual(len(order), len(set(order)))
        seen = {p.pid}
        for v in order:
            self.assertIn(parent[v], seen, 'process %d is listed before its parent %d' % (v, parent[v]))
            seen.add(v)

    def test_kill_sessions_signals_the_shell_before_everything_it_started(self):
        from unittest import mock
        p = self.make_tree()
        d = tempfile.mkdtemp(prefix='sessions-')
        self.addCleanup(shutil.rmtree, d, True)
        start = bgrelay.proc_stat(p.pid)[1]
        with open('%s/%d' % (d, p.pid), 'w') as f:
            f.write('%d 1 0' % start)                                  # parent 1 is never an sshd: only the command tree is a victim
        tree = bgrelay.descendants(p.pid)
        parent = {v: bgrelay.proc_stat(v)[0] for v in tree}
        r = bgrelay.Relay.__new__(bgrelay.Relay)
        r.sessions, r.log = d, lambda m: None
        sent, real = [], os.kill

        def record(pid, sig):
            sent.append((pid, sig))
            return real(pid, sig)
        with mock.patch.object(bgrelay.os, 'kill', side_effect=record):
            n = r.kill_sessions()
        terms = [pid for pid, sig in sent if sig == 15]
        self.assertEqual(n, len(tree) + 1)
        self.assertEqual(terms[0], p.pid, 'the registered command (the shell) is signalled first')
        for v in tree:
            self.assertLess(terms.index(parent[v]) if parent[v] in terms else -1, terms.index(v), 'a child was signalled before its parent')
        p.wait(timeout=10)
        time.sleep(0.3)
        self.assertEqual([v for v in tree if alive(v)], [], 'every process of the session is gone')
        self.assertEqual(os.listdir(d), [], 'the registration is removed')


    def test_the_order_does_not_depend_on_pid_numbers(self):
        # A fabricated process table in which the shell has a HIGHER pid than the commands it started (pids wrap around, and a
        # set of small ints iterates in ascending order): anything that signals in ascending pid order hits the children first.
        from unittest import mock
        table = {900: (1, 70), 100: (900, 71), 101: (900, 72), 205: (100, 73)}      # pid -> (ppid, start time)
        dead, sent = set(), []
        d = tempfile.mkdtemp(prefix='sessions-')
        self.addCleanup(shutil.rmtree, d, True)
        with open(d + '/900', 'w') as f:
            f.write('70 1 0')

        def fake_stat(pid):
            return table[pid] if pid in table and pid not in dead else None

        def fake_kill(pid, sig):
            sent.append((pid, sig))
            dead.add(pid)
        r = bgrelay.Relay.__new__(bgrelay.Relay)
        r.sessions, r.log = d, lambda m: None
        with mock.patch.object(bgrelay, 'proc_stat', fake_stat), mock.patch.object(bgrelay, 'descendants', lambda root: [100, 101, 205]), \
                mock.patch.object(bgrelay.os, 'kill', fake_kill):
            self.assertEqual(r.kill_sessions(), 4)
        order = [pid for pid, sig in sent if sig == 15]
        self.assertEqual(order, [900, 100, 101, 205], 'the shell first, then what it started, each after its parent')


if __name__ == '__main__':
    unittest.main()
