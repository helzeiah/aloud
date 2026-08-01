"""
aloud — entry point.

BLIS_NUM_THREADS is set before anything imports thinc (Kokoro's G2P pulls in
spaCy, which pulls in thinc): its blis kernels segfault when they run
multi-threaded under our own threads. See CLAUDE.md.
"""

import os

os.environ.setdefault("BLIS_NUM_THREADS", "1")

import fcntl
import sys
import threading
from pathlib import Path

import rumps
from AppKit import NSApplication, NSApplicationActivationPolicyAccessory
from ApplicationServices import AXIsProcessTrustedWithOptions, kAXTrustedCheckOptionPrompt
from PyObjCTools import AppHelper

from app import capture, config, highlighter, hotkeys, player, tts
from app.menubar import AloudApp

_LOCK_PATH = Path.home() / ".config" / "aloud" / "app.lock"
_lock_handle = None

_app: "AloudApp | None" = None


def _ensure_single_instance() -> bool:
    """Hold an exclusive flock for the life of the process."""
    global _lock_handle
    _LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    _lock_handle = open(_LOCK_PATH, "w")
    try:
        fcntl.flock(_lock_handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def do_read():
    if not tts.is_ready():
        rumps.notification("aloud", "", "Still loading the voice model…", sound=False)
        return
    grabbed = capture.grab()
    if not grabbed.text:
        rumps.notification("aloud", "", "No text selected", sound=False)
        return
    print(f"read hotkey: captured {len(grabbed.text)} chars", flush=True)
    player.request(grabbed.text, grabbed.element, grabbed.base)


def do_stop():
    player.stop()


def apply_bindings():
    hotkeys.set_bindings({config.get("hotkey_read"): do_read,
                          config.get("hotkey_stop"): do_stop})


_ENGINE_NAMES = {tts.KOKORO: "Kokoro", tts.QWEN3: "Qwen3-TTS"}


def on_voice_change():
    """The picked voice may belong to the other engine — reload off-main so
    the menu stays responsive through a multi-GB first download."""
    engine, _ = tts.split_voice()
    if engine == tts.current_engine():
        return
    player.stop()
    tts.begin_switch()
    label = _ENGINE_NAMES.get(engine, engine)
    _app.set_loading(f"Loading {label}…" if tts.is_downloaded(engine)
                     else f"Downloading {label}…")
    threading.Thread(target=_load_model, daemon=True, name="model-load").start()


def _load_model():
    """The ~4 s model load, off the main thread so the menu bar appears now."""
    tts.load()
    tts.warmup()
    AppHelper.callAfter(_app.set_ready)


def main():
    global _app

    if not _ensure_single_instance():
        print("aloud is already running.", flush=True)
        sys.exit(0)

    config.load()

    NSApplication.sharedApplication().setActivationPolicy_(
        NSApplicationActivationPolicyAccessory)
    AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: True})

    player.init(on_start=lambda: AppHelper.callAfter(_app.set_speaking, True),
                on_done=lambda: (AppHelper.callAfter(_app.set_speaking, False),
                                 highlighter.hide()),
                on_sentence=highlighter.sentence,
                on_word=highlighter.word)

    _app = AloudApp(on_read=do_read, on_stop=do_stop,
                    restart_hotkeys_fn=apply_bindings,
                    on_voice_change=on_voice_change)
    _app.set_loading("Loading voice model…")

    threading.Thread(target=_load_model, daemon=True, name="model-load").start()

    apply_bindings()
    if not hotkeys.start():
        print("hotkey tap refused — grant Accessibility access", flush=True)

    _app.run()


if __name__ == "__main__":
    main()
