"""
The menu bar UI (rumps).

All methods here must be called on the main thread — main.py hops back with
AppHelper.callAfter before touching the menu. AppKit is not thread-safe, and
a rumps.Timer started off the main thread never fires at all.
"""

from typing import Callable

import rumps

from app import config, icons

# Kokoro's American voices, best first (upstream grades af_heart highest).
VOICES = [
    ("af_heart", "Heart (US, female)"),
    ("af_bella", "Bella (US, female)"),
    ("af_nicole", "Nicole (US, female)"),
    ("af_sky", "Sky (US, female)"),
    ("am_adam", "Adam (US, male)"),
    ("am_michael", "Michael (US, male)"),
    ("bf_emma", "Emma (UK, female)"),
    ("bf_isabella", "Isabella (UK, female)"),
    ("bm_george", "George (UK, male)"),
    ("bm_lewis", "Lewis (UK, male)"),
]

SPEEDS = [0.8, 0.9, 1.0, 1.1, 1.25, 1.5, 1.75, 2.0]

_STATUS_KEY = "Loading voice model…"   # menu dict key; the shown title varies


class AloudApp(rumps.App):
    def __init__(self, on_read: Callable, on_stop: Callable):
        self._icons = icons.render_all()
        super().__init__("aloud", icon=self._icons.get(icons.IDLE),
                         template=True, quit_button=None)
        self._on_read = on_read
        self._on_stop = on_stop
        self._pulse_on = False
        self._pulse_timer = rumps.Timer(self._pulse, 0.4)

        voice_menu = rumps.MenuItem("Voice")
        for name, label in VOICES:
            item = rumps.MenuItem(label, callback=self._make_voice_cb(name))
            item.state = name == config.get("voice")
            voice_menu.add(item)

        speed_menu = rumps.MenuItem("Speed")
        for speed in SPEEDS:
            item = rumps.MenuItem(f"{speed}×", callback=self._make_speed_cb(speed))
            item.state = abs(speed - config.get("speed")) < 1e-6
            speed_menu.add(item)

        self.menu = [
            rumps.MenuItem(_STATUS_KEY, callback=None),
            None,
            rumps.MenuItem("Read Selection", callback=self._on_read_clicked),
            rumps.MenuItem("Stop", callback=self._on_stop_clicked),
            None,
            voice_menu,
            speed_menu,
            None,
            self._captions_item(),
            None,
            rumps.MenuItem("Quit aloud", callback=rumps.quit_application),
        ]

    def _captions_item(self) -> rumps.MenuItem:
        item = rumps.MenuItem("Highlight While Speaking",
                              callback=self._on_captions_toggle)
        item.state = bool(config.get("captions"))
        return item

    def _on_captions_toggle(self, item):
        config.set("captions", not config.get("captions"))
        item.state = bool(config.get("captions"))

    # ── status ────────────────────────────────────────────────────────────────

    def set_ready(self):
        self.menu[_STATUS_KEY].title = "Ready — ⌃⇧R to read"

    def set_loading(self, message: str):
        self.menu[_STATUS_KEY].title = message

    def set_speaking(self, speaking: bool):
        if speaking:
            self._pulse_on = True
            self._pulse_timer.start()
        else:
            self._pulse_timer.stop()
            self.icon = self._icons.get(icons.IDLE)

    def _pulse(self, _):
        # rumps.Timer must be started from the main thread or it never fires.
        self._pulse_on = not self._pulse_on
        self.icon = self._icons.get(
            icons.SPEAK_2 if self._pulse_on else icons.SPEAK_1)

    # ── callbacks ─────────────────────────────────────────────────────────────

    def _on_read_clicked(self, _):
        self._on_read()

    def _on_stop_clicked(self, _):
        self._on_stop()

    def _make_voice_cb(self, name: str):
        def cb(item):
            config.set("voice", name)
            self._refresh()
        return cb

    def _make_speed_cb(self, speed: float):
        def cb(item):
            config.set("speed", speed)
            self._refresh()
        return cb

    def _refresh(self):
        for name, label in VOICES:
            self.menu["Voice"][label].state = name == config.get("voice")
        for speed in SPEEDS:
            self.menu["Speed"][f"{speed}×"].state = (
                abs(speed - config.get("speed")) < 1e-6)
