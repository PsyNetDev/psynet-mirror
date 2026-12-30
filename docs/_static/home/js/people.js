// The opening scene: the same 48 people, regrouped into different experiment designs.
import * as T from 'three';
import {stage, room, crowd, tint, calm, rnd, HUE, GREY as PALE} from './lib.js';
const $ = id => document.getElementById(id), cv = $('people'), N = 48;
const NAMES = [['Alone', 'Surveys, ratings and perception tests. One person at a time.'], ['Pairs', 'Conversations, bargaining and games for two.'], ['Groups', 'Chatrooms, public goods and shared worlds, in real time.'], ['Chains', 'One person’s answer becomes the next person’s question.'], ['Network', 'Ideas spread from neighbour to neighbour.']];

// each design returns positions, colours, facing points and links between people
function design(k, tall) {
  const pos = [], col = [], look = [], link = [], cols = (w, n, dx, dz) => i => { const a = i % w, b = i / w | 0, h = Math.ceil(n / w); return [(a - (w - 1) / 2) * dx, (b - (h - 1) / 2) * dz]; };
  if (k === 0) { const g = tall ? cols(6, N, 1.55, 1.6) : cols(12, N, 1.95, 1.95); for (let i = 0; i < N; i++) { pos.push(g(i)); col.push(i % 11 === 4 ? HUE[(i / 11 | 0) % 5] : PALE); look.push(null); } }
  if (k === 1) { const g = tall ? cols(4, 24, 2.5, 2.1) : cols(8, 24, 3, 2.6); for (let i = 0; i < N; i++) { const p = i >> 1, c = g(p), s = i % 2 ? .62 : -.62; pos.push([c[0] + s, c[1]]); look.push([c[0], c[1]]); col.push(HUE[i % 2 ? 2 : 0]); if (i % 2) link.push([i - 1, i]); } }
  if (k === 2) { const g = tall ? cols(2, 8, 4.7, 3.2) : cols(4, 8, 5.6, 4.1); for (let i = 0; i < N; i++) { const q = i / 6 | 0, c = g(q), a = i % 6 / 6 * 6.283 + q; pos.push([c[0] + Math.cos(a) * 1.25, c[1] + Math.sin(a) * 1.12]); look.push(c); col.push(HUE[[0, 2, 3, 1, 4, 0, 2, 3][q]]); link.push([i, q * 6 + (i + 1) % 6]); } }
  if (k === 3) for (let i = 0; i < N; i++) { const r = i / 12 | 0, a = i % 12, t = (a - 5.5), w = Math.sin(a * .8 + r * 1.3) * .42; pos.push(tall ? [(r - 1.5) * 2.4 + w, t * 1.1] : [t * 1.95, (r - 1.5) * 2 + w]); look.push(null); col.push(PALE.clone().lerp(HUE[[0, 1, 3, 2][r]], Math.min(1, a / 8))); if (a) link.push([i - 1, i]); }
  if (k === 4) { const g = tall ? cols(6, N, 1.6, 1.62) : cols(12, N, 1.98, 1.98); for (let i = 0; i < N; i++) { const c = g(i); pos.push([c[0] + (rnd(i) - .5) * 1.1, c[1] + (rnd(i + 50) - .5) * 1]); look.push(null); col.push(PALE); }
    pos.forEach((p, i) => pos.map((q, j) => [Math.hypot(p[0] - q[0], p[1] - q[1]), j]).sort((a, b) => a[0] - b[0]).slice(1, 3).forEach(([, j]) => { if (!link.some(l => l[0] === j && l[1] === i || l[0] === i && l[1] === j)) link.push([i, j]); })); }
  return {pos, col, look, link};
}

const stageRef = stage('people', () => {
  const S = room(16), cam = new T.PerspectiveCamera(18, 1, 1, 120), men = crowd(S, N);
  const lines = new T.InstancedMesh(new T.BoxGeometry(1, .02, .05), new T.MeshBasicMaterial({color: '#9b9ba0'}), 140); lines.frustumCulled = false; S.add(lines);
  let tall = cv.clientWidth < 700, at = 0, D = design(0, tall), since = 0, hold = calm, time = 0, order = [];
  const P = D.pos.map((p, i) => ({x: p[0], z: p[1], a: 0, hop: 0, c: D.col[i].clone(), wait: 0}));
  const place = () => { const box = $('shapes'), b = box.children[at]; if (!b) return; box.style.setProperty('--l', b.offsetLeft + 'px'); box.style.setProperty('--w', b.offsetWidth + 'px'); box.parentElement.classList.toggle('first', at === 0); box.parentElement.classList.toggle('last', at === NAMES.length - 1); }; addEventListener('resize', place); document.fonts?.ready.then(place);
  const show = k => { at = k; D = design(k, tall); since = 0; P.forEach((p, i) => { p.wait = rnd(i + k) * .5; });
    if (k === 4) { order = [3, 20, 44].map((s, q) => [s, HUE[[0, 1, 2][q]], 0]); const seen = new Set(order.map(o => o[0])); for (let i = 0; i < order.length; i++) for (const [a, b] of D.link) for (const n of [a === order[i][0] ? b : -1, b === order[i][0] ? a : -1]) if (n >= 0 && !seen.has(n)) { seen.add(n); order.push([n, order[i][1], order[i][2] + 1]); } }
    [...$('shapes').children].forEach((b, i) => b.setAttribute('aria-pressed', i === k)); $('shapetext').textContent = NAMES[k][1]; place(); };
  $('shapes').innerHTML = NAMES.map(([n]) => `<button>${n}</button>`).join(''); [...$('shapes').children].forEach((b, i) => { b.onclick = () => { hold = true; show(i); if (calm) { for (let j = 0; j < 240; j++) frame(.04, last, cv.clientWidth); stageRef.redraw(); } }; });
  const m = new T.Matrix4(), q = new T.Quaternion(), up = new T.Vector3(0, 1, 0), v = new T.Vector3(), s = new T.Vector3(), white = new T.Color('#fff'), tmp = new T.Color();
  const ray = new T.Raycaster(), plane = new T.Plane(up, 0), mouse = new T.Vector2(), hit = new T.Vector3(); let near = false;
  cv.addEventListener('pointermove', e => { const b = cv.getBoundingClientRect(); mouse.set((e.clientX - b.x) / b.width * 2 - 1, 1 - (e.clientY - b.y) / b.height * 2); ray.setFromCamera(mouse, cam); near = !!ray.ray.intersectPlane(plane, hit); }); cv.addEventListener('pointerleave', () => { near = false; });
  let last = 2; const frame = (d, asp, w) => { last = asp;
    if (tall !== w < 700) { tall = w < 700; show(at); }
    const wide = tall ? 10.6 : 25.5, deep = tall ? 15.5 : 10.5, f = Math.tan(cam.fov * Math.PI / 360), dist = Math.max(wide / 2 / f / asp, deep * .62 / 2 / f) + 4, el = tall ? .72 : .52; cam.position.set(0, Math.sin(el) * dist, Math.cos(el) * dist); cam.lookAt(0, tall ? .2 : -.1, 0);
    time += d; since += d; if (!hold && since > 6.5) show((at + 1) % NAMES.length);
    P.forEach((p, i) => { p.wait -= d; const [tx, tz] = D.pos[i], dx = tx - p.x, dz = tz - p.z, L = Math.hypot(dx, dz); let sp = 0, face = 0;
      if (L > .02 && p.wait < 0) { sp = Math.min(L * 3, 7.5); const st = Math.min(L, sp * d); p.x += dx / L * st; p.z += dz / L * st; if (L > .25) face = Math.atan2(dx, dz); }
      if (L < .25 && D.look[i]) face = Math.atan2(D.look[i][0] - p.x, D.look[i][1] - p.z) * .75;
      if (near && Math.hypot(hit.x - p.x, hit.z - p.z) < 1.1 && !p.hop) p.hop = 1; p.hop = Math.max(0, p.hop - d * 2.1);
      let t = Math.atan2(Math.sin(face - p.a), Math.cos(face - p.a)); p.a += t * Math.min(1, d * 9);
      const move = Math.min(1, sp / 3), y = Math.abs(Math.sin(time * 10 + i)) * move * .16 + Math.sin(p.hop * Math.PI) * .6, sq = 1 + Math.sin(time * 2 + i * 1.3) * .012 - (1 - Math.abs(Math.sin(time * 10 + i))) * .07 * move;
      let c = D.col[i]; if (at === 4) { const o = order.find(o => o[0] === i); if (o && since > 1.8 + o[2] * .5) c = o[1]; } p.c.lerp(c, Math.min(1, d * 4));
      men.set(i, p.x, y, p.z, p.a, p.c, 1, sq); });
    men.flush();
    for (let i = 0; i < 140; i++) { const l = D.link[i], g = l ? Math.max(0, Math.min(1, (since - 1.3 - i * .008) * 2)) : 0; if (g) { const a = P[l[0]], b = P[l[1]], dx = b.x - a.x, dz = b.z - a.z; m.compose(v.set(a.x + dx * g / 2, .02, a.z + dz * g / 2), q.setFromAxisAngle(up, -Math.atan2(dz, dx)), s.set(Math.hypot(dx, dz) * g, 1, 1)); } else m.makeScale(0, 0, 0); lines.setMatrixAt(i, m); } lines.instanceMatrix.needsUpdate = true;
  };
  show(0); setTimeout(() => { if (!hold && at === 0) show(2); }, 1600);
  return {scene: S, cam, tick: frame, settle: 200};
});
