"""3D phone mockups of screenshots, rendered locally (three.js + a CC0 glTF phone, see ../../../assets/mockups/README or vendor/).

    python tests/ui/mockup/make_mockups.py shot1.png [shot2.png ...] --preset single --out out/ [--body '#2b2d33'] [--bg '#0d0f14,#1c2230']

Presets (the number of screenshots they use): single (1), duo (2: one in front, one behind), trio (3: fan). Every preset can also
be overridden by hand with --phone yaw,pitch,roll,x,y,scale (repeat once per screenshot).
Output: <name>.png, transparent unless --bg is given. Needs Python 3.11+, `playwright` + Chromium (software WebGL is enough) and
Pillow only for --bg / --width. A Chromium that needs special libraries: REHEARSAL_BROWSER_HELPER=<module> (as in uikit.py).
"""
import argparse
import base64
import functools
import http.server
import io
import os
import sys
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

# x/y in metres of the 15 cm model; yaw turns the phone about its vertical axis (negative = its face turns to the right)
PRESETS = {
    'single': [dict(yaw=-24, pitch=6, roll=0, x=0, y=0, scale=1.0)],
    'duo': [dict(yaw=-20, pitch=5, roll=0, x=-0.050, y=-0.004, scale=1.0, z=0.02),
            dict(yaw=-20, pitch=5, roll=0, x=0.052, y=0.012, scale=0.94, z=-0.03)],
    'trio': [dict(yaw=-18, pitch=5, roll=0, x=-0.098, y=-0.008, scale=0.92, z=-0.02),
             dict(yaw=-18, pitch=5, roll=0, x=0.0, y=0.0, scale=1.0, z=0.02),
             dict(yaw=-18, pitch=5, roll=0, x=0.098, y=-0.008, scale=0.92, z=-0.02)],
}
SIZE = {'single': (1300, 1700), 'duo': (1900, 1700), 'trio': (2500, 1700)}


def launch(pw):
    import importlib
    helper = os.environ.get('REHEARSAL_BROWSER_HELPER')
    if helper:
        return importlib.import_module(helper).launch(pw)
    # WebGL without a GPU: SwiftShader
    return pw.chromium.launch(headless=True, args=['--no-sandbox', '--use-angle=swiftshader', '--enable-unsafe-swiftshader',
                                                   '--ignore-gpu-blocklist'])


def serve():
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a, **k):
            pass
    h = functools.partial(Quiet, directory=HERE)
    srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), h)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def data_url(path):
    return 'data:image/png;base64,' + base64.b64encode(open(path, 'rb').read()).decode()


def gradient(spec, size):
    from PIL import Image
    cols = [c.lstrip('#') for c in spec.split(',')]
    rgb = [tuple(int(c[i:i + 2], 16) for i in (0, 2, 4)) for c in cols]
    if len(rgb) == 1:
        return Image.new('RGBA', size, rgb[0] + (255,))
    col = Image.new('RGBA', (1, size[1]))
    for y in range(size[1]):
        t = y / max(1, size[1] - 1)
        col.putpixel((0, y), tuple(round(rgb[0][k] + (rgb[1][k] - rgb[0][k]) * t) for k in range(3)) + (255,))
    return col.resize(size)


def crop_and_finish(png, bg, pad, width):
    from PIL import Image
    im = Image.open(io.BytesIO(png)).convert('RGBA')
    box = im.split()[-1].point(lambda a: 255 if a > 8 else 0).getbbox()
    if not box:
        raise RuntimeError('nothing was rendered')
    im = im.crop(box)
    canvas = Image.new('RGBA', (im.width + 2 * pad, im.height + 2 * pad), (0, 0, 0, 0))
    canvas.paste(im, (pad, pad), im)
    if bg:
        under = gradient(bg, canvas.size)
        under.alpha_composite(canvas)
        canvas = under
    if width and canvas.width > width:
        canvas = canvas.resize((width, round(canvas.height * width / canvas.width)), Image.LANCZOS)
    out = io.BytesIO()
    canvas.save(out, 'PNG', optimize=True)
    return out.getvalue()


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('shots', nargs='+')
    ap.add_argument('--preset', choices=list(PRESETS), default=None)
    ap.add_argument('--phone', action='append', default=[], metavar='yaw,pitch,roll,x,y,scale')
    ap.add_argument('--body', help='tint of the phone body, #rrggbb (default: the model\'s own slate blue)')
    ap.add_argument('--bg', help='#rrggbb or #top,#bottom behind the phones (default transparent)')
    ap.add_argument('--pad', type=int, default=48)
    ap.add_argument('--width', type=int, default=1600, help='maximum width of the result, 0 = as rendered')
    ap.add_argument('--out', default='.')
    ap.add_argument('--name', default=None, help='file name without extension (default: preset)')
    a = ap.parse_args()

    preset = a.preset or {1: 'single', 2: 'duo', 3: 'trio'}.get(len(a.shots), 'single')
    phones = [dict(p) for p in PRESETS[preset]]
    if a.phone:
        phones = []
        for spec in a.phone:
            yaw, pitch, roll, x, y, s = (float(v) for v in spec.split(','))
            phones.append(dict(yaw=yaw, pitch=pitch, roll=roll, x=x, y=y, scale=s))
    if len(phones) != len(a.shots):
        sys.exit('preset/--phone describe %d phone(s) but %d screenshot(s) were given' % (len(phones), len(a.shots)))
    for p, s in zip(phones, a.shots):
        p['image'] = data_url(s)
        if a.body:
            p['body'] = a.body
    w, h = SIZE.get(preset, (1900, 1700))

    from playwright.sync_api import sync_playwright
    srv = serve()
    os.makedirs(a.out, exist_ok=True)
    try:
        with sync_playwright() as pw:
            b = launch(pw)
            try:
                pg = b.new_context(viewport={'width': w, 'height': h}).new_page()
                errs = []
                pg.on('pageerror', lambda e: errs.append(str(e)))
                pg.on('console', lambda m: errs.append(m.text) if m.type == 'error' else None)
                pg.goto('http://127.0.0.1:%d/index.html' % srv.server_address[1])
                pg.set_default_timeout(180000)
                try:
                    pg.evaluate('(o) => Mockup.render(o)', dict(width=w, height=h, phones=phones))
                except Exception:
                    sys.exit('render failed; browser said: %s' % (errs[:5] or 'nothing'))
                png = pg.locator('canvas').screenshot(omit_background=True)
                if errs:
                    print('browser errors:', errs[:3], file=sys.stderr)
            finally:
                b.close()
    finally:
        srv.shutdown()
    dest = os.path.join(a.out, '%s.png' % (a.name or preset))
    open(dest, 'wb').write(crop_and_finish(png, a.bg, a.pad, a.width))
    print('wrote %s (%d KB)' % (dest, os.path.getsize(dest) // 1024))


if __name__ == '__main__':
    main()
