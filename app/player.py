"""
Playback on one permanent worker thread.

The hotkey callback must return immediately — it runs inside the event tap —
so a read is just a queue put. Each request carries its own stop Event, so a
new request can cancel the one in flight without racing it.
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
    for sentence in split_sentences(req.text):
        if req.stop.is_set():
            return
        audio = tts.generate(sentence).audio
        if req.stop.is_set():
            return
        sd.play(audio, tts.SR)
        sd.wait()
