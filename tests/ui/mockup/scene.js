// Renders devices (CC0 glTF models: a phone and a laptop) showing screenshots. Bundled into vendor/viewer.js by build.sh;
// driven by make_mockups.py.
//
//   await Mockup.render({width, height, devices: [{model: 'phone', image: 'a.png', x: 0, y: 0, z: 0, yaw: -25, pitch: 0, roll: 0, scale: 1}], ...})
//
// The screen is drawn unlit (MeshBasicMaterial, no tone mapping) so the interface keeps its real colours; the body is lit by a
// studio-style environment (RoomEnvironment) plus one key light. The shadow under each device is a soft blob on a transparent canvas.
// Every model is a glTF whose screen is a flat mesh named "screen"; x/y/z are metres, y = 0 is the table the devices stand on.
import * as THREE from 'three';
import { GLTFLoader } from 'three/examples/jsm/loaders/GLTFLoader.js';
import { KTX2Loader } from 'three/examples/jsm/loaders/KTX2Loader.js';
import { MeshoptDecoder } from 'three/examples/jsm/libs/meshopt_decoder.module.js';
import { RoomEnvironment } from 'three/examples/jsm/environments/RoomEnvironment.js';

const deg = (d) => (d * Math.PI) / 180;

// file, and the footprint of the shadow under the device (width x depth, metres)
const MODELS = {
  phone: { file: 'phone.glb', shadow: [0.10, 0.05] },
  laptop: { file: 'laptop.glb', shadow: [0.40, 0.30] },
};

function loadImage(src) {
  return new Promise((ok, bad) => {
    const im = new Image();
    im.onload = () => ok(im);
    im.onerror = () => bad(new Error('cannot load image ' + src));
    im.src = src;
  });
}

// "cover" the screen's aspect ratio: crop from the top (a phone shows the top of a long page), never stretch.
function screenTexture(im, aspect, renderer) {
  const h = 2048, w = Math.round(h * aspect);
  const c = document.createElement('canvas');
  c.width = w; c.height = h;
  const g = c.getContext('2d');
  const s = Math.max(w / im.width, h / im.height);
  g.imageSmoothingQuality = 'high';
  g.drawImage(im, 0, 0, im.width * s, im.height * s);
  const t = new THREE.CanvasTexture(c);
  t.colorSpace = THREE.SRGBColorSpace;
  t.anisotropy = renderer.capabilities.getMaxAnisotropy();
  t.flipY = true;
  return t;
}

// The screen mesh is flat but not always in the XY plane (the laptop's lies in XZ): use the two axes that have an extent.
// "up" on the screen is +Y for the phone and +Z for the laptop (the model's own axes).
function mapScreen(mesh, im, renderer, glassOpacity) {
  mesh.geometry = mesh.geometry.clone();
  mesh.geometry.computeBoundingBox();
  const bb = mesh.geometry.boundingBox, pos = mesh.geometry.attributes.position, nor = mesh.geometry.attributes.normal;
  const ext = { x: bb.max.x - bb.min.x, y: bb.max.y - bb.min.y, z: bb.max.z - bb.min.z };
  const flat = ext.z < 1e-6 ? 'z' : 'y';
  const up = flat === 'z' ? 'y' : 'z';
  const uv = new Float32Array(pos.count * 2);
  const get = (i, a) => (a === 'x' ? pos.getX(i) : a === 'y' ? pos.getY(i) : pos.getZ(i));
  for (let i = 0; i < pos.count; i++) {
    uv[2 * i] = (get(i, 'x') - bb.min.x) / ext.x;
    uv[2 * i + 1] = (get(i, up) - bb.min[up]) / ext[up];
  }
  mesh.geometry.setAttribute('uv', new THREE.BufferAttribute(uv, 2));
  const aspect = ext.x / ext[up];
  mesh.material = new THREE.MeshBasicMaterial({ map: screenTexture(im, aspect, renderer), toneMapped: false, side: THREE.DoubleSide });
  mesh.renderOrder = 1;
  // a faint glass reflection a hair above the screen (environment only), so the screen is not a decal
  const glass = new THREE.Mesh(mesh.geometry, new THREE.MeshPhysicalMaterial({
    color: 0x000000, roughness: 0.05, metalness: 0, transparent: true, opacity: glassOpacity, clearcoat: 1, clearcoatRoughness: 0.03,
    depthWrite: false, side: THREE.DoubleSide }));
  const sign = nor ? Math.sign(flat === 'z' ? nor.getZ(0) : nor.getY(0)) || 1 : 1;
  glass.position[flat] = 0.00012 * sign;
  glass.renderOrder = 2;
  mesh.add(glass);
}

function shadowTexture() {
  const c = document.createElement('canvas'); c.width = c.height = 256;
  const g = c.getContext('2d');
  const r = g.createRadialGradient(128, 128, 0, 128, 128, 128);
  r.addColorStop(0, 'rgba(0,0,0,0.6)'); r.addColorStop(0.55, 'rgba(0,0,0,0.25)'); r.addColorStop(1, 'rgba(0,0,0,0)');
  g.fillStyle = r; g.fillRect(0, 0, 256, 256);
  return new THREE.CanvasTexture(c);
}

async function render(opts) {
  const W = opts.width || 1600, H = opts.height || 1800;
  const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, preserveDrawingBuffer: true });
  renderer.setPixelRatio(1);
  renderer.setSize(W, H, false);
  document.body.appendChild(renderer.domElement);
  renderer.domElement.style.cssText = 'width:' + W + 'px;height:' + H + 'px;display:block';
  renderer.setClearColor(0x000000, 0);
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = opts.exposure || 1.0;

  const scene = new THREE.Scene();
  const pm = new THREE.PMREMGenerator(renderer);
  scene.environment = pm.fromScene(new RoomEnvironment(), 0.04).texture;
  scene.environmentIntensity = opts.envIntensity ?? 0.9;
  const key = new THREE.DirectionalLight(0xffffff, opts.keyLight ?? 1.6);
  key.position.set(-0.4, 0.6, 0.8);
  scene.add(key);

  const camera = new THREE.PerspectiveCamera(opts.fov || 22, W / H, 0.05, 6);
  camera.position.set(opts.cameraX ?? 0, opts.cameraY ?? 0, opts.distance || 0.62);
  camera.lookAt(opts.lookX ?? 0, opts.lookY ?? 0, 0);

  const ktx2 = new KTX2Loader().setTranscoderPath(opts.vendor || 'vendor/').detectSupport(renderer);
  const loader = new GLTFLoader().setKTX2Loader(ktx2).setMeshoptDecoder(MeshoptDecoder);
  const gltfs = {};
  for (const d of opts.devices) {
    const name = d.model || 'phone';
    if (!gltfs[name]) gltfs[name] = await loader.loadAsync(MODELS[name].file);
  }

  const group = new THREE.Group();
  scene.add(group);
  const shadowTex = shadowTexture();
  for (const p of opts.devices) {
    const name = p.model || 'phone';
    const im = await loadImage(p.image);
    const dev = gltfs[name].scene.clone(true);
    const own = new Map();                                  // clone materials so each device can have its own colour and screen
    dev.traverse((o) => {
      if (!o.isMesh) return;
      if (!own.has(o.material)) own.set(o.material, o.material.clone());
      o.material = own.get(o.material);
    });
    dev.traverse((o) => {
      if (!o.isMesh) return;
      if (o.name === 'screen') mapScreen(o, im, renderer, p.glass ?? 0.12);
      else if (p.body && o.material.color) o.material.color.set(p.body);   // tints the body texture; leave undefined for the model's own colour
    });
    // both models have their origin on the table (the phone stands on y = 0, 0.15 m tall; the laptop's base is at y = 0)
    const holder = new THREE.Group();
    holder.add(dev);
    holder.position.set(p.x || 0, p.y || 0, p.z || 0);
    holder.rotation.order = 'YXZ';
    holder.rotation.set(deg(p.pitch || 0), deg(p.yaw || 0), deg(p.roll || 0));
    holder.scale.setScalar(p.scale || 1);
    group.add(holder);
    if (opts.shadow !== false) {
      const sp = MODELS[name].shadow;
      const sh = new THREE.Mesh(new THREE.PlaneGeometry(sp[0], sp[1]), new THREE.MeshBasicMaterial({
        map: shadowTex, transparent: true, depthWrite: false, toneMapped: false, opacity: p.shadowOpacity ?? opts.shadowOpacity ?? 0.8 }));
      sh.rotation.order = 'YXZ';
      sh.rotation.set(deg(-90), deg(p.yaw || 0), 0);        // flat on the table, its footprint turns with the device
      sh.position.set((p.x || 0) + (p.shadowDx ?? 0.012) * (p.scale || 1), (p.y || 0) + 0.0005, (p.z || 0) + (p.shadowDz ?? 0.0));
      sh.scale.setScalar(p.scale || 1);
      group.add(sh);
    }
  }
  group.rotation.set(deg(opts.groupPitch || 0), deg(opts.groupYaw || 0), 0);
  renderer.render(scene, camera);
  window.__done = true;
  return true;
}

window.Mockup = { render };
