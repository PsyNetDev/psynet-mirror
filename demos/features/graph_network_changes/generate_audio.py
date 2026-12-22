# /// script
# requires-python = ">=3.10"
# dependencies = ["numpy", "piper-tts", "scipy", "soundfile"]
# ///
"""
Make the noisy radio messages in ``static/``.

You only need this script to change the messages. From this directory, run::

    uv run --with piper-tts python -m piper_tts.download_voices en_GB-cori-high
    uv run generate_audio.py en_GB-cori-high.onnx

The voice was trained on public-domain LibriVox recordings.
"""

import sys
import wave
from io import BytesIO
from pathlib import Path

import numpy as np
import soundfile
from piper_tts import PiperVoice
from scipy.signal import butter, resample_poly, sosfiltfilt

RATE = 24000
STATIONS = ["harbour", "cliffs", "orchard", "mill", "meadow", "lake"]
# Each message's word, with the level of the speech relative to the static (dB).
WORDS = {"Boat": 4, "Light": 4, "Pear": 5, "Sand": 4, "Gate": 1, "Sheep": -4}
SAMPLE = ("River", 10)


def speak(voice, text):
    """Say the text, cut the silence around it, and set it to unit level."""
    buffer = BytesIO()
    with wave.open(buffer, "wb") as file:
        voice.synthesize_wav(text, file)
    buffer.seek(0)
    speech, rate = soundfile.read(buffer)
    speech = resample_poly(speech, RATE, rate)
    (loud,) = np.nonzero(np.abs(speech) > 0.01)
    speech = radio(speech[max(loud[0] - 800, 0) : loud[-1] + 800])
    return speech / rms(speech)


def radio(sound):
    """Keep the narrow band of frequencies that a radio carries."""
    band = butter(4, [330, 3200], "bandpass", fs=RATE, output="sos")
    return sosfiltfilt(band, sound)


def rms(sound):
    return np.sqrt(np.mean(sound**2))


def silence(seconds):
    return np.zeros(int(seconds * RATE))


def save(name, sound):
    sound = sound * 0.078 / rms(sound)
    sound = sound * min(1, 0.84 / np.abs(sound).max())
    soundfile.write(Path("static") / f"{name}.mp3", sound, RATE)


def add_static(carrier, word, level, rng):
    """Put static over a message, quieter while the carrier phrase plays."""
    speech = np.concatenate([silence(0.2), carrier, silence(0.1), word, silence(0.2)])
    static = radio(rng.normal(size=len(speech)))
    onset = len(silence(0.25)) + len(carrier)
    fade = int(0.05 * RATE)
    gain = np.interp(np.arange(len(speech)), [onset - fade, onset], [0.28, 1])
    gain *= np.interp(
        np.arange(len(speech)), [0, fade, len(speech) - fade, len(speech)], [0, 1, 1, 0]
    )
    return speech * 10 ** (level / 20) + gain * static / rms(static)


def draw_waveform(sound, n_bars=75):
    """Save the sound's outline as the picture behind the play button."""
    peaks = [np.abs(part).max() for part in np.array_split(sound, n_bars)]
    bars = "".join(
        f'<rect x="{4 * i}" y="{30 - 28 * h:.1f}" width="2" height="{56 * h:.1f}"/>'
        for i, h in enumerate(peaks / max(peaks))
    )
    Path("static/waveform.svg").write_text(
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {4 * n_bars} 60" '
        f'preserveAspectRatio="none" fill="#8ae1c8">{bars}</svg>\n'
    )


def main(voice_path):
    voice = PiperVoice.load(voice_path)
    rng = np.random.default_rng(84921)
    Path("static").mkdir(exist_ok=True)

    carrier = speak(voice, "The word is")
    words = {word: speak(voice, f"{word}.") for word in [*WORDS, SAMPLE[0]]}

    sample = add_static(carrier, words[SAMPLE[0]], SAMPLE[1], rng)
    save("sample", sample)
    draw_waveform(sample)
    for station in STATIONS:
        for number, (word, level) in enumerate(WORDS.items(), start=1):
            level += rng.uniform(-1, 1)
            save(f"{station}-{number}", add_static(carrier, words[word], level, rng))
    clear = [part for word in WORDS for part in (words[word], silence(0.6))]
    save("clear", np.concatenate(clear))


if __name__ == "__main__":
    main(sys.argv[1])
