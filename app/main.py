"""
aloud — entry point.

BLIS_NUM_THREADS is set before anything imports thinc (Kokoro's G2P pulls in
spaCy, which pulls in thinc): its blis kernels segfault when they run
multi-threaded under our own threads. See CLAUDE.md.
"""

import os

os.environ.setdefault("BLIS_NUM_THREADS", "1")

import threading

import rumps
from AppKit import NSApplication, NSApplicationActivationPolicyAccessory
from ApplicationServices import AXIsProcessTrustedWithOptions, kAXTrustedCheckOptionPrompt
from PyObjCTools import AppHelper

from app import capture, config, hotkeys, overlay, player, tts
from app.menubar import AloudApp

_app: "AloudApp | None" = None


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


def _load_model():
    """The ~4 s model load, off the main thread so the menu bar appears now."""
    tts.load()
    tts.warmup()
    AppHelper.callAfter(_app.set_ready)


def main():
    global _app

    config.load()

    NSApplication.sharedApplication().setActivationPolicy_(
        NSApplicationActivationPolicyAccessory)
    AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: True})

    player.init(on_start=lambda: AppHelper.callAfter(_app.set_speaking, True),
                on_done=lambda: (AppHelper.callAfter(_app.set_speaking, False),
                                 overlay.hide()),
                on_sentence=lambda _el, words, _r: overlay.show_sentence(words),
                on_word=lambda _el, index, _r: overlay.highlight_word(index))

    _app = AloudApp(on_read=do_read, on_stop=do_stop)
    _app.set_loading("Loading voice model…")

    threading.Thread(target=_load_model, daemon=True, name="model-load").start()

    apply_bindings()
    if not hotkeys.start():
        print("hotkey tap refused — grant Accessibility access", flush=True)

    _app.run()


if __name__ == "__main__":
    main()
