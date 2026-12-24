import * as T from 'three';
import {stage} from './lib.js';
import {makeWorld, COLORS} from './world.js';
const $ = id => document.getElementById(id), cv = $('game');
stage('game', () => {
  const w = makeWorld({player: true}), ray = new T.Raycaster();
  const hud = () => { $('gscore').textContent = w.who[0].score; $('gothers').innerHTML = w.who.slice(1).map((p, i) => `<span><i style="background:${COLORS[i + 1]}"></i>${p.score}</span>`).join(''); $('gleft').style.width = 100 * w.fruit.length / w.MAX + '%'; $('gmsg').textContent = w.fruit.length < 5 ? 'Nearly picked bare. Will anyone wait?' : ''; };
  w.onscore = hud; hud();
  cv.addEventListener('click', e => { const b = cv.getBoundingClientRect(); ray.setFromCamera(new T.Vector2((e.clientX - b.x) / b.width * 2 - 1, 1 - (e.clientY - b.y) / b.height * 2), w.cam); const h = ray.intersectObject(w.land)[0]; if (h) w.go(h.point.x, h.point.z); });
  const K = {ArrowUp: [0, -1], ArrowDown: [0, 1], ArrowLeft: [-1, 0], ArrowRight: [1, 0]}, held = new Set(), sync = () => { w.keys.x = w.keys.z = 0; held.forEach(k => { w.keys.x += K[k][0]; w.keys.z += K[k][1]; }); };
  cv.addEventListener('keydown', e => { if (K[e.key]) { e.preventDefault(); held.add(e.key); sync(); } }); cv.addEventListener('keyup', e => { held.delete(e.key); sync(); }); cv.addEventListener('blur', () => { held.clear(); sync(); });
  return {scene: w.scene, cam: w.cam, tone: true, live: true, tick: (d, a) => w.step(d, a, a < 1 ? .8 : .84)};
});
