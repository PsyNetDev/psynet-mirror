// One WebGL renderer draws every 3D scene and copies the result into each visible canvas.
import * as T from 'three';
export const calm = matchMedia('(prefers-reduced-motion:reduce)').matches;
export const HUE = ['#f9b233', '#009fe3', '#be1622', '#009640', '#312783'].map(c => new T.Color(c)), GREY = new T.Color('#dcdcdf');
export const OUTLINE = [[0, 0], [.34, 0], [.42, .07], [.43, .22], [.36, .46], [.22, .64], [0, .7]];
export const rnd = i => { const s = Math.sin(i * 91.7 + 4.1) * 43758.5; return s - Math.floor(s); };
export const ease = t => { t = Math.max(0, Math.min(1, t)); return t * t * (3 - 2 * t); };
let R = null; try { R = new T.WebGLRenderer({alpha: true, antialias: true}); R.setPixelRatio(1); R.shadowMap.enabled = true; R.shadowMap.type = T.PCFSoftShadowMap; R.setScissorTest(true); } catch (e) { console.warn(e); }
// scenes follow the light or dark mode: `tint` runs now and again after each change
export const tint = f => { const go = () => f(document.documentElement.dataset.theme === 'dark'); go(); addEventListener('themechange', () => { go(); list.forEach(s => s.redraw()); }); };
const list = []; let W = 2, H = 2, last = 0, going = false;
function draw(s, d) {
  const cv = s.cv, k = Math.min(devicePixelRatio, 2), w = Math.round(cv.clientWidth * k), h = Math.round(cv.clientHeight * k); if (!w || !h) return;
  if (cv.width !== w || cv.height !== h) { cv.width = w; cv.height = h; } if (w > W || h > H) { W = Math.max(W, w); H = Math.max(H, h); R.setSize(W, H, false); }
  s.tick(d, w / h, cv.clientWidth); s.cam.aspect = w / h; s.cam.updateProjectionMatrix();
  R.setViewport(0, 0, w, h); R.setScissor(0, 0, w, h); R.toneMapping = s.tone ? T.ACESFilmicToneMapping : T.NoToneMapping; R.render(s.scene, s.cam);
  s.g.globalCompositeOperation = 'copy'; s.g.drawImage(R.domElement, 0, H - h, w, h, 0, 0, w, h);
}
function run(t) { const d = Math.min(.05, (t - last) / 1000); last = t; let any = false; for (const s of list) if (s.on && !(calm && !s.live)) { draw(s, d); any = true; } going = any; if (any) requestAnimationFrame(run); }
const wake = () => { if (!going) { going = true; last = performance.now(); requestAnimationFrame(run); } };
export function stage(id, build) {
  const cv = document.getElementById(id); if (!R) { cv.closest('[data-3d]').classList.add('no3d'); return; }
  const s = Object.assign(build(cv), {cv, g: cv.getContext('2d'), on: false}); list.push(s);
  s.redraw = () => { if (calm && !s.live) draw(s, 0); };
  if (calm && !s.live) { for (let i = 0; i < (s.settle || 0); i++) s.tick(.04, cv.clientWidth / cv.clientHeight || 1, cv.clientWidth); addEventListener('resize', s.redraw); }
  new IntersectionObserver(([e]) => { s.on = e.isIntersecting; if (s.on) { s.redraw(); wake(); } }, {rootMargin: '60px'}).observe(cv); return s;
}
export function room(size = 14, opacity = .13) {
  const S = new T.Scene(); S.add(new T.HemisphereLight('#fff', '#dedee0', 2.3)); const sun = new T.DirectionalLight('#fff', 2.1); sun.position.set(-9, 14, 7); sun.castShadow = true; sun.shadow.mapSize.set(1024, 1024); sun.shadow.radius = 5; sun.shadow.normalBias = .03; Object.assign(sun.shadow.camera, {left: -size, right: size, top: size * .8, bottom: -size * .8, far: 45}); S.add(sun);
  if (opacity) { const f = new T.Mesh(new T.PlaneGeometry(90, 70), new T.ShadowMaterial({color: '#000', opacity})); tint(dark => { f.material.opacity = dark ? opacity * 3.4 : opacity; }); f.rotation.x = -Math.PI / 2; f.receiveShadow = true; S.add(f); } return S;
}
export const bodyShape = (pts = OUTLINE, n = 28) => new T.LatheGeometry(new T.SplineCurve(pts.map(p => new T.Vector2(...p))).getPoints(20), n);
const up = new T.Vector3(0, 1, 0), m = new T.Matrix4(), q = new T.Quaternion(), v = new T.Vector3(), z = new T.Vector3();
export function crowd(scene, N, {body = bodyShape(), head = new T.SphereGeometry(.29, 24, 18).translate(0, 1, 0)} = {}) {
  const skin = new T.MeshStandardMaterial({roughness: .55}), eye = s => new T.SphereGeometry(.04, 8, 8).translate(s * .1, 1.04, .265);
  const inst = [[body, skin], [head, skin], [eye(1)], [eye(-1)]].map(([g, k]) => { const o = new T.InstancedMesh(g, k || new T.MeshBasicMaterial({color: '#1b1b1d'}), N); o.castShadow = !!k; o.frustumCulled = false; scene.add(o); return o; });
  return {set(i, x, y, zz, a, c, size = 1, squash = 1, turn) { m.compose(v.set(x, y, zz), turn || q.setFromAxisAngle(up, a), z.set(size, size * squash, size)); inst.forEach(o => o.setMatrixAt(i, m)); inst[0].setColorAt(i, c); inst[1].setColorAt(i, c); }, flush() { inst.forEach(o => { o.instanceMatrix.needsUpdate = true; if (o.instanceColor) o.instanceColor.needsUpdate = true; }); }};
}
// indigo and the greys need other values on a dark page
tint(dark => { HUE[4].set(dark ? '#7468dd' : '#312783'); GREY.set(dark ? '#b9b9bf' : '#dcdcdf'); });
// Tabs under a scene. `names` lists each tab's name and text, and `pick` runs when one is clicked. Returns a function that opens a tab.
export function tabs(id, names, pick) {
  const row = document.getElementById(id), box = row.parentElement; let at = 0;
  const place = () => { const b = row.children[at]; row.style.setProperty('--l', b.offsetLeft + 'px'); row.style.setProperty('--w', b.offsetWidth + 'px'); box.classList.toggle('first', at === 0); box.classList.toggle('last', at === names.length - 1); };
  row.innerHTML = names.map(([name]) => `<button>${name}</button>`).join(''); [...row.children].forEach((b, i) => { b.onclick = () => pick(i); }); addEventListener('resize', place); document.fonts?.ready.then(place);
  return k => { at = k; [...row.children].forEach((b, i) => b.setAttribute('aria-pressed', i === k)); box.querySelector('.tabtext').textContent = names[k][1]; place(); };
}
