// Draws the creature in 3D from eight numbers between 0 and 1.
import { THREE, View, addSunlight, calm, clamp, mix } from "/static/packages/psynet/scripts/scene-3d.js";

const SIDES = [-1, 1];
const WHITE = "#ffffff";

function curve(points) {
  return new THREE.SplineCurve(points.map((point) => new THREE.Vector2(...point)));
}

const BODY = curve([[0, -1], [0.5, -0.93], [0.86, -0.62], [1, -0.18], [0.93, 0.24], [0.74, 0.62], [0.42, 0.9], [0, 1]]);
const HORN = curve([[0.24, 0], [0.22, 0.22], [0.14, 0.6], [0.045, 0.94], [0, 1]]);

// How wide the body's outline is at height `y`, from -1 to 1.
function outlineAt(y) {
  let low = 0;
  let high = 1;
  for (let i = 0; i < 16; i++) {
    let middle = (low + high) / 2;
    if (BODY.getPoint(middle).y < y) {
      low = middle;
    } else {
      high = middle;
    }
  }
  return BODY.getPoint(low).x;
}

function shiny(color, roughness) {
  return new THREE.MeshStandardMaterial({ color, roughness });
}

export class Creature {
  constructor(canvas) {
    this.card = canvas.closest("#main-body");
    this.view = new View(canvas, { fieldOfView: 30, toneMapping: false });
    let { scene } = this.view;
    if (this.view.drawn) {
      // The page shows through, in light and dark mode.
      this.view.renderer.setClearColor(0x000000, 0);
    }
    addSunlight(scene, 9, { sky: "#ffffff", earth: "#d9d9dc", sun: "#ffffff", soft: 2.2, hard: 2, from: [-7, 12, 8] });
    let floor = new THREE.Mesh(
      new THREE.PlaneGeometry(80, 60).rotateX(-Math.PI / 2),
      new THREE.ShadowMaterial({ opacity: 0.15 })
    );
    floor.receiveShadow = true;
    scene.add(floor);
    this.group = new THREE.Group();
    scene.add(this.group);
    this.build();
    this.view.onResize = () =>
      this.view.fit(
        [[-1.8, 0, 0], [1.8, 0, 0], [0, 4.6, 0]].map((point) => new THREE.Vector3(...point)),
        new THREE.Vector3(0, 2, 0),
        new THREE.Vector3(0, 0.16, 1),
        // Between the progress bar and the page's card
        this.view.room(80, window.innerHeight - this.card.getBoundingClientRect().top + 20)
      );
    this.blink = 2;
  }

  build() {
    this.skin = shiny(WHITE, 0.5);
    this.light = shiny(WHITE, 0.6);
    let dark = shiny("#1d1d1f", 0.25);
    let white = shiny(WHITE, 0.3);
    let bone = shiny("#fbf3e2", 0.45);
    let ball = new THREE.SphereGeometry(1, 48, 36);
    let half = new THREE.SphereGeometry(1, 32, 18, 0, 2 * Math.PI, 0, Math.PI / 2);
    let add = (geometry, material, parent = this.top) => {
      let object = new THREE.Mesh(geometry, material);
      object.castShadow = true;
      parent.add(object);
      return object;
    };
    this.top = new THREE.Group();
    this.group.add(this.top);
    this.body = add(new THREE.LatheGeometry(BODY.getPoints(48), 56), this.skin);
    this.belly = add(ball, this.light);
    this.belly.castShadow = false;
    this.legs = SIDES.map(() => add(new THREE.CapsuleGeometry(0.17, 1, 8, 18), this.skin, this.group));
    this.feet = SIDES.map(() => add(ball, this.skin, this.group));
    this.arms = SIDES.map(() => add(new THREE.CapsuleGeometry(0.115, 0.62, 8, 16), this.skin));
    this.horns = SIDES.map(() => add(new THREE.LatheGeometry(HORN.getPoints(20), 24), bone));
    this.ears = SIDES.map(() => add(ball, this.skin));
    this.eyes = SIDES.map(() => {
      let eye = new THREE.Group();
      this.top.add(eye);
      add(ball, white, eye);
      let pupil = add(ball, dark, eye);
      pupil.scale.set(0.56, 0.56, 0.3);
      pupil.position.z = 0.78;
      let spark = add(ball, new THREE.MeshBasicMaterial({ color: WHITE }), eye);
      spark.scale.setScalar(0.15);
      spark.position.set(0.2, 0.24, 1.04);
      eye.lid = add(half, this.skin, eye);
      eye.lid.scale.setScalar(1.07);
      eye.lid.rotation.order = "ZXY";
      pupil.castShadow = spark.castShadow = false;
      return eye;
    });
    this.mouth = add(new THREE.BufferGeometry(), dark);
    this.mouth.castShadow = false;
    let tooth = new THREE.ConeGeometry(0.07, 0.2, 14).rotateX(Math.PI);
    this.teeth = Array.from({ length: 6 }, () => add(tooth, white));
  }

  // Shapes the creature. The order of the numbers is DIMENSIONS in experiment.py.
  set([width, height, eyes, brow, horns, mouth, teeth, hue]) {
    let w = mix(0.68, 1.42, width);
    let h = mix(1.02, 1.3, height) * mix(1.06, 0.92, width);
    let d = w * 0.88;
    let leg = mix(0.12, 1.05, height);
    // The front of the body at (x, y), counted from its middle.
    let front = (x, y) => {
      let wide = outlineAt(clamp(y / h, -1, 1));
      return d * Math.sqrt(Math.max(0, wide * wide - (x / w) ** 2));
    };
    this.top.position.y = leg + h + 0.1;
    this.body.scale.set(w, h, d);
    this.skin.color.setHSL(hue * 0.92, 0.62, 0.6);
    this.light.color.setHSL(hue * 0.92, 0.7, 0.8);
    this.belly.scale.set(w * 0.66, h * 0.6, d * 0.5);
    this.belly.position.set(0, -h * 0.32, d * 0.55);
    let eyeSize = mix(0.13, 0.4, eyes);
    let hornSize = clamp((horns - 0.3) / 0.7);
    let earSize = clamp((0.42 - horns) / 0.3);
    SIDES.forEach((side, i) => {
      this.legs[i].scale.set(1, (leg + 0.5) / 1.34, 1);
      this.legs[i].position.set(side * w * 0.42, (leg + 0.5) / 2, 0);
      this.feet[i].scale.set(0.25, 0.13, 0.34);
      this.feet[i].position.set(side * w * 0.42, 0.13, 0.12);
      this.arms[i].position.set(side * w * 1.02, -h * 0.12, 0.1);
      this.arms[i].rotation.z = side * 0.5;
      let x = side * Math.max(eyeSize * 0.98, w * 0.3);
      let eye = this.eyes[i];
      eye.position.set(x, h * 0.36, front(x * 0.8, h * 0.36) - eyeSize * 0.28);
      eye.scale.setScalar(eyeSize);
      eye.rest = -0.38 + Math.abs(brow - 0.5) * 0.5;
      eye.lid.rotation.set(eye.rest, 0, -side * mix(-0.62, 0.62, brow));
      this.horns[i].visible = hornSize > 0.02;
      this.horns[i].position.set(side * w * 0.42, h * 0.76, 0);
      this.horns[i].scale.set(0.6 + hornSize * 0.5, 0.15 + hornSize * 1.15, 0.6 + hornSize * 0.5);
      this.horns[i].rotation.z = -side * mix(0.5, 0.28, hornSize);
      this.ears[i].visible = earSize > 0;
      this.ears[i].position.set(side * w * 0.55, h * 0.78, 0);
      this.ears[i].scale.set(0.27, 0.3, 0.13).multiplyScalar(Math.max(earSize, 0.01));
    });
    this.setMouth(w * 0.46, -h * 0.03 - eyeSize * 0.25, mix(-0.3, 0.34, mouth), teeth, front);
  }

  setMouth(width, y, smile, teeth, front) {
    let at = (u) => {
      let x = u * width;
      let height = y - smile * (1 - u * u) + smile * 0.5;
      return new THREE.Vector3(x, height, front(x, height) + 0.015);
    };
    this.mouth.geometry.dispose();
    this.mouth.geometry = new THREE.TubeGeometry(
      new THREE.CatmullRomCurve3([-1, -0.66, -0.33, 0, 0.33, 0.66, 1].map(at)), 28, 0.04, 10
    );
    let size = mix(0.2, 1.25, teeth);
    this.teeth.forEach((tooth, i) => {
      let place = at((i - 2.5) / 3);
      tooth.visible = teeth > 0.06;
      tooth.scale.setScalar(size);
      tooth.position.set(place.x, place.y - 0.1 * size, place.z + 0.01);
    });
  }

  // Lets it breathe, turn and blink.
  tick(seconds) {
    if (calm) {
      return;
    }
    let time = this.view.time;
    this.top.scale.set(1 + Math.sin(time * 2) * 0.008, 1 - Math.sin(time * 2) * 0.014, 1);
    this.group.rotation.y = Math.sin(time * 0.5) * 0.22;
    this.arms.forEach((arm, i) => {
      arm.rotation.z = SIDES[i] * (0.5 + Math.sin(time * 1.7 + i) * 0.07);
    });
    this.blink -= seconds;
    if (this.blink < 0) {
      this.blink = 2 + Math.random() * 3;
    }
    for (let eye of this.eyes) {
      eye.lid.rotation.x = this.blink < 0.14 ? 0.9 : eye.rest;
    }
  }
}
