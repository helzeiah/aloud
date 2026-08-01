"""
Speech synthesis, behind one interface with two interchangeable engines.

Both run locally on Apple MLX (Metal GPU); nothing here touches torch or the
network after the first model download.

  kokoro  — Kokoro-82M v1.0. ~225 ms for a short sentence, 0.33 GB resident,
            41 voices, native speed control. The default: nothing else comes
            close on time-to-first-word.
  qwen3   — Qwen3-TTS CustomVoice (Alibaba, Apache 2.0, Jan 2026). A 1.7B
            autoregressive model: markedly more natural prosody, but ~1.3 s
            to the first sentence and ~3.1 GB resident, and no speed knob of
            its own (see app/timescale.py).

Voices are namespaced "<engine>:<name>" — "kokoro:af_heart", "qwen3:ryan" —
so a single menu selection picks the engine and the voice together. Bare
names are read as Kokoro's, which is what pre-existing configs contain.

One synthesis at a time, enforced by _lock. Kokoro needs it: misaki (its
G2P) runs a spaCy/thinc model, and thinc's blis kernels segfault when two
inferences overlap. The producer-consumer player only ever asks for one.

Only one engine stays resident. Switching to Qwen3 drops Kokoro and vice
versa, so an idle menu bar app is never holding 3 GB it isn't using.
"""

import threading
import time

from app import config, timescale

SR = 24000

KOKORO = "kokoro"
QWEN3 = "qwen3"

# Overridable via config.json for a lighter/faster (but less natural) model:
# mlx-community/Qwen3-TTS-12Hz-0.6B-CustomVoice-4bit is ~1.8 GB resident.
_QWEN_DEFAULT_REPO = "mlx-community/Qwen3-TTS-12Hz-1.7B-CustomVoice-8bit"

_ready = threading.Event()

_engine: str | None = None      # which engine _model holds
_model = None

# One synthesis (or load) at a time — see the module docstring.
_lock = threading.RLock()


class Speech:
    """Uniform generate() result: `.audio` is float32 mono at SR."""
    __slots__ = ("audio",)

    def __init__(self, audio):
        self.audio = audio


def split_voice(voice: str | None = None) -> tuple[str, str]:
    """("kokoro:af_heart") -> ("kokoro", "af_heart"). Bare names are Kokoro's."""
    voice = voice or config.get("voice")
    engine, _, name = str(voice).partition(":")
    if not name:
        return KOKORO, engine
    return engine, name


def qwen_repo() -> str:
    return config.get("qwen_model") or _QWEN_DEFAULT_REPO


def is_downloaded(engine: str) -> bool:
    """False when picking this engine would trigger a multi-GB first download."""
    from huggingface_hub import try_to_load_from_cache

    repo, probe = ((qwen_repo(), "config.json") if engine == QWEN3
                   else ("mlx-community/Kokoro-82M-bf16", "config.json"))
    try:
        return isinstance(try_to_load_from_cache(repo, probe), str)
    except Exception:
        return False


# ── Loading ────────────────────────────────────────────────────────────────────

def _load_kokoro():
    from kokoro_mlx import KokoroTTS
    return KokoroTTS.from_pretrained()


def _load_qwen():
    from mlx_audio.tts.utils import load_model
    return load_model(qwen_repo())


def _do_ensure(voice: str | None):
    """Load + warm the engine `voice` needs. Runs on the MLX thread."""
    global _engine, _model

    engine, name = split_voice(voice)
    if _engine == engine and _model is not None:
        _ready.set()
        return

    if _model is not None:
        print(f"Unloading {_engine}...", flush=True)
        _model = None
        _engine = None
        _free_gpu_cache()

    print(f"Loading {engine}...", flush=True)
    t0 = time.perf_counter()
    _model = _load_qwen() if engine == QWEN3 else _load_kokoro()
    _engine = engine
    print(f"  loaded     {(time.perf_counter() - t0) * 1000:.0f} ms", flush=True)

    t0 = time.perf_counter()
    _synthesize("Ready.", engine, name)
    print(f"  warmup     {(time.perf_counter() - t0) * 1000:.0f} ms", flush=True)
    _ready.set()


def ensure(voice: str | None = None):
    """Load + warm the engine that `voice` needs. Idempotent, thread-safe."""
    with _lock:
        _do_ensure(voice)


def _free_gpu_cache():
    try:
        import mlx.core as mx
        mx.clear_cache()
    except Exception:
        pass


def load():
    """Startup entry point: bring up whichever engine the config asks for."""
    ensure()


def warmup():
    """Kept for main.py's startup sequence; ensure() already warms the model."""
    ensure()


def begin_switch():
    """Mark the model as not-ready while a different engine loads."""
    _ready.clear()


def is_ready() -> bool:
    return _ready.is_set()


def current_engine() -> str | None:
    return _engine


# ── Synthesis ──────────────────────────────────────────────────────────────────

def _synthesize(sentence: str, engine: str, name: str):
    """Raw synthesis for `engine`, on the MLX thread. Returns float32 mono."""
    if engine == QWEN3:
        import numpy as np

        chunks = _model.generate_custom_voice(
            text=sentence,
            speaker=name,
            language=config.get("qwen_language"),
            instruct=config.get("qwen_instruct") or None,
            temperature=float(config.get("qwen_temperature")),
        )
        audio = np.concatenate(
            [np.asarray(c.audio, dtype=np.float32).reshape(-1) for c in chunks])
        # Qwen3 has no speed parameter — re-time it ourselves, pitch intact.
        return timescale.stretch(audio, float(config.get("speed")))

    return _model.generate(text=sentence, voice=name,
                           speed=config.get("speed"), sample_rate=SR).audio


def generate(sentence: str) -> Speech:
    """Synthesize one sentence with the configured voice. Thread-safe."""
    engine, name = split_voice()

    with _lock:
        # The voice can change between requests (menu or settings window); a
        # cross-engine switch has to load here rather than mid-audio.
        if _engine != engine or _model is None:
            _do_ensure(f"{engine}:{name}")
        return Speech(_synthesize(sentence, engine, name))
