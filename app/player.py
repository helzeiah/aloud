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
"""

import queue
import threading
import traceback

import sounddevice as sd

from app import tts
from app.split import split_sentences

_q: "queue.Queue[_Request]" = queue.Queue()
_current: "_Request | None" = None
_lock = threading.Lock()
_on_start = None
_on_done = None


class _Request:
    __slots__ = ("text", "stop")

    def __init__(self, text: str):
        self.text = text
        self.stop = threading.Event()


def init(on_start=None, on_done=None):
    global _on_start, _on_done
    _on_start, _on_done = on_start, on_done
    threading.Thread(target=_worker, daemon=True, name="player").start()


def request(text: str):
    """Speak `text`, cancelling whatever is playing now."""
    global _current
    with _lock:
        if _current is not None:
            _current.stop.set()
        _current = _Request(text)
    sd.stop()
    _q.put(_current)


def stop():
    global _current
    with _lock:
        if _current is not None:
            _current.stop.set()
            _current = None
    sd.stop()


def _put_or_abort(audio_q: queue.Queue, item, stop_evt: threading.Event) -> bool:
    """Blocking put that gives up when the request is cancelled."""
    while not stop_evt.is_set():
        try:
            audio_q.put(item, timeout=0.1)
            return True
        except queue.Full:
            pass
    return False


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
            if _on_done:
                _on_done()


def _speak(req: "_Request"):
    sentences = split_sentences(req.text)
    if not sentences:
        return

    audio_q: queue.Queue = queue.Queue(maxsize=2)

    def produce():
        try:
            for sentence in sentences:
                if req.stop.is_set():
                    return
                audio = tts.generate(sentence).audio
                if not _put_or_abort(audio_q, audio, req.stop):
                    return
        finally:
            _put_or_abort(audio_q, None, req.stop)

    threading.Thread(target=produce, daemon=True, name="synth").start()

    while not req.stop.is_set():
        audio = audio_q.get()
        if audio is None:
            return
        sd.play(audio, tts.SR)
        sd.wait()
