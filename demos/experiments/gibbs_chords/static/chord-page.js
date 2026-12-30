// Runs the pages with the island. In a trial, the slider changes the chord and
// the figure walks along with it. On the last page, the land rises from
// everybody's answers, and a click on it sounds the chord there.
import { Chord } from "/static/chord.js";
import { Island } from "/static/island.js";

const SOUNDS_FOR = 1600;
const BETWEEN_WAVES = 0.4;
// The chords that many people know by name, as gaps in semitones.
const NAMES = [[[4, 3], "Major"], [[3, 4], "Minor"], [[5, 7], "Fourth and octave"], [[1, 1], "Cluster"]];

export function activate({ root, config, psynet }) {
  let { active_index: active, own } = config.chords;
  let { min_gap: low, max_gap: high } = config.chords;
  let canvas = root.querySelector("#chord-scene");
  let island = new Island(canvas, config.chords);
  let trial = active !== undefined;
  let gaps = trial ? [...config.chords.chord] : [...own[0]];
  let labels = [];
  let chord = null;
  let sounding = 0;
  let sinceWave = BETWEEN_WAVES;

  psynet.media.requireAudio();
  function sound() {
    chord ??= new Chord(psynet.media.audioContext);
    chord.set(gaps);
    chord.play(SOUNDS_FOR);
    sounding = SOUNDS_FOR / 1000;
  }

  // In a trial the figure's place shows only where the slider is.
  let input = root.querySelector("input.slider-range");
  function goal() {
    if (!trial) {
      return island.place(gaps);
    }
    let share = (input.value - input.min) / (input.max - input.min);
    return island.place([low + share * (high - low), (low + high) / 2]);
  }

  if (trial) {
    psynet.page.control.slider.onSliderEvent = () => {
      gaps[active] = parseFloat(input.getAttribute("output-value") ?? input.value);
      sound();
    };
  } else {
    own.forEach((answer) => island.addFlag(answer));
    labels = NAMES.map(([at, name]) => {
      let label = document.createElement("span");
      label.className = "chord-name";
      label.textContent = name;
      label.setAttribute("aria-hidden", "true");
      canvas.after(label);
      return { label, at };
    });
    psynet.addPageEventListener(canvas, "click", (event) => {
      let box = canvas.getBoundingClientRect();
      gaps = island.chordAt(event.clientX - box.left, event.clientY - box.top) ?? gaps;
      sound();
    });
  }

  island.me.position.copy(goal());
  island.view.start((seconds) => {
    island.tick(seconds, goal());
    sounding -= seconds;
    sinceWave += seconds;
    if (sounding > 0 && sinceWave > BETWEEN_WAVES) {
      island.addWave();
      sinceWave = 0;
    }
    for (let { label, at } of labels) {
      let [x, y] = island.view.at(island.place(at));
      label.style.transform = `translate(${x}px, ${y}px) translate(-50%, -190%)`;
    }
  });
  return () => {
    island.view.stop();
    chord?.stop();
  };
}
