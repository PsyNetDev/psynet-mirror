// Helpers for 3D game pages, built on three.js: a view that fits its camera to
// the page, sunlight, figures, trees and landscape noise. Used by the demos
// microsociety_live, shared_canvas_live, stag_hunt_live, gibbs_within and
// gibbs_chords. Import it in a page module as "/static/packages/psynet/scripts/scene-3d.js".
import * as THREE from "../libraries/three/three.module.min.js";
export { THREE };

export const calm = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

export function clamp(x, low = 0, high = 1) {
  return Math.max(low, Math.min(high, x));
}

export function mix(a, b, t) {
  return a + (b - a) * t;
}

export function ease(t) {
  t = clamp(t);
  return t * t * (3 - 2 * t);
}

// How many of the first frames are timed, to see how fast the device is.
const FRAMES_MEASURED = 12;
// A drawing that takes longer than this many milliseconds, after the first,
// settles the matter at once.
const FAR_TOO_SLOW = 150;

function hash(x, z) {
  let s = Math.sin(x * 127.1 + z * 311.7) * 43758.5453;
  return s - Math.floor(s);
}

// Smooth noise between 0 and 1, the same on every page.
export function noise(x, z) {
  let i = Math.floor(x);
  let j = Math.floor(z);
  let u = ease(x - i);
  let v = ease(z - j);
  return mix(
    mix(hash(i, j), hash(i + 1, j), u),
    mix(hash(i, j + 1), hash(i + 1, j + 1), u),
    v
  );
}

// Turns an angle toward another the short way round.
export function turn(from, to, share) {
  let gap = to - from;
  return from + Math.atan2(Math.sin(gap), Math.cos(gap)) * Math.min(1, share);
}

// A scene drawn on `canvas`. In a browser without WebGL nothing is drawn, but
// the camera still works, so labels and buttons that a page places with `at`
// can still be used; `drawn` says which it is.
export class View {
  constructor(canvas, { fieldOfView = 34, toneMapping = true } = {}) {
    this.canvas = canvas;
    this.scene = new THREE.Scene();
    this.camera = new THREE.PerspectiveCamera(fieldOfView, 1, 0.1, 220);
    this.width = 1;
    this.height = 1;
    this.time = 0;
    // Called after each change of size, to fit the camera again.
    this.onResize = null;
    this.moving = new Set();
    this.movingShadows = true;
    this.pixelRatio = Math.min(window.devicePixelRatio, 2);
    this.frames = 0;
    this.took = [];
    // Milliseconds between drawings, and when the next one may be.
    this.minGap = 0;
    this.nextDraw = 0;
    this.renderer = null;
    try {
      this.renderer = new THREE.WebGLRenderer({ canvas, antialias: true });
      this.renderer.shadowMap.enabled = true;
      this.renderer.shadowMap.type = THREE.PCFSoftShadowMap;
      if (toneMapping) {
        this.renderer.toneMapping = THREE.ACESFilmicToneMapping;
      }
    } catch (error) {
      console.warn("This browser can't draw 3D graphics.", error);
    }
    this.drawn = this.renderer !== null;
  }

  resize() {
    this.width = this.canvas.clientWidth || 1;
    this.height = this.canvas.clientHeight || 1;
    this.renderer?.setPixelRatio(this.pixelRatio);
    this.renderer?.setSize(this.width, this.height, false);
    this.camera.aspect = this.width / this.height;
    this.camera.updateProjectionMatrix();
    this.onResize?.();
  }

  // Calls `tick` with the seconds since the last frame, and draws, until
  // `stop`.
  start(tick) {
    this.observer = new ResizeObserver(() => this.resize());
    this.observer.observe(this.canvas);
    this.resize();
    let last = performance.now();
    let run = (now) => {
      let seconds = clamp((now - last) / 1000, 0, 0.1);
      last = now;
      this.time += seconds;
      tick(seconds, now);
      this.draw(now);
      this.frame = requestAnimationFrame(run);
    };
    this.frame = requestAnimationFrame(run);
  }

  // Draws a frame. On a slow device, drawing gets simpler and rarer, so that
  // the page keeps responding.
  draw(now) {
    if (this.renderer === null || now < this.nextDraw) {
      return;
    }
    this.nextDraw = now + this.minGap;
    let before = performance.now();
    this.renderer.render(this.scene, this.camera);
    if (this.frames < FRAMES_MEASURED) {
      // Waits for the drawing, which may only be queued so far.
      let gl = this.renderer.getContext();
      gl.readPixels(0, 0, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, new Uint8Array(4));
      let took = performance.now() - before;
      this.frames += 1;
      // The first frames also prepare the scene.
      if (this.frames > FRAMES_MEASURED / 2) {
        this.took.push(took);
      }
      if (this.frames > 1 && took > FAR_TOO_SLOW) {
        this.frames = FRAMES_MEASURED;
        this.adaptQuality(took);
      } else if (this.frames === FRAMES_MEASURED) {
        this.adaptQuality(this.took.sort((a, b) => a - b)[this.took.length >> 1]);
      }
    }
  }

  // Adds an object that moves about, which has no shadow on a slow device.
  addMoving(object) {
    this.scene.add(object);
    this.moving.add(object);
    if (!this.movingShadows) {
      this.dropShadow(object);
    }
  }

  removeMoving(object) {
    this.scene.remove(object);
    this.moving.delete(object);
  }

  dropShadow(object) {
    object.traverse((part) => (part.castShadow = false));
  }

  adaptQuality(milliseconds) {
    if (milliseconds < 25) {
      return;
    }
    this.pixelRatio = 1;
    // Only what stands still keeps its shadow, which is worked out once more.
    this.movingShadows = false;
    this.moving.forEach((object) => this.dropShadow(object));
    this.renderer.shadowMap.autoUpdate = false;
    this.renderer.shadowMap.needsUpdate = true;
    if (milliseconds > 60) {
      this.pixelRatio = 0.6;
      this.minGap = 200;
    }
    this.resize();
  }

  // Frees the graphics memory. Call it when the page goes away.
  stop() {
    cancelAnimationFrame(this.frame);
    this.observer?.disconnect();
    this.scene.traverse((object) => {
      object.geometry?.dispose();
      for (let material of [object.material ?? []].flat()) {
        material.dispose();
      }
    });
    this.renderer?.dispose();
    this.renderer?.forceContextLoss();
    this.renderer = null;
  }

  // Where a point of the scene is on the canvas, in CSS pixels.
  at(point) {
    let p = point.clone().project(this.camera);
    return [((p.x + 1) / 2) * this.width, ((1 - p.y) / 2) * this.height];
  }

  // The point at height `y` under a position on the canvas, in CSS pixels.
  groundAt(x, z, y = 0) {
    let ray = new THREE.Raycaster();
    ray.setFromCamera(
      new THREE.Vector2((x / this.width) * 2 - 1, 1 - (z / this.height) * 2),
      this.camera
    );
    return ray.ray.intersectPlane(
      new THREE.Plane(new THREE.Vector3(0, 1, 0), -y),
      new THREE.Vector3()
    );
  }

  // The box for `fit` when this many CSS pixels at the top and at the bottom of
  // the canvas are covered.
  room(top, bottom, sides = 0.95) {
    return [-sides, sides, (2 * bottom) / this.height - 1, 1 - (2 * top) / this.height];
  }

  // Looks at `target` from `direction`, as near as keeps every point inside
  // the box [left, right, bottom, top], in screen units from -1 to 1.
  fit(points, target, direction, [left, right, bottom, top]) {
    let camera = this.camera;
    let away = direction.clone().normalize();
    for (let distance = 4; distance < 160; distance += 0.4) {
      camera.position.copy(target).addScaledVector(away, distance);
      camera.lookAt(target);
      camera.updateMatrixWorld();
      let shown = points.map((point) => point.clone().project(camera));
      let xs = shown.map((p) => p.x);
      let ys = shown.map((p) => p.y);
      let [x0, x1] = [Math.min(...xs), Math.max(...xs)];
      let [y0, y1] = [Math.min(...ys), Math.max(...ys)];
      if (x1 - x0 < right - left && y1 - y0 < top - bottom) {
        let half = distance * Math.tan((camera.fov * Math.PI) / 360);
        camera.position.add(
          new THREE.Vector3(
            ((x0 + x1 - left - right) / 2) * half * camera.aspect,
            ((y0 + y1 - bottom - top) / 2) * half,
            0
          ).applyQuaternion(camera.quaternion)
        );
        camera.updateMatrixWorld();
        return;
      }
    }
  }
}

// A vertical gradient for a scene's background, from [position, colour] pairs.
export function gradient(stops) {
  let canvas = document.createElement("canvas");
  canvas.width = 4;
  canvas.height = 512;
  let context = canvas.getContext("2d");
  let fill = context.createLinearGradient(0, 0, 0, 512);
  for (let stop of stops) {
    fill.addColorStop(...stop);
  }
  context.fillStyle = fill;
  context.fillRect(0, 0, 4, 512);
  let texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  return texture;
}

// Sky light, and a sun whose shadows cover `size` in each direction.
export function addSunlight(
  scene,
  size,
  { sky = "#cfe3ff", earth = "#b98d6a", sun = "#ffd6a0", soft = 1.5, hard = 3.4, from = [-11, 13, 5] } = {}
) {
  scene.add(new THREE.HemisphereLight(sky, earth, soft));
  let light = new THREE.DirectionalLight(sun, hard);
  light.position.set(...from).multiplyScalar(size / 12);
  light.castShadow = true;
  light.shadow.mapSize.set(2048, 2048);
  light.shadow.normalBias = 0.04;
  light.shadow.radius = 5;
  Object.assign(light.shadow.camera, { left: -size, right: size, top: size, bottom: -size, near: 1, far: size * 4 });
  scene.add(light);
}

export function material(color, options = {}) {
  return new THREE.MeshStandardMaterial({ color, roughness: 0.85, flatShading: true, ...options });
}

export function mesh(geometry, color, options = {}) {
  let object = new THREE.Mesh(geometry, typeof color === "string" ? material(color, options) : color);
  object.castShadow = object.receiveShadow = true;
  return object;
}

// Land whose height at (x, z) is `height(x, z)`, coloured by `color(y)`.
export function land(width, depth, segments, height, color) {
  let plane = new THREE.PlaneGeometry(width, depth, ...segments);
  plane.rotateX(-Math.PI / 2);
  let points = plane.attributes.position;
  for (let i = 0; i < points.count; i++) {
    points.setY(i, height(points.getX(i), points.getZ(i)));
  }
  let geometry = plane.toNonIndexed();
  plane.dispose();
  points = geometry.attributes.position;
  let colors = new Float32Array(points.count * 3);
  let shade = new THREE.Color();
  for (let i = 0; i < points.count; i += 3) {
    let y = (points.getY(i) + points.getY(i + 1) + points.getY(i + 2)) / 3;
    shade.set(color(y));
    shade.offsetHSL(0, 0, (noise(points.getX(i) * 3, points.getZ(i) * 3) - 0.5) * 0.05);
    for (let corner = 0; corner < 3; corner++) {
      shade.toArray(colors, (i + corner) * 3);
    }
  }
  geometry.setAttribute("color", new THREE.BufferAttribute(colors, 3));
  geometry.computeVertexNormals();
  return mesh(
    geometry,
    new THREE.MeshStandardMaterial({ vertexColors: true, roughness: 0.95, flatShading: true })
  );
}

// A round figure in the player's colour, looking along +z. Its `head` can be moved.
export function person(color) {
  let figure = new THREE.Group();
  let skin = new THREE.MeshStandardMaterial({ color, roughness: 0.42 });
  let dark = new THREE.MeshStandardMaterial({ color: "#1d1d1f", roughness: 0.3 });
  let outline = [[0, 0], [0.34, 0], [0.42, 0.07], [0.43, 0.22], [0.36, 0.46], [0.22, 0.64], [0, 0.7]];
  let curve = new THREE.SplineCurve(outline.map((point) => new THREE.Vector2(...point)));
  let body = new THREE.Mesh(new THREE.LatheGeometry(curve.getPoints(28), 36), skin);
  let head = new THREE.Mesh(new THREE.SphereGeometry(0.29, 32, 24), skin);
  head.position.y = 1;
  for (let side of [-1, 1]) {
    let eye = new THREE.Mesh(new THREE.SphereGeometry(0.042, 12, 10), dark);
    eye.position.set(side * 0.1, 0.04, 0.265);
    head.add(eye);
  }
  figure.add(body, head);
  figure.head = head;
  figure.traverse((object) => (object.castShadow = true));
  return figure;
}

// Round trees, from a list of [x, y, z, size, colour].
export function addTrees(scene, trees) {
  let blobs = [[0, 1.95, 0, 0.88], [0.48, 1.6, 0.2, 0.52], [-0.42, 1.7, -0.22, 0.56], [0.05, 2.5, 0.05, 0.5]];
  let trunks = new THREE.InstancedMesh(new THREE.CylinderGeometry(0.09, 0.16, 1.5, 7), material("#7b5642"), trees.length);
  let leaves = new THREE.InstancedMesh(new THREE.IcosahedronGeometry(1, 1), material("#fff"), trees.length * blobs.length);
  let matrix = new THREE.Matrix4();
  let rotation = new THREE.Quaternion();
  let up = new THREE.Vector3(0, 1, 0);
  let position = new THREE.Vector3();
  let scale = new THREE.Vector3();
  trees.forEach(([x, y, z, size, color], i) => {
    rotation.setFromAxisAngle(up, i * 1.7);
    trunks.setMatrixAt(i, matrix.compose(position.set(x, y + 0.75 * size, z), rotation, scale.setScalar(size)));
    blobs.forEach(([a, b, c, radius], j) => {
      position.set(a, b, c).multiplyScalar(size).applyQuaternion(rotation).add(scale.set(x, y, z));
      leaves.setMatrixAt(i * blobs.length + j, matrix.compose(position, rotation, scale.set(1, 0.94, 1).multiplyScalar(radius * size)));
      leaves.setColorAt(i * blobs.length + j, new THREE.Color(color));
    });
  });
  for (let object of [trunks, leaves]) {
    object.castShadow = object.receiveShadow = true;
    object.frustumCulled = false;
    scene.add(object);
  }
}

// A color for each of a live game's players: their pseudonym colors, as their
// stickers have, or `others` when two players share one or the page doesn't
// know them all.
export function playerColors(players, count, others) {
  let colors = Array.from({ length: count }, (_, player) => players[player]?.css_color);
  return colors.every(Boolean) && new Set(colors).size === count ? colors : others.slice(0, count);
}
