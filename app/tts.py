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

EVERY MLX call happens on `_mlx_worker`, one permanent daemon thread, and
callers block on the result. See "the second segfault" in CLAUDE.md: MLX
keeps a thread-local compiler cache whose destructor frees Python objects
without holding the GIL, so a thread that runs Qwen3 inference and then
exits takes the whole process down with it (EXC_BAD_ACCESS in
`CompilerCache::~CompilerCache` under `_pthread_tsd_cleanup`). The player
spawns a fresh synth thread per request, which armed that crash on every
read. A thread that never exits never runs the destructor.

That single worker also gives us mutual exclusion for free, which Kokoro
needs: misaki (its G2P) runs a spaCy/thinc model, and thinc's blis kernels
segfault when two inferences overlap. One synthesis at a time is all the
producer-consumer player asks for anyway.

Only one engine stays resident. Switching to Qwen3 drops Kokoro and vice
versa, so an idle menu bar app is never holding 3 GB it isn't using.
"""

import queue
import threading
import time

from app import config, timescale

SR = 24000

KOKORO = "kokoro"
QWEN3 = "qwen3"

# Overridable via config.json for a lighter/faster (but less natural) model:
# mlx-community/Qwen3-TTS-12Hz-0.6B-CustomVoice-4bit is ~1.8 GB resident.
_QWEN_DEFAULT_REPO = "mlx-community/Qwen3-TTS-12Hz-1.7B-CustomVoice-8bit"

# Seconds of audio per streamed piece. Smaller gets the first piece out
# sooner but pays the decoder's per-piece overhead more often.
_STREAM_INTERVAL_S = 1.0

_ready = threading.Event()

_engine: str | None = None      # which engine _model holds
_model = None

# The one thread allowed to touch MLX. Never joined, never exits.
_jobs: queue.Queue = queue.Queue()
_worker: threading.Thread | None = None
_worker_lock = threading.Lock()


def _mlx_worker():
    while True:
        fn, box, done = _jobs.get()
        try:
            box.append((None, fn()))
        except BaseException as e:      # noqa: BLE001 — re-raised in the caller
            box.append((e, None))
        finally:
            done.set()


def _start_worker():
    global _worker
    with _worker_lock:
        if _worker is None:
            _worker = threading.Thread(target=_mlx_worker, daemon=True, name="mlx")
            _worker.start()


def _on_mlx_thread(fn):
    """Run `fn` on the MLX thread, blocking until it returns.

    Exceptions are re-raised in the calling thread, so callers see ordinary
    failures rather than a silently dead worker.
    """
    if threading.current_thread() is _worker:
        return fn()                     # already there; hopping would deadlock

    _start_worker()
    box, done = [], threading.Event()
    _jobs.put((fn, box, done))
    done.wait()
    error, value = box[0]
    if error is not None:
        raise error
    return value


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
    _on_mlx_thread(lambda: _do_ensure(voice))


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


def _synthesize_stream(sentence: str, engine: str, name: str,
                       stop: threading.Event | None):
    """Yield float32 pieces of one synthesis. MLX thread only.

    Speed is applied through a single stateful Stretcher for the whole
    sentence, so grain phase carries across pieces (see app/timescale.py).
    """
    import numpy as np

    if engine != QWEN3:
        yield _synthesize(sentence, engine, name)
        return

    stretcher = timescale.Stretcher(float(config.get("speed")))
    for result in _model.generate_custom_voice(
            text=sentence,
            speaker=name,
            language=config.get("qwen_language"),
            instruct=config.get("qwen_instruct") or None,
            temperature=float(config.get("qwen_temperature")),
            stream=True,
            streaming_interval=_STREAM_INTERVAL_S):
        if stop is not None and stop.is_set():
            return
        piece = stretcher.feed(np.asarray(result.audio, dtype=np.float32).reshape(-1))
        if piece.size:
            yield piece
    tail = stretcher.flush()
    if tail.size:
        yield tail


def generate(sentence: str) -> Speech:
    """Synthesize one sentence with the configured voice. Thread-safe."""
    engine, name = split_voice()

    def job():
        # The voice can change between requests (menu or settings window); a
        # cross-engine switch has to load here rather than mid-audio. Call
        # _do_ensure directly — we are already on the MLX thread.
        if _engine != engine or _model is None:
            _do_ensure(f"{engine}:{name}")
        return _synthesize(sentence, engine, name)

    return Speech(_on_mlx_thread(job))


def supports_stream(engine: str | None = None) -> bool:
    """True when stream() beats generate() to the first sample.

    Kokoro synthesizes a whole sentence in ~a tenth of its duration, so
    there is nothing to stream around; Qwen3 takes seconds.
    """
    return (engine or split_voice()[0]) == QWEN3


def stream(sentence: str, stop: threading.Event | None = None):
    """Yield float32 chunks of `sentence` as they are synthesized.

    One generation, delivered in pieces — so prosody is exactly what a
    whole-sentence call would produce, unlike splitting the text up. The
    generator body runs on the MLX thread (see _on_mlx_thread); chunks cross
    to the caller as plain numpy through a bounded queue, which also applies
    backpressure so a slow consumer can't run the synthesizer ahead into
    unbounded memory.

    NOTHING here may block the MLX thread indefinitely. A second read
    preempts the first, whose consumer then abandons this generator with the
    queue full — an unguarded put() would park the MLX thread forever and
    every later read would queue behind it, leaving the app alive but mute.
    So both the pieces and the end-of-stream marker go out through offer(),
    which gives up the moment nobody is listening, and closing the generator
    (`stop`, GeneratorExit, or an exception in the caller) sets `cancelled`.
    """
    engine, name = split_voice()
    chunks: queue.Queue = queue.Queue(maxsize=4)
    cancelled = threading.Event()
    finished = threading.Event()

    def abandoned() -> bool:
        return cancelled.is_set() or (stop is not None and stop.is_set())

    def offer(item) -> bool:
        """Hand `item` to the consumer; False once nobody is listening."""
        while not abandoned():
            try:
                chunks.put(item, timeout=0.1)
                return True
            except queue.Full:
                continue
        return False

    def job():
        try:
            if _engine != engine or _model is None:
                _do_ensure(f"{engine}:{name}")
            for piece in _synthesize_stream(sentence, engine, name, stop):
                if not offer(piece):
                    return
        except BaseException as e:      # noqa: BLE001 — re-raised in the caller
            offer(e)
        finally:
            # End-of-stream is an Event, not a queue sentinel: a sentinel
            # cannot be delivered when the queue is full, and dropping it
            # would leave the consumer blocked on get() forever — the
            # producer-side mirror of the wedge this whole dance avoids.
            finished.set()

    _start_worker()
    _jobs.put((job, [], threading.Event()))   # fire and forget; we drain `chunks`

    try:
        while True:
            try:
                item = chunks.get(timeout=0.1)
            except queue.Empty:
                if finished.is_set():
                    return          # job done and everything drained
                continue
            if isinstance(item, BaseException):
                raise item
            yield item
    finally:
        # Reached on GeneratorExit too, i.e. whenever the caller stops
        # iterating early — that is the signal to release the MLX thread.
        cancelled.set()
