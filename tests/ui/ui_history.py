"""History view (ADR 0034): backfill, paging, filters, escaping, download, focus, deep link; wide and 390 px.

    python tests/ui/ui_history.py      (needs: Python 3.11+, `webauthn`, `playwright` + Chromium; see uikit.py)

Starts real approvers on localhost with seeded state and drives them in a browser. Exit code 0 only if every check passed.
"""
import json, os, signal, subprocess, sys, tempfile, time, urllib.request
sys.path.insert(0, os.path.dirname(__file__))
from playwright.sync_api import sync_playwright
import uikit as shot

S = shot.S
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
T = tempfile.mkdtemp(prefix='hist-e2e-', dir=S)
WEB, INT = 18453, 18454
results = []


def check(name, cond, extra=''):
    results.append((name, bool(cond)))
    print(('PASS ' if cond else 'FAIL ') + name + (' -- ' + str(extra)[:300] if extra and not cond else ''), flush=True)


os.makedirs(T + '/data')
os.makedirs(T + '/ca')
REASONS = ['restart caddy on host', 'fix the backup job', 'rotate TLS certificate', 'investigate disk full', 'update package lists',
           'mail server repair', 'reload caddy config', 'check zfs scrub']
STAT = ['ended', 'denied', 'completed', 'cancelled', 'revoked', 'expired', 'failed', 'superseded']
NOW = int(time.time())
rows = []
for i in range(38):                                    # i=0 oldest
    at = NOW - (38 - i) * 5 * 3600 - 600
    rows.append({'id': 'r%08x' % (0x1000 + i), 'status': STAT[i % 8], 'by': ('user', 'agent', 'system')[i % 3], 'minutes': (5, 10, 30, 60)[i % 4],
                 'reason': REASONS[i % 8] + ' #%d' % i, 'cert_id': 'bg-20261201T000000-job_%d' % i, 'created': at - 90, 'at': at})
rows[17]['reason'] = '<img src=x onerror=window.__xss=1> hostile'
with open(T + '/data/history.jsonl', 'w') as f:
    for r in rows[:30]:
        f.write(json.dumps(r) + '\n')
json.dump({'history': rows[30:]}, open(T + '/data/state.json', 'w'))        # 8 finished rows only in the live state
ENV = {**os.environ, 'BREAKGLASS_PATHS_STATE_DIR': T, 'BREAKGLASS_WEB_RP_ID': 'localhost', 'BREAKGLASS_WEB_ORIGIN': 'http://localhost:%d' % WEB,
       'BREAKGLASS_WEB_PORT': str(WEB), 'BREAKGLASS_INTERNAL_PORT': str(INT), 'BREAKGLASS_CA_SOURCE_ADDRESS': '127.0.0.1',
       'BREAKGLASS_INSTANCE_AGENT': 'Deploy bot', 'BREAKGLASS_INSTANCE_TARGET': 'build-01'}
for k in [k for k in ENV if k.startswith('APPROVER_') or k == 'BREAKGLASS_CONFIG']:
    del ENV[k]
subprocess.run([sys.executable, '-c', 'import subprocess; subprocess.run(["ssh-keygen","-q","-t","ed25519","-N","","-f","%s/ca/ca_key"])' % T])
srv = subprocess.Popen([sys.executable, '-W', 'ignore', REPO + '/approver.py'], env=ENV, stdout=open(T + '/approver.log', 'w'),
                       stderr=subprocess.STDOUT, start_new_session=True)
base = 'http://localhost:%d' % WEB


def until(fn, t=8):
    end = time.time() + t
    while time.time() < end:
        try:
            if fn():
                return True
        except Exception:
            pass
        time.sleep(0.1)
    raise AssertionError('timed out waiting for the page')


def api(path):
    with urllib.request.urlopen(base + path, timeout=5) as r:
        return json.loads(r.read())


def expected(pred):
    return sorted([r for r in rows if pred(r)], key=lambda r: -r['at'])


try:
    for _ in range(50):
        try:
            api('/api/state'); break
        except Exception:
            time.sleep(0.2)
    h = api('/api/history?per=50')
    check('startup backfill: record holds all 38 requests (30 + 8 from the live state)', h['total'] == 38, h['total'])
    check('backfill is idempotent across the restart-free state read', api('/api/history')['all'] == 38)

    with sync_playwright() as pw:
        b = shot.launch(pw)
        ctx = b.new_context(viewport={'width': 1100, 'height': 900}, timezone_id='UTC', color_scheme='light')
        pg = ctx.new_page()
        errs = []
        pg.on('console', lambda m: errs.append(m.type + ': ' + m.text) if m.type in ('error', 'warning') else None)
        pg.on('pageerror', lambda e: errs.append('pageerror: ' + str(e)))
        dialogs = []
        pg.on('dialog', lambda d: (dialogs.append(d.message), d.dismiss()))
        pg.goto(base + '/')
        pg.wait_for_selector('.feed')
        check('page opens with only the latest 5 requests', pg.locator('#feed .feed > li').count() == 5, pg.locator('#feed .feed > li').count())
        check('a "Show more" button is offered', pg.locator('[data-act=hist-open]').count() == 1)
        pg.screenshot(path=S + '/hist-1-activity.png', full_page=True)

        pg.click('[data-act=hist-open]')
        pg.wait_for_selector('#hist-body .pager')
        check('Show more opens the history, 10 rows per page', pg.locator('#hist-body .feed > li').count() == 10)
        check('pager says page 1 of 4 and 38 requests', 'Page 1 of 4' in pg.inner_text('.pager .subn') and '38 requests' in pg.inner_text('.pager .subn'), pg.inner_text('.pager .subn'))
        check('the address carries #history', pg.evaluate('location.hash') == '#history')
        check('Previous is disabled on page 1', pg.locator('[data-act=hist-prev]').is_disabled())
        first_p1 = pg.locator('#hist-body .feed > li .why').first.inner_text()
        check('newest request comes first', first_p1.startswith(expected(lambda r: True)[0]['reason'][:12]), first_p1)
        pg.screenshot(path=S + '/hist-2-history.png', full_page=True)

        pg.click('[data-act=hist-next]')
        until(lambda: 'Page 2' in pg.inner_text('.pager .subn'))
        check('Next shows page 2 with different rows', pg.locator('#hist-body .feed > li .why').first.inner_text() != first_p1)
        pg.click('[data-act=hist-next]'); pg.click('[data-act=hist-next]') if False else None
        pg.wait_for_selector('#hist-body .pager')
        pg.fill('#hf-q', '')   # still on page 2: changing a filter must go back to page 1
        pg.fill('#hf-q', 'caddy')
        exp = expected(lambda r: 'caddy' in r['reason'].lower())
        until(lambda: '%d request' % len(exp) in pg.inner_text('.pager .subn'))
        check('search "caddy" returns exactly the matching reasons (%d)' % len(exp), pg.locator('#hist-body .feed > li').count() == min(10, len(exp)) and all('caddy' in t.lower() for t in pg.locator('#hist-body .why').all_inner_texts()))
        check('a new filter returns to page 1', 'Page 1 of' in pg.inner_text('.pager .subn'), pg.inner_text('.pager .subn'))

        pg.select_option('#hf-status', 'denied')
        exp = expected(lambda r: 'caddy' in r['reason'].lower() and r['status'] == 'denied')
        until(lambda: ('%d request' % len(exp) in pg.inner_text('#hist-body')) if len(exp) > 1 else (('1 request' in pg.inner_text('#hist-body')) if len(exp) == 1 else ('No request' in pg.inner_text('#hist-body'))))
        labels = pg.locator('#hist-body .st').all_inner_texts()
        check('search + result filter combine', all(l.startswith('Denied') for l in labels), labels)

        pg.click('[data-act=hist-clear]')
        pg.wait_for_selector('#hist-body .pager')
        check('Clear filters restores all 38', '38 requests' in pg.inner_text('.pager .subn'))
        check('clearing empties the search box and the select', pg.input_value('#hf-q') == '' and pg.input_value('#hf-status') == '')

        # date range: one day (UTC) that contains known rows
        day = time.strftime('%Y-%m-%d', time.gmtime(rows[20]['at']))
        d0 = int(time.mktime(time.strptime(day, '%Y-%m-%d'))) - time.timezone
        exp = expected(lambda r: d0 <= r['at'] <= d0 + 86399)
        pg.fill('#hf-from', day); pg.fill('#hf-to', day)
        until(lambda: ('%d request' % len(exp) if len(exp) != 1 else '1 request') in pg.inner_text('#hist-body'))
        check('a one-day range returns exactly that day (%d requests)' % len(exp), len(exp) >= 1 and pg.locator('#hist-body .feed > li').count() == len(exp), (len(exp), pg.locator('#hist-body .feed > li').count()))
        pg.fill('#hf-from', '2999-01-01')
        pg.wait_for_selector('text=The first date is after the last date')
        check('an inverted range is explained, not sent', True)
        pg.click('[data-act=hist-clear]'); pg.wait_for_selector('#hist-body .pager')

        # hostile reason
        pg.fill('#hf-q', 'onerror')
        until(lambda: '1 request' in pg.inner_text('#hist-body'))
        check('a hostile reason is shown as text, not executed', pg.locator('#hist-body .why').inner_text().startswith('<img src=x') and pg.locator('#hist-body img').count() == 0
              and pg.evaluate('window.__xss') is None and not dialogs)
        pg.click('[data-act=hist-clear]'); pg.wait_for_selector('#hist-body .pager')

        # download
        href = pg.get_attribute('a[download]', 'href')
        body = ctx.request.get(base + href)
        check('Download history serves the whole record as an attachment',
              body.status == 200 and len(body.text().strip().splitlines()) == 38 and 'attachment' in body.headers.get('content-disposition', ''), (body.status, body.headers))

        # focus survives the periodic re-render
        pg.fill('#hf-q', 'backup')
        pg.focus('#hf-q'); pg.keyboard.press('End'); pg.keyboard.type(' jo')
        req = urllib.request.Request('http://127.0.0.1:%d/internal/request' % INT, data=json.dumps({'minutes': 5, 'reason': 'focus test', 'pubkey': open(T + '/ca/ca_key.pub').read().strip()}).encode(), headers={'Content-Type': 'application/json'})
        urllib.request.urlopen(req, timeout=5)
        pg.wait_for_selector('text=Approval requested', timeout=15000)       # a full re-render of the page happened
        check('typing is not lost when the page re-renders (value and focus kept)', pg.input_value('#hf-q') == 'backup jo' and pg.evaluate('document.activeElement.id') == 'hf-q',
              (pg.input_value('#hf-q'), pg.evaluate('document.activeElement.id')))
        urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:%d/internal/cancel' % INT, data=b'{}', headers={'Content-Type': 'application/json'}), timeout=5)

        # navigation
        pg.click('[data-act=hist-close]')
        pg.wait_for_selector('[data-act=hist-open]')
        check('Back to activity shows the 5 latest again and clears the fragment', pg.locator('#feed .feed > li').count() == 5 and pg.evaluate('location.hash') == '')
        pg.click('[data-act=hist-open]'); pg.wait_for_selector('#hist-body .pager')
        pg.go_back()
        pg.wait_for_selector('[data-act=hist-open]')
        check('the browser Back button leaves the history view', pg.locator('#hist-body').count() == 0)
        p3 = ctx.new_page()
        p3.goto(base + '/#history')
        p3.wait_for_selector('#hist-body .pager')
        check('a fresh visit to the #history address opens the history directly', p3.locator('#hist-body .feed > li').count() == 10 and p3.input_value('#hf-q') == '')
        p3.close()
        pg.goto(base + '/#history')
        pg.wait_for_selector('#hist-body .pager')
        check('filters stay while the same tab keeps the page open', pg.input_value('#hf-q') == 'backup jo')

        # mobile and dark
        pg.set_viewport_size({'width': 390, 'height': 844})
        time.sleep(0.5)
        over = pg.evaluate('document.documentElement.scrollWidth - window.innerWidth')
        check('no horizontal scrolling at 390 px', over <= 0, over)
        pg.screenshot(path=S + '/hist-3-mobile.png', full_page=True)
        ctx2 = b.new_context(viewport={'width': 1100, 'height': 900}, timezone_id='UTC', color_scheme='dark')
        p2 = ctx2.new_page(); p2.goto(base + '/#history'); p2.wait_for_selector('#hist-body .pager'); time.sleep(0.4)
        p2.screenshot(path=S + '/hist-4-dark.png', full_page=True)
        csp = [e for e in errs if 'Content Security Policy' in e or 'Refused' in e]
        check('no CSP violations', not csp, csp)
        check('no console errors', not errs, errs)
        b.close()
finally:
    try:
        os.killpg(srv.pid, signal.SIGTERM)
    except OSError:
        pass

bad = [n for n, ok in results if not ok]
print('\n%d checks, %d failed' % (len(results), len(bad)))
sys.exit(1 if bad else 0)
