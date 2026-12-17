"""
In-place word highlighting — paints directly over the words in the source
app, like Apple's "Speak Selection" highlighting.

Works in any app whose text elements answer the standard Accessibility
query AXBoundsForRange (screen rect of a character range): Word, TextEdit,
Notes, Mail, native text fields, many others. When an app doesn't (e.g.
Chrome page content captured via clipboard), the caller falls back to the
caption overlay instead.

A transparent, click-through, full-screen panel hosts a view that draws:
  - a pale coral tint over every word of the current sentence,
  - a stronger coral highlight over the word being spoken
(the app icon's coral, #FF5A36, so the highlight reads as aloud's).
Word rects are re-queried as the spoken word advances, so highlights track
scrolling; if the current word's rect moved, the whole sentence is re-queried.

AX queries run on the caller's (player) thread; drawing hops to the main
thread via AppHelper.callAfter.
"""

import objc
from AppKit import (
    NSBackingStoreBuffered,
    NSBezierPath,
    NSColor,
    NSMakeRect,
    NSPanel,
    NSScreen,
    NSView,
    NSWindowStyleMaskBorderless,
    NSWindowStyleMaskNonactivatingPanel,
)
from ApplicationServices import (
    AXUIElementCopyParameterizedAttributeValue,
    AXValueCreate,
    AXValueGetValue,
    kAXValueCFRangeType,
    kAXValueCGRectType,
)
from CoreFoundation import CFRange
from PyObjCTools import AppHelper

_NSWindowCollectionBehaviorCanJoinAllSpaces = 1 << 0
_NSWindowCollectionBehaviorFullScreenAuxiliary = 1 << 8
_NSStatusWindowLevel = 25

_PAD = 1.5          # grow highlight rects slightly past the glyph bounds
_MOVE_TOLERANCE = 2  # px of rect drift that counts as "the page scrolled"

_panel = None
_view = None

# Set by begin_sentence on the player thread, read on later word() calls.
_ranges: list[tuple[int, int]] = []
_rects: list = []  # AX top-left-origin global rects, parallel to _ranges (None = off-screen)

_CORAL = NSColor.colorWithSRGBRed_green_blue_alpha_(1.0, 0.353, 0.212, 1.0)


class _HighlightView(NSView):
    def init(self):
        self = objc.super(_HighlightView, self).init()
        if self is None:
            return None
        self.tints = []
        self.accent = None
        return self

    def drawRect_(self, _dirty):
        _CORAL.colorWithAlphaComponent_(0.16).set()
        for r in self.tints:
            NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(r, 3.0, 3.0).fill()
        if self.accent is not None:
            _CORAL.colorWithAlphaComponent_(0.42).set()
            NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
                self.accent, 3.0, 3.0).fill()


# ── Public API (any thread) ────────────────────────────────────────────────────

def begin_sentence(element, ranges: list[tuple[int, int]]) -> bool:
    """Resolve screen rects for every word. Returns False (and draws nothing)
    when the element can't report them — caller should show captions instead."""
    global _ranges, _rects
    rects = [_rect_for_range(element, loc, length) for loc, length in ranges]
    visible = [r for r in rects if r is not None]
    if len(visible) < max(1, len(ranges) // 2):
        return False
    _ranges, _rects = list(ranges), rects
    AppHelper.callAfter(_show_main, rects, None)
    return True


def word(element, index: int, rng: tuple[int, int]):
    """Highlight word `index`; re-query so the highlight follows scrolling."""
    global _rects
    fresh = _rect_for_range(element, rng[0], rng[1])
    cached = _rects[index] if index < len(_rects) else None
    moved = (
        fresh is not None and cached is not None
        and (abs(fresh.origin.x - cached.origin.x) > _MOVE_TOLERANCE
             or abs(fresh.origin.y - cached.origin.y) > _MOVE_TOLERANCE)
    )
    if moved or (fresh is None) != (cached is None):
        _rects = [_rect_for_range(element, loc, length) for loc, length in _ranges]
        AppHelper.callAfter(_show_main, _rects, fresh)
    else:
        AppHelper.callAfter(_accent_main, fresh)


def hide():
    AppHelper.callAfter(_hide_main)


# ── AX (caller thread) ─────────────────────────────────────────────────────────

def _rect_for_range(element, location: int, length: int):
    """Global screen rect (top-left origin) of a UTF-16 range, or None."""
    try:
        param = AXValueCreate(kAXValueCFRangeType, CFRange(location, length))
        err, value = AXUIElementCopyParameterizedAttributeValue(
            element, "AXBoundsForRange", param, None)
        if err or value is None:
            return None
        ok, rect = AXValueGetValue(value, kAXValueCGRectType, None)
        if not ok:
            return None
        if rect.size.width <= 0 or rect.size.height <= 0 or rect.size.height > 300:
            return None
        return rect
    except Exception:
        return None


# ── Main-thread drawing ────────────────────────────────────────────────────────

def _ensure_panel():
    global _panel, _view
    if _panel is not None:
        return
    _panel = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
        NSMakeRect(0, 0, 100, 100),
        NSWindowStyleMaskBorderless | NSWindowStyleMaskNonactivatingPanel,
        NSBackingStoreBuffered,
        False,
    )
    _panel.setLevel_(_NSStatusWindowLevel)
    _panel.setOpaque_(False)
    _panel.setBackgroundColor_(NSColor.clearColor())
    _panel.setIgnoresMouseEvents_(True)
    _panel.setHidesOnDeactivate_(False)
    _panel.setHasShadow_(False)
    _panel.setCollectionBehavior_(
        _NSWindowCollectionBehaviorCanJoinAllSpaces
        | _NSWindowCollectionBehaviorFullScreenAuxiliary)
    _view = _HighlightView.alloc().init()
    _panel.setContentView_(_view)


def _to_cocoa(rect):
    """AX global (top-left origin) -> Cocoa global (bottom-left origin)."""
    primary_h = NSScreen.screens()[0].frame().size.height
    return (rect.origin.x, primary_h - rect.origin.y - rect.size.height,
            rect.size.width, rect.size.height)


def _screen_for(point):
    for screen in NSScreen.screens():
        f = screen.frame()
        if (f.origin.x <= point[0] <= f.origin.x + f.size.width
                and f.origin.y <= point[1] <= f.origin.y + f.size.height):
            return screen
    return NSScreen.screens()[0]


def _local(rect_cocoa, frame):
    x, y, w, h = rect_cocoa
    return NSMakeRect(x - frame.origin.x - _PAD, y - frame.origin.y - _PAD,
                      w + 2 * _PAD, h + 2 * _PAD)


def _show_main(rects, accent_rect):
    _ensure_panel()
    cocoa = [_to_cocoa(r) for r in rects if r is not None]
    if not cocoa:
        _hide_main()
        return
    frame = _screen_for((cocoa[0][0], cocoa[0][1])).frame()
    _panel.setFrame_display_(frame, False)
    _view.tints = [_local(c, frame) for c in cocoa]
    _view.accent = _local(_to_cocoa(accent_rect), frame) if accent_rect is not None else None
    _view.setNeedsDisplay_(True)
    _panel.orderFrontRegardless()


def _accent_main(accent_rect):
    if _panel is None or _view is None or not _panel.isVisible():
        return
    frame = _panel.frame()
    _view.accent = _local(_to_cocoa(accent_rect), frame) if accent_rect is not None else None
    _view.setNeedsDisplay_(True)


def _hide_main():
    if _panel is not None:
        _view.tints = []
        _view.accent = None
        _panel.orderOut_(None)
