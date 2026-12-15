"""
icons - the small line icons used in the sidebar and on buttons.

Every icon is plain geometry on a 24 x 24 grid (strokes, fills and dots), so
one definition renders at any size. Two renderers:

  * draw_icon(canvas, ...) - preferred. Rasterises the geometry 4x larger with
    pygame, downsamples it (real anti-aliasing, even on Windows where the Tk
    canvas has none) and puts it on the canvas as a PNG with alpha.
  * the vector fallback - the same geometry as canvas lines/polygons with round
    caps and joins, used when pygame isn't installed.

Strokes are specified in screen pixels (stroke_px), not grid units, so every icon
gets the same stroke weight at every size; fills/dots scale with the icon.
"""

import base64
import math
import struct
import zlib

SS = 4                      # supersampling factor for the pygame renderer
_masks = {}                 # (name, size, stroke) -> bytes of coverage 0..255
_images = {}                # (name, size, stroke, color) -> tk.PhotoImage
_pygame = None              # None = not tried yet, False = unavailable


# ---------------------------------------------------------------- geometry helpers
def _arc(cx, cy, r, a0, a1, step=10):
    """Points on an arc, degrees, screen orientation (y down, +angle = clockwise)."""
    n = max(2, int(abs(a1 - a0) / step) + 1)
    return [(cx + r * math.cos(math.radians(a0 + (a1 - a0) * i / (n - 1))),
             cy + r * math.sin(math.radians(a0 + (a1 - a0) * i / (n - 1)))) for i in range(n)]


def _rrect(x1, y1, x2, y2, r):
    """Closed rounded-rectangle outline as points."""
    return (_arc(x2 - r, y1 + r, r, -90, 0) + _arc(x2 - r, y2 - r, r, 0, 90)
            + _arc(x1 + r, y2 - r, r, 90, 180) + _arc(x1 + r, y1 + r, r, 180, 270))


def _circle(cx, cy, r):
    return _arc(cx, cy, r, 0, 360, step=8)[:-1]


# Each icon: list of ("stroke", pts, closed) | ("fill", pts) | ("dot", x, y, r)
def _live():          # piano keys
    return [("stroke", _rrect(3, 4.5, 21, 19.5, 2.5), True),
            ("stroke", [(9, 13), (9, 19.5)], False),
            ("stroke", [(15, 13), (15, 19.5)], False),
            ("fill", _rrect(7.5, 4.5, 10.5, 13.5, 0.8)),
            ("fill", _rrect(13.5, 4.5, 16.5, 13.5, 0.8))]


def _song():          # beamed eighth notes
    return [("stroke", [(9, 18), (9, 5.5), (20.5, 3.5), (20.5, 16)], False),
            ("stroke", _circle(6.25, 18, 2.75), True),
            ("stroke", _circle(17.75, 16, 2.75), True)]


def _party():         # two people
    return [("stroke", _circle(9, 7.5, 3.75), True),
            ("stroke", [(2.5, 20.5)] + _arc(6.5, 19, 4, 180, 270) + _arc(11.5, 19, 4, 270, 360)
             + [(15.5, 20.5)], False),
            ("stroke", _arc(15.5, 7.5, 3.75, -78, 78), False),
            ("stroke", _arc(17.5, 19, 4, -70, 0) + [(21.5, 20.5)], False)]


def _test():          # computer keyboard: notes -> keys
    pts = [("stroke", _rrect(2, 5, 22, 19, 2.5), True),
           ("stroke", [(8, 14.5), (16, 14.5)], False)]
    for x in (6.5, 10.17, 13.83, 17.5):
        pts.append(("dot", x, 9.75, 1.3))
    return pts


def _settings():      # gear
    out = []
    teeth, r_in, r_out = 6, 7.0, 9.8
    for i in range(teeth):
        c = i * 360 / teeth - 90
        for r, a in ((r_in, c - 17), (r_out, c - 11), (r_out, c + 11), (r_in, c + 17)):
            out.append((12 + r * math.cos(math.radians(a)), 12 + r * math.sin(math.radians(a))))
        out += _arc(12, 12, r_in, c + 17, c + 360 / teeth - 17, step=6)[1:-1]
    return [("stroke", out, True), ("stroke", _circle(12, 12, 3.1), True)]


def _play():
    tri = [(7.5, 5), (19, 12), (7.5, 19)]
    return [("fill", tri), ("stroke", tri, True)]


def _pause():
    return [("fill", _rrect(6, 4.5, 10, 19.5, 1.5)), ("fill", _rrect(14, 4.5, 18, 19.5, 1.5))]


def _stop():
    return [("fill", _rrect(5.5, 5.5, 18.5, 18.5, 2.5))]


def _preview():       # headphones = play locally
    return [("stroke", [(3.5, 17)] + _arc(12, 13, 8.5, 180, 360) + [(20.5, 17)], False),
            ("fill", _rrect(2.5, 13.5, 8, 21, 2)), ("fill", _rrect(16, 13.5, 21.5, 21, 2))]


def _refresh():
    return [("stroke", _arc(12, 12, 8.5, 0, 315) + [(20.5, 8.5)], False),
            ("stroke", [(20.5, 3.5), (20.5, 8.5), (15.5, 8.5)], False)]


def _folder():
    return [("stroke", [(3, 6), (4.5, 4.5), (9, 4.5), (11, 7), (19.5, 7), (21, 8.5),
                        (21, 18), (19.5, 19.5), (4.5, 19.5), (3, 18)], True)]


def _file():
    return [("stroke", [(6, 3), (14, 3), (19, 8), (19, 21), (6, 21)], True),
            ("stroke", [(14, 3), (14, 8), (19, 8)], False)]


def _export():
    return [("stroke", [(12, 15), (12, 3.5)], False),
            ("stroke", [(7, 8.5), (12, 3.5), (17, 8.5)], False),
            ("stroke", [(4, 15), (4, 20), (20, 20), (20, 15)], False)]


def _download():
    return [("stroke", [(12, 3.5), (12, 15)], False),
            ("stroke", [(7, 10), (12, 15), (17, 10)], False),
            ("stroke", [(4, 15), (4, 20), (20, 20), (20, 15)], False)]


def _copy():
    return [("stroke", _rrect(8.5, 8.5, 21, 21, 2), True),
            ("stroke", [(5, 15.5), (4.5, 15.5)] + _arc(4.5, 13.5, 2, 90, 180)
             + _arc(5, 5, 2, 180, 270) + _arc(13.5, 5, 2, 270, 360) + [(15.5, 5.5)], False)]


def _update():        # arrow down in a circle
    return [("stroke", _circle(12, 12, 9), True),
            ("stroke", [(12, 7.5), (12, 16)], False),
            ("stroke", [(8.25, 12.5), (12, 16.25), (15.75, 12.5)], False)]


def _check():
    return [("stroke", [(5, 12.5), (10, 17.5), (19.5, 7)], False)]


def _close():
    return [("stroke", [(6.5, 6.5), (17.5, 17.5)], False),
            ("stroke", [(17.5, 6.5), (6.5, 17.5)], False)]


ICONS = {
    "live": _live, "song": _song, "party": _party, "test": _test, "settings": _settings,
    "play": _play, "pause": _pause, "stop": _stop, "preview": _preview,
    "refresh": _refresh, "folder": _folder, "file": _file, "export": _export,
    "download": _download, "copy": _copy, "update": _update, "check": _check,
    "close": _close,
}
_geo = {}


def geometry(name):
    if name not in _geo:
        _geo[name] = ICONS[name]() if name in ICONS else []     # unknown: blank, same spacing
    return _geo[name]


# ---------------------------------------------------------------- pygame raster
def _get_pygame():
    global _pygame
    if _pygame is None:
        try:
            import os
            os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
            import pygame
            _pygame = pygame
        except Exception:
            _pygame = False
    return _pygame


def mask(name, size, stroke_px):
    """Coverage (bytes, size*size, 0..255) of an icon, anti-aliased. None without pygame."""
    key = (name, size, round(stroke_px, 2))
    if key in _masks:
        return _masks[key]
    pg = _get_pygame()
    if not pg:
        return None
    big = size * SS
    k = big / 24.0
    w = stroke_px * SS
    surf = pg.Surface((big, big))
    surf.fill((0, 0, 0))
    white = (255, 255, 255)
    for item in geometry(name):
        if item[0] == "fill":
            pg.draw.polygon(surf, white, [(x * k, y * k) for x, y in item[1]])
        elif item[0] == "dot":
            _, x, y, r = item
            pg.draw.circle(surf, white, (x * k, y * k), r * k)
        else:
            _, pts, closed = item
            pts = [(x * k, y * k) for x, y in pts]
            if closed:
                pts = pts + [pts[0]]
            h = w / 2
            for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
                dx, dy = x2 - x1, y2 - y1
                ln = math.hypot(dx, dy)
                if ln < 1e-6:
                    continue
                nx, ny = -dy / ln * h, dx / ln * h
                pg.draw.polygon(surf, white, [(x1 + nx, y1 + ny), (x2 + nx, y2 + ny),
                                              (x2 - nx, y2 - ny), (x1 - nx, y1 - ny)])
            for x, y in pts:                       # round caps and joins
                pg.draw.circle(surf, white, (x, y), h)
    small = pg.transform.smoothscale(surf, (size, size))
    rgb = pg.image.tobytes(small, "RGB")
    _masks[key] = rgb[0::3]
    return _masks[key]


def png_bytes(name, size, stroke_px, color):
    """RGBA PNG of the icon in one colour ('#rrggbb'). None without pygame."""
    m = mask(name, size, stroke_px)
    if m is None:
        return None
    r, g, b = int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)
    rows = bytearray()
    for y in range(size):
        rows.append(0)
        for a in m[y * size:(y + 1) * size]:
            rows += bytes((r, g, b, a))

    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xffffffff))

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(rows), 9)) + chunk(b"IEND", b""))


def image(widget, name, size, stroke_px, color):
    """Cached tk.PhotoImage of the icon, or None (no pygame / Tk can't load PNG)."""
    key = (name, size, round(stroke_px, 2), color)
    if key in _images:
        return _images[key]
    img = None
    data = png_bytes(name, size, stroke_px, color)
    if data is not None:
        try:
            import tkinter as tk
            img = tk.PhotoImage(master=widget, data=base64.b64encode(data), format="png")
        except Exception:
            img = None
    _images[key] = img
    return img


# ---------------------------------------------------------------- drawing
def draw_vector(cv, name, cx, cy, size, color, stroke_px, tags=None):
    """Plain canvas fallback: the same geometry as lines/polygons."""
    k = size / 24.0
    x0, y0 = cx - size / 2, cy - size / 2
    w = max(1, round(stroke_px))
    for item in geometry(name):
        if item[0] == "fill":
            pts = [c for x, y in item[1] for c in (x0 + x * k, y0 + y * k)]
            cv.create_polygon(pts, fill=color, outline=color, tags=tags)
        elif item[0] == "dot":
            _, x, y, r = item
            r = max(r * k, 1)
            cv.create_oval(x0 + x * k - r, y0 + y * k - r, x0 + x * k + r, y0 + y * k + r,
                           fill=color, outline="", tags=tags)
        else:
            _, pts, closed = item
            if closed:
                pts = list(pts) + [pts[0]]
            flat = [c for x, y in pts for c in (x0 + x * k, y0 + y * k)]
            cv.create_line(flat, fill=color, width=w, capstyle="round", joinstyle="round",
                           tags=tags)


def draw_icon(cv, name, cx, cy, size, color, stroke_px=None, tags=None):
    """Draw icon `name` centred on (cx, cy), `size` px square, in `color`."""
    size = int(round(size))
    if stroke_px is None:
        stroke_px = size * 1.75 / 18          # 1.75 px at 18 px, same weight everywhere
    img = image(cv, name, size, stroke_px, color)
    if img is not None:
        # whole-pixel position keeps the downsampled edges crisp
        return cv.create_image(int(round(cx - size / 2)), int(round(cy - size / 2)),
                               image=img, anchor="nw", tags=tags)
    draw_vector(cv, name, cx, cy, size, color, stroke_px, tags)
    return None
