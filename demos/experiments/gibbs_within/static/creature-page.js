// Runs the page's creature: with a slider, the slider changes one of its
// eight numbers; without one, the page replays how the creature came about.
import { Creature } from "/static/creature.js";
import { calm, clamp, ease, mix } from "/static/packages/psynet/scripts/scene-3d.js";

const SECONDS_PER_STEP = 0.8;

export function activate({ root, config, psynet }) {
  let { vectors, active_index: active } = config.creature;
  let canvas = root.querySelector("#creature");
  let creature = new Creature(canvas);
  let time = 0;

  function replay(seconds) {
    // Holds still at the start and, for longer, at the end.
    let last = vectors.length - 1;
    time += seconds / SECONDS_PER_STEP;
    if (time > last + 5) {
      time = -1;
    }
    let at = clamp(time, 0, last);
    let from = Math.floor(at);
    let to = Math.min(from + 1, last);
    let share = ease((at - from) * 1.6);
    creature.set(vectors[from].map((value, i) => mix(value, vectors[to][i], share)));
  }

  if (active === null) {
    creature.set(vectors[vectors.length - 1]);
  } else {
    let slider = psynet.page.control.slider;
    let vector = [...vectors[0]];
    let input = root.querySelector("input.slider-range");
    let update = () => {
      vector[active] = parseFloat(input.getAttribute("output-value") ?? input.value);
      creature.set(vector);
    };
    slider.onSliderEvent = update;
    creature.set(vector);
  }
  creature.view.start((seconds) => {
    if (active === null && !calm) {
      replay(seconds);
    }
    creature.tick(seconds);
  });
  return () => creature.view.stop();
}
