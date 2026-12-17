"""
Design aloud's Breeze TTS 2 voices — run once, commit the result.

    .venv/bin/python -m tools.design_voices

Breeze has no preset speakers; it invents a voice from a description, and a
new seed is a new person. aloud needs a fixed cast, so each voice below is
designed here, checked, and saved to app/voices/breeze/ as a reference clip
plus its transcript. At read time every generation clones that clip
(app/engines.py), which is what keeps one voice from sentence to sentence.

A seed is accepted only if its clip passes three automatic checks:
  - whisper transcribes it exactly (no skipped, slurred or invented words),
  - its median pitch fits the described speaker (catches a "man" who came
    out as a woman, which voice design does now and then),
  - it is 4–12 s long (long enough to clone from, no runaway tail).
The first passing seed wins, so reruns are deterministic.
"""

import json
import os
import re
import sys
from pathlib import Path

os.environ.setdefault("BLIS_NUM_THREADS", "1")

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parent.parent
DEST = ROOT / "app" / "voices" / "breeze"
REPO = "mlx-community/Breeze-TTS-2-mlx-8bit"
SR = 24000

# What each reference clip says. Varied punctuation gives the clone a
# question, a pause and a full stop to learn intonation from.
REF_TEXT = ("Every evening the library emptied slowly, one reader at a time. "
            "Was anyone still listening? Only the old clock, ticking softly by the door.")

# (id, label, description, gender)
CAST = [
    ("ava",    "Ava",    "A warm, clear, articulate American woman in her thirties, reading an audiobook at a calm and steady pace.", "f"),
    ("noah",   "Noah",   "A calm, deep, friendly American man in his forties, narrating an audiobook with a relaxed, steady pace.", "m"),
    ("clara",  "Clara",  "A bright, crisp British woman in her late twenties, reading clearly with gentle warmth.", "f"),
    ("james",  "James",  "A smooth, measured British man in his fifties, a seasoned documentary narrator with a rich voice.", "m"),
    ("maya",   "Maya",   "A soft-spoken, gentle young American woman with a soothing, intimate tone, like a late-night podcast host.", "f"),
]

SEEDS = range(1, 13)


def median_f0(audio: np.ndarray, sr: int = SR) -> float:
    """Median pitch of voiced frames, by normalized autocorrelation."""
    frame, hop = int(0.04 * sr), int(0.01 * sr)
    lo, hi = int(sr / 400), int(sr / 65)
    f0s = []
    for i in range(0, len(audio) - frame, hop):
        x = audio[i:i + frame]
        if np.sqrt(np.mean(x ** 2)) < 0.02:
            continue
        x = x - x.mean()
        ac = np.correlate(x, x, "full")[frame - 1:]
        if ac[0] <= 0:
            continue
        ac = ac / ac[0]
        lag = lo + int(np.argmax(ac[lo:hi]))
        if ac[lag] > 0.5:
            f0s.append(sr / lag)
    return float(np.median(f0s)) if f0s else 0.0


def words(t: str) -> list[str]:
    return re.findall(r"[a-z']+", t.lower())


def main() -> int:
    from mlx_audio.stt.utils import load_model as load_stt
    from mlx_audio.tts.utils import load_model

    model = load_model(REPO)
    whisper = load_stt("mlx-community/whisper-large-v3-turbo-asr-fp16")
    DEST.mkdir(parents=True, exist_ok=True)
    tmp = DEST / ".candidate.wav"
    voices = {}

    only = set(sys.argv[1:])
    for vid, label, desc, gender in CAST:
        if only and vid not in only:
            continue
        chosen = None
        for seed in SEEDS:
            audio = np.concatenate([np.asarray(r.audio, np.float32).reshape(-1) for r in
                                    model.generate(text=REF_TEXT, instruct=desc, cfg_scale=4,
                                                   seed=seed, split_pattern=None)])
            audio = audio / max(1e-6, float(np.abs(audio).max())) * 0.9
            dur = len(audio) / SR
            f0 = median_f0(audio)
            sf.write(tmp, audio, SR)
            heard = whisper.generate(str(tmp), language="en").text
            exact = words(heard) == words(REF_TEXT)
            pitch_ok = 150 <= f0 <= 300 if gender == "f" else 70 <= f0 <= 150
            ok = exact and pitch_ok and 4 <= dur <= 12
            print(f"{vid:6s} seed {seed:2d}: {dur:4.1f}s  f0 {f0:5.0f} Hz  "
                  f"{'exact' if exact else 'MISHEARD'}  {'✓' if ok else '✗'}", flush=True)
            if ok:
                chosen = (seed, audio, f0, dur)
                break
        if chosen is None:
            print(f"{vid}: no seed passed; skipped", flush=True)
            continue
        seed, audio, f0, dur = chosen
        sf.write(DEST / f"{vid}.wav", audio, SR, subtype="PCM_16")
        voices[vid] = {"label": label, "file": f"{vid}.wav", "text": REF_TEXT,
                       "description": desc, "gender": gender, "seed": seed,
                       "median_f0_hz": round(f0), "seconds": round(dur, 1)}
    tmp.unlink(missing_ok=True)

    path = DEST / "voices.json"
    existing = json.loads(path.read_text()) if path.exists() else {}
    existing.update(voices)
    order = [c[0] for c in CAST]
    path.write_text(json.dumps({k: existing[k] for k in order if k in existing}, indent=2))
    print(f"wrote {len(voices)} voice(s) to {DEST}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
