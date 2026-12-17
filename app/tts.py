"""
Speech synthesis, behind one interface over interchangeable engines
(app/engines.py: Breeze TTS 2, Ming-3.0, Qwen3-TTS, Kokoro).

All run locally on Apple MLX (Metal GPU); nothing here touches the network
after a model's first download.

Voices are namespaced "<engine>:<name>" — "breeze:ava", "kokoro:af_heart" —
so a single menu selection picks the engine and the voice together. Bare
names are read as Kokoro's, which is what pre-1.2 configs contain.

EVERY MLX call happens on `_mlx_worker`, one permanent daemon thread, and
callers block on the result. See "the second segfault" in CLAUDE.md: MLX
keeps a thread-local compiler cache whose destructor frees Python objects
without holding the GIL, so a thread that runs inference and then exits
takes the whole process down with it (EXC_BAD_ACCESS in
`CompilerCache::~CompilerCache` under `_pthread_tsd_cleanup`). A thread that
never exits never runs the destructor.

That single worker also gives us mutual exclusion for free, which Kokoro
needs: misaki (its G2P) runs a spaCy/thinc model, and thinc's blis kernels
segfault when two inferences overlap.

Only one engine stays resident. Switching drops the previous model and
clears MLX's cache, so an idle menu bar app never holds a model it isn't
using.
"""

import queue
import threading
import time

from app import config
from app.engines import BREEZE, ENGINES, KOKORO, MING, QWEN3, SR, repo_for

__all__ = ["SR", "KOKORO", "QWEN3", "BREEZE", "MING", "ENGINES"]

_ready = threading.Event()

_engine: str | None = None      # which engine _model holds
_model = None

# The one thread allowed to touch MLX. Never joined, never exits.
_jobs: queue.Queue = queue.Queue()
_worker: threading.Thread | None = None
_worker_lock = threading.Lock()

# Timing of the most recent synthesis, for the log and the speed tests.
last_first_audio_ms: float | None = None


def _mlx_worker():
    # Bound the buffer cache during a read, too: uncapped it grows to ~2 GB
    # over one long Breeze block. At 512 MB synthesis speed is unchanged
    # (measured: 6.25 s vs 6.27 s for the same paragraph).
    try:
        import mlx.core as mx
        mx.set_cache_limit(512 * 2**20)
    except Exception:
        pass
    while True:
        fn, box, done = _jobs.get()
        try:
            box.append((None, fn()))
        except BaseException as e:      # noqa: BLE001 — re-raised in the caller
            box.append((e, None))
        finally:
            done.set()
        # MLX keeps freed GPU buffers for reuse, and one long read leaves
        # ~2 GB of them behind. Hand them back whenever nothing else is
        # queued: back-to-back jobs still reuse them, an idle app doesn't hold them.
        if _jobs.empty():
            _free_gpu_cache()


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
    if engine not in ENGINES:
        return KOKORO, "af_heart"       # a voice from an engine this build lacks
    return engine, name


def engine_name(engine: str | None = None) -> str:
    return ENGINES[engine or split_voice()[0]].name


def is_downloaded(engine: str) -> bool:
    """False when picking this engine would trigger a multi-GB first download."""
    from huggingface_hub import try_to_load_from_cache
    try:
        return isinstance(try_to_load_from_cache(repo_for(engine), "config.json"), str)
    except Exception:
        return False


def download_gb(engine: str) -> float:
    return ENGINES[engine].download_gb


# ── Loading ────────────────────────────────────────────────────────────────────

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
    _model = ENGINES[engine].load()
    _engine = engine
    print(f"  loaded     {(time.perf_counter() - t0) * 1000:.0f} ms", flush=True)

    t0 = time.perf_counter()
    for _ in ENGINES[engine].synth(_model, "Ready.", name, None):
        pass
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


def begin_switch():
    """Mark the model as not-ready while a different engine loads."""
    _ready.clear()


def is_ready() -> bool:
    return _ready.is_set()


def current_engine() -> str | None:
    return _engine


# ── Synthesis ──────────────────────────────────────────────────────────────────

def _job_prelude(engine: str, name: str):
    # The voice can change between requests (menu or settings window); a
    # cross-engine switch has to load here rather than mid-audio. Call
    # _do_ensure directly — we are already on the MLX thread.
    if _engine != engine or _model is None:
        _do_ensure(f"{engine}:{name}")


def generate(sentence: str) -> Speech:
    """Synthesize `sentence` whole with the configured voice. Thread-safe."""
    import numpy as np
    engine, name = split_voice()

    def job():
        _job_prelude(engine, name)
        pieces = list(ENGINES[engine].synth(_model, sentence, name, None))
        return np.concatenate(pieces) if pieces else np.zeros(0, np.float32)

    return Speech(_on_mlx_thread(job))


def supports_stream(engine: str | None = None) -> bool:
    """True when stream() beats generate() to the first sample.

    Kokoro synthesizes a whole sentence in ~a thirtieth of its duration, so
    there is nothing to stream around; the autoregressive models take
    seconds per block.
    """
    return ENGINES[engine or split_voice()[0]].streams


def block_chars(engine: str | None = None) -> int:
    """How much text the player may merge into one generation."""
    return ENGINES[engine or split_voice()[0]].block_chars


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
    global last_first_audio_ms
    engine, name = split_voice()
    chunks: queue.Queue = queue.Queue(maxsize=4)
    cancelled = threading.Event()
    finished = threading.Event()
    t0 = time.perf_counter()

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
            _job_prelude(engine, name)
            for piece in ENGINES[engine].synth(_model, sentence, name, stop):
                if abandoned() or not offer(piece):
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

    first = True
    try:
        while True:
            try:
                item = chunks.get(timeout=0.1)
            except queue.Empty:
                if finished.is_set() and chunks.empty():
                    return          # job done and everything drained
                continue
            if isinstance(item, BaseException):
                raise item
            if first:
                first = False
                last_first_audio_ms = (time.perf_counter() - t0) * 1000
            yield item
    finally:
        # Reached on GeneratorExit too, i.e. whenever the caller stops
        # iterating early — that is the signal to release the MLX thread.
        cancelled.set()
