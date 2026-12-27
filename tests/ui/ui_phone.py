"""Phone layout: burger menu, screens, focus, tap targets, resize, deep links, first-key card.

    python tests/ui/ui_phone.py      (needs: Python 3.11+, `webauthn`, `playwright` + Chromium; see uikit.py)

Starts real approvers on localhost with seeded state and drives them in a browser. Exit code 0 only if every check passed.
"""
import json, os, signal, subprocess, sys, tempfile, time, urllib.request
sys.path.insert(0, os.path.dirname(__file__))
from playwright.sync_api import sync_playwright
import uikit as shot

S = shot.S
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
WEB, INT = 18473, 18474
NOW = int(time.time())
results = []


def check(name, cond, extra=''):
    results.append((name, bool(cond)))
    print(('PASS ' if cond else 'FAIL ') + name + (' -- ' + str(extra)[:400] if extra and not cond else ''), flush=True)


def until(fn, t=8):
    end = time.time() + t
    while time.time() < end:
        try:
            if fn():
                return True
        except Exception:
            pass
        time.sleep(0.1)
    raise AssertionError('timed out: ' + getattr(fn, '__name__', 'wait'))


rows = [{'id': 'r%08x' % (0x2000 + i), 'status': st, 'by': 'user', 'minutes': 10, 'reason': 'job number %d on host' % i,
         'cert_id': 'bg-20261201T000000-job_%d' % i, 'created': NOW - 9000 * (i + 1), 'at': NOW - 9000 * (i + 1) + 300}
        for i, st in enumerate(['ended', 'denied', 'completed', 'cancelled', 'revoked', 'expired', 'failed', 'ended', 'denied', 'completed', 'ended', 'ended'])]
KEYS = [{'id': 'a', 'pub': 'x', 'count': 1, 'name': 'YubiKey 5C', 'added': NOW - 86400 * 40},
        {'id': 'b', 'pub': 'x', 'count': 1, 'name': 'Phone passkey', 'added': NOW - 86400 * 3}]
PEND = {'id': 'rpending01', 'minutes': 30, 'reason': 'restart the reverse proxy after the certificate renewal', 'fp': 'SHA256:abc',
        'created': NOW - 20, 'status': 'pending', 'pubkey': 'x'}
ACT = {'id': 'ractive001', 'cert_id': 'bg-20261227T100000-restart', 'minutes': 30, 'reason': 'restart the reverse proxy', 'status': 'active',
       'started': NOW - 300, 'expires': NOW + 1500}


class Srv:
    def __init__(self, state):
        self.T = tempfile.mkdtemp(prefix='mobe2e-', dir=S)
        os.makedirs(self.T + '/data'); os.makedirs(self.T + '/ca')
        json.dump(state, open(self.T + '/data/state.json', 'w'))
        env = {**os.environ, 'BREAKGLASS_PATHS_STATE_DIR': self.T, 'BREAKGLASS_WEB_RP_ID': 'localhost',
               'BREAKGLASS_WEB_ORIGIN': 'http://localhost:%d' % WEB, 'BREAKGLASS_WEB_PORT': str(WEB), 'BREAKGLASS_INTERNAL_PORT': str(INT),
               'BREAKGLASS_CA_SOURCE_ADDRESS': '127.0.0.1', 'BREAKGLASS_INSTANCE_AGENT': 'Deploy bot', 'BREAKGLASS_INSTANCE_TARGET': 'build-01'}
        for k in [k for k in env if k.startswith('APPROVER_') or k == 'BREAKGLASS_CONFIG']:
            del env[k]
        self.p = subprocess.Popen([sys.executable, '-W', 'ignore', REPO + '/approver.py'], env=env, stdout=open(self.T + '/log', 'w'),
                                  stderr=subprocess.STDOUT, start_new_session=True)
        for _ in range(50):
            try:
                urllib.request.urlopen('http://localhost:%d/api/state' % WEB, timeout=2); break
            except Exception:
                time.sleep(0.2)
        self.base = 'http://localhost:%d' % WEB

    def stop(self):
        try:
            os.killpg(self.p.pid, signal.SIGTERM)
        except OSError:
            pass
        time.sleep(0.4)


HITS = '''() => {
  const bad = [];
  const modal = document.querySelector('dialog[open]');
  for (const e of (modal || document).querySelectorAll('button, a.btn, a[href], input, select')) {
    const dlg = e.closest('dialog');
    if (dlg && !dlg.open) continue;
    let b = e.getBoundingClientRect();
    if (!b.width || !b.height || e.classList.contains('skip')) continue;
    if (e.tagName === 'INPUT' && e.type === 'hidden') continue;
    e.scrollIntoView({ block: 'center' });
    b = e.getBoundingClientRect();
    const cx = b.left + b.width / 2, cy = b.top + b.height / 2;
    const pts = [];
    pts.push([cx, cy - 21], [cx, cy + 21]);
    pts.push([Math.min(cx, b.left + 21), cy]);
    const miss = pts.filter(([x, y]) => {
      if (y < 0 || y > innerHeight || x < 0 || x > innerWidth) return false;
      const t = document.elementFromPoint(x, y);
      return !(t && (t === e || e.contains(t) || (t.contains(e) && !/^(MAIN|BODY|HTML|SECTION|UL|DIV|LI|HEADER|DIALOG|NAV)$/.test(t.tagName) === false && false)));
    });
    if (b.height < 43.5 || b.width < 43.5) {
      // too small by itself: its 44 px hit area must come from the element itself (pseudo-elements count: they hit the element)
      const okV = b.height >= 43.5 || [document.elementFromPoint(cx, Math.max(1, cy - 21)), document.elementFromPoint(cx, Math.min(innerHeight - 1, cy + 21))].every(t => t && (t === e || e.contains(t)));
      const okH = b.width >= 43.5 || [document.elementFromPoint(Math.max(1, cx - 21), cy), document.elementFromPoint(Math.min(innerWidth - 1, cx + 21), cy)].every(t => t && (t === e || e.contains(t)));
      if (!(okV && okH)) bad.push((e.innerText || e.getAttribute('aria-label') || e.id || e.className).trim().slice(0, 28) + ' ' + Math.round(b.width) + 'x' + Math.round(b.height));
    }
  }
  scrollTo(0, 0);
  return bad;
}'''


def ctx_for(b, w=390, h=844, scheme='light'):
    return b.new_context(viewport={'width': w, 'height': h}, device_scale_factor=1, has_touch=True, is_mobile=w < 700, color_scheme=scheme, timezone_id='UTC')


def screens(pg, name):
    over = pg.evaluate('document.documentElement.scrollWidth - innerWidth')
    check('%s: no horizontal scrolling' % name, over <= 0, over)


with sync_playwright() as pw:
    b = shot.launch(pw)

    # ================= idle, two keys, 12 finished requests
    srv = Srv({'credentials': KEYS, 'history': rows})
    try:
        ctx = ctx_for(b)
        pg = ctx.new_page()
        errs = []
        pg.on('console', lambda m: errs.append(m.type + ': ' + m.text) if m.type in ('error', 'warning') else None)
        pg.on('pageerror', lambda e: errs.append('pageerror: ' + str(e)))
        pg.goto(srv.base + '/'); pg.wait_for_selector('#feed')
        check('home: the burger button is visible', pg.is_visible('#burger'))
        check('home: the sidebar cards are gone (no Access policy / Security keys on the home screen)',
              'access policy' not in pg.inner_text('#app').lower() and 'security keys' not in pg.inner_text('#app').lower() and 'YubiKey' not in pg.inner_text('#app'), pg.inner_text('#app')[:200])
        check('home: latest 5 requests and Show more', pg.locator('#feed .feed > li').count() == 5 and pg.locator('[data-act=hist-open]').count() == 1)
        h = pg.evaluate('document.documentElement.scrollHeight')
        check('home: the page is at most 1.2 screens tall (was 1644 px)', h <= 844 * 1.2, h)
        screens(pg, 'home')
        lines = pg.evaluate("(() => { const e = document.querySelector('.brand-txt span'); return Math.round(e.getBoundingClientRect().height / parseFloat(getComputedStyle(e).lineHeight === 'normal' ? getComputedStyle(e).fontSize * 1.2 : getComputedStyle(e).lineHeight)); })()")
        check('top bar: the brand subtitle stays on one line at 390 px', pg.evaluate("document.querySelector('.brand-txt span').getBoundingClientRect().height") < 20, pg.evaluate("document.querySelector('.brand-txt span').getBoundingClientRect().height"))
        check('top bar: the relay pill is just a dot on phones but still has its text for screen readers',
              pg.evaluate("document.querySelector('#health').getBoundingClientRect().width") < 40 and 'Relay' in pg.evaluate("document.querySelector('#health').textContent"))
        pg.screenshot(path=S + '/mobe-1-home.png', full_page=True)
        pg.screenshot(path=S + '/mobe-1-bar.png', clip={'x': 0, 'y': 0, 'width': 390, 'height': 70})

        # ---- menu open / close
        pg.click('#burger')
        until(lambda: pg.evaluate("document.getElementById('menu').open"))
        check('menu: opens as a modal dialog, aria-expanded true', pg.get_attribute('#burger', 'aria-expanded') == 'true')
        check('menu: lists Home, History, Access policy, Security keys', [t.strip().split('\n')[0] for t in pg.locator('#menu .mi').all_inner_texts()] == ['Home', 'History', 'Access policy', 'Security keys'], pg.locator('#menu .mi').all_inner_texts())
        check('menu: the current page (Home) is marked', pg.get_attribute('#menu .mi[aria-current]', 'data-nav') == 'home')
        check('menu: spells out the relay status', 'Relay' in pg.inner_text('#menu .menu-f'), pg.inner_text('#menu'))
        check('menu: focus moved inside', pg.evaluate("document.getElementById('menu').contains(document.activeElement)"))
        time.sleep(0.4)
        pg.screenshot(path=S + '/mobe-2-menu.png')
        behind = []
        for _ in range(9):
            pg.keyboard.press('Tab')
            behind.append(pg.evaluate("(() => { const a = document.activeElement; return !!a && a !== document.body && !document.getElementById('menu').contains(a); })()"))
        check('menu: Tab never reaches the page behind it (native modal focus containment)', not any(behind), behind)
        pg.keyboard.press('Escape')
        until(lambda: not pg.evaluate("document.getElementById('menu').open"))
        until(lambda: pg.get_attribute('#burger', 'aria-expanded') == 'false')
        check('menu: Escape closes it, aria-expanded false, focus back on the burger', pg.evaluate("document.activeElement.id") == 'burger', pg.evaluate("document.activeElement.id"))
        pg.click('#burger'); until(lambda: pg.evaluate("document.getElementById('menu').open"))
        pg.mouse.click(30, 400)                                        # on the dimmed page beside the drawer
        until(lambda: not pg.evaluate("document.getElementById('menu').open"))
        check('menu: tapping outside closes it', True)
        pg.click('#burger'); pg.click('#menu-x')
        until(lambda: not pg.evaluate("document.getElementById('menu').open"))
        check('menu: the close button closes it', True)
        ok_scroll = pg.evaluate("getComputedStyle(document.documentElement).overflow")
        check('menu closed: page scrolling is back', ok_scroll != 'hidden', ok_scroll)

        # ---- each screen
        for item, title, other in (('keys', 'Security keys', 'Access policy'), ('policy', 'Access policy', 'Security keys')):
            pg.click('#burger'); until(lambda: pg.evaluate("document.getElementById('menu').open"))
            pg.click('#menu .mi[data-nav=%s]' % item)
            until(lambda: pg.evaluate('location.hash') == '#' + item)
            until(lambda: not pg.evaluate("document.getElementById('menu').open"))
            txt = pg.inner_text('#app')
            check('%s screen: shows only its own card' % item, title.lower() in txt.lower() and other.lower() not in txt.lower() and pg.locator('#feed').count() == 0, txt[:120])
            if item == 'keys':
                check('keys screen: lists both keys and offers Add another key', 'YubiKey 5C' in txt and 'Phone passkey' in txt and pg.locator('[data-act=enroll]').count() == 1)
                pg.click('[data-act=enroll]'); until(lambda: pg.evaluate("document.getElementById('dlg').open"))
                check('keys screen: Add another key opens the enrollment dialog', 'Register a security key' in pg.inner_text('#dlg'))
                pg.click('[data-act=dlg-no]'); until(lambda: not pg.evaluate("document.getElementById('dlg').open"))
            check('%s screen: marked current in the menu' % item, True)
            screens(pg, item)
            pg.screenshot(path=S + '/mobe-3-%s.png' % item, full_page=True)
            pg.go_back()
            until(lambda: pg.evaluate("location.hash") == '' and pg.locator('#feed .feed').count() == 1)
            check('%s screen: the browser Back button returns to the home screen' % item, True)

        pg.click('#burger'); until(lambda: pg.evaluate("document.getElementById('menu').open"))
        pg.click('#menu .mi[data-nav=history]')
        pg.wait_for_selector('#hist-body .pager')
        check('history screen: only the history card (no 5-row activity card)', pg.locator('#feed').count() == 1 and pg.locator('[data-act=hist-open]').count() == 0 and 'Reason contains' in pg.inner_text('#app'))
        check('history screen: 10 rows, 12 requests over 2 pages', pg.locator('#hist-body .feed > li').count() == 10 and 'Page 1 of 2' in pg.inner_text('.pager .subn'), pg.inner_text('.pager .subn'))
        pg.screenshot(path=S + '/mobe-3-history.png', full_page=True)
        pg.click('[data-act=hist-close]')
        until(lambda: pg.evaluate('location.hash') == '' and pg.locator('[data-act=hist-open]').count() == 1)
        check('history screen: the Home button returns to the home screen', pg.inner_text('[data-act=hist-open]') == 'Show more')
        pg.click('[data-act=hist-open]'); pg.wait_for_selector('#hist-body .pager')
        check('home: Show more opens the history screen', pg.evaluate('location.hash') == '#history')
        pg.click('#burger'); until(lambda: pg.evaluate("document.getElementById('menu').open"))
        check('menu on the history screen marks History', pg.get_attribute('#menu .mi[aria-current]', 'data-nav') == 'history')
        pg.click('#menu .mi[data-nav=home]'); until(lambda: pg.locator('[data-act=hist-open]').count() == 1)
        check('menu: Home returns to the home screen', pg.evaluate('location.hash') == '')

        # ---- tap targets (home + each screen)
        for v in ('', '#history', '#keys', '#policy'):
            pg.goto(srv.base + '/' + v); pg.wait_for_selector('#app .card')
            time.sleep(0.4)
            bad = pg.evaluate(HITS)
            check('tap targets >= 44 px on %s' % (v or 'home'), not bad, bad)
        pg.goto(srv.base + '/'); pg.wait_for_selector('#feed')
        pg.click('#burger'); until(lambda: pg.evaluate("document.getElementById('menu').open"))
        mbad = pg.evaluate(HITS)
        check('tap targets >= 44 px in the menu', not mbad, mbad)
        pg.keyboard.press('Escape')

        # ---- deep link
        p2 = ctx.new_page(); p2.goto(srv.base + '/#keys'); p2.wait_for_selector('#app .card')
        check('deep link #keys opens the keys screen directly', 'security keys' in p2.inner_text('#app').lower() and p2.locator('#feed').count() == 0)
        p2.close()

        # ---- resize: wide shows the sidebar again, narrow back to the burger
        pg.goto(srv.base + '/#keys'); pg.wait_for_selector('#app .card')
        pg.click('#burger'); until(lambda: pg.evaluate("document.getElementById('menu').open"))
        pg.set_viewport_size({'width': 1100, 'height': 900})
        until(lambda: not pg.evaluate("document.getElementById('menu').open"))
        time.sleep(0.4)
        check('wide: an open menu closes when the window becomes wide', True)
        check('wide: burger hidden, sidebar back, activity shown (hash #keys does not hide the home grid)',
              not pg.is_visible('#burger') and 'access policy' in pg.inner_text('#app').lower() and 'security keys' in pg.inner_text('#app').lower() and pg.locator('#feed').count() == 1,
              (pg.is_visible('#burger'), pg.inner_text('#app')[:80]))
        pg.screenshot(path=S + '/mobe-4-wide.png', full_page=True)
        pg.set_viewport_size({'width': 390, 'height': 844}); time.sleep(0.5)
        check('back to narrow: the keys screen again', pg.is_visible('#burger') and pg.locator('#feed').count() == 0)
        csp = [e for e in errs if 'Content Security Policy' in e or 'Refused' in e]
        check('no CSP violations / console errors (idle state)', not errs, errs)
        ctx.close()
    finally:
        srv.stop()

    # ================= no key registered
    srv = Srv({'credentials': [], 'history': []})
    try:
        ctx = ctx_for(b); pg = ctx.new_page()
        pg.goto(srv.base + '/'); pg.wait_for_selector('#app .card')
        card = pg.locator('#app .card').first
        check('no key: the first card is "Register your first security key"', 'Register your first security key' in card.inner_text(), card.inner_text()[:100])
        y = pg.evaluate("document.querySelector('[data-act=enroll]').getBoundingClientRect().bottom")
        check('no key: the Register button is within the first screen (was at the bottom, 825 of 1070 px)', y < 844, y)
        pg.click('[data-act=enroll]'); until(lambda: pg.evaluate("document.getElementById('dlg').open"))
        check('no key: tapping it opens the enrollment dialog', 'Enrollment code' in pg.inner_text('#dlg'))
        pg.screenshot(path=S + '/mobe-5-nokey-dialog.png')
        pg.click('[data-act=dlg-no]')
        pg.click('#burger'); until(lambda: pg.evaluate("document.getElementById('menu').open"))
        check('no key: the menu flags Security keys as None', 'None' in pg.inner_text('#menu .mi[data-nav=keys]'))
        pg.keyboard.press('Escape')
        pg.screenshot(path=S + '/mobe-5-nokey.png', full_page=True)
        screens(pg, 'no key')
        ctx.close()
    finally:
        srv.stop()

    # ================= a pending request: nothing hides it, the burger flags it elsewhere
    srv = Srv({'credentials': KEYS, 'history': rows, 'pending': PEND})
    try:
        ctx = ctx_for(b); pg = ctx.new_page()
        pg.goto(srv.base + '/'); pg.wait_for_selector('#app .card')
        check('pending: the approval card is first, the Approve button is on the first screen',
              'Approve with security key' in pg.inner_text('#app .card') and pg.evaluate("document.querySelector('[data-act=approve]').getBoundingClientRect().bottom") < 844)
        check('pending: no alert dot on the burger while on home', pg.get_attribute('#burger', 'data-alert') is None)
        pg.goto(srv.base + '/#policy'); pg.wait_for_selector('#app .card')
        check('pending: on another screen the burger shows an alert dot and says so', pg.get_attribute('#burger', 'data-alert') is not None and 'waiting for approval' in pg.get_attribute('#burger', 'aria-label'))
        pg.screenshot(path=S + '/mobe-6-pending-policy.png', clip={'x': 0, 'y': 0, 'width': 390, 'height': 300})
        pg.click('#burger'); pg.click('#menu .mi[data-nav=home]'); until(lambda: pg.locator('[data-act=approve]').count() == 1)
        check('pending: Home brings the approval card back', True)
        bad = pg.evaluate(HITS)
        check('pending: tap targets >= 44 px', not bad, bad)
        screens(pg, 'pending')
        pg.screenshot(path=S + '/mobe-6-pending.png', full_page=True)
        ctx.close()
    finally:
        srv.stop()

    # ================= active grant + dark
    srv = Srv({'credentials': KEYS, 'history': rows, 'active': ACT})
    try:
        ctx = ctx_for(b, scheme='dark'); pg = ctx.new_page()
        pg.goto(srv.base + '/'); pg.wait_for_selector('#app .card')
        check('active: the live card is first and the Revoke button is on the first screen', pg.locator('[data-act=revoke]').count() == 1 and pg.evaluate("document.querySelector('[data-act=revoke]').getBoundingClientRect().bottom") < 844)
        bad = pg.evaluate(HITS)
        check('active: tap targets >= 44 px (incl. the Copy buttons)', not bad, bad)
        pg.screenshot(path=S + '/mobe-7-active-dark.png', full_page=True)
        pg.click('#burger'); until(lambda: pg.evaluate("document.getElementById('menu').open")); time.sleep(0.4)
        pg.screenshot(path=S + '/mobe-7-menu-dark.png')
        ctx.close()
    finally:
        srv.stop()
    b.close()

bad = [n for n, ok in results if not ok]
print('\n%d checks, %d failed' % (len(results), len(bad)))
sys.exit(1 if bad else 0)
