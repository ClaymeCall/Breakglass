# tests/ui/mockup — screenshots on 3D phones

Renders screenshots on a 3D phone (one, two or three phones) as a transparent PNG, locally and without any online service.
Used for the README image: `python tests/ui/make_screenshots.py --mockups` takes the three phone screens it just photographed and
writes `assets/mockups/phones-dark.png` and `phones-light.png`.

```bash
python tests/ui/mockup/make_mockups.py pending.png active.png history.png --preset trio --out out/      # transparent
python tests/ui/mockup/make_mockups.py active.png --preset single --bg '#0d0f14,#1c2230' --out out/      # on a gradient
python tests/ui/mockup/make_mockups.py a.png b.png --phone -24,6,0,-0.05,0,1 --phone -24,6,0,0.05,0.01,0.94 --out out/
```

`--phone yaw,pitch,roll,x,y,scale` places one phone by hand (angles in degrees, x/y in metres of the 15 cm model; one per
screenshot). `--body '#rrggbb'` tints the body (the model's own slate blue is the default). Needs Python 3.11+, `playwright` and a
Chromium (software WebGL is enough, about 10 s per image); Pillow for `--bg` and `--width` and the crop. Chromium that needs special
libraries: `REHEARSAL_BROWSER_HELPER=<module>`, as for the other browser checks.

## How it works

`index.html` loads `vendor/viewer.js` (three.js, the glTF/KTX2/meshopt loaders and `scene.js`, bundled), which loads `phone.glb`.
The screen is a separate mesh of the model: it gets the screenshot as an **unlit** texture (so the interface keeps its real colours,
cropped from the top to the screen's 19.5:9 ratio, never stretched) with a faint glass reflection on top; the body is lit by a
studio environment and one key light. `make_mockups.py` serves the folder on a random localhost port, renders in headless Chromium,
takes a transparent screenshot of the canvas and crops it.

`scene.js` is the only source. After changing it: `bash tests/ui/mockup/build.sh` (needs Node; downloads three.js 0.188.0 and esbuild
into a temporary folder) and commit the new `vendor/viewer.js`.

## What is in here, and under which licence

| File | What | Licence |
|---|---|---|
| `phone.glb` | "Smartphone" by tevy.dev, `https://tevy.dev/models/smartphone/v1/lod0.glb` (LOD0, v1; sha256 prefix `9f9c02d87206947a`), obtained 2026-12-28 | CC0 1.0 (the file's own metadata says `CC0 1.0, https://tevy.dev`); no credit required |
| `vendor/viewer.js` | three.js 0.188.0 and its example loaders, bundled and minified | MIT, `vendor/LICENSE-three.txt` |
| `vendor/basis_transcoder.js/.wasm` | Basis Universal texture transcoder, copied from three.js `examples/jsm/libs/basis` (needed by the model's KTX2 textures) | Apache-2.0, <https://github.com/BinomialLLC/basis_universal> |

The phone is generic (no brand, no logo). Replacing it: any glTF whose screen is its own mesh named `screen` works; for another
node name, change the one test `o.name === 'screen'` in `scene.js`, and the model's size (0.15 m tall, standing on y = 0) in the
centring line.
