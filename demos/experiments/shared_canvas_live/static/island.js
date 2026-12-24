// Draws the game in 3D: an island where the players' figures collect coins.
// shared-canvas.js works out where everything is, in the game's pixels.
import {
  THREE, View, addSunlight, addTrees, calm, ease, gradient, land, mesh,
  noise, person, playerColors, turn,
} from "/static/packages/psynet/scripts/scene-3d.js";

// How wide the part of the island is where players can go.
const WIDTH = 14;
const POP_SECONDS = 0.45;

export class Island {
  constructor(canvas, rules) {
    this.rules = rules;
    this.view = new View(canvas, { fieldOfView: 30 });
    this.players = [];
    this.coins = new Map();
    this.pops = [];
    this.build();
    let edge = WIDTH / 2 + 0.5;
    this.view.onResize = () =>
      this.view.fit(
        [[-edge, edge], [edge, edge], [-edge, -edge], [edge, -edge]].map(([x, z]) => new THREE.Vector3(x, 0, z)),
        new THREE.Vector3(),
        new THREE.Vector3(0, 1.35, 1),
        this.view.room(145, 80)
      );
  }

  build() {
    let { scene } = this.view;
    scene.background = gradient([[0, "#8fd3e8"], [1, "#5cbcd6"]]);
    addSunlight(scene, 16, { sky: "#e8f4ff", earth: "#c9b48a", sun: "#fff0d6", soft: 1.5, hard: 2.6, from: [-9, 14, 4] });
    let half = WIDTH / 2;
    // How far a point is outside the part where players can go, which goes on further at the back.
    let outside = (x, z) =>
      Math.hypot(Math.max(0, Math.abs(x) - half), Math.max(0, z < 0 ? -z - half - 2.5 : z - half));
    let height = (x, z) => {
      let away = outside(x, z) - noise(x * 0.5 + 3, z * 0.5) * 0.7;
      return away < 0.15 ? 0 : -Math.min(2, (away - 0.15) * 0.75);
    };
    scene.add(land(34, 34, [220, 220], height, (y) => (y > -0.08 ? "#86b955" : "#eed194")));
    let sea = new THREE.Mesh(
      new THREE.PlaneGeometry(160, 160).rotateX(-Math.PI / 2),
      new THREE.MeshStandardMaterial({ color: "#48b4d4", roughness: 0.35 })
    );
    sea.position.y = -0.55;
    sea.receiveShadow = true;
    scene.add(sea);
    let greens = ["#4f9d4f", "#6bb35a", "#3f8f5b"];
    addTrees(
      scene,
      [-6.6, -4.9, -3.4, -1.2, 0.8, 2.4, 4.3, 6.4].map((x, i) => [
        x, 0, -half - 1.4 - noise(i * 2.3, 5) * 1.2, 0.7 + noise(i * 1.9, 2) * 0.35, greens[i % 3],
      ])
    );
    this.addFlowers(half);
    this.ring = new THREE.Mesh(
      new THREE.RingGeometry(0.66, 0.8, 40).rotateX(-Math.PI / 2),
      new THREE.MeshBasicMaterial({ color: "#ffffff" })
    );
    // Under the player's own figure.
    this.ring.visible = false;
    scene.add(this.ring);
  }

  // Small flowers in the grass, too low to be taken for coins.
  addFlowers(half) {
    let count = 90;
    let petals = new THREE.InstancedMesh(
      new THREE.CylinderGeometry(0.075, 0.05, 0.04, 7),
      new THREE.MeshStandardMaterial({ color: "#ffffff", roughness: 0.9 }),
      count
    );
    let place = new THREE.Matrix4();
    let colors = ["#ffffff", "#f7d9e6", "#dfe6fb"];
    for (let i = 0; i < count; i++) {
      let [x, z] = [noise(i * 1.37, 7.1), noise(i * 2.11, 3.3)].map((at) => ((at * 2.6) % 1 - 0.5) * 2 * half);
      petals.setMatrixAt(i, place.makeScale(...Array(3).fill(0.7 + noise(i, 1) * 0.6)).setPosition(x, 0.03, z));
      petals.setColorAt(i, new THREE.Color(colors[i % 3]));
    }
    petals.receiveShadow = true;
    this.view.scene.add(petals);
  }

  scale(pixels) {
    return (pixels / this.rules.size - 0.5) * WIDTH;
  }

  // The game position, in its pixels, under a place on the canvas in CSS pixels.
  positionAt(x, y) {
    let point = this.view.groundAt(x, y);
    return point && [point.x, point.z].map((at) => (at / WIDTH + 0.5) * this.rules.size);
  }

  // Shows the players and coins at their places. `seconds` is the time since the last call.
  show(players, you, coins, seconds) {
    players.forEach((player, number) => this.showPlayer(player, number, seconds));
    let { x, z } = this.players[you].position;
    this.ring.position.set(x, 0.02, z);
    this.ring.visible = true;
    let left = new Set();
    for (let { x, y } of coins) {
      let key = `${x},${y}`;
      left.add(key);
      if (!this.coins.has(key)) {
        this.addCoin(key, this.scale(x), this.scale(y));
      }
    }
    for (let [key, coin] of this.coins) {
      if (!left.has(key)) {
        this.coins.delete(key);
        this.pops.push({ coin, done: 0 });
      }
    }
    this.moveCoins(seconds);
  }

  // Takes the players' colors once the page knows how many there are.
  useColors(players, count) {
    this.colors ??= playerColors(players, count, this.rules.colors);
  }

  showPlayer({ x, y }, number, seconds) {
    let figure = this.players[number];
    let place = new THREE.Vector3(this.scale(x), 0, this.scale(y));
    if (figure === undefined) {
      figure = this.players[number] = person(this.colors[number]);
      figure.scale.setScalar(1.3);
      figure.position.copy(place);
      figure.steps = 0;
      this.view.addMoving(figure);
    }
    let dx = place.x - figure.position.x;
    let dz = place.z - figure.position.z;
    let distance = Math.hypot(dx, dz);
    if (distance > 0.004) {
      figure.rotation.y = turn(figure.rotation.y, Math.atan2(dx, dz), seconds * 12);
      figure.steps += distance * 3.2;
    } else {
      // Finish the step.
      figure.steps = Math.min(Math.ceil(figure.steps), figure.steps + seconds * 4);
    }
    let step = calm ? 0 : Math.abs(Math.sin(figure.steps * Math.PI));
    figure.position.set(place.x, step * 0.16, place.z);
    figure.rotation.z = calm ? 0 : Math.sin(figure.steps * Math.PI) * 0.09;
  }

  addCoin(key, x, z) {
    let coin = new THREE.Group();
    let gold = new THREE.MeshStandardMaterial({ color: "#ffae00", roughness: 0.45 });
    let light = new THREE.MeshStandardMaterial({ color: "#ffd23f", roughness: 0.45 });
    coin.add(
      mesh(new THREE.CylinderGeometry(0.42, 0.42, 0.13, 36).rotateX(Math.PI / 2), gold),
      mesh(new THREE.CylinderGeometry(0.27, 0.27, 0.16, 28).rotateX(Math.PI / 2), light)
    );
    // Leaning back a little, toward the camera.
    coin.rotation.x = -0.5;
    coin.position.set(x, 0.5, z);
    coin.phase = x + z;
    this.view.addMoving(coin);
    this.coins.set(key, coin);
  }

  moveCoins(seconds) {
    let time = calm ? 0 : this.view.time;
    for (let coin of this.coins.values()) {
      coin.rotation.y = Math.sin(time * 2 + coin.phase) * 0.5;
      coin.position.y = 0.5 + Math.sin(time * 2.5 + coin.phase) * 0.06;
    }
    // A collected coin jumps up, spins and shrinks.
    this.pops = this.pops.filter((pop) => {
      pop.done += seconds / (calm ? 0.01 : POP_SECONDS);
      if (pop.done >= 1) {
        this.view.removeMoving(pop.coin);
        return false;
      }
      pop.coin.position.y = 0.5 + ease(pop.done) * 1.4;
      pop.coin.rotation.y += seconds * 18;
      pop.coin.scale.setScalar(1 - pop.done * pop.done);
      return true;
    });
  }
}
