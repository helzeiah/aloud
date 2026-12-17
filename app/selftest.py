"""
`aloud.app/Contents/MacOS/aloud --selftest` — prove a freshly built bundle works
without starting the UI: every module imports, the embedded interpreter finds
its packages, and the default engine synthesizes a sentence.
"""

import os

os.environ.setdefault("BLIS_NUM_THREADS", "1")

import importlib
import sys
import time

MODULES = ["capture", "config", "highlighter", "hotkeys", "icons", "inplace",
           "menubar", "overlay", "player", "settings", "split", "timescale",
           "tts", "engines", "textnorm", "login"]


def main() -> int:
    print(f"python {sys.version.split()[0]} at {sys.prefix}")
    failed = 0
    for name in MODULES:
        try:
            importlib.import_module(f"app.{name}")
            print(f"  ok    app.{name}")
        except ModuleNotFoundError as e:
            if e.name == f"app.{name}":
                continue                    # optional module not in this build
            failed += 1
            print(f"  FAIL  app.{name}: {e}")
        except Exception as e:              # noqa: BLE001
            failed += 1
            print(f"  FAIL  app.{name}: {e!r}")

    from app import config, tts
    config.load()
    config._state["voice"] = "kokoro:af_heart"   # in memory only; never saved
    t0 = time.perf_counter()
    tts.ensure()
    t1 = time.perf_counter()
    audio = tts.generate("The quick brown fox jumps over the lazy dog.").audio
    t2 = time.perf_counter()
    print(f"  kokoro load+warmup {t1 - t0:.2f}s, synth {1000 * (t2 - t1):.0f} ms "
          f"for {len(audio) / tts.SR:.2f}s of audio")
    if failed or len(audio) < tts.SR:
        print("SELFTEST FAILED")
        return 1
    print("SELFTEST OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
