// Draws rhythms as rings, the first inside and the last outside, and plays them.
// A full turn is one cycle of the rhythm, and it starts at the top.
const SIZE = 340;
const INNER = 42;
const OUTER = 158;
const CYCLES_PLAYED = 3;
const LATEST = "#e0362c";

function draw(name, attributes, parent) {
  let element = document.createElementNS("http://www.w3.org/2000/svg", name);
  for (let [key, value] of Object.entries(attributes)) {
    element.setAttribute(key, value);
  }
  parent.append(element);
  return element;
}

// Where a moment of the cycle, from 0 to 1, is on a ring.
function point(radius, moment) {
  let angle = moment * 2 * Math.PI;
  return [SIZE / 2 + radius * Math.sin(angle), SIZE / 2 - radius * Math.cos(angle)];
}

// The beats' moments in the cycle, from 0 to 1.
function beats(rhythm) {
  let cycle = rhythm.reduce((a, b) => a + b);
  let at = 0;
  return rhythm.map((gap) => {
    let beat = at / cycle;
    at += gap;
    return beat;
  });
}

export function activate({ root, config, psynet }) {
  let { rhythms } = config;
  let radius = (ring) => INNER + (ring / (rhythms.length - 1)) * (OUTER - INNER);
  let svg = draw(
    "svg",
    { viewBox: `0 0 ${SIZE} ${SIZE}`, role: "img", "aria-label": `${rhythms.length} rhythms as rings` },
    root.querySelector("#rings")
  );
  let rings = rhythms.map((rhythm, ring) => {
    let last = ring === rhythms.length - 1;
    let color = last ? LATEST : "currentColor";
    let group = draw("g", { opacity: last ? 1 : 0.25 + (0.45 * ring) / rhythms.length }, svg);
    draw("circle", { cx: SIZE / 2, cy: SIZE / 2, r: radius(ring), fill: "none", stroke: color, "stroke-width": 3 }, group);
    return beats(rhythm).map((beat) => {
      let [cx, cy] = point(radius(ring), beat);
      return draw("circle", { cx, cy, r: 8, fill: color, class: "ring-beat" }, group);
    });
  });
  // Lines from each beat to the same beat of the next rhythm show the drift.
  let moments = rhythms.map(beats);
  for (let beat of moments[0].keys()) {
    let path = moments.map((of, ring) => point(radius(ring), of[beat]).join(" ")).join("L");
    svg.prepend(draw("path", { d: `M${path}`, class: "ring-drift" }, svg));
  }

  psynet.media.requireAudio();
  let timers = [];
  let sounds = [];
  function stop() {
    timers.forEach(clearTimeout);
    sounds.forEach((sound) => sound.stop());
    timers = [];
    sounds = [];
  }

  function click(context, time) {
    let sound = context.createOscillator();
    let level = context.createGain();
    sound.frequency.value = 900;
    level.gain.setValueAtTime(0.4, time);
    level.gain.exponentialRampToValueAtTime(0.001, time + 0.09);
    sound.connect(level).connect(context.destination);
    sound.start(time);
    sound.stop(time + 0.1);
    sounds.push(sound);
  }

  function play(ring) {
    stop();
    let context = psynet.media.audioContext;
    let cycle = rhythms[ring].reduce((a, b) => a + b) / 1000;
    for (let turn = 0; turn < CYCLES_PLAYED; turn++) {
      moments[ring].forEach((moment, beat) => {
        let wait = 0.1 + (turn + moment) * cycle;
        click(context, context.currentTime + wait);
        timers.push(
          setTimeout(() => {
            rings[ring][beat].animate(
              [{ r: "15px" }, { r: "8px" }], { duration: 260, easing: "ease-out" }
            );
          }, wait * 1000)
        );
      });
    }
  }
  root.querySelectorAll("[data-ring]").forEach((button) =>
    psynet.addPageEventListener(button, "click", () => play(Number(button.dataset.ring)))
  );
  return stop;
}
