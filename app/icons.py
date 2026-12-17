"""
aloud's menu bar mark, drawn in code: the app icon's selection frame with
its five-bar waveform inside (macos/make_icon.py draws the full-colour app
icon from the same proportions).

Every image is a template drawn through a drawing handler, so it is sharp
at any backing scale and macOS tints it for light, dark and highlighted
menu bars. `glyph(levels)` scales each bar between a dot and its full
height; the menu bar animates them from the voice's loudness while reading.
"""

from AppKit import NSBezierPath, NSColor, NSImage

# Points. The frame keeps the icon's aspect (216 x 187 in the mockup).
WIDTH, HEIGHT = 19.0, 16.0
_STROKE = 1.5
_ARM = 5.2
_CORNER = 1.6
_BAR_W = 2.0
_BAR_PITCH = 3.05
_BAR_MAX = [2.9, 6.2, 10.5, 6.2, 2.9]     # the icon's bar heights, in points
_BAR_MIN = _BAR_W                         # a fully quiet bar is a dot

IDLE = [1.0] * 5


def glyph(levels=IDLE, alpha: float = 1.0) -> NSImage:
    """The mark with bar i at levels[i] (0 = dot, 1 = the icon's height)."""
    levels = [min(1.0, max(0.0, float(v))) for v in levels]

    def draw(rect):
        NSColor.blackColor().colorWithAlphaComponent_(1.0).set()
        _frame()
        NSColor.blackColor().colorWithAlphaComponent_(alpha).set()
        cy = HEIGHT / 2
        x0 = WIDTH / 2 - 2 * _BAR_PITCH
        for i, v in enumerate(levels):
            h = _BAR_MIN + (_BAR_MAX[i] - _BAR_MIN) * v
            x = x0 + i * _BAR_PITCH - _BAR_W / 2
            NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
                ((x, cy - h / 2), (_BAR_W, h)), _BAR_W / 2, _BAR_W / 2).fill()
        return True

    image = NSImage.imageWithSize_flipped_drawingHandler_((WIDTH, HEIGHT), False, draw)
    image.setTemplate_(True)
    image.setAccessibilityDescription_("aloud")
    return image


def _frame():
    """Four corner brackets: two arms each, round caps, a rounded corner."""
    inset = _STROKE / 2
    left, right = inset, WIDTH - inset
    bottom, top = inset, HEIGHT - inset
    path = NSBezierPath.bezierPath()
    path.setLineWidth_(_STROKE)
    path.setLineCapStyle_(1)              # NSLineCapStyleRound
    path.setLineJoinStyle_(1)             # NSLineJoinStyleRound
    for cx, cy, sx, sy in ((left, top, 1, -1), (right, top, -1, -1),
                           (left, bottom, 1, 1), (right, bottom, -1, 1)):
        path.moveToPoint_((cx + sx * _ARM, cy))
        path.appendBezierPathWithArcFromPoint_toPoint_radius_(
            (cx, cy), (cx, cy + sy * _ARM), _CORNER)
        path.lineToPoint_((cx, cy + sy * _ARM))
    path.stroke()
