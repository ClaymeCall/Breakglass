# tests/ui/mockup — screenshots on 3D devices

Renders screenshots on a 3D laptop and phone as a transparent PNG, locally and without any online service. Used for the README's
first image: `python tests/ui/make_screenshots.py --mockups` photographs the page (the home page of an active grant on a 16:10
laptop screen, and the same grant on a phone) and writes `assets/mockups/hero-dark.png` and `hero-light.png`.

```bash
python tests/ui/mockup/make_mockups.py laptop.png phone.png --preset hero --out out/                      # the README scene, transparent
python tests/ui/mockup/make_mockups.py laptop.png phone.png --preset hero --bg '#0d0f14,#1c2230' --out out/   # on a gradient
python tests/ui/mockup/make_mockups.py phone.png --preset phone --body '#2b2d33' --out out/                  # one phone, darker body
python tests/ui/mockup/make_mockups.py a.png b.png --device laptop,22,0,0,-0.07,0,-0.05,1 --device phone,-24,0,0,0.14,0,0.1,1.3 --out out/
```

`--device model,yaw,pitch,roll,x,y,z,scale` places a device by hand (`model` is `phone` or `laptop`; angles in degrees, x/y/z in
metres, y = 0 is the table both stand on; one per screenshot). Needs Python 3.11+, `playwright` and a Chromium (software WebGL is
enough, about 10 s per image) and Pillow for the crop. A Chromium that needs special libraries: `REHEARSAL_BROWSER_HELPER=<module>`,
as for the other browser checks.

## How it works

`index.html` loads `vendor/viewer.js` (three.js, the glTF/KTX2/meshopt loaders and `scene.js`, bundled), which loads the `.glb`
models. The screen of each model is a separate flat mesh named `screen`: it gets the screenshot as an **unlit** texture (so the
interface keeps its real colours; cropped from the top to the screen's ratio, never stretched) with a faint glass reflection on top.
The bodies are lit by a studio environment and one key light; each device has a soft shadow on the table. `make_mockups.py` serves
the folder on a random localhost port, renders in headless Chromium, takes a transparent screenshot of the canvas and crops it.

`scene.js` is the only source. After changing it: `bash tests/ui/mockup/build.sh` (needs Node; downloads three.js 0.188.0 and esbuild
into a temporary folder) and commit the new `vendor/viewer.js`.

## What is in here, and under which licence

| File | What | Licence |
|---|---|---|
| `phone.glb` | "Smartphone" by tevy.dev, `https://tevy.dev/models/smartphone/v1/lod0.glb` (LOD0, v1; sha256 prefix `9f9c02d87206947a`), obtained 2026-12-28 | CC0 1.0 (the file's own metadata says `CC0 1.0, https://tevy.dev`); no credit required |
| `laptop.glb` | "Laptop" by tevy.dev, `https://tevy.dev/models/laptop/v1/lod0.glb` (LOD0, v1; sha256 prefix `6fa81683f2c21d09`), obtained 2026-12-29 | CC0 1.0 (same metadata); no credit required |
| `vendor/viewer.js` | three.js 0.188.0 and its example loaders, bundled and minified | MIT, `vendor/LICENSE-three.txt` |
| `vendor/basis_transcoder.js/.wasm` | Basis Universal texture transcoder, copied from three.js `examples/jsm/libs/basis` (needed by the models' KTX2 textures) | Apache-2.0, <https://github.com/BinomialLLC/basis_universal> |

Both devices are generic (no brand, no logo). Replacing a model: any glTF whose screen is a flat mesh named `screen` works; a new kind of
device needs an entry in `MODELS` in `scene.js` (file, shadow footprint) and a preset in `make_mockups.py`. The code assumes the model
stands on y = 0, and that "up" on its screen is the model's +Y (flat in XY) or +Z (flat in XZ).
