"""
Breeze's memory cuts (app/engines.py _slim_breeze) must not change a sample.

    .venv/bin/python -m tests.breeze_slim

Synthesizes the same texts with the same seed on the stock model, slims it
in place, synthesizes again, and requires bit-identical audio. Also prints
the MLX memory before and after, so an mlx-audio upgrade that moves weights
around shows up as a number, not a mystery. Exit status 1 on any mismatch.
"""

import gc
import os
import sys

os.environ.setdefault("BLIS_NUM_THREADS", "1")

import mlx.core as mx  # noqa: E402
import numpy as np  # noqa: E402

from app import config, engines  # noqa: E402

TEXTS = [
    "Most of what we read, we read silently, and then forget. Hearing a page read "
    "aloud slows it down just enough to notice the rhythm of a sentence.",
    # digits, symbols, accents and a non-Latin script all hit rare vocabulary rows
    "The update ships on March 3rd for $4.99, and Dr. Patel says it cuts load "
    "times by 40%. Naïve café, Ünïcödé — 東京!",
]


def synth(model, text, voice):
    mx.random.seed(0)
    return np.concatenate(list(engines.ENGINES["breeze"].synth(model, text, voice, None)))


def main() -> int:
    config.load()
    config._state["speed"] = 1.0             # in memory only; never saved
    from mlx_audio.tts.utils import load_model
    model = load_model(engines._BREEZE_REPO)
    voices = list(engines.breeze_voices())[:2]
    stock = {(t, v): synth(model, t, v) for t in TEXTS for v in voices}
    mx.clear_cache()
    before = mx.get_active_memory()

    engines._slim_breeze(model)
    gc.collect()
    mx.clear_cache()
    after = mx.get_active_memory()
    print(f"MLX memory: {before / 1e9:.2f} GB stock -> {after / 1e9:.2f} GB slimmed")

    ok = True
    for (text, voice), audio in stock.items():
        same = np.array_equal(audio, synth(model, text, voice))
        ok &= same
        print(f"  {voice:6} {text[:30]!r:34} {'identical' if same else 'DIFFERENT'}")
    print("OK" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
