"""Generate the logo options for the design review as SVG files.

    .venv/bin/python design/logos/make.py

Each option writes <name>-icon.svg (1024 app-icon grid) and <name>-glyph.svg
(menu bar mark, white, drawn for an 18 pt tall slot). Wordmark options also
write <name>-wordmark.svg on a transparent background.
"""
import math
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).parent
CORAL = "#ff5a36"
INK = "#16161a"
SQUIRCLE = '<rect x="100" y="100" width="824" height="824" rx="185" fill="{fill}"/>'


def svg(view, body, w=None, h=None):
    size = f' width="{w}" height="{h}"' if w else ""
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{view}"{size}>{body}</svg>\n'


def icon(bg_defs, bg_fill, art):
    return svg("0 0 1024 1024", bg_defs + SQUIRCLE.format(fill=bg_fill) + art)


def fit(content_w, content_h, box_w, box_h, cx, cy):
    s = min(box_w / content_w, box_h / content_h)
    return s, cx - content_w * s / 2, cy - content_h * s / 2


# ---------------------------------------------------------------- 1. One line
# "a" plus "loud" drawn by one continuous wave: the l is a pulse, the o and
# the bowl of the d are loops, the u is a trough, and the line trails off
# after the d like a sound decaying. Baseline 290, x-height 170, ascender 60.
def one_line():
    a = ('<circle cx="85" cy="230" r="60"/>'
         '<path d="M145 170V290"/>')
    loud = ("M190 290"
            "C212 290 216 60 226 60C236 60 240 290 262 290"        # l: a pulse
            "L330 290A60 60 0 0 0 330 170A60 60 0 0 0 330 290"      # o: a loop
            "C372 290 404 170 416 170"                              # rise into u
            "C416 322 508 322 508 170L508 290"                      # u: a trough
            "L596 290A60 60 0 0 0 596 170A60 60 0 0 0 596 290"      # d: bowl
            "L634 290C650 290 652 60 662 60C672 60 674 290 690 290"  # d: stem
            "C706 290 706 246 722 246C738 246 738 290 754 290"      # decaying tail
            "C766 290 766 316 778 316C790 316 790 290 802 290"
            "C811 290 811 278 820 278C829 278 829 290 838 290")
    W, H, X0, Y0 = 893, 300, 7, 40      # bounding box incl. stroke

    def mark(a_col, line_col, sw=30):
        return (f'<g fill="none" stroke-linecap="round" stroke-linejoin="round" stroke-width="{sw}">'
                f'<g stroke="{a_col}">{a}</g><path d="{loud}" stroke="{line_col}"/></g>')

    s, x, y = fit(W, H, 680, 400, 512, 520)
    art = f'<g transform="translate({x:.1f} {y:.1f}) scale({s:.4f}) translate({-X0} {-Y0})">{mark("#fff", CORAL, 34)}</g>'
    defs = ('<defs><linearGradient id="g1" x1="0" y1="0" x2="0" y2="1">'
            '<stop offset="0" stop-color="#2a2a30"/><stop offset="1" stop-color="#0e0e11"/></linearGradient></defs>')
    write("one-line", icon(defs, "url(#g1)", art),
          svg(f"{X0} {Y0} {W} {H}", mark("#fff", "#fff", 40), 60, 20),
          svg(f"{X0} {Y0} {W} {H}", mark("currentColor", CORAL)))


# --------------------------------------------------------------- 2. Equalizer
# "loud" set in Futura Bold and resliced into rounded vertical bars, so from a
# distance the word reads as a level meter. The "a" stays a solid letter.
def equalizer():
    size = 600
    a_font = ImageFont.truetype("/System/Library/Fonts/Supplemental/Futura.ttc", size, index=2)
    img = Image.new("L", (2400, 900), 0)
    d = ImageDraw.Draw(img)
    d.text((40, 60), "aloud", font=a_font, fill=255)
    a_w = d.textlength("a", font=a_font)
    m = np.array(img) > 127
    ys, xs = np.nonzero(m)
    top, bot, left, right = ys.min(), ys.max(), xs.min(), xs.max()
    split = int(40 + a_w + 6)
    pitch, bar = 34, 21
    rects = []
    for cx in range(split + pitch // 2, right + 1, pitch):
        col = m[:, cx - 3:cx + 4].any(axis=1)
        y = top
        while y <= bot:
            if col[y]:
                y1 = y
                while y <= bot and col[y]:
                    y += 1
                if y - y1 > 10:
                    rects.append((cx - bar / 2, y1, bar, y - y1))
            y += 1
    # the "a" as an outline-free silhouette: trace it as a path via image -> svg rects
    # is too heavy, so keep it as a text glyph converted to a high-res run-length path.
    a_rects = []
    for yy in range(top, bot + 1, 2):
        row = m[yy, left:split]
        xx = 0
        while xx < row.size:
            if row[xx]:
                x1 = xx
                while xx < row.size and row[xx]:
                    xx += 1
                a_rects.append((left + x1, yy, xx - x1, 2))
            xx += 1
    W, H = right - left + 20, bot - top + 20
    X0, Y0 = left - 10, top - 10

    def mark(a_col, bars_col):
        a_path = "".join(f"M{x} {y}h{w}v{h}h{-w}z" for x, y, w, h in a_rects)
        bars = "".join(f'<rect x="{x:.1f}" y="{y}" width="{w}" height="{h}" rx="{w/2}"/>'
                       for x, y, w, h in rects)
        return f'<path d="{a_path}" fill="{a_col}"/><g fill="{bars_col}">{bars}</g>'

    s, x, y = fit(W, H, 660, 420, 512, 512)
    art = f'<g transform="translate({x:.1f} {y:.1f}) scale({s:.4f}) translate({-X0} {-Y0})">{mark("#fff", "#fff")}</g>'
    defs = ('<defs><linearGradient id="g2" x1="0" y1="0" x2="0" y2="1">'
            f'<stop offset="0" stop-color="#ff7a4f"/><stop offset="1" stop-color="#f04a28"/></linearGradient></defs>')
    write("equalizer", icon(defs, "url(#g2)", art),
          svg(f"{X0} {Y0} {W} {H}", mark("#fff", "#fff"), round(18 * W / H), 18),
          svg(f"{X0} {Y0} {W} {H}", mark("currentColor", CORAL)))


# ---------------------------------------------------------------- 3. Vibrate
# Monoline letters whose strokes vibrate like a plucked string: the "a" is
# still, "loud" shakes. Same skeleton as One line, drawn letter by letter.
def vibrate():
    def poly(points):
        return "M" + "L".join(f"{x:.1f} {y:.1f}" for x, y in points)

    def wiggle(pts, amp=9.0, wl=46.0):
        pts = np.asarray(pts, float)
        seg = np.diff(pts, axis=0)
        s = np.concatenate([[0], np.cumsum(np.hypot(seg[:, 0], seg[:, 1]))])
        tan = np.gradient(pts, axis=0)
        tan /= np.hypot(tan[:, 0], tan[:, 1])[:, None] + 1e-9
        nrm = np.stack([-tan[:, 1], tan[:, 0]], 1)
        # taper to zero at the ends so strokes start and end clean
        env = np.minimum(1, np.minimum(s, s[-1] - s) / 18)
        return pts + nrm * (amp * env * np.sin(2 * math.pi * s / wl))[:, None]

    def line(x1, y1, x2, y2, n=120):
        t = np.linspace(0, 1, n)
        return np.stack([x1 + (x2 - x1) * t, y1 + (y2 - y1) * t], 1)

    def arc(cx, cy, r, a1, a2, n=180):
        t = np.linspace(a1, a2, n)
        return np.stack([cx + r * np.cos(t), cy + r * np.sin(t)], 1)

    still = '<circle cx="100" cy="230" r="60"/><path d="M160 170V290"/>'
    # u: down the left arm, round the bottom, up the right arm
    t = np.linspace(0, math.pi, 120)
    u = np.concatenate([line(416, 170, 416, 245, 60),
                        np.stack([461 - 45 * np.cos(t), 245 + 45 * np.sin(t)], 1),
                        line(506, 245, 506, 170, 60)])
    shapes = [
        line(226, 60, 226, 290),                                       # l
        arc(330, 230, 60, 0, 2 * math.pi, 240),                        # o
        u,
        arc(596, 230, 60, 0, 2 * math.pi, 240),                        # d bowl
        line(656, 60, 656, 290),                                       # d stem
    ]
    paths = "".join(f'<path d="{poly(wiggle(p))}"/>' for p in shapes)
    stem_u = '<path d="M506 170V290"/>'
    W, H, X0, Y0 = 740, 290, 25, 35

    def mark(a_col, col, sw=24):
        return (f'<g fill="none" stroke-linecap="round" stroke-linejoin="round" stroke-width="{sw}">'
                f'<g stroke="{a_col}">{still}</g><g stroke="{col}">{paths}{stem_u}</g></g>')

    s, x, y = fit(W, H, 660, 400, 512, 520)
    art = f'<g transform="translate({x:.1f} {y:.1f}) scale({s:.4f}) translate({-X0} {-Y0})">{mark(INK, CORAL, 18)}</g>'
    defs = ('<defs><linearGradient id="g3" x1="0" y1="0" x2="0" y2="1">'
            '<stop offset="0" stop-color="#fbfaf7"/><stop offset="1" stop-color="#ebe8e1"/></linearGradient></defs>')
    write("vibrate", icon(defs, "url(#g3)", art),
          svg(f"{X0} {Y0} {W} {H}", mark("#fff", "#fff", 26), round(18 * W / H), 18),
          svg(f"{X0} {Y0} {W} {H}", mark("currentColor", CORAL, 18)))


# ------------------------------------------------------- 4. Text becomes sound
# Two lines of text, and the third line turns into a waveform: what aloud
# does, in one picture. No letters, so it holds up at 16 px.
def text_to_sound():
    heights = [0.35, 0.7, 1.0, 0.55, 0.85, 0.4, 0.95, 0.6, 0.3]

    def mark(text_col, wave_col, x0, y0, w, lh, bar_w, gap):
        g = (f'<rect x="{x0}" y="{y0}" width="{w}" height="{lh}" rx="{lh/2}" fill="{text_col}"/>'
             f'<rect x="{x0}" y="{y0 + lh * 2.3}" width="{w * 0.78}" height="{lh}" rx="{lh/2}" fill="{text_col}"/>')
        cy = y0 + lh * 4.6 + lh / 2
        amp = lh * 2.1
        for i, h in enumerate(heights):
            bh = max(lh, amp * h)
            x = x0 + i * (bar_w + gap)
            g += f'<rect x="{x:.1f}" y="{cy - bh/2:.1f}" width="{bar_w}" height="{bh:.1f}" rx="{bar_w/2}" fill="{wave_col}"/>'
        return g

    defs = ('<defs><linearGradient id="g4" x1="0" y1="0" x2="0" y2="1">'
            '<stop offset="0" stop-color="#2a2a30"/><stop offset="1" stop-color="#0e0e11"/></linearGradient></defs>')
    art = mark("#fff", CORAL, 262, 300, 500, 76, 40, 18.5)
    # glyph: 18 tall slot
    glyph = svg("0 0 22 18", mark("#fff", "#fff", 1.5, 1.2, 19, 2.6, 1.6, 0.6), 22, 18)
    write("text-to-sound", icon(defs, "url(#g4)", art), glyph, None)


# ---------------------------------------------------------------- 5. Select
# A text selection, handles and all, with the sound coming out of it: the
# gesture you make before pressing the shortcut.
def selection():
    heights = [0.3, 0.65, 1.0, 0.5, 0.85, 0.4, 0.75, 0.3]

    def mark(sel_col, wave_col, handle_col, x, y, w, h, hw):
        r = h * 0.22
        g = f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{r}" fill="{sel_col}"/>'
        n = len(heights)
        bw = w / (n * 1.75)
        gap = (w - n * bw) / (n + 1)
        for i, hh in enumerate(heights):
            bh = max(bw, h * 0.72 * hh)
            bx = x + gap + i * (bw + gap)
            g += f'<rect x="{bx:.1f}" y="{y + h/2 - bh/2:.1f}" width="{bw:.1f}" height="{bh:.1f}" rx="{bw/2:.1f}" fill="{wave_col}"/>'
        # handles: a stem on each edge with a dot, top-left and bottom-right
        g += (f'<rect x="{x - hw/2}" y="{y - hw*2.2}" width="{hw}" height="{h + hw*2.2}" rx="{hw/2}" fill="{handle_col}"/>'
              f'<circle cx="{x}" cy="{y - hw*2.4}" r="{hw*2}" fill="{handle_col}"/>'
              f'<rect x="{x + w - hw/2}" y="{y}" width="{hw}" height="{h + hw*2.2}" rx="{hw/2}" fill="{handle_col}"/>'
              f'<circle cx="{x + w}" cy="{y + h + hw*2.4}" r="{hw*2}" fill="{handle_col}"/>')
        return g

    defs = ('<defs><linearGradient id="g5" x1="0" y1="0" x2="0" y2="1">'
            '<stop offset="0" stop-color="#ffffff"/><stop offset="1" stop-color="#ecebe8"/></linearGradient></defs>')
    art = mark(CORAL, "#fff", INK, 232, 372, 560, 280, 18)
    glyph = svg("0 0 26 18", mark("rgba(255,255,255,.3)", "#fff", "#fff", 4, 4, 18, 10, 1.4), 26, 18)
    write("selection", icon(defs, "url(#g5)", art), glyph, None)


def write(name, icon_svg, glyph_svg, wordmark_svg):
    (OUT / f"{name}-icon.svg").write_text(icon_svg)
    (OUT / f"{name}-glyph.svg").write_text(glyph_svg)
    if wordmark_svg:
        (OUT / f"{name}-wordmark.svg").write_text(wordmark_svg)
    print("wrote", name)


if __name__ == "__main__":
    one_line()
    equalizer()
    vibrate()
    text_to_sound()
    selection()
