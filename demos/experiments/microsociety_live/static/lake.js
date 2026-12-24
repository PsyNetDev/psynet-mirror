// Draws the lake in 3D: the land around it, its fishing spots, and the boats.
// fishing.js says where the boats go and what they catch.
import {
  THREE, View, addSunlight, addTrees, calm, clamp, ease, gradient, land,
  material, mesh, mix, noise, person, turn,
} from "/static/packages/psynet/scripts/scene-3d.js";

// Where the spots are, on a wide and on a tall lake.
const WIDE = [[-7, -2.5], [-2.6, -3.5], [2.3, -3.2], [6.9, -2.2], [-7.4, 2.2], [-2.6, 2.6], [2.6, 2.3], [7.2, 2.4]];
const TALL = [[-3.1, -5.3], [2.6, -5.6], [-3.3, -1.9], [3.1, -1.9], [-3.3, 1.7], [3, 1.6], [-2.8, 5.2], [2.7, 5.2]];
// How far from a spot's middle its boats lie.
const BERTH = 1.75;
const FISH_SECONDS = 0.7;

function hull() {
  let shape = new THREE.Shape();
  shape.moveTo(0, 1.15);
  shape.quadraticCurveTo(0.62, 0.35, 0.46, -0.85);
  shape.lineTo(-0.46, -0.85);
  shape.quadraticCurveTo(-0.62, 0.35, 0, 1.15);
  return shape;
}

function makeBoat(color) {
  let group = new THREE.Group();
  let shape = hull();
  let sides = mesh(
    new THREE.ExtrudeGeometry(shape, {
      depth: 0.26, bevelEnabled: true, bevelSize: 0.08, bevelThickness: 0.07, bevelSegments: 3,
    }),
    "#fbf6ee",
    { flatShading: false }
  );
  sides.rotation.x = Math.PI / 2;
  sides.position.y = 0.28;
  let deck = mesh(new THREE.ShapeGeometry(shape), "#a9744f", { side: THREE.DoubleSide });
  deck.rotation.x = Math.PI / 2;
  deck.scale.set(0.84, 0.84, 1);
  deck.position.y = 0.365;
  let fisher = person(color);
  fisher.scale.setScalar(0.82);
  fisher.position.set(0, 0.22, -0.2);
  let rod = mesh(new THREE.CylinderGeometry(0.016, 0.028, 1.7, 6), "#6b4a37");
  rod.position.set(0.28, 0.95, 0.55);
  rod.rotation.x = 0.95;
  group.add(sides, deck, fisher, rod);
  group.fisher = fisher;
  return group;
}

function makeFish() {
  let silver = new THREE.MeshStandardMaterial({ color: "#dfeaf0", roughness: 0.25, metalness: 0.35 });
  let group = new THREE.Group();
  group.add(
    new THREE.Mesh(new THREE.SphereGeometry(0.14, 10, 8).scale(0.6, 0.8, 1.7), silver),
    new THREE.Mesh(new THREE.ConeGeometry(0.12, 0.2, 4).rotateX(Math.PI / 2).translate(0, 0, -0.28), silver)
  );
  return group;
}

function wave(x, z, time) {
  let t = calm ? 0 : time;
  return Math.sin(x * 0.9 + t * 1.1) * 0.1 + Math.sin(z * 1.2 - t * 0.9 + x * 0.4) * 0.08;
}

export class Lake {
  constructor(canvas) {
    this.view = new View(canvas, { fieldOfView: 40 });
    this.tall = canvas.clientWidth < canvas.clientHeight * 1.15;
    this.places = this.tall ? TALL : WIDE;
    this.boats = new Map();
    this.fish = [];
    this.build();
    this.view.onResize = () => this.fitCamera();
  }

  build() {
    let scene = this.view.scene;
    let [a, b] = this.tall ? [5.8, 9.2] : [11.5, 6.6];
    scene.background = gradient([[0, "#6f9ed0"], [0.22, "#b9cddd"], [0.4, "#f6cda9"], [1, "#f3cfb1"]]);
    scene.fog = new THREE.Fog("#f3cfb1", 38, 120);
    addSunlight(scene, 20, { from: [-12, 11, -3], hard: 3.6 });
    let shore = (x, z) => Math.hypot(x / a, z / b) + (noise(x * 0.28 + 7, z * 0.28) - 0.5) * 0.28;
    let height = (x, z) => {
      let up = shore(x, z) - 1.12;
      if (up < 0) {
        return Math.max(-1.6, up * 7);
      }
      // Lower in front, so the land doesn't hide the lake.
      let back = z < 0 ? 1 : mix(1, 0.22, clamp(z / b));
      return Math.min(1, up * 2.2) * 0.7 + Math.min(4.5, up * 2.4) * back * (0.45 + noise(x * 0.16, z * 0.16));
    };
    scene.add(
      land(110, 100, [150, 136], height, (y) =>
        y < 0.42 ? "#ecd3a1" : y < 1.5 ? "#a8bd62" : y < 3 ? "#7fae58" : "#699a55"
      )
    );
    let leaves = ["#e98a7d", "#f0a45c", "#5f9a5b", "#7eb06a", "#f2b9b2", "#e4b04e"];
    let trees = [];
    for (let i = 0; i < 1400 && trees.length < 95; i++) {
      let x = (noise(i * 3.7, 1.3) - 0.5) * 74;
      let z = -34 + noise(i * 5.1, 9.7) * (34 + b * 0.55);
      let e = shore(x, z);
      if (e > 1.3 && e < 4.4 && !trees.some((tree) => Math.hypot(tree[0] - x, tree[2] - z) < 1.7)) {
        trees.push([x, height(x, z) - 0.05, z, 0.85 + noise(i, 4) * 0.75, leaves[i % leaves.length]]);
      }
    }
    addTrees(scene, trees);
    for (let [x, z, size] of [[-46, -62, 24], [-24, -74, 32], [4, -80, 25], [28, -72, 34], [54, -60, 25]]) {
      let mountain = new THREE.Mesh(new THREE.ConeGeometry(1, 1, 7, 1), material("#8c93ac"));
      mountain.position.set(x, size * 0.24, z);
      mountain.scale.set(size, size * 0.6, size);
      mountain.rotation.y = x;
      scene.add(mountain);
    }
    this.water = new THREE.PlaneGeometry(2 * a + 6, 2 * b + 6, 44, 34);
    this.water.rotateX(-Math.PI / 2);
    let surface = new THREE.Mesh(this.water, material("#3d98ad", { roughness: 0.3, metalness: 0.25 }));
    surface.receiveShadow = true;
    scene.add(surface);
    this.rings = this.places.map(([x, z]) => {
      let ring = new THREE.Mesh(
        new THREE.TorusGeometry(0.95, 0.03, 8, 48).rotateX(Math.PI / 2),
        new THREE.MeshBasicMaterial({ color: "#fff", transparent: true, opacity: 0.6 })
      );
      ring.position.set(x, 0.07, z);
      scene.add(ring);
      return ring;
    });
  }

  fitCamera() {
    let points = [
      ...this.places.flatMap(([x, z]) => [
        new THREE.Vector3(x - 1.9, 0, z + 1.4),
        new THREE.Vector3(x + 1.9, 1.4, z - 1),
      ]),
      new THREE.Vector3(...this.home(0, 1)).add(new THREE.Vector3(0, 0, 1)),
    ];
    let up = this.tall ? 0.95 : 0.5;
    this.view.fit(points, new THREE.Vector3(), new THREE.Vector3(0, up, 1), this.view.room(this.tall ? 140 : 210, this.tall ? 110 : 90));
  }

  // Where boat `index` of `count` waits before its first move.
  home(index, count) {
    return [(index - (count - 1) / 2) * 1.9, 0, this.tall ? 7.9 : 5.2];
  }

  // Where boat `index` of `count` lies at a spot.
  berth(spot, index, count) {
    let [x, z] = this.places[spot - 1];
    let angle = 1.2 + (index / Math.max(count, 2)) * 2 * Math.PI;
    return [x + Math.sin(angle) * BERTH, 0, z + Math.cos(angle) * BERTH * 0.85];
  }

  // The box around a spot and its boats on the canvas, in CSS pixels.
  spotBox(spot) {
    let [x, z] = this.places[spot - 1];
    let corners = [[-2.2, -1.75], [2.2, -1.75], [-2.2, 1.75], [2.2, 1.75]].map(([dx, dz]) =>
      this.view.at(new THREE.Vector3(x + dx, 0.2, z + dz))
    );
    let xs = corners.map((corner) => corner[0]);
    let ys = corners.map((corner) => corner[1]);
    return { left: Math.min(...xs), top: Math.min(...ys), right: Math.max(...xs), bottom: Math.max(...ys) };
  }

  addBoat(who, color, target) {
    let group = makeBoat(color);
    group.position.set(...target);
    group.rotation.y = Math.PI;
    this.view.addMoving(group);
    this.boats.set(who, { group, from: group.position.clone(), to: group.position.clone(), done: 1, seconds: 1, hop: 0, spot: null });
  }

  removeBoat(who) {
    this.view.removeMoving(this.boats.get(who).group);
    this.boats.delete(who);
  }

  // Sails a boat to `target`, near `spot`, in `seconds`.
  sail(who, target, spot, seconds) {
    let boat = this.boats.get(who);
    boat.spot = spot;
    let to = new THREE.Vector3(...target);
    if (boat.to.distanceTo(to) < 0.001) {
      return;
    }
    Object.assign(boat, { from: boat.group.position.clone(), to, done: 0, seconds: Math.max(seconds, 0.001) });
  }

  // Lets `n` fish jump from a spot into a boat.
  land(who, spot, n) {
    let boat = this.boats.get(who);
    if (!boat || calm) {
      return;
    }
    boat.hop = 1;
    let [x, z] = this.places[spot - 1];
    for (let i = 0; i < n; i++) {
      let group = makeFish();
      let angle = i * 2.4;
      group.visible = false;
      this.view.scene.add(group);
      this.fish.push({
        group,
        from: new THREE.Vector3(x + Math.sin(angle) * 0.6, -0.2, z + Math.cos(angle) * 0.6),
        boat,
        done: (-i * 0.1) / FISH_SECONDS,
      });
    }
  }

  // Marks the spot the player is at or heading to.
  mark(spot) {
    this.rings.forEach((ring, i) => {
      ring.material.opacity = spot === i + 1 ? 1 : 0.6;
      ring.scale.setScalar(spot === i + 1 ? 1.12 : 1);
    });
  }

  // Where a boat is on the canvas, in CSS pixels.
  boatAt(who) {
    return this.view.at(this.boats.get(who).group.position.clone().setY(0.4));
  }

  tick(seconds) {
    let time = this.view.time;
    let points = this.water.attributes.position;
    for (let i = 0; i < points.count; i++) {
      points.setY(i, wave(points.getX(i), points.getZ(i), time));
    }
    points.needsUpdate = true;
    let number = 0;
    for (let boat of this.boats.values()) {
      this.moveBoat(boat, seconds, time, number++);
    }
    this.fish = this.fish.filter((fish) => this.moveFish(fish, seconds));
  }

  moveBoat(boat, seconds, time, number) {
    let { group } = boat;
    let heading = null;
    if (boat.done < 1) {
      boat.done = Math.min(1, boat.done + seconds / boat.seconds);
      group.position.lerpVectors(boat.from, boat.to, ease(boat.done));
      if (boat.from.distanceTo(boat.to) > 1) {
        heading = Math.atan2(boat.to.x - boat.from.x, boat.to.z - boat.from.z);
      }
    }
    if (heading === null && boat.spot !== null) {
      // At a spot, boats point to its middle.
      let [x, z] = this.places[boat.spot - 1];
      heading = Math.atan2(x - group.position.x, z - group.position.z);
    }
    if (heading !== null) {
      group.rotation.y = turn(group.rotation.y, heading, seconds * 4);
    }
    group.position.y = wave(group.position.x, group.position.z, time) - 0.02;
    boat.hop = Math.max(0, boat.hop - seconds * 2.4);
    if (!calm) {
      group.rotation.z = Math.sin(time * 1.3 + number) * 0.035;
      group.fisher.position.y = 0.22 + Math.sin(boat.hop * Math.PI) * 0.3;
    }
  }

  moveFish(fish, seconds) {
    let { group, from, boat } = fish;
    fish.done += seconds / FISH_SECONDS;
    if (fish.done >= 1) {
      this.view.scene.remove(group);
      return false;
    }
    if (fish.done > 0) {
      let to = boat.group.position;
      group.visible = true;
      group.position.lerpVectors(from, to, fish.done);
      group.position.y += Math.sin(fish.done * Math.PI) * 1.5;
      group.rotation.set(-Math.cos(fish.done * Math.PI) * 1.1, Math.atan2(to.x - from.x, to.z - from.z), 0, "YXZ");
    }
    return true;
  }
}
