"""
Settings window — the "app UI" shown when aloud.app is opened while an
instance is already running (and from the menu's "Settings…").

Mirrors every menu customization: voice, speed, both shortcuts
(press-to-capture), highlighting, start at login. "Quit aloud" stops the
whole process; closing the window just hides it — aloud keeps running.

show() may be called from any thread.
"""

import subprocess

import rumps
from AppKit import (
    NSApplication,
    NSBackingStoreBuffered,
    NSButton,
    NSButtonTypeSwitch,
    NSColor,
    NSFont,
    NSMakeRect,
    NSMenuItem,
    NSPopUpButton,
    NSTextField,
    NSWindow,
    NSWindowStyleMaskClosable,
    NSWindowStyleMaskMiniaturizable,
    NSWindowStyleMaskTitled,
)
from Foundation import NSObject
from PyObjCTools import AppHelper

from app import __version__, config, hotkeys
from app.menubar import _LAUNCH_AGENT, _plist, SPEEDS, VOICE_GROUPS

_W, _H = 440, 332

_app = None                 # AloudApp, for refreshing the menu after changes
_restart_hotkeys = None
_window = None
_controller = None
_controls = {}


def init(app, restart_hotkeys_fn):
    global _app, _restart_hotkeys
    _app = app
    _restart_hotkeys = restart_hotkeys_fn


def show():
    AppHelper.callAfter(_show_main)


# ── Controller (ObjC action target) ────────────────────────────────────────────

class _Controller(NSObject):
    def voiceChanged_(self, sender):
        # The popup carries disabled group headers, so the selected row's
        # index is not a VOICES index — the voice id rides along as the
        # item's representedObject instead.
        item = sender.selectedItem()
        if item is not None and item.representedObject():
            previous = config.get("voice")
            config.set("voice", item.representedObject())
            if previous != config.get("voice") and getattr(_app, "_on_voice_change", None):
                _app._on_voice_change()   # may swap engines; runs off-main
        _sync()

    def speedChanged_(self, sender):
        config.set("speed", SPEEDS[sender.indexOfSelectedItem()])
        _sync()

    def captionsToggled_(self, sender):
        config.set("captions", bool(sender.state()))
        if not sender.state():
            from app import highlighter
            highlighter.hide()
        _sync()

    def loginToggled_(self, sender):
        if sender.state():
            _LAUNCH_AGENT.parent.mkdir(parents=True, exist_ok=True)
            _LAUNCH_AGENT.write_text(_plist())
            subprocess.run(["launchctl", "load", str(_LAUNCH_AGENT)], check=False)
        else:
            subprocess.run(["launchctl", "unload", str(_LAUNCH_AGENT)], check=False)
            _LAUNCH_AGENT.unlink(missing_ok=True)
        _sync()

    def rebindRead_(self, sender):
        _begin_capture("hotkey_read", sender)

    def rebindStop_(self, sender):
        _begin_capture("hotkey_stop", sender)

    def quitAloud_(self, sender):
        rumps.quit_application()


def _begin_capture(config_key: str, button):
    button.setTitle_("Press keys…  (⎋ cancels)")

    def done(combo):
        def finish():
            if combo:
                config.set(config_key, combo)
                if _restart_hotkeys:
                    _restart_hotkeys()
            _sync()
        AppHelper.callAfter(finish)

    hotkeys.capture_next(done)


def _sync():
    """Reflect current config in both the window controls and the menu."""
    if _controls:
        idx = _controls["voice"].menu().indexOfItemWithRepresentedObject_(config.get("voice"))
        if idx >= 0:
            _controls["voice"].selectItemAtIndex_(idx)
        speed = config.get("speed")
        if speed in SPEEDS:
            _controls["speed"].selectItemAtIndex_(SPEEDS.index(speed))
        _controls["read"].setTitle_(hotkeys.pretty(config.get("hotkey_read")))
        _controls["stop"].setTitle_(hotkeys.pretty(config.get("hotkey_stop")))
        _controls["captions"].setState_(1 if config.get("captions") else 0)
        _controls["login"].setState_(1 if _LAUNCH_AGENT.exists() else 0)
    if _app is not None:
        _app._refresh()


# ── Window construction (main thread) ──────────────────────────────────────────

def _label(text, x, y, w, bold=False, size=13.0, gray=False):
    lbl = NSTextField.labelWithString_(text)
    lbl.setFrame_(NSMakeRect(x, y, w, 20))
    lbl.setFont_(NSFont.boldSystemFontOfSize_(size) if bold
                 else NSFont.systemFontOfSize_(size))
    if gray:
        lbl.setTextColor_(NSColor.secondaryLabelColor())
    return lbl


def _build():
    global _window, _controller
    _controller = _Controller.alloc().init()

    _window = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
        NSMakeRect(0, 0, _W, _H),
        NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskMiniaturizable,
        NSBackingStoreBuffered,
        False,
    )
    _window.setTitle_("aloud")
    _window.setReleasedWhenClosed_(False)
    content = _window.contentView()

    content.addSubview_(_label("aloud is running", 20, _H - 42, 250, bold=True, size=15))
    content.addSubview_(_label(f"v{__version__}", _W - 70, _H - 40, 50, size=11, gray=True))

    y = _H - 86
    content.addSubview_(_label("Voice", 20, y + 4, 90))
    voice = NSPopUpButton.alloc().initWithFrame_pullsDown_(NSMakeRect(120, y, 296, 26), False)
    voice_menu = voice.menu()
    for group, voices in VOICE_GROUPS:
        header = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(group, None, "")
        header.setEnabled_(False)
        voice_menu.addItem_(header)
        for voice_id, label in voices:
            item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(f"   {label}", None, "")
            item.setRepresentedObject_(voice_id)
            voice_menu.addItem_(item)
    voice.setTarget_(_controller)
    voice.setAction_("voiceChanged:")
    content.addSubview_(voice)

    y -= 40
    content.addSubview_(_label("Speed", 20, y + 4, 90))
    speed = NSPopUpButton.alloc().initWithFrame_pullsDown_(NSMakeRect(120, y, 120, 26), False)
    speed.addItemsWithTitles_([f"{s:g}×" for s in SPEEDS])
    speed.setTarget_(_controller)
    speed.setAction_("speedChanged:")
    content.addSubview_(speed)

    y -= 40
    content.addSubview_(_label("Read aloud", 20, y + 6, 90))
    read = NSButton.alloc().initWithFrame_(NSMakeRect(120, y, 180, 28))
    read.setTarget_(_controller)
    read.setAction_("rebindRead:")
    content.addSubview_(read)

    y -= 38
    content.addSubview_(_label("Stop reading", 20, y + 6, 90))
    stop = NSButton.alloc().initWithFrame_(NSMakeRect(120, y, 180, 28))
    stop.setTarget_(_controller)
    stop.setAction_("rebindStop:")
    content.addSubview_(stop)

    y -= 36
    captions = NSButton.alloc().initWithFrame_(NSMakeRect(120, y, 280, 24))
    captions.setButtonType_(NSButtonTypeSwitch)
    captions.setTitle_("Highlight while speaking")
    captions.setTarget_(_controller)
    captions.setAction_("captionsToggled:")
    content.addSubview_(captions)

    y -= 30
    login = NSButton.alloc().initWithFrame_(NSMakeRect(120, y, 280, 24))
    login.setButtonType_(NSButtonTypeSwitch)
    login.setTitle_("Start at login")
    login.setTarget_(_controller)
    login.setAction_("loginToggled:")
    content.addSubview_(login)

    note = _label("Closing this window keeps aloud running\nin the background.",
                  20, 14, 280, size=11, gray=True)
    note.setFrame_(NSMakeRect(20, 10, 290, 30))
    content.addSubview_(note)

    quit_btn = NSButton.alloc().initWithFrame_(NSMakeRect(_W - 120, 12, 100, 30))
    quit_btn.setTitle_("Quit aloud")
    quit_btn.setTarget_(_controller)
    quit_btn.setAction_("quitAloud:")
    content.addSubview_(quit_btn)

    _controls.update(voice=voice, speed=speed, read=read, stop=stop,
                     captions=captions, login=login)
    _window.center()


def _show_main():
    if _window is None:
        _build()
    _sync()
    NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
    _window.makeKeyAndOrderFront_(None)
