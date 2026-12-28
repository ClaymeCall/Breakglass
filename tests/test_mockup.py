"""Offline checks of the 3D mockup tool (tests/ui/mockup): its files are in place, the model is the one the licence note says,
and the image helpers behave. The rendering itself needs Chromium and is exercised by `python tests/ui/make_screenshots.py --mockups`.
"""
import hashlib
import importlib.util
import io
import json
import os
import struct
import unittest

try:
    from PIL import Image
except ImportError:                                           # Pillow is optional for the project
    Image = None

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MOCK = os.path.join(ROOT, 'tests', 'ui', 'mockup')

spec = importlib.util.spec_from_file_location('make_mockups', os.path.join(MOCK, 'make_mockups.py'))
mm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mm)


def read(path, mode='r'):
    with open(path, mode) as f:
        return f.read()


def glb_json(path):
    d = read(path, 'rb')
    magic, version, length = struct.unpack('<4sII', d[:12])
    assert magic == b'glTF' and version == 2 and length == len(d)
    off = 12
    while off < len(d):
        n, kind = struct.unpack('<I4s', d[off:off + 8])
        if kind == b'JSON':
            return json.loads(d[off + 8:off + 8 + n])
        off += 8 + n
    raise AssertionError('no JSON chunk')


class FilesTests(unittest.TestCase):
    def test_vendor_files_exist(self):
        for f in ('index.html', 'scene.js', 'build.sh', 'phone.glb', 'README.md', 'vendor/viewer.js', 'vendor/LICENSE-three.txt',
                  'vendor/basis_transcoder.js', 'vendor/basis_transcoder.wasm'):
            self.assertTrue(os.path.getsize(os.path.join(MOCK, f)) > 0, f)

    def test_model_is_the_cc0_one_with_a_separate_screen(self):
        path = os.path.join(MOCK, 'phone.glb')
        j = glb_json(path)
        self.assertIn('CC0', j['asset']['copyright'])
        self.assertIn('screen', [n.get('name') for n in j['nodes']])      # scene.js looks the screen mesh up by this name
        self.assertTrue(hashlib.sha256(read(path, 'rb')).hexdigest().startswith('9f9c02d87206947a'))

    def test_licence_note_names_every_vendored_file_and_its_licence(self):
        text = read(os.path.join(MOCK, 'README.md'))
        for word in ('CC0 1.0', 'MIT', 'Apache-2.0', 'phone.glb', 'basis_transcoder', '9f9c02d87206947a'):
            self.assertIn(word, text)

    def test_the_bundle_exposes_the_entry_point(self):
        self.assertIn('Mockup', read(os.path.join(MOCK, 'vendor', 'viewer.js'))[-4000:])

    def test_the_source_defines_it_too(self):
        self.assertIn('window.Mockup', read(os.path.join(MOCK, 'scene.js')))


class PresetTests(unittest.TestCase):
    def test_every_preset_has_a_size_and_unique_slots(self):
        for name, phones in mm.PRESETS.items():
            self.assertIn(name, mm.SIZE)
            self.assertEqual({'single': 1, 'duo': 2, 'trio': 3}[name], len(phones))

    def test_a_wrong_number_of_screenshots_is_refused(self):
        import sys
        old = sys.argv
        sys.argv = ['make_mockups.py', 'a.png', 'b.png', '--preset', 'trio']
        try:
            with self.assertRaises(SystemExit) as e:
                mm.main()
            self.assertIn('3 phone(s) but 2', str(e.exception))
        finally:
            sys.argv = old


@unittest.skipIf(Image is None, 'Pillow not installed')
class ImageTests(unittest.TestCase):
    def render(self):
        im = Image.new('RGBA', (400, 400), (0, 0, 0, 0))
        im.paste((200, 50, 50, 255), (100, 150, 140, 330))                   # the "phones": 40 x 180 px
        buf = io.BytesIO(); im.save(buf, 'PNG')
        return buf.getvalue()

    def test_crop_pad_and_transparency(self):
        out = Image.open(io.BytesIO(mm.crop_and_finish(self.render(), None, 10, 0)))
        self.assertEqual(out.size, (60, 200))
        self.assertEqual(out.getpixel((0, 0))[3], 0)

    def test_faint_shadow_pixels_do_not_widen_the_crop(self):
        im = Image.new('RGBA', (400, 400), (0, 0, 0, 0))
        im.paste((200, 50, 50, 255), (100, 150, 140, 330))
        im.putpixel((5, 5), (0, 0, 0, 4))                                    # alpha 4: below the threshold
        buf = io.BytesIO(); im.save(buf, 'PNG')
        out = Image.open(io.BytesIO(mm.crop_and_finish(buf.getvalue(), None, 0, 0)))
        self.assertEqual(out.size, (40, 180))

    def test_gradient_background_and_width_cap(self):
        out = Image.open(io.BytesIO(mm.crop_and_finish(self.render(), '#000000,#ffffff', 10, 30)))
        self.assertEqual(out.width, 30)
        self.assertLess(out.getpixel((0, 0))[0], 20)
        self.assertGreater(out.getpixel((0, out.height - 1))[0], 235)
        self.assertEqual(out.getpixel((0, 0))[3], 255)

    def test_an_empty_render_is_an_error(self):
        buf = io.BytesIO(); Image.new('RGBA', (20, 20), (0, 0, 0, 0)).save(buf, 'PNG')
        with self.assertRaises(RuntimeError):
            mm.crop_and_finish(buf.getvalue(), None, 0, 0)


if __name__ == '__main__':
    unittest.main()
