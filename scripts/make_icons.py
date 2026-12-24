#!/usr/bin/env python3
"""Generate the Cleared brand raster assets from §4 of the design system.

Run:  .venv/bin/python scripts/make_icons.py

Everything is drawn from signed distance fields and written as PNG with the
standard library only — the app has no build step and no npm, and the raster
assets should not introduce one. Re-running is idempotent.

Two different marks (§4.1 / §4.2):
  * favicon-16/32   framed chevron, straight off the size ladder
  * app icon tiles  no frame — the tile edge does that job
"""

import math
import re
import struct
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "static" / "brand"

def token_rgb(name):
    """Read a six-digit color token so tokens.css remains the sole source."""
    css = (ROOT / "static" / "tokens.css").read_text()
    match = re.search(rf"{re.escape(name)}:\s*(#[0-9A-Fa-f]{{6}})", css)
    if not match:
        raise RuntimeError(f"missing color token {name}")
    value = match.group(1)[1:]
    return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))


AMBER = token_rgb("--pz")
TEXT = token_rgb("--text")
TILE = token_rgb("--bg")

# §4.1 size ladder: the frame thins as the mark shrinks, the chevron does not.
LADDER = {
    96: dict(r=24, frame=2.0, chev=9.0, path=[(28, 66), (48, 38), (68, 66)]),
    48: dict(r=13, frame=1.5, chev=5.0, path=[(14, 33), (24, 19), (34, 33)]),
    32: dict(r=9, frame=1.5, chev=4.0, path=[(9.5, 22), (16, 13), (22.5, 22)]),
    24: dict(r=7, frame=1.2, chev=3.0, path=[(7, 16.5), (12, 9.5), (17, 16.5)]),
    22: dict(r=6, frame=1.3, chev=2.7, path=[(6.5, 15), (11, 8.6), (15.5, 15)]),
    16: dict(r=4, frame=1.0, chev=2.5, path=[(4.5, 11), (8, 6.5), (11.5, 11)]),
}


# ----------------------------------------------------------------- geometry

def sd_round_rect(px, py, cx, cy, hw, hh, r):
    """Signed distance to a rounded rectangle. Negative inside."""
    qx = abs(px - cx) - (hw - r)
    qy = abs(py - cy) - (hh - r)
    return math.hypot(max(qx, 0.0), max(qy, 0.0)) + min(max(qx, qy), 0.0) - r


def sd_segment(px, py, ax, ay, bx, by):
    """Signed distance to a line segment (round caps come free)."""
    vx, vy = bx - ax, by - ay
    wx, wy = px - ax, py - ay
    denom = vx * vx + vy * vy
    t = 0.0 if denom == 0 else max(0.0, min(1.0, (wx * vx + wy * vy) / denom))
    return math.hypot(wx - t * vx, wy - t * vy)


def sd_polyline(px, py, pts):
    return min(sd_segment(px, py, *pts[i], *pts[i + 1]) for i in range(len(pts) - 1))


def coverage(d):
    """Analytic antialiasing: one pixel of falloff across the edge."""
    return max(0.0, min(1.0, 0.5 - d))


# -------------------------------------------------------------------- paint

class Canvas:
    """Straight-alpha RGBA canvas with source-over compositing."""

    def __init__(self, size):
        self.size = size
        self.px = [[0.0, 0.0, 0.0, 0.0] for _ in range(size * size)]

    def blend(self, i, rgb, a):
        if a <= 0:
            return
        dst = self.px[i]
        out_a = a + dst[3] * (1 - a)
        for c in range(3):
            dst[c] = (rgb[c] * a + dst[c] * dst[3] * (1 - a)) / out_a
        dst[3] = out_a

    def draw(self, sdf, rgb, scale=1):
        """Fill every pixel whose distance to `sdf` is negative."""
        n = self.size
        for y in range(n):
            for x in range(n):
                d = sdf((x + 0.5) / scale, (y + 0.5) / scale) * scale
                a = coverage(d)
                if a > 0:
                    self.blend(y * n + x, rgb, a)

    def png(self) -> bytes:
        n = self.size
        raw = bytearray()
        for y in range(n):
            raw.append(0)                       # filter type 0
            for x in range(n):
                r, g, b, a = self.px[y * n + x]
                raw += bytes((round(r), round(g), round(b), round(a * 255)))

        def chunk(tag, data):
            return (struct.pack(">I", len(data)) + tag + data
                    + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

        return (b"\x89PNG\r\n\x1a\n"
                + chunk(b"IHDR", struct.pack(">IIBBBBB", n, n, 8, 6, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
                + chunk(b"IEND", b""))


# ------------------------------------------------------------------- marks

def framed_mark(size, ladder_key=None):
    """§4.1 framed chevron, rendered at `size` from its ladder entry."""
    spec = LADDER[ladder_key or size]
    base = ladder_key or size
    scale = size / base
    c = Canvas(size)
    half = spec["frame"] / 2

    def frame(x, y):
        d = sd_round_rect(x, y, base / 2, base / 2,
                          (base - 2) / 2, (base - 2) / 2, spec["r"])
        return abs(d) - half

    def chevron(x, y):
        return sd_polyline(x, y, spec["path"]) - spec["chev"] / 2

    c.draw(frame, TEXT, scale)
    c.draw(chevron, AMBER, scale)
    return c


def app_icon(size):
    """§4.2 app icon: no frame, the tile edge does that job."""
    c = Canvas(size)
    radius = 0.22 * size                     # platform convention wins here
    width = 0.46 * size
    height = width * 0.7                     # the ladder's chevron proportion
    stroke = 0.09 * size
    cx = cy = size / 2
    pts = [(cx - width / 2, cy + height / 2), (cx, cy - height / 2),
           (cx + width / 2, cy + height / 2)]

    c.draw(lambda x, y: sd_round_rect(x, y, cx, cy, size / 2, size / 2, radius), TILE)
    c.draw(lambda x, y: sd_polyline(x, y, pts) - stroke / 2, AMBER)
    return c


FAVICON_SVG = """<?xml-stylesheet type="text/css" href="../tokens.css"?>
<svg viewBox="0 0 22 22" xmlns="http://www.w3.org/2000/svg">
  <rect x="1" y="1" width="20" height="20" rx="6"
        fill="none" stroke="var(--text)" stroke-width="1.3"/>
  <path d="M6.5 15 L11 8.6 L15.5 15"
        fill="none" stroke="var(--pz)" stroke-width="2.7"
        stroke-linecap="round" stroke-linejoin="round"/>
</svg>
"""


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "favicon.svg").write_text(FAVICON_SVG)

    for size in (16, 32):
        (OUT / f"favicon-{size}.png").write_bytes(framed_mark(size).png())
    # §4.3: the touch icon is the app tile, not the framed mark.
    for size in (32, 180, 192, 512):
        name = "apple-touch-icon.png" if size == 180 else f"icon-{size}.png"
        (OUT / name).write_bytes(app_icon(size).png())

    for f in sorted(OUT.iterdir()):
        print(f"{f.name:24} {f.stat().st_size:>7,} bytes")


if __name__ == "__main__":
    main()
