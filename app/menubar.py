"""
rumps menu bar app.

Native SF Symbol template icon (book when idle, pulsing speaker while
reading), native NSMenuItem checkmarks, mac-style shortcut display (⌃⇧R),
and press-to-capture shortcut recording.

All methods on AloudApp must be called on the main thread — main.py
marshals player-thread callbacks through AppHelper.callAfter.
"""

from typing import Callable

import rumps

from app import config, hotkeys, icons, login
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

_STATUS_KEY = "Loading voice model…"   # menu dict key; the shown title varies


class AloudApp(rumps.App):
    def __init__(self, on_read: Callable, on_stop: Callable,
                 restart_hotkeys_fn: Callable, open_settings_fn: Callable = None,
                 on_voice_change: Callable = None):
        self._icons = icons.render_all()
        super().__init__(
            "aloud",
            title=None if self._icons else "📖",
            icon=self._icons.get(icons.IDLE),
            template=True,
            quit_button=None,
        )
        self._do_read = on_read
        self._do_stop = on_stop
        self._restart_hotkeys = restart_hotkeys_fn
        self._open_settings = open_settings_fn
        self._on_voice_change = on_voice_change
        self._pulse_on = True
        self._has_error = False
        self._capturing: str | None = None  # config key being rebound, if any

        self._status_item = rumps.MenuItem(_STATUS_KEY)
        self._read_item = rumps.MenuItem("Read Selection", callback=None)
        self._stop_item = rumps.MenuItem("Stop", callback=None)

        # 41 voices is too many for one flat menu, so each language group gets
        # its own submenu under Voice.
        voice_menu = rumps.MenuItem("Voice")
        self._voice_items: dict[str, rumps.MenuItem] = {}
        for group, voices in VOICE_GROUPS:
            group_menu = rumps.MenuItem(group)
            for voice_id, label in voices:
                item = rumps.MenuItem(label, callback=self._make_voice_cb(voice_id))
                self._voice_items[voice_id] = item
                group_menu.add(item)
            voice_menu.add(group_menu)

        speed_menu = rumps.MenuItem("Speed")
        self._speed_items: dict[float, rumps.MenuItem] = {}
        for speed in SPEEDS:
            item = rumps.MenuItem(f"{speed:g}×", callback=self._make_speed_cb(speed))
            self._speed_items[speed] = item
            speed_menu.add(item)

        shortcut_menu = rumps.MenuItem("Shortcuts")
        self._hk_read_item = rumps.MenuItem("", callback=self._on_rebind_read)
        self._hk_stop_item = rumps.MenuItem("", callback=self._on_rebind_stop)
        shortcut_menu.add(self._hk_read_item)
        shortcut_menu.add(self._hk_stop_item)

        self._captions_item = rumps.MenuItem("Highlight While Speaking",
                                             callback=self._on_captions_toggle)
        self._login_item = rumps.MenuItem("Start at Login", callback=self._on_login_toggle)

        self.menu = [
            self._status_item,
            self._read_item,
            self._stop_item,
            None,
            voice_menu,
            speed_menu,
            self._captions_item,
            shortcut_menu,
            None,
            self._login_item,
            rumps.MenuItem("Settings…", callback=self._on_open_settings),
            None,
            rumps.MenuItem("Quit aloud", callback=rumps.quit_application),
        ]

        self._pulse_timer = rumps.Timer(self._pulse, 0.4)
        # macOS silently pushes overflow status items off-screen when the
        # menu bar is full (especially next to a notch) — detect that and
        # tell the user, otherwise the app just looks like it didn't launch.
        self._visibility_timer = rumps.Timer(self._check_visibility, 6)
        self._visibility_timer.start()
        self._refresh()

    # ── State changes (main thread only) ───────────────────────────────────────

    def set_ready(self):
        """Model finished loading — enable Read/Stop and drop the status row."""
        if not self._has_error and _STATUS_KEY in self.menu:
            del self.menu[_STATUS_KEY]
        self._read_item.set_callback(self._on_read)
        self._stop_item.set_callback(self._on_stop)

    def set_loading(self, message: str):
        """Another engine is loading — say so and disable Read/Stop meanwhile.

        The status row is keyed by its original title, so it is re-inserted
        under _STATUS_KEY and only then re-titled; changing a MenuItem's
        title does not re-key rumps' menu dict.
        """
        if self._has_error:
            return
        if _STATUS_KEY not in self.menu:
            self._status_item = rumps.MenuItem(_STATUS_KEY)
            self.menu.insert_before("Read Selection", self._status_item)
        self._status_item.title = message
        self._read_item.set_callback(None)
        self._stop_item.set_callback(None)

    def set_error(self, message: str):
        self._has_error = True
        self._status_item.title = f"⚠️ {message}"

    def clear_error(self):
        """The problem resolved itself (e.g. Accessibility was just granted)."""
        self._has_error = False
        if tts_ready():
            self.set_ready()
        else:
            self._status_item.title = _STATUS_KEY

    def set_speaking(self, speaking: bool):
        if speaking:
            self._pulse_on = True
            if self._icons:
                self.icon = self._icons[icons.SPEAK_2]
            else:
                self.title = "🔊"
            self._pulse_timer.start()
        else:
            self._pulse_timer.stop()
            if self._icons:
                self.icon = self._icons[icons.IDLE]
            else:
                self.title = "📖"

    def _pulse(self, _):
        self._pulse_on = not self._pulse_on
        if self._icons:
            self.icon = self._icons[icons.SPEAK_2 if self._pulse_on else icons.SPEAK_1]
        else:
            self.title = "🔊" if self._pulse_on else "📖"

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

    def _make_voice_cb(self, voice_id: str):
        def cb(_):
            previous = config.get("voice")
            config.set("voice", voice_id)
            self._refresh()
            # Switching between Kokoro and Qwen3 swaps models, which takes
            # seconds (and a download the first time) — main.py runs it off
            # the main thread and calls back with set_ready/set_error.
            if self._on_voice_change and previous != voice_id:
                self._on_voice_change()
        return cb

    def _make_speed_cb(self, speed: float):
        def cb(_):
            config.set("speed", speed)
            self._refresh()
        return cb

    # ── Shortcut rebinding (press-to-capture) ──────────────────────────────────

    def _on_rebind_read(self, _):
        self._begin_capture("hotkey_read", self._hk_read_item)

    def _on_rebind_stop(self, _):
        self._begin_capture("hotkey_stop", self._hk_stop_item)

    def _begin_capture(self, config_key: str, item: rumps.MenuItem):
        if self._capturing:
            hotkeys.cancel_capture()
        self._capturing = config_key
        item.title = "Press new shortcut…   ⎋ cancels"

        def done(combo):
            # called on a hotkeys thread — hop to main
            from PyObjCTools import AppHelper
            AppHelper.callAfter(self._finish_capture, config_key, combo)

        hotkeys.capture_next(done)

    def _finish_capture(self, config_key: str, combo: str | None):
        self._capturing = None
        if combo:
            config.set(config_key, combo)
            self._restart_hotkeys()
            rumps.notification("aloud", "", f"Shortcut set to {hotkeys.pretty(combo)}",
                               sound=False)
        self._refresh()

    def _on_captions_toggle(self, _):
        from app import highlighter
        enabled = not config.get("captions")
        config.set("captions", enabled)
        if not enabled:
            highlighter.hide()
        self._refresh()

    # ── Login item ─────────────────────────────────────────────────────────────

    def _on_login_toggle(self, _):
        login.set_enabled(not login.is_enabled())
        if login.needs_approval():
            login.open_settings()
        self._refresh()

    # ── Refresh ────────────────────────────────────────────────────────────────

    def _refresh(self):
        cur_voice = config.get("voice")
        cur_speed = config.get("speed")
        hk_read = config.get("hotkey_read")
        hk_stop = config.get("hotkey_stop")

        for voice_id, item in self._voice_items.items():
            item.state = 1 if voice_id == cur_voice else 0
        for speed, item in self._speed_items.items():
            item.state = 1 if speed == cur_speed else 0

        self._read_item.title = f"Read Selection   {hotkeys.pretty(hk_read)}"
        self._stop_item.title = f"Stop   {hotkeys.pretty(hk_stop)}"
        self._hk_read_item.title = f"Read Selection…   {hotkeys.pretty(hk_read)}"
        self._hk_stop_item.title = f"Stop…   {hotkeys.pretty(hk_stop)}"
        self._captions_item.state = 1 if config.get("captions") else 0
        self._login_item.state = 1 if login.is_enabled() else 0
        self._login_item.set_callback(self._on_login_toggle if login.available() else None)
