"""
Kokoro-82M (via kokoro-mlx) behind a single generate() call.

Runs on Apple MLX — the Metal GPU — so there is no torch in the runtime path
and nothing touches the network after the first model download.

One synthesis at a time, enforced by _lock. Kokoro's G2P (misaki) runs a
spaCy/thinc model on every call, and thinc's blis kernels segfault when two
inferences overlap. The producer-consumer player only ever asks for one.
"""

import threading
import time

SR = 24000

VOICE = "af_sky"
SPEED = 1.1

_model = None
_lock = threading.RLock()
_ready = threading.Event()


class Speech:
    """generate() result: `.audio` is float32 mono at SR."""
    __slots__ = ("audio",)

    def __init__(self, audio):
        self.audio = audio


def set_voice(name: str):
    global VOICE
    VOICE = name


def set_speed(speed: float):
    global SPEED
    SPEED = float(speed)


def load():
    """Load the model. Idempotent; safe to call from any thread."""
    global _model
    with _lock:
        if _model is not None:
            return
        from kokoro_mlx import KokoroTTS

        print("Loading kokoro...", flush=True)
        t0 = time.perf_counter()
        _model = KokoroTTS.from_pretrained()
        print(f"  loaded     {(time.perf_counter() - t0) * 1000:.0f} ms", flush=True)


def warmup():
    """One throwaway synthesis so the first real one isn't paying for JIT."""
    t0 = time.perf_counter()
    generate("Ready.")
    print(f"  warmup     {(time.perf_counter() - t0) * 1000:.0f} ms", flush=True)
    _ready.set()


def is_ready() -> bool:
    return _ready.is_set()


def generate(sentence: str) -> Speech:
    """Synthesize one sentence with the current voice. Thread-safe."""
    with _lock:
        load()
        result = _model.generate(text=sentence, voice=VOICE,
                                 speed=SPEED, sample_rate=SR)
        return Speech(result.audio)
