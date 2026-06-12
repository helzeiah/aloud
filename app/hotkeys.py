"""
Global hotkeys via a Quartz event tap.

Unlike pynput's GlobalHotKeys, this tap *consumes* matched key events, so
Ctrl+Shift+R no longer also triggers the frontmost app's own binding
(e.g. Chrome's hard-reload, which wiped the selection it was about to read).

Also provides press-to-capture: capture_next() suppresses and records the
next combo the user presses, for the "change shortcut" menu flow.

Binding string format (same as the config file has always used):
    "<ctrl>+<shift>+r"   modifiers in any order, one non-modifier key.
"""

import threading

import Quartz

_MOD_MASKS = {
    "ctrl":  Quartz.kCGEventFlagMaskControl,
    "shift": Quartz.kCGEventFlagMaskShift,
    "alt":   Quartz.kCGEventFlagMaskAlternate,
    "cmd":   Quartz.kCGEventFlagMaskCommand,
}
_ALL_MODS = 0
for _m in _MOD_MASKS.values():
    _ALL_MODS |= _m

_MOD_ALIASES = {"control": "ctrl", "option": "alt", "command": "cmd", "meta": "cmd"}

_MOD_SYMBOLS = {"ctrl": "⌃", "alt": "⌥", "shift": "⇧", "cmd": "⌘"}
_MOD_ORDER = ["ctrl", "alt", "shift", "cmd"]

_NAMED_KEYS = {
    "space": 49, "tab": 48, "return": 36, "enter": 36, "esc": 53,
    "delete": 51, "left": 123, "right": 124, "down": 125, "up": 126,
    "home": 115, "end": 119, "page_up": 116, "page_down": 121,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97,
    "f7": 98, "f8": 100, "f9": 101, "f10": 109, "f11": 103, "f12": 111,
}
_ESC_KEYCODE = 53

_char_to_code: dict[str, int] = {}
_code_to_char: dict[int, str] = {}

_bindings: dict[tuple[int, int], object] = {}   # (mod_mask, keycode) -> callback
_bindings_lock = threading.Lock()
_capture_cb = None          # callback(binding_str | None) during press-to-capture
_tap = None
_runloop = None


# ── Key maps (current keyboard layout) ─────────────────────────────────────────

def _build_keymaps():
    """Translate keycodes 0–127 through the active layout, unmodified."""
    # A private event source has its own clean modifier state. Events made
    # with a None source consult the session state, which can hold latched
    # modifiers (e.g. from synthetic events) — then every keycode translates
    # to a control character and no binding parses. Zeroing the event's
    # flags is NOT sufficient; the source state still leaks in.
    src = Quartz.CGEventSourceCreate(Quartz.kCGEventSourceStatePrivate)
    for code in range(128):
        ev = Quartz.CGEventCreateKeyboardEvent(src, code, True)
        Quartz.CGEventSetFlags(ev, 0)
        length, chars = Quartz.CGEventKeyboardGetUnicodeString(ev, 4, None, None)
        if length != 1 or not chars or not chars.isprintable() or chars == " ":
            continue
        ch = chars.lower()
        # Lowest keycode wins: main-keyboard keys come before keypad duplicates.
        _char_to_code.setdefault(ch, code)
        _code_to_char.setdefault(code, ch)
    for name, code in _NAMED_KEYS.items():
        _char_to_code.setdefault(name, code)
        _code_to_char[code] = name


# ── Binding string parsing / formatting ────────────────────────────────────────

def parse(binding: str) -> tuple[int, int]:
    """'<ctrl>+<shift>+r' -> (mod_mask, keycode). Raises ValueError if invalid."""
    if not _char_to_code:
        _build_keymaps()
    mask, keycode = 0, None
    for raw in binding.lower().split("+"):
        part = raw.strip().strip("<>").strip()
        part = _MOD_ALIASES.get(part, part)
        if part in _MOD_MASKS:
            mask |= _MOD_MASKS[part]
        elif part in _char_to_code:
            keycode = _char_to_code[part]
        else:
            raise ValueError(f"unknown key: {raw!r}")
    if keycode is None:
        raise ValueError(f"no non-modifier key in {binding!r}")
    return mask, keycode


def pretty(binding: str) -> str:
    """'<ctrl>+<shift>+r' -> '⌃⇧R' for menu display."""
    mods, key = [], ""
    for raw in binding.lower().split("+"):
        part = _MOD_ALIASES.get(raw.strip().strip("<>").strip(), raw.strip().strip("<>").strip())
        if part in _MOD_SYMBOLS:
            mods.append(part)
        else:
            key = part
    mods.sort(key=_MOD_ORDER.index)
    key_label = {"space": "Space", "return": "↩", "esc": "⎋", "tab": "⇥",
                 "delete": "⌫", "left": "←", "right": "→", "up": "↑", "down": "↓",
                 "page_up": "⇞", "page_down": "⇟"}.get(key, key.upper())
    return "".join(_MOD_SYMBOLS[m] for m in mods) + key_label


def _format(mask: int, keycode: int) -> str | None:
    """(mod_mask, keycode) -> '<ctrl>+<shift>+r'."""
    key = _code_to_char.get(keycode)
    if not key:
        return None
    parts = [f"<{m}>" for m in _MOD_ORDER if mask & _MOD_MASKS[m]]
    parts.append(key)
    return "+".join(parts)


# ── Event tap ──────────────────────────────────────────────────────────────────

def _on_event(proxy, type_, event, refcon):
    global _capture_cb
    if type_ in (Quartz.kCGEventTapDisabledByTimeout,
                 Quartz.kCGEventTapDisabledByUserInput):
        Quartz.CGEventTapEnable(_tap, True)
        return event

    keycode = Quartz.CGEventGetIntegerValueField(event, Quartz.kCGKeyboardEventKeycode)
    mask = Quartz.CGEventGetFlags(event) & _ALL_MODS

    capture_cb = _capture_cb
    if capture_cb is not None:
        if keycode == _ESC_KEYCODE and mask == 0:
            _capture_cb = None
            threading.Thread(target=capture_cb, args=(None,), daemon=True).start()
            return None
        # Require ctrl/alt/cmd (or an F-key) so plain typing can't be captured.
        f_keys = set(_NAMED_KEYS[f] for f in _NAMED_KEYS if f.startswith("f"))
        if mask & (_MOD_MASKS["ctrl"] | _MOD_MASKS["alt"] | _MOD_MASKS["cmd"]) \
                or keycode in f_keys:
            combo = _format(mask, keycode)
            if combo:
                _capture_cb = None
                threading.Thread(target=capture_cb, args=(combo,), daemon=True).start()
                return None
        return None  # swallow everything else while capturing

    with _bindings_lock:
        callback = _bindings.get((mask, keycode))
    if callback:
        threading.Thread(target=callback, daemon=True).start()
        return None  # consume: the frontmost app never sees the hotkey
    return event


def start() -> bool:
    """Create the tap. Returns False if Accessibility permission is missing."""
    global _tap, _runloop
    _build_keymaps()

    _tap = Quartz.CGEventTapCreate(
        Quartz.kCGSessionEventTap,
        Quartz.kCGHeadInsertEventTap,
        Quartz.kCGEventTapOptionDefault,
        Quartz.CGEventMaskBit(Quartz.kCGEventKeyDown),
        _on_event,
        None,
    )
    if _tap is None:
        return False

    ready = threading.Event()

    def run():
        global _runloop
        _runloop = Quartz.CFRunLoopGetCurrent()
        source = Quartz.CFMachPortCreateRunLoopSource(None, _tap, 0)
        Quartz.CFRunLoopAddSource(_runloop, source, Quartz.kCFRunLoopCommonModes)
        Quartz.CGEventTapEnable(_tap, True)
        ready.set()
        Quartz.CFRunLoopRun()

    threading.Thread(target=run, daemon=True, name="hotkeys").start()
    ready.wait(timeout=5)
    return True


def set_bindings(bindings: dict[str, object]):
    """Replace all bindings. bindings: {'<ctrl>+<shift>+r': callback, ...}"""
    parsed = {}
    for combo, callback in bindings.items():
        try:
            parsed[parse(combo)] = callback
        except ValueError as e:
            print(f"hotkeys: skipping {combo!r}: {e}", flush=True)
    with _bindings_lock:
        _bindings.clear()
        _bindings.update(parsed)


def capture_next(callback):
    """Suppress and record the next combo pressed; callback(binding_str | None).
    Esc cancels (callback receives None)."""
    global _capture_cb
    _capture_cb = callback


def cancel_capture():
    global _capture_cb
    _capture_cb = None
