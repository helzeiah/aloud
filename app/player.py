"""
Playback on one permanent worker thread, one sentence ahead of itself.

The hotkey callback must return immediately — it runs inside the event tap —
so a read is just a queue put. Each request carries its own stop Event, so a
new request can cancel the one in flight without racing it.

Sentence N+1 is synthesized while sentence N plays (producer-consumer over a
bounded queue). Kokoro's real-time factor is ~0.09, so from the second
sentence on the producer is always waiting on the consumer and playback is
gapless; synthesizing one sentence at a time left an audible hole between
every pair.

Audio goes out in small chunks rather than one blocking sd.play(), which
gives a sample-accurate playhead: the word the listener is hearing right now
is whatever the write cursor has reached. That is what drives highlighting,
and it is also how a stop takes effect within a chunk instead of at the end
of the sentence.
"""

import queue
import re
import threading
import time
import traceback

import numpy as np
import sounddevice as sd

from app import tts
from app.split import split_spans

_WORD = re.compile(r"\S+")

_LEAD_IN_S = 0.20    # silence before first speech: the amp wake transient lands here
_FADE_S = 0.010
_CHUNK = 1024        # ~43ms at 24kHz; granularity of stop checks + word timing

_q: "queue.Queue[_Request]" = queue.Queue()
_current: "_Request | None" = None
_lock = threading.Lock()
_on_start = None      # () -> None        audio started
_on_done = None       # () -> None        audio finished or was stopped
_on_sentence = None   # (element, words, ranges) -> None   sentence starts playing
_on_word = None       # (element, index, range) -> None    word `index` is being spoken


class _Request:
    __slots__ = ("text", "element", "base", "stop")

    def __init__(self, text: str, element=None, base: int = 0):
        self.text = text
        self.element = element  # AX element the text came from (or None)
        self.base = base        # UTF-16 offset of text[0] within that element
        self.stop = threading.Event()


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
            _current.stop.set()
        _current = _Request(text, element, base)
        _q.put(_current)


def stop():
    """Stop reading without starting anything new."""
    with _lock:
        if _current:
            _current.stop.set()


def _put_or_abort(audio_q: queue.Queue, item, stop_evt: threading.Event) -> bool:
    """Blocking put that gives up when the request is cancelled."""
    while not stop_evt.is_set():
        try:
            audio_q.put(item, timeout=0.1)
            return True
        except queue.Full:
            pass
    return False


def _condition(audio: np.ndarray) -> np.ndarray:
    """float32, clipped to [-1, 1], short fade-in/out against boundary clicks."""
    audio = np.array(audio, dtype=np.float32, copy=True)
    np.clip(audio, -1.0, 1.0, out=audio)
    fade = min(int(_FADE_S * tts.SR), len(audio) // 2)
    if fade > 0:
        audio[:fade] *= np.linspace(0.0, 1.0, fade, dtype=np.float32)
        audio[-fade:] *= np.linspace(1.0, 0.0, fade, dtype=np.float32)
    return audio


def _word_starts(words: list[str], n_samples: int) -> list[int]:
    """Estimated start sample of each word: proportional to character count
    plus a constant per-word overhead (pauses, short words). Kokoro doesn't
    expose per-word durations, so this is the best we can do."""
    weights = [len(w) + 2.0 for w in words]
    total = sum(weights)
    starts, acc = [], 0.0
    for w in weights:
        starts.append(int(n_samples * acc / total))
        acc += w
    return starts


def _worker():
    while True:
        req = _q.get()
        if req.stop.is_set():
            continue
        if _on_start:
            _on_start()
        try:
            _speak(req)
        except Exception as e:
            traceback.print_exc()
            print(f"playback error: {e}", flush=True)
        finally:
            with _lock:
                if req is _current:
                    req.stop.set()
            if _on_done:
                _on_done()


class _Sentence:
    """One unit of audio for the consumer, with the ranges its words occupy
    in the source document."""
    __slots__ = ("words", "ranges", "audio")

    def __init__(self, words, ranges, audio):
        self.words = words
        self.ranges = ranges
        self.audio = audio


def _speak(req: "_Request"):
    spans = split_spans(req.text)
    if not spans:
        return

    audio_q: queue.Queue = queue.Queue(maxsize=2)

    def produce():
        tracker = _U16Tracker(req.text)
        try:
            for start, end in spans:
                if req.stop.is_set():
                    return
                matches = list(_WORD.finditer(req.text[start:end]))
                if not matches:
                    continue
                words = [m.group() for m in matches]
                ranges = [(req.base + tracker.at(start + m.start()), _u16len(m.group()))
                          for m in matches]
                sentence = " ".join(words)
                audio = tts.generate(sentence).audio
                if not _put_or_abort(audio_q, _Sentence(words, ranges, audio), req.stop):
                    return
        finally:
            _put_or_abort(audio_q, None, req.stop)

    threading.Thread(target=produce, daemon=True, name="synth").start()

    stream = sd.OutputStream(samplerate=tts.SR, channels=1, dtype="float32",
                             latency="low")
    stream.start()
    # Bluetooth speakers and headphones wake their amp on the first sample;
    # without this the first phoneme is what gets chewed up.
    stream.write(np.zeros(int(_LEAD_IN_S * tts.SR), dtype=np.float32))
    try:
        while not req.stop.is_set():
            item = audio_q.get()
            if item is None:
                return
            _play_sentence(req, stream, item)
    finally:
        try:
            stream.stop()
            stream.close()
        except Exception:
            pass


def _play_sentence(req: "_Request", stream, sentence: "_Sentence"):
    """Write one sentence in chunks, reporting each word as the playhead
    reaches it."""
    audio = _condition(sentence.audio)
    starts = _word_starts(sentence.words, len(audio))

    if _on_sentence:
        _on_sentence(req.element, sentence.words, sentence.ranges)

    next_word = 0
    for i in range(0, len(audio), _CHUNK):
        if req.stop.is_set():
            return
        while next_word < len(starts) and starts[next_word] <= i:
            if _on_word:
                _on_word(req.element, next_word, sentence.ranges[next_word])
            next_word += 1
        stream.write(audio[i:i + _CHUNK])
