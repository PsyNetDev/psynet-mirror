// A small commons game: fruit regrows only while enough is left on the island.
import * as T from 'three';
import {OUTLINE} from './lib.js';

export const COLORS = ['#f9b233', '#1f9fe0', '#d8443a', '#22a05a', '#6d5bd0'];
const hash = (x, z) => { const s = Math.sin(x * 127.1 + z * 311.7) * 43758.5453; return s - Math.floor(s); };
const mix = (a, b, t) => a + (b - a) * t;
const noise = (x, z) => { const i = Math.floor(x), j = Math.floor(z), u = x - i, v = z - j, s = t => t * t * (3 - 2 * t); return mix(mix(hash(i, j), hash(i + 1, j), s(u)), mix(hash(i, j + 1), hash(i + 1, j + 1), s(u)), s(v)); };
const ground = (x, z) => { const r = Math.hypot(x, z) + (noise(x * .5 + 9, z * .5) - .5) * 2.2, edge = Math.min(1, Math.max(0, (10 - r) / 2.6)); return -1.1 + 1.45 * edge * edge * (3 - 2 * edge) + (noise(x * .45, z * .45) - .5) * .8 * edge; };

const dot = (() => { const c = document.createElement('canvas'); c.width = c.height = 64; const g = c.getContext('2d'), r = g.createRadialGradient(32, 32, 0, 32, 32, 32); r.addColorStop(0, 'rgba(255,226,140,.9)'); r.addColorStop(.35, 'rgba(255,186,80,.35)'); r.addColorStop(1, 'rgba(255,170,60,0)'); g.fillStyle = r; g.fillRect(0, 0, 64, 64); return c; })();

const sky = () => { const c = document.createElement('canvas'); c.width = 4; c.height = 256; const g = c.getContext('2d'), l = g.createLinearGradient(0, 0, 0, 256);
  [[0, '#86afd9'], [.09, '#c9d3dc'], [.17, '#f3cfb1'], [1, '#f3cfb1']].forEach(([p, k]) => l.addColorStop(p, k)); g.fillStyle = l; g.fillRect(0, 0, 4, 256); const t = new T.CanvasTexture(c); t.colorSpace = T.SRGBColorSpace; return t; };

export function person(color) {
  const g = new T.Group(), m = new T.MeshStandardMaterial({color, roughness: .42}), k = new T.MeshStandardMaterial({color: '#1d1d1f', roughness: .3});
  const pts = OUTLINE.map(p => new T.Vector2(...p));
  const body = new T.Mesh(new T.LatheGeometry(new T.SplineCurve(pts).getPoints(28), 36), m), head = new T.Mesh(new T.SphereGeometry(.29, 32, 24), m);
  head.position.y = 1.0; g.add(body, head);
  for (const s of [-1, 1]) { const e = new T.Mesh(new T.SphereGeometry(.042, 12, 10), k); e.position.set(s * .1, 1.04, .265); g.add(e); }
  g.traverse(o => { o.castShadow = true; }); g.head = head; return g;
}

export function makeWorld({player = false, shadow = 2048} = {}) {
  const scene = new T.Scene(); scene.background = sky(); scene.fog = new T.Fog('#f3cfb1', 26, 105);
  const cam = new T.PerspectiveCamera(34, 1.6, .1, 140);
  scene.add(new T.HemisphereLight('#cfe3ff', '#b98d6a', 1.5));
  const sun = new T.DirectionalLight('#ffd6a0', 3.6); sun.position.set(-11, 13, 5); sun.castShadow = true; sun.shadow.mapSize.set(shadow, shadow); sun.shadow.bias = -.0004; sun.shadow.normalBias = .03; sun.shadow.radius = 5;
  Object.assign(sun.shadow.camera, {left: -13, right: 13, top: 13, bottom: -13, near: 1, far: 42}); scene.add(sun);

  const sea = new T.Mesh(new T.PlaneGeometry(260, 260, 1, 1), new T.MeshStandardMaterial({color: '#3f97a8', roughness: .22, metalness: .1})); sea.rotation.x = -Math.PI / 2; sea.position.y = -.62; sea.receiveShadow = true; scene.add(sea);
  // island
  let geo = new T.PlaneGeometry(27, 27, 84, 84); geo.rotateX(-Math.PI / 2); let p = geo.attributes.position; for (let i = 0; i < p.count; i++) p.setY(i, ground(p.getX(i), p.getZ(i)));
  geo = geo.toNonIndexed(); p = geo.attributes.position; const col = new Float32Array(p.count * 3), c = new T.Color();
  for (let i = 0; i < p.count; i += 3) { const y = (p.getY(i) + p.getY(i + 1) + p.getY(i + 2)) / 3, n = hash(p.getX(i), p.getZ(i)); c.set(y < -.28 ? '#ecd3a1' : y < .12 ? '#a8bd62' : '#7fae58').offsetHSL(0, 0, (n - .5) * .035); for (let j = 0; j < 3; j++) c.toArray(col, (i + j) * 3); }
  geo.setAttribute('color', new T.BufferAttribute(col, 3)); geo.computeVertexNormals();
  const land = new T.Mesh(geo, new T.MeshStandardMaterial({vertexColors: true, roughness: .95, flatShading: true})); land.receiveShadow = true; scene.add(land);

  const std = (color, o = {}) => new T.MeshStandardMaterial({color, roughness: .85, flatShading: true, ...o});
  const leaf = ['#e98a7d', '#f0a45c', '#5f9a5b', '#7eb06a', '#f2b9b2'].map(k => std(k)), bark = std('#7b5642'), stone = std('#b9b1ab'), ico = new T.IcosahedronGeometry(1, 1), trunk = new T.CylinderGeometry(.09, .16, 1.5, 7);
  const mesh = (g, m, x, y, z, s) => { const o = new T.Mesh(g, m); o.position.set(x, y, z); s?.length ? o.scale.set(...s) : o.scale.setScalar(s || 1); o.castShadow = o.receiveShadow = true; return o; };
  const trees = [];
  [[-6.6, -3.4, 1.25, 0], [-5, -5.6, 1.05, 1], [-7.4, .4, .9, 2], [-2.4, -7, 1.3, 3], [.6, -7.6, 1.05, 4], [3.4, -6.6, 1.35, 0], [6, -4.8, 1.1, 2], [7.4, -1.6, 1.15, 1], [7, 1.8, .85, 3], [-6.4, 3.8, .8, 4], [-1.2, -3.4, .95, 1], [4, -1.4, .8, 4]].forEach(([x, z, s, k], i) => {
    const g = new T.Group(); g.position.set(x, ground(x, z) - .05, z); g.scale.setScalar(s); g.rotation.y = i * 1.7;
    g.add(mesh(trunk, bark, 0, .75, 0), mesh(ico, leaf[k], 0, 1.95, 0, [.88, .82, .88]), mesh(ico, leaf[k], .48, 1.6, .2, .52), mesh(ico, leaf[k], -.42, 1.7, -.22, .56), mesh(ico, leaf[k], .05, 2.5, .05, .5)); scene.add(g); trees.push(g); });
  [[-3.6, 5.6, .5], [-3, 6.1, .3], [5.4, 4.6, .55], [2, -5.2, .4], [-8, -1.8, .5], [8.2, .4, .38]].forEach(([x, z, s]) => scene.add(mesh(ico, stone, x, ground(x, z) + s * .2, z, [s, s * .75, s * .9])));
  // far hills and clouds
  const hill = std('#8c93ac'); [[-34, -46, 13], [-20, -56, 17], [2, -60, 12], [19, -54, 18], [38, -44, 13]].forEach(([x, z, s], i) => { const o = mesh(new T.ConeGeometry(1, 1, 7, 1), hill, x, s * .22 - .6, z, [s, s * .6, s]); o.rotation.y = i; o.castShadow = false; scene.add(o); });
  const puff = std('#fff4ea', {flatShading: false, emissive: '#e8b99a', emissiveIntensity: .25}), clouds = [[-15, 9.5, -26, 1.3], [4, 11.5, -32, 1.7], [18, 8.6, -25, 1.1]].map(([x, y, z, s]) => { const g = new T.Group(); [[0, 0, 1], [1.2, -.12, .78], [-1.2, -.16, .7], [.45, .42, .74]].forEach(([a, b, r]) => { const m = mesh(new T.SphereGeometry(1, 20, 14), puff, a, b, 0, [r, r * .68, r * .7]); m.castShadow = false; g.add(m); }); g.position.set(x, y, z); g.scale.setScalar(s); scene.add(g); return g; });

  // fruit
  const MAX = 18, fruit = [], glow = new T.SpriteMaterial({map: new T.CanvasTexture(dot), blending: T.AdditiveBlending, depthWrite: false, transparent: true, opacity: .6}), gold = new T.MeshStandardMaterial({color: '#ffc247', emissive: '#ff9a1f', emissiveIntensity: .85, roughness: .3}), ball = new T.SphereGeometry(.17, 20, 16);
  const spot = () => { let x, z; do { const a = Math.random() * 6.283, r = 1 + Math.sqrt(Math.random()) * 5.2; x = Math.cos(a) * r; z = Math.sin(a) * r; } while (trees.some(t => Math.hypot(t.position.x - x, t.position.z - z) < 1.1)); return [x, z]; };
  const grow = () => { const [x, z] = spot(), g = new T.Group(), b = new T.Mesh(ball, gold), s = new T.Sprite(glow); b.castShadow = true; s.scale.setScalar(.95); g.add(b, s); g.position.set(x, 0, z); g.t = 0; g.ph = Math.random() * 6; scene.add(g); fruit.push(g); };
  for (let i = 0; i < 14; i++) grow();

  const who = COLORS.map((k, i) => { const g = person(k), a = i / 5 * 6.283 + .5; g.position.set(Math.cos(a) * 3.4, 0, Math.sin(a) * 3.1 + .6); g.to = null; g.score = 0; g.v = i === 0 && player ? 3.5 : 1.7 + i * .12; g.hold = [.3, .5, .2, .6, .4][i]; g.hop = 0; g.wait = i * .5; scene.add(g); return g; });
  const ring = new T.Mesh(new T.TorusGeometry(.52, .035, 10, 48), new T.MeshBasicMaterial({color: '#fff'})); ring.rotation.x = Math.PI / 2; ring.visible = player; scene.add(ring);
  let time = 0, spare = 0; const look = new T.Vector3(0, .6, 0), keys = {x: 0, z: 0};
  const api = {scene, cam, who, fruit, MAX, keys, onscore: null,
    go(x, z) { const r = Math.hypot(x, z), k = r > 7 ? 7 / r : 1; who[0].to = [x * k, z * k]; }, land,
    step(d, aspect, wide = 1) {
      time += d; d = Math.min(d, .05); let taken = false;
      spare += d * .16 * fruit.length * (1 - fruit.length / MAX); if (spare > 1) { spare--; grow(); taken = true; }
      who.forEach((g, i) => { const me = player && i === 0, P = g.position;
        if (me && (keys.x || keys.z)) g.to = [P.x + keys.x, P.z + keys.z].map(v => Math.max(-7, Math.min(7, v)));
        if (!me) { g.wait -= d; if (g.wait < 0 && (!g.to || !g.goal || !fruit.includes(g.goal))) { const rich = fruit.length / MAX > g.hold, near = fruit.filter(f => !who.some(o => o !== g && o.goal === f)).sort((a, b) => a.position.distanceTo(P) - b.position.distanceTo(P))[0]; if (rich && near) { g.goal = near; g.to = [near.position.x, near.position.z]; } else if (!g.to) { g.goal = null; g.to = spot(); } } }
        let speed = 0; if (g.to) { const dx = g.to[0] - P.x, dz = g.to[1] - P.z, L = Math.hypot(dx, dz); if (L < .12) { g.to = null; if (!me) g.wait = .3 + Math.random(); } else { speed = Math.min(1, L * 2.5); P.x += dx / L * g.v * speed * d; P.z += dz / L * g.v * speed * d; let da = Math.atan2(dx, dz) - g.rotation.y; da = Math.atan2(Math.sin(da), Math.cos(da)); g.rotation.y += da * Math.min(1, d * 9); } }
        who.forEach(o => { if (o !== g) { const x = P.x - o.position.x, z = P.z - o.position.z, L = Math.hypot(x, z); if (L < .85 && L > .01) { P.x += x / L * d * 1.6; P.z += z / L * d * 1.6; } } });
        g.hop = Math.max(0, g.hop - d * 2.2); const w = Math.abs(Math.sin(time * 9 + i)) * speed;
        P.y = ground(P.x, P.z) + w * .13 + Math.sin(g.hop * Math.PI) * .55; g.scale.set(1 + (1 - w) * .025 * speed, 1 - (1 - w) * .06 * speed, 1); g.head.position.y = 1 + Math.sin(time * 2 + i) * .018 + w * .04;
        const f = fruit.findIndex(q => q.t > .6 && Math.hypot(q.position.x - P.x, q.position.z - P.z) < .55); if (f >= 0) { scene.remove(fruit[f]); fruit.splice(f, 1); g.score++; g.hop = 1; taken = true; if (!me) { g.to = null; g.goal = null; g.wait = .5 + Math.random() * 1.2; } } });
      fruit.forEach(f => { f.t += d; const s = Math.min(1, f.t * 1.6); f.scale.setScalar(s); f.position.y = ground(f.position.x, f.position.z) + .42 + Math.sin(time * 2 + f.ph) * .07; });
      clouds.forEach((g, i) => { g.position.x += d * (.12 + i * .04); if (g.position.x > 30) g.position.x = -30; });
      ring.position.copy(who[0].position); ring.position.y = ground(ring.position.x, ring.position.z) + .06;
      const a = Math.sin(time * .1) * .22, R = wide * Math.max(1, 1.35 / aspect), f = player ? who[0].position : {x: 0, z: 0}; look.x += (f.x * .35 - look.x) * d * 1.5; look.z += (f.z * .25 - look.z) * d * 1.5;
      cam.position.set(look.x + Math.sin(a) * 17 * R, 5.7 * R, look.z + Math.cos(a) * 17 * R); cam.lookAt(look.x, 1.35, look.z - .6);
      if (taken) api.onscore?.();
    }};
  return api;
}
