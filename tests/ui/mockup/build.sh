#!/usr/bin/env bash
# Rebuilds vendor/viewer.js (three.js + the loaders it needs, minified, one file) from scene.js. Only needed when scene.js changes;
# the result is committed so that making the screenshots needs no Node.
#   bash tests/ui/mockup/build.sh
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
cd "$tmp"
npm init -y >/dev/null
npm install --silent three@0.188.0 esbuild@0.25.5
cp "$here/scene.js" .
npx esbuild scene.js --bundle --minify --format=iife --target=es2020 --legal-comments=none --define:import.meta.url='"http://localhost/a/b/c.js"' --outfile="$here/vendor/viewer.js"
cp node_modules/three/examples/jsm/libs/basis/basis_transcoder.js node_modules/three/examples/jsm/libs/basis/basis_transcoder.wasm "$here/vendor/"
cp node_modules/three/LICENSE "$here/vendor/LICENSE-three.txt"
ls -la "$here/vendor"
