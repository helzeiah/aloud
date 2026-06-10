"""
Grab the selection from whatever app is in front.

Two routes, fastest first:
  1. Accessibility API — ~3 ms, works in native apps (TextEdit, Word, Notes).
  2. Synthetic Cmd+C + pasteboard polling — ~80-100 ms, the only thing that
     works for web content in Chrome and Safari.

The clipboard route only trusts the pasteboard once changeCount actually
moves: without that check a failed copy silently reads whatever the user
copied an hour ago and reads it aloud.
"""

import time

import Quartz
from AppKit import NSPasteboard, NSWorkspace
from ApplicationServices import (
    AXUIElementCopyAttributeValue,
    AXUIElementCreateApplication,
    kAXFocusedUIElementAttribute,
    kAXSelectedTextAttribute,
)

_PLAIN_TEXT = "public.utf8-plain-text"
_C_KEYCODE = 0x08


def get_selected_text() -> str:
    text = _via_accessibility()
    if not text:
        text = _via_clipboard()
    return text


def _via_accessibility() -> str:
    try:
        pid = NSWorkspace.sharedWorkspace().frontmostApplication().processIdentifier()
        app = AXUIElementCreateApplication(pid)
        err, focused = AXUIElementCopyAttributeValue(
            app, kAXFocusedUIElementAttribute, None)
        if err or focused is None:
            return ""
        err, text = AXUIElementCopyAttributeValue(
            focused, kAXSelectedTextAttribute, None)
        if err or not text:
            return ""
        return str(text).strip()
    except Exception:
        return ""


def _via_clipboard() -> str:
    pb = NSPasteboard.generalPasteboard()
    before = pb.changeCount()
    previous = pb.stringForType_(_PLAIN_TEXT) or ""

    src = Quartz.CGEventSourceCreate(Quartz.kCGEventSourceStateCombinedSessionState)
    for down in (True, False):
        event = Quartz.CGEventCreateKeyboardEvent(src, _C_KEYCODE, down)
        Quartz.CGEventSetFlags(event, Quartz.kCGEventFlagMaskCommand)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)

    copied = False
    deadline = time.perf_counter() + 0.15
    while time.perf_counter() < deadline:
        time.sleep(0.001)
        if pb.changeCount() != before:
            copied = True
            break

    text = (pb.stringForType_(_PLAIN_TEXT) or "").strip() if copied else ""

    pb.clearContents()
    if previous:
        pb.setString_forType_(previous, _PLAIN_TEXT)
    return text
