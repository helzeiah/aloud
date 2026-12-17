"""
aloud in the Dynamic Island: a Live Activity while it reads (macOS 27.3+).

The ActivityKit side is Swift (macos/LiveActivity): a bridge dylib this
module loads with ctypes, and the widget extension that draws the island.
Builds without the macOS 27.3 SDK have no dylib, and everything here is a
no-op.

Lifecycle, driven by player.add_listener():
  start            show (starting the activity; may bring aloud forward for
                   a moment, see below), source app and voice fixed for the read
  sentence/pause/resume   update
  end              show "finished", then end it after _LINGER_S
  stop             end it now
  replaced         a new read follows: keep the activity for it

macOS starts a Live Activity only for the app in front, and aloud never is.
The bridge tries in the background first; when that's refused it activates
aloud for the request and hands the focus back to the app you were in (the
text was captured before playback started, so nothing is lost). A read that
starts within _LINGER_S of the last one reuses the activity, which can be
updated from the background at any time.
"""

import ctypes
import json
import threading
import time
from pathlib import Path

from app import config, player, tts

_DYLIB = Path(__file__).resolve().parent.parent / "aloud-island.dylib"
_LINGER_S = 10.0
_GIVE_BACK_S = 1.5    # an island tap brings aloud forward; give the focus back this long after

_lib = None
_lock = threading.Lock()
_end_timer: threading.Timer | None = None
_shown = False           # an activity was shown and not ended since
_read = {"source": "", "voice": ""}   # fixed at the start of each read
_previous_app = None     # the last app in front that wasn't aloud
_expect_until = 0.0
_observers = []          # keep PyObjC observers alive


def available() -> bool:
    return _lib is not None


def init():
    """Call once on the main thread, after player.init()."""
    global _lib
    if not _DYLIB.exists():
        print("island: no Live Activity support in this build", flush=True)
        return
    try:
        lib = ctypes.CDLL(str(_DYLIB))
        lib.aloud_island_supported.restype = ctypes.c_int32
        lib.aloud_island_show.argtypes = [ctypes.c_char_p, ctypes.c_int32]
        lib.aloud_island_end.argtypes = []
        lib.aloud_island_end_blocking.argtypes = [ctypes.c_double]
    except OSError as e:
        print(f"island: bridge failed to load: {e}", flush=True)
        return
    if not lib.aloud_island_supported():
        print("island: Live Activities unavailable (macOS < 27.3, or turned off for aloud)", flush=True)
        return
    _lib = lib
    _lib.aloud_island_end()          # one left over from a previous run
    _watch_apps()
    player.add_listener(_on_player)
    print("island: ready", flush=True)


def refresh():
    """The "Show in Dynamic Island" setting changed: turning it off ends a
    live activity now; turning it on takes effect from the next read."""
    if not config.get("island"):
        _end_now()


def hand_back():
    """An island button (an aloud:// link) brought aloud forward: give the
    focus straight back to the app the user was in, now or as soon as the
    late activation lands."""
    global _expect_until
    _expect_until = time.time() + _GIVE_BACK_S
    from PyObjCTools import AppHelper
    AppHelper.callLater(0.25, _give_back_if_active)


# ── internals ─────────────────────────────────────────────────────────────────

def _watch_apps():
    """Track the app in front (minus aloud): the read's source, and where the
    focus goes back to. Also end the activity when aloud quits."""
    global _previous_app
    from AppKit import (NSApplicationWillTerminateNotification, NSRunningApplication,
                        NSWorkspace, NSWorkspaceApplicationKey,
                        NSWorkspaceDidActivateApplicationNotification)
    from Foundation import NSNotificationCenter, NSObject

    me = NSRunningApplication.currentApplication()
    front = NSWorkspace.sharedWorkspace().frontmostApplication()
    if front is not None and front.processIdentifier() != me.processIdentifier():
        _previous_app = front

    class _Observer(NSObject):
        def activated_(self, note):
            global _previous_app, _expect_until
            app = note.userInfo().get(NSWorkspaceApplicationKey) if note.userInfo() else None
            if app is None:
                return
            if app.processIdentifier() == me.processIdentifier():
                if time.time() < _expect_until:
                    _expect_until = 0.0
                    _give_back()
            else:
                _previous_app = app

        def terminating_(self, _note):
            if _lib is not None:
                _lib.aloud_island_end_blocking(1.5)

    obs = _Observer.alloc().init()
    _observers.append(obs)
    NSWorkspace.sharedWorkspace().notificationCenter().addObserver_selector_name_object_(
        obs, "activated:", NSWorkspaceDidActivateApplicationNotification, None)
    NSNotificationCenter.defaultCenter().addObserver_selector_name_object_(
        obs, "terminating:", NSApplicationWillTerminateNotification, None)


def _give_back_if_active():
    from AppKit import NSApp
    if NSApp() is not None and NSApp().isActive():
        _give_back()


def _give_back():
    global _expect_until
    _expect_until = 0.0
    from AppKit import NSApp
    # A window of aloud's own (Settings) took the keyboard: stay.
    if NSApp() is not None and any(w.isVisible() and w.isKeyWindow() for w in NSApp().windows()):
        return
    p = _previous_app
    if p is not None and not p.isTerminated():
        p.activateWithOptions_(0)


def _source_name() -> str:
    p = _previous_app
    try:
        return str(p.localizedName()) if p is not None else "your Mac"
    except Exception:
        return "your Mac"


def _voice_label() -> str:
    engine, name = tts.split_voice()
    pretty = name.split("_")[-1].replace("-", " ").title()
    speed = float(config.get("speed") or 1.0)
    return f"{pretty} · {speed:g}×"


def _cut(s: str, n: int) -> str:
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def _show(info: dict, finished: bool, allow_activate: bool):
    global _shown
    state = {
        "source": _read["source"], "voice": _read["voice"],
        "sentence": _cut(info.get("sentence", ""), 180),
        "index": int(info.get("index", 1)), "total": int(info.get("total", 1)),
        "progress": round(float(info.get("progress", 0.0)), 3),
        "elapsed": round(float(info.get("elapsed", 0.0)), 2),
        "remaining": round(float(info.get("remaining", 0.0)), 2),
        "paused": bool(info.get("paused", False)), "finished": finished,
        "sentAt": time.time(),
    }
    _lib.aloud_island_show(json.dumps(state).encode(), 1 if allow_activate else 0)
    _shown = True


def _cancel_end():
    global _end_timer
    if _end_timer is not None:
        _end_timer.cancel()
        _end_timer = None


def _end_later():
    global _end_timer
    _cancel_end()
    _end_timer = threading.Timer(_LINGER_S, _end_now)
    _end_timer.daemon = True
    _end_timer.start()


def _end_now():
    global _shown
    with _lock:
        _cancel_end()
        if _lib is not None and _shown:
            _lib.aloud_island_end()
        _shown = False


def _on_player(info: dict):
    """player listener: runs on the player thread, so only quick calls here
    (the bridge hops to the main thread itself)."""
    if not config.get("island"):
        if _shown:
            _end_now()
        return
    event = info["event"]
    with _lock:
        if event == "start":
            _cancel_end()
            _read["source"] = _source_name()
            _read["voice"] = _voice_label()
            _show(info, finished=False, allow_activate=True)
        elif event in ("sentence", "pause", "resume"):
            if _shown:
                _show(info, finished=False, allow_activate=False)
        elif event == "end":
            if _shown:
                _show(info, finished=True, allow_activate=False)
                _end_later()
        elif event == "replaced":
            _end_later()          # the next read's start cancels this
    if event == "stop":
        _end_now()
