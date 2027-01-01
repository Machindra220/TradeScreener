"""Deterministic swing-trading chart patterns for the login page background.

Every chart is built from fixed price paths and fixed wick/volume tables (no random numbers),
so the same candles are drawn on every page load. Each pattern returns OHLC bars plus the
trendlines that define it; render_chart() turns that into an inline SVG string.

Price units are arbitrary; only the shape matters. Decorative only: these are not real quotes.
"""
import math
from functools import lru_cache

from markupsafe import Markup

GREEN, RED = "#22c55e", "#ef4444"
RES_COL, SUP_COL, TREND_COL = "#f87171", "#34d399", "#94a3b8"

# Fixed cycles used instead of random noise.
_NZ = [0.6, -0.4, 0.9, -0.7, 0.3, -0.9, 0.5, -0.2, 0.8, -0.6, 0.1, -0.8, 0.7]
_WK = [0.35, 0.6, 0.2, 0.5, 0.8, 0.3, 0.45]
_M = [0.72, 0.3, 0.66, 0.35, 0.78, 0.4, 0.64, 0.28, 0.7, 0.36, 0.6, 0.33]    # where each bar sits inside a channel (0 = support, 1 = resistance)


def _bar(o, c, hi_extra, lo_extra, vol, role="body"):
    return {"o": o, "c": c, "h": max(o, c) + hi_extra, "l": min(o, c) - lo_extra, "v": vol, "role": role}


def _trend(start, closes, vols, wick=0.5, role="body"):
    """Bars that walk through the given closes (each opens at the previous close)."""
    out, prev = [], start
    for k, c in enumerate(closes):
        w = wick * _WK[k % len(_WK)]
        out.append(_bar(prev, c, w, w * 0.8, vols[k % len(vols)], role))
        prev = c
    return out


def _channel(start, n, upper, lower, vols, phase=0):
    """Small-bodied bars that swing between two boundary lines and touch them with their wicks."""
    out, prev_mid = [], 0.5
    for i in range(n):
        u, l = upper(i), lower(i)
        width = u - l
        m = _M[(i + phase) % len(_M)]
        body = max(width * 0.26, 0.5)
        centre = l + width * m
        up = m >= prev_mid
        o, c = (centre - body / 2, centre + body / 2) if up else (centre + body / 2, centre - body / 2)
        hi, lo = max(o, c), min(o, c)
        h = u if m >= 0.62 else min(u, hi + width * 0.08)          # upper touches reach the line
        lw = l if m <= 0.38 else max(l, lo - width * 0.08)         # lower touches reach the line
        out.append({"o": o, "c": c, "h": max(h, hi), "l": min(lw, lo), "v": vols[i % len(vols)], "role": "body"})
        prev_mid = m
    return out


# ---------------------------------------------------------------- patterns

def ascending_triangle():
    R = 100.0
    lower = lambda i: 80 + 15 * i / 25
    bars = _trend(70, [76, 82, 79, 86, 91, 94], [60, 70, 55, 75, 80, 70])                       # approach
    bars += _channel(94, 26, lambda i: R, lower, [46, 40, 38, 34, 36, 30, 32, 28], phase=0)
    start = len(bars) - 1
    bars += _trend(bars[-1]["c"], [103.5, 107.5, 106, 110.5, 114], [120, 105, 70, 95, 90], wick=0.5, role="break")
    b0 = 6 + 26                                                                                 # first breakout bar
    return {
        "key": "asc-triangle", "label": "ASCENDING TRIANGLE", "bars": bars, "brk": b0,
        "lines": [(6, R, b0 + 3, R, "res"), (6, lower(0), b0 - 1, lower(25), "sup")],
        "volume": True,
    }


def bull_flag():
    bars = _trend(48, [55, 62, 70, 77, 75, 84, 92, 99], [95, 100, 110, 100, 60, 105, 115, 100], wick=0.6)
    upper = lambda i: 102 - 0.9 * i
    lower = lambda i: 94 - 0.9 * i
    bars += _channel(99, 11, upper, lower, [52, 45, 40, 38, 34, 30, 28, 30, 26, 24, 22], phase=2)
    f0 = 8
    bars += _trend(bars[-1]["c"], [99, 104, 102.5, 108, 112], [125, 110, 70, 100, 95], wick=0.5, role="break")
    b0 = f0 + 11
    return {
        "key": "bull-flag", "label": "BULL FLAG", "bars": bars, "brk": b0,
        "lines": [(f0, upper(0), b0, upper(11), "res"), (f0, lower(0), b0 - 1, lower(10), "sup")],
        "volume": True,
    }


def falling_wedge():
    bars = _trend(126, [120, 115, 117, 110, 104, 106, 99, 94, 96], [90, 95, 70, 100, 105, 70, 105, 100, 60], wick=0.7)
    upper = lambda i: 100 - 19 * i / 22
    lower = lambda i: 90 - 10.5 * i / 22
    bars += _channel(96, 23, upper, lower, [62, 55, 50, 44, 40, 36, 32, 30, 28, 26, 24, 22], phase=1)
    w0 = 9
    bars += _trend(bars[-1]["c"], [87, 92, 90.5, 96, 101], [115, 105, 65, 95, 90], wick=0.5, role="break")
    b0 = w0 + 23
    return {
        "key": "falling-wedge", "label": "FALLING WEDGE", "bars": bars, "brk": b0,
        "lines": [(w0, upper(0), b0, upper(23), "res"), (w0, lower(0), b0 - 1, lower(22), "sup")],
        "volume": True,
    }


def cup_and_handle():
    bars = _trend(76, [80, 84, 89, 93, 96, 99], [80, 85, 70, 90, 95, 80], wick=0.5)             # approach to the left rim
    cup_n = 26
    cup_prev = bars[-1]["c"]
    for i in range(cup_n):
        t = (i + 1) / (cup_n + 1)
        y = 100 - 26 * math.sin(math.pi * t) ** 1.15 + _NZ[i % len(_NZ)] * 0.9
        w = 0.5 + 0.5 * _WK[i % len(_WK)]
        bars.append(_bar(cup_prev, y, w, w * 0.9, 70 - 30 * math.sin(math.pi * t) + (i % 3) * 4))
        cup_prev = y
    handle_n = 9
    for i in range(handle_n):
        t = (i + 1) / (handle_n + 1)
        y = 100 - 8 * math.sin(math.pi * t) ** 1.0 + _NZ[(i + 3) % len(_NZ)] * 0.45
        w = 0.4 + 0.4 * _WK[i % len(_WK)]
        bars.append(_bar(cup_prev, y, w, w * 0.9, 34 - 10 * math.sin(math.pi * t)))
        cup_prev = y
    bars += _trend(bars[-1]["c"], [103, 107, 105.5, 110, 114], [125, 110, 70, 100, 95], wick=0.5, role="break")
    b0 = 6 + cup_n + handle_n
    return {
        "key": "cup-handle", "label": "CUP & HANDLE", "bars": bars, "brk": b0,
        "lines": [(5, 100.4, b0 + 3, 100.4, "res")],
        "volume": True,
    }


def higher_highs_lows():
    # (bar index, price, kind) swing points; closes interpolate between them
    sw = [(0, 52, "L"), (5, 64, "H"), (10, 57, "L"), (15, 74, "H"), (20, 66, "L"), (25, 86, "H"), (30, 77, "L"), (35, 98, "H")]
    bars, prev = [], 50.0
    for i in range(36):
        for (i0, p0, _), (i1, p1, _) in zip(sw, sw[1:]):
            if i0 <= i <= i1:
                y = p0 + (p1 - p0) * (i - i0) / (i1 - i0)
                break
        y += _NZ[i % len(_NZ)] * 0.7
        w = 0.5 + 0.6 * _WK[i % len(_WK)]
        b = _bar(prev, y, w, w, 55 + 18 * _WK[i % len(_WK)])
        bars.append(b)
        prev = y
    for i, p, kind in sw:
        if i == 0:
            continue
        if kind == "H":
            bars[i]["h"] = max(bars[i]["h"], p + 0.8)
        else:
            bars[i]["l"] = min(bars[i]["l"], p - 0.8)
    hi = [(i, p + 0.8) for i, p, k in sw if k == "H"]
    lo = [(i, p - 0.8) for i, p, k in sw if k == "L"]
    lines = [(hi[0][0], hi[0][1], hi[-1][0], hi[-1][1], "trend"), (lo[0][0], lo[0][1], lo[-1][0], lo[-1][1], "trend")]
    tags = [(i, p + 0.8, "HH", "up") for i, p, k in sw[3::2]] + [(i, p - 0.8, "HL", "down") for i, p, k in sw[2::2]]
    return {"key": "hh-hl", "label": "HH / HL", "bars": bars, "brk": None, "lines": lines, "tags": tags, "volume": False}


def inverse_head_and_shoulders():
    """Bullish reversal: downtrend, left shoulder low, lower head low, right shoulder low, breakout over the neckline."""
    sw = [(0, 80, "H"), (8, 50, "L"), (12, 64, "H"), (20, 32, "L"), (28, 64, "H"), (35, 50, "L"), (40, 63, "H")]
    vols = {8: 95, 20: 105, 35: 60}
    bars, prev = [], 82.0
    for i in range(41):
        for (i0, p0, _), (i1, p1, _) in zip(sw, sw[1:]):
            if i0 <= i <= i1:
                y = p0 + (p1 - p0) * (i - i0) / (i1 - i0)
                break
        y += _NZ[(i + 2) % len(_NZ)] * 0.7
        w = 0.5 + 0.6 * _WK[i % len(_WK)]
        v = 55 + 20 * _WK[i % len(_WK)] - 0.3 * i
        bars.append(_bar(prev, y, w, w, vols.get(i, v)))
        prev = y
    for i, p, kind in sw[1:-1]:
        if kind == "H":
            bars[i]["h"] = max(bars[i]["h"], p + 0.8)
        else:
            bars[i]["l"] = min(bars[i]["l"], p - 0.8)
    bars += _trend(bars[-1]["c"], [68, 73, 71, 77, 81, 84], [125, 110, 65, 100, 95, 85], wick=0.5, role="break")
    b0 = 41
    neck = 64 + 0.8
    return {
        "key": "inverse-head-shoulders", "label": "INVERSE HEAD & SHOULDERS", "bars": bars, "brk": b0,
        "lines": [(12, neck, b0 + 3, neck, "res")],
        "tags": [(8, 49.2, "LS", "down"), (20, 31.2, "HEAD", "down"), (35, 49.2, "RS", "down")],
        "volume": True,
    }


# ---------------------------------------------------------------- rendering

def render_chart(spec):
    bars, step, bw = spec["bars"], 9.0, 5.2
    n = len(bars)
    pad_l, pad_r, top, ph = 6.0, 10.0, 22.0, 190.0
    vol_h, gap = (34.0 if spec.get("volume") else 0.0), 8.0
    lo_p = min(b["l"] for b in bars)
    hi_p = max(b["h"] for b in bars)
    rng = (hi_p - lo_p) or 1.0
    width = pad_l + pad_r + n * step
    height = top + ph + (gap + vol_h if vol_h else 6.0)
    X = lambda i: pad_l + i * step + step / 2
    Y = lambda p: top + ph - (p - lo_p) / rng * ph
    k = spec["key"]
    down = spec.get("brk_dir") == "down"
    bk_col = RED if down else GREEN
    o = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width:.0f} {height:.0f}" preserveAspectRatio="xMidYMid meet" aria-hidden="true" focusable="false">']
    o.append(f'<defs><radialGradient id="g-{k}"><stop offset="0" stop-color="{bk_col}" stop-opacity=".55"/><stop offset="1" stop-color="{bk_col}" stop-opacity="0"/></radialGradient></defs>')
    o.append(f'<text x="{pad_l}" y="11" class="pat-label">{spec["label"].replace("&", "&amp;")}</text>')
    # faint price grid
    for g in range(1, 4):
        gy = top + ph * g / 4
        o.append(f'<line x1="0" y1="{gy:.1f}" x2="{width:.0f}" y2="{gy:.1f}" class="pat-grid"/>')
    # pattern lines (under the candles)
    for i1, p1, i2, p2, kind in spec["lines"]:
        col = {"res": RES_COL, "sup": SUP_COL}.get(kind, TREND_COL)
        brk_kind = "sup" if spec.get("brk_dir") == "down" else "res"     # the level that gets broken
        cls = "pat-brk-line" if kind == brk_kind and spec.get("brk") is not None else ""
        o.append(f'<line x1="{X(i1):.1f}" y1="{Y(p1):.1f}" x2="{X(i2):.1f}" y2="{Y(p2):.1f}" stroke="{col}" stroke-width="1.1" stroke-dasharray="4 3" opacity=".65" class="{cls}"/>')
    # volume bars
    if vol_h:
        vmax = max(b["v"] for b in bars)
        base = top + ph + gap + vol_h
        for i, b in enumerate(bars):
            col = GREEN if b["c"] >= b["o"] else RED
            h = max(1.0, b["v"] / vmax * vol_h)
            o.append(f'<rect x="{X(i) - bw / 2:.1f}" y="{base - h:.1f}" width="{bw}" height="{h:.1f}" fill="{col}" opacity=".32"/>')
    # candles
    for i, b in enumerate(bars):
        col = GREEN if b["c"] >= b["o"] else RED
        x = X(i)
        o.append(f'<line x1="{x:.1f}" y1="{Y(b["h"]):.1f}" x2="{x:.1f}" y2="{Y(b["l"]):.1f}" stroke="{col}" stroke-width="1"/>')
        y1, y2 = Y(max(b["o"], b["c"])), Y(min(b["o"], b["c"]))
        o.append(f'<rect x="{x - bw / 2:.1f}" y="{y1:.1f}" width="{bw}" height="{max(1.2, y2 - y1):.1f}" fill="{col}"/>')
    # breakout marker + glow
    if spec.get("brk") is not None:
        bi = spec["brk"]
        bx = X(bi)
        o.append(f'<circle cx="{bx:.1f}" cy="{Y((bars[bi]["o"] + bars[bi]["c"]) / 2):.1f}" r="20" fill="url(#g-{k})" class="pat-glow"/>')
        if down:
            by = Y(bars[bi]["l"])
            o.append(f'<path d="M{bx:.1f} {by + 5:.1f} l-4.5 -7 h9 z" fill="{RED}" opacity=".9"/>')
        else:
            by = Y(bars[bi]["h"])
            o.append(f'<path d="M{bx:.1f} {by - 5:.1f} l-4.5 7 h9 z" fill="{GREEN}" opacity=".9"/>')
    # swing tags
    for i, p, txt, side in spec.get("tags", []):
        ty = Y(p) - 5 if side == "up" else Y(p) + 11
        o.append(f'<text x="{X(i):.1f}" y="{ty:.1f}" text-anchor="middle" class="pat-tag">{txt}</text>')
    o.append("</svg>")
    return Markup("".join(o))


@lru_cache(maxsize=1)
def login_charts():
    """Charts for the login background, in a fixed order: [(slot, svg)]."""
    builders = [
        ("tl", ascending_triangle), ("tr", bull_flag), ("bl", cup_and_handle),
        ("br", falling_wedge), ("mid", higher_highs_lows), ("hs", inverse_head_and_shoulders),
    ]
    return tuple((slot, render_chart(fn())) for slot, fn in builders)
