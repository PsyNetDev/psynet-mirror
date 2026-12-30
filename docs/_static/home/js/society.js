// A network of 25 places. Each round, everyone takes over a neighbour's version and changes it a little.
// The places belong to people, to AI agents or to both. The colours illustrate the results of Shiiku et al.
// (2026): the more vivid a colour, the more creative the version, and the more hues, the more diverse the network.
import * as T from 'three';
import {RoundedBoxGeometry} from '../vendor/RoundedBoxGeometry.js';
import {stage, room, crowd, tabs, tint, calm, rnd, ease} from './lib.js';

const SIDE = 5, N = SIDE * SIDE, GAP = 1.85, ROUNDS = 5, ROUND = 3, PAUSE = 2.5;
const MODES = [
  ['People', 'Networks of people stayed close to the original story and grew more diverse, but their stories were less creative.', () => 0],
  ['AI agents', 'Networks of AI agents wrote the most creative stories, but soon left the original behind and did not stay diverse.', () => 1],
  ['Both', 'Mixed networks were creative too, but they also stayed diverse and kept the thread of the original story.', i => i % 2],
];
const START = 75, FAVOURITE = 275; // hues: where every version begins, and where AI agents end up on their own

const spot = i => [(i % SIDE - (SIDE - 1) / 2) * GAP, (Math.floor(i / SIDE) - (SIDE - 1) / 2) * GAP];
const near = (a, b) => Math.abs(a % SIDE - b % SIDE) + Math.abs(Math.floor(a / SIDE) - Math.floor(b / SIDE)) === 1;
const places = Array.from({length: N}, (_, i) => i), neighbours = places.map(i => places.filter(j => near(i, j)));
const edges = places.flatMap(i => neighbours[i].filter(j => j > i).map(j => [i, j]));
const delay = i => (i % SIDE + Math.floor(i / SIDE)) * .13 + rnd(i + 9) * .35; // a round moves through the network from one corner

// OKLCH keeps all hues equally bright
function paint(color, [hue, chroma], light) {
  const a = chroma * Math.cos(hue * Math.PI / 180), b = chroma * Math.sin(hue * Math.PI / 180);
  const l = (light + .3963 * a + .2158 * b) ** 3, m = (light - .1056 * a - .0639 * b) ** 3, s = (light - .0895 * a - 1.2915 * b) ** 3;
  const clip = x => Math.max(0, Math.min(1, x));
  return color.setRGB(clip(4.0767 * l - 3.3077 * m + .231 * s), clip(-1.2685 * l + 2.6098 * m - .3413 * s), clip(-.0042 * l - .7034 * m + 1.7076 * s), T.LinearSRGBColorSpace);
}

// A version is [hue, chroma, whether an AI agent made it]. People change it in their own direction, but keep some of the original.
// AI agents make it vivid. They find something new in a version from a person, but pull each other's towards what they all like.
function change([hue, chroma, artificial], agent, seed) {
  const noise = rnd(seed) * 2 - 1;
  if (!agent) return [hue + (START - hue) * .2 + noise * 70, Math.max(.04, chroma * .95), 0];
  return [hue + (FAVOURITE - hue) * (artificial ? .3 : .1) + noise * (artificial ? 25 : 80), chroma + (.135 - chroma) * .8, 1];
}

stage('network', () => {
  const S = room(9), cam = new T.PerspectiveCamera(20, 1, 1, 90), people = crowd(S, N);
  const agents = crowd(S, N, {body: new RoundedBoxGeometry(.74, .6, .56, 4, .1).translate(0, .32, 0), head: new RoundedBoxGeometry(.56, .5, .5, 4, .1).translate(0, .98, 0)});
  const discs = new T.InstancedMesh(new T.CylinderGeometry(.68, .68, .06, 44), new T.MeshStandardMaterial({roughness: .8}), N);
  const parcels = new T.InstancedMesh(new RoundedBoxGeometry(.4, .4, .4, 4, .08), new T.MeshStandardMaterial({roughness: .4}), N);
  const lines = new T.InstancedMesh(new T.BoxGeometry(1, .02, .06), new T.MeshBasicMaterial(), edges.length);
  discs.receiveShadow = parcels.castShadow = true; for (const o of [discs, parcels, lines]) { o.frustumCulled = false; S.add(o); }
  tint(dark => lines.material.color.set(dark ? '#5c5c62' : '#c9c9ce'));

  const m = new T.Matrix4(), q = new T.Quaternion(), up = new T.Vector3(0, 1, 0), v = new T.Vector3(), s = new T.Vector3(), color = new T.Color();
  const put = (mesh, i, x, y, z, turn, size) => mesh.setMatrixAt(i, m.compose(v.set(x, y, z), q.setFromAxisAngle(up, turn), size));
  edges.forEach(([a, b], i) => { const [x, z] = spot(a), [x2, z2] = spot(b); put(lines, i, (x + x2) / 2, .02, (z + z2) / 2, x === x2 ? Math.PI / 2 : 0, s.set(GAP, 1, 1)); });

  let mode = 0, time = 0, round = -1, hold = calm;
  const who = places.map(i => ({kind: 0, turn: 0, now: new T.Color(), version: null, from: null, taken: null, next: null}));
  const label = document.getElementById('round');
  const begin = () => { time = -1.2; round = -1; who.forEach((p, i) => { p.version = [START + (rnd(i + 70) - .5) * 40, .04, 0]; p.from = p.taken = null; }); };
  const show = tabs('societies', MODES, k => { hold = true; mode = k; show(k); begin(); if (calm) finish(); });

  function tick(d, asp) {
    time += d;
    const end = ROUNDS * ROUND + PAUSE;
    if (time > end && !calm) { if (!hold) { mode = (mode + 1) % MODES.length; show(mode); } begin(); }
    const r = Math.min(ROUNDS - 1, Math.floor(Math.max(0, time) / ROUND)); if (r !== round) { round = r; label.textContent = `Round ${r + 1} of ${ROUNDS}`; who.forEach(p => { p.from = null; }); }
    who.forEach((p, i) => {
      const [x, z] = spot(i), agent = MODES[mode][2](i), t = time - round * ROUND - delay(i), seed = i + N * (round + ROUNDS * mode);
      if (t > 0 && t < 1.6 && p.from === null) { p.from = neighbours[i][Math.floor(rnd(seed + .5) * neighbours[i].length)]; p.taken = who[p.from].version; p.next = change(p.taken, agent, seed + 200); }
      const busy = p.from !== null && t > 0 && t < 1.6, fly = busy ? ease((t - .25) / .75) : 0, land = busy ? Math.max(0, Math.min(1, (t - 1) / .45)) : 0;
      if (busy && t > 1) p.version = p.next;
      // turn to the neighbour, then back
      const [fx, fz] = busy ? spot(p.from) : [x, z], face = busy && t < 1.1 ? Math.atan2(fx - x, fz - z) * .55 : 0; p.turn += (face - p.turn) * Math.min(1, d * 8);
      p.kind += Math.sign(agent - p.kind) * Math.min(Math.abs(agent - p.kind), d * 1.6);
      p.now.lerp(paint(color, p.version, .76), Math.min(1, d * 6));
      const hop = Math.sin(land * Math.PI) * .22, breathe = 1 + Math.sin(time * 2 + i * 1.3) * .012;
      people.set(i, x, hop, z, p.turn, p.now, Math.max(.0001, 1 - p.kind * 2), breathe); agents.set(i, x, hop, z, p.turn, p.now, Math.max(.0001, p.kind * 2 - 1), 1);
      put(discs, i, x, .03, z, 0, s.set(1, 1, 1)); discs.setColorAt(i, color.copy(p.now));
      const size = busy && fly < 1 ? Math.min(1, fly * 6) * (1 - ease((fly - .85) / .15) * .6) : .0001;
      put(parcels, i, fx + (x - fx) * fly, 1.1 + Math.sin(fly * Math.PI) * .9, fz + (z - fz) * fly, t * 2, s.setScalar(size)); parcels.setColorAt(i, p.taken ? paint(color, p.taken, .76) : color);
    });
    people.flush(); agents.flush(); for (const o of [discs, parcels]) { o.instanceMatrix.needsUpdate = true; o.instanceColor.needsUpdate = true; }
    const angle = .62, high = .62, D = 6.5 / Math.tan(cam.fov * Math.PI / 360) / Math.min(asp, 1.35); cam.position.set(Math.sin(angle) * Math.cos(high) * D, Math.sin(high) * D, Math.cos(angle) * Math.cos(high) * D); cam.lookAt(.25, .3, 0);
  }
  const finish = () => { for (let i = 0; i < 25 * (ROUNDS * ROUND + 2); i++) tick(.04, 1); scene.redraw(); };
  show(0); begin();
  const scene = {scene: S, cam, tick, settle: 25 * (ROUNDS * ROUND + 2)}; return scene;
});
