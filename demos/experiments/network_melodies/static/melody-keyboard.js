const NOTE_SECONDS = 0.45;

let audio = null;

function frequency(midi) {
  return 440 * Math.pow(2, (midi - 69) / 12);
}

function playNote(midi, when = 0) {
  audio = audio || new AudioContext();
  const start = audio.currentTime + when;
  const oscillator = audio.createOscillator();
  const gain = audio.createGain();
  oscillator.type = "triangle";
  oscillator.frequency.value = frequency(midi);
  gain.gain.setValueAtTime(0, start);
  gain.gain.linearRampToValueAtTime(0.3, start + 0.02);
  gain.gain.exponentialRampToValueAtTime(0.001, start + NOTE_SECONDS * 0.95);
  oscillator.connect(gain).connect(audio.destination);
  oscillator.start(start);
  oscillator.stop(start + NOTE_SECONDS);
}

function playMelody(melody, onNote) {
  melody.forEach((midi, i) => {
    playNote(midi, i * NOTE_SECONDS);
    setTimeout(() => onNote(i), i * NOTE_SECONDS * 1000);
  });
  setTimeout(() => onNote(null), melody.length * NOTE_SECONDS * 1000);
}

function button(label, className) {
  const element = document.createElement("button");
  element.type = "button";
  element.className = className;
  element.innerHTML = label;
  return element;
}

// Each melody can only be chosen once it has been heard.
function activateChoice(container, psynet) {
  const config = JSON.parse(container.dataset.config);
  let chosen = null;
  const rows = config.sources.map((source) => {
    const row = document.createElement("div");
    row.className = "source";
    const label = document.createElement("span");
    label.className = "label";
    label.textContent = source.label;
    const play = button("&#9654; Play", "btn btn-outline-primary btn-sm play");
    const choose = button("Choose", "btn btn-outline-success btn-sm choose");
    choose.disabled = true;
    play.addEventListener("click", () => {
      // One melody at a time, so that each is heard on its own.
      const plays = container.querySelectorAll(".play");
      plays.forEach((other) => (other.disabled = true));
      playMelody(source.melody, (note) => {
        if (note === null) {
          plays.forEach((other) => (other.disabled = false));
          choose.disabled = false;
        }
      });
    });
    choose.addEventListener("click", () => {
      chosen = source.vertex;
      rows.forEach((r) => r.classList.toggle("chosen", r === row));
    });
    row.append(label, play, choose);
    container.querySelector(".sources").appendChild(row);
    return row;
  });
  psynet.setStageResponseHandler(() => {
    psynet.response.staged.rawAnswer = chosen;
  });
}

function activateKeyboard(container, psynet) {
  const config = JSON.parse(container.dataset.config);
  const melody = [];
  const slots = container.querySelector(".slots");
  const keys = container.querySelector(".keys");

  function render() {
    slots.replaceChildren(
      ...Array.from({ length: config.length }, (_, i) => {
        const slot = document.createElement("div");
        const midi = melody[i];
        slot.className = "slot" + (midi === undefined ? "" : " filled");
        slot.textContent =
          midi === undefined ? "" : config.noteNames[config.scale.indexOf(midi)];
        return slot;
      }),
    );
    keys.querySelectorAll(".key").forEach((key) => {
      key.disabled = melody.length >= config.length;
    });
  }

  config.scale.forEach((midi, i) => {
    const key = button(config.noteNames[i], "key");
    key.addEventListener("click", () => {
      if (melody.length >= config.length) return;
      playNote(midi);
      melody.push(midi);
      render();
    });
    keys.appendChild(key);
  });

  container.querySelector(".undo").addEventListener("click", () => {
    melody.pop();
    render();
  });
  container.querySelector(".clear").addEventListener("click", () => {
    melody.length = 0;
    render();
  });
  container.querySelector(".play-own").addEventListener("click", () => {
    playMelody(melody, (note) => {
      slots.querySelectorAll(".slot").forEach((slot, i) => {
        slot.classList.toggle("pressed", i === note);
      });
    });
  });

  psynet.setStageResponseHandler(() => {
    psynet.response.staged.rawAnswer = [...melody];
  });
  render();
}

export async function activate({ root, psynet }) {
  const choice = root.querySelector(".melody-choice");
  if (choice) activateChoice(choice, psynet);
  const keyboard = root.querySelector(".melody-keyboard");
  if (keyboard) activateKeyboard(keyboard, psynet);
  // In-place navigation keeps the module alive. Stop scheduled notes before recall.
  return () => {
    const context = audio;
    audio = null;
    return context?.close();
  };
}
