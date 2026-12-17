"""
Every engine, through the app's own synthesis path, with no audio device.

    .venv/bin/python -m tests.engines_headless [breeze ming qwen3 kokoro]

For each engine:
  1. ensure() loads and warms it (also exercises the cross-engine swap);
  2. first piece of a real sentence through tts.stream()/generate(), timed;
  3. the overlapping-read regression (CLAUDE.md "three ways this
     deadlocks", #1 and #2): four streams are opened and abandoned after one
     piece, back to back, as leaning on the hotkey does — then a normal
     synthesis must still complete. faulthandler dumps every thread's stack
     if anything wedges, which is how #2 was found.

Exit status 1 on any failure or hang.
"""

import faulthandler
import os
import sys
import time

os.environ.setdefault("BLIS_NUM_THREADS", "1")

from app import config, tts  # noqa: E402

SENTENCE = ("The old lighthouse keeper climbed the spiral stairs each evening, "
            "trimmed the wick by hand, and watched the beam sweep across the dark water.")
LONG = " ".join([SENTENCE] * 4)

DEFAULT_VOICES = {"breeze": "breeze:ava", "ming": "ming:US_Emma",
                  "qwen3": "qwen3:aiden", "kokoro": "kokoro:af_heart"}


def check(engine: str) -> dict:
    voice = DEFAULT_VOICES[engine]
    config._state["voice"] = voice           # in memory only; never saved
    t0 = time.perf_counter()
    tts.ensure(voice)
    load_s = time.perf_counter() - t0

    t0 = time.perf_counter()
    if tts.supports_stream():
        gen = tts.stream(SENTENCE)
        first = next(gen)
        first_ms = (time.perf_counter() - t0) * 1000
        rest = sum(len(p) for p in gen)
        audio_s = (len(first) + rest) / tts.SR
    else:
        audio = tts.generate(SENTENCE).audio
        first_ms = (time.perf_counter() - t0) * 1000
        audio_s = len(audio) / tts.SR
    total_s = time.perf_counter() - t0

    # Overlapping reads: open, take one piece, abandon — four times.
    if tts.supports_stream():
        for _ in range(4):
            gen = tts.stream(LONG)
            next(gen)
            gen.close()
    t0 = time.perf_counter()
    after = tts.generate("Still answering after the abuse.").audio
    after_ms = (time.perf_counter() - t0) * 1000
    assert len(after) > tts.SR // 2, "synthesis after preemption returned no audio"

    return {"engine": engine, "load_s": load_s, "first_ms": first_ms,
            "audio_s": audio_s, "rtf": total_s / audio_s, "after_preempt_ms": after_ms}


def main(argv: list[str]) -> int:
    config.load()
    engines = argv or list(DEFAULT_VOICES)
    faulthandler.dump_traceback_later(240, exit=True)
    print("| engine | load+warm | first audio | RTF | synth after 4 preempted reads |")
    print("|---|---:|---:|---:|---:|")
    for e in engines:
        r = check(e)
        faulthandler.cancel_dump_traceback_later()
        faulthandler.dump_traceback_later(240, exit=True)
        print(f"| {e} | {r['load_s']:.1f} s | {r['first_ms']:.0f} ms | {r['rtf']:.2f} "
              f"| {r['after_preempt_ms']:.0f} ms |", flush=True)
    faulthandler.cancel_dump_traceback_later()
    print("OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
