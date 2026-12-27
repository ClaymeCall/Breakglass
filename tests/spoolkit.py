"""Shared helpers of the spool tests: scripted actions, a Spool on temporary directories, a base test case."""
import json
import os
import shutil
import sys
import tempfile
import unittest
from types import SimpleNamespace as NS

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import bgspool  # noqa: E402


def stub_actions():
    calls = []

    def ok(req):
        calls.append(req['id'])
        return 'ok', 'did ' + req['id']

    def boom(req):
        raise RuntimeError('kaboom')
    return calls, {'ping': (ok, set()), 'look': (ok, {'request_id'}), 'request-root': (ok, {'minutes', 'reason'}), 'end-root': (ok, set()), 'explode': (boom, set())}


def make_spool(base, actions, readonly=(), **over):
    s = dict(queue_dir=base + '/queue', results_dir=base + '/results', processed_dir=base + '/processed', readonly_per_hour=1200,
             poll_ms=100, max_bytes=4096, requests_per_hour=30, result_ttl_days=7, processed_ttl_days=30)
    s.update(over)
    logs = []
    return bgspool.Spool(NS(spool=NS(**s)), actions, logs.append, readonly=readonly), logs


class Base(unittest.TestCase):
    def setUp(self):
        self.base = tempfile.mkdtemp(prefix='spool-test-')
        for d in ('queue', 'results', 'processed'):
            os.mkdir(self.base + '/' + d)
        self.calls, self.actions = stub_actions()
        self.qfd = None

    def tearDown(self):
        if self.qfd is not None:
            os.close(self.qfd)
        shutil.rmtree(self.base, ignore_errors=True)

    def put(self, name, content, mode='w'):
        with open(self.base + '/queue/' + name, mode) as f:
            f.write(content)

    def req(self, name, **kw):
        body = {'id': name[:-5], 'action': 'ping'}
        body.update(kw)
        self.put(name, json.dumps(body))

    def result(self, rid):
        p = '%s/results/%s.json' % (self.base, rid)
        return json.load(open(p)) if os.path.exists(p) else None

    def qdir(self):
        self.qfd = os.open(self.base + '/queue', os.O_RDONLY | os.O_DIRECTORY)
        return self.qfd
