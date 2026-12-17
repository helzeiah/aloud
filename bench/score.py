"""
Quality scores for the paragraph each engine read in bench/engines.py.

    .venv/bin/python -m bench.score            # WER only (all local)
    .venv/bin/python -m bench.score --utmos    # also UTMOS (fetches model code)

  WER     word error rate when whisper-large-v3-turbo transcribes the clip.
          It measures intelligibility and catches skipped, repeated or
          invented words, not naturalness. Runs entirely locally.
  UTMOS   optional: predicted Mean Opinion Score, 1–5 (UTMOS22 strong
          learner, top system of VoiceMOS 2022), trained on human
          naturalness ratings of synthetic speech. Off by default because
          torch.hub downloads and runs the model's code from GitHub
          (tarepan/SpeechMOS) — opt in knowingly.

For naturalness, the human blind-vote Elo from the Artificial Analysis TTS
leaderboard is the better reference; see bench/README.md.

Results are merged into bench/results/scores.json.
"""

import json
import re
from pathlib import Path

import numpy as np
import soundfile as sf

from bench.engines import PASSAGES

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "out"


def _words(text: str) -> list[str]:
    text = text.lower().replace("’", "'")
    return re.findall(r"[a-z0-9']+", text)


def wer(ref: str, hyp: str) -> float:
    r, h = _words(ref), _words(hyp)
    d = list(range(len(h) + 1))
    for i in range(1, len(r) + 1):
        prev, d[0] = d[0], i
        for j in range(1, len(h) + 1):
            cur = min(d[j] + 1, d[j - 1] + 1, prev + (r[i - 1] != h[j - 1]))
            prev, d[j] = d[j], cur
    return d[len(h)] / max(1, len(r))


def _load_16k(path: Path) -> np.ndarray:
    audio, sr = sf.read(path, dtype="float32", always_2d=True)
    audio = audio.mean(axis=1)
    if sr != 16000:
        from math import gcd
        from scipy.signal import resample_poly
        g = gcd(sr, 16000)
        audio = resample_poly(audio, 16000 // g, sr // g).astype(np.float32)
    return audio


def main(argv: list[str]) -> int:
    use_utmos = "--utmos" in argv
    clips = sorted(p for p in OUT.glob("*.wav") if p.stem != "breeze_reference")
    ref_text = PASSAGES["paragraph"]

    # Intelligibility
    from mlx_audio.stt.utils import load_model as load_stt
    whisper = load_stt("mlx-community/whisper-large-v3-turbo-asr-fp16")
    wers = {}
    for p in clips:
        text = whisper.generate(str(p), language="en").text
        wers[p.stem] = wer(ref_text, text)

    mos = {}
    if use_utmos:
        mos = _utmos(clips)

    path = ROOT / "results" / "scores.json"
    scores = json.loads(path.read_text()) if path.exists() else {}
    for p in clips:
        entry = scores.get(p.stem, {})
        entry["wer"] = round(wers[p.stem], 4)
        if p.stem in mos:
            entry["utmos"] = round(mos[p.stem], 3)
        scores[p.stem] = entry
    path.write_text(json.dumps(scores, indent=2))

    print("| clip | WER | UTMOS |")
    print("|---|---:|---:|")
    for name, s in sorted(scores.items(), key=lambda kv: kv[1]["wer"]):
        u = f"{s['utmos']:.2f}" if "utmos" in s else "–"
        print(f"| {name} | {100 * s['wer']:.1f}% | {u} |")
    return 0


def _utmos(clips) -> dict:
    import torch
    utmos = torch.hub.load("tarepan/SpeechMOS:v1.2.0", "utmos22_strong", trust_repo=True)
    utmos.eval()
    mos = {}
    with torch.no_grad():
        for p in clips:
            audio = torch.from_numpy(_load_16k(p)).unsqueeze(0)
            # Score in 10 s windows and average: the model was trained on
            # utterance-length clips, not 40-second paragraphs.
            win = 16000 * 10
            parts = [audio[:, i:i + win] for i in range(0, audio.shape[1], win)
                     if audio[:, i:i + win].shape[1] > 16000 * 2]
            mos[p.stem] = float(np.mean([utmos(x, 16000).item() for x in parts]))
    return mos


if __name__ == "__main__":
    import sys
    raise SystemExit(main(sys.argv[1:]))
