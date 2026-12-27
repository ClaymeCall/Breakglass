"""Tests for bghistory: the permanent JSON-lines record (ADR 0034)."""
import json
import os
import shutil
import stat
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import bghistory  # noqa: E402

DAY = 86400
T0 = 1_800_000_000


def row(i, status='completed', reason=None, at=None, **kw):
    r = {'id': 'r%08x' % i, 'status': status, 'by': 'user', 'minutes': 10, 'reason': reason or 'work %d' % i,
         'cert_id': 'bg-20261226T000000-work_%d' % i, 'created': (at or T0 + i * 60) - 100, 'at': at or T0 + i * 60}
    r.update(kw)
    return r


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix='hist-test-')
        self.path = self.d + '/data/history.jsonl'
        self.logs = []
        self.h = bghistory.History(self.path, self.logs.append)

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def lines(self):
        return open(self.path, 'rb').read().split(b'\n')


class Writing(Base):
    def test_append_creates_a_private_file_and_one_line_per_row(self):
        self.assertTrue(self.h.append(row(1)))
        self.assertTrue(self.h.append(row(2, 'denied')))
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        raw = open(self.path, 'rb').read()
        self.assertEqual(raw.count(b'\n'), 2)
        self.assertEqual([json.loads(l)['status'] for l in raw.splitlines()], ['completed', 'denied'])

    def test_only_known_fields_are_persisted(self):
        r = row(1)
        r.update(cert='ssh-ed25519-cert-v01@openssh.com SECRET', pubkey='ssh-ed25519 AAAA', fp='SHA256:x', extra={'a': 1})
        self.h.append(r)
        stored = json.loads(self.lines()[0])
        self.assertEqual(set(stored), set(bghistory.FIELDS))
        self.assertNotIn(b'SECRET', open(self.path, 'rb').read())

    def test_malformed_rows_are_refused_not_written(self):
        for bad in (None, 'x', [], {}, row(1, id='../etc/passwd'), row(1, id=''), row(1, id='a b'), dict(row(1), at='soon'), dict(row(1), at=True),
                    row(1, status=5), dict(row(1), id=7)):
            self.assertFalse(self.h.append(bad), bad)
        self.assertFalse(os.path.exists(self.path))
        self.assertEqual(len([l for l in self.logs if 'refused' in l]), 11)

    def test_wrongly_typed_optional_fields_are_dropped(self):
        self.h.append(row(1, minutes='ten', created=True, by=5, cert_id=[1]))
        stored = json.loads(self.lines()[0])
        self.assertTrue(all(k not in stored for k in ('minutes', 'created', 'by', 'cert_id')))

    def test_a_torn_last_line_is_never_glued_to_the_next_row(self):
        self.h.append(row(1))
        with open(self.path, 'ab') as f:
            f.write(b'{"id":"r0000000a","status":"compl')            # a crash in the middle of a write
        self.h.append(row(2))
        res = self.h.query()
        self.assertEqual([r['id'] for r in res['rows']], ['r00000002', 'r00000001'])
        self.assertEqual(res['bad_lines'], 1)

    def test_an_unwritable_location_is_reported_and_not_raised(self):
        open(self.d + '/blocker', 'w').write('x')
        h = bghistory.History(self.d + '/blocker/history.jsonl', self.logs.append)
        self.assertFalse(h.append(row(1)))
        self.assertTrue(any('HISTORY WRITE FAILED' in l for l in self.logs))

    def test_a_symlink_in_place_of_the_file_is_not_followed(self):
        os.makedirs(self.d + '/data')
        open(self.d + '/victim', 'w').write('keep\n')
        os.symlink(self.d + '/victim', self.path)
        self.assertFalse(self.h.append(row(1)))
        self.assertEqual(open(self.d + '/victim').read(), 'keep\n')

    def test_concurrent_appends_produce_only_whole_lines(self):
        def work(k):
            for i in range(25):
                self.h.append(row(k * 100 + i))
        ts = [threading.Thread(target=work, args=(k,)) for k in range(8)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        res = self.h.query(per=50)
        self.assertEqual((res['all'], res['bad_lines']), (200, 0))


class Reading(Base):
    def test_newest_first_and_last_line_of_an_id_wins(self):
        self.h.append(row(1, 'completed', at=T0 + 10))
        self.h.append(row(2, 'denied', at=T0 + 30))
        self.h.append(row(1, 'revoked', at=T0 + 20))                  # a correction for request 1
        res = self.h.query()
        self.assertEqual([(r['id'], r['status']) for r in res['rows']], [('r00000002', 'denied'), ('r00000001', 'revoked')])
        self.assertEqual(res['all'], 2)

    def test_missing_or_empty_file_is_an_empty_history(self):
        self.assertEqual(self.h.query(), {'rows': [], 'total': 0, 'page': 1, 'pages': 1, 'per': 20, 'bad_lines': 0, 'all': 0})
        os.makedirs(self.d + '/data')
        open(self.path, 'w').close()
        self.assertEqual(self.h.query()['total'], 0)

    def test_garbage_lines_are_skipped_and_counted(self):
        os.makedirs(self.d + '/data')
        good = json.dumps(row(1))
        with open(self.path, 'wb') as f:
            f.write(b'\n'.join([good.encode(), b'not json', b'[1,2]', b'{"id":"x"}', b'\xff\xfe\x00', b'[' * 100000, b'null', b'', good.encode().replace(b'r00000001', b'r00000002')]) + b'\n')
        res = self.h.query()
        self.assertEqual((res['all'], res['bad_lines']), (2, 6))

    def test_the_cache_follows_the_file(self):
        self.h.append(row(1))
        self.assertEqual(self.h.query()['all'], 1)
        self.h.append(row(2))
        self.assertEqual(self.h.query()['all'], 2)                    # appended: seen
        os.replace(self.path, self.path + '.old')                      # rotated by hand: a new, empty file is fine
        self.assertEqual(self.h.query()['all'], 0)
        self.h.append(row(3))
        self.assertEqual([r['id'] for r in self.h.query()['rows']], ['r00000003'])

    def test_status_filters_single_and_groups(self):
        for i, st in enumerate(bghistory.FINAL_STATUSES):
            self.h.append(row(i, st))
        self.assertEqual({r['status'] for r in self.h.query(status='denied')['rows']}, {'denied'})
        self.assertEqual({r['status'] for r in self.h.query(status='granted')['rows']}, set(bghistory.GRANTED))
        self.assertEqual({r['status'] for r in self.h.query(status='notgranted')['rows']}, set(bghistory.NOT_GRANTED))
        self.assertEqual(self.h.query(status='granted')['total'] + self.h.query(status='notgranted')['total'], len(bghistory.FINAL_STATUSES))
        self.assertEqual(self.h.query(status=None)['total'], len(bghistory.FINAL_STATUSES))

    def test_text_search_is_case_insensitive_substring_of_the_reason_only(self):
        self.h.append(row(1, reason='Paperless mail repair'))
        self.h.append(row(2, reason='restart caddy', cert_id='bg-paperless-secret-id'))
        self.assertEqual([r['id'] for r in self.h.query(q='PAPERLESS')['rows']], ['r00000001'])
        self.assertEqual(self.h.query(q='mail rep')['total'], 1)
        self.assertEqual(self.h.query(q='no such thing')['total'], 0)
        self.assertEqual(self.h.query(q='%')['total'], 0)             # not a wildcard

    def test_date_range_is_inclusive_on_both_ends(self):
        for i, at in enumerate((T0, T0 + DAY, T0 + 2 * DAY, T0 + 3 * DAY)):
            self.h.append(row(i, at=at))
        ids = lambda **k: sorted(r['id'] for r in self.h.query(**k)['rows'])
        self.assertEqual(ids(since=T0 + DAY, until=T0 + 2 * DAY), ['r00000001', 'r00000002'])
        self.assertEqual(ids(since=T0 + DAY + 1), ['r00000002', 'r00000003'])
        self.assertEqual(ids(until=T0), ['r00000000'])
        self.assertEqual(ids(since=T0 + 5 * DAY), [])

    def test_filters_combine(self):
        self.h.append(row(1, 'denied', 'restart caddy', at=T0))
        self.h.append(row(2, 'ended', 'restart caddy', at=T0 + DAY))
        self.h.append(row(3, 'ended', 'fix backup', at=T0 + DAY))
        res = self.h.query(status='granted', q='caddy', since=T0 + 100)
        self.assertEqual([r['id'] for r in res['rows']], ['r00000002'])

    def test_pagination_edges(self):
        for i in range(23):
            self.h.append(row(i))
        r1, r3 = self.h.query(per=10, page=1), self.h.query(per=10, page=3)
        self.assertEqual((r1['pages'], r1['total'], len(r1['rows']), len(r3['rows'])), (3, 23, 10, 3))
        self.assertEqual(self.h.query(per=10, page=99)['page'], 3)                       # past the end: the last page
        self.assertEqual(self.h.query(per=10, page=0)['page'], 1)
        seen = [r['id'] for p in (1, 2, 3) for r in self.h.query(per=10, page=p)['rows']]
        self.assertEqual(len(seen), len(set(seen)))                                     # no row twice, none missing
        self.assertEqual(len(seen), 23)
        self.assertEqual(self.h.query(status='denied')['pages'], 1)                      # empty result: one (empty) page

    def test_a_hundred_thousand_rows_still_answer_quickly(self):
        os.makedirs(self.d + '/data')
        with open(self.path, 'w') as f:
            for i in range(100_000):
                f.write(json.dumps(row(i, 'denied' if i % 7 == 0 else 'ended', 'work item %d on host-%d' % (i, i % 50))) + '\n')
        t = time.time()
        self.assertEqual(self.h.query()['all'], 100_000)                  # first call parses the file
        first = time.time() - t
        t = time.time()
        res = self.h.query(status='denied', q='host-7', page=2)
        again = time.time() - t
        self.assertGreater(res['total'], 0)
        self.assertLess(first, 6.0, 'parsing 100,000 rows')
        self.assertLess(again, 1.0, 'a filtered page from the cache')

    def test_download_snapshot_is_exactly_the_bytes_present_when_taken(self):
        self.h.append(row(1))
        f, size = self.h.snapshot()
        self.h.append(row(2))                                              # appended after the snapshot
        with f:
            self.assertEqual(len(f.read(size)), size)
        self.assertEqual(self.h.snapshot()[1], len(open(self.path, 'rb').read()))
        self.assertEqual(bghistory.History(self.d + '/none.jsonl').snapshot(), (None, 0))


class Backfill(Base):
    def test_final_rows_are_written_once_and_the_live_grant_is_left_alone(self):
        live = [row(1, 'ended'), row(2, 'denied'), row(3, 'delivered'), row(4, 'delivered')]
        self.assertEqual(self.h.backfill(live, exclude_ids={'r00000004'}), 3)
        res = self.h.query(per=50)
        by_id = {r['id']: r['status'] for r in res['rows']}
        self.assertEqual(by_id, {'r00000001': 'ended', 'r00000002': 'denied', 'r00000003': 'completed'})   # old 'delivered' = finished
        self.assertNotIn('r00000004', by_id)                                # the grant that is still running
        self.assertEqual(self.h.backfill(live, exclude_ids={'r00000004'}), 0)  # idempotent
        self.assertEqual(open(self.path, 'rb').read().count(b'\n'), 3)

    def test_backfill_skips_malformed_rows(self):
        self.assertEqual(self.h.backfill([{'id': '../x', 'status': 'ended', 'at': 1}, 'junk', None, row(1)]), 1)


class Query(unittest.TestCase):
    def test_valid_queries(self):
        kw = bghistory.parse_query('status=granted&q=caddy+restart&from=100&to=200&page=2&per=5')
        self.assertEqual(kw, {'status': 'granted', 'q': 'caddy restart', 'since': 100, 'until': 200, 'page': 2, 'per': 5})
        self.assertEqual(bghistory.parse_query(''), {'status': None, 'q': None, 'since': None, 'until': None, 'page': 1, 'per': 20})
        self.assertEqual(bghistory.parse_query('status=&q=&from=')['status'], None)
        self.assertEqual(bghistory.parse_query('q=%C3%A9t%C3%A9')['q'], '\u00e9t\u00e9')

    def test_invalid_queries_are_refused_with_a_reason(self):
        bad = ['status=rm', 'status=GRANTED', 'status=delivered', 'page=0', 'page=-1', 'page=abc', 'page=1.5', 'per=4', 'per=51', 'per=x',
               'from=-5', 'from=yesterday', 'from=99999999999999', 'from=20&to=10', 'q=' + 'a' * 101, 'q=a%00b', 'q=a%0Ab',
               'sql=1', 'status=denied&status=ended', 'page=1&page=2', 'from=1e3']
        for qs in bad:
            with self.assertRaises(ValueError, msg=qs):
                bghistory.parse_query(qs)

    def test_the_longest_allowed_search_text_is_accepted(self):
        self.assertEqual(len(bghistory.parse_query('q=' + 'a' * 100)['q']), 100)


if __name__ == '__main__':
    unittest.main()
