"""Tests for the spool framework (bgspool): hostile request files, rate limits, result files, clean-up."""
import importlib.machinery
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace as NS

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
import bgspool  # noqa: E402
from spoolkit import Base, make_spool, stub_actions  # noqa: E402


class SpoolBehaviour(Base):
    def run_spool(self, **over):
        sp, logs = make_spool(self.base, self.actions, **over)
        sp.poll_once(self.qdir())
        return sp, logs

    def test_valid_request_runs_and_result_has_the_documented_shape(self):
        self.req('a1.json')
        self.run_spool()
        r = self.result('a1')
        self.assertEqual({k: r[k] for k in ('id', 'action', 'status', 'detail')}, {'id': 'a1', 'action': 'ping', 'status': 'ok', 'detail': 'did a1'})
        self.assertRegex(r['finished'], r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$')
        self.assertEqual(os.listdir(self.base + '/queue'), [])                       # consumed
        self.assertEqual(len(os.listdir(self.base + '/processed')), 1)               # audit copy kept
        self.assertEqual(oct(os.stat(self.base + '/results/a1.json').st_mode & 0o777), '0o644')

    def test_every_rejection_has_a_reason_and_runs_nothing(self):
        cases = {
            'bad-json.json': ('{nope', 'not valid JSON'),
            'list.json': ('[1]', 'missing or invalid "id"'),
            'noid.json': ('{"action":"ping"}', 'missing or invalid "id"'),
            'mismatch.json': ('{"id":"other","action":"ping"}', 'must equal the file name'),
            'unknown.json': ('{"id":"unknown","action":"rm-rf"}', 'unknown action'),
            'extra.json': ('{"id":"extra","action":"ping","cmd":"id"}', 'unexpected keys: cmd'),
            'weird-id.json': ('{"id":"../x","action":"ping"}', 'missing or invalid "id"'),
        }
        for n, (content, _why) in cases.items():
            self.put(n, content)
        self.run_spool()
        for n, (_c, why) in cases.items():
            r = self.result(n[:-5])
            self.assertEqual(r['status'], 'rejected', n)
            self.assertIn(why, r['detail'], n)
            self.assertIsNone(r['action'], n)
        self.assertEqual(self.calls, [])

    def test_hostile_files_are_discarded_without_being_read(self):
        outside = tempfile.mkdtemp(dir=self.base)
        open(outside + '/secret', 'w').write('{"id":"link","action":"ping"}')
        os.symlink(outside + '/secret', self.base + '/queue/link.json')                # symlink
        self.put('big.json', '{"id":"big","action":"ping","x":"%s"}' % ('A' * 5000))   # too large
        os.mkdir(self.base + '/queue/dir.json')                                        # not a regular file
        os.mkfifo(self.base + '/queue/fifo.json')                                      # would block a naive reader
        for odd in ('.hidden.json', 'no-extension', 'sp ace.json', 'x' * 70 + '.json'):
            self.put(odd, '{}')
        sp, logs = make_spool(self.base, self.actions)
        qfd = self.qdir()
        for n in sorted(os.listdir(qfd)):
            if n == 'dir.json':
                continue                                                               # a directory can't be unlinked as a file
            sp.handle(qfd, n)
        self.assertEqual(self.calls, [])
        self.assertEqual(sorted(os.listdir(self.base + '/results')), [])
        self.assertTrue(any('DISCARD' in l for l in logs))
        self.assertTrue(os.path.exists(outside + '/secret'))                           # the link target is untouched

    def test_one_result_per_id_and_never_overwritten(self):
        self.req('dup.json')
        self.run_spool()
        first = open(self.base + '/results/dup.json').read()
        self.req('dup.json', action='end-root')
        self.run_spool()
        self.assertEqual(open(self.base + '/results/dup.json').read(), first)
        extra = [n for n in os.listdir(self.base + '/results') if n.startswith('dup-dup')]
        self.assertEqual(len(extra), 1)
        self.assertEqual(self.calls, ['dup'])                                          # ran exactly once

    def test_a_malformed_file_cannot_replace_an_existing_result(self):
        """The agent trusts result files: a later broken request with the same id must not overwrite the real outcome."""
        self.req('keep.json')
        self.run_spool()
        first = open(self.base + '/results/keep.json').read()
        for bad in ('{nope', '{"id":"other","action":"ping"}', '{"id":"keep","action":"nope"}', '{"id":"keep","action":"ping","x":1}'):
            self.put('keep.json', bad)
            self.run_spool()
            self.assertEqual(open(self.base + '/results/keep.json').read(), first, bad)
        self.assertEqual(self.result('keep')['status'], 'ok')

    def test_rate_limit_counts_valid_requests_per_rolling_hour(self):
        for i in range(4):
            self.req('r%d.json' % i)
        sp, _ = self.run_spool(requests_per_hour=3)
        self.assertEqual([self.result('r%d' % i)['status'] for i in range(4)], ['ok', 'ok', 'ok', 'rejected'])
        self.assertIn('rate limit: 3 requests/hour', self.result('r3')['detail'])
        sp.history[:] = [t - 3601 for t in sp.history]                                 # an hour later
        self.req('later.json')
        sp.poll_once(self.qfd)
        self.assertEqual(self.result('later')['status'], 'ok')

    def test_read_only_polling_has_its_own_limit_and_never_starves_real_actions(self):
        """`breakglass wait` polls status every few seconds: that must not use up the 30/hour of request/end/cancel."""
        for i in range(10):
            self.req('p%02d.json' % i, action='look')
        self.req('end1.json', action='end-root')
        sp, _ = make_spool(self.base, self.actions, readonly={'look'}, requests_per_hour=2, readonly_per_hour=8)
        qfd = self.qdir()
        sp.poll_once(qfd)                                           # first 20 files: 10 polls + end
        self.assertEqual(sum(self.result('p%02d' % i)['status'] == 'ok' for i in range(10)), 8)
        self.assertIn('rate limit: 8 read-only requests/hour', self.result('p09')['detail'])
        self.assertEqual(self.result('end1')['status'], 'ok')       # the real action was not starved
        self.assertEqual(len(sp.history), 1)

    def test_read_only_polling_leaves_no_audit_copies_but_everything_else_does(self):
        self.req('q1.json', action='look')
        self.req('q2.json', action='end-root')
        self.put('q3.json', '{nope')
        self.put('q4.json', '{"id":"zzz","action":"look"}')                    # read-only name but mismatched id: kept
        self.run_spool(readonly={'look'})
        kept = sorted(n.split('-', 1)[1] for n in os.listdir(self.base + '/processed'))
        self.assertEqual(kept, ['q2.json', 'q3.json', 'q4.json'])

    def test_an_action_that_raises_is_reported_and_does_not_stop_the_daemon(self):
        self.req('b1.json', action='explode')
        self.req('b2.json')
        self.run_spool()
        self.assertEqual(self.result('b1')['status'], 'error')
        self.assertIn('internal error', self.result('b1')['detail'])
        self.assertEqual(self.result('b2')['status'], 'ok')

    def test_actions_only_receive_the_keys_they_allow(self):
        self.req('k1.json', action='request-root', minutes=5, reason='x')
        self.req('k2.json', action='ping', minutes=5)
        self.run_spool()
        self.assertEqual(self.result('k1')['status'], 'ok')
        self.assertEqual(self.result('k2')['status'], 'rejected')

    def test_cleanup_removes_only_expired_files(self):
        sp, _ = make_spool(self.base, self.actions)
        old = time.time() - 40 * 86400
        for d, name in (('results', 'old.json'), ('results', 'new.json'), ('processed', 'old-p'), ('processed', 'new-p')):
            open('%s/%s/%s' % (self.base, d, name), 'w').write('x')
        for d, name in (('results', 'old.json'), ('processed', 'old-p')):
            os.utime('%s/%s/%s' % (self.base, d, name), (old, old))
        sp.cleanup()
        self.assertEqual(sorted(os.listdir(self.base + '/results')), ['new.json'])                  # 7-day TTL
        os.utime(self.base + '/results/new.json', (old, old))
        os.utime(self.base + '/processed/new-p', (time.time() - 10 * 86400,) * 2)
        sp.cleanup()
        self.assertEqual(os.listdir(self.base + '/results'), [])
        self.assertEqual(os.listdir(self.base + '/processed'), ['new-p'])                           # 30-day TTL

    def test_at_most_twenty_files_per_round_and_a_bad_one_does_not_block_the_rest(self):
        for i in range(25):
            self.req('f%02d.json' % i)
        sp, _ = self.run_spool()
        self.assertEqual(len(os.listdir(self.base + '/results')), 20)
        sp.poll_once(self.qfd)
        self.assertEqual(len(os.listdir(self.base + '/results')), 25)

    # ---- a client's temporary file (.tmp-<id>) is not ours until it is renamed to <id>.json

    def age(self, name, seconds):
        t = time.time() - seconds
        os.utime(self.base + '/queue/' + name, (t, t), follow_symlinks=False)

    def test_a_request_being_written_survives_a_poll_and_is_handled_after_its_rename(self):
        # the race: the client has created .tmp-<id>, the daemon polls, the client renames. The rename used to find nothing.
        q = self.base + '/queue/'
        self.put('.tmp-r1', json.dumps({'id': 'r1', 'action': 'ping'}))
        sp, logs = self.run_spool()
        self.assertTrue(os.path.exists(q + '.tmp-r1'))
        self.assertFalse(any('DISCARD' in l for l in logs), logs)
        os.rename(q + '.tmp-r1', q + 'r1.json')
        sp.poll_once(self.qfd)
        self.assertEqual(self.calls, ['r1'])
        self.assertEqual(self.result('r1')['status'], 'ok')

    def test_the_grace_period_is_sixty_seconds(self):
        self.put('.tmp-young', 'x')
        self.put('.tmp-old', 'x')
        self.age('.tmp-young', bgspool.TMP_GRACE - 5)
        self.age('.tmp-old', bgspool.TMP_GRACE + 5)
        self.assertEqual(bgspool.TMP_GRACE, 60)
        sp, logs = self.run_spool()
        self.assertEqual(sorted(os.listdir(self.base + '/queue')), ['.tmp-young'])
        self.assertEqual([l for l in logs if 'DISCARD' in l], ["DISCARD odd filename '.tmp-old'"])

    def test_a_future_modification_time_does_not_keep_a_file_forever(self):
        self.put('.tmp-future', 'x')
        self.age('.tmp-future', -3600)
        self.run_spool()
        self.assertEqual(os.listdir(self.base + '/queue'), [])

    def test_other_odd_names_are_still_discarded_at_once(self):
        for odd in ('.hidden', 'tmp-x', '.tmpx', 'junk.txt', '.tmp'):
            self.put(odd, 'x')
        sp, logs = self.run_spool()
        self.assertEqual(os.listdir(self.base + '/queue'), [])
        self.assertEqual(len([l for l in logs if 'DISCARD' in l]), 5)

    def test_a_temporary_name_that_is_a_link_or_a_fifo_is_never_followed_or_opened(self):
        import threading
        outside = tempfile.mkdtemp(prefix='spool-out-')
        self.addCleanup(shutil.rmtree, outside, True)
        open(outside + '/secret', 'w').write('keep')
        q = self.base + '/queue/'
        os.symlink(outside + '/secret', q + '.tmp-link')
        os.mkfifo(q + '.tmp-fifo')
        sp, logs = make_spool(self.base, self.actions)
        qfd = self.qdir()
        t = threading.Thread(target=sp.poll_once, args=(qfd,), daemon=True)
        t.start()
        t.join(5)
        self.assertFalse(t.is_alive(), 'the poll hung on a FIFO')
        self.assertEqual(sorted(os.listdir(q)), ['.tmp-fifo', '.tmp-link'])                 # young: left alone, not read
        self.age('.tmp-link', 3600)
        self.age('.tmp-fifo', 3600)
        t = threading.Thread(target=sp.poll_once, args=(qfd,), daemon=True)
        t.start()
        t.join(5)
        self.assertFalse(t.is_alive())
        self.assertEqual(os.listdir(q), [])                                                 # stale: removed
        self.assertEqual(open(outside + '/secret').read(), 'keep')                          # the link target is untouched

    def test_files_that_are_being_written_do_not_use_up_the_round(self):
        for i in range(30):
            self.put('.tmp-w%02d' % i, 'x')
        self.req('real.json')
        sp, logs = self.run_spool()
        self.assertEqual(self.calls, ['real'])
        self.assertEqual(len([n for n in os.listdir(self.base + '/queue') if n.startswith('.tmp-')]), 30)
        self.assertFalse(any('DISCARD' in l for l in logs))

    def test_a_flood_of_temporary_files_is_bounded(self):
        n = bgspool.TMP_CHECK_MAX + 30
        for i in range(n):
            self.put('.tmp-f%04d' % i, 'x')
        self.req('real.json')
        sp, logs = self.run_spool()
        left = [x for x in os.listdir(self.base + '/queue') if x.startswith('.tmp-')]
        self.assertEqual(len(left), n - 20, 'beyond the check limit they are discarded, 20 per round, like any odd name')
        sp.poll_once(self.qfd)                                                              # the rest of the flood, then the request
        self.assertEqual(self.calls, ['real'])
        self.assertEqual(len([x for x in os.listdir(self.base + '/queue') if x.startswith('.tmp-')]), bgspool.TMP_CHECK_MAX)

    def test_missing_directories_stop_the_daemon_at_start(self):
        shutil.rmtree(self.base + '/results')
        sp, _ = make_spool(self.base, self.actions)
        with self.assertRaises(SystemExit):
            sp.check_dirs()


if __name__ == '__main__':
    unittest.main()
