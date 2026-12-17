"""
Speech playback: one permanent worker thread, one request at a time.

Each request carries its own stop Event, so a new request can never race the
previous one: the old producer sees *its own* event set and exits, instead of
lingering and synthesizing concurrently (which crashed thinc/blis).

Audio goes through a single OutputStream per request (not sd.play per
sentence): opening a fresh CoreAudio stream into speech is what caused the
static burst at the start — the speaker amp wakes up *into* the audio. The
stream now opens once, plays a short lead-in of silence to absorb the wake
transient, and stays open across sentences (no inter-sentence pops). Each
clip gets a ~10ms fade-in/out to kill boundary clicks.

Warm-stream latency optimisation
---------------------------------
Opening a new OutputStream is cheap on a warm device (~40-150 ms) but can take
~3 s when AirPods are asleep (Bluetooth wake + A2DP renegotiation).  To avoid
paying that on every read:

1. Stream kept-warm between requests: after a request finishes the stream is
   NOT closed immediately.  A background idle-timer closes it after
   _IDLE_CLOSE_S seconds of silence.  Consecutive reads in a session reuse the
   already-open stream and start instantly.

2. Stream opened concurrently with synthesis: at the start of _speak() a
   "warm-up" thread opens / verifies the stream while the synth thread produces
   the first sentence.  On a cold device (~3 s wake) this hides most of the
   latency behind synthesis (~0.5 s); the worst visible delay falls from ~3.7 s
   to ~2.5 s.  On a warm device the stream is already alive (case 1) so the
   warm-up thread returns in < 5 ms.

3. Lead-in silence only on fresh opens: the 200 ms silence lead-in absorbs the
   amp wake transient.  When we reuse a warm stream the amp is already awake,
   so we skip the lead-in and start audio immediately.

4. Device-follow still works: before reusing the cached stream the warm-up
   thread calls _refresh_devices() + compares the current default device name
   against the one the cached stream was opened on.  If the device changed
   (e.g. AirPods connected) the old stream is closed and a new one opened on
   the new device.

After stop(), the cached stream is discarded.  The device is still warm
(was playing moments ago), so the next read's open costs only ~40-150 ms
instead of the ~3 s cold-device cost.  No background pre-warm thread is
started — that thread raced stream creation in _acquire_warm_stream and
produced invalid stream pointers (-9988 / -9986).

Constraints preserved
---------------------
- No static burst: lead-in silence on every fresh open.
- No mid-request underrun: gap_filler silence fed whenever synth falls behind.
- Stop is immediate: stream.abort() drops buffered audio on stop.
- AirPods not held forever: idle-close timer (_IDLE_CLOSE_S = 60 s).
- tts.generate() single-threaded: synthesis lock untouched.

Chunked writes give a sample-accurate playhead, used to fire per-word
callbacks for the caption overlay.

request(text) : interrupt current speech, speak text
stop()        : interrupt current speech

Controls (the Dynamic Island and the menu bar use these)
--------------------------------------------------------
pause() / resume() / toggle_pause()
    Pausing never stops the stream: the consumer fades out over 10 ms and
    then feeds silence until resumed, because an underrun would clip the
    next phoneme (see "No mid-request underrun" above). A paused read holds
    the MLX thread once the producer's queue is full.
skip(delta)
    -1 / +1 sentence. Implemented as a new request for the rest of the text
    from the target sentence, sharing the old one's _Session, so it reuses
    the proven preemption path instead of seeking inside a generation.
    Previous restarts the current sentence if it has played for > 2 s.
state(), level()
    "idle" | "playing" | "paused", and the smoothed loudness (0..1) of what
    is being written, for the menu bar animation.
add_listener(fn)
    fn(info) on start, sentence change, pause, resume and end, from the
    player thread; keep it quick. Sentence position inside a streamed block
    is estimated from a measured characters-per-second rate.
"""

import bisect
import itertools
import queue
import re
import threading
import time
import traceback

import numpy as np
import sounddevice as sd

from app import config, tts
from app.split import is_hard_break, split_spans

_WORD = re.compile(r"\S+")

_LEAD_IN_S = 0.20    # silence before first speech on a fresh open: amp wake transient lands here
_FADE_S = 0.010
_FADE_N = int(_FADE_S * 24000)   # tts.SR; module constant so produce() can hold back exactly one fade
_CHUNK = 1024        # ~43ms at 24kHz; granularity of stop checks + word timing
_IDLE_CLOSE_S = 60   # close the warm stream after this many seconds idle (AirPods battery / lock)

_q: "queue.Queue[_Request]" = queue.Queue()
_current: "_Request | None" = None
_lock = threading.Lock()
_on_start = None      # () -> None        audio started
_on_done = None       # () -> None        audio finished or was stopped
_on_sentence = None   # (element, words, ranges) -> None   sentence starts playing
_on_word = None       # (element, index, range) -> None    word `index` is being spoken
_listeners: list = []  # fn(info: dict), see add_listener()
_active: "_Request | None" = None   # the request _speak() is running, if any
_level = 0.0          # smoothed loudness of the audio being written, 0..1
_CPS = 16.0           # characters per second of speech at speed 1.0 (Breeze and Kokoro measure 15.8-16.2)

# ── Warm-stream state (guarded by _stream_lock) ──────────────────────────────
_stream_lock = threading.Lock()
_warm_stream: "sd.OutputStream | None" = None   # cached open stream, or None
_warm_device: "str | None" = None               # device name the stream is open on
_idle_timer: "threading.Timer | None" = None    # fires _close_idle_stream after inactivity
_streams_in_use = 0     # streams checked out by in-flight requests. Overlapping
                        # reads mean a stream can be playing while it is NOT in
                        # _warm_stream, and _refresh_devices() would invalidate it.

# Serializes sd._terminate()/_initialize() calls: two concurrent reinits
# (e.g. two requests racing on a device change) would crash PortAudio.
_reinit_lock = threading.Lock()


def _close_idle_stream():
    """Called by the idle timer.  Closes the cached stream if it is still open
    and no request is currently playing (i.e. nobody has grabbed the stream
    lock for writing)."""
    global _warm_stream, _warm_device, _idle_timer
    with _stream_lock:
        _idle_timer = None
        if _warm_stream is not None:
            try:
                _warm_stream.stop()
                _warm_stream.close()
            except Exception:
                pass
            _warm_stream = None
            _warm_device = None
            print("warm stream: idle-closed", flush=True)


def _cancel_idle_timer():
    """Cancel a pending idle-close.  Call with _stream_lock held."""
    global _idle_timer
    if _idle_timer is not None:
        _idle_timer.cancel()
        _idle_timer = None


def _arm_idle_timer():
    """Start (or restart) the idle-close countdown.  Call with _stream_lock held."""
    global _idle_timer
    if _idle_timer is not None:
        _idle_timer.cancel()
    _idle_timer = threading.Timer(_IDLE_CLOSE_S, _close_idle_stream)
    _idle_timer.daemon = True
    _idle_timer.start()


_session_ids = itertools.count(1)


class _Session:
    """One read as the listener sees it. Skipping starts a new _Request for
    the rest of the text but keeps the _Session, so the sentence count,
    elapsed time and the reading-rate estimate carry on."""
    __slots__ = ("id", "text", "spans", "total_chars", "speech_s", "rate_chars",
                 "rate_secs", "started")

    def __init__(self, text: str):
        self.id = next(_session_ids)
        self.text = text
        self.spans = split_spans(text)
        self.total_chars = (self.spans[-1][1] - self.spans[0][0]) if self.spans else 0
        self.speech_s = 0.0      # seconds of speech written by earlier requests of this read
        self.rate_chars = 0.0    # measured on finished units: chars and seconds of speech
        self.rate_secs = 0.0
        self.started = False     # "start" sent to listeners

    def rate(self) -> float:
        if self.rate_secs > 1.0:
            return self.rate_chars / self.rate_secs
        return _CPS * float(config.get("speed") or 1.0)


class _Request:
    __slots__ = ("text", "element", "base", "stop", "t_request", "paused",
                 "session", "char_base", "sentence_offset", "end_reason",
                 "spans", "now_local", "sentence_t")

    def __init__(self, text: str, element=None, base: int = 0, session=None,
                 char_base: int = 0, sentence_offset: int = 0):
        self.text = text
        self.element = element  # AX element the text came from (or None)
        self.base = base        # UTF-16 offset of text[0] within that element
        self.stop = threading.Event()
        self.t_request = time.perf_counter()   # timestamp of player.request() call
        self.paused = threading.Event()
        self.session = session or _Session(text)
        self.char_base = char_base              # text[0] is session.text[char_base]
        self.sentence_offset = sentence_offset  # spans[0] is session.spans[sentence_offset]
        self.end_reason = None   # "stop" | "replaced" | "skip"; None = ran to the end
        self.spans = None        # this request's sentence spans, set by _speak()
        self.now_local = 0       # index into self.spans of the sentence playing now
        self.sentence_t = 0.0    # speech seconds (session) when that sentence began


class _U16Tracker:
    """Incrementally convert Python string indices to UTF-16 offsets
    (AX text ranges are UTF-16 units). Indices must be queried in order."""

    def __init__(self, text: str):
        self._text = text
        self._py = 0
        self._u16 = 0

    def at(self, py_index: int) -> int:
        for c in self._text[self._py:py_index]:
            self._u16 += 2 if ord(c) > 0xFFFF else 1
        self._py = py_index
        return self._u16


def _u16len(s: str) -> int:
    return sum(2 if ord(c) > 0xFFFF else 1 for c in s)


def init(on_start=None, on_done=None, on_sentence=None, on_word=None):
    global _on_start, _on_done, _on_sentence, _on_word
    _on_start = on_start
    _on_done = on_done
    _on_sentence = on_sentence
    _on_word = on_word
    threading.Thread(target=_worker, daemon=True, name="player").start()


def request(text: str, element=None, base: int = 0):
    """Interrupt anything playing and read text."""
    global _current
    with _lock:
        if _current:
            _current.end_reason = _current.end_reason or "replaced"
            _current.stop.set()
        _current = _Request(text, element, base)
        _q.put(_current)


def stop():
    """Stop reading without starting anything new."""
    with _lock:
        if _current and not _current.stop.is_set():
            _current.end_reason = _current.end_reason or "stop"
            _current.stop.set()


def _live() -> "_Request | None":
    """The request that is (or is about to be) reading. Call with _lock."""
    r = _current
    return r if r is not None and not r.stop.is_set() else None


def pause():
    with _lock:
        r = _live()
        if r is not None:
            r.paused.set()


def resume():
    with _lock:
        r = _live()
        if r is not None:
            r.paused.clear()


def toggle_pause():
    with _lock:
        r = _live()
        if r is None:
            return
        if r.paused.is_set():
            r.paused.clear()
        else:
            r.paused.set()


def skip(delta: int) -> bool:
    """Jump `delta` sentences (-1 previous, +1 next). Previous restarts the
    current sentence instead once it has played for more than 2 seconds,
    as media players do. Next past the last sentence ends the read."""
    global _current
    with _lock:
        r = _live()
        if r is None or r.spans is None:
            return False
        local = r.now_local
        if delta < 0 and r.session.speech_s - r.sentence_t > 2.0 and _active is r:
            delta += 1                  # first press: back to this sentence's start
        target = max(0, local + delta)
        if target >= len(r.spans):
            r.end_reason = "stop"
            r.stop.set()
            return True
        start = r.spans[target][0]
        nxt = _Request(r.text[start:], r.element, r.base + _u16len(r.text[:start]),
                       session=r.session, char_base=r.char_base + start,
                       sentence_offset=r.sentence_offset + target)
        r.end_reason = "skip"
        r.stop.set()
        _current = nxt
        _q.put(nxt)
        return True


def state() -> str:
    """"idle", "playing" or "paused"."""
    r = _active
    if r is None or r.stop.is_set():
        return "idle"
    return "paused" if r.paused.is_set() else "playing"


def level() -> float:
    """Smoothed loudness (0..1) of the audio being written right now."""
    return _level if _active is not None else 0.0


def add_listener(fn):
    """fn(info) with info = {event, session, index (1-based), total, sentence,
    elapsed, remaining, progress (0..1), paused}. event is one of start,
    sentence, pause, resume, end (ran out of text), stop, replaced."""
    _listeners.append(fn)


def _emit(event: str, req: "_Request", index: int | None = None,
          position: float | None = None):
    if not _listeners:
        return
    s = req.session
    if index is None:
        index = req.sentence_offset + req.now_local
    if position is None:   # chars into the session's text
        position = req.char_base + (req.spans[req.now_local][0] if req.spans else 0)
    done = max(0.0, min(float(s.total_chars), position - (s.spans[0][0] if s.spans else 0)))
    if event == "end":
        done = float(s.total_chars)
    sentence = ""
    if 0 <= index < len(s.spans):
        a, b = s.spans[index]
        sentence = " ".join(s.text[a:b].split())
    info = {
        "event": event, "session": s.id,
        "index": min(index, max(len(s.spans) - 1, 0)) + 1, "total": len(s.spans),
        "sentence": sentence, "elapsed": s.speech_s,
        "remaining": max(0.0, (s.total_chars - done) / s.rate()),
        "progress": done / s.total_chars if s.total_chars else 1.0,
        "paused": req.paused.is_set(),
    }
    for fn in list(_listeners):
        try:
            fn(info)
        except Exception:
            traceback.print_exc()


def _put_or_abort(audio_q: queue.Queue, item, stop_evt: threading.Event) -> bool:
    """Blocking put that gives up when the request is cancelled."""
    while not stop_evt.is_set():
        try:
            audio_q.put(item, timeout=0.1)
            return True
        except queue.Full:
            pass
    return False


def _refresh_devices():
    """Re-snapshot the device list so this request uses the CURRENT default
    output. PortAudio resolves the default device at init and never follows
    macOS changes — connect AirPods and audio would stay on the speakers.
    Runs while the first sentence synthesizes, so the cost is hidden.

    Serialized behind _reinit_lock: concurrent reinits (e.g. two requests
    racing on a device change) would crash PortAudio."""
    with _reinit_lock:
        try:
            sd._terminate()
            sd._initialize()
        except Exception as e:
            print(f"PortAudio reinit failed: {e}", flush=True)


def _current_default_device_name() -> str:
    """Return the current PortAudio default output device name.

    Does NOT call _refresh_devices() / sd._terminate() — safe to call with an
    open stream alive.  Returns "" on error (treated as "unknown, assume same")."""
    try:
        # sd.query_devices uses PortAudio's already-initialized list; no reinit.
        return sd.query_devices(kind="output")["name"]
    except Exception:
        return ""


def _open_stream():
    """Open the output stream, surviving audio-device changes.

    Belt-and-suspenders for _refresh_devices(): if the snapshot is somehow
    stale anyway (device vanished mid-request), opening fails with
    -9986/invalid-property until PortAudio is reinitialized.

    All PortAudio reinit (terminate+initialize) goes through _refresh_devices()
    which holds _reinit_lock — so concurrent open attempts never both call
    terminate/initialize, which would crash PortAudio."""
    for attempt in range(3):
        try:
            kwargs = dict(samplerate=tts.SR, channels=1, dtype="float32")
            if attempt == 0:
                kwargs["latency"] = "low"
            stream = sd.OutputStream(**kwargs)
            stream.start()
            return stream
        except sd.PortAudioError:
            if attempt == 2:
                raise
            print("audio device changed — reinitializing PortAudio", flush=True)
            _refresh_devices()


def _acquire_warm_stream() -> "tuple[sd.OutputStream, bool]":
    """Return (stream, is_fresh) for the current request.

    Checks whether the cached warm stream is still open and on the correct
    device.  If yes, cancels the idle-close timer and returns it with
    is_fresh=False (no lead-in needed — amp already awake).  If not, opens a
    new stream (is_fresh=True — caller must write lead-in silence).

    Device-follow strategy
    ----------------------
    PortAudio resolves the default output device at _initialize() time and
    NEVER follows macOS changes while streams are open.  _refresh_devices()
    (sd._terminate + sd._initialize) updates its snapshot — but DESTROYS all
    open stream pointers in the process.  So:

    • If we have a warm stream: query the current device name WITHOUT reinit
      (sd.query_devices is safe with open streams).  If the device is the same
      as when the stream was opened, reuse it — no reinit, near-zero cost.
      If the device changed, close the warm stream FIRST, then reinit, then
      open a fresh stream on the new device.

    • If no warm stream: _refresh_devices() is safe (no open streams to kill),
      then open fresh."""
    global _warm_stream, _warm_device, _streams_in_use

    with _stream_lock:
        _cancel_idle_timer()

        if _warm_stream is not None:
            # Query device name WITHOUT reinit — safe with an open stream.
            current_device = _current_default_device_name()
            device_changed = bool(current_device) and _warm_device != current_device

            # Also check the stream is still in a usable state.
            try:
                still_active = _warm_stream.active
            except Exception:
                still_active = False

            if device_changed:
                print(f"warm stream: device changed ({_warm_device!r} → {current_device!r}), reopening",
                      flush=True)
                try:
                    _warm_stream.abort()
                    _warm_stream.close()
                except Exception:
                    pass
                _warm_stream = None
                _warm_device = None
                # Now safe to reinit — no open streams.
                _refresh_devices()
            elif not still_active:
                # Stream went inactive (e.g. device removed while idle).
                print("warm stream: no longer active, reopening", flush=True)
                try:
                    _warm_stream.close()
                except Exception:
                    pass
                _warm_stream = None
                _warm_device = None
                _refresh_devices()
            else:
                # Reuse: amp already awake, no lead-in needed.  Don't reinit —
                # that would destroy this very stream.
                #
                # Check it OUT of the cache: a second read arriving while the
                # first still plays would otherwise be handed this same
                # object, and whichever request ends first closes it under
                # the other ("Stream is stopped", PaErrorCode -9983).
                owned, _warm_stream = _warm_stream, None
                _streams_in_use += 1
                return owned, False

        else:
            # No cached stream — reinit PortAudio to pick up AirPods etc.
            # Only safe while nothing else holds an open stream: the reinit
            # destroys every open stream pointer, and a checked-out stream is
            # not in _warm_stream to be seen here.
            if _streams_in_use == 0:
                _refresh_devices()

        # Open a fresh stream; amp may be cold → caller adds lead-in silence.
        current_device = _current_default_device_name()
        stream = _open_stream()
        _warm_device = current_device
        _streams_in_use += 1      # owned by the caller until it is returned
        return stream, True


def _return_warm_stream(stream: "sd.OutputStream", aborted: bool):
    """Called after a request finishes (or is stopped).

    If the stream was NOT aborted it is still alive and can be reused.
    Arm the idle-close timer so we don't hold AirPods open forever.
    If the stream WAS aborted (stop() was called) it is dead — close it and
    clear the cache.  We do NOT pre-warm a new stream in the background: the
    audio device is still warm (it was playing moments ago), so the next read's
    _acquire_warm_stream() will open in ~40-150 ms — not the ~3 s cold cost.
    Spawning a background open would race _acquire_warm_stream on stream
    creation and can produce an invalid stream pointer (-9988)."""
    global _warm_stream, _warm_device, _streams_in_use

    with _stream_lock:
        _streams_in_use = max(0, _streams_in_use - 1)
        if aborted:
            # stream.abort() drops buffered audio and leaves the stream in a
            # stopped-but-not-closed state; it cannot be restarted reliably.
            # Close it and leave _warm_stream=None.  The next request opens
            # fresh; the device is still warm so the open is fast (~40-150 ms).
            try:
                stream.close()
            except Exception:
                pass
            _warm_stream = None
            _warm_device = None
        elif _warm_stream is None:
            # Request finished naturally; stream is still running (silence
            # draining through PortAudio's buffers).  Keep it open.
            _warm_stream = stream
            _arm_idle_timer()
        else:
            # Another request already cached a stream while this one was
            # playing (overlapping reads). Keep one, close the spare rather
            # than leaking the device.
            try:
                stream.close()
            except Exception:
                pass


def _condition(audio: np.ndarray, fade_in: bool = True,
               fade_out: bool = True) -> np.ndarray:
    """float32, clipped to [-1, 1], short fade-in/out against boundary clicks.

    Streamed pieces of one sentence are contiguous samples, so only the
    sentence's real edges get faded — fading every piece would put an
    audible dip wherever the synthesizer happened to break.
    """
    audio = np.array(audio, dtype=np.float32, copy=True)
    np.clip(audio, -1.0, 1.0, out=audio)
    fade = min(int(_FADE_S * tts.SR), len(audio) // 2)
    if fade > 0:
        if fade_in:
            audio[:fade] *= np.linspace(0.0, 1.0, fade, dtype=np.float32)
        if fade_out:
            audio[-fade:] *= np.linspace(1.0, 0.0, fade, dtype=np.float32)
    return audio


def _word_starts(words: list[str], n_samples: int) -> list[int]:
    """Estimated start sample of each word: proportional to character count
    plus a constant per-word overhead (pauses, short words)."""
    weights = [len(w) + 2.0 for w in words]
    total = sum(weights)
    starts, acc = [], 0.0
    for w in weights:
        starts.append(int(n_samples * acc / total))
        acc += w
    return starts


def _worker():
    global _active, _level
    while True:
        req = _q.get()
        if req.stop.is_set():
            continue
        if _on_start:
            _on_start()
        _active = req
        try:
            _speak(req)
        except Exception as e:
            traceback.print_exc()
            print(f"playback error: {e}", flush=True)
        finally:
            with _lock:
                if req is _current:
                    req.stop.set()
                reason = req.end_reason or "end"
            _active = None
            _level = 0.0
            if reason != "skip" and req.session.started:
                _emit(reason, req)
            if _on_done:
                _on_done()


def _merge_spans(text: str, spans: list, limit: int) -> list:
    """Group sentence spans into larger synthesis units.

    `limit` is per engine (tts.block_chars(): 500–700 characters, ~30–45 s
    of speech, inside every model's token budget).

    An autoregressive model re-derives the speaker's register on every call,
    so synthesizing sentence by sentence makes pitch wander between them —
    measured at 33.6 Hz mean drift across a paragraph, versus 11.8 Hz when
    the same paragraph is one generation. Splitting per sentence only ever
    existed to get audio started sooner, and streaming does that now, so the
    units can be as large as the model comfortably handles.

    Paragraph breaks stay hard boundaries: a new paragraph deserves a fresh
    start, and split_spans() already treats them that way. A bare newline is
    not one — hard-wrapped text (PDF copy-paste) has them mid-sentence.
    """
    blocks: list[tuple[int, int]] = []
    for start, end in spans:
        if blocks:
            block_start, block_end = blocks[-1]
            if (end - block_start <= limit
                    and not is_hard_break(text, block_end, start)):
                blocks[-1] = (block_start, end)
                continue
        blocks.append((start, end))
    return blocks


class _Piece:
    """One unit of audio for the consumer: a whole sentence, or a streamed
    piece of one. `words` is set only on the piece that opens a sentence.
    `unit` is the (start, end) of the text it belongs to, on every piece."""
    __slots__ = ("words", "ranges", "audio", "fade_in", "fade_out", "unit")

    def __init__(self, words, ranges, audio, fade_in, fade_out, unit=None):
        self.words = words
        self.ranges = ranges
        self.audio = audio
        self.fade_in = fade_in
        self.fade_out = fade_out
        self.unit = unit


class _Playhead:
    """Where in the text the audio being written is, for the listeners.

    Non-streamed units are one sentence of known length, so the sentence is
    exact. A streamed unit (several sentences, one generation) has no length
    until it ends, so the position inside it comes from a reading rate
    measured on the units already finished."""

    def __init__(self, req: _Request):
        self.req = req
        self.starts = [a for a, _ in req.spans]
        self.unit = None
        self.unit_samples = 0
        self.unit_known = None   # total samples, when the unit came whole
        self.announced = False   # this request has told the listeners where it is

    def begin(self, piece: "_Piece", n_samples: int):
        if piece.words is not None:
            self.unit = piece.unit
            self.unit_samples = 0
            self.unit_known = n_samples if piece.fade_out else None

    def advance(self, n: int):
        req, s = self.req, self.req.session
        self.unit_samples += n
        s.speech_s += n / tts.SR
        if self.unit is None:
            return
        a, b = self.unit
        if self.unit_known:
            frac = self.unit_samples / self.unit_known
        else:
            expect = (b - a) / s.rate() * tts.SR
            frac = self.unit_samples / expect if expect else 1.0
        pos = a + min(1.0, frac) * (b - a)
        first = bisect.bisect_right(self.starts, a) - 1
        local = max(first, min(len(self.starts) - 1, bisect.bisect_right(self.starts, pos) - 1))
        if not s.started:
            event = "start"
            s.started = True
        elif not self.announced or local != req.now_local:
            event = "sentence"      # also a skip's first audio: same read, new place
        else:
            return
        self.announced = True
        req.now_local = local
        req.sentence_t = s.speech_s
        _emit(event, req, position=req.char_base + pos)

    def finish_unit(self):
        if self.unit is not None and self.unit_samples:
            s = self.req.session
            s.rate_chars += self.unit[1] - self.unit[0]
            s.rate_secs += self.unit_samples / tts.SR


def _speak(req: _Request):
    spans = split_spans(req.text)
    if not spans:
        return
    req.spans = spans
    head = _Playhead(req)

    # Producer-consumer: synthesize sentence N+1 while N is playing.
    audio_q: queue.Queue = queue.Queue(maxsize=2)

    def produce():
        tracker = _U16Tracker(req.text)
        streaming = tts.supports_stream()
        units = _merge_spans(req.text, spans, tts.block_chars()) if streaming else spans
        try:
            for start, end in units:
                if req.stop.is_set():
                    return
                matches = list(_WORD.finditer(req.text[start:end]))
                if not matches:
                    continue
                words = [m.group() for m in matches]
                ranges = [(req.base + tracker.at(start + m.start()), _u16len(m.group()))
                          for m in matches]
                sentence = " ".join(words)

                if not streaming:
                    result = tts.generate(sentence)
                    if not _put_or_abort(audio_q, _Piece(words, ranges, result.audio,
                                                         True, True, (start, end)), req.stop):
                        return
                    continue

                # One generation delivered in pieces: playback starts on the
                # first piece instead of waiting out the whole sentence, and
                # the prosody is identical to the unstreamed call because it
                # *is* the same call. Only the first piece carries the words,
                # so the sentence is announced once.
                #
                # The closing fade needs to land on the sentence's last
                # samples, which we only recognise once the stream ends — so
                # hold back exactly one fade's worth (10 ms) and no more.
                # Holding back a whole piece instead would delay first audio
                # until the second piece was ready, defeating the point.
                carry = np.zeros(0, dtype=np.float32)
                first = True
                for piece in tts.stream(sentence, req.stop):
                    buf = np.concatenate([carry, piece]) if carry.size else piece
                    if len(buf) <= _FADE_N:
                        carry = buf
                        continue
                    send, carry = buf[:-_FADE_N], buf[-_FADE_N:]
                    if not _put_or_abort(audio_q, _Piece(words if first else None,
                                                        ranges, send, first, False,
                                                        (start, end)),
                                         req.stop):
                        return
                    first = False
                if carry.size and not _put_or_abort(
                        audio_q, _Piece(words if first else None, ranges,
                                        carry, first, True, (start, end)), req.stop):
                    return
        finally:
            _put_or_abort(audio_q, None, req.stop)

    threading.Thread(target=produce, daemon=True, name="synth").start()

    # Concurrently acquire the output stream while the synth thread produces
    # the first sentence.  On a warm device this returns in < 5 ms (the stream
    # is already open from the previous request).  On a cold AirPods device the
    # ~3 s Bluetooth wake now overlaps with synthesis (~0.5 s) instead of
    # following it, cutting worst-case latency by ~0.5 s.
    #
    # _acquire_warm_stream() also calls _refresh_devices() so device-follow
    # (AirPods / speaker switches) still works on every request.
    stream_result: "list[tuple[sd.OutputStream, bool] | Exception]" = []

    def open_stream_async():
        try:
            stream_result.append(_acquire_warm_stream())
        except Exception as e:
            stream_result.append(e)

    stream_thread = threading.Thread(target=open_stream_async, daemon=True, name="stream-open")
    stream_thread.start()

    # The stream must NEVER underrun while a request is active: after an
    # underrun, PortAudio "catches up" by swallowing the start of the next
    # write, audibly clipping the first phoneme. Long sentences synthesize
    # for seconds, so (a) don't even start writing until the first audio is
    # ready and the stream is open, and (b) feed silence whenever the
    # synthesizer falls behind.
    gap_filler = np.zeros(1200, dtype=np.float32)  # 50ms

    stream: "sd.OutputStream | None" = None
    stream_is_fresh = False   # True → write lead-in silence before first audio
    aborted = False
    try:
        first = True
        while not req.stop.is_set():
            try:
                item = audio_q.get(timeout=0.04)
            except queue.Empty:
                if stream is not None:
                    if req.paused.is_set():
                        _hold_paused(req, stream, gap_filler)
                    else:
                        stream.write(gap_filler)
                        _settle_level(0.0)
                continue
            if item is None:
                break

            if first:
                first = False
                # Wait for the stream to be ready (should already be, or close
                # to it — synthesis takes ~0.5 s and stream open takes ~5 ms
                # warm / ~3 s cold, so worst case we wait here on cold device).
                stream_thread.join()
                result = stream_result[0] if stream_result else RuntimeError("no stream result")
                if isinstance(result, Exception):
                    raise result
                stream, stream_is_fresh = result

                if stream_is_fresh:
                    # Lead-in silence: the speaker amp's wake-up crackle happens
                    # here, not over the first words.  Only needed on fresh opens
                    # (warm-stream reuse means the amp is already awake).
                    stream.write(np.zeros(int(_LEAD_IN_S * tts.SR), dtype=np.float32))

                t_audible = (time.perf_counter() - req.t_request) * 1000
                warm_label = "reused" if not stream_is_fresh else "fresh"
                print(f"  request→audible {t_audible:.0f} ms  (stream: {warm_label})",
                      flush=True)

            _play_piece(req, stream, item,
                        _condition(item.audio, item.fade_in, item.fade_out), head)
    finally:
        aborted = req.stop.is_set()
        if stream is not None:
            if aborted:
                stream.abort()  # drop buffered audio: stop is immediate
            _return_warm_stream(stream, aborted)
        else:
            # Stream was never assigned (request stopped before first audio).
            # The open-stream thread may still be running.  Let it finish and
            # hand its stream back for the next request — we do NOT abort it
            # since no audio was written.  Streams are checked out of the
            # cache now, so this one is ours to return; dropping it here would
            # leak the device open and leave _streams_in_use stuck above zero,
            # which permanently suppresses _refresh_devices() (device-follow).
            stream_thread.join(timeout=5)
            opened = stream_result[0] if stream_result else None
            if opened is not None and not isinstance(opened, Exception):
                _return_warm_stream(opened[0], aborted=False)


def _settle_level(target: float):
    """Fast attack, slow release, so the menu bar's bars breathe with the voice."""
    global _level
    _level = target if target > _level else _level * 0.8 + target * 0.2


def _hold_paused(req: _Request, stream, silence: np.ndarray):
    """Feed silence while paused: the stream must not underrun (CLAUDE.md)."""
    _settle_level(0.0)
    _emit("pause", req)
    while req.paused.is_set() and not req.stop.is_set():
        stream.write(silence)
        _settle_level(0.0)
    if not req.stop.is_set():
        _emit("resume", req)


def _play_piece(req: _Request, stream, piece: "_Piece", audio: np.ndarray,
                head: "_Playhead | None" = None):
    """Write one piece, firing highlight callbacks when it opens a sentence.

    Per-word callbacks need the sentence's total length to place words in
    time, which a streamed piece doesn't know — the sentence is announced,
    but words only advance for whole-sentence pieces (Kokoro).
    """
    words, ranges = piece.words, piece.ranges
    if words is not None and _on_sentence:
        _on_sentence(req.element, words, ranges)
    if head is not None:
        head.begin(piece, len(audio))

    whole_sentence = words is not None and piece.fade_out
    starts = _word_starts(words, len(audio)) if whole_sentence else []

    latency_samples = int((stream.latency or 0.05) * tts.SR)
    silence = np.zeros(1200, dtype=np.float32)
    next_word = 0
    written = 0
    fade_back_in = False
    while written < len(audio):
        if req.stop.is_set():
            return
        if req.paused.is_set():
            # Fade out over 10 ms rather than cutting mid-waveform (a click),
            # then hold with silence; fade back in on resume.
            n = min(_FADE_N, len(audio) - written)
            if n:
                stream.write(np.ascontiguousarray(
                    audio[written:written + n] * np.linspace(1.0, 0.0, n, dtype=np.float32)))
                written += n
                if head is not None:
                    head.advance(n)
            _hold_paused(req, stream, silence)
            fade_back_in = True
            continue
        chunk = audio[written:written + _CHUNK]
        if fade_back_in:
            chunk = chunk.copy()
            m = min(_FADE_N, len(chunk))
            chunk[:m] *= np.linspace(0.0, 1.0, m, dtype=np.float32)
            fade_back_in = False
        stream.write(np.ascontiguousarray(chunk))
        written += len(chunk)
        _settle_level(min(1.0, float(np.sqrt(np.mean(chunk * chunk))) * 6.0))
        if head is not None:
            head.advance(len(chunk))
        if _on_word and starts:
            audible = written - latency_samples
            while next_word < len(starts) and starts[next_word] <= audible:
                _on_word(req.element, next_word, ranges[next_word])
                next_word += 1
    if head is not None and piece.fade_out:
        head.finish_unit()
