"""Regenerate the README screenshots from the real page, with neutral demo data.

    python tests/ui/make_screenshots.py [--out assets/screenshots]

Starts a real approver on localhost with a seeded state (a "Deploy bot" asking for access to "build-01"), plays the relay
(polls the internal API so the page shows it online) and photographs three phone screens and one desktop screen, each in the
dark and the light theme. Needs the same things as the other checks in this folder (see uikit.py): Python 3.11+, `webauthn`,
`playwright` + Chromium. If Pillow is installed the images get rounded corners; without it they stay square.
No real site data is used: names, reasons and fingerprints below are made up.

    python tests/ui/make_screenshots.py --mockups [--out assets/screenshots]

also renders the README hero (tests/ui/mockup/: a 3D laptop with the home page and a phone with the active grant, CC0 models, three.js)
into <out>/../mockups/hero-{dark,light}.png.
"""
import json, os, re, shutil, signal, subprocess, sys, tempfile, threading, time, urllib.request
sys.path.insert(0, os.path.dirname(__file__))
import uikit as shot

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
WEB, INT = 18531, 18532
NOW = int(time.time())
H, D = 3600, 86400

ROWS = [
    ('ended', 'user', 20, 'Restart the reverse proxy after the certificate renewal', 3 * H, 'ended early by the agent'),
    ('denied', 'user', 60, 'Reinstall the build toolchain on the CI runner', 7 * H, ''),
    ('completed', 'user', 15, 'Rotate the database backup key and re-run the nightly job', 1 * D + 2 * H, ''),
    ('ended', 'user', 30, 'Apply the pending security updates and reboot', 2 * D + 5 * H, ''),
    ('expired', 'user', 10, 'Look at why the log shipper stopped sending', 4 * D, ''),
    ('revoked', 'user', 45, 'Resize the data volume', 6 * D, ''),
    ('completed', 'user', 25, 'Debug the failing health check on the staging node', 8 * D, ''),
    ('ended', 'user', 15, 'Clear the stuck job queue', 9 * D, ''),
]
KEYS = [{'id': 'a', 'pub': 'x', 'count': 14, 'name': 'Security key', 'added': NOW - 40 * D},
        {'id': 'b', 'pub': 'x', 'count': 3, 'name': 'Backup key', 'added': NOW - 12 * D}]


def history():
    """Oldest first, like the file the approver keeps (the page shows the newest on top)."""
    out = []
    for i, (st, by, mins, why, age, note) in enumerate(ROWS):
        slug = '_'.join(re.sub(r'[^a-z0-9 ]', '', why.lower()).split()[:3])
        out.append({'id': 'r%08x' % (0x5100 + i), 'status': st, 'by': by, 'minutes': mins, 'reason': why,
                    'cert_id': 'bg-%s-%s' % (time.strftime('%Y%m%dT%H%M%S', time.gmtime(NOW - age)), slug),
                    'created': NOW - age, 'at': NOW - age + 240})
    return out[::-1]


PENDING = {'id': 'rpending01', 'minutes': 30, 'reason': 'Restart the reverse proxy after the certificate renewal',
           'fp': 'SHA256:8Fz2kQ0m1vXlR7nHcT4sYwUJd9eAaPbGoKqL3iNhZtE', 'created': NOW - 25, 'status': 'pending', 'pubkey': 'x'}
REMAINING = 34 * 60 + 49       # the grant is shown about 34:46 before its end: the ring is visibly part-way, so it reads as a counter


def active():
    """A 45-minute grant with REMAINING seconds left, computed when the server starts (the page takes about 3 s to settle)."""
    t = int(time.time())
    return {'id': 'ractive001', 'cert_id': 'bg-20261227T100000-restart_proxy', 'minutes': 45,
            'reason': 'Apply the pending security updates and reboot the build host', 'status': 'active',
            'started': t - (45 * 60 - REMAINING), 'expires': t + REMAINING}


class Srv:
    def __init__(self, state):
        self.T = tempfile.mkdtemp(prefix='screens-')
        os.makedirs(self.T + '/data'); os.makedirs(self.T + '/ca')
        json.dump(state, open(self.T + '/data/state.json', 'w'))
        env = {**os.environ, 'BREAKGLASS_PATHS_STATE_DIR': self.T, 'BREAKGLASS_WEB_RP_ID': 'localhost',
               'BREAKGLASS_WEB_ORIGIN': 'http://localhost:%d' % WEB, 'BREAKGLASS_WEB_PORT': str(WEB), 'BREAKGLASS_INTERNAL_PORT': str(INT),
               'BREAKGLASS_CA_SOURCE_ADDRESS': '192.0.2.10', 'BREAKGLASS_INSTANCE_AGENT': 'Deploy bot', 'BREAKGLASS_INSTANCE_TARGET': 'build-01'}
        for k in [k for k in env if k.startswith('APPROVER_') or k == 'BREAKGLASS_CONFIG']:
            del env[k]
        self.p = subprocess.Popen([sys.executable, '-W', 'ignore', REPO + '/approver.py'], env=env, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, start_new_session=True)
        self.base = 'http://localhost:%d' % WEB
        for _ in range(100):
            try:
                urllib.request.urlopen(self.base + '/api/state', timeout=2); break
            except Exception:
                time.sleep(0.1)
        self.alive = True
        threading.Thread(target=self.play_relay, daemon=True).start()

    def play_relay(self):                       # the page shows "relay online" while something polls the internal API
        while self.alive:
            try:
                urllib.request.urlopen('http://localhost:%d/internal/revocations' % INT, timeout=2).read()
            except Exception:
                pass
            time.sleep(1)

    def stop(self):
        self.alive = False
        try:
            os.killpg(self.p.pid, signal.SIGTERM)
        except OSError:
            pass
        time.sleep(0.3)


def round_corners(path, radius):
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return
    im = Image.open(path).convert('RGBA')
    mask = Image.new('L', im.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, im.width - 1, im.height - 1], radius=radius, fill=255)
    im.putalpha(mask)
    im.save(path, optimize=True)


def main():
    out = os.path.join(REPO, 'assets', 'screenshots')
    if '--out' in sys.argv:
        out = os.path.abspath(sys.argv[sys.argv.index('--out') + 1])
    os.makedirs(out, exist_ok=True)
    from playwright.sync_api import sync_playwright
    base_state = {'credentials': KEYS, 'pending': None, 'reqtimes': [], 'chal': {}, 'revocations': [], 'history': history(), 'active': None}
    scenes = [
        ('pending', dict(base_state, pending=PENDING), '/', 'phone'),
        ('active', lambda: dict(base_state, active=active()), '/', 'phone'),
        ('history', base_state, '/#history', 'phone'),
        ('desktop', lambda: dict(base_state, active=active()), '/', 'desktop'),
    ]
    if '--mockups' in sys.argv:         # the laptop's screen is 16:10: its own capture, only for the mockup (not written to assets/screenshots)
        scenes.append(('laptop', lambda: dict(base_state, active=active()), '/', 'laptop'))
    raw_dir = tempfile.mkdtemp(prefix='raw-shots-')
    with sync_playwright() as pw:
        b = shot.launch(pw)
        for name, state, path, kind in scenes:
            for scheme in ('dark', 'light'):
                srv = Srv(state() if callable(state) else state)       # a fresh server per picture: the countdown starts at the same value
                try:
                    vp = {'phone': {'width': 390, 'height': 860}, 'laptop': {'width': 1040, 'height': 650}}.get(kind, {'width': 1180, 'height': 760})
                    ctx = b.new_context(viewport=vp, device_scale_factor=2, has_touch=kind == 'phone', is_mobile=kind == 'phone',
                                        color_scheme=scheme, timezone_id='UTC', locale='en-US')
                    pg = ctx.new_page()
                    pg.goto(srv.base + path)
                    pg.wait_for_selector('#app .card, #app .feed, #app .hero, #app', timeout=10000)
                    pg.wait_for_timeout(1500)       # the ring animates, the relay dot turns green after the first poll
                    if name == 'history':
                        pg.wait_for_selector('#app li', timeout=10000)
                    if kind == 'laptop':
                        pg.screenshot(path=os.path.join(raw_dir, '%s-%s.png' % (name, scheme)))
                        ctx.close()
                        continue
                    dest = os.path.join(out, '%s-%s.png' % (name, scheme))
                    pg.screenshot(path=dest)
                    if kind == 'phone':
                        shutil.copy(dest, os.path.join(raw_dir, '%s-%s.png' % (name, scheme)))     # square corners: the 3D screen has its own
                    round_corners(dest, 56 if kind == 'phone' else 28)
                    print('wrote', os.path.relpath(dest, REPO), os.path.getsize(dest) // 1024, 'KB')
                    ctx.close()
                finally:
                    srv.stop()
        b.close()
    if '--mockups' in sys.argv:
        mock_out = os.path.join(os.path.dirname(out), 'mockups')
        for scheme in ('dark', 'light'):
            subprocess.run([sys.executable, os.path.join(REPO, 'tests', 'ui', 'mockup', 'make_mockups.py'),
                            os.path.join(raw_dir, 'laptop-%s.png' % scheme), os.path.join(raw_dir, 'active-%s.png' % scheme),
                            '--preset', 'hero', '--width', '1800', '--out', mock_out, '--name', 'hero-' + scheme], check=True)
    shutil.rmtree(raw_dir, ignore_errors=True)


if __name__ == '__main__':
    main()
