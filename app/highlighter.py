"""
Highlight coordinator: decides per sentence between in-place highlighting
(when the source app reports word positions via AX) and the caption panel.

Runs on its own thread because AX geometry queries can be slow (tens of ms
in Word) — they must never run inside the player's audio write loop, where
they would both delay the highlight and starve the output stream. Events
coalesce: if the queue falls behind the speech, stale word events are
dropped and the highlight jumps to the newest one.
"""

import queue
import threading

from app import config, inplace, overlay

_q: queue.Queue = queue.Queue()
_started = False


def sentence(element, words: list[str], ranges: list[tuple[int, int]]):
    _ensure_thread()
    _q.put(("sentence", element, words, ranges))


def word(element, index: int, rng: tuple[int, int]):
    _ensure_thread()
    _q.put(("word", element, index, rng))


def hide():
    _ensure_thread()
    _q.put(("hide",))


def _ensure_thread():
    global _started
    if not _started:
        _started = True
        threading.Thread(target=_worker, daemon=True, name="highlighter").start()


def _drain_latest(first):
    """Coalesce: collapse a backlog into the most recent meaningful event.
    A later sentence/hide supersedes everything before it; consecutive word
    events keep only the newest."""
    latest = first
    while True:
        try:
            nxt = _q.get_nowait()
        except queue.Empty:
            return latest
        if nxt[0] in ("sentence", "hide") or latest[0] == "word":
            latest = nxt


def _worker():
    inplace_mode = False
    while True:
        event = _drain_latest(_q.get())
        kind = event[0]

        if kind == "hide":
            inplace.hide()
            overlay.hide()
            continue

        if not config.get("captions"):
            continue

        if kind == "sentence":
            _, element, words, ranges = event
            if element is not None and inplace.begin_sentence(element, ranges):
                inplace_mode = True
                overlay.hide()
            else:
                inplace_mode = False
                inplace.hide()
                overlay.show_sentence(words)

        elif kind == "word":
            _, element, index, rng = event
            if inplace_mode:
                inplace.word(element, index, rng)
            else:
                overlay.highlight_word(index)
