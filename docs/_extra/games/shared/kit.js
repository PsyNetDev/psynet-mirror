// Shared by the PsyNet demo games: renderer, camera fitting, figures, terrain noise, sound.
import * as T from 'three';
export {T};
export const $ = id => document.getElementById(id), calm = matchMedia('(prefers-reduced-motion:reduce)').matches;
export const COLORS = ['#f9b233', '#1f9fe0', '#d8443a', '#22a05a', '#6d5bd0'];
export const clamp = (x, a = 0, b = 1) => Math.max(a, Math.min(b, x)), mix = (a, b, t) => a + (b - a) * t, ease = t => (t = clamp(t), t * t * (3 - 2 * t));
export const mean = a => a.reduce((x, y) => x + y, 0) / (a.length || 1);
export const gauss = () => Math.sqrt(-2 * Math.log(1 - Math.random())) * Math.cos(6.2832 * Math.random());
export const shuffle = a => { a = [...a]; for (let i = a.length - 1; i > 0; i--) { const j = Math.floor(Math.random() * (i + 1)); [a[i], a[j]] = [a[j], a[i]]; } return a; };
const hash = (x, z) => { const s = Math.sin(x * 127.1 + z * 311.7) * 43758.5453; return s - Math.floor(s); };
export const noise = (x, z) => { const i = Math.floor(x), j = Math.floor(z), u = ease(x - i), v = ease(z - j); return mix(mix(hash(i, j), hash(i + 1, j), u), mix(hash(i, j + 1), hash(i + 1, j + 1), u), v); };

export function view(cv, fov = 34, tone = true) {
  let R; try { R = new T.WebGLRenderer({canvas: cv, antialias: true, preserveDrawingBuffer: true}); } catch (e) { document.body.insertAdjacentHTML('beforeend', '<div class="card" style="z-index:9"><h2>This demo needs 3D graphics</h2><p>Your browser has WebGL switched off. Another browser should work.</p></div>'); throw e; }
  R.shadowMap.enabled = true; R.shadowMap.type = T.PCFSoftShadowMap; if (tone) R.toneMapping = T.ACESFilmicToneMapping;
  const v = {R, scene: new T.Scene(), cam: new T.PerspectiveCamera(fov, 1, .1, 220), w: 1, h: 1, onsize: null, time: 0};
  v.size = () => { v.w = cv.clientWidth; v.h = cv.clientHeight; R.setPixelRatio(Math.min(devicePixelRatio, 2)); R.setSize(v.w, v.h, false); v.cam.aspect = v.w / v.h; v.cam.updateProjectionMatrix(); v.onsize?.(); };
  v.start = tick => { v.size(); addEventListener('resize', v.size); let last = performance.now(); const run = t => { const d = clamp((t - last) / 1000, 0, .1); last = t; v.time += d; tick(d); R.render(v.scene, v.cam); requestAnimationFrame(run); }; requestAnimationFrame(run); };
  const q = new T.Vector3(); v.at = p => { q.copy(p).project(v.cam); return [(q.x + 1) / 2 * v.w, (1 - q.y) / 2 * v.h]; };
  // Move back along `dir` until every point lies inside the box [left, right, bottom, top], in screen units from -1 to 1.
  v.fit = (pts, look, dir, [l, r, b, t]) => { const c = v.cam, D = dir.clone().normalize(), off = new T.Vector3(); for (let d = 5; d < 130; d += .5) { c.position.copy(look).addScaledVector(D, d); c.lookAt(look); c.updateMatrixWorld(); const s = pts.map(p => q.copy(p).project(c).toArray()), xs = s.map(p => p[0]), ys = s.map(p => p[1]), X = Math.max(...xs) - Math.min(...xs), Y = Math.max(...ys) - Math.min(...ys); if (X < r - l && Y < t - b) { off.set((Math.max(...xs) + Math.min(...xs) - l - r) / 2, (Math.max(...ys) + Math.min(...ys) - b - t) / 2, 0); const h = d * Math.tan(c.fov * Math.PI / 360); off.set(off.x * h * c.aspect, off.y * h, 0).applyQuaternion(c.quaternion); c.position.add(off); c.updateMatrixWorld(); break; } } return c.position.clone(); };
  return v;
}
export function gradient(stops) { const c = document.createElement('canvas'); c.width = 4; c.height = 512; const g = c.getContext('2d'), l = g.createLinearGradient(0, 0, 0, 512); stops.forEach(s => l.addColorStop(...s)); g.fillStyle = l; g.fillRect(0, 0, 4, 512); const t = new T.CanvasTexture(c); t.colorSpace = T.SRGBColorSpace; return t; }
export function sunlight(scene, size, {sky = '#cfe3ff', earth = '#b98d6a', sun = '#ffd6a0', soft = 1.5, hard = 3.4, from = [-11, 13, 5]} = {}) { scene.add(new T.HemisphereLight(sky, earth, soft)); const s = new T.DirectionalLight(sun, hard); s.position.set(...from).multiplyScalar(size / 12); s.castShadow = true; s.shadow.mapSize.set(2048, 2048); s.shadow.normalBias = .04; s.shadow.radius = 5; Object.assign(s.shadow.camera, {left: -size, right: size, top: size, bottom: -size, near: 1, far: size * 4}); scene.add(s); return s; }
export const std = (color, o = {}) => new T.MeshStandardMaterial({color, roughness: .85, flatShading: true, ...o});
export function person(color) {
  const g = new T.Group(), m = new T.MeshStandardMaterial({color, roughness: .42}), k = new T.MeshStandardMaterial({color: '#1d1d1f', roughness: .3});
  const pts = [[0, 0], [.34, 0], [.42, .07], [.43, .22], [.36, .46], [.22, .64], [0, .7]].map(p => new T.Vector2(...p));
  const body = new T.Mesh(new T.LatheGeometry(new T.SplineCurve(pts).getPoints(28), 36), m), head = new T.Mesh(new T.SphereGeometry(.29, 32, 24), m); head.position.y = 1; g.add(body, head);
  for (const s of [-1, 1]) { const e = new T.Mesh(new T.SphereGeometry(.042, 12, 10), k); e.position.set(s * .1, .04, .265); head.add(e); }
  g.traverse(o => { o.castShadow = true; }); g.head = head; return g;
}
// Trees as instances: spots is a list of [x, y, z, size, colour].
export function trees(scene, spots) {
  const ico = new T.IcosahedronGeometry(1, 1), blobs = [[0, 1.95, 0, .88], [.48, 1.6, .2, .52], [-.42, 1.7, -.22, .56], [.05, 2.5, .05, .5]], N = spots.length;
  const wood = new T.InstancedMesh(new T.CylinderGeometry(.09, .16, 1.5, 7), std('#7b5642'), N), leaf = new T.InstancedMesh(ico, std('#fff'), N * 4), m = new T.Matrix4(), q = new T.Quaternion(), up = new T.Vector3(0, 1, 0), p = new T.Vector3(), s = new T.Vector3(), c = new T.Color();
  spots.forEach(([x, y, z, k, col], i) => { q.setFromAxisAngle(up, i * 1.7); wood.setMatrixAt(i, m.compose(p.set(x, y + .75 * k, z), q, s.setScalar(k))); blobs.forEach(([a, b, d, r], j) => { p.set(a, b, d).multiplyScalar(k).applyQuaternion(q).add(s.set(x, y, z)); leaf.setMatrixAt(i * 4 + j, m.compose(p, q, s.set(r * k, r * k * .94, r * k))); leaf.setColorAt(i * 4 + j, c.set(col)); }); });
  for (const o of [wood, leaf]) { o.castShadow = o.receiveShadow = true; o.frustumCulled = false; scene.add(o); }
}
let ac; export const sound = () => { ac ||= new (window.AudioContext || window.webkitAudioContext)({latencyHint: 'interactive'}); if (ac.state !== 'running') ac.resume(); return ac; };
// Inside a docs page there is no way back to show.
if (self !== top) document.documentElement.classList.add('embedded');
