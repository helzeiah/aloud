"""
Text capture, in priority order:

1. AX selected text (~3ms in native apps).
2. If the focused element exposes its full text + cursor position via AX and
   nothing is selected: everything after the cursor (read-from-here, e.g.
   mid-document in Word/TextEdit/Notes).
3. Clipboard fallback for apps with poor AX support (Chrome/Safari content):
   simulate Cmd+C and poll NSPasteboard. Only a *fresh* copy counts — if the
   pasteboard doesn't change, there was no selection, and we must NOT fall
   back to reading whatever the user copied earlier.
"""

import time
from typing import NamedTuple

import Quartz
from AppKit import NSPasteboard, NSWorkspace
from ApplicationServices import (
    AXUIElementCopyAttributeValue,
    AXUIElementCreateApplication,
    AXValueGetValue,
    kAXFocusedUIElementAttribute,
    kAXSelectedTextAttribute,
    kAXSelectedTextRangeAttribute,
    kAXValueAttribute,
    kAXValueCFRangeType,
)

_PLAIN_TEXT = "public.utf8-plain-text"


class Capture(NamedTuple):
    """Captured text plus, when it came via AX, the source element and the
    UTF-16 offset of text[0] within that element — enough to map every word
    back to screen coordinates for in-place highlighting."""
    text: str
    element: object = None   # AXUIElement, or None for the clipboard path
    base: int = 0            # UTF-16 offset (AX ranges are UTF-16 units)


def grab() -> Capture:
    focused = _focused_element()

    if focused is not None:
        selected = _ax_string(focused, kAXSelectedTextAttribute)
        if selected.strip():
            rng = _selected_range(focused)
            if rng is not None and rng[1] > 0:
                return Capture(selected, focused, rng[0])
            return Capture(selected)

        # The element tells us its text and cursor directly — trust it.
        # No selection there means "read from the cursor onward".
        after = _text_after_cursor(focused)
        if after is not None:
            text, base = after
            return Capture(text, focused, base)

    return Capture(_via_clipboard())


def get_selected_text() -> str:
    return grab().text.strip()


# ── Accessibility ──────────────────────────────────────────────────────────────

def _focused_element():
    try:
        pid = NSWorkspace.sharedWorkspace().frontmostApplication().processIdentifier()
        ax_app = AXUIElementCreateApplication(pid)
        err, focused = AXUIElementCopyAttributeValue(ax_app, kAXFocusedUIElementAttribute, None)
        return None if err else focused
    except Exception:
        return None


def _ax_string(element, attribute) -> str:
    try:
        err, value = AXUIElementCopyAttributeValue(element, attribute, None)
        return str(value) if not err and isinstance(value, str) else ""
    except Exception:
        return ""


def _selected_range(focused) -> tuple[int, int] | None:
    try:
        err, ax_range = AXUIElementCopyAttributeValue(
            focused, kAXSelectedTextRangeAttribute, None)
        if err or ax_range is None:
            return None
        ok, (location, length) = AXValueGetValue(ax_range, kAXValueCFRangeType, None)
        return (location, length) if ok and location >= 0 else None
    except Exception:
        return None


def _text_after_cursor(focused) -> tuple[str, int] | None:
    """(text after the insertion point, its UTF-16 offset), or None when the
    element doesn't expose value+range (caller then tries the clipboard)."""
    try:
        err, value = AXUIElementCopyAttributeValue(focused, kAXValueAttribute, None)
        if err or not isinstance(value, str) or not value:
            return None
        rng = _selected_range(focused)
        if rng is None:
            return None
        location = rng[0]
        # AX ranges count UTF-16 units; slice in UTF-16 space so astral
        # characters (emoji) before the cursor can't shift the offset.
        encoded = str(value).encode("utf-16-le")
        text = encoded[2 * location:].decode("utf-16-le", "ignore")
        return text, location
    except Exception:
        return None


# ── Clipboard fallback ─────────────────────────────────────────────────────────

def _via_clipboard() -> str:
    """Simulate Cmd+C via Quartz, poll NSPasteboard.changeCount() every 1ms.
    Returns "" if the pasteboard never changes (nothing was selected)."""
    pb = NSPasteboard.generalPasteboard()
    old_count = pb.changeCount()
    old_text = pb.stringForType_(_PLAIN_TEXT) or ""

    src = Quartz.CGEventSourceCreate(Quartz.kCGEventSourceStateCombinedSessionState)
    down = Quartz.CGEventCreateKeyboardEvent(src, 0x08, True)
    up = Quartz.CGEventCreateKeyboardEvent(src, 0x08, False)
    Quartz.CGEventSetFlags(down, Quartz.kCGEventFlagMaskCommand)
    Quartz.CGEventSetFlags(up, Quartz.kCGEventFlagMaskCommand)
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, down)
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, up)

    deadline = time.perf_counter() + 0.15
    copied = False
    while time.perf_counter() < deadline:
        time.sleep(0.001)
        if pb.changeCount() != old_count:
            copied = True
            break

    if not copied:
        return ""  # no selection — don't read stale clipboard content

    text = (pb.stringForType_(_PLAIN_TEXT) or "").strip()

    # Put the user's original clipboard back.
    pb.clearContents()
    if old_text:
        pb.setString_forType_(old_text, _PLAIN_TEXT)

    return text
