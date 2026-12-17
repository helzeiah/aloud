"""
Floating caption overlay — Apple Live Captions style.

A borderless, non-activating, click-through frosted panel at the bottom of
the screen showing the sentence being spoken; the current word is
highlighted, upcoming words are dimmed (karaoke style).

Thread-safe: public functions may be called from any thread; all AppKit work
hops to the main thread via AppHelper.callAfter.
"""

from AppKit import (
    NSAttributedString,
    NSBackingStoreBuffered,
    NSBackgroundColorAttributeName,
    NSBezierPath,
    NSColor,
    NSFont,
    NSFontAttributeName,
    NSForegroundColorAttributeName,
    NSImage,
    NSImageResizingModeStretch,
    NSMakeRect,
    NSMutableParagraphStyle,
    NSPanel,
    NSParagraphStyleAttributeName,
    NSScreen,
    NSTextField,
    NSVisualEffectView,
    NSWindowStyleMaskBorderless,
    NSWindowStyleMaskNonactivatingPanel,
)
from PyObjCTools import AppHelper

_FONT_SIZE = 19
_PAD_X, _PAD_Y = 26, 18
_MAX_WIDTH_FRACTION = 0.55
_BOTTOM_MARGIN = 110

_NSWindowCollectionBehaviorCanJoinAllSpaces = 1 << 0
_NSWindowCollectionBehaviorFullScreenAuxiliary = 1 << 8
_NSStatusWindowLevel = 25
_NSVisualEffectMaterialHUDWindow = 13

_panel = None
_label = None
_effect = None
_words: list[str] = []
_offsets: list[tuple[int, int]] = []  # (start, length) of each word in the joined text


def show_sentence(words: list[str]):
    AppHelper.callAfter(_show_sentence_main, list(words))


def highlight_word(index: int):
    AppHelper.callAfter(_highlight_main, index)


def hide():
    AppHelper.callAfter(_hide_main)


# ── Main-thread implementation ─────────────────────────────────────────────────

def _rounded_mask(radius: float) -> NSImage:
    """Stretchable rounded-rect template that clips the visual effect view."""
    size = radius * 2 + 1
    image = NSImage.alloc().initWithSize_((size, size))
    image.lockFocus()
    NSColor.blackColor().set()
    NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
        ((0, 0), (size, size)), radius, radius).fill()
    image.unlockFocus()
    image.setCapInsets_((radius, radius, radius, radius))
    image.setResizingMode_(NSImageResizingModeStretch)
    return image


def _ensure_panel():
    global _panel, _label, _effect
    if _panel is not None:
        return

    _panel = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
        NSMakeRect(0, 0, 400, 80),
        NSWindowStyleMaskBorderless | NSWindowStyleMaskNonactivatingPanel,
        NSBackingStoreBuffered,
        False,
    )
    _panel.setLevel_(_NSStatusWindowLevel)
    _panel.setOpaque_(False)
    _panel.setBackgroundColor_(NSColor.clearColor())
    _panel.setIgnoresMouseEvents_(True)
    _panel.setHidesOnDeactivate_(False)
    _panel.setHasShadow_(True)
    _panel.setCollectionBehavior_(
        _NSWindowCollectionBehaviorCanJoinAllSpaces
        | _NSWindowCollectionBehaviorFullScreenAuxiliary)

    _effect = NSVisualEffectView.alloc().initWithFrame_(NSMakeRect(0, 0, 400, 80))
    _effect.setMaterial_(_NSVisualEffectMaterialHUDWindow)
    _effect.setBlendingMode_(0)  # behind window
    _effect.setState_(1)         # active
    # Rounded corners need a real mask image: the vibrancy backdrop ignores
    # layer cornerRadius, leaving a square box visible behind the corners.
    _effect.setMaskImage_(_rounded_mask(16.0))
    _panel.setContentView_(_effect)

    _label = NSTextField.alloc().initWithFrame_(NSMakeRect(_PAD_X, _PAD_Y, 348, 44))
    _label.setBezeled_(False)
    _label.setDrawsBackground_(False)
    _label.setEditable_(False)
    _label.setSelectable_(False)
    _label.cell().setWraps_(True)
    _effect.addSubview_(_label)


def _attributed(highlight_index: int) -> NSAttributedString:
    text = " ".join(_words)
    para = NSMutableParagraphStyle.alloc().init()
    para.setAlignment_(2)  # center
    para.setLineSpacing_(3.0)
    base = {
        NSFontAttributeName: NSFont.systemFontOfSize_weight_(_FONT_SIZE, 0.23),
        NSForegroundColorAttributeName: NSColor.labelColor(),
        NSParagraphStyleAttributeName: para,
    }
    result = NSAttributedString.alloc().initWithString_attributes_(text, base).mutableCopy()

    for i, (start, length) in enumerate(_offsets):
        if i < highlight_index:
            continue  # already spoken: full label color
        if i == highlight_index:
            result.addAttribute_value_range_(
                NSBackgroundColorAttributeName,
                NSColor.colorWithSRGBRed_green_blue_alpha_(1.0, 0.353, 0.212, 1.0), (start, length))
            result.addAttribute_value_range_(
                NSForegroundColorAttributeName, NSColor.whiteColor(), (start, length))
        else:
            result.addAttribute_value_range_(
                NSForegroundColorAttributeName, NSColor.secondaryLabelColor(), (start, length))
    return result


def _layout():
    screen = NSScreen.mainScreen()
    if screen is None:
        return
    visible = screen.visibleFrame()
    max_text_width = min(visible.size.width * _MAX_WIDTH_FRACTION, 760.0)

    attr = _label.attributedStringValue()
    bounds = attr.boundingRectWithSize_options_((max_text_width, 10000.0), 1)  # uses line fragment origin
    text_w = min(max(bounds.size.width + 8, 120), max_text_width)
    text_h = bounds.size.height + 6

    panel_w = text_w + 2 * _PAD_X
    panel_h = text_h + 2 * _PAD_Y
    x = visible.origin.x + (visible.size.width - panel_w) / 2
    y = visible.origin.y + _BOTTOM_MARGIN

    _panel.setFrame_display_(NSMakeRect(x, y, panel_w, panel_h), True)
    _effect.setFrame_(NSMakeRect(0, 0, panel_w, panel_h))
    _label.setFrame_(NSMakeRect(_PAD_X, _PAD_Y, text_w, text_h))


def _show_sentence_main(words: list[str]):
    global _words, _offsets
    _ensure_panel()
    _words = words
    _offsets = []
    pos = 0
    for w in words:
        _offsets.append((pos, len(w)))
        pos += len(w) + 1

    _label.setAttributedStringValue_(_attributed(-1))
    _layout()
    _panel.orderFrontRegardless()


def _highlight_main(index: int):
    if _panel is None or not _words:
        return
    _label.setAttributedStringValue_(_attributed(index))


def _hide_main():
    global _words, _offsets
    _words, _offsets = [], []
    if _panel is not None:
        _panel.orderOut_(None)
