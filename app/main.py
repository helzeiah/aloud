"""
Entry point.

Startup order matters:
  1. BLIS_NUM_THREADS=1 before anything imports thinc/blis (misaki's G2P uses
     spaCy internally; multithreaded blis segfaults on Apple Silicon).
  2. Menu bar appears immediately; the ~4s model load happens on a background
     thread so launch feels instant. Read/Stop enable when the model is warm.
  3. All UI mutations from worker threads go through AppHelper.callAfter.
"""

import os

os.environ.setdefault("BLIS_NUM_THREADS", "1")

import fcntl
import subprocess
import sys
import threading
from pathlib import Path

import rumps
from AppKit import NSApplication, NSApplicationActivationPolicyAccessory
from ApplicationServices import AXIsProcessTrustedWithOptions, kAXTrustedCheckOptionPrompt
from Foundation import NSDistributedNotificationCenter, NSObject
from PyObjCTools import AppHelper

from app import capture, config, highlighter, hotkeys, island, login, player, settings, tts
from app.menubar import AloudApp

_SHOW_SETTINGS_NOTE = "com.helzeiah.aloud.showSettings"

_LOCK_PATH = Path.home() / ".config" / "aloud" / "app.lock"
_lock_file = None  # held open for the process lifetime

_app: AloudApp | None = None


def _ensure_single_instance() -> bool:
    global _lock_file
    _LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    _lock_file = open(_LOCK_PATH, "w")
    try:
        fcntl.flock(_lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


# ── Actions (shared by hotkeys and menu) ───────────────────────────────────────

def do_read():
    if not tts.is_ready():
        rumps.notification("aloud", "", "Still loading the voice model…", sound=False)
        return
    cap = capture.grab()
    print(f"read hotkey: captured {len(cap.text)} chars "
          f"(ax={'yes' if cap.element is not None else 'no'})", flush=True)
    if cap.text.strip():
        player.request(cap.text, cap.element, cap.base)
    else:
        rumps.notification("aloud", "", "No text selected", sound=False)


def do_stop():
    player.stop()


def apply_bindings():
    hotkeys.set_bindings({
        config.get("hotkey_read"): do_read,
        config.get("hotkey_stop"): do_stop,
    })


# ── aloud:// URLs (Dynamic Island) ─────────────────────────────────────────────
# The island's buttons are links (App Intents need an Apple developer team):
#   aloud://toggle | pause | resume | prev | next | stop | island
# plus aloud://read?text=… to read any text, for scripts and Shortcuts.
# Opening a link brings aloud forward; island.hand_back() returns the focus.

_GURL = int.from_bytes(b"GURL", "big")        # kInternetEventClass == kAEGetURL
_DIRECT_OBJECT = int.from_bytes(b"----", "big")
_url_handler = None


def handle_url(url: str):
    from urllib.parse import parse_qs, urlparse
    u = urlparse(url)
    action = (u.netloc or u.path.lstrip("/")).lower()
    print(f"url: {action}", flush=True)
    if action == "read":
        text = parse_qs(u.query).get("text", [""])[0]
        if not tts.is_ready():
            rumps.notification("aloud", "", "Still loading the voice model…", sound=False)
        elif text.strip():
            player.request(text)
    elif action == "toggle":
        player.toggle_pause()
    elif action == "pause":
        player.pause()
    elif action == "resume":
        player.resume()
    elif action in ("prev", "previous"):
        player.skip(-1)
    elif action == "next":
        player.skip(+1)
    elif action == "stop":
        player.stop()
    island.hand_back()


def _install_url_handler():
    """Register for aloud:// links. Done before the run loop starts (a link
    that launched aloud is delivered right after launch) and again once it
    has started, in case AppKit's own launch setup replaced the handler."""
    global _url_handler
    from Foundation import NSAppleEventManager

    class _URLHandler(NSObject):
        def handleURL_withReply_(self, event, _reply):
            url = event.paramDescriptorForKeyword_(_DIRECT_OBJECT).stringValue()
            if url:
                handle_url(str(url))

    if _url_handler is None:
        _url_handler = _URLHandler.alloc().init()
    NSAppleEventManager.sharedAppleEventManager() \
        .setEventHandler_andSelector_forEventClass_andEventID_(
            _url_handler, "handleURL:withReply:", _GURL, _GURL)


# ── Startup ────────────────────────────────────────────────────────────────────

def _load_model():
    """Bring up the engine the configured voice needs. Runs off the main thread.

    Also used when the voice changes: picking a Qwen3 voice after a Kokoro
    one (or back) swaps the resident model, which is slow enough — and, the
    first time, a ~2 GB download — that the menu has to say so rather than
    look hung.
    """
    engine = tts.split_voice()[0]
    label = tts.engine_name(engine)
    status = (f"Loading {label}…" if tts.is_downloaded(engine)
              else f"Downloading {label}, {tts.download_gb(engine):.1f} GB (one time)…")
    AppHelper.callAfter(_app.set_loading, status)
    try:
        tts.ensure()
        AppHelper.callAfter(_app.set_ready)
    except Exception as e:
        print(f"Model load failed: {e}", flush=True)
        AppHelper.callAfter(_app.set_error, f"Voice model failed to load: {e}")


def on_voice_change():
    """Voice picked from the menu or settings window — reload if needed."""
    if tts.current_engine() != tts.split_voice()[0]:
        # A paused read holds the MLX thread once its queue fills, and the
        # load would wait behind it until resume; the old voice's read is
        # moot anyway.
        if player.state() == "paused":
            player.stop()
        tts.begin_switch()
        threading.Thread(target=_load_model, daemon=True, name="model-load").start()


_trust_timer = None


def _wait_for_accessibility():
    """Start the hotkeys the moment Accessibility is granted — no relaunch.

    TCC flips AXIsProcessTrusted() for a running process as soon as the
    switch in System Settings goes on, and a CGEventTap created after that
    works; only the old code's single check at launch needed a restart.
    """
    global _trust_timer
    from ApplicationServices import AXIsProcessTrusted

    def poll(timer):
        if not AXIsProcessTrusted():
            return
        timer.stop()
        if hotkeys.start():
            apply_bindings()
            _app.clear_error()
            print("Accessibility granted — hotkeys on.", flush=True)

    _trust_timer = rumps.Timer(poll, 1.5)
    _trust_timer.start()


def main():
    global _app

    if not _ensure_single_instance():
        # Opening the app while it's running = "show me the app": tell the
        # live instance to open its settings window, then bow out.
        print("aloud is already running — requesting settings window.", flush=True)
        NSDistributedNotificationCenter.defaultCenter() \
            .postNotificationName_object_userInfo_deliverImmediately_(
                _SHOW_SETTINGS_NOTE, None, None, True)
        sys.exit(0)

    config.load()
    login.migrate(config)

    # Menu-bar-only app: never show in the Dock or Cmd-Tab. Without this the
    # process appears as "Python" in the Dock whenever it activates, because
    # the executing binary belongs to Python.app, not aloud.app.
    # Only set the policy when it actually differs (terminal launches):
    # launched via aloud.app, LSUIElement already makes us accessory, and
    # redundantly re-setting the policy this early left the status item
    # window parked at (0,0) instead of in the menu bar (macOS 26).
    nsapp = NSApplication.sharedApplication()
    if nsapp.activationPolicy() != NSApplicationActivationPolicyAccessory:
        nsapp.setActivationPolicy_(NSApplicationActivationPolicyAccessory)

    # Prompts (and auto-adds this app to the Accessibility list) on first run.
    trusted = AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: True})

    def on_done():
        AppHelper.callAfter(_app.set_speaking, False)
        highlighter.hide()

    player.init(
        on_start=lambda: AppHelper.callAfter(_app.set_speaking, True),
        on_done=on_done,
        on_sentence=highlighter.sentence,
        on_word=highlighter.word,
    )
    island.init()
    _install_url_handler()
    AppHelper.callAfter(_install_url_handler)

    _app = AloudApp(on_read=do_read, on_stop=do_stop,
                     restart_hotkeys_fn=apply_bindings,
                     open_settings_fn=settings.show,
                     on_voice_change=on_voice_change)
    settings.init(_app, apply_bindings)

    # A second launch of aloud.app posts this — open the settings window.
    class _SettingsRequestObserver(NSObject):
        def showSettings_(self, _note):
            settings.show()

    global _settings_observer
    _settings_observer = _SettingsRequestObserver.alloc().init()
    NSDistributedNotificationCenter.defaultCenter() \
        .addObserver_selector_name_object_(
            _settings_observer, "showSettings:", _SHOW_SETTINGS_NOTE, None)

    if trusted and hotkeys.start():
        apply_bindings()
    else:
        _app.set_error("Allow aloud in Accessibility settings")
        print("No Accessibility permission yet — hotkeys start as soon as it's "
              "granted (System Settings → Privacy & Security → Accessibility).",
              flush=True)
        _wait_for_accessibility()

    threading.Thread(target=_load_model, daemon=True, name="model-load").start()

    _app.run()


if __name__ == "__main__":
    main()
