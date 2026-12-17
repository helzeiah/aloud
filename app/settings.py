"""
Settings window: the "app UI", shown when aloud.app is opened while an
instance is already running, and from the menu's "Settings…".

A toolbar-tabbed window in the style of macOS's own settings windows:

  General    open at login, highlighting, Dynamic Island, Accessibility
             status, downloaded voice models
  Voices     speed, and every voice grouped by engine with a preview
  Shortcuts  the two global shortcuts (press-to-capture)
  About      version, credits, project link

Rows are grouped in rounded panels like System Settings and use only
dynamic system colours, so light and dark both come out right. "Quit aloud"
stops the whole process; closing the window just hides it, and aloud keeps
running.

Previews are pre-rendered clips (tools/make_previews.py) played with
NSSound: auditioning a voice never loads a second engine and never touches
the reading pipeline's audio stream.

show() may be called from any thread.
"""

from pathlib import Path

import objc
import rumps
from AppKit import (
    NSAppearanceNameAqua,
    NSAppearanceNameDarkAqua,
    NSApplication,
    NSBezierPath,
    NSButton,
    NSColor,
    NSControlSizeSmall,
    NSCursor,
    NSFont,
    NSFontWeightMedium,
    NSFontWeightSemibold,
    NSImage,
    NSImageSymbolConfiguration,
    NSImageView,
    NSInsetRect,
    NSLineBreakByTruncatingTail,
    NSMakeRect,
    NSMakeSize,
    NSScrollView,
    NSSlider,
    NSSound,
    NSSwitch,
    NSTabViewController,
    NSTabViewControllerTabStyleToolbar,
    NSTabViewItem,
    NSTextField,
    NSView,
    NSViewController,
    NSWindow,
    NSWindowStyleMaskClosable,
    NSWindowStyleMaskMiniaturizable,
    NSWindowStyleMaskTitled,
    NSWindowToolbarStylePreference,
    NSWorkspace,
)
from Foundation import NSObject, NSURL
from PyObjCTools import AppHelper

from app import __version__, config, hotkeys, login
from app.menubar import SPEEDS, VOICE_GROUPS

_W = 560                    # every tab is this wide; heights vary per tab
_PAD = 20                   # window margin around the grouped panels
_REPO_URL = "https://github.com/helzeiah/aloud"
_PREVIEWS = Path(__file__).resolve().parent / "voices" / "previews"
_PRIVACY_URL = "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"


_app = None                 # AloudApp, for refreshing the menu after changes
_restart_hotkeys = None
_window = None
_tabs = None
_controller = None
_c = {}                     # named controls, for _sync()
_voice_rows = []            # (voice_id, row view, checkmark, play button)
_sound = None               # the preview currently playing
_sound_voice = None
_sizes = {}                 # tab title -> its content size


def init(app, restart_hotkeys_fn):
    global _app, _restart_hotkeys
    _app = app
    _restart_hotkeys = restart_hotkeys_fn


def show():
    AppHelper.callAfter(_show_main)


# ── Colours, symbols, small builders ───────────────────────────────────────────

def _dynamic(light, dark):
    """A colour that follows the view's appearance at draw time."""
    def provider(appearance):
        best = appearance.bestMatchFromAppearancesWithNames_(
            [NSAppearanceNameAqua, NSAppearanceNameDarkAqua])
        return dark if best == NSAppearanceNameDarkAqua else light
    return NSColor.colorWithName_dynamicProvider_(None, provider)


# System Settings' grouped rows: a lighter panel on the window background in
# light mode, a faint lift in dark mode, both with a hairline edge.
_PANEL_FILL = _dynamic(NSColor.colorWithWhite_alpha_(1.0, 0.72),
                       NSColor.colorWithWhite_alpha_(1.0, 0.055))
_PANEL_EDGE = _dynamic(NSColor.colorWithWhite_alpha_(0.0, 0.07),
                       NSColor.colorWithWhite_alpha_(1.0, 0.07))


def _symbol(name, size=13.0, weight=None):
    img = NSImage.imageWithSystemSymbolName_accessibilityDescription_(name, None)
    if img is None:
        return None
    cfg = NSImageSymbolConfiguration.configurationWithPointSize_weight_(
        size, weight if weight is not None else 0.0)
    return img.imageWithSymbolConfiguration_(cfg)


def _label(text, size=13.0, weight=None, secondary=False):
    lbl = NSTextField.labelWithString_(text)
    lbl.setFont_(NSFont.systemFontOfSize_weight_(size, weight) if weight is not None
                 else NSFont.systemFontOfSize_(size))
    if secondary:
        lbl.setTextColor_(NSColor.secondaryLabelColor())
    lbl.setLineBreakMode_(NSLineBreakByTruncatingTail)
    lbl.sizeToFit()
    return lbl


def _place(view, x, y, w=None, h=None):
    f = view.frame()
    view.setFrame_(NSMakeRect(x, y, w if w is not None else f.size.width,
                              h if h is not None else f.size.height))
    return view


def _button(title, action, small=False):
    b = NSButton.buttonWithTitle_target_action_(title, _controller, action)
    if small:
        b.setControlSize_(NSControlSizeSmall)
        b.setFont_(NSFont.systemFontOfSize_(11.0))
    b.sizeToFit()
    return b


def _switch(action):
    s = NSSwitch.alloc().initWithFrame_(NSMakeRect(0, 0, 38, 22))
    s.setControlSize_(NSControlSizeSmall)
    s.setTarget_(_controller)
    s.setAction_(action)
    s.sizeToFit()
    return s


class _Flipped(NSView):
    def isFlipped(self):
        return True


class _Panel(NSView):
    """A rounded, filled group of rows with hairlines between them."""

    def isFlipped(self):
        return True

    def drawRect_(self, rect):
        b = self.bounds()
        path = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
            NSInsetRect(b, 0.5, 0.5), 10.0, 10.0)
        _PANEL_FILL.setFill()
        path.fill()
        _PANEL_EDGE.setStroke()
        path.setLineWidth_(1.0)
        path.stroke()
        NSColor.separatorColor().setFill()
        for y in getattr(self, "lines", ()):
            NSBezierPath.fillRect_(NSMakeRect(14, y, b.size.width - 28, 0.5))


class _VoiceRow(NSView):
    """One voice. Clicking anywhere but its play button picks the voice."""

    def isFlipped(self):
        return True

    def mouseDown_(self, event):
        _controller.pickVoice_(self.voice_id)

    def resetCursorRects(self):
        self.addCursorRect_cursor_(self.bounds(), NSCursor.pointingHandCursor())


def _panel(parent, y, rows, width=_W - 2 * _PAD):
    """Lay out `rows` in one rounded panel at `y`.

    Each row is (title, subtitle or None, [right-side views, right to left]).
    Returns the y below the panel and each row's subtitle label (or None),
    so callers can update a subtitle later.
    """
    panel = _Panel.alloc().initWithFrame_(NSMakeRect(_PAD, y, width, 10))
    top, lines, subtitles = 0, [], []
    for i, (title, subtitle, controls) in enumerate(rows):
        h = 54 if subtitle else 40
        if i:
            lines.append(top)
        t = _label(title)
        subtitles.append(None)
        if subtitle:
            panel.addSubview_(_place(t, 14, top + 9, width - 230))
            s = _label(subtitle, size=11.0, secondary=True)
            panel.addSubview_(_place(s, 14, top + 28, width - 230))
            subtitles[-1] = s
        else:
            panel.addSubview_(_place(t, 14, top + (h - t.frame().size.height) / 2, width - 230))
        x = width - 14
        for view in controls:
            f = view.frame()
            x -= f.size.width
            panel.addSubview_(_place(view, x, top + (h - f.size.height) / 2))
            x -= 8
        top += h
    panel.setFrame_(NSMakeRect(_PAD, y, width, top))
    panel.lines = lines
    parent.addSubview_(panel)
    return y + top, subtitles


def _section(parent, y, text):
    lbl = _label(text, size=11.0, weight=NSFontWeightSemibold, secondary=True)
    parent.addSubview_(_place(lbl, _PAD + 4, y))
    return y + lbl.frame().size.height + 6


def _footer(parent, y):
    """'Closing keeps aloud running' + Quit, at the bottom of every tab."""
    note = _label("Closing this window keeps aloud running in the background.",
                  size=11.0, secondary=True)
    quit_btn = _button("Quit aloud", "quitAloud:")
    qh = quit_btn.frame().size.height
    parent.addSubview_(_place(note, _PAD + 4, y + (qh - note.frame().size.height) / 2))
    parent.addSubview_(_place(quit_btn, _W - _PAD - quit_btn.frame().size.width, y))
    return y + qh + _PAD


# ── Controller (ObjC action target) ────────────────────────────────────────────

class _Controller(NSObject):
    def loginToggled_(self, sender):
        login.set_enabled(bool(sender.state()))
        _sync()

    def captionsToggled_(self, sender):
        config.set("captions", bool(sender.state()))
        if not sender.state():
            from app import highlighter
            highlighter.hide()
        _sync()

    def islandToggled_(self, sender):
        config.set("island", bool(sender.state()))
        from app import island
        island.refresh()
        if _app is not None:
            _app._refresh()
        _sync()

    def openPrivacy_(self, sender):
        NSWorkspace.sharedWorkspace().openURL_(NSURL.URLWithString_(_PRIVACY_URL))

    def openLoginItems_(self, sender):
        login.open_settings()

    def showModels_(self, sender):
        NSWorkspace.sharedWorkspace().openURL_(NSURL.fileURLWithPath_(str(_hf_cache())))

    def speedChanged_(self, sender):
        config.set("speed", SPEEDS[int(round(sender.doubleValue()))])
        _sync()

    def pickVoice_(self, voice_id):
        previous = config.get("voice")
        config.set("voice", voice_id)
        if previous != voice_id and getattr(_app, "_on_voice_change", None):
            _app._on_voice_change()       # may swap engines; runs off-main
        _sync()

    def preview_(self, sender):
        _toggle_preview(_voice_rows[sender.tag()][0])

    def sound_didFinishPlaying_(self, sound, finished):
        if sound is _sound:
            _set_playing(None)

    def rebindRead_(self, sender):
        _begin_capture("hotkey_read", sender)

    def rebindStop_(self, sender):
        _begin_capture("hotkey_stop", sender)

    def openRepo_(self, sender):
        NSWorkspace.sharedWorkspace().openURL_(NSURL.URLWithString_(_REPO_URL))

    def quitAloud_(self, sender):
        rumps.quit_application()

    # NSWindowDelegate: coming back from System Settings refreshes the
    # Accessibility row; closing stops a preview mid-sentence.
    def windowDidBecomeKey_(self, note):
        _sync()

    def windowWillClose_(self, note):
        _set_playing(None)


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


# ── Previews ───────────────────────────────────────────────────────────────────

def _preview_path(voice_id: str) -> Path:
    engine, _, name = voice_id.partition(":")
    return _PREVIEWS / f"{engine}-{name}.m4a"


def _toggle_preview(voice_id):
    if _sound_voice == voice_id:
        _set_playing(None)
        return
    _set_playing(None)
    sound = NSSound.alloc().initWithContentsOfFile_byReference_(
        str(_preview_path(voice_id)), True)
    if sound is None:
        return
    sound.setDelegate_(_controller)
    _set_playing(voice_id, sound)
    sound.play()


def _set_playing(voice_id, sound=None):
    global _sound, _sound_voice
    if _sound is not None and sound is not _sound:
        _sound.setDelegate_(None)
        _sound.stop()
    _sound, _sound_voice = sound, voice_id
    for vid, _row, _check, play in _voice_rows:
        if play is not None:
            play.setImage_(_symbol("stop.fill" if vid == voice_id else "play.fill", 11.0))


# ── Status helpers ─────────────────────────────────────────────────────────────

def _trusted() -> bool:
    try:
        from ApplicationServices import AXIsProcessTrusted
        return bool(AXIsProcessTrusted())
    except Exception:
        return False


def _hf_cache() -> Path:
    try:
        from huggingface_hub.constants import HF_HUB_CACHE
        return Path(HF_HUB_CACHE)
    except Exception:
        return Path.home() / ".cache" / "huggingface" / "hub"


def _downloaded_models():
    """[(engine display name, bytes)] for every engine whose model is on disk."""
    from app import tts
    from app.engines import ENGINES
    found = []
    for engine in ("breeze", "ming", "qwen3", "kokoro"):
        if engine not in ENGINES:
            continue
        try:
            if not tts.is_downloaded(engine):
                continue
            repo = _hf_cache() / ("models--" + tts.repo_for(engine).replace("/", "--"))
            size = sum(p.stat().st_size for p in (repo / "blobs").glob("*") if p.is_file())
        except Exception:
            continue
        found.append((ENGINES[engine].name, size))
    return found


def _voice_parts(label: str):
    """'Heart · US female · A' → ('Heart', 'US female · A')."""
    name, _, tag = label.partition(" · ")
    return name, tag


# ── Tabs (main thread) ─────────────────────────────────────────────────────────

def _general():
    view = _Flipped.alloc().initWithFrame_(NSMakeRect(0, 0, _W, 10))
    y = _PAD
    _c["login"] = _switch("loginToggled:")
    _c["login_approve"] = _button("Approve…", "openLoginItems:", small=True)
    _c["captions"] = _switch("captionsToggled:")
    _c["island"] = _switch("islandToggled:")
    y, notes = _panel(view, y, [
        ("Open aloud at login", " ", [_c["login"], _c["login_approve"]]),
        ("Highlight words while reading",
         "In the app you're reading, or in a caption panel",
         [_c["captions"]]),
        ("Show in Dynamic Island", "Progress and controls while aloud reads",
         [_c["island"]]),
    ])
    _c["login_note"] = notes[0]               # depends on state; _sync() fills it in

    # Accessibility: a green "Allowed", or a button to the Privacy pane.
    status = _Flipped.alloc().initWithFrame_(NSMakeRect(0, 0, 150, 24))
    dot = NSImageView.imageViewWithImage_(_symbol("circle.fill", 8.0))
    dot.setContentTintColor_(NSColor.systemGreenColor())
    allowed = _label("Allowed", secondary=True)
    aw = allowed.frame().size.width
    status.addSubview_(_place(allowed, 150 - aw, (24 - allowed.frame().size.height) / 2))
    status.addSubview_(_place(dot, 150 - aw - 14, 8, 8, 8))
    grant = _button("Open Settings…", "openPrivacy:")
    status.addSubview_(_place(grant, 150 - grant.frame().size.width,
                              (24 - grant.frame().size.height) / 2))
    _c.update(allowed=allowed, allowed_dot=dot, grant=grant)

    _c["models_size"] = _label("", secondary=True)
    _c["models_size"].setFrame_(NSMakeRect(0, 0, 70, 17))
    _c["models_size"].setAlignment_(2)        # right
    y += 14
    y, notes = _panel(view, y, [
        ("Accessibility", "Needed to read your selection and hear the shortcut", [status]),
        ("Downloaded voice models", " ",
         [_button("Show in Finder", "showModels:", small=True), _c["models_size"]]),
    ])
    _c["models_note"] = notes[1]
    y += 24
    y = _footer(view, y)
    view.setFrame_(NSMakeRect(0, 0, _W, y))
    return view


def _voices():
    height = 600
    view = _Flipped.alloc().initWithFrame_(NSMakeRect(0, 0, _W, height))
    y = _PAD

    slider = NSSlider.sliderWithValue_minValue_maxValue_target_action_(
        0, 0, len(SPEEDS) - 1, _controller, "speedChanged:")
    slider.setNumberOfTickMarks_(len(SPEEDS))
    slider.setAllowsTickMarkValuesOnly_(True)
    slider.setControlSize_(NSControlSizeSmall)
    slider.setFrame_(NSMakeRect(0, 0, 220, 20))
    value = _label("1.0×", weight=NSFontWeightMedium)
    value.setFrame_(NSMakeRect(0, 0, 44, 17))
    value.setAlignment_(2)
    _c.update(speed=slider, speed_value=value)
    y, _ = _panel(view, y, [("Speed", None, [value, slider])])
    hint = _label("Pick a voice to use it. ▶ plays a sample without changing anything.",
                  size=11.0, secondary=True)
    view.addSubview_(_place(hint, _PAD + 4, y + 10))
    y += 10 + hint.frame().size.height + 10

    footer_h = 30 + _PAD
    scroll_h = height - y - footer_h - 8
    scroll = NSScrollView.alloc().initWithFrame_(NSMakeRect(0, y, _W, scroll_h))
    scroll.setHasVerticalScroller_(True)
    scroll.setAutohidesScrollers_(True)
    scroll.setDrawsBackground_(False)
    doc = _Flipped.alloc().initWithFrame_(NSMakeRect(0, 0, _W, 10))

    dy = 2
    width = _W - 2 * _PAD
    for group, voices in VOICE_GROUPS:
        dy = _section(doc, dy, group)
        panel = _Panel.alloc().initWithFrame_(NSMakeRect(_PAD, dy, width, 36 * len(voices)))
        panel.lines = [36 * i for i in range(1, len(voices))]
        for i, (voice_id, label) in enumerate(voices):
            row = _VoiceRow.alloc().initWithFrame_(NSMakeRect(0, 36 * i, width, 36))
            row.voice_id = voice_id
            play = None
            if _preview_path(voice_id).exists():
                play = NSButton.buttonWithImage_target_action_(
                    _symbol("play.fill", 11.0), _controller, "preview:")
                play.setBordered_(False)
                play.setTag_(len(_voice_rows))
                play.setToolTip_("Hear a sample")
                row.addSubview_(_place(play, 10, 7, 22, 22))
            name, tag = _voice_parts(label)
            n = _label(name, weight=NSFontWeightMedium)
            row.addSubview_(_place(n, 40, (36 - n.frame().size.height) / 2))
            check = NSImageView.imageViewWithImage_(_symbol("checkmark", 12.0, NSFontWeightSemibold))
            check.setContentTintColor_(NSColor.controlAccentColor())
            row.addSubview_(_place(check, width - 30, 10, 16, 16))
            if tag:
                t = _label(tag, size=12.0, secondary=True)
                tw = min(t.frame().size.width, width - 200)
                row.addSubview_(_place(t, width - 40 - tw, (36 - t.frame().size.height) / 2, tw))
            panel.addSubview_(row)
            _voice_rows.append((voice_id, row, check, play))
        doc.addSubview_(panel)
        dy += 36 * len(voices) + 16
    doc.setFrame_(NSMakeRect(0, 0, _W - 16, dy))
    scroll.setDocumentView_(doc)
    view.addSubview_(scroll)
    _c["voices_scroll"] = scroll
    _footer(view, height - footer_h)
    return view


def _shortcuts():
    view = _Flipped.alloc().initWithFrame_(NSMakeRect(0, 0, _W, 10))
    y = _PAD
    read = _button("⇧⌘R", "rebindRead:")
    stop = _button("⇧⌘.", "rebindStop:")
    for b in (read, stop):
        b.setFrame_(NSMakeRect(0, 0, 150, b.frame().size.height))
    _c.update(read=read, stop=stop)
    y, _ = _panel(view, y, [
        ("Read aloud", "Your selection, or from the cursor", [read]),
        ("Stop reading", None, [stop]),
    ])
    note = _label("Click a shortcut, then press the new keys. Esc cancels.",
                  size=11.0, secondary=True)
    view.addSubview_(_place(note, _PAD + 4, y + 8))
    y += 8 + note.frame().size.height + 28
    y = _footer(view, y)
    view.setFrame_(NSMakeRect(0, 0, _W, y))
    return view


def _about():
    view = _Flipped.alloc().initWithFrame_(NSMakeRect(0, 0, _W, 10))
    y = 28

    def centered(v, top):
        f = v.frame()
        view.addSubview_(_place(v, (_W - f.size.width) / 2, top))
        return top + f.size.height

    icon = NSImageView.imageViewWithImage_(NSApplication.sharedApplication().applicationIconImage())
    icon.setFrame_(NSMakeRect(0, 0, 96, 96))
    icon.setImageScaling_(3)                   # proportionally up or down
    y = centered(icon, y) + 10
    y = centered(_label("aloud", size=22.0, weight=NSFontWeightSemibold), y) + 2
    y = centered(_label(f"Version {__version__}", size=12.0, secondary=True), y) + 14
    y = centered(_label("Select text anywhere and hear it read aloud."), y) + 2
    y = centered(_label("Every voice runs on this Mac. Nothing leaves it.", secondary=True), y) + 16
    y = centered(_label("Breeze TTS 2 · Ming-3.0 · Qwen3-TTS · Kokoro, on Apple MLX",
                        size=11.0, secondary=True), y) + 10
    link = NSButton.buttonWithTitle_target_action_("github.com/helzeiah/aloud",
                                                   _controller, "openRepo:")
    link.setBordered_(False)
    link.setContentTintColor_(NSColor.linkColor())
    link.sizeToFit()
    y = centered(link, y) + 30
    y = _footer(view, y)
    view.setFrame_(NSMakeRect(0, 0, _W, y))
    return view


class _Tabs(NSTabViewController):
    """Resizes the window to each tab's own height, keeping the top edge put."""

    def tabView_didSelectTabViewItem_(self, tab_view, item):
        objc.super(_Tabs, self).tabView_didSelectTabViewItem_(tab_view, item)
        size = _sizes.get(item.identifier())
        window = self.view().window()
        if size is None or window is None:
            return
        frame = window.frame()
        content = window.contentRectForFrameRect_(frame)
        new = window.frameRectForContentRect_(NSMakeRect(
            content.origin.x, content.origin.y + content.size.height - size[1],
            size[0], size[1]))
        window.setFrame_display_animate_(new, True, window.isVisible())


def _build():
    global _window, _tabs, _controller
    _controller = _Controller.alloc().init()
    _tabs = _Tabs.alloc().init()
    _tabs.setTabStyle_(NSTabViewControllerTabStyleToolbar)
    for title, symbol, make in (("General", "gearshape", _general),
                                ("Voices", "waveform", _voices),
                                ("Shortcuts", "command", _shortcuts),
                                ("About", "info.circle", _about)):
        content = make()
        size = (content.frame().size.width, content.frame().size.height)
        vc = NSViewController.alloc().init()
        vc.setView_(content)
        vc.setTitle_(title)
        vc.setPreferredContentSize_(NSMakeSize(*size))
        item = NSTabViewItem.tabViewItemWithViewController_(vc)
        item.setLabel_(title)
        item.setImage_(NSImage.imageWithSystemSymbolName_accessibilityDescription_(symbol, title))
        item.setIdentifier_(title)
        _sizes[title] = size
        _tabs.addTabViewItem_(item)

    _window = NSWindow.windowWithContentViewController_(_tabs)
    _window.setStyleMask_(NSWindowStyleMaskTitled | NSWindowStyleMaskClosable
                          | NSWindowStyleMaskMiniaturizable)
    _window.setToolbarStyle_(NSWindowToolbarStylePreference)
    _window.setReleasedWhenClosed_(False)
    _window.setDelegate_(_controller)
    first = _tabs.tabViewItems()[0]
    _window.setContentSize_(NSMakeSize(*_sizes[first.identifier()]))
    _window.center()


# ── State → controls ───────────────────────────────────────────────────────────

def _sync():
    """Reflect current config and system state in the window and the menu."""
    if _c:
        enabled = login.is_enabled()
        _c["login"].setState_(1 if enabled else 0)
        _c["login"].setEnabled_(login.available())
        pending = login.needs_approval()
        _c["login_approve"].setHidden_(not pending)
        _c["login_note"].setStringValue_(
            "Run aloud.app (not from a terminal) to change this" if not login.available()
            else "Waiting for your approval in Login Items" if pending
            else "aloud starts quietly in the menu bar when you log in" if enabled
            else "Off: open aloud yourself after logging in")
        _c["captions"].setState_(1 if config.get("captions") else 0)
        island = config.get("island")
        _c["island"].setState_(1 if island is None or island else 0)

        trusted = _trusted()
        for key in ("allowed", "allowed_dot"):
            _c[key].setHidden_(not trusted)
        _c["grant"].setHidden_(trusted)

        models = _downloaded_models()
        total = sum(size for _, size in models)
        _c["models_size"].setStringValue_(f"{total / 1e9:.1f} GB" if models else "")
        _c["models_note"].setStringValue_(", ".join(name for name, _ in models) or "None yet")

        speed = config.get("speed")
        index = SPEEDS.index(speed) if speed in SPEEDS else SPEEDS.index(1.0)
        _c["speed"].setDoubleValue_(index)
        _c["speed_value"].setStringValue_(f"{SPEEDS[index]:g}×")

        current = config.get("voice")
        for voice_id, _row, check, _play in _voice_rows:
            check.setHidden_(voice_id != current)

        _c["read"].setTitle_(hotkeys.pretty(config.get("hotkey_read")))
        _c["stop"].setTitle_(hotkeys.pretty(config.get("hotkey_stop")))
    if _app is not None:
        _app._refresh()


def _scroll_to_voice():
    current = config.get("voice")
    for voice_id, row, _check, _play in _voice_rows:
        if voice_id == current:
            doc = _c["voices_scroll"].documentView()
            rect = doc.convertRect_fromView_(row.bounds(), row)
            doc.scrollRectToVisible_(NSInsetRect(rect, 0, -60))
            return


def _show_main():
    if _window is None:
        _build()
        _sync()
        _scroll_to_voice()
    else:
        _sync()
    NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
    _window.makeKeyAndOrderFront_(None)
