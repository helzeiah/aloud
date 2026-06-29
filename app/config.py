"""
Persistent config stored at ~/.config/aloud/config.json.
All other modules read voice/speed from here so menu changes take effect immediately.
"""

import json
from pathlib import Path

_CONFIG_PATH = Path.home() / ".config" / "aloud" / "config.json"

_DEFAULTS = {
    # Kokoro v1.0's only A-grade voice.
    "voice":        "af_heart",
    "speed":        1.1,
    "hotkey_read":  "<ctrl>+<shift>+r",
    "hotkey_stop":  "<ctrl>+<shift>+.",
    "captions":     True,
}

_state: dict = {}


def load() -> dict:
    global _state
    if _CONFIG_PATH.exists():
        try:
            _state = {**_DEFAULTS, **json.loads(_CONFIG_PATH.read_text())}
        except Exception:
            _state = dict(_DEFAULTS)
    else:
        _state = dict(_DEFAULTS)
    return _state


def save():
    _CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    _CONFIG_PATH.write_text(json.dumps(_state, indent=2))


def get(key: str):
    return _state.get(key, _DEFAULTS.get(key))


def set(key: str, value):
    _state[key] = value
    save()
