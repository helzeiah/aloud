"""Draw aloud's app icon and write macos/resources/AppIcon.icns.

    .venv/bin/python macos/make_icon.py

The design is the user's: a cream squircle, four dark corner brackets (a
selection frame) and a coral five-bar waveform: selected text, heard. The
geometry below was measured from their 312x338 mockup and mapped onto
Apple's 1024 icon grid (an 824 pt body inset 100 pt, room for the shadow).
Small sizes are drawn, not shrunk: below 64 px the strokes thicken so the
frame doesn't dissolve into grey.
"""
import math
import subprocess
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter

HERE = Path(__file__).parent
OUT = HERE / "resources" / "AppIcon.icns"
SS = 4                                   # supersampling factor

# Mockup measurements (px), and the squircle they sit in.
SQ_X0, SQ_X1, SQ_Y0, SQ_Y1 = 8.5, 308.0, 11.5, 321.0
BARS = [(87.5, 34), (122.5, 72), (159.0, 123), (195.5, 72), (230.0, 34)]   # (centre x, height)
BAR_W, BAR_CY = 24.0, 170.5
BRACKETS = (50.0, 266.0, 76.0, 263.0)    # outer extent: x0, x1, y0, y1
ARM, STROKE, OUTER_R = 59.0, 15.5, 17.0

CREAM = ((249, 243, 233), (243, 234, 217))
CORAL = ((237, 121, 98), (233, 101, 76))
INK = ((52, 56, 62), (36, 40, 46))


def gx(x):  # mockup x -> 1024 grid
    return 100 + 824 * (x - SQ_X0) / (SQ_X1 - SQ_X0)


def gy(y):
    return 100 + 824 * (y - SQ_Y0) / (SQ_Y1 - SQ_Y0)


def g(v):   # mockup length -> grid length
    return 824 * v / (SQ_X1 - SQ_X0)


def squircle_mask(size):
    """The 824 pt body as a rounded rectangle; radius 0.245 of the side
    matches the mockup's corners (its diagonal inset is 7.8% of the width)."""
    s = size * SS
    m = Image.new("L", (s, s), 0)
    a, b = 100 * s / 1024, 924 * s / 1024
    ImageDraw.Draw(m).rounded_rectangle([a, a, b, b], radius=0.245 * (b - a), fill=255)
    return m


def vgradient(size, top, bottom, y0=0.0, y1=1.0):
    s = size * SS
    t = np.clip((np.linspace(0, 1, s) - y0) / max(1e-6, y1 - y0), 0, 1)[:, None]
    rgb = [np.repeat(top[i] + (bottom[i] - top[i]) * t, s, axis=1) for i in range(3)]
    return Image.fromarray(np.stack(rgb, -1).astype(np.uint8))


def draw(size):
    k = size * SS / 1024                 # grid -> pixels
    boost = 1.0 if size >= 64 else (1.35 if size >= 32 else 1.7)
    canvas = Image.new("RGBA", (size * SS, size * SS), (0, 0, 0, 0))

    body = squircle_mask(size)
    shadow = Image.new("L", body.size, 0)
    shadow.paste(body.point(lambda p: int(p * 0.32)), (0, int(10 * k)))
    shadow = shadow.filter(ImageFilter.GaussianBlur(14 * k))
    canvas.paste(Image.new("RGBA", body.size, (40, 30, 20, 255)), (0, 0), shadow)
    canvas.paste(vgradient(size, *CREAM, 100 / 1024, 924 / 1024), (0, 0), body)

    # hairline edge so the cream doesn't melt into light backgrounds
    edge = ImageChops.subtract(body, body.filter(ImageFilter.MinFilter(max(3, int(2 * k) | 1))))
    canvas.paste(Image.new("RGBA", body.size, (120, 100, 80, 255)), (0, 0), edge.point(lambda p: int(p * 0.18)))

    art = Image.new("L", body.size, 0)
    d = ImageDraw.Draw(art)
    # bars
    w = g(BAR_W) * k * boost
    for cx, h in BARS:
        x, hh = gx(cx) * k, g(h) * k * (1 if boost == 1 else 1.08)
        y = gy(BAR_CY) * k
        d.rounded_rectangle([x - w / 2, y - hh / 2, x + w / 2, y + hh / 2], radius=w / 2, fill=255)
    bars = art.copy()

    # brackets: a thick centreline (arm, quarter arc, arm) with round caps
    br = Image.new("L", body.size, 0)
    d = ImageDraw.Draw(br)
    t = g(STROKE) * k * boost
    arm = g(ARM) * k
    rc = max(1.0, (g(OUTER_R) * k * (1 if boost == 1 else 1.15)) - t / 2)
    x0, x1, y0, y1 = (gx(BRACKETS[0]) * k, gx(BRACKETS[1]) * k, gy(BRACKETS[2]) * k, gy(BRACKETS[3]) * k)
    # each L: a quarter ring at the corner, two straight arms, round caps
    arcs = {(1, 1): (180, 270), (-1, 1): (270, 360), (1, -1): (90, 180), (-1, -1): (0, 90)}
    for (cx, cy, sx, sy) in ((x0, y0, 1, 1), (x1, y0, -1, 1), (x0, y1, 1, -1), (x1, y1, -1, -1)):
        kx, ky = cx + sx * t / 2, cy + sy * t / 2          # centreline corner
        ax, ay = kx + sx * rc, ky + sy * rc                # arc centre
        R = rc + t / 2
        d.arc([ax - R, ay - R, ax + R, ay + R], *arcs[(sx, sy)], fill=255, width=max(1, round(t)))
        hx = cx + sx * (arm - t / 2)                       # cap centres
        vy = cy + sy * (arm - t / 2)
        d.rectangle([min(ax, hx), min(cy, cy + sy * t), max(ax, hx), max(cy, cy + sy * t)], fill=255)
        d.rectangle([min(cx, cx + sx * t), min(ay, vy), max(cx, cx + sx * t), max(ay, vy)], fill=255)
        for ex, ey in ((hx, ky), (kx, vy)):
            d.ellipse([ex - t / 2, ey - t / 2, ex + t / 2, ey + t / 2], fill=255)

    canvas.paste(vgradient(size, *CORAL, gy(BAR_CY - 62) / 1024, gy(BAR_CY + 62) / 1024), (0, 0), bars)
    canvas.paste(vgradient(size, *INK, gy(BRACKETS[2]) / 1024, gy(BRACKETS[3]) / 1024), (0, 0), br)
    return canvas.resize((size, size), Image.LANCZOS)


def main():
    sizes = {"16x16": 16, "16x16@2x": 32, "32x32": 32, "32x32@2x": 64, "128x128": 128,
             "128x128@2x": 256, "256x256": 256, "256x256@2x": 512, "512x512": 512, "512x512@2x": 1024}
    cache = {}
    with tempfile.TemporaryDirectory() as tmp:
        iconset = Path(tmp) / "AppIcon.iconset"
        iconset.mkdir()
        for name, px in sizes.items():
            if px not in cache:
                cache[px] = draw(px)
            cache[px].save(iconset / f"icon_{name}.png")
        OUT.parent.mkdir(exist_ok=True)
        subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(OUT)], check=True)
    cache[1024].save(HERE / "resources" / "AppIcon-1024.png")
    print("wrote", OUT)


if __name__ == "__main__":
    main()
