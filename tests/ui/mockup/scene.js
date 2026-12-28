// Renders phones (a CC0 glTF model) showing screenshots. Bundled into vendor/viewer.js by build.sh; driven by make_mockups.py.
//
//   await Mockup.render({width, height, phones: [{image: 'a.png', x: 0, y: 0, yaw: -25, pitch: 6, roll: 0, scale: 1, body: '#2b2d33'}], ...})
//
// The screen is drawn unlit (MeshBasicMaterial, no tone mapping) so the interface keeps its real colours; the body is lit by a
// studio-style environment (RoomEnvironment) plus one key light. The ground shadow is a soft blob drawn on a transparent canvas.
import * as THREE from 'three';
import { GLTFLoader } from 'three/examples/jsm/loaders/GLTFLoader.js';
import { KTX2Loader } from 'three/examples/jsm/loaders/KTX2Loader.js';
import { MeshoptDecoder } from 'three/examples/jsm/libs/meshopt_decoder.module.js';
import { RoomEnvironment } from 'three/examples/jsm/environments/RoomEnvironment.js';

const deg = (d) => (d * Math.PI) / 180;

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
  renderer.shadowMap.enabled = false;

  const scene = new THREE.Scene();
  const pm = new THREE.PMREMGenerator(renderer);
  scene.environment = pm.fromScene(new RoomEnvironment(), 0.04).texture;
  scene.environmentIntensity = opts.envIntensity ?? 0.9;
  const key = new THREE.DirectionalLight(0xffffff, opts.keyLight ?? 1.6);
  key.position.set(-0.4, 0.6, 0.8);
  scene.add(key);

  const camera = new THREE.PerspectiveCamera(opts.fov || 22, W / H, 0.05, 5);
  camera.position.set(0, 0, opts.distance || 0.62);

  const ktx2 = new KTX2Loader().setTranscoderPath(opts.vendor || 'vendor/').detectSupport(renderer);
  const loader = new GLTFLoader().setKTX2Loader(ktx2).setMeshoptDecoder(MeshoptDecoder);
  const gltf = await loader.loadAsync(opts.model || 'phone.glb');

  const group = new THREE.Group();
  scene.add(group);
  for (const p of opts.phones) {
    const im = await loadImage(p.image);
    const phone = gltf.scene.clone(true);
    const own = new Map();                                  // clone materials so each phone can have its own colour and screen
    phone.traverse((o) => {
      if (!o.isMesh) return;
      if (!own.has(o.material)) own.set(o.material, o.material.clone());
      o.material = own.get(o.material);
    });
    phone.traverse((o) => {
      if (!o.isMesh) return;
      if (o.name === 'screen') {
        o.geometry = o.geometry.clone();
        o.geometry.computeBoundingBox();
        const bb = o.geometry.boundingBox, pos = o.geometry.attributes.position;
        const uv = new Float32Array(pos.count * 2);
        for (let i = 0; i < pos.count; i++) {
          uv[2 * i] = (pos.getX(i) - bb.min.x) / (bb.max.x - bb.min.x);
          uv[2 * i + 1] = (pos.getY(i) - bb.min.y) / (bb.max.y - bb.min.y);
        }
        o.geometry.setAttribute('uv', new THREE.BufferAttribute(uv, 2));
        const aspect = (bb.max.x - bb.min.x) / (bb.max.y - bb.min.y);
        o.material = new THREE.MeshBasicMaterial({ map: screenTexture(im, aspect, renderer), toneMapped: false, side: THREE.FrontSide });
        o.renderOrder = 1;
        // a faint glass reflection above the screen (environment only), so the screen is not a decal
        const glass = new THREE.Mesh(o.geometry, new THREE.MeshPhysicalMaterial({
          color: 0x000000, roughness: 0.05, metalness: 0, transparent: true, opacity: 0.0, envMapIntensity: 1.0,
          clearcoat: 1, clearcoatRoughness: 0.03, depthWrite: false }));
        glass.material.transparent = true;
        glass.material.opacity = p.glass ?? 0.12;
        glass.position.z = 0.00012;
        glass.renderOrder = 2;
        o.add(glass);
      } else if (p.body && o.material.color) {
        o.material.color.set(p.body);                      // tints the body texture; leave undefined for the model's own colour
      }
    });
    const holder = new THREE.Group();
    holder.add(phone);
    phone.position.y = -0.075;                              // the model stands on y = 0 and is 0.15 m tall: centre it
    holder.position.set(p.x || 0, p.y || 0, p.z || 0);
    holder.rotation.order = 'YXZ';
    holder.rotation.set(deg(p.pitch || 0), deg(p.yaw || 0), deg(p.roll || 0));
    holder.scale.setScalar(p.scale || 1);
    group.add(holder);
    if (opts.shadow !== false) {
      const c = document.createElement('canvas'); c.width = c.height = 256;
      const g = c.getContext('2d');
      const r = g.createRadialGradient(128, 128, 0, 128, 128, 128);
      r.addColorStop(0, 'rgba(0,0,0,0.55)'); r.addColorStop(1, 'rgba(0,0,0,0)');
      g.fillStyle = r; g.fillRect(0, 0, 256, 256);
      const sh = new THREE.Mesh(new THREE.PlaneGeometry(0.13, 0.05), new THREE.MeshBasicMaterial({
        map: new THREE.CanvasTexture(c), transparent: true, depthWrite: false, toneMapped: false, opacity: opts.shadowOpacity ?? 0.8 }));
      sh.position.set((p.x || 0) + (p.shadowDx ?? 0.01), (p.y || 0) - 0.085 * (p.scale || 1), (p.z || 0) - 0.02);
      sh.rotation.x = deg(-70);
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
