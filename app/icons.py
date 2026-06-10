"""
Render SF Symbols to template PNGs for the menu bar.

rumps only accepts file paths for status item icons, so each symbol is
rasterized once per launch into ~/.config/aloud/icons/. Rendered at
40px and displayed at 20pt (rumps sets the NSImage size), so they're sharp on
retina. Template mode makes them adapt to light/dark menu bars — that's what
makes the app look native instead of an emoji.
"""

from pathlib import Path

from AppKit import (
    NSBitmapImageRep,
    NSBitmapImageFileTypePNG,
    NSCompositingOperationSourceOver,
    NSDeviceRGBColorSpace,
    NSGraphicsContext,
    NSImage,
    NSImageSymbolConfiguration,
)

_ICON_DIR = Path.home() / ".config" / "aloud" / "icons"
_PX = 40

IDLE = "idle"
SPEAK_1 = "speak1"
SPEAK_2 = "speak2"

# First available symbol name wins (newer names first, fallbacks for older macOS).
_SYMBOLS = {
    IDLE:    ["book.closed.fill", "book.fill", "text.book.closed"],
    SPEAK_1: ["speaker.wave.1.fill", "speaker.1.fill", "speaker.fill"],
    SPEAK_2: ["speaker.wave.3.fill", "speaker.3.fill", "speaker.fill"],
}


def render_all() -> dict[str, str]:
    """Render every icon; returns {name: png_path}. Empty dict if SF Symbols
    are unavailable (caller falls back to emoji titles)."""
    _ICON_DIR.mkdir(parents=True, exist_ok=True)
    paths: dict[str, str] = {}
    for name, candidates in _SYMBOLS.items():
        dest = _ICON_DIR / f"{name}.png"
        for symbol in candidates:
            if _render(symbol, dest):
                paths[name] = str(dest)
                break
    return paths if len(paths) == len(_SYMBOLS) else {}


def _render(symbol: str, dest: Path) -> bool:
    image = NSImage.imageWithSystemSymbolName_accessibilityDescription_(symbol, None)
    if image is None:
        return False
    config = NSImageSymbolConfiguration.configurationWithPointSize_weight_(_PX * 0.62, 0.0)
    image = image.imageWithSymbolConfiguration_(config) or image

    rep = NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
        None, _PX, _PX, 8, 4, True, False, NSDeviceRGBColorSpace, 0, 0)
    if rep is None:
        return False

    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.setCurrentContext_(
        NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep))
    size = image.size()
    scale = min(_PX / size.width, _PX / size.height)
    w, h = size.width * scale, size.height * scale
    image.drawInRect_fromRect_operation_fraction_(
        (((_PX - w) / 2, (_PX - h) / 2), (w, h)),
        ((0, 0), (0, 0)),
        NSCompositingOperationSourceOver,
        1.0,
    )
    NSGraphicsContext.restoreGraphicsState()

    data = rep.representationUsingType_properties_(NSBitmapImageFileTypePNG, {})
    return bool(data and data.writeToFile_atomically_(str(dest), True))
