// The island: flat in the trials, and a landscape of everybody's chords at the
// end. On the landscape, the gap between the two lower notes grows from left to
// right, and the gap between the two upper notes from front to back.
import {
  THREE, View, addSunlight, calm, clamp, ease, mix, noise, person, turn,
} from "/static/packages/psynet/scripts/scene-3d.js";

const SIZE = 15;
// The answers are counted on a grid of this many points a side. The land goes
// on for some points more on each side, down to the sea.
const GRID = 101;
const BEACH = 15;
// How far, in semitones, an answer raises the land around it.
const SPREAD = 0.4;
const TOP = 3.6;
const SECONDS_TO_RISE = 2.5;
const FLAT = 0.2;
const SEA = 0.1;
// The colours of the land from low to high.
const RAMP = [
  [0, "#ecd6a4"], [0.13, "#ecd6a4"], [0.18, "#a9bf66"], [0.4, "#6fa257"],
  [0.6, "#5b8a55"], [0.74, "#a08d7c"], [0.87, "#cfc7c0"], [0.93, "#ffffff"], [1.1, "#ffffff"],
].map(([height, color]) => [height, new THREE.Color(color)]);
const FLAG = "#e0362c";

// How often people stopped near each point of the grid, from 0 to 1.
function countAnswers(answers, low, high) {
  let step = (high - low) / (GRID - 1);
  let reach = Math.ceil((3 * SPREAD) / step);
  let land = new Float32Array(GRID * GRID);
  for (let [x, z] of answers.map((chord) => chord.map((gap) => (gap - low) / step))) {
    for (let j = Math.max(0, Math.ceil(z - reach)); j <= Math.min(GRID - 1, z + reach); j++) {
      for (let i = Math.max(0, Math.ceil(x - reach)); i <= Math.min(GRID - 1, x + reach); i++) {
        let distance = Math.hypot(i - x, j - z) * step;
        land[j * GRID + i] += Math.exp(-((distance / SPREAD) ** 2) / 2);
      }
    }
  }
  let most = Math.max(...land);
  return land.map((count) => (count / most) ** 0.8);
}

export class Island {
  constructor(canvas, { min_gap: low, max_gap: high, answers }) {
    this.view = new View(canvas, { fieldOfView: 36 });
    this.low = low;
    this.high = high;
    this.target = answers ? countAnswers(answers, low, high) : null;
    this.flags = [];
    this.waves = [];
    this.build();
    this.view.onResize = () => this.look();
    this.shape(calm ? 1 : 0);
  }

  build() {
    let { scene } = this.view;
    scene.background = new THREE.Color("#cfe6ee");
    scene.fog = new THREE.Fog("#cfe6ee", 30, 90);
    addSunlight(scene, 18, { sky: "#e8f4ff", earth: "#c9b48a", sun: "#fff0d6", from: [-12, 10, 2], hard: 3 });
    let points = GRID + 2 * BEACH;
    let width = (SIZE * (points - 1)) / (GRID - 1);
    let ground = new THREE.PlaneGeometry(width, width, points - 1, points - 1).rotateX(-Math.PI / 2);
    ground.setAttribute("color", new THREE.BufferAttribute(new Float32Array(points * points * 3), 3));
    this.land = new THREE.Mesh(ground, new THREE.MeshStandardMaterial({ vertexColors: true, roughness: 0.95 }));
    let sea = new THREE.Mesh(
      new THREE.PlaneGeometry(240, 240).rotateX(-Math.PI / 2),
      new THREE.MeshStandardMaterial({ color: "#48a9c4", roughness: 0.35 })
    );
    this.land.castShadow = this.land.receiveShadow = true;
    this.me = person("#009fe3");
    scene.add(this.land, sea);
    this.view.addMoving(this.me);
  }

  // Raises the land, from flat at 0 to the counted answers at 1.
  shape(share) {
    this.share = share;
    let { position, color } = this.land.geometry.attributes;
    let points = GRID + 2 * BEACH;
    let shade = new THREE.Color();
    for (let n = 0; n < position.count; n++) {
      let i = (n % points) - BEACH;
      let j = GRID - 1 + BEACH - Math.floor(n / points);
      let [a, b] = [clamp(i, 0, GRID - 1), clamp(j, 0, GRID - 1)];
      let outside = Math.hypot(i - a, j - b) / BEACH;
      let rough = outside > 0 ? (noise(i * 0.2, j * 0.2) - 0.5) * 0.5 : 0;
      let height = mix(this.heightAt(a, b), -0.12, ease(outside * 1.35 + rough));
      position.setY(n, (height - SEA) * TOP);
      let at = clamp(height + (noise(i * 0.7, j * 0.7) - 0.5) * 0.05, 0, 1);
      let next = RAMP.findIndex(([from]) => from > at);
      let [from, to] = [RAMP[next - 1], RAMP[next]];
      shade.lerpColors(from[1], to[1], (at - from[0]) / (to[0] - from[0])).toArray(color.array, n * 3);
    }
    position.needsUpdate = color.needsUpdate = true;
    this.land.geometry.computeVertexNormals();
    this.land.geometry.computeBoundingSphere();
    // The sun's shadows aren't worked out in every frame on a slow device.
    if (this.view.renderer) {
      this.view.renderer.shadowMap.needsUpdate = true;
    }
  }

  // The height at a point of the grid. Even where nobody stopped there is land.
  heightAt(i, j) {
    let counted = this.target === null ? FLAT : 0.13 + 0.87 * this.target[j * GRID + i];
    return mix(FLAT, counted, ease(this.share));
  }

  // Where a chord is on the island, on the ground.
  place(chord) {
    let [i, j] = chord.map((gap) => ((clamp(gap, this.low, this.high) - this.low) / (this.high - this.low)) * (GRID - 1));
    let [a, b] = [Math.min(GRID - 2, Math.floor(i)), Math.min(GRID - 2, Math.floor(j))];
    let height = mix(
      mix(this.heightAt(a, b), this.heightAt(a + 1, b), i - a),
      mix(this.heightAt(a, b + 1), this.heightAt(a + 1, b + 1), i - a),
      j - b
    );
    return new THREE.Vector3((i / (GRID - 1) - 0.5) * SIZE, (height - SEA) * TOP, (0.5 - j / (GRID - 1)) * SIZE);
  }

  // The chord under a position on the canvas, or null beside the island.
  chordAt(x, y) {
    let ray = new THREE.Raycaster();
    let { width, height, camera } = this.view;
    ray.setFromCamera(new THREE.Vector2((x / width) * 2 - 1, 1 - (y / height) * 2), camera);
    let hit = ray.intersectObject(this.land)[0];
    if (hit === undefined) {
      return null;
    }
    let chord = [hit.point.x, -hit.point.z].map((at) => mix(this.low, this.high, at / SIZE + 0.5));
    return chord.every((gap) => gap >= this.low && gap <= this.high) ? chord : null;
  }

  addFlag(chord) {
    let flag = new THREE.Group();
    let pole = new THREE.Mesh(
      new THREE.CylinderGeometry(0.035, 0.035, 1.5, 8).translate(0, 0.75, 0),
      new THREE.MeshStandardMaterial({ color: "#ffffff" })
    );
    let cloth = new THREE.Mesh(
      new THREE.ShapeGeometry(new THREE.Shape([[0, 0], [0.75, -0.25], [0, -0.5]].map((p) => new THREE.Vector2(...p)))),
      new THREE.MeshStandardMaterial({ color: FLAG, side: THREE.DoubleSide, roughness: 0.6 })
    );
    cloth.position.set(0.03, 1.48, 0);
    pole.castShadow = cloth.castShadow = true;
    flag.add(pole, cloth);
    this.view.scene.add(flag);
    this.flags.push({ flag, chord });
  }

  // Sends a ring out from the figure, like a wave of sound.
  addWave() {
    let wave = new THREE.Mesh(
      new THREE.RingGeometry(0.9, 1, 56).rotateX(-Math.PI / 2),
      new THREE.MeshBasicMaterial({ color: "#ffffff", transparent: true, depthWrite: false })
    );
    wave.position.copy(this.me.position);
    wave.position.y += 0.06;
    wave.age = 0;
    this.view.scene.add(wave);
    this.waves.push(wave);
  }

  // Walks the figure toward a place, and moves everything else on.
  tick(seconds, goal) {
    let { me } = this;
    if (this.target !== null && this.share < 1) {
      this.shape(Math.min(1, this.share + seconds / SECONDS_TO_RISE));
    }
    let step = goal.clone().sub(me.position);
    if (Math.hypot(step.x, step.z) > 0.02) {
      me.rotation.y = turn(me.rotation.y, Math.atan2(step.x, step.z), seconds * 10);
      me.position.addScaledVector(step, calm ? 1 : Math.min(1, seconds * 11));
      me.walked = (me.walked ?? 0) + seconds;
    } else {
      me.rotation.y = turn(me.rotation.y, 0, seconds * 6);
    }
    me.position.y = goal.y + (calm ? 0 : Math.abs(Math.sin((me.walked ?? 0) * 11)) * clamp(step.length()) * 0.2);
    for (let { flag, chord } of this.flags) {
      flag.position.copy(this.place(chord));
    }
    this.waves = this.waves.filter((wave) => {
      wave.age += seconds / 1.6;
      wave.scale.setScalar(0.4 + wave.age * 3);
      wave.material.opacity = 0.7 * (1 - wave.age);
      if (wave.age < 1) {
        return true;
      }
      this.view.scene.remove(wave);
      wave.geometry.dispose();
      wave.material.dispose();
      return false;
    });
  }

  // Fits the island into the part of the window above the page's card.
  look() {
    let half = (SIZE / 2) * 1.12;
    let corners = [[-half, -half], [half, -half], [-half, half], [half, half]].map(([x, z]) => new THREE.Vector3(x, 0, z));
    let card = document.querySelector("#main-body")?.getBoundingClientRect();
    let covered = card ? this.view.height - card.top + 16 : 0;
    let high = this.target === null ? 1.5 : TOP;
    let tilt = this.view.height > this.view.width ? 0.95 : 0.6;
    this.view.fit(
      [...corners, new THREE.Vector3(0, high, -half)],
      new THREE.Vector3(),
      new THREE.Vector3(0, tilt, 1),
      this.view.room(75, clamp(covered, 0, this.view.height * 0.6))
    );
    // The haze starts behind the island, however far away the camera is.
    let distance = this.view.camera.position.length();
    Object.assign(this.view.scene.fog, { near: distance + SIZE, far: distance + 5 * SIZE });
  }
}
