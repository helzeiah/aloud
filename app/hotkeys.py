"""
Global hotkeys, via pynput.

Bindings are strings in pynput's format: "<ctrl>+<shift>+r".
"""

import threading

from pynput import keyboard

_listener: "keyboard.GlobalHotKeys | None" = None
_lock = threading.Lock()

_MOD_SYMBOLS = {"ctrl": "⌃", "alt": "⌥", "shift": "⇧", "cmd": "⌘"}


def set_bindings(bindings: dict):
    """(Re)start the listener with {binding_string: callback}."""
    global _listener
    with _lock:
        if _listener is not None:
            _listener.stop()
        _listener = keyboard.GlobalHotKeys(bindings)
        _listener.daemon = True
        _listener.start()


def stop():
    global _listener
    with _lock:
        if _listener is not None:
            _listener.stop()
            _listener = None


def pretty(binding: str) -> str:
    """"<ctrl>+<shift>+r" -> "⌃⇧R", for menu labels."""
    out = ""
    for part in binding.split("+"):
        part = part.strip().strip("<>").lower()
        if part in _MOD_SYMBOLS:
            out += _MOD_SYMBOLS[part]
        elif part == "period":
            out += "."
        else:
            out += part.upper()
    return out
