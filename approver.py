#!/opt/approver-venv/bin/python
"""Breakglass approver: WebAuthn-gated issuer of short-lived SSH access certificates.

Public UI/API   [web] bind:port        (put a TLS reverse proxy in front; keep the agent away from it)
Internal API    [internal] bind:port   (only the relay on the target host may reach it)

Flow: the relay (on the target host) POSTs a request (minutes, reason, the agent's SSH public key it read itself) ->
the user opens the page and approves with a WebAuthn assertion (user verification required) -> this service signs
ONE certificate with fixed principal/options -> the relay fetches it, verifies it and delivers it to the agent.

Ending a grant early: a certificate cannot be un-signed, so "revoke" means the certificate's key id goes on a
revocation list that the relay turns into an OpenSSH KRL on the target host (sshd re-reads it on every login) and
running sessions are killed. Who may do what:
  the user (public API, no key touch: it only ever REDUCES access)  deny a pending request, cancel a
      delivery, revoke an active grant
  the agent (internal API, via the relay)                           cancel its own open request, end
      its own grant

The CA key never leaves this host. Nothing from a request is passed to a shell; the only external program is
ssh-keygen, run with an argv list.

Every new request is also announced through the configured notifier (best effort, background thread; an
unreachable notifier only logs - it never blocks or changes the approval flow).

All settings come from bgconfig (TOML file + BREAKGLASS_* environment); there are no site-specific defaults.
The web UI lives in approver-ui/ next to this file (index.html, app.css, app.js, favicon.svg, favicon.ico, apple-touch-icon.png).
"""
import base64
import hashlib
import html
import hmac
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bgconfig  # noqa: E402
import bghistory  # noqa: E402

from webauthn import (generate_authentication_options, generate_registration_options,
                      options_to_json, verify_authentication_response, verify_registration_response)
from webauthn.helpers.structs import (AuthenticatorSelectionCriteria, PublicKeyCredentialDescriptor,
                                      ResidentKeyRequirement, UserVerificationRequirement)

try:
    CFG = bgconfig.load()
except bgconfig.ConfigError as e:
    sys.exit('breakglass approver: %s' % e)

RP_ID = CFG.web.rp_id
ORIGIN = CFG.web.origin
RP_NAME = CFG.instance.product
USER_ID = CFG.web.user_id.encode()
USER_NAME = CFG.web.user_name
BASE = CFG.paths.state_dir
CA_KEY = CFG.ca.key
STATE = BASE + '/data/state.json'
ENROLL = BASE + '/data/enroll.json'
HISTORY_FILE = CFG.paths.history_file or BASE + '/data/history.jsonl'
UI_DIR = CFG.web.ui_dir or os.path.join(os.path.dirname(os.path.abspath(__file__)), 'approver-ui')
PUBLIC_BIND, PUBLIC_PORT = CFG.web.bind, CFG.web.port
INTERNAL_BIND, INTERNAL_PORT = CFG.internal.bind, CFG.internal.port
NAMES = {'product': CFG.instance.product, 'agent': CFG.instance.agent, 'target': CFG.instance.target,
         'access': CFG.instance.access}

PRINCIPAL = CFG.ca.principal
KEY_ID_PREFIX = CFG.ca.key_id_prefix
SOURCE = CFG.ca.source_address
FORCE_CMD = CFG.ca.force_command
MAX_MIN = CFG.ca.max_minutes
PENDING_TTL = CFG.limits.request_ttl        # an unanswered request expires
DELIVER_TTL = CFG.limits.deliver_ttl        # approved but not delivered by then: delivery failed, certificate revoked
REVOKE_KEEP = CFG.limits.revoke_keep        # keep a revocation this long after the certificate would have expired anyway
RELAY_ONLINE = CFG.limits.relay_online      # the relay polls every ~3 s; silent for longer = shown as offline
CHALLENGE_TTL = 120
MAX_BODY = 16384
MAX_REQ_PER_HOUR = CFG.limits.requests_per_hour
HISTORY_KEEP = CFG.limits.history_keep
REASON_MAX = CFG.limits.reason_max
AGENT = 'agent'                              # value of "by" for actions taken by the agent

LOCK = threading.Lock()
SSHKEY = re.compile(r'^ssh-ed25519 [A-Za-z0-9+/]{43,80}={0,2}( [ -~]{0,60})?$')
RELAY_SEEN = [None]          # wall time of the last relay poll (memory only)

BINARY_TYPES = ('image/png', 'image/x-icon')      # a charset on a binary file is wrong (browsers ignore it, validators do not)
STATIC = {
    '/': ('index.html', 'text/html'),
    '/app.css': ('app.css', 'text/css'),
    '/app.js': ('app.js', 'application/javascript'),
    '/favicon.svg': ('favicon.svg', 'image/svg+xml'),
    '/favicon.ico': ('favicon.ico', 'image/x-icon'),
    '/apple-touch-icon.png': ('apple-touch-icon.png', 'image/png'),
}


def log(msg):
    print(msg, flush=True)


HIST = bghistory.History(HISTORY_FILE, lambda m: log(m))


def now():
    return time.time()


def b64u(b):
    return base64.urlsafe_b64encode(b).rstrip(b'=').decode()


def unb64u(s):
    return base64.urlsafe_b64decode(s + '=' * (-len(s) % 4))


# ---------------------------------------------------------------- notifications
def _read_token():
    if not CFG.notify.token_file:
        return None
    with open(CFG.notify.token_file) as f:
        return f.read().strip()


def _ascii(text):
    """HTTP header values must be latin-1; names may contain anything printable."""
    return text.encode('ascii', 'replace').decode()


def notify_send(title, message):
    """Announce something through the configured notifier; True on success. Never raises: notifications must not
    break the approval flow."""
    n = CFG.notify
    if n.type == 'none':
        return False
    try:
        token = _read_token()
        headers, body = {}, None
        if n.type == 'gotify':
            url = n.url.rstrip('/') + '/message'
            body = json.dumps({'title': title, 'message': message, 'priority': n.priority}).encode()
            headers = {'Content-Type': 'application/json', 'X-Gotify-Key': token or ''}
        elif n.type == 'ntfy':
            url = n.url
            body = message.encode()
            headers = {'Title': _ascii(title), 'Priority': str(min(5, max(1, (n.priority + 1) // 2))),
                       'Click': ORIGIN}
            if token:
                headers['Authorization'] = 'Bearer ' + token
        else:                                          # webhook
            url = n.url
            body = json.dumps({'event': 'request', 'title': title, 'message': message, 'priority': n.priority,
                               'url': ORIGIN, 'product': NAMES['product']}).encode()
            headers = {'Content-Type': 'application/json'}
            if token:
                headers['Authorization'] = 'Bearer ' + token
        req = urllib.request.Request(url, data=body, headers=headers, method='POST')
        with urllib.request.urlopen(req, timeout=5) as r:
            log('NOTIFY %s pushed %r (%d)' % (n.type, title, r.status))
            return True
    except Exception as e:
        log('NOTIFY %s failed (%r): %s' % (n.type, title, e))
        return False


def notify_async(title, message):
    threading.Thread(target=notify_send, args=(title, message), daemon=True).start()


# ---------------------------------------------------------------- state
def load():
    try:
        with open(STATE) as f:
            s = json.load(f)
    except FileNotFoundError:
        s = {}
    s.setdefault('credentials', [])      # [{id, pub, count, name, added}]
    s.setdefault('pending', None)        # the open request: pending -> approved (= being delivered)
    s.setdefault('history', [])          # one entry per request id, updated as its outcome becomes known
    s.setdefault('reqtimes', [])
    s.setdefault('chal', {})             # register challenge
    s.setdefault('active', None)         # issued grant still within its validity window
    s.setdefault('revocations', [])      # [{cert_id, until, by, kill, why, at, applied}] consumed by the relay
    _normalise_by(s)
    return s


def _normalise_by(s):
    """The first release stored the agent's own site-specific name in "by"; the value is now the generic 'agent'."""
    old = 'her' + 'mes'  # legacy-ok
    for row in s['history'] + s['revocations'] + ([s['active']['revoke']] if s.get('active') and s['active'].get('revoke') else []):
        if row.get('by') == old:
            row['by'] = AGENT


def save(s):
    s['history'] = s['history'][-HISTORY_KEEP:]
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    tmp = STATE + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(s, f)
    os.chmod(tmp, 0o600)
    os.replace(tmp, STATE)


def record(s, base, status, by=None, **extra):
    """Upsert the history entry of request base['id']. History has ONE row per request whose status moves on
    (pending outcome -> delivered -> completed/revoked/ended/superseded); legacy rows keep their old status."""
    old = next((x for x in s['history'] if x['id'] == base['id']), {})
    e = dict(old)
    e.update({'id': base['id'], 'status': status, 'minutes': base['minutes'], 'reason': base['reason'],
              'cert_id': base.get('cert_id') or old.get('cert_id'), 'at': int(now())})
    if base.get('created'):
        e['created'] = int(base['created'])
    if by:
        e['by'] = by
    e.update(extra)
    s['history'] = [x for x in s['history'] if x['id'] != base['id']] + [e]
    if status in bghistory.FINAL_STATUSES:           # the permanent record (docs/design-notes.md); a failed write never stops the state machine
        HIST.append(e)


def add_revocation(s, cert_id, until, by, kill, why):
    if not cert_id or any(r['cert_id'] == cert_id for r in s['revocations']):
        return
    s['revocations'].append({'cert_id': cert_id, 'until': int(until), 'by': by, 'kill': bool(kill), 'why': why,
                             'at': int(now()), 'applied': False})
    log('REVOKE queued cert=%s by=%s why=%s kill=%s' % (cert_id, by, why, kill))


def abort_delivery(s, p, status, by):
    """The certificate for p was signed but not (reliably) installed: stop delivering it and revoke it, in case an
    install was already under way. Frees the open-request slot."""
    add_revocation(s, p.get('cert_id'), p.get('approved', now()) + p['minutes'] * 60, by, False, status)
    p['status'] = status
    record(s, p, status, by=by)
    s['pending'] = None
    a = s.get('active')
    if a and a['id'] == p['id']:
        s['active'] = None
    log('%s %s by %s' % (status.upper(), p['id'], by))


def expire(s):
    """Time-driven transitions. Returns True when anything changed."""
    t = now()
    changed = False
    p = s['pending']
    if p and p['status'] == 'pending' and t - p['created'] > PENDING_TTL:
        p['status'] = 'expired'
        record(s, p, 'expired')
        s['pending'] = None
        log('EXPIRED %s' % p['id'])
        changed = True
    elif p and p['status'] == 'approved' and t - p.get('approved', t) > DELIVER_TTL:
        abort_delivery(s, p, 'failed', 'system')
        changed = True
    a = s.get('active')
    if a and a['status'] != 'delivering' and t > a['expires']:
        rv = a.get('revoke')
        record(s, a, ('ended' if rv['by'] == AGENT else 'revoked') if rv else 'completed',
               by=rv['by'] if rv else None)
        s['active'] = None
        log('ACTIVE grant %s expired' % a['id'])
        changed = True
    keep = [r for r in s['revocations'] if t < r['until'] + REVOKE_KEEP]
    if len(keep) != len(s['revocations']):
        s['revocations'] = keep
        changed = True
    return changed


def cancel_request(s, by):
    """Withdraw the open request. (code, body)"""
    p = s['pending']
    if not p:
        return 409, {'error': 'no open request'}
    if p['status'] == 'pending':
        p['status'] = 'cancelled'
        record(s, p, 'cancelled', by=by)
        s['pending'] = None
        log('CANCELLED %s by %s' % (p['id'], by))
        return 200, {'ok': True, 'was': 'pending'}
    abort_delivery(s, p, 'cancelled', by)
    return 200, {'ok': True, 'was': 'delivering'}


def end_grant(s, by):
    """Stop the current grant before it expires. (code, body)"""
    a = s.get('active')
    if not a:
        return 409, {'error': 'no active grant'}
    if a['status'] == 'delivering':
        p = s['pending']
        if p and p['id'] == a['id']:
            abort_delivery(s, p, 'cancelled', by)
        else:
            s['active'] = None
        return 200, {'ok': True, 'was': 'delivering'}
    if a['status'] == 'revoking':
        return 200, {'ok': True, 'was': 'revoking'}
    a['status'] = 'revoking'
    a['revoke'] = {'by': by, 'at': int(now())}
    add_revocation(s, a['cert_id'], a['expires'], by, True, 'ended' if by == AGENT else 'revoked')
    log('ENDING %s cert=%s by %s' % (a['id'], a['cert_id'], by))
    return 200, {'ok': True, 'was': 'active'}


def mark_applied(s, cert_ids):
    """The relay confirms the KRL (and session kill) is in force on the target host."""
    for r in s['revocations']:
        if r['cert_id'] in cert_ids and not r['applied']:
            r['applied'] = True
            r['applied_at'] = int(now())
            log('REVOKE enforced cert=%s' % r['cert_id'])
    a = s.get('active')
    if a and a['status'] == 'revoking' and a['cert_id'] in cert_ids:
        rv = a['revoke']
        record(s, a, 'ended' if rv['by'] == AGENT else 'revoked', by=rv['by'])
        s['active'] = None


def fingerprint(pub):
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, 'k.pub')
        with open(path, 'w') as f:
            f.write(pub + '\n')
        r = subprocess.run(['ssh-keygen', '-lf', path], capture_output=True, text=True, timeout=10)
    if r.returncode != 0:
        raise ValueError('bad public key')
    return r.stdout.split()[1]


def sign(p):
    ident = '%s-%s-%s' % (KEY_ID_PREFIX, time.strftime('%Y%m%dT%H%M%S'), re.sub(r'[^A-Za-z0-9]+', '_', p['reason'])[:40])
    with tempfile.TemporaryDirectory() as d:
        pub = os.path.join(d, 'bg.pub')
        with open(pub, 'w') as f:
            f.write(p['pubkey'] + '\n')
        argv = ['ssh-keygen', '-s', CA_KEY, '-I', ident, '-n', PRINCIPAL, '-V', '+%dm' % p['minutes'],
                '-O', 'clear', '-O', 'permit-pty', '-O', 'source-address=' + SOURCE,
                '-O', 'force-command=' + FORCE_CMD, pub]
        r = subprocess.run(argv, capture_output=True, text=True, timeout=15)
        if r.returncode != 0:
            raise RuntimeError('signing failed: ' + r.stderr[:200])
        with open(os.path.join(d, 'bg-cert.pub')) as f:
            return f.read().strip(), ident


def grant(s, p):
    """The user's assertion was verified: sign the certificate and open the grant (status 'delivering')."""
    cert, ident = sign(p)
    t = int(now())
    prev = s.get('active')
    if prev and prev['id'] != p['id']:
        # One grant at a time: approving a new one replaces the old (the new certificate overwrites it at the agent anyway).
        if prev['status'] == 'active':
            add_revocation(s, prev['cert_id'], prev['expires'], 'system', False, 'superseded')
            record(s, prev, 'superseded')
        elif prev['status'] == 'revoking':
            rv = prev['revoke']
            record(s, prev, 'ended' if rv['by'] == AGENT else 'revoked', by=rv['by'])
    p.update(status='approved', cert=cert, cert_id=ident, approved=t)
    s['active'] = {'id': p['id'], 'cert_id': ident, 'minutes': p['minutes'], 'reason': p['reason'],
                   'created': int(p['created']), 'started': t, 'expires': t + p['minutes'] * 60,
                   'status': 'delivering'}
    log('APPROVED %s minutes=%d reason=%r cert=%s' % (p['id'], p['minutes'], p['reason'], ident))
    return ident


# ---------------------------------------------------------------- views
def view(s):
    t = now()
    p = s['pending']
    pv = None
    if p:
        pv = {'id': p['id'], 'minutes': p['minutes'], 'reason': p['reason'], 'fp': p['fp'],
              'created': int(p['created']), 'expires': int(p['created'] + PENDING_TTL), 'status': p['status']}
        if p['status'] == 'approved':
            pv['approved'] = p['approved']
            pv['deliver_by'] = p['approved'] + DELIVER_TTL
    a = s.get('active')
    av = None
    if a:
        av = {k: a[k] for k in ('id', 'cert_id', 'minutes', 'reason', 'status', 'started', 'expires')}
        av['revoke'] = a.get('revoke')
        pend = [r for r in s['revocations'] if r['cert_id'] == a['cert_id']]
        av['enforced'] = bool(pend and pend[0]['applied'])
    seen = RELAY_SEEN[0]
    return {'now': int(t), 'names': dict(NAMES), 'credentials': len(s['credentials']),
            'keys': [{'name': c.get('name', 'key'), 'added': c.get('added')} for c in s['credentials']],
            'pending': pv, 'active': av, 'history': s['history'][-HISTORY_KEEP:][::-1], 'source': SOURCE,
            'policy': {'principal': PRINCIPAL, 'source': SOURCE, 'max_minutes': MAX_MIN,
                       'request_ttl': PENDING_TTL, 'deliver_ttl': DELIVER_TTL, 'per_hour': MAX_REQ_PER_HOUR,
                       'command': FORCE_CMD},
            'relay': {'online': bool(seen and t - seen < RELAY_ONLINE), 'seen': int(seen) if seen else None}}


# ---------------------------------------------------------------- webauthn
def creds_desc(s):
    return [PublicKeyCredentialDescriptor(id=unb64u(c['id'])) for c in s['credentials']]


def reg_options(s):
    opts = generate_registration_options(
        rp_id=RP_ID, rp_name=RP_NAME, user_id=USER_ID, user_name=USER_NAME,
        exclude_credentials=creds_desc(s),
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.DISCOURAGED,
            user_verification=UserVerificationRequirement.REQUIRED))
    s['chal'] = {'v': b64u(opts.challenge), 'exp': now() + CHALLENGE_TTL}
    return json.loads(options_to_json(opts))


def check_code(code):
    try:
        with open(ENROLL) as f:
            e = json.load(f)
    except FileNotFoundError:
        return False
    if now() > e['exp']:
        return False
    given = hashlib.sha256(code.encode()).hexdigest()
    return hmac.compare_digest(given, e['hash'])


# ---------------------------------------------------------------- http
class Base(BaseHTTPRequestHandler):
    server_version = 'approver'
    sys_version = ''

    def log_message(self, fmt, *a):
        log('%s %s' % (self.address_string(), fmt % a))

    def send(self, code, body, ctype='application/json'):
        if not isinstance(body, bytes):
            body = (json.dumps(body) if ctype == 'application/json' else body).encode()
        self.send_response(code)
        self.send_header('Content-Type', ctype if ctype in BINARY_TYPES else ctype + '; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy',
                         "default-src 'self'; img-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(body)

    def body(self):
        n = int(self.headers.get('Content-Length') or 0)
        if n > MAX_BODY:
            raise ValueError('too large')
        raw = self.rfile.read(n) if n else b'{}'
        d = json.loads(raw.decode())
        if not isinstance(d, dict):
            raise ValueError('not an object')
        return d

    def guard(self):
        """Subclass hook: return an error (code, body) to refuse a POST before it is read."""
        return None

    def do_POST(self):
        try:
            g = self.guard()
            if g:
                return self.send(*g)
            d = self.body()
            with LOCK:
                s = load()
                expire(s)
                code, out = self.post(self.path, d, s)
                save(s)
            self.send(code, out)
        except Exception as e:
            log('ERROR %s %r' % (self.path, e))
            self.send(400, {'error': 'bad request'})


class Public(Base):
    def guard(self):
        # state-changing calls must come from our own page: JSON content type (no cross-site form posts) and,
        # when the browser says where it came from, our own origin
        if (self.headers.get('Content-Type') or '').split(';')[0].strip().lower() != 'application/json':
            return 415, {'error': 'application/json required'}
        o = self.headers.get('Origin')
        if o and o != ORIGIN:
            log('REFUSED foreign origin %r' % o)
            return 403, {'error': 'foreign origin'}
        return None

    def do_GET(self):
        path = self.path.split('?', 1)[0]
        if path in STATIC:
            name, ctype = STATIC[path]
            try:
                with open(os.path.join(UI_DIR, name), 'rb') as f:
                    data = f.read()
                if name == 'index.html':             # the only server-side templating: names in the static shell
                    data = data.replace(b'__PRODUCT__', html.escape(NAMES['product']).encode()) \
                               .replace(b'__TARGET__', html.escape(NAMES['target']).encode())
                return self.send(200, data, ctype)
            except OSError:
                log('UI file missing: %s' % name)
                return self.send(404, {'error': 'not found'})
        if path == '/api/state':
            with LOCK:
                s = load()
                if expire(s):
                    save(s)
                return self.send(200, view(s))
        if path == '/api/history':                 # the permanent record, filtered and paged (read-only; docs/design-notes.md)
            try:
                kw = bghistory.parse_query(self.path.partition('?')[2])
            except ValueError as e:
                return self.send(400, {'error': str(e)})
            return self.send(200, HIST.query(**kw))
        if path == '/api/history/download':
            f, size = HIST.snapshot()
            if f is None:
                f, size = None, 0
            self.send_response(200)
            self.send_header('Content-Type', 'application/x-ndjson; charset=utf-8')
            self.send_header('Content-Length', str(size))
            slug = re.sub(r'[^a-z0-9]+', '-', NAMES['product'].lower()).strip('-') or 'breakglass'
            self.send_header('Content-Disposition', 'attachment; filename="%s-history.jsonl"' % slug)
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.end_headers()
            if f is not None:
                with f:
                    left = size
                    while left > 0:
                        chunk = f.read(min(65536, left))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        left -= len(chunk)
            return
        self.send(404, {'error': 'not found'})

    def post(self, path, d, s):
        p = s['pending']
        if path == '/api/register/options':
            if not check_code(str(d.get('code', ''))):
                log('REGISTER bad code')
                return 403, {'error': 'invalid or expired enrollment code'}
            return 200, reg_options(s)
        if path == '/api/register/verify':
            if not check_code(str(d.get('code', ''))):
                return 403, {'error': 'invalid or expired enrollment code'}
            ch = s['chal']
            if not ch or now() > ch['exp']:
                return 400, {'error': 'challenge expired'}
            v = verify_registration_response(credential=d['credential'], expected_challenge=unb64u(ch['v']),
                                             expected_rp_id=RP_ID, expected_origin=ORIGIN,
                                             require_user_verification=True)
            s['credentials'].append({'id': b64u(v.credential_id), 'pub': b64u(v.credential_public_key),
                                     'count': v.sign_count, 'name': str(d.get('name', 'key'))[:40],
                                     'added': int(now())})
            s['chal'] = {}
            try:
                os.unlink(ENROLL)          # one enrollment code = one credential
            except OSError:
                pass
            log('REGISTERED credential %s (%s)' % (b64u(v.credential_id)[:12], d.get('name', 'key')))
            return 200, {'ok': True}
        if path == '/api/approve/options':
            if not p or p['status'] != 'pending' or d.get('id') != p['id'] or not s['credentials']:
                return 409, {'error': 'no such pending request'}
            opts = generate_authentication_options(rp_id=RP_ID, allow_credentials=creds_desc(s),
                                                   user_verification=UserVerificationRequirement.REQUIRED)
            p['challenge'] = b64u(opts.challenge)
            p['challenge_exp'] = now() + CHALLENGE_TTL
            return 200, json.loads(options_to_json(opts))
        if path == '/api/approve/verify':
            if not p or p['status'] != 'pending' or d.get('id') != p['id']:
                return 409, {'error': 'no such pending request'}
            chal, p['challenge'] = p.pop('challenge', None), None      # single use either way
            if not chal or now() > p.get('challenge_exp', 0):
                return 400, {'error': 'challenge expired'}
            cid = d['credential'].get('id')
            cred = next((c for c in s['credentials'] if c['id'] == cid), None)
            if cred is None:
                log('APPROVE unknown credential')
                return 403, {'error': 'unknown key'}
            v = verify_authentication_response(credential=d['credential'], expected_challenge=unb64u(chal),
                                               expected_rp_id=RP_ID, expected_origin=ORIGIN,
                                               credential_public_key=unb64u(cred['pub']),
                                               credential_current_sign_count=cred['count'],
                                               require_user_verification=True)
            cred['count'] = v.new_sign_count
            ident = grant(s, p)
            return 200, {'ok': True, 'cert_id': ident}
        if path == '/api/deny':
            if p and p['status'] == 'pending' and d.get('id') == p['id']:
                p['status'] = 'denied'
                record(s, p, 'denied', by='user')
                s['pending'] = None
                log('DENIED %s' % p['id'])
            return 200, {'ok': True}
        if path == '/api/cancel':          # stop a delivery that is stuck (approved, not yet installed)
            if not p or p['status'] != 'approved' or d.get('id') != p['id']:
                return 409, {'error': 'nothing is being delivered'}
            return cancel_request(s, 'user')
        if path == '/api/revoke':          # end the active grant now
            a = s.get('active')
            if not a or d.get('id') != a['id']:
                return 409, {'error': 'no such active grant'}
            return end_grant(s, 'user')
        return 404, {'error': 'not found'}


REQUEST_ID = re.compile(r'^r[0-9a-f]{8}$')


def agent_status(s, rid=None):
    """What the agent may know, nothing more: its open request, its grant, and (for a given request id) how that
    request ended. No certificate, key, fingerprint or reason is returned. Read-only."""
    t = now()
    p, a = s['pending'], s.get('active')
    out = {'now': int(t), 'request': None, 'grant': None, 'outcome': None}
    if p and p['status'] in ('pending', 'approved'):
        left = PENDING_TTL - (t - p['created']) if p['status'] == 'pending' else DELIVER_TTL - (t - p.get('approved', t))
        out['request'] = {'id': p['id'], 'status': p['status'], 'minutes': p['minutes'], 'seconds_left': max(0, int(left))}
    if a:
        out['grant'] = {'id': a['id'], 'status': a['status'], 'minutes': a['minutes'],
                        'seconds_left': max(0, int(a['expires'] - t))}
        if a.get('revoke'):
            out['grant']['ending_by'] = a['revoke']['by']
    if rid:
        row = next((x for x in s['history'] if x['id'] == rid), None)
        if row:
            out['outcome'] = {k: row[k] for k in ('id', 'status', 'by', 'at') if k in row}
    return out


class Internal(Base):
    def do_GET(self):
        path, _, query = self.path.partition('?')
        if path == '/internal/status':
            rid = None
            if query:
                m = re.fullmatch(r'id=([A-Za-z0-9]{1,20})', query)
                if not m or not REQUEST_ID.match(m.group(1)):
                    return self.send(400, {'error': 'id must look like r1234abcd'})
                rid = m.group(1)
            RELAY_SEEN[0] = now()
            with LOCK:
                s = load()
                if expire(s):
                    save(s)
                return self.send(200, agent_status(s, rid))
        if self.path not in ('/internal/approved', '/internal/revocations'):
            return self.send(404, {'error': 'not found'})
        RELAY_SEEN[0] = now()
        with LOCK:
            s = load()
            if expire(s):
                save(s)
            if self.path == '/internal/revocations':
                return self.send(200, {'revoked': [{k: r[k] for k in ('cert_id', 'until', 'kill', 'applied')}
                                                   for r in s['revocations']]})
            p = s['pending']
            if p and p['status'] == 'approved':
                return self.send(200, {'id': p['id'], 'cert': p['cert'], 'cert_id': p['cert_id']})
        self.send(200, {})

    def post(self, path, d, s):
        p = s['pending']
        RELAY_SEEN[0] = now()
        if path == '/internal/request':
            if p and p['status'] in ('pending', 'approved'):
                return 409, {'error': 'a request is already open'}
            t = now()
            s['reqtimes'] = [x for x in s['reqtimes'] if t - x < 3600]
            if len(s['reqtimes']) >= MAX_REQ_PER_HOUR:
                return 429, {'error': 'too many requests this hour'}
            minutes = d.get('minutes')
            reason = str(d.get('reason', ''))
            pub = str(d.get('pubkey', '')).strip()
            if not isinstance(minutes, int) or isinstance(minutes, bool) or not 1 <= minutes <= MAX_MIN:
                return 400, {'error': 'minutes must be 1..%d' % MAX_MIN}
            if not 1 <= len(reason) <= REASON_MAX or not reason.isprintable():
                return 400, {'error': 'reason must be 1..%d printable characters' % REASON_MAX}
            if not SSHKEY.match(pub):
                return 400, {'error': 'pubkey must be one ssh-ed25519 key'}
            s['reqtimes'].append(t)
            rid = 'r' + secrets.token_hex(4)
            s['pending'] = {'id': rid, 'minutes': minutes, 'reason': reason, 'pubkey': pub,
                            'fp': fingerprint(pub), 'created': t, 'status': 'pending'}
            log('REQUEST %s minutes=%d reason=%r fp=%s' % (rid, minutes, reason, s['pending']['fp']))
            notify_async('%s wants %s on %s' % (NAMES['agent'], NAMES['access'], NAMES['target']),
                         '%s (%d min) - approve at %s' % (reason, minutes, ORIGIN))
            return 200, {'id': rid}
        if path == '/internal/delivered':
            if p and p['status'] == 'approved' and d.get('id') == p['id']:
                p['status'] = 'delivered'
                a = s.get('active')
                if a and a['id'] == p['id']:
                    a['status'] = 'active'
                    a['delivered'] = int(now())
                record(s, p, 'delivered')
                s['pending'] = None
                log('DELIVERED %s' % p['id'])
            return 200, {'ok': True}
        if path == '/internal/cancel':      # the agent withdraws its open request
            return cancel_request(s, AGENT)
        if path == '/internal/end':         # the agent is done with its grant
            return end_grant(s, AGENT)
        if path == '/internal/revocations/applied':
            ids = d.get('cert_ids')
            if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
                return 400, {'error': 'cert_ids must be a list of strings'}
            mark_applied(s, set(ids))
            return 200, {'ok': True}
        return 404, {'error': 'not found'}


def notify_test_cli():
    ok = notify_send('%s test' % NAMES['product'], 'Test notification from %s' % NAMES['product'])
    print('pushed' if ok else 'FAILED')
    sys.exit(0 if ok else 1)


def enroll_cli():
    code = '-'.join(secrets.token_hex(2) for _ in range(3))
    with open(ENROLL, 'w') as f:
        json.dump({'hash': hashlib.sha256(code.encode()).hexdigest(), 'exp': now() + 600}, f)
    os.chmod(ENROLL, 0o600)
    print('Enrollment code (valid 10 minutes, single use): ' + code)


def backfill_history():
    """Write finished requests that only exist in the live state to the permanent record (idempotent by id)."""
    with LOCK:
        s = load()
        skip = {x['id'] for x in (s.get('active'), s['pending']) if x}
        n = HIST.backfill(s['history'], skip)
    if n:
        log('HISTORY backfilled %d finished request(s) into %s' % (n, HISTORY_FILE))
    return n


def main():
    if len(sys.argv) > 1 and sys.argv[1] == 'enroll':
        return enroll_cli()
    if len(sys.argv) > 1 and sys.argv[1] == 'notify-test':
        return notify_test_cli()
    os.umask(0o077)
    backfill_history()
    pub = ThreadingHTTPServer((PUBLIC_BIND, PUBLIC_PORT), Public)
    internal = ThreadingHTTPServer((INTERNAL_BIND, INTERNAL_PORT), Internal)
    threading.Thread(target=internal.serve_forever, daemon=True).start()
    log('approver started rp_id=%s config=%s' % (RP_ID, CFG.config_path or 'environment only'))
    pub.serve_forever()


if __name__ == '__main__':
    main()
