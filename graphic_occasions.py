"""Seasonal "occasions" for the social graphics: Christmas & New Year, Easter, national days, tax season / Budget / year-end.

An occasion only adds a few quiet decorations (drawn by code, in the firm's colours) to the standard graphic. The words, the layout, the logo and the
colours of the chosen colour scheme stay exactly as they are, so the brand always comes first and nothing off-brand can appear.

`suggest(date)` says which occasion fits a date. It is only a SUGGESTION for pre-selecting the drop-down (the person can always change it); the windows below are
design windows, not statements of any tax or legal deadline.
"""
import math
import random
from datetime import date, timedelta

from PIL import ImageDraw

NONE = "none"
OCCASIONS = {
    NONE: "None (standard graphic)",
    "christmas": "Christmas & New Year",
    "easter": "Easter",
    "national": "National days (Independence, Heroes' & Defence Forces)",
    "tax": "Tax season, Budget & year-end",
}

# ------------------------------------------------------------------ which occasion fits a date


def easter_sunday(year):
    """Western (Gregorian) Easter Sunday: the usual computus."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = (h + l - 7 * m + 114) % 31 + 1
    return date(year, month, day)


def heroes_monday(year):
    """Heroes' Day: the second Monday of August (Defence Forces Day is the Tuesday after)."""
    d = date(year, 8, 1)
    first_monday = d + timedelta(days=(0 - d.weekday()) % 7)
    return first_monday + timedelta(days=7)


def _windows(year):
    """(occasion, first day, last day) for a year, in priority order."""
    e = easter_sunday(year)
    h = heroes_monday(year)
    return [
        ("christmas", date(year, 12, 1), date(year, 12, 31)),
        ("christmas", date(year, 1, 1), date(year, 1, 6)),
        ("easter", e - timedelta(days=14), e + timedelta(days=1)),
        ("national", date(year, 4, 8), date(year, 4, 19)),
        ("national", h - timedelta(days=7), h + timedelta(days=1)),
        ("tax", date(year, 11, 10), date(year, 11, 30)),
        ("tax", date(year, 3, 1), date(year, 4, 7)),
    ]


def suggest(when):
    """The occasion that fits a date (a date, datetime or None), or "" when none does."""
    if when is None:
        return ""
    try:
        d = when.date() if hasattr(when, "date") else when
        for key, first, last in _windows(d.year):
            if first <= d <= last:
                return key
    except Exception:
        pass
    return ""


# ------------------------------------------------------------------ colours: the decorations follow the colour scheme of the graphic

_RED = {"navy": (206, 74, 86), "ivory": (170, 45, 55), "gold": (120, 22, 38)}
_GREEN = {"navy": (126, 176, 128), "ivory": (84, 128, 90), "gold": (36, 92, 58)}
_PALETTE = {
    "navy": dict(main=(212, 175, 106), alt=(246, 241, 227)),
    "ivory": dict(main=(176, 138, 60), alt=(15, 41, 66)),
    "gold": dict(main=(15, 41, 66), alt=(246, 241, 227)),
}


def _rgba(rgb, a):
    return tuple(rgb) + (int(a),)


# ------------------------------------------------------------------ small shapes

def _star(ld, cx, cy, r, fill, points=5, inner=0.42, rot=-90):
    pts = []
    for i in range(points * 2):
        ang = math.radians(rot + i * 180.0 / points)
        rr = r if i % 2 == 0 else r * inner
        pts.append((cx + rr * math.cos(ang), cy + rr * math.sin(ang)))
    ld.polygon(pts, fill=fill)


def _snowflake(ld, cx, cy, r, fill, width):
    for k in range(6):
        ang = math.radians(k * 60)
        ex, ey = cx + r * math.cos(ang), cy + r * math.sin(ang)
        ld.line((cx, cy, ex, ey), fill=fill, width=width)
        for t in (0.55,):
            bx, by = cx + r * t * math.cos(ang), cy + r * t * math.sin(ang)
            for s in (-1, 1):
                a2 = ang + s * math.radians(50)
                ld.line((bx, by, bx + r * 0.3 * math.cos(a2), by + r * 0.3 * math.sin(a2)), fill=fill, width=width)


def _egg(ld, cx, cy, w, h, base, band, width):
    ld.ellipse((cx - w, cy - h, cx + w, cy + h), fill=base)
    # a zig-zag band and two dots, clipped to the egg's width at that height
    y = cy + h * 0.12
    zig = []
    steps = 8
    for i in range(steps + 1):
        x = cx - w * 0.98 + i * (w * 1.96 / steps)
        zig.append((x, y + (h * 0.14 if i % 2 else -h * 0.14)))
    ld.line(zig, fill=band, width=width)
    for dx in (-0.35, 0.35):
        ld.ellipse((cx + dx * w - width, cy - h * 0.5 - width, cx + dx * w + width, cy - h * 0.5 + width), fill=band)


def _daisy(ld, cx, cy, r, petal, centre):
    for k in range(6):
        ang = math.radians(k * 60)
        px, py = cx + r * 0.62 * math.cos(ang), cy + r * 0.62 * math.sin(ang)
        pr = r * 0.38
        ld.ellipse((px - pr, py - pr, px + pr, py + pr), fill=petal)
    cr = r * 0.3
    ld.ellipse((cx - cr, cy - cr, cx + cr, cy + cr), fill=centre)


# ------------------------------------------------------------------ the four occasions

def _christmas(ld, W, H, u, m, top, pal, scheme):
    main, alt, red, green = pal["main"], pal["alt"], _RED[scheme], _GREEN[scheme]
    w = max(2, int(3 * u))
    # a garland of three swags along the top edge, with baubles
    x_start, x_end = m + int(150 * u), W + 10
    base_y = top + int(5 * u)
    sag = int(34 * u)
    swags = 3
    span = (x_end - x_start) / swags
    colours = [main, alt, red, main, green, alt, red]
    n = 0
    for s in range(swags):
        x0 = x_start + s * span
        pts = []
        for i in range(0, 41):
            t = i / 40.0
            pts.append((x0 + t * span, base_y + sag * math.sin(math.pi * t)))
        ld.line(pts, fill=_rgba(main, 120), width=w)
        for j in range(1, 6):
            t = j / 6.0
            bx, by = x0 + t * span, base_y + sag * math.sin(math.pi * t)
            r = int((11 if j % 2 else 8) * u)
            col = colours[n % len(colours)]
            n += 1
            ld.line((bx, by, bx, by + r * 0.6), fill=_rgba(main, 120), width=max(1, int(2 * u)))
            ld.ellipse((bx - r, by + r * 0.5, bx + r, by + r * 2.5), fill=_rgba(col, 150))
            ld.ellipse((bx - r * 0.35, by + r * 0.9, bx - r * 0.05, by + r * 1.3), fill=_rgba((255, 255, 255), 90))
    # snowflakes and stars in the margins
    rnd = random.Random(11)
    spots = [(0.965, 0.30, 24), (0.035, 0.24, 20), (0.965, 0.56, 22), (0.965, 0.74, 24), (0.035, 0.52, 22), (0.035, 0.76, 18)]
    for fx, fy, sz in spots:
        cx, cy = int(W * fx), int(top + (H - top) * fy * 0.9)
        _snowflake(ld, cx, cy, int(sz * u), _rgba(alt, 70), max(2, int(2.5 * u)))
    for _ in range(14):
        side = rnd.choice((0.03, 0.97))
        cx = int(W * (side + rnd.uniform(-0.025, 0.025)))
        cy = int(top + (H - top) * rnd.uniform(0.1, 0.75))
        r = int(rnd.uniform(3, 6) * u)
        ld.ellipse((cx - r, cy - r, cx + r, cy + r), fill=_rgba(alt, 80))
    _star(ld, int(W - m - 40 * u), int(top + 96 * u), int(26 * u), _rgba(main, 140))


def _easter(ld, W, H, u, m, top, pal, scheme):
    main, alt, green = pal["main"], pal["alt"], _GREEN[scheme]
    pink = {"navy": (222, 160, 178), "ivory": (196, 112, 138), "gold": (150, 60, 90)}[scheme]
    w = max(2, int(3 * u))
    eggs = [(W - m - 120 * u, top + 70 * u, 30 * u, 40 * u, main, alt), (W - m - 58 * u, top + 88 * u, 26 * u, 35 * u, pink, alt), (W - m - 178 * u, top + 92 * u, 24 * u, 32 * u, green, alt)]
    for cx, cy, ew, eh, base, band in eggs:
        _egg(ld, int(cx), int(cy), int(ew), int(eh), _rgba(base, 135), _rgba(band, 170), w)
    # daisies scattered in the margins and along the top
    rnd = random.Random(5)
    spots = [(0.965, 0.42, 18), (0.035, 0.30, 16), (0.965, 0.66, 20), (0.035, 0.60, 18), (0.965, 0.82, 14), (0.035, 0.84, 14)]
    for fx, fy, sz in spots:
        cx, cy = int(W * fx), int(top + (H - top) * fy * 0.9)
        _daisy(ld, cx, cy, int(sz * u), _rgba(main if scheme == "ivory" else alt, 110 if scheme == "ivory" else 85), _rgba(main, 150))
    # a few small leaves (a soft green stem line) along the top edge
    x = m + int(150 * u)
    while x < W - int(260 * u):
        y = top + int(4 * u)
        ld.line((x, y, x + int(18 * u), y + int(10 * u)), fill=_rgba(green, 120), width=w)
        ld.ellipse((x + 12 * u, y + 2 * u, x + 26 * u, y + 12 * u), fill=_rgba(green, 100))
        x += int(rnd.uniform(46, 66) * u)


_FLAG = [(0, 122, 51), (255, 209, 0), (214, 34, 48), (30, 30, 30)]


def _national(ld, W, H, u, m, top, pal, scheme):
    main, alt = pal["main"], pal["alt"]
    # a thin band of the national colours across the top of the graphic
    band = int(12 * u)
    seg = W / float(len(_FLAG))
    for i, col in enumerate(_FLAG):
        ld.rectangle((int(i * seg), top, int((i + 1) * seg), top + band), fill=_rgba(col, 235))
    ld.rectangle((0, top + band, W, top + band + max(2, int(2 * u))), fill=_rgba(alt, 110))
    # two quiet chevrons on the right edge, echoing the flag's triangle
    for k, a in ((0, 60), (1, 38), (2, 22)):
        x = W - int((70 + k * 46) * u)
        y0, y1 = int(top + H * 0.2), int(top + H * 0.6)
        ld.line((W + 10, y0, x, (y0 + y1) // 2, W + 10, y1), fill=_rgba(main, a), width=max(3, int(5 * u)), joint="curve")


def _tax(ld, W, H, u, m, top, pal, scheme):
    main, alt = pal["main"], pal["alt"]
    w = max(2, int(2 * u))
    cell = int(24 * u)
    cols, rows = 7, 5
    gx = int(W - m - cols * cell)
    gy = int(top + 34 * u)
    ld.rectangle((gx - 6 * u, gy - 8 * u - cell * 0.9, gx + cols * cell + 6 * u, gy - 4 * u), fill=_rgba(main, 55))      # the month bar of a calendar page
    for r in range(rows):
        for c in range(cols):
            x, y = gx + c * cell, gy + r * cell
            ld.rectangle((x + 2, y + 2, x + cell - 2, y + cell - 2), outline=_rgba(alt, 55), width=w)
    # the day to remember: one filled cell with a tick
    tx, ty = gx + 4 * cell, gy + 2 * cell
    ld.rectangle((tx + 2, ty + 2, tx + cell - 2, ty + cell - 2), fill=_rgba(main, 170))
    ld.line((tx + cell * 0.25, ty + cell * 0.55, tx + cell * 0.45, ty + cell * 0.75, tx + cell * 0.78, ty + cell * 0.28), fill=_rgba(alt, 230), width=max(3, int(4 * u)), joint="curve")


_DRAW = {"christmas": _christmas, "easter": _easter, "national": _national, "tax": _tax}


def decorate(layer, key, W, H, u, m, top, scheme):
    """Draws the occasion's decorations on a transparent RGBA layer the size of the graphic (nothing for "none" or an unknown key).
    `top` is the y where the graphic's usable area starts (below the Story safe margin); `scheme` is the colour scheme: navy, ivory or gold."""
    fn = _DRAW.get(key)
    if fn is None:
        return
    scheme = scheme if scheme in _PALETTE else "navy"
    fn(ImageDraw.Draw(layer), W, H, u, m, top, _PALETTE[scheme], scheme)
