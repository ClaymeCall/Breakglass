"""Tests for approver.py (state machine + HTTP layer). Run with the approver's python (needs `webauthn`):

    /opt/approver-venv/bin/python -m unittest discover -s tests -v

WebAuthn assertion checking is not exercised here (needs an authenticator): `approver.grant()` is called directly,
which is exactly what /api/approve/verify does after a verified assertion.
"""
import importlib.util
import json
import os
import re
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp(prefix='approver-test-')
os.environ.pop('BREAKGLASS_CONFIG', None)
os.environ.update({
    'BREAKGLASS_PATHS_STATE_DIR': TMP,
    'BREAKGLASS_WEB_RP_ID': 'approve.test', 'BREAKGLASS_WEB_ORIGIN': 'https://approve.test',
    'BREAKGLASS_CA_SOURCE_ADDRESS': '192.0.2.10',
    'BREAKGLASS_INSTANCE_PRODUCT': 'Example Gate', 'BREAKGLASS_INSTANCE_AGENT': 'Robot',
    'BREAKGLASS_INSTANCE_TARGET': 'box-1', 'BREAKGLASS_INSTANCE_ACCESS': 'root',
})

spec = importlib.util.spec_from_file_location('approver', os.path.join(HERE, '..', 'approver.py'))
A = importlib.util.module_from_spec(spec)
spec.loader.exec_module(A)

os.makedirs(TMP + '/ca')
os.makedirs(TMP + '/data')
subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-f', TMP + '/ca/ca_key'], check=True)
subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-f', TMP + '/agentkey'], check=True)
PUB = open(TMP + '/agentkey.pub').read().strip()


class Clock:
    t = 1_800_000_000.0

    @classmethod
    def now(cls):
        return cls.t


A.now = Clock.now


def fresh():
    Clock.t = 1_800_000_000.0
    A.RELAY_SEEN[0] = None
    if os.path.exists(A.STATE):
        os.unlink(A.STATE)
    return A.load()


def open_request(s, minutes=30, reason='test work'):
    code, out = A.Internal.post(FakeInternal(), '/internal/request', {'minutes': minutes, 'reason': reason, 'pubkey': PUB}, s)
    assert code == 200, out
    return s['pending']


class FakeInternal:
    """post() handlers only use self for nothing; a bare object is enough."""


def internal(s, path, d=None):
    return A.Internal.post(FakeInternal(), path, d or {}, s)


def approve(s):
    p = s['pending']
    A.grant(s, p)
    return p


def deliver(s):
    p = s['pending']
    assert internal(s, '/internal/delivered', {'id': p['id']})[0] == 200


A.notify_async = lambda *a, **k: None


class StateMachine(unittest.TestCase):
    def test_cancel_pending_by_agent(self):
        s = fresh()
        p = open_request(s)
        code, out = internal(s, '/internal/cancel')
        self.assertEqual((code, out['was']), (200, 'pending'))
        self.assertIsNone(s['pending'])
        self.assertEqual(s['history'][-1]['status'], 'cancelled')
        self.assertEqual(s['history'][-1]['by'], 'agent')
        self.assertEqual(s['history'][-1]['id'], p['id'])
        self.assertEqual(s['revocations'], [])          # nothing was signed
        open_request(s)                                   # slot is free again

    def test_cancel_with_nothing_open(self):
        s = fresh()
        self.assertEqual(internal(s, '/internal/cancel')[0], 409)
        self.assertEqual(internal(s, '/internal/end')[0], 409)

    def test_cancel_delivering_revokes_certificate(self):
        s = fresh()
        open_request(s)
        approve(s)
        self.assertEqual(s['active']['status'], 'delivering')
        cid = s['active']['cert_id']
        code, out = A.Public.post(FakeInternal(), '/api/cancel', {'id': s['pending']['id']}, s)
        self.assertEqual((code, out['was']), (200, 'delivering'))
        self.assertIsNone(s['pending'])
        self.assertIsNone(s['active'])
        self.assertEqual([r['cert_id'] for r in s['revocations']], [cid])
        self.assertFalse(s['revocations'][0]['kill'])
        self.assertEqual(s['history'][-1]['status'], 'cancelled')
        self.assertEqual(s['history'][-1]['by'], 'user')
        open_request(s)

    def test_cancel_endpoint_refuses_when_not_delivering(self):
        s = fresh()
        p = open_request(s)
        self.assertEqual(A.Public.post(FakeInternal(), '/api/cancel', {'id': p['id']}, s)[0], 409)

    def test_stuck_delivery_times_out_and_unblocks(self):
        s = fresh()
        open_request(s)
        approve(s)
        cid = s['active']['cert_id']
        Clock.t += A.DELIVER_TTL - 1
        self.assertFalse(A.expire(s))
        self.assertEqual(s['pending']['status'], 'approved')
        Clock.t += 2
        self.assertTrue(A.expire(s))
        self.assertIsNone(s['pending'])
        self.assertIsNone(s['active'])
        self.assertEqual(s['history'][-1]['status'], 'failed')
        self.assertEqual([r['cert_id'] for r in s['revocations']], [cid])
        open_request(s)                                   # the old bug: this used to stay blocked forever

    def test_delivered_then_revoke_by_user(self):
        s = fresh()
        open_request(s)
        p = approve(s)
        deliver(s)
        self.assertEqual(s['active']['status'], 'active')
        self.assertEqual(s['history'][-1]['status'], 'delivered')
        code, out = A.Public.post(FakeInternal(), '/api/revoke', {'id': p['id']}, s)
        self.assertEqual((code, out['was']), (200, 'active'))
        self.assertEqual(s['active']['status'], 'revoking')          # not gone until the relay confirms
        r = s['revocations'][0]
        self.assertTrue(r['kill'])
        self.assertFalse(r['applied'])
        self.assertFalse(A.view(s)['active']['enforced'])
        # idempotent
        self.assertEqual(A.Public.post(FakeInternal(), '/api/revoke', {'id': p['id']}, s)[1]['was'], 'revoking')
        self.assertEqual(len(s['revocations']), 1)
        # the relay confirms
        self.assertEqual(internal(s, '/internal/revocations/applied', {'cert_ids': [r['cert_id']]})[0], 200)
        self.assertIsNone(s['active'])
        self.assertEqual(s['history'][-1]['status'], 'revoked')
        self.assertEqual(s['history'][-1]['by'], 'user')
        self.assertEqual(len([h for h in s['history'] if h['id'] == p['id']]), 1)   # one row per request
        self.assertTrue(s['revocations'][0]['applied'])

    def test_end_by_agent(self):
        s = fresh()
        open_request(s)
        approve(s)
        deliver(s)
        code, out = internal(s, '/internal/end')
        self.assertEqual((code, out['was']), (200, 'active'))
        self.assertEqual(s['active']['revoke']['by'], 'agent')
        internal(s, '/internal/revocations/applied', {'cert_ids': [s['active']['cert_id']]})
        self.assertEqual(s['history'][-1]['status'], 'ended')
        self.assertEqual(s['history'][-1]['by'], 'agent')

    def test_end_while_delivering_cancels(self):
        s = fresh()
        open_request(s)
        approve(s)
        code, out = internal(s, '/internal/end')
        self.assertEqual((code, out['was']), (200, 'delivering'))
        self.assertIsNone(s['active'])
        self.assertEqual(len(s['revocations']), 1)

    def test_revoke_wrong_id_refused(self):
        s = fresh()
        open_request(s)
        approve(s)
        deliver(s)
        self.assertEqual(A.Public.post(FakeInternal(), '/api/revoke', {'id': 'nope'}, s)[0], 409)
        self.assertEqual(s['active']['status'], 'active')

    def test_natural_expiry_completes_and_prunes_revocations(self):
        s = fresh()
        open_request(s, minutes=5)
        approve(s)
        deliver(s)
        Clock.t += 5 * 60 + 1
        A.expire(s)
        self.assertIsNone(s['active'])
        self.assertEqual(s['history'][-1]['status'], 'completed')
        A.add_revocation(s, 'old-cert', Clock.t - 10, 'user', True, 'revoked')
        Clock.t += A.REVOKE_KEEP + 11
        A.expire(s)
        self.assertEqual(s['revocations'], [])

    def test_unanswered_request_expires(self):
        s = fresh()
        open_request(s)
        Clock.t += A.PENDING_TTL + 1
        A.expire(s)
        self.assertIsNone(s['pending'])
        self.assertEqual(s['history'][-1]['status'], 'expired')

    def test_new_grant_supersedes_previous(self):
        s = fresh()
        open_request(s)
        first = approve(s)
        deliver(s)
        first_cert = s['active']['cert_id']
        Clock.t += 5
        open_request(s, reason='second job')
        approve(s)
        self.assertNotEqual(s['active']['cert_id'], first_cert)
        rev = [r for r in s['revocations'] if r['cert_id'] == first_cert]
        self.assertEqual(len(rev), 1)
        self.assertFalse(rev[0]['kill'])                               # running work is not killed
        self.assertEqual([h for h in s['history'] if h['id'] == first['id']][0]['status'], 'superseded')

    def test_actor_liveness_and_view_shape(self):
        s = fresh()
        v = A.view(s)
        self.assertFalse(v['relay']['online'])
        A.RELAY_SEEN[0] = Clock.t - 5
        self.assertTrue(A.view(s)['relay']['online'])
        A.RELAY_SEEN[0] = Clock.t - 60
        self.assertFalse(A.view(s)['relay']['online'])
        for k in ('now', 'credentials', 'keys', 'pending', 'active', 'history', 'policy', 'relay', 'names'):
            self.assertIn(k, v)
        self.assertNotIn('pubkey', json.dumps(v))
        self.assertNotIn('"cert"', json.dumps(v))

    def test_view_never_leaks_certificate_or_keys(self):
        s = fresh()
        s['credentials'].append({'id': 'AAA', 'pub': 'SECRETPUB', 'count': 1, 'name': 'Key One', 'added': 5})
        open_request(s)
        approve(s)
        out = json.dumps(A.view(s))
        self.assertNotIn('SECRETPUB', out)
        self.assertNotIn('ssh-ed25519-cert', out)
        self.assertIn('Key One', out)

    def test_history_is_bounded(self):
        s = fresh()
        for i in range(40):
            A.record(s, {'id': 'x%d' % i, 'minutes': 1, 'reason': 'r'}, 'denied')
        A.save(s)
        self.assertEqual(len(A.load()['history']), A.HISTORY_KEEP)

    def test_loads_legacy_state(self):
        legacy = {'credentials': [], 'pending': None, 'history': [{'id': 'r1', 'status': 'delivered', 'minutes': 5,
                  'reason': 'old', 'cert_id': 'c', 'at': 1}], 'reqtimes': [], 'chal': {},
                  'active': {'id': 'r1', 'cert_id': 'c', 'minutes': 5, 'reason': 'old', 'started': 1,
                             'expires': 2 ** 40, 'status': 'active'}}
        json.dump(legacy, open(A.STATE, 'w'))
        s = A.load()
        self.assertEqual(s['revocations'], [])
        self.assertEqual(A.view(s)['active']['status'], 'active')
        self.assertEqual(A.end_grant(s, 'user')[0], 200)               # legacy grant can be revoked too
        A.mark_applied(s, {'c'})
        self.assertEqual(s['history'][-1]['status'], 'revoked')


class Http(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pub = ThreadingHTTPServer(('127.0.0.1', 0), A.Public)
        cls.int = ThreadingHTTPServer(('127.0.0.1', 0), A.Internal)
        for srv in (cls.pub, cls.int):
            threading.Thread(target=srv.serve_forever, daemon=True).start()
        cls.P = 'http://127.0.0.1:%d' % cls.pub.server_address[1]
        cls.I = 'http://127.0.0.1:%d' % cls.int.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.pub.shutdown()
        cls.int.shutdown()

    def setUp(self):
        fresh()

    def call(self, base, path, body=None, headers=None, method=None):
        h = {'Content-Type': 'application/json'}
        h.update(headers or {})
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(base + path, data=data, headers=h, method=method or ('POST' if data is not None else 'GET'))
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, r.read(), dict(r.headers)
        except urllib.error.HTTPError as e:
            return e.code, e.read(), dict(e.headers)

    def j(self, base, path, body=None, **kw):
        c, b, _ = self.call(base, path, body, **kw)
        return c, json.loads(b)

    def test_end_to_end_over_http(self):
        A.now = __import__('time').time          # real clock for the server threads
        try:
            c, out = self.j(self.I, '/internal/request', {'minutes': 10, 'reason': 'http test', 'pubkey': PUB})
            self.assertEqual(c, 200)
            rid = out['id']
            st = self.j(self.P, '/api/state')[1]
            self.assertEqual(st['pending']['id'], rid)
            self.assertEqual(self.j(self.I, '/internal/cancel', {})[0], 200)
            self.assertIsNone(self.j(self.P, '/api/state')[1]['pending'])
            self.assertEqual(self.j(self.I, '/internal/end', {})[0], 409)
            self.assertTrue(self.j(self.P, '/api/state')[1]['relay']['online'])
        finally:
            A.now = Clock.now

    def test_status_endpoint_for_the_agent_over_http(self):
        A.now = __import__('time').time
        try:
            c, st = self.j(self.I, '/internal/status')
            self.assertEqual((c, st['request'], st['grant'], st['outcome']), (200, None, None, None))
            rid = self.j(self.I, '/internal/request', {'minutes': 10, 'reason': 'status test', 'pubkey': PUB})[1]['id']
            st = self.j(self.I, '/internal/status?id=' + rid)[1]
            self.assertEqual((st['request']['id'], st['request']['status'], st['request']['minutes']), (rid, 'pending', 10))
            self.assertGreater(st['request']['seconds_left'], 0)
            self.assertIsNone(st['outcome'])                                 # still open: no outcome yet
            self.assertEqual(self.j(self.I, '/internal/cancel', {})[0], 200)
            st = self.j(self.I, '/internal/status?id=' + rid)[1]
            self.assertIsNone(st['request'])
            self.assertEqual((st['outcome']['status'], st['outcome']['by']), ('cancelled', 'agent'))
            for bad in ('id=', 'id=../x', 'id=r1', 'id=rzzzzzzzz', 'x=1', 'id=r12345678&id=r12345678', 'id=R12345678'):
                self.assertEqual(self.j(self.I, '/internal/status?' + bad)[0], 400, bad)
            self.assertEqual(self.j(self.I, '/internal/status?id=r00000000')[1]['outcome'], None)   # unknown id
            self.assertEqual(self.call(self.I, '/internal/status', {}, method='POST')[0] in (404, 405, 501), True)
        finally:
            A.now = Clock.now

    def test_status_reports_each_stage_and_never_leaks(self):
        s = fresh()
        p = open_request(s, 15, 'secret reason text')
        v = A.agent_status(s, p['id'])
        self.assertEqual((v['request']['status'], v['grant']), ('pending', None))
        self.assertEqual(v['request']['seconds_left'], A.PENDING_TTL)
        Clock.t += 100
        self.assertEqual(A.agent_status(s)['request']['seconds_left'], A.PENDING_TTL - 100)
        approve(s)
        v = A.agent_status(s, p['id'])
        self.assertEqual((v['request']['status'], v['grant']['status']), ('approved', 'delivering'))
        deliver(s)
        v = A.agent_status(s, p['id'])
        self.assertEqual((v['request'], v['grant']['status'], v['grant']['id']), (None, 'active', p['id']))
        self.assertEqual(v['grant']['seconds_left'], 15 * 60)
        self.assertEqual(v['outcome']['status'], 'delivered')
        A.end_grant(s, 'user')
        v = A.agent_status(s, p['id'])
        self.assertEqual((v['grant']['status'], v['grant']['ending_by']), ('revoking', 'user'))
        blob = json.dumps(A.agent_status(s, p['id']))
        for secret in (s['history'][-1]['cert_id'], PUB.split()[1], 'secret reason text', 'ssh-ed25519', p['fp']):
            self.assertNotIn(secret, blob)

    def test_status_outcome_for_every_way_a_request_can_end(self):
        s = fresh()
        for how, expect in (('deny', 'denied'), ('timeout', 'expired'), ('stuck', 'failed'), ('cancel_delivery', 'cancelled')):
            s = fresh()
            p = open_request(s)
            if how == 'deny':
                A.record(s, p, 'denied', by='user')
                s['pending'] = None
            elif how == 'timeout':
                Clock.t += A.PENDING_TTL + 1
                A.expire(s)
            elif how == 'stuck':
                approve(s)
                Clock.t += A.DELIVER_TTL + 1
                A.expire(s)
            else:
                approve(s)
                A.cancel_request(s, 'agent')
            v = A.agent_status(s, p['id'])
            self.assertEqual(v['outcome']['status'], expect, how)
            self.assertIsNone(v['request'], how)
            self.assertIsNone(v['grant'], how)

    def test_internal_revocation_feed_and_ack(self):
        A.now = __import__('time').time
        try:
            self.j(self.I, '/internal/request', {'minutes': 10, 'reason': 'x', 'pubkey': PUB})
            s = A.load()
            A.grant(s, s['pending'])
            A.save(s)
            cid = s['active']['cert_id']
            self.assertEqual(self.j(self.I, '/internal/delivered', {'id': s['pending']['id']})[0], 200)
            self.assertEqual(self.j(self.I, '/internal/revocations')[1], {'revoked': []})
            self.assertEqual(self.j(self.I, '/internal/end', {})[0], 200)
            feed = self.j(self.I, '/internal/revocations')[1]['revoked']
            self.assertEqual([(r['cert_id'], r['kill'], r['applied']) for r in feed], [(cid, True, False)])
            self.assertEqual(self.j(self.I, '/internal/revocations/applied', {'cert_ids': 'nope'})[0], 400)
            self.assertEqual(self.j(self.I, '/internal/revocations/applied', {'cert_ids': [cid]})[0], 200)
            self.assertIsNone(self.j(self.P, '/api/state')[1]['active'])
            self.assertTrue(self.j(self.I, '/internal/revocations')[1]['revoked'][0]['applied'])
        finally:
            A.now = Clock.now

    def test_public_post_requires_json_and_own_origin(self):
        c, _, _ = self.call(self.P, '/api/deny', {'id': 'x'}, headers={'Content-Type': 'text/plain'})
        self.assertEqual(c, 415)
        c, _, _ = self.call(self.P, '/api/deny', {'id': 'x'}, headers={'Origin': 'https://evil.example'})
        self.assertEqual(c, 403)
        c, _, _ = self.call(self.P, '/api/deny', {'id': 'x'}, headers={'Origin': 'https://approve.test'})
        self.assertEqual(c, 200)
        c, _, _ = self.call(self.P, '/api/revoke', {'id': 'x'})
        self.assertEqual(c, 409)

    def test_static_files_and_headers(self):
        for path, ctype in (('/', 'text/html'), ('/app.js', 'application/javascript'), ('/app.css', 'text/css'),
                            ('/favicon.svg', 'image/svg+xml'), ('/favicon.ico', 'image/x-icon'),
                            ('/apple-touch-icon.png', 'image/png')):
            c, body, h = self.call(self.P, path)
            self.assertEqual(c, 200, path)
            self.assertTrue(h['Content-Type'].startswith(ctype), path)
            if ctype in ('image/png', 'image/x-icon'):
                self.assertEqual(h['Content-Type'], ctype, 'no charset on a binary file')
            else:
                self.assertIn('charset=utf-8', h['Content-Type'], path)
            self.assertGreater(len(body), 100)
            self.assertIn("default-src 'self'", h['Content-Security-Policy'])
            self.assertNotIn('unsafe-inline', h['Content-Security-Policy'])
        self.assertEqual(self.call(self.P, '/../approver.py')[0], 404)
        self.assertEqual(self.call(self.P, '/internal/approved')[0], 404)      # internal routes not on the public port
        self.assertEqual(self.call(self.I, '/api/state')[0], 404)              # and vice versa


class BrandAssets(unittest.TestCase):
    """The page's icons: served as the right file type, linked from the page, and the copy in assets/logo/ is the same file."""
    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def read(self, *p):
        with open(os.path.join(self.ROOT, *p), 'rb') as f:
            return f.read()

    def test_every_icon_the_page_links_is_a_real_file_of_the_declared_type(self):
        page = self.read('approver-ui', 'index.html').decode()
        links = re.findall(r'<link rel="(?:icon|apple-touch-icon)" href="(/[^"]+)"', page)
        self.assertEqual(sorted(links), ['/apple-touch-icon.png', '/favicon.ico', '/favicon.svg'])
        for href in links:
            self.assertIn(href, A.STATIC, href + ' is linked but not served')
            data = self.read('approver-ui', A.STATIC[href][0])
            if href.endswith('.png'):
                self.assertEqual(data[:8], b'\x89PNG\r\n\x1a\n')
                self.assertEqual(struct.unpack('>II', data[16:24]), (180, 180))     # what iOS expects
            elif href.endswith('.ico'):
                self.assertEqual(data[:4], b'\x00\x00\x01\x00')
                self.assertGreaterEqual(struct.unpack('<H', data[4:6])[0], 1)
            else:
                self.assertTrue(data.lstrip().startswith(b'<svg'))

    def test_the_header_mark_is_the_favicon_and_follows_the_theme(self):
        page = self.read('approver-ui', 'index.html').decode()
        self.assertIn('<img src="/favicon.svg" alt=""', page)
        svg = self.read('approver-ui', 'favicon.svg').decode()
        self.assertIn('prefers-color-scheme:dark', svg)
        self.assertNotIn('<rect', svg)                                           # transparent: it sits on the page, light or dark

    def test_the_page_copies_are_the_brand_kit_files(self):
        for f in ('favicon.svg', 'favicon.ico', 'apple-touch-icon.png'):
            self.assertEqual(self.read('approver-ui', f), self.read('assets', 'logo', f), f)

    def test_the_brand_kit_is_complete(self):
        names = sorted(os.listdir(os.path.join(self.ROOT, 'assets', 'logo')))
        for want in ('lockup-dark-bg.svg', 'lockup-light-bg.svg', 'mark-dark-bg.svg', 'mark-light-bg.svg', 'mark-small-dark-bg.svg',
                     'mark-small-light-bg.svg', 'icon-192.png', 'icon-512.png', 'README.txt'):
            self.assertIn(want, names)

    def test_every_local_file_the_readme_links_exists(self):
        readme = self.read('README.md').decode()
        links = re.findall(r'(?:src|srcset|href)="([^"]+)"', readme) + re.findall(r'\]\(([^)\s]+)\)', readme)
        local = sorted({l.split('#')[0] for l in links if not re.match(r'(?:[a-z]+:|#|mailto:)', l) and l.split('#')[0]})
        self.assertGreater(len(local), 15, local)
        for f in local:
            self.assertTrue(os.path.exists(os.path.join(self.ROOT, f)), 'README links ' + f)
        shots = sorted(f for f in local if f.startswith('assets/screenshots/'))
        self.assertEqual(shots, ['assets/screenshots/desktop-dark.png', 'assets/screenshots/desktop-light.png'])
        mockups = sorted(f for f in local if f.startswith('assets/mockups/'))
        self.assertEqual(mockups, ['assets/mockups/phones-dark.png', 'assets/mockups/phones-light.png'])   # 3 phones, dark and light
        for f in shots + mockups:
            self.assertEqual(self.read(*f.split('/'))[:8], b'\x89PNG\r\n\x1a\n', f)
        for name in ('pending', 'active', 'history'):                # the phone screens are no longer linked, but make_screenshots.py feeds the mockups
            for scheme in ('dark', 'light'):
                self.assertTrue(os.path.exists(os.path.join(self.ROOT, 'assets', 'screenshots', '%s-%s.png' % (name, scheme))))

    def test_the_readme_never_hardcodes_the_current_version(self):
        """The badge reads the release tag from GitHub; a version written into the README would go stale at the next release."""
        readme = self.read('README.md').decode()
        version = self.read('VERSION').decode().strip()
        self.assertIn('img.shields.io/github/v/tag/ClaymeCall/Breakglass', readme)
        self.assertNotIn('badge/version-', readme)
        self.assertNotRegex(readme, r'(?i)\bversion\s+v?\d+\.\d+')
        self.assertNotIn(version, readme)

    def test_the_readme_diagram_is_a_mermaid_sequence_diagram(self):
        readme = self.read('README.md').decode()
        block = re.search(r'```mermaid\n(.*?)```', readme, re.S)
        self.assertIsNotNone(block)
        self.assertTrue(block.group(1).startswith('sequenceDiagram'))


def fresh_record():
    """Empty permanent record for a test (the approver module keeps one History object)."""
    for path in (A.HIST.path, A.HIST.path + '.old'):
        if os.path.exists(path):
            os.unlink(path)
    A.HIST._key = None


def record_rows():
    return A.HIST.query(per=50)['rows']


class PermanentRecord(unittest.TestCase):
    """Finished requests are appended to the permanent JSON-lines record (ADR 0034)."""

    def setUp(self):
        fresh_record()

    def test_cancel_deny_expire_fail_complete_supersede_each_leave_exactly_one_line(self):
        want = {}
        s = fresh()

        def open_request(s, minutes=30):                 # the 6/hour limit is not under test here
            s['reqtimes'] = []
            return globals()['open_request'](s, minutes)
        p = open_request(s); internal(s, '/internal/cancel'); want[p['id']] = 'cancelled'
        p = open_request(s); A.record(s, p, 'denied', by='user'); s['pending'] = None; want[p['id']] = 'denied'
        p = open_request(s); Clock.t += A.PENDING_TTL + 1; A.expire(s); want[p['id']] = 'expired'
        p = open_request(s); approve(s); Clock.t += A.DELIVER_TTL + 1; A.expire(s); want[p['id']] = 'failed'
        p = open_request(s, 5); approve(s); deliver(s); Clock.t += 5 * 60 + 1; A.expire(s); want[p['id']] = 'completed'
        p1 = open_request(s, 30); approve(s); deliver(s); want[p1['id']] = 'superseded'
        p2 = open_request(s, 30); approve(s); deliver(s); want[p2['id']] = 'ended'
        A.end_grant(s, 'agent'); A.mark_applied(s, {s['active']['cert_id']})
        got = {r['id']: r['status'] for r in record_rows()}
        self.assertEqual(got, want)
        self.assertEqual(open(A.HIST.path, 'rb').read().count(b'\n'), len(want))       # one line per request, none twice

    def test_a_running_grant_is_not_in_the_record_until_it_ends(self):
        s = fresh()
        p = open_request(s); approve(s)
        self.assertEqual(record_rows(), [])                             # delivering
        deliver(s)
        self.assertEqual(record_rows(), [])                             # active: status 'delivered' is not final
        A.end_grant(s, 'user'); A.mark_applied(s, {s['active']['cert_id']})
        row = record_rows()[0]
        self.assertEqual((row['id'], row['status'], row['by']), (p['id'], 'revoked', 'user'))
        self.assertTrue(row['cert_id'] and row['reason'] == 'test work' and row['minutes'] == 30)

    def test_the_record_never_contains_certificates_or_keys(self):
        s = fresh()
        open_request(s); approve(s); deliver(s); A.end_grant(s, 'agent'); A.mark_applied(s, {s['active']['cert_id']})
        raw = open(A.HIST.path).read()
        for secret in (PUB.split()[1], 'ssh-ed25519', 'cert-v01', s['history'][-1].get('fp') or 'SHA256:'):
            self.assertNotIn(secret, raw)

    def test_a_failing_write_never_stops_the_state_machine(self):
        s = fresh()
        real = A.HIST.path
        A.HIST.path = A.HIST.path + '/blocked/history.jsonl' if os.path.isdir(A.HIST.path) else real + '.x/y/history.jsonl'
        open(real + '.x', 'w').write('a file where a directory is needed')
        try:
            p = open_request(s)
            code, out = internal(s, '/internal/cancel')
            self.assertEqual((code, out['was']), (200, 'pending'))
            self.assertIsNone(s['pending'])
            self.assertEqual(s['history'][-1]['status'], 'cancelled')          # the live state still has it
        finally:
            A.HIST.path = real
            os.unlink(real + '.x')

    def test_startup_backfill_writes_old_finished_rows_once_and_skips_the_live_grant(self):
        s = fresh()
        s['history'] = [{'id': 'r00000001', 'status': 'ended', 'minutes': 5, 'reason': 'old one', 'at': 1_799_000_000, 'by': 'agent'},
                        {'id': 'r00000002', 'status': 'delivered', 'minutes': 5, 'reason': 'legacy finished', 'at': 1_799_000_100},
                        {'id': 'r00000003', 'status': 'delivered', 'minutes': 5, 'reason': 'running now', 'at': 1_799_000_200}]
        s['active'] = {'id': 'r00000003', 'cert_id': 'c3', 'minutes': 5, 'reason': 'running now', 'status': 'active',
                       'started': 1_799_000_200, 'expires': 1_799_000_500}
        A.save(s)
        self.assertEqual(A.backfill_history(), 2)
        self.assertEqual(A.backfill_history(), 0)
        self.assertEqual({r['id']: r['status'] for r in record_rows()}, {'r00000001': 'ended', 'r00000002': 'completed'})


class PermanentRecordHttp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pub = ThreadingHTTPServer(('127.0.0.1', 0), A.Public)
        threading.Thread(target=cls.pub.serve_forever, daemon=True).start()
        cls.P = 'http://127.0.0.1:%d' % cls.pub.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.pub.shutdown()

    def setUp(self):
        fresh_record()
        for i in range(23):
            A.HIST.append({'id': 'r%08x' % i, 'status': ('denied', 'ended', 'cancelled')[i % 3], 'by': 'user', 'minutes': 10,
                           'reason': 'job %d %s' % (i, 'caddy' if i % 5 == 0 else 'other'), 'cert_id': 'bg-%d' % i,
                           'at': 1_800_000_000 + i * 3600})

    def get(self, path):
        try:
            with urllib.request.urlopen(self.P + path, timeout=5) as r:
                return r.status, r.read(), dict(r.headers)
        except urllib.error.HTTPError as e:
            return e.code, e.read(), dict(e.headers)

    def test_default_page_and_pagination(self):
        c, b, h = self.get('/api/history')
        res = json.loads(b)
        self.assertEqual((c, res['total'], res['pages'], res['page'], len(res['rows'])), (200, 23, 2, 1, 20))
        self.assertEqual(res['rows'][0]['id'], 'r00000016')                 # newest first
        self.assertIn('no-store', h['Cache-Control'])
        r2 = json.loads(self.get('/api/history?page=2')[1])
        self.assertEqual([r['id'] for r in r2['rows']], ['r00000002', 'r00000001', 'r00000000'])

    def test_filters_over_http(self):
        r = json.loads(self.get('/api/history?status=denied&q=caddy')[1])
        self.assertEqual(sorted(x['id'] for x in r['rows']), ['r00000000', 'r0000000f'])
        r = json.loads(self.get('/api/history?status=granted')[1])
        self.assertEqual({x['status'] for x in r['rows']}, {'ended'})
        r = json.loads(self.get('/api/history?from=%d&to=%d&per=5' % (1_800_000_000 + 3 * 3600, 1_800_000_000 + 7 * 3600))[1])
        self.assertEqual([x['id'] for x in r['rows']], ['r00000007', 'r00000006', 'r00000005', 'r00000004', 'r00000003'])

    def test_bad_queries_get_400_with_a_reason_and_other_methods_are_refused(self):
        for qs in ('status=rm', 'page=0', 'per=500', 'q=' + 'a' * 200, 'from=x', 'zzz=1', 'page=1&page=2'):
            c, b, _ = self.get('/api/history?' + qs)
            self.assertEqual(c, 400, qs)
            self.assertIn('error', json.loads(b))
        req = urllib.request.Request(self.P + '/api/history', data=b'{}', headers={'Content-Type': 'application/json'}, method='POST')
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(cm.exception.code, 404)

    def test_the_search_text_comes_back_escaped_by_the_page_not_executed_by_the_server(self):
        A.HIST.append({'id': 'rxss', 'status': 'ended', 'reason': '<img src=x onerror=alert(1)>', 'at': 1_800_100_000})
        c, b, h = self.get('/api/history?q=onerror')
        self.assertEqual((c, json.loads(b)['total']), (200, 1))
        self.assertTrue(h['Content-Type'].startswith('application/json'))
        self.assertEqual(h['X-Content-Type-Options'], 'nosniff')

    def test_download_is_the_file_as_an_attachment(self):
        c, b, h = self.get('/api/history/download')
        self.assertEqual(c, 200)
        self.assertEqual(b, open(A.HIST.path, 'rb').read())
        self.assertEqual(len(b.splitlines()), 23)
        self.assertEqual(h['Content-Disposition'], 'attachment; filename="example-gate-history.jsonl"')
        self.assertTrue(h['Content-Type'].startswith('application/x-ndjson'))
        self.assertEqual(h['X-Content-Type-Options'], 'nosniff')
        self.assertEqual(int(h['Content-Length']), len(b))

    def test_download_of_an_empty_record_is_an_empty_file(self):
        fresh_record()
        c, b, h = self.get('/api/history/download')
        self.assertEqual((c, b, h['Content-Length']), (200, b'', '0'))
        self.assertEqual(json.loads(self.get('/api/history')[1])['total'], 0)


class Generic(unittest.TestCase):
    """Nothing site-specific is hardcoded: names, notifier and wording all come from configuration."""

    def test_names_are_served_to_the_page(self):
        s = fresh()
        n = A.view(s)['names']
        self.assertEqual(n, {'product': 'Example Gate', 'agent': 'Robot', 'target': 'box-1', 'access': 'root'})

    def test_index_html_is_templated_and_escaped(self):
        saved = dict(A.NAMES)
        A.NAMES.update(product='<b>Gate</b> & Co', target='"x"')
        srv = ThreadingHTTPServer(('127.0.0.1', 0), A.Public)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            body = urllib.request.urlopen('http://127.0.0.1:%d/' % srv.server_address[1], timeout=5).read().decode()
        finally:
            srv.shutdown()
            A.NAMES.clear()
            A.NAMES.update(saved)
        self.assertIn('&lt;b&gt;Gate&lt;/b&gt; &amp; Co', body)
        self.assertNotIn('<b>Gate</b>', body)
        self.assertNotIn('__PRODUCT__', body)
        self.assertNotIn('__TARGET__', body)

    def test_first_release_state_with_site_specific_by_value_is_normalised(self):
        old = 'her' + 'mes'  # legacy-ok
        legacy = {'credentials': [], 'pending': None, 'reqtimes': [], 'chal': {}, 'revocations': [
            {'cert_id': 'c1', 'until': 2 ** 40, 'by': old, 'kill': True, 'why': 'ended', 'at': 1, 'applied': True}],
            'history': [{'id': 'r1', 'status': 'ended', 'by': old, 'minutes': 5, 'reason': 'x', 'at': 1}],
            'active': {'id': 'r2', 'cert_id': 'c2', 'minutes': 5, 'reason': 'x', 'started': 1, 'expires': 2 ** 40,
                       'status': 'revoking', 'revoke': {'by': old, 'at': 1}}}
        json.dump(legacy, open(A.STATE, 'w'))
        s = A.load()
        self.assertEqual(s['history'][0]['by'], 'agent')
        self.assertEqual(s['revocations'][0]['by'], 'agent')
        self.assertEqual(s['active']['revoke']['by'], 'agent')
        A.mark_applied(s, {'c2'})
        self.assertEqual(s['history'][-1]['status'], 'ended')            # still classified as ended-by-agent, not revoked

    def test_no_site_specific_strings_in_code_or_ui(self):
        """The shared project must carry no lab names, addresses or hardware. Lines marked `legacy-ok` are exempt.
        `pct` (Proxmox) is a documented delivery adapter, so it may appear only in the adapter and its settings."""
        import re
        bad = re.compile(r'(?i)hermes|\bpve\b|\bCT\d{3}\b|home\.arpa|192\.168\.|nitrokey|clement')
        proxmox = re.compile(r'(?i)proxmox|\bpct\b')
        proxmox_ok = {'bgdelivery.py', 'bgconfig.py'}
        root = os.path.join(HERE, '..')
        names = ['approver.py', 'bgconfig.py', 'bghistory.py', 'bgrelay.py', 'bgdelivery.py', 'bgspool.py', 'bg-shell', 'breakglass', 'breakglass-relay']
        ui = os.path.join(root, 'approver-ui')
        binary = ('.png', '.ico')                      # images are not text: scanned by their type in BrandAssets, not by words
        files = [os.path.join(root, n) for n in names] + [os.path.join(ui, f) for f in os.listdir(ui) if not f.endswith(binary)]
        logo = os.path.join(root, 'assets', 'logo')    # the SVG and text files of the brand kit are text and are scanned
        files += [os.path.join(logo, f) for f in os.listdir(logo) if not f.endswith(binary)]
        hits = []
        for path in files:
            base = os.path.basename(path)
            for n, line in enumerate(open(path, encoding='utf-8'), 1):
                if 'legacy-ok' in line:
                    continue
                if bad.search(line) or (base not in proxmox_ok and proxmox.search(line)):
                    hits.append('%s:%d: %s' % (base, n, line.strip()[:90]))
        self.assertEqual(hits, [])


class Notifier(unittest.TestCase):
    """gotify / ntfy / webhook against a local HTTP server; failures never raise."""

    @classmethod
    def setUpClass(cls):
        cls.got = []

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                n = int(self.headers.get('Content-Length') or 0)
                Notifier.got.append({'path': self.path, 'headers': dict(self.headers), 'body': self.rfile.read(n).decode()})
                code = 500 if self.path.startswith('/fail') else 200
                self.send_response(code)
                self.end_headers()

            def log_message(self, *a):
                pass
        cls.srv = ThreadingHTTPServer(('127.0.0.1', 0), H)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = 'http://127.0.0.1:%d' % cls.srv.server_address[1]
        cls.tok = os.path.join(TMP, 'notify.token')
        open(cls.tok, 'w').write('s3cret\n')

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        Notifier.got.clear()
        self.saved = dict(vars(A.CFG.notify))

    def tearDown(self):
        vars(A.CFG.notify).update(self.saved)

    def cfg(self, **kw):
        vars(A.CFG.notify).update(kw)

    def test_none_sends_nothing(self):
        self.cfg(type='none')
        self.assertFalse(A.notify_send('t', 'm'))
        self.assertEqual(self.got, [])

    def test_gotify(self):
        self.cfg(type='gotify', url=self.url + '/', token_file=self.tok, priority=8)
        self.assertTrue(A.notify_send('Robot wants root on box-1', 'why (5 min) - approve at https://approve.test'))
        g = self.got[0]
        self.assertEqual(g['path'], '/message')
        self.assertEqual(g['headers']['X-Gotify-Key'], 's3cret')
        self.assertEqual(json.loads(g['body']), {'title': 'Robot wants root on box-1', 'priority': 8,
                                                 'message': 'why (5 min) - approve at https://approve.test'})

    def test_ntfy_maps_priority_and_survives_non_ascii_titles(self):
        self.cfg(type='ntfy', url=self.url + '/topic', token_file=self.tok, priority=10)
        self.assertTrue(A.notify_send('Rob\u00f6t wants root', 'body text'))
        g = self.got[0]
        self.assertEqual((g['path'], g['body']), ('/topic', 'body text'))
        self.assertEqual(g['headers']['Priority'], '5')
        self.assertEqual(g['headers']['Authorization'], 'Bearer s3cret')
        self.assertEqual(g['headers']['Click'], 'https://approve.test')
        self.cfg(priority=1)
        A.notify_send('t', 'm')
        self.assertEqual(self.got[1]['headers']['Priority'], '1')

    def test_webhook(self):
        self.cfg(type='webhook', url=self.url + '/hook', token_file='', priority=8)
        self.assertTrue(A.notify_send('T', 'M'))
        g = self.got[0]
        self.assertEqual(json.loads(g['body'])['url'], 'https://approve.test')
        self.assertEqual(json.loads(g['body'])['event'], 'request')
        self.assertNotIn('Authorization', g['headers'])

    def test_failures_return_false_and_never_raise(self):
        self.cfg(type='webhook', url=self.url + '/fail')
        self.assertFalse(A.notify_send('T', 'M'))                           # HTTP 500
        self.cfg(type='webhook', url='http://127.0.0.1:1/x')
        self.assertFalse(A.notify_send('T', 'M'))                           # connection refused
        self.cfg(type='gotify', url=self.url, token_file='/nonexistent/token')
        self.assertFalse(A.notify_send('T', 'M'))                           # token file missing

    def test_new_request_announces_with_the_configured_names(self):
        sent = []
        real = A.notify_async
        A.notify_async = lambda title, message: sent.append((title, message))
        try:
            s = fresh()
            code, _ = A.Internal.post(FakeInternal(), '/internal/request', {'minutes': 7, 'reason': 'fix it', 'pubkey': PUB}, s)
        finally:
            A.notify_async = real
        self.assertEqual(code, 200)
        self.assertEqual(sent, [('Robot wants root on box-1', 'fix it (7 min) - approve at https://approve.test')])



if __name__ == '__main__':
    unittest.main()
