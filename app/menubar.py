"""
rumps menu bar app, with the parts rumps can't express done in AppKit.

The status item is aloud's own mark (app/icons.py): idle it's the app icon's
frame and waveform, while reading the bars follow the voice's loudness, and
while a model loads they breathe. The menu leads with a header saying what
aloud is doing, uses real key equivalents (so shortcuts sit right-aligned
like every Mac menu), groups voices by engine under section headers, and
puts speed on a slider. Shortcuts and Start at Login live in Settings.

All methods on AloudApp must be called on the main thread — main.py
marshals player-thread callbacks through AppHelper.callAfter.
"""

import math
import time
from typing import Callable

import objc
import rumps
from AppKit import (
    NSAttributedString,
    NSColor,
    NSFont,
    NSFontAttributeName,
    NSForegroundColorAttributeName,
    NSImage,
    NSMenu,
    NSMenuItem,
    NSMutableAttributedString,
    NSMutableParagraphStyle,
    NSParagraphStyleAttributeName,
    NSSlider,
    NSTextField,
    NSTextTab,
    NSView,
    NSWorkspace,
)
from Foundation import NSObject, NSURL

from app import config, hotkeys, icons
from app.tts import is_ready as tts_ready

# Every voice, across every engine, keyed "<engine>:<name>" so one menu
# selection picks the engine and the voice together (see app/tts.py).
# Groups run best-first: the order is the recommendation.
#
# Kokoro entries carry upstream's overall grade (hexgrad/Kokoro-82M
# VOICES.md): A voices had many hours of training data, D/F ones only
# minutes and sound rough — worth showing so the menu isn't a flat list of
# 40 equally-plausible names.
#
# Kokoro's Japanese (jf_/jm_) and Chinese (zf_/zm_) voices are deliberately
# absent: their G2P needs pyopenjtalk / jieba+pypinyin, which aren't
# installed. Everything listed phonemizes through the bundled espeak-ng
# fallback, so it works with no extra dependencies.

# Breeze's cast is designed, not built in (tools/design_voices.py), so the
# list comes from the shipped voices.json; these are the menu's short tags.
_BREEZE_TAGS = {
    "ava": "US female, warm", "noah": "US male, deep", "clara": "UK female, bright",
    "james": "UK male, narrator", "maya": "US female, soft",
}


def _breeze_group() -> list:
    from app.engines import breeze_voices
    return [(f"breeze:{vid}", f"{v['label']} · {_BREEZE_TAGS.get(vid, '')}".rstrip(" ·"))
            for vid, v in breeze_voices().items()]


VOICE_GROUPS = [
    # Breeze TTS 2: #2 open-weight model in blind listening tests (Artificial
    # Analysis, Dec 2026), ~275 ms to first audio on an M5 Pro, 5.5 GB.
    ("Breeze TTS 2 · most natural", _breeze_group()),
    # Ming-3.0: the best open model when every model reads in the same
    # cloned voice; ~1.3 s to first audio, 3.3 GB. Built-in English voices.
    ("Ming-3.0 · natural", [
        ("ming:US_Emma",         "Emma · US female"),
        ("ming:US_Stella",       "Stella · US female"),
        ("ming:US_James",        "James · US male"),
        ("ming:UK_Charlotte",    "Charlotte · UK female"),
        ("ming:UK_George",       "George · UK male"),
    ]),
    ("Kokoro · American English (fastest)", [
        ("kokoro:af_heart",      "Heart · US female · A"),
        ("kokoro:af_bella",      "Bella · US female · A−"),
        ("kokoro:af_nicole",     "Nicole · US female, ASMR · B−"),
        ("kokoro:af_aoede",      "Aoede · US female · C+"),
        ("kokoro:af_kore",       "Kore · US female · C+"),
        ("kokoro:af_sarah",      "Sarah · US female · C+"),
        ("kokoro:af_alloy",      "Alloy · US female · C"),
        ("kokoro:af_nova",       "Nova · US female · C"),
        ("kokoro:af_sky",        "Sky · US female · C−"),
        ("kokoro:af_jessica",    "Jessica · US female · D"),
        ("kokoro:af_river",      "River · US female · D"),
        ("kokoro:am_fenrir",     "Fenrir · US male · C+"),
        ("kokoro:am_michael",    "Michael · US male · C+"),
        ("kokoro:am_puck",       "Puck · US male · C+"),
        ("kokoro:am_echo",       "Echo · US male · D"),
        ("kokoro:am_eric",       "Eric · US male · D"),
        ("kokoro:am_liam",       "Liam · US male · D"),
        ("kokoro:am_onyx",       "Onyx · US male · D"),
        ("kokoro:am_santa",      "Santa · US male · D−"),
        ("kokoro:am_adam",       "Adam · US male · F+"),
    ]),
    ("Kokoro · British English", [
        ("kokoro:bf_emma",       "Emma · UK female · B−"),
        ("kokoro:bf_isabella",   "Isabella · UK female · C"),
        ("kokoro:bf_alice",      "Alice · UK female · D"),
        ("kokoro:bf_lily",       "Lily · UK female · D"),
        ("kokoro:bm_fable",      "Fable · UK male · C"),
        ("kokoro:bm_george",     "George · UK male · C"),
        ("kokoro:bm_lewis",      "Lewis · UK male · D+"),
        ("kokoro:bm_daniel",     "Daniel · UK male · D"),
    ]),
    ("Kokoro · Other Languages", [
        ("kokoro:ff_siwis",      "Siwis · French female · B−"),
        ("kokoro:ef_dora",       "Dora · Spanish female"),
        ("kokoro:em_alex",       "Alex · Spanish male"),
        ("kokoro:em_santa",      "Santa · Spanish male"),
        ("kokoro:if_sara",       "Sara · Italian female · C"),
        ("kokoro:im_nicola",     "Nicola · Italian male · C"),
        ("kokoro:pf_dora",       "Dora · Portuguese female"),
        ("kokoro:pm_alex",       "Alex · Portuguese male"),
        ("kokoro:pm_santa",      "Santa · Portuguese male"),
        ("kokoro:hf_alpha",      "Alpha · Hindi female · C"),
        ("kokoro:hf_beta",       "Beta · Hindi female · C"),
        ("kokoro:hm_omega",      "Omega · Hindi male · C"),
        ("kokoro:hm_psi",        "Psi · Hindi male · C"),
    ]),
    # Qwen3-TTS's nine preset speakers: ~250 ms to first audio streamed,
    # 4.2 GB. All nine are cross-lingual and read English; the label says
    # which language each one is native to, since that is what their
    # accent follows.
    ("Qwen3-TTS", [
        ("qwen3:ryan",        "Ryan · English male"),
        ("qwen3:aiden",       "Aiden · English male"),
        ("qwen3:serena",      "Serena · Chinese female"),
        ("qwen3:vivian",      "Vivian · Chinese female"),
        ("qwen3:eric",        "Eric · Chinese male"),
        ("qwen3:dylan",       "Dylan · Chinese male"),
        ("qwen3:uncle_fu",    "Uncle Fu · Chinese male"),
        ("qwen3:ono_anna",    "Ono Anna · Japanese female"),
        ("qwen3:sohee",       "Sohee · Korean female"),
    ]),
]

# Best engine first; Kokoro's three language groups stay together at the end.
# Empty groups (Breeze without its voices.json) are dropped.
_ENGINE_ORDER = ["breeze", "ming", "qwen3", "kokoro"]
VOICE_GROUPS = sorted((g for g in VOICE_GROUPS if g[1]),
                      key=lambda g: _ENGINE_ORDER.index(g[1][0][0].split(":")[0]))

# Flat (id, label) list in menu order; the settings window's popup button
# indexes into this, so its order must match what the menu shows.
VOICES = [entry for _, voices in VOICE_GROUPS for entry in voices]

SPEEDS = [0.8, 0.9, 1.0, 1.1, 1.25, 1.5, 1.75, 2.0]

_MENU_W = 270.0           # points; custom rows are this wide
_TAB = _MENU_W - 44       # right-aligned tag column inside the voice menu
_MOD_FLAGS = {"shift": 1 << 17, "ctrl": 1 << 18, "alt": 1 << 19, "cmd": 1 << 20}
_ALIASES = {"control": "ctrl", "option": "alt", "command": "cmd", "meta": "cmd"}


def voice_parts(voice_id: str) -> tuple[str, str]:
    """("breeze:ava") -> ("Ava", "US female, warm"), from VOICE_GROUPS."""
    for vid, label in VOICES:
        if vid == voice_id:
            name, _, tag = label.partition(" · ")
            return name, tag
    return voice_id.split(":")[-1], ""


def _key_equivalent(binding: str) -> tuple[str, int] | None:
    """'<shift>+<cmd>+r' -> ('r', shift|cmd), or None if not one printable key."""
    mask, key = 0, None
    for raw in (binding or "").split("+"):
        part = raw.strip().strip("<>").strip().lower()
        part = _ALIASES.get(part, part)
        if part in _MOD_FLAGS:
            mask |= _MOD_FLAGS[part]
        else:
            key = part
    if key is None or len(key) != 1 or not key.isprintable():
        return None
    return key, mask


def _symbol(name: str):
    return NSImage.imageWithSystemSymbolName_accessibilityDescription_(name, None)


def _label(text: str, size: float, bold=False, secondary=False) -> NSTextField:
    field = NSTextField.labelWithString_(text)
    field.setFont_(NSFont.boldSystemFontOfSize_(size) if bold else NSFont.systemFontOfSize_(size))
    if secondary:
        field.setTextColor_(NSColor.secondaryLabelColor())
    return field


def _tagged(name: str, tag: str) -> NSAttributedString:
    """'Ava' + right-aligned grey 'US female, warm', the way Mail lays out counts."""
    style = NSMutableParagraphStyle.alloc().init()
    style.setTabStops_([NSTextTab.alloc().initWithTextAlignment_location_options_(2, _TAB, {})])
    font = NSFont.menuFontOfSize_(0)
    text = NSMutableAttributedString.alloc().initWithString_attributes_(
        name, {NSFontAttributeName: font, NSParagraphStyleAttributeName: style})
    if tag:
        text.appendAttributedString_(NSAttributedString.alloc().initWithString_attributes_(
            "\t" + tag, {NSFontAttributeName: font, NSParagraphStyleAttributeName: style,
                         NSForegroundColorAttributeName: NSColor.secondaryLabelColor()}))
    return text


class _Target(NSObject):
    """Receives AppKit actions from the rows rumps doesn't build."""

    def initWithApp_(self, app):
        self = objc.super(_Target, self).init()
        if self is not None:
            self.app = app
        return self

    def pickVoice_(self, sender):
        self.app._pick_voice(sender.representedObject())

    def speedMoved_(self, sender):
        self.app._speed_moved(int(round(sender.doubleValue())))


class AloudApp(rumps.App):
    def __init__(self, on_read: Callable, on_stop: Callable,
                 restart_hotkeys_fn: Callable, open_settings_fn: Callable = None,
                 on_voice_change: Callable = None):
        super().__init__("aloud", title=None, icon=None, template=True, quit_button=None)
        # rumps hands this NSImage to the status item when it's created.
        self._icon_nsimage = icons.glyph()
        self._do_read = on_read
        self._do_stop = on_stop
        self._restart_hotkeys = restart_hotkeys_fn
        self._open_settings = open_settings_fn
        self._on_voice_change = on_voice_change
        self._target = _Target.alloc().initWithApp_(self)
        self._status: str | None = "Loading voice model…"
        self._error: str | None = None
        self._speaking = False
        self._levels = [0.0] * 5
        self._anim_t0 = 0.0

        self._read_item = rumps.MenuItem("Read Selection", callback=None)
        self._stop_item = rumps.MenuItem("Stop", callback=None)
        self._fix_item = rumps.MenuItem("Allow in Accessibility Settings…",
                                        callback=self._on_fix)
        self._voice_item = rumps.MenuItem("Voice")
        self._captions_item = rumps.MenuItem("Highlight Words While Reading",
                                             callback=self._on_captions_toggle)
        self._island_item = rumps.MenuItem("Show in Dynamic Island",
                                           callback=self._on_island_toggle)
        settings_item = rumps.MenuItem("Settings…", callback=self._on_open_settings)
        quit_item = rumps.MenuItem("Quit aloud", callback=rumps.quit_application)

        self.menu = [
            self._fix_item,
            self._read_item,
            self._stop_item,
            None,
            self._voice_item,
            None,
            self._captions_item,
            self._island_item,
            None,
            settings_item,
            quit_item,
        ]

        # Rows rumps can't build go straight into its NSMenu.
        ns = self._menu._menu
        self._header, self._header_status = self._make_header()
        header_item = NSMenuItem.alloc().init()
        header_item.setView_(self._header)
        ns.insertItem_atIndex_(header_item, 0)
        ns.insertItem_atIndex_(NSMenuItem.separatorItem(), 1)
        speed_item = NSMenuItem.alloc().init()
        speed_item.setView_(self._make_speed_row())
        ns.insertItem_atIndex_(speed_item, ns.indexOfItem_(self._voice_item._menuitem) + 1)

        self._voice_menu, self._voice_rows, self._voice_parents = self._make_voice_menu()
        self._voice_item._menuitem.setSubmenu_(self._voice_menu)

        self._read_item._menuitem.setImage_(_symbol("play.fill"))
        self._stop_item._menuitem.setImage_(_symbol("stop.fill"))
        self._voice_item._menuitem.setImage_(_symbol("waveform"))
        self._fix_item._menuitem.setImage_(_symbol("exclamationmark.triangle.fill"))
        self._set_key(settings_item, ",", _MOD_FLAGS["cmd"])
        self._set_key(quit_item, "q", _MOD_FLAGS["cmd"])

        self._anim_timer = rumps.Timer(self._animate, 1 / 15)
        # macOS silently pushes overflow status items off-screen when the
        # menu bar is full (especially next to a notch) — detect that and
        # tell the user, otherwise the app just looks like it didn't launch.
        self._visibility_timer = rumps.Timer(self._check_visibility, 6)
        self._visibility_timer.start()
        self._refresh()

    # ── Custom rows ────────────────────────────────────────────────────────────

    def _make_header(self):
        view = NSView.alloc().initWithFrame_(((0, 0), (_MENU_W, 42)))
        title = _label("aloud", 13, bold=True)
        title.setFrame_(((14, 21), (_MENU_W - 28, 17)))
        status = _label("", 11, secondary=True)
        status.setFrame_(((14, 5), (_MENU_W - 28, 15)))
        status.setLineBreakMode_(4)       # truncate tail
        view.addSubview_(title)
        view.addSubview_(status)
        return view, status

    def _make_speed_row(self):
        view = NSView.alloc().initWithFrame_(((0, 0), (_MENU_W, 46)))
        self._speed_label = _label("", 11, bold=True, secondary=True)
        self._speed_label.setFrame_(((14, 26), (_MENU_W - 28, 15)))
        lo = _label(f"{SPEEDS[0]:g}×", 11, secondary=True)
        lo.setFrame_(((14, 5), (30, 15)))
        hi = _label(f"{SPEEDS[-1]:g}×", 11, secondary=True)
        hi.setAlignment_(1)               # right
        hi.setFrame_(((_MENU_W - 44, 5), (30, 15)))
        slider = NSSlider.sliderWithValue_minValue_maxValue_target_action_(
            0, 0, len(SPEEDS) - 1, self._target, "speedMoved:")
        slider.setNumberOfTickMarks_(len(SPEEDS))
        slider.setAllowsTickMarkValuesOnly_(True)
        slider.setContinuous_(True)
        slider.setControlSize_(1)         # small
        slider.setFrame_(((46, 2), (_MENU_W - 96, 22)))
        self._speed_slider = slider
        for v in (self._speed_label, lo, hi, slider):
            view.addSubview_(v)
        return view

    def _make_voice_menu(self):
        """Best engine's voices inline; the rest one submenu per engine."""
        menu = NSMenu.alloc().init()
        rows: dict[str, NSMenuItem] = {}
        parents: dict[str, NSMenuItem] = {}

        def row(voice_id, label):
            name, _, tag = label.partition(" · ")
            item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(name, "pickVoice:", "")
            item.setAttributedTitle_(_tagged(name, tag))
            item.setTarget_(self._target)
            item.setRepresentedObject_(voice_id)
            rows[voice_id] = item
            return item

        engines: dict[str, list] = {}
        for group, voices in VOICE_GROUPS:
            engines.setdefault(voices[0][0].split(":")[0], []).append((group, voices))
        for n, (engine, groups) in enumerate(engines.items()):
            if n == 0:                    # the default engine, inline
                for group, voices in groups:
                    menu.addItem_(NSMenuItem.sectionHeaderWithTitle_(group))
                    for voice_id, label in voices:
                        menu.addItem_(row(voice_id, label))
                menu.addItem_(NSMenuItem.separatorItem())
                continue
            title = groups[0][0].split(" · ")[0] if len(groups) == 1 else engine.capitalize()
            ids = [v for _, voices in groups for v in voices]
            sub = NSMenu.alloc().init()
            for group, voices in groups:
                sub.addItem_(NSMenuItem.sectionHeaderWithTitle_(group))
                for voice_id, label in voices:
                    sub.addItem_(row(voice_id, label))
            menu.addItem_(NSMenuItem.sectionHeaderWithTitle_(
                title + {"kokoro": " · fastest", "ming": " · natural"}.get(engine, "")))
            names = [voice_parts(v)[0] for v, _ in ids]
            summary = (", ".join(names) if len(names) <= 5 else
                       f"{len(names)} voices" if engine == "kokoro" else
                       f"{', '.join(names[:2])} and {len(names) - 2} more")
            parent = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(summary, None, "")
            parent.setSubmenu_(sub)
            menu.addItem_(parent)
            for voice_id, _ in ids:
                parents[voice_id] = parent
        return menu, rows, parents

    @staticmethod
    def _set_key(item: rumps.MenuItem, key: str, mask: int):
        item._menuitem.setKeyEquivalent_(key)
        item._menuitem.setKeyEquivalentModifierMask_(mask)

    # ── State changes (main thread only) ───────────────────────────────────────

    def set_ready(self):
        """Model finished loading — enable Read/Stop."""
        self._status = None
        self._read_item.set_callback(self._on_read)
        self._stop_item.set_callback(self._on_stop)
        self._stop_loading_anim()
        self._refresh()

    def set_loading(self, message: str):
        """An engine is loading (or downloading): say so, disable Read/Stop."""
        self._status = message
        self._read_item.set_callback(None)
        self._stop_item.set_callback(None)
        if not self._speaking:
            self._anim_t0 = time.monotonic()
            self._anim_timer.start()
        self._refresh()

    def set_error(self, message: str):
        self._error = message
        self._stop_loading_anim()
        self._refresh()

    def clear_error(self):
        """The problem resolved itself (e.g. Accessibility was just granted)."""
        self._error = None
        if tts_ready():
            self.set_ready()
        else:
            self._refresh()

    def set_speaking(self, speaking: bool):
        self._speaking = speaking
        if speaking:
            self._anim_t0 = time.monotonic()
            self._anim_timer.start()
        else:
            self._anim_timer.stop()
            self._levels = [0.0] * 5
            self._set_glyph(icons.glyph())

    def _stop_loading_anim(self):
        if not self._speaking:
            self._anim_timer.stop()
            self._set_glyph(icons.glyph())

    # ── Status item animation ──────────────────────────────────────────────────

    def _set_glyph(self, image):
        try:
            self._nsapp.nsstatusitem.button().setImage_(image)
        except AttributeError:            # before the status item exists
            self._icon_nsimage = image

    def _animate(self, _):
        t = time.monotonic() - self._anim_t0
        if not self._speaking:            # loading: the bars breathe, dimmed
            phase = [0.5 + 0.5 * math.sin(t * 3.0 - i * 0.7) for i in range(5)]
            self._set_glyph(icons.glyph([0.15 + 0.5 * p for p in phase], alpha=0.55))
            return
        from app import player
        level_fn = getattr(player, "level", None)
        loud = level_fn() if level_fn else 0.55 + 0.35 * math.sin(t * 5.0)
        loud = min(1.0, max(0.0, loud))
        for i in range(5):
            # every bar follows the loudness; a per-bar wobble keeps it alive
            wobble = 0.5 + 0.5 * math.sin(t * 9.0 + i * 1.9)
            target = 0.08 + loud * (0.45 + 0.55 * wobble)
            rate = 0.6 if target > self._levels[i] else 0.25   # fast attack, slow release
            self._levels[i] += (target - self._levels[i]) * rate
        self._set_glyph(icons.glyph(self._levels))

    def _check_visibility(self, timer):
        timer.stop()
        try:
            item = self._nsapp.nsstatusitem
            frame = item.button().window().frame()
            print(f"status item: visible={item.isVisible()} length={item.length()} "
                  f"frame=({frame.origin.x},{frame.origin.y},{frame.size.width})",
                  flush=True)
            if not item.isVisible() or frame.origin.x < 0:
                # Force it back: clears any stale hidden state.
                item.setVisible_(True)
                recheck = rumps.Timer(self._recheck_visibility, 3)
                recheck.start()
                self._recheck_timer = recheck  # keep a ref so it fires
        except Exception as e:
            print(f"status item check failed: {e}", flush=True)

    def _recheck_visibility(self, timer):
        timer.stop()
        try:
            item = self._nsapp.nsstatusitem
            frame = item.button().window().frame()
            print(f"status item after force: visible={item.isVisible()} "
                  f"frame=({frame.origin.x},{frame.origin.y})", flush=True)
            if frame.origin.x < 0:
                rumps.notification(
                    "aloud is running — icon hidden",
                    "",
                    "macOS is keeping the aloud icon off the menu bar "
                    "(usually lack of space). Open aloud.app again for the "
                    "settings window. Hotkeys still work.",
                    sound=False,
                )
        except Exception:
            pass

    # ── Menu callbacks ─────────────────────────────────────────────────────────

    def _on_open_settings(self, _):
        if self._open_settings:
            self._open_settings()

    def _on_read(self, _):
        self._do_read()

    def _on_stop(self, _):
        self._do_stop()

    def _on_fix(self, _):
        NSWorkspace.sharedWorkspace().openURL_(NSURL.URLWithString_(
            "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"))

    def _pick_voice(self, voice_id: str):
        previous = config.get("voice")
        config.set("voice", voice_id)
        self._refresh()
        # Switching engines swaps models, which takes seconds (and a download
        # the first time) — main.py runs it off the main thread and calls
        # back with set_loading/set_ready/set_error.
        if self._on_voice_change and previous != voice_id:
            self._on_voice_change()

    def _speed_moved(self, index: int):
        speed = SPEEDS[max(0, min(len(SPEEDS) - 1, index))]
        if speed != config.get("speed"):
            config.set("speed", speed)
        self._speed_label.setStringValue_(f"Speed · {speed:g}×")

    def _on_captions_toggle(self, _):
        from app import highlighter
        enabled = not config.get("captions")
        config.set("captions", enabled)
        if not enabled:
            highlighter.hide()
        self._refresh()

    def _on_island_toggle(self, _):
        from app import island
        config.set("island", not _island_enabled())
        island.refresh()
        self._refresh()

    # ── Refresh ────────────────────────────────────────────────────────────────

    def _refresh(self):
        from app import tts
        cur_voice = config.get("voice")
        name, _ = voice_parts(cur_voice)
        engine = tts.engine_name(cur_voice.split(":")[0]) if ":" in cur_voice else "Kokoro"

        if self._error:
            status = f"⚠︎ {self._error}"
        elif self._status:
            status = self._status
        else:
            status = f"Ready · {name}, {engine}"
        self._header_status.setStringValue_(status)
        self._fix_item._menuitem.setHidden_(self._error is None)

        for voice_id, item in self._voice_rows.items():
            item.setState_(1 if voice_id == cur_voice else 0)
        for parent in set(self._voice_parents.values()):
            parent.setState_(0)
        if cur_voice in self._voice_parents:
            self._voice_parents[cur_voice].setState_(1)
        self._voice_item._menuitem.setAttributedTitle_(_tagged("Voice", name))

        speed = config.get("speed")
        index = min(range(len(SPEEDS)), key=lambda i: abs(SPEEDS[i] - speed))
        self._speed_slider.setDoubleValue_(index)
        self._speed_label.setStringValue_(f"Speed · {speed:g}×")

        for item, key in ((self._read_item, "hotkey_read"), (self._stop_item, "hotkey_stop")):
            base = item.title.split("   ")[0]
            equiv = _key_equivalent(config.get(key))
            if equiv:
                item.title = base
                self._set_key(item, *equiv)
            else:                         # e.g. F-keys: show it in the title instead
                item.title = f"{base}   {hotkeys.pretty(config.get(key))}"
                self._set_key(item, "", 0)
        self._captions_item.state = 1 if config.get("captions") else 0
        self._island_item.state = 1 if _island_enabled() else 0


def _island_enabled() -> bool:
    return config.get("island") is not False
