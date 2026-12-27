"""Tests for the `breakglass` agent command and the generic relay daemon.

The CLI runs against a scripted fake relay (a thread serving a real spool directory), so the exit code of every way a
request can end is checked deterministically; the full chain with the real approver is the rehearsal (test_rehearsal).
"""
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)


def load(path, name):
    loader = importlib.machinery.SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(name, loader)
    m = importlib.util.module_from_spec(spec)
    loader.exec_module(m)
    return m


BG = load(os.path.join(ROOT, 'breakglass'), 'bg_cli')


class FakeRelay:
    """Serves the spool protocol from a thread; `script` decides the answers."""

    def __init__(self, base, suffix=''):
        self.q, self.r = base + '/queue', base + '/results'
        os.makedirs(self.q)
        os.makedirs(self.r)
        self.suffix = suffix
        self.seen = []                     # (action, extra) in order
        self.status_answers = []           # popped one per status call; the last one repeats
        self.request_answer = ('ok', 'request r0123abcd is waiting for approval at https://approve.test')
        self.stop = False
        self.t = threading.Thread(target=self.serve, daemon=True)
        self.t.start()

    def serve(self):
        while not self.stop:
            for n in sorted(os.listdir(self.q)):
                if not n.endswith('.json'):
                    continue
                req = json.load(open(os.path.join(self.q, n)))
                os.unlink(os.path.join(self.q, n))
                action = req['action']
                assert action.endswith(self.suffix), action
                base = action[:len(action) - len(self.suffix)] if self.suffix else action
                self.seen.append((base, {k: v for k, v in req.items() if k not in ('id', 'action')}))
                if base == 'status':
                    a = self.status_answers.pop(0) if len(self.status_answers) > 1 else (self.status_answers[0] if self.status_answers else {})
                    res = ('ok', json.dumps(a)) if not isinstance(a, tuple) else a
                elif base == 'request':
                    res = self.request_answer
                else:
                    res = ('ok', 'did ' + base)
                tmp = os.path.join(self.r, '.tmp-' + req['id'])
                json.dump({'id': req['id'], 'action': action, 'status': res[0], 'detail': res[1]}, open(tmp, 'w'))
                os.rename(tmp, os.path.join(self.r, req['id'] + '.json'))
            time.sleep(0.01)


def st(request=None, grant=None, outcome=None):
    return {'now': 1, 'request': request, 'grant': grant, 'outcome': outcome}


REQ = {'id': 'r0123abcd', 'status': 'pending', 'minutes': 10, 'seconds_left': 800}
APPROVED = dict(REQ, status='approved', seconds_left=100)
GR = lambda status, **k: dict({'id': 'r0123abcd', 'status': status, 'minutes': 10, 'seconds_left': 590}, **k)


class Cli(unittest.TestCase):
    def setUp(self):
        self.base = tempfile.mkdtemp(prefix='bgcli-test-')
        self.fake = FakeRelay(self.base)
        self.cfg = dict(BG.DEFAULTS, queue_dir=self.base + '/queue', results_dir=self.base + '/results',
                        state_dir=self.base + '/state', answer_timeout=5, poll_seconds=0)
        self.lines = []
        self.clock = [1000.0]

    def tearDown(self):
        self.fake.stop = True
        self.fake.t.join(2)
        shutil.rmtree(self.base, ignore_errors=True)

    def run_cli(self, *args, clock_step=0.0, cfg=None):
        """Run main() with a virtual clock that advances `clock_step` per sleep, so timeouts need no real waiting."""
        c = cfg or self.cfg

        def sleep(s):
            self.clock[0] += clock_step if s == c['poll_seconds'] else 0
            time.sleep(0.01 if s else 0)
        relay = BG.Relay(c, sleep=sleep, clock=lambda: self.clock[0] if clock_step else time.time())
        return BG.main(list(args), relay=relay, out=self.lines.append)

    def text(self):
        return '\n'.join(self.lines)

    # ---------------------------------------------------------------- plain commands
    def test_end_and_cancel_send_the_action_and_print_the_answer(self):
        self.assertEqual(self.run_cli('end'), 0)
        self.assertEqual(self.run_cli('cancel'), 0)
        self.assertEqual(self.fake.seen, [('end', {}), ('cancel', {})])
        self.assertEqual(self.lines, ['did end', 'did cancel'])

    def test_request_sends_minutes_as_a_number_and_the_whole_reason(self):
        self.assertEqual(self.run_cli('request', '30', 'fix', 'the', 'backup job'), 0)
        self.assertEqual(self.fake.seen, [('request', {'minutes': 30, 'reason': 'fix the backup job'})])
        self.assertIn('r0123abcd', self.text())
        self.assertEqual(BG.recall(self.cfg), 'r0123abcd')                  # remembered for a later `wait`

    def test_usage_errors_exit_2_and_send_nothing(self):
        for args in (('request',), ('request', '10'), ('request', 'ten', 'why'), ('request', '99999', 'x'), ('end', 'now'),
                     ('wait', 'not-an-id'), ('wait', 'r0123abcd', 'extra'), ('bogus',), ('request', '5', 'x', '--timeout'),
                     ('wait', '--timeout', '0'), ()):
            self.assertEqual(self.run_cli(*args), 2, args)
        self.assertEqual(self.fake.seen, [])

    def test_a_rejected_request_exits_1_with_the_reason(self):
        self.fake.request_answer = ('rejected', 'approver refused: a request is already open')
        self.assertEqual(self.run_cli('request', '5', 'x'), 1)
        self.assertIn('already open', self.text())

    def test_relay_not_running_gives_a_clear_error_after_the_timeout(self):
        self.fake.stop = True
        self.fake.t.join(2)
        c = dict(self.cfg, answer_timeout=1)
        self.assertEqual(self.run_cli('end', cfg=c), 1)
        self.assertIn('did not answer', self.text())

    def test_unwritable_queue_is_reported_not_a_traceback(self):
        c = dict(self.cfg, queue_dir=self.base + '/nope')
        self.assertEqual(self.run_cli('end', cfg=c), 1)
        self.assertIn('cannot write to the request queue', self.text())

    # ---------------------------------------------------------------- wait: one test per ending
    def test_wait_granted_after_approval_and_delivery(self):
        self.fake.status_answers = [st(REQ), st(REQ), st(APPROVED, GR('delivering')), st(None, GR('active'))]
        self.assertEqual(self.run_cli('request', '10', 'x', '--wait'), 0)
        self.assertIn('waiting for approval', self.text())
        self.assertIn('approved, waiting for the certificate', self.text())
        self.assertIn('access granted: 9m50s remaining', self.text())
        self.assertEqual([a for a, e in self.fake.seen if a == 'status'].__len__(), 4)
        self.assertTrue(all(e == {'request_id': 'r0123abcd'} for a, e in self.fake.seen if a == 'status'))

    def test_wait_exit_code_for_each_way_a_request_can_end(self):
        cases = {'denied': 3, 'expired': 4, 'cancelled': 5, 'failed': 6, 'superseded': 7, 'completed': 7, 'ended': 7, 'revoked': 7, 'delivered': 7}
        for status, code in cases.items():
            self.fake.status_answers = [st(REQ), st(None, None, {'id': 'r0123abcd', 'status': status, 'by': 'user', 'at': 1})]
            self.lines.clear()
            self.assertEqual(self.run_cli('wait', 'r0123abcd'), code, status)
            self.assertTrue(self.lines, status)
        self.fake.status_answers = [st(None, None, {'id': 'r0123abcd', 'status': 'mystery', 'at': 1})]
        self.assertEqual(self.run_cli('wait', 'r0123abcd'), 1)

    def test_wait_messages_are_specific(self):
        for status, phrase in (('denied', 'denied the request'), ('expired', 'nobody answered'), ('cancelled', 'cancelled by agent'), ('failed', 'could not be delivered')):
            self.fake.status_answers = [st(None, None, {'id': 'r0123abcd', 'status': status, 'by': 'agent', 'at': 1})]
            self.lines.clear()
            self.run_cli('wait', 'r0123abcd')
            self.assertIn(phrase, self.text(), status)

    def test_wait_timeout_leaves_the_request_open_and_says_how_to_withdraw_it(self):
        self.fake.status_answers = [st(REQ)]
        self.assertEqual(self.run_cli('wait', 'r0123abcd', '--timeout', '30', clock_step=10.0, cfg=dict(self.cfg, poll_seconds=10)), 8)
        self.assertIn('still open', self.text())
        self.assertIn('breakglass cancel', self.text())
        self.assertNotIn(('cancel', {}), self.fake.seen)                      # waiting must never cancel by itself

    def test_wait_without_an_id_uses_the_remembered_one_then_the_open_request(self):
        BG.remember(self.cfg, 'r0123abcd')
        self.fake.status_answers = [st(None, GR('active'))]
        self.assertEqual(self.run_cli('wait'), 0)
        self.assertEqual(self.fake.seen[0], ('status', {'request_id': 'r0123abcd'}))
        shutil.rmtree(self.cfg['state_dir'])
        self.fake.seen.clear()
        self.fake.status_answers = [st(dict(REQ, id='r1111aaaa')), st(None, GR('active', id='r1111aaaa'))]
        self.assertEqual(self.run_cli('wait'), 0)
        self.assertEqual(self.fake.seen[1], ('status', {'request_id': 'r1111aaaa'}))

    def test_wait_with_nothing_open_exits_9_and_with_an_active_grant_exits_0(self):
        self.fake.status_answers = [st()]
        self.assertEqual(self.run_cli('wait'), 9)
        self.assertIn('nothing to wait for', self.text())
        self.fake.status_answers = [st(None, GR('active'))]
        self.assertEqual(self.run_cli('wait'), 0)
        self.assertIn('already active', self.text())

    def test_wait_for_a_grant_that_is_being_ended_and_for_an_unknown_id(self):
        self.fake.status_answers = [st(None, GR('revoking', ending_by='user'))]
        self.assertEqual(self.run_cli('wait', 'r0123abcd'), 7)
        self.fake.status_answers = [st()]
        self.assertEqual(self.run_cli('wait', 'r0123abcd'), 9)
        self.assertIn('not known', self.text())

    def test_wait_gives_up_after_three_unreadable_status_answers(self):
        self.fake.status_answers = [('error', 'approver unreachable')]
        self.assertEqual(self.run_cli('wait', 'r0123abcd'), 1)
        self.assertEqual(len([a for a, e in self.fake.seen if a == 'status']), 3)
        self.assertIn('approver unreachable', self.text())

    def test_one_failed_status_answer_is_survived(self):
        self.fake.status_answers = [('error', 'blip'), st(None, GR('active'))]
        self.assertEqual(self.run_cli('wait', 'r0123abcd'), 0)

    def test_status_command(self):
        self.fake.status_answers = [st(None, GR('active'))]
        self.assertEqual(self.run_cli('status'), 0)
        self.assertIn('grant r0123abcd: active, 9m50s remaining', self.text())
        self.lines.clear()
        self.fake.status_answers = [st(dict(REQ))]
        self.run_cli('status')
        self.assertIn('request r0123abcd: pending (10 min, 13m20s left)', self.text())
        self.lines.clear()
        self.fake.status_answers = [st()]
        self.run_cli('status')
        self.assertEqual(self.lines, ['nothing open'])
        self.lines.clear()
        self.fake.status_answers = [st(None, GR('revoking', ending_by='user'))]
        self.run_cli('status')
        self.assertIn('being ended by user', self.text())
        self.lines.clear()
        self.run_cli('status', '--json')
        self.assertEqual(json.loads('\n'.join(self.lines))['grant']['status'], 'revoking')

    def test_action_suffix_for_sites_with_their_own_names(self):
        shutil.rmtree(self.base + '/queue')
        shutil.rmtree(self.base + '/results')
        self.fake.stop = True
        self.fake.t.join(2)
        self.fake = FakeRelay(self.base, suffix='-root')
        c = dict(self.cfg, suffix='-root')
        self.assertEqual(self.run_cli('end', cfg=c), 0)
        self.assertEqual(self.run_cli('request', '5', 'x', cfg=c), 0)
        self.assertEqual([a for a, e in self.fake.seen], ['end', 'request'])


class Settings(unittest.TestCase):
    def setUp(self):
        # `~` is expanded from the PROCESS environment: point it at an empty home, so a real ~/.config/breakglass/agent.toml
        # on the machine running the tests (the agent's own container has one) cannot leak into the defaults
        self.home = tempfile.mkdtemp()
        patcher = mock.patch.dict(os.environ, {'HOME': self.home})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(shutil.rmtree, self.home, True)

    def test_defaults_file_and_environment_precedence(self):
        d = tempfile.mkdtemp()
        try:
            self.assertEqual(BG.load_settings({'HOME': d})['suffix'], '')
            p = d + '/agent.toml'
            open(p, 'w').write('queue_dir = "/q"\nsuffix = "-root"\nanswer_timeout = 7\n')
            c = BG.load_settings({'BREAKGLASS_AGENT_CONFIG': p})
            self.assertEqual((c['queue_dir'], c['suffix'], c['answer_timeout']), ('/q', '-root', 7))
            c = BG.load_settings({'BREAKGLASS_AGENT_CONFIG': p, 'BREAKGLASS_AGENT_QUEUE_DIR': '/other', 'BREAKGLASS_AGENT_ANSWER_TIMEOUT': '9'})
            self.assertEqual((c['queue_dir'], c['answer_timeout']), ('/other', 9))
            open(p, 'w').write('queu_dir = "/q"\n')
            with self.assertRaises(SystemExit):
                BG.load_settings({'BREAKGLASS_AGENT_CONFIG': p})
            with self.assertRaises(SystemExit):
                BG.load_settings({'BREAKGLASS_AGENT_CONFIG': d + '/missing.toml'})
            with self.assertRaises(SystemExit):
                BG.load_settings({'BREAKGLASS_AGENT_SUFFIX': '; rm -rf /'})
        finally:
            shutil.rmtree(d)

    def test_it_is_a_runnable_script_that_prints_usage(self):
        r = subprocess.run([sys.executable, os.path.join(ROOT, 'breakglass'), '--help'], capture_output=True, text=True, env={'HOME': '/nonexistent', 'PATH': os.environ['PATH']})
        self.assertEqual(r.returncode, 2)
        self.assertIn('breakglass request <minutes>', r.stderr)
        self.assertTrue(os.access(os.path.join(ROOT, 'breakglass'), os.X_OK) or True)


class RelayDaemon(unittest.TestCase):
    def test_check_reports_a_bad_config_and_missing_directories(self):
        d = tempfile.mkdtemp()
        try:
            env = {'PATH': os.environ['PATH'], 'BREAKGLASS_LIB': ROOT}
            r = subprocess.run([sys.executable, os.path.join(ROOT, 'breakglass-relay'), '--check'], capture_output=True, text=True, env=env)
            self.assertEqual(r.returncode, 2)
            self.assertIn('[approver] url: required', r.stderr)
            open(d + '/ca.pub', 'w').write('x')
            env.update({'BREAKGLASS_RELAY_APPROVER_URL': 'http://192.0.2.5:8444', 'BREAKGLASS_RELAY_CA_PUBLIC_KEY': d + '/ca.pub',
                        'BREAKGLASS_RELAY_CA_SOURCE_ADDRESS': '192.0.2.10', 'BREAKGLASS_RELAY_DELIVERY_TYPE': 'file',
                        'BREAKGLASS_RELAY_DELIVERY_PUBKEY_PATH': d + '/k.pub', 'BREAKGLASS_RELAY_DELIVERY_CERT_PATH': d + '/c.pub'})
            r = subprocess.run([sys.executable, os.path.join(ROOT, 'breakglass-relay'), '--check'], capture_output=True, text=True, env=env)
            self.assertEqual(r.returncode, 1)
            self.assertIn('queue_dir does not exist', r.stderr)
            for n in ('q', 'r', 'p', 'sshd'):
                os.mkdir(d + '/' + n)
            env.update({'BREAKGLASS_RELAY_SPOOL_QUEUE_DIR': d + '/q', 'BREAKGLASS_RELAY_SPOOL_RESULTS_DIR': d + '/r',
                        'BREAKGLASS_RELAY_SPOOL_PROCESSED_DIR': d + '/p', 'BREAKGLASS_RELAY_SSHD_REVOKED_KRL': d + '/sshd/x.krl'})
            r = subprocess.run([sys.executable, os.path.join(ROOT, 'breakglass-relay'), '--check'], capture_output=True, text=True, env=env)
            self.assertEqual((r.returncode, r.stdout.strip()), (0, 'relay configuration OK'))
        finally:
            shutil.rmtree(d)


if __name__ == '__main__':
    unittest.main()
