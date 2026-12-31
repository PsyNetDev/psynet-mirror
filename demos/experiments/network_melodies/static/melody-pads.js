const NOTE_SECONDS = 0.45;

let audio = null;

function playPitch(midi, when = 0) {
  audio = audio || new AudioContext();
  const start = audio.currentTime + when;
  const oscillator = audio.createOscillator();
  const gain = audio.createGain();
  oscillator.type = "triangle";
  oscillator.frequency.value = 440 * Math.pow(2, (midi - 69) / 12);
  gain.gain.setValueAtTime(0, start);
  gain.gain.linearRampToValueAtTime(0.3, start + 0.02);
  gain.gain.exponentialRampToValueAtTime(0.001, start + NOTE_SECONDS * 0.95);
  oscillator.connect(gain).connect(audio.destination);
  oscillator.start(start);
  oscillator.stop(start + NOTE_SECONDS);
}

// Calls onNote with each note's position as it starts, then with null at the end.
function playPitches(pitches, onNote) {
  pitches.forEach((midi, i) => {
    playPitch(midi, i * NOTE_SECONDS);
    setTimeout(() => onNote(i), i * NOTE_SECONDS * 1000);
  });
  setTimeout(() => onNote(null), pitches.length * NOTE_SECONDS * 1000);
}

function activateChoice(container, psynet) {
  const { melodies } = JSON.parse(container.dataset.config);
  melodies.forEach(({ vertex, pitches }, i) => {
    // The row is a label, so tapping anywhere on it chooses the melody.
    const row = document.createElement("label");
    row.className = "source";
    row.innerHTML = `<input type="radio" name="melody" value="${vertex}" disabled>
      <span>Melody ${i + 1}</span>
      <button type="button" class="btn btn-outline-primary play"
        aria-label="Play melody ${i + 1}">&#9654; Play</button>`;
    container.appendChild(row);
    const play = row.querySelector(".play");
    play.addEventListener("click", () => {
      // One melody at a time, so that each is heard on its own.
      const plays = container.querySelectorAll(".play");
      plays.forEach((other) => (other.disabled = true));
      row.classList.add("playing");
      play.textContent = "Playing…";
      playPitches(pitches, (note) => {
        if (note !== null) return;
        plays.forEach((other) => (other.disabled = false));
        row.classList.remove("playing");
        play.innerHTML = "&#9654; Play";
        // A melody can only be chosen once it has been heard.
        row.querySelector("input").disabled = false;
      });
    });
  });
  psynet.setStageResponseHandler(() => {
    const chosen = container.querySelector("input:checked");
    psynet.response.staged.rawAnswer = chosen && Number(chosen.value);
  });
}

function activatePads(container, psynet) {
  const { pitches, length } = JSON.parse(container.dataset.config);
  const melody = [];
  const slots = container.querySelector(".slots");
  const playOwn = container.querySelector(".play-own");
  slots.innerHTML = '<div class="slot"></div>'.repeat(length);

  const pads = pitches.map((midi, i) => {
    const pad = document.createElement("button");
    const end = { 0: ", lowest", [pitches.length - 1]: ", highest" }[i] || "";
    pad.type = "button";
    pad.className = "pad";
    pad.style.setProperty("--step", i);
    pad.setAttribute("aria-label", `Pad ${i + 1}${end}`);
    pad.addEventListener("click", () => {
      playPitch(midi);
      pad.classList.add("lit");
      setTimeout(() => pad.classList.remove("lit"), 250);
      melody.push(i);
      render();
    });
    container.querySelector(".pads").appendChild(pad);
    return pad;
  });

  function render() {
    [...slots.children].forEach((slot, i) => {
      slot.classList.toggle("filled", i < melody.length);
    });
    const full = melody.length >= length;
    container.querySelector("[role=status]").textContent =
      `${melody.length} of ${length} notes entered`;
    // Disabling a pad would drop the keyboard focus, so move it on first.
    if (full) playOwn.focus({ preventScroll: true });
    pads.forEach((pad) => (pad.disabled = full));
  }

  container.querySelector(".undo").addEventListener("click", () => {
    melody.pop();
    render();
  });
  container.querySelector(".clear").addEventListener("click", () => {
    melody.length = 0;
    render();
  });
  playOwn.addEventListener("click", () => {
    playOwn.disabled = true;
    playPitches(melody.map((i) => pitches[i]), (note) => {
      [...slots.children].forEach((slot, i) => {
        slot.classList.toggle("playing", i === note);
      });
      playOwn.disabled = note !== null;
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
  const pads = root.querySelector(".melody-pads");
  if (pads) activatePads(pads, psynet);
  // In-place navigation keeps the module alive. Stop scheduled notes before recall.
  return () => {
    const context = audio;
    audio = null;
    return context?.close();
  };
}
