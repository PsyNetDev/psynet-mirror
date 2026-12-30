// A chord of three notes whose gaps can change while it sounds. Every overtone
// is a sine wave of its own, on the page's audio context.
const LOWEST_NOTE = 261.63;
const OVERTONES = 8;
// How far an octave of overtones stretches: 2 is natural. With 2.1 or 1.9,
// people prefer other chords.
const OCTAVE = 2;
const LOUDNESS = 0.08;

export class Chord {
  constructor(context) {
    this.context = context;
    this.volume = context.createGain();
    this.volume.gain.value = 0;
    this.volume.connect(context.createDynamicsCompressor()).connect(context.destination);
    this.notes = null;
  }

  // Changes the gaps, in semitones, gliding there in a few milliseconds.
  set(gaps) {
    this.gaps = gaps;
    if (this.notes === null) {
      return;
    }
    let heights = [0, gaps[0], gaps[0] + gaps[1]];
    this.notes.forEach((overtones, note) =>
      overtones.forEach(({ wave, ratio }) =>
        wave.frequency.setTargetAtTime(
          LOWEST_NOTE * 2 ** (heights[note] / 12) * ratio, this.context.currentTime, 0.02
        )
      )
    );
  }

  start() {
    this.notes = [0, 1, 2].map(() =>
      Array.from({ length: OVERTONES }, (_, i) => {
        let wave = this.context.createOscillator();
        let level = this.context.createGain();
        level.gain.value = LOUDNESS * (i + 1) ** -0.8;
        wave.connect(level).connect(this.volume);
        wave.start();
        return { wave, ratio: OCTAVE ** Math.log2(i + 1) };
      })
    );
  }

  // Sounds for this long and then fades.
  play(milliseconds) {
    if (this.notes === null) {
      this.start();
    }
    this.set(this.gaps);
    let { gain } = this.volume;
    let now = this.context.currentTime;
    gain.cancelScheduledValues(now);
    gain.setTargetAtTime(1, now, 0.04);
    gain.setTargetAtTime(0, now + milliseconds / 1000, 0.25);
  }

  stop() {
    this.volume.disconnect();
    this.notes?.flat().forEach(({ wave }) => wave.stop());
  }
}
