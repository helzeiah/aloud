"""Render the Settings window's voice previews.

    .venv/bin/python -m tools.make_previews [engine ...]

One short clip per voice, "Hi, I'm <Name>. This is how I sound reading to
you.", through the app's own synthesis path at 1.0x. Written to
app/voices/previews/<engine>-<name>.m4a as small mono AAC. The Settings window plays these
with NSSound, so a preview never touches the reading pipeline or loads a
second engine. Covers Breeze, Ming, Qwen3 and Kokoro's US and UK voices;
Kokoro's other languages get no clip (and no play button).

Loads each engine in turn, so it takes a few minutes. The config is changed
in memory only, never saved.
"""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("BLIS_NUM_THREADS", "1")

import numpy as np  # noqa: E402
import soundfile as sf  # noqa: E402

from app import config, tts  # noqa: E402
from app.menubar import VOICE_GROUPS  # noqa: E402

OUT = Path(__file__).resolve().parent.parent / "app" / "voices" / "previews"
TEXT = "Hi, I'm {name}. This is how I sound reading to you."
KOKORO_ENGLISH = ("af_", "am_", "bf_", "bm_")


def previewable(voice_id: str) -> bool:
    engine, _, name = voice_id.partition(":")
    return engine != "kokoro" or name.startswith(KOKORO_ENGLISH)


def level(audio: np.ndarray) -> np.ndarray:
    """Same perceived loudness for every voice: RMS to -20 dBFS, peak-limited."""
    rms = float(np.sqrt(np.mean(audio ** 2))) or 1e-6
    peak = float(np.abs(audio).max()) or 1e-6
    return (audio * min(0.1 / rms, 0.95 / peak)).astype(np.float32)


def main(engines: list[str]) -> int:
    config.load()
    config._state["speed"] = 1.0
    OUT.mkdir(parents=True, exist_ok=True)
    voices = [v for _, group in VOICE_GROUPS for v, _ in group if previewable(v)]
    if engines:
        voices = [v for v in voices if v.split(":")[0] in engines]
    labels = {v: label for _, group in VOICE_GROUPS for v, label in group}
    with tempfile.TemporaryDirectory() as tmp:
        for voice in voices:
            engine, _, name = voice.partition(":")
            out = OUT / f"{engine}-{name}.m4a"
            config._state["voice"] = voice
            tts.ensure(voice)
            display = labels[voice].split(" · ")[0]
            audio = level(tts.generate(TEXT.format(name=display)).audio)
            wav = Path(tmp) / "clip.wav"
            sf.write(wav, audio, tts.SR, subtype="PCM_16")
            subprocess.run(["afconvert", "-f", "m4af", "-d", "aac", "-b", "40000",
                            str(wav), str(out)], check=True)
            print(f"{out.name:28s} {len(audio) / tts.SR:4.1f} s  {out.stat().st_size // 1024} KB",
                  flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
