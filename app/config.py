"""
Persistent config stored at ~/.config/aloud/config.json.
All other modules read voice/speed from here so menu changes take effect immediately.
"""

import json
from pathlib import Path

_CONFIG_PATH = Path.home() / ".config" / "aloud" / "config.json"

_DEFAULTS = {
    # "<engine>:<voice>" — see app/tts.py and app/engines.py.
    "voice":        "breeze:ava",
    "speed":        1.1,
    "hotkey_read":  "<ctrl>+<shift>+r",
    "hotkey_stop":  "<ctrl>+<shift>+.",
    "captions":     True,
    # Show what's being read in the Dynamic Island (a Live Activity, macOS 27.3+).
    "island":       True,
    # Qwen3-TTS only, not surfaced in the UI. The 1.7B model is the most
    # natural one that fits comfortably in RAM; swap in
    # "mlx-community/Qwen3-TTS-12Hz-0.6B-CustomVoice-4bit" to halve the
    # memory. qwen_language must name the language of the text being read
    # (Qwen3-TTS speakers are cross-lingual); qwen_instruct is a free-form
    # style direction such as "Read calmly, like an audiobook narrator."
    "qwen_model":    "",
    "qwen_language": "English",
    "qwen_instruct": "",
    # Sampling temperature. 0.9 is the model's own default; at 0.6 decoding
    # goes effectively greedy, so re-reading the same text sounds identical
    # (measured: byte-identical across runs) at some cost in liveliness.
    # It does NOT reduce pitch drift between separate generations — only
    # synthesizing more text per call does that, which player._merge_spans
    # handles.
    "qwen_temperature": 0.9,
    # Breeze TTS 2's sampling temperature (its own default). File-only.
    "breeze_temperature": 0.9,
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
    # Configs written before the engine split hold a bare Kokoro voice id.
    voice = _state.get("voice", "")
    if voice and ":" not in voice:
        _state["voice"] = f"kokoro:{voice}"
    return _state


def save():
    _CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    _CONFIG_PATH.write_text(json.dumps(_state, indent=2))


def get(key: str):
    return _state.get(key, _DEFAULTS.get(key))


def set(key: str, value):
    _state[key] = value
    save()
