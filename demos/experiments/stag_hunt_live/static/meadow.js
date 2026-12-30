// Draws the meadow in 3D. hunt.js says who is on which square.
import {
  THREE, View, addSunlight, addTrees, calm, ease, gradient, land, material, mesh,
  noise, person, playerColors, turn,
} from "/static/packages/psynet/scripts/scene-3d.js";

const SQUARE = 1.5;
const POP_SECONDS = 0.6;

function limb(width, height, depth, color, [x, y, z]) {
  let part = mesh(new THREE.CapsuleGeometry(width / 2, height, 4, 10), color, { flatShading: false });
  part.scale.z = depth / width;
  part.position.set(x, y, z);
  return part;
}

function ball(radius, color, [x, y, z], [a, b, c] = [1, 1, 1]) {
  let part = mesh(new THREE.SphereGeometry(radius, 24, 18), color, { flatShading: false });
  part.position.set(x, y, z);
  part.scale.set(a, b, c);
  return part;
}

// Both animals look along +z.
function makeRabbit() {
  let group = new THREE.Group();
  let fur = "#f4efe8";
  group.add(
    ball(0.3, fur, [0, 0.3, -0.05], [0.9, 0.95, 1.2]),
    ball(0.2, fur, [0, 0.6, 0.24]),
    ball(0.1, "#ffffff", [0, 0.34, -0.42])
  );
  for (let side of [-1, 1]) {
    let ear = limb(0.1, 0.3, 0.06, fur, [side * 0.09, 0.93, 0.18]);
    ear.rotation.set(-0.25, 0, side * -0.15);
    group.add(ear, ball(0.03, "#1d1d1f", [side * 0.12, 0.64, 0.4]));
  }
  return group;
}

function makeStag() {
  let group = new THREE.Group();
  let coat = "#a8693c";
  let horn = "#ecdcb8";
  let neck = limb(0.3, 0.45, 0.3, coat, [0, 1.35, 0.55]);
  neck.rotation.x = 0.5;
  group.add(
    limb(0.62, 0.7, 0.62, coat, [0, 0.95, 0]),
    neck,
    ball(0.2, coat, [0, 1.72, 0.8], [0.9, 0.95, 1.35]),
    ball(0.07, "#1d1d1f", [0, 1.7, 1.07]),
    ball(0.1, "#ffffff", [0, 1.08, -0.66])
  );
  group.children[0].rotation.x = Math.PI / 2;
  for (let side of [-1, 1]) {
    for (let z of [-0.38, 0.38]) {
      group.add(limb(0.13, 0.6, 0.13, "#8a5430", [side * 0.2, 0.38, z]));
    }
    group.add(ball(0.035, "#1d1d1f", [side * 0.15, 1.78, 0.94]));
    let antler = new THREE.Group();
    for (let [length, x, y, tilt] of [[0.7, 0.16, 0.3, 0.5], [0.3, 0.36, 0.4, 1.2], [0.28, 0.24, 0.62, -0.2]]) {
      let branch = limb(0.07, length, 0.07, horn, [side * x, y, 0]);
      branch.rotation.z = -side * tilt;
      antler.add(branch);
    }
    antler.position.set(side * 0.05, 1.85, 0.72);
    group.add(antler);
  }
  return group;
}

export class Meadow {
  constructor(canvas, { size, colors, seconds_per_step: stepSeconds }) {
    this.size = size;
    this.colors = colors;
    this.stepSeconds = stepSeconds;
    this.view = new View(canvas, { fieldOfView: 30 });
    this.figures = new Map();
    this.pops = [];
    this.build();
    let edge = (size / 2) * SQUARE - 0.1;
    this.view.onResize = () =>
      this.view.fit(
        [[-edge, 0, edge], [edge, 0, edge], [-edge, 1.5, -edge], [edge, 1.5, -edge]].map((p) => new THREE.Vector3(...p)),
        new THREE.Vector3(),
        new THREE.Vector3(0, this.view.width > this.view.height ? 0.85 : 1.25, 1),
        this.view.room(125, 80)
      );
  }

  build() {
    let { scene } = this.view;
    scene.background = gradient([[0, "#bfe0ee"], [1, "#a9cf86"]]);
    addSunlight(scene, 16, { sky: "#eaf4ff", earth: "#a8b878", sun: "#ffe9c4", soft: 1.5, hard: 2.6, from: [-9, 13, 5] });
    let edge = (this.size / 2) * SQUARE;
    let outside = (x, z) => Math.max(Math.abs(x), Math.abs(z)) - edge;
    scene.add(
      land(
        130, 90, [150, 104],
        (x, z) => {
          let away = outside(x, z) - 0.8;
          return away < 0 ? -0.05 : -0.05 + Math.min(1.6, away * 0.35) * (z > 0 ? 0 : noise(x * 0.3, z * 0.3) + 0.3);
        },
        (y) => (y < 0.2 ? "#86b955" : "#6fa34c")
      )
    );
    // Squares in two greens, to count steps by.
    for (let shade of [0, 1]) {
      let count = Math.ceil((this.size * this.size) / 2);
      let tiles = new THREE.InstancedMesh(
        new THREE.PlaneGeometry(SQUARE, SQUARE).rotateX(-Math.PI / 2),
        material(["#a3d06c", "#8fc25a"][shade], { flatShading: false }),
        count
      );
      let n = 0;
      for (let x = 0; x < this.size; x++) {
        for (let y = 0; y < this.size; y++) {
          if ((x + y) % 2 === shade) {
            tiles.setMatrixAt(n++, new THREE.Matrix4().setPosition(this.place([x, y])));
          }
        }
      }
      tiles.count = n;
      tiles.receiveShadow = true;
      tiles.frustumCulled = false;
      scene.add(tiles);
    }
    let greens = ["#5a9c50", "#7cb35d", "#e2a94c", "#4b8a55"];
    let trees = [];
    for (let i = 0; i < 1200 && trees.length < 120; i++) {
      let x = (noise(i * 3.7, 1.3) - 0.5) * 90;
      let z = (noise(i * 5.1, 9.7) - 0.5) * 44;
      let away = outside(x, z);
      // None in front, where they would hide the meadow.
      if (away > 1.3 && z < edge - 1 && !trees.some((tree) => Math.hypot(tree[0] - x, tree[2] - z) < 1.8)) {
        trees.push([x, 0, z, 0.9 + noise(i, 4) * 0.6, greens[i % greens.length]]);
      }
    }
    addTrees(scene, trees);
    this.target = new THREE.Mesh(
      new THREE.RingGeometry(0.42, 0.55, 40).rotateX(-Math.PI / 2),
      new THREE.MeshBasicMaterial({ color: "#ffffff" })
    );
    this.target.visible = false;
    scene.add(this.target);
  }

  // The middle of a square.
  place([x, y]) {
    let middle = (this.size - 1) / 2;
    return new THREE.Vector3((x - middle) * SQUARE, 0, (y - middle) * SQUARE);
  }

  // The square under a place on the canvas in CSS pixels, or null.
  squareAt(x, y) {
    let point = this.view.groundAt(x, y);
    if (point === null) {
      return null;
    }
    let square = [point.x, point.z].map((at) => Math.round(at / SQUARE + (this.size - 1) / 2));
    return square.every((at) => at >= 0 && at < this.size) ? square : null;
  }

  // Takes the hunters' colors once the page knows how many there are.
  useColors(players, count) {
    this.playerColors ??= playerColors(players, count, this.colors);
  }

  // Shows a view of the game: everyone walks to their squares.
  show(view, you, caught) {
    view.hunters.forEach((square, number) => this.send(`hunter${number}`, square, () => this.makeHunter(number)));
    let latest = caught ? view.latest : null;
    this.send("stag", view.stag, makeStag, latest?.animal === "stag");
    view.rabbits.forEach((square, number) => {
      let figure = this.figures.get(`rabbit${number}`);
      // A rabbit that was caught comes back far away.
      let jumped = figure && figure.to.distanceTo(this.place(square)) > SQUARE * 1.1;
      this.send(`rabbit${number}`, square, makeRabbit, jumped);
    });
    let [x, y] = view.hunters[you];
    this.target.visible = view.target[0] !== x || view.target[1] !== y;
    this.target.position.copy(this.place(view.target)).setY(0.02);
  }

  makeHunter(number) {
    let figure = person(this.playerColors[number]);
    figure.scale.setScalar(1.35);
    return figure;
  }

  send(name, square, make, caught = false) {
    let to = this.place(square);
    let figure = this.figures.get(name);
    if (figure !== undefined && caught) {
      this.pops.push({ group: figure.group, done: 0 });
      this.figures.delete(name);
      figure = undefined;
    }
    if (figure === undefined) {
      let group = make();
      group.position.copy(to);
      this.view.addMoving(group);
      this.figures.set(name, { group, from: to, to, done: 1, size: group.scale.x, grown: caught && !calm ? 0 : 1 });
      return;
    }
    if (!figure.to.equals(to)) {
      Object.assign(figure, { from: figure.group.position.clone().setY(0), to, done: 0 });
    }
  }

  tick(seconds) {
    for (let figure of this.figures.values()) {
      let { group, from, to } = figure;
      figure.grown = Math.min(1, figure.grown + seconds * 2.5);
      group.scale.setScalar(figure.size * Math.max(0.01, ease(figure.grown)));
      if (figure.done < 1) {
        figure.done = Math.min(1, figure.done + seconds / (this.stepSeconds * 1.15));
        group.position.lerpVectors(from, to, figure.done);
        group.position.y = calm ? 0 : Math.sin(figure.done * Math.PI) * 0.22;
        group.rotation.y = turn(group.rotation.y, Math.atan2(to.x - from.x, to.z - from.z), seconds * 14);
      }
    }
    // A caught animal rises, turns and shrinks.
    this.pops = this.pops.filter((pop) => {
      pop.done += seconds / (calm ? 0.01 : POP_SECONDS);
      if (pop.done >= 1) {
        this.view.removeMoving(pop.group);
        return false;
      }
      pop.group.position.y = ease(pop.done) * 2.2;
      pop.group.rotation.y += seconds * 12;
      pop.group.scale.setScalar(1 - pop.done * pop.done);
      return true;
    });
  }
}
