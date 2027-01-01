"""
sigma_line.py - Sigma Line (Dr. Pravin Mokashi) reconstruction.

The method's published documents describe the sigma line only in words and charts:
  * it is a step line drawn from the prominent peaks and troughs of the chart,
  * green = bullish (line under the price bars), red = bearish (line over the price bars),
    white/orange = weak or conflicting,
  * three lines exist, ripple (fast), wave (medium) and tide (slow),
  * an up breakout is a green bar closing above the red line; the line then flips DOWN to the
    recent trough and afterwards steps up with every higher low,
  * a bearish fakeout is a green bar that dips below the line but closes back above it.

The exact formula is not published, so this is a faithful approximation built from those rules:
each line is a swing stop-and-reverse level whose swing size (pivot half-window, in bars)
differs: ripple < wave < tide.  Treat it as "sigma-line style" analysis, not the author's code.

Known calibration gap (Nifty daily, Sep 2020 - Feb 2021, vs the author's published chart): flips,
breakouts and most steps agree (e.g. the 10,790 post-breakout level and the 11,535 / 13,131 / 14,223
steps), but the author's line also steps up to a base low such as the 1-Oct-2020 low (11,347) that no
swing-pivot rule can see, so it moves up earlier in some rallies.  Swing sizes are tunable per line.

Calibration check (Nifty daily, author's published values on 23-Nov-2022; plot order in the legend is
bull, bear, ripple, wave, tide): ripple 18,209.80, wave 17,969.40, tide 17,969.40 (the 10-Nov-2022 low).
A daily wave size of 4 cannot give 17,969.40 (the 3-Nov low sits inside its window); 3 can, so the
daily wave default is 3.  The tide matches the author's published tide line best with an asymmetric
swing (1 bar on the left, 6 on the right, see LEFT).  Scoring the daily ripple against the author's
2022 chart, 1 bar on the left / 2 on the right fits about twice as well as 2 / 2, so it uses LEFT too.
The ripple value 18,209.80 itself (the 18-Nov-2022 low) is not reproduced yet.
"""
from __future__ import annotations

import warnings

import numpy as np
import pandas as pd

# pivot half-window (bars on each side) per line, per timeframe
PARAMS = {
    "1d":  {"ripple": 2, "wave": 3, "tide": 6},
    "1wk": {"ripple": 2, "wave": 3, "tide": 5},
    "1mo": {"ripple": 2, "wave": 3, "tide": 4},
    # 5-day and 25-day bars (consecutive trading days, like TradingView's 5D / 25D) use the daily settings
    "5d":  {"ripple": 2, "wave": 3, "tide": 6},
    "25d": {"ripple": 2, "wave": 3, "tide": 6},
}
# bars needed before a frame is accepted (25-day charts have few bars even over ten years)
MIN_BARS = {"25d": 30}
LINES = ("ripple", "wave", "tide")
# bars needed on the LEFT of a pivot where it differs from the right-hand (confirmation) window.
# The daily tide fits the author's published Nifty line best with 1 bar on the left and 6 on the right;
# the daily ripple fits best with 1 on the left and 2 on the right.
LEFT = {"1d": {"ripple": 1, "tide": 1}, "5d": {"ripple": 1, "tide": 1}, "25d": {"ripple": 1, "tide": 1}}


def _pivots(h: np.ndarray, l: np.ndarray, n: int, left: int | None = None):
    """Boolean arrays marking confirmed-later pivot highs/lows (pivot at index p, known at p+n).
    `left` is the number of bars needed on the left (default n)."""
    L = n if left is None else left
    N = len(h)
    ph = np.zeros(N, bool)
    pl = np.zeros(N, bool)
    for p in range(L, N - n):
        wl = l[p - L:p + n + 1]
        wh = h[p - L:p + n + 1]
        if l[p] <= wl.min() and l[p] < l[p - L:p].min():
            pl[p] = True
        if h[p] >= wh.max() and h[p] > h[p - L:p].max():
            ph[p] = True
    return ph, pl


def sigma_line(h: np.ndarray, l: np.ndarray, c: np.ndarray, n: int, left: int | None = None):
    """
    One sigma line.  Returns (line, state, flip, settle) arrays:
      line   step level per bar (nan during warm-up)
      state  +1 bullish / -1 bearish
      flip   +1 / -1 on the bar a breakout flipped the state, else 0
      settle +1 / -1 on the bar the line finished its "flip" to the other side of the price
             (down to the recent trough after an up breakout, up to the recent peak after a
             down breakout), else 0
    """
    N = len(c)
    line = np.full(N, np.nan)
    state = np.zeros(N, int)
    flip = np.zeros(N, int)
    settle = np.zeros(N, int)
    L = n if left is None else left
    t0 = L + n
    if N <= t0 + 2:
        return line, state, flip, settle

    ph, pl = _pivots(h, l, n, L)
    pls: list[tuple[int, float]] = []
    phs: list[tuple[int, float]] = []
    for p in range(0, t0 - n + 1):            # pivots already confirmed at the start bar
        if pl[p]:
            pls.append((p, l[p]))
        if ph[p]:
            phs.append((p, h[p]))

    if c[t0] >= np.mean(c[:t0 + 1]):
        st, lv = 1, float(np.min(l[:t0 + 1]))
    else:
        st, lv = -1, float(np.max(h[:t0 + 1]))
    pend = False
    line[t0], state[t0] = lv, st

    for t in range(t0 + 1, N):
        p = t - n
        if p >= L:
            if pl[p]:
                pls.append((p, l[p]))
            if ph[p]:
                phs.append((p, h[p]))
        new_pl = p >= L and pl[p]
        new_ph = p >= L and ph[p]

        if st == 1:
            if c[t] < lv:                                  # down breakout
                st, pend = -1, True
                flip[t] = -1
            elif pend:                                     # flip down to the latest trough
                for _, pr in reversed(pls):
                    if pr < c[t]:
                        lv, pend = pr, False
                        settle[t] = 1
                        break
            elif new_pl and lv < l[p] < c[t]:              # higher low: step up
                lv = float(l[p])
        else:
            if c[t] > lv:                                  # up breakout
                st, pend = 1, True
                flip[t] = 1
            elif pend:                                     # flip up to the latest peak
                for _, pr in reversed(phs):
                    if pr > c[t]:
                        lv, pend = pr, False
                        settle[t] = -1
                        break
            elif new_ph and c[t] < h[p] < lv:              # lower high: step down
                lv = float(h[p])
        line[t], state[t] = lv, st
    return line, state, flip, settle


def compute(df: pd.DataFrame, tf: str = "1d", params: dict | None = None) -> dict | None:
    """All three sigma lines plus composite colouring for an OHLC frame (index ascending)."""
    if df is None or df.empty or not {"High", "Low", "Close"}.issubset(df.columns):
        return None
    d = df[["Open", "High", "Low", "Close"]].dropna() if "Open" in df.columns else df[["High", "Low", "Close"]].dropna()
    d = d[~d.index.duplicated()].sort_index()
    if len(d) < MIN_BARS.get(tf, 60):
        return None
    pr = params or PARAMS.get(tf, PARAMS["1d"])
    h, l, c = d["High"].to_numpy(float), d["Low"].to_numpy(float), d["Close"].to_numpy(float)
    out = {"index": d.index, "open": d["Open"].to_numpy(float) if "Open" in d.columns else c,
           "high": h, "low": l, "close": c, "params": pr}
    lf = LEFT.get(tf, {})
    out["left"] = {name: lf.get(name, pr[name]) for name in LINES}
    for name in LINES:
        ln, st, fl, se = sigma_line(h, l, c, pr[name], out["left"][name])
        out[name], out[name + "_state"], out[name + "_flip"], out[name + "_settle"] = ln, st, fl, se

    s = np.vstack([out[n + "_state"] for n in LINES])
    out["all_bull"] = (s == 1).all(axis=0)
    out["all_bear"] = (s == -1).all(axis=0)
    # bar colour: green all bullish, red all bearish, white mixed
    out["bar_color"] = np.where(out["all_bull"], 1, np.where(out["all_bear"], -1, 0))
    lines = np.vstack([out[n] for n in LINES])
    with warnings.catch_warnings(), np.errstate(invalid="ignore"):
        warnings.simplefilter("ignore", RuntimeWarning)
        avg = np.nanmean(lines, axis=0)
    out["avg_line"] = avg                                # continuous average, used by the chart
    out["bull_line"] = np.where(out["all_bull"], avg, np.nan)
    out["bear_line"] = np.where(out["all_bear"], avg, np.nan)
    prev = np.concatenate([[False], out["all_bull"][:-1]])
    prev_b = np.concatenate([[False], out["all_bear"][:-1]])
    out["blue_dot"] = out["all_bull"] & ~prev          # all three lines just turned green
    out["pink_dot"] = out["all_bear"] & ~prev_b
    return out


def segment_lengths(line: np.ndarray, state: np.ndarray):
    """Bar counts of consecutive constant-level segments (nan warm-up skipped)."""
    segs, run, last = [], 0, None
    for v in line:
        if np.isnan(v):
            continue
        if last is None or v == last:
            run += 1
        else:
            segs.append(run)
            run = 1
        last = v
    segs.append(run)
    return segs


# ───────────────────────────── screener analysis ─────────────────────────────

def _bars_since(mask: np.ndarray) -> int | None:
    """Bars since the last True (0 = on the last bar)."""
    idx = np.flatnonzero(mask)
    return int(len(mask) - 1 - idx[-1]) if len(idx) else None


def _fakeouts(o: dict, name: str) -> np.ndarray:
    """Bearish fakeout: bar dipped below a bullish line but closed back above it."""
    ln, st = o[name], o[name + "_state"]
    with np.errstate(invalid="ignore"):
        return (st == 1) & (o["low"] < ln) & (o["close"] > ln)


def analyse(o: dict, fresh_bars: int = 5, near_pct: float = 8.0) -> dict | None:
    """Long-side swing read of the latest bar."""
    N = len(o["close"])
    if N < 60:
        return None
    c, h, l, op = o["close"], o["high"], o["low"], o["open"]
    price = float(c[-1])
    ripple, wave, tide = (float(o[n][-1]) for n in LINES)
    if np.isnan([ripple, wave, tide]).any():
        return None
    r_bull, w_bull, t_bull = (o[n + "_state"][-1] == 1 for n in LINES)
    all_bull = bool(o["all_bull"][-1])

    blue_age = _bars_since(o["blue_dot"])
    up_flip_age = {n: _bars_since(o[n + "_flip"] == 1) for n in ("ripple", "wave")}
    fake_age = {n: _bars_since(_fakeouts(o, n)) for n in ("ripple", "wave")}
    trigger, trig_age = None, None
    cands = []
    if all_bull and blue_age is not None and blue_age <= fresh_bars:
        cands.append(("Blue dot (all 3 lines green)", blue_age))
    if t_bull:
        for n in ("wave", "ripple"):
            if up_flip_age[n] is not None and up_flip_age[n] <= fresh_bars:
                cands.append((f"{n.title()} up breakout", up_flip_age[n]))
            if fake_age[n] is not None and fake_age[n] <= 3:
                cands.append((f"{n.title()} bearish fakeout", fake_age[n]))
    if cands:
        trigger, trig_age = min(cands, key=lambda x: x[1])

    dist = {n: (price / float(o[n][-1]) - 1) * 100 for n in LINES}
    # price-structure: higher highs & higher lows over the last 10 vs the 10 before
    hh_hl = bool(h[-10:].max() > h[-20:-10].max() and l[-10:].min() > l[-20:-10].min())
    lh_ll = bool(h[-1] < h[-2] < h[-3] and l[-1] < l[-2] < l[-3])
    # segments of the wave line: strong momentum when segments are short (<= previous one)
    segs = segment_lengths(o["wave"], o["wave_state"])
    seg_strong = len(segs) >= 3 and segs[-2] <= segs[-3]
    seg_now = segs[-1] if segs else 0
    seg_extended = len(segs) >= 2 and seg_now > 2 * max(segs[-2], 1) and seg_now > 20
    extended = dist["wave"] > 15.0

    flags = []
    if lh_ll:
        flags.append("LH+LL bars")
    if seg_extended:
        flags.append("Long segment")
    if extended:
        flags.append("Extended")
    if not seg_strong and len(segs) >= 3:
        flags.append("Long prior segments")
    if c[-1] < c[-2] and (h[-1] - c[-1]) > 0.6 * max(h[-1] - l[-1], 1e-9) and h[-1] > h[-2]:
        flags.append("Weak close")

    if all_bull and trigger and dist["wave"] <= near_pct and not extended:
        signal = "Fresh Buy"
    elif all_bull and hh_hl and not lh_ll:
        signal = "Trending"
    elif t_bull and w_bull and not r_bull:
        signal = "Pullback"
    else:
        signal = None

    low5 = float(l[-5:].min())
    safe_stop = low5 if low5 < price else float(o["ripple"][-1]) if r_bull else low5
    trail = wave if w_bull and wave < price else (tide if t_bull and tide < price else safe_stop)
    stop = min(safe_stop, trail) if signal == "Fresh Buy" else safe_stop
    risk_pct = (price - stop) / price * 100 if stop < price else None

    return {
        "signal": signal, "trigger": trigger, "trigger_age": trig_age,
        "price": round(price, 2),
        "ripple": round(ripple, 2), "wave": round(wave, 2), "tide": round(tide, 2),
        "ripple_state": "Bull" if r_bull else "Bear", "wave_state": "Bull" if w_bull else "Bear",
        "tide_state": "Bull" if t_bull else "Bear",
        "dist_ripple": round(dist["ripple"], 1), "dist_wave": round(dist["wave"], 1),
        "dist_tide": round(dist["tide"], 1),
        "blue_dot_age": blue_age if all_bull else None,
        "hh_hl": hh_hl, "seg_strong": bool(seg_strong), "seg_len": int(seg_now),
        "flags": flags,
        "safe_stop": round(float(stop), 2), "trail_stop": round(float(trail), 2),
        "risk_pct": None if risk_pct is None else round(risk_pct, 1),
    }


# ───────────────────────── events, momentum, levels, trades ─────────────────────────
# Everything below only looks at bars up to the one it reports on (no look-ahead): pivots are
# used only after their confirmation bar (p + n).

def events(o: dict) -> list[dict]:
    """
    Chronological chart events for every line:
      breakout_up / breakout_down   close beyond the line (the line flips side)
      flip                          the line finished flipping to the other side of the price
      fakeout_bear / fakeout_bull   bar crossed the line intraday but closed back on the right side
      blue_dot / pink_dot           all three lines just agreed
    Each: {i, time, type, line, price}.
    """
    idx = o["index"]
    ev: list[dict] = []

    def add(i, typ, line, price):
        ev.append({"i": int(i), "time": idx[i], "type": typ, "line": line, "price": float(price)})

    for name in LINES:
        ln, st = o[name], o[name + "_state"]
        for i in np.flatnonzero(o[name + "_flip"] == 1):
            add(i, "breakout_up", name, o["close"][i])
        for i in np.flatnonzero(o[name + "_flip"] == -1):
            add(i, "breakout_down", name, o["close"][i])
        for i in np.flatnonzero(o[name + "_settle"] != 0):
            add(i, "flip", name, ln[i])
        with np.errstate(invalid="ignore"):
            fb = (st == 1) & (o["low"] < ln) & (o["close"] > ln)
            fr = (st == -1) & (o["high"] > ln) & (o["close"] < ln)
        for i in np.flatnonzero(fb):
            add(i, "fakeout_bear", name, o["low"][i])
        for i in np.flatnonzero(fr):
            add(i, "fakeout_bull", name, o["high"][i])
    for i in np.flatnonzero(o["blue_dot"]):
        add(i, "blue_dot", "all", o["low"][i])
    for i in np.flatnonzero(o["pink_dot"]):
        add(i, "pink_dot", "all", o["high"][i])
    ev.sort(key=lambda e: (e["i"], e["type"], e["line"]))
    return ev


def momentum(o: dict, name: str = "wave") -> dict:
    """
    Strength of one line's trend, from the documented rules:
      strong bullish = higher highs & higher lows with SHORT line segments (the current segment
                       no longer than the one before); otherwise weak bullish
      strong bearish = lower highs & lower lows with short segments; otherwise weak bearish
    """
    h, l = o["high"], o["low"]
    st = int(o[name + "_state"][-1])
    segs = segment_lengths(o[name], o[name + "_state"])
    seg_now = segs[-1] if segs else 0
    prev = segs[-2] if len(segs) >= 2 else None
    short = prev is not None and seg_now <= prev
    if len(h) >= 20:
        hh_hl = bool(h[-10:].max() > h[-20:-10].max() and l[-10:].min() > l[-20:-10].min())
        lh_ll = bool(h[-10:].max() < h[-20:-10].max() and l[-10:].min() < l[-20:-10].min())
    else:
        hh_hl = lh_ll = False
    if st == 1:
        label = "Strong bullish" if (hh_hl and short) else "Weak bullish"
    else:
        label = "Strong bearish" if (lh_ll and short) else "Weak bearish"
    return {"line": name, "state": "Bull" if st == 1 else "Bear", "label": label,
            "hh_hl": hh_hl, "lh_ll": lh_ll, "segment_now": int(seg_now),
            "segment_prev": None if prev is None else int(prev), "short_segment": bool(short)}


def levels(o: dict, name: str = "wave") -> dict:
    """
    Latest confirmed trough / peak at the chosen line's swing size, plus the nearest support and
    resistance around the last close, taken from all three lines and every confirmed pivot.
    """
    n = o["params"][name]
    h, l, c = o["high"], o["low"], o["close"]
    N = len(c)
    ph, pl = _pivots(h, l, n, o.get("left", {}).get(name))
    last = N - 1 - n                                      # newest pivot already confirmed
    lows = [(int(p), float(l[p])) for p in np.flatnonzero(pl) if p <= last]
    highs = [(int(p), float(h[p])) for p in np.flatnonzero(ph) if p <= last]
    price = float(c[-1])
    sup = [v for _, v in lows if v < price] + [float(o[k][-1]) for k in LINES if o[k][-1] < price]
    res = [v for _, v in highs if v > price] + [float(o[k][-1]) for k in LINES if o[k][-1] > price]
    idx = o["index"]
    return {
        "latest_trough": None if not lows else {"i": lows[-1][0], "time": idx[lows[-1][0]], "price": lows[-1][1]},
        "latest_peak": None if not highs else {"i": highs[-1][0], "time": idx[highs[-1][0]], "price": highs[-1][1]},
        "support": max(sup) if sup else None,
        "resistance": min(res) if res else None,
        "pivot_lows": [{"i": p, "time": idx[p], "price": v} for p, v in lows],
        "pivot_highs": [{"i": p, "time": idx[p], "price": v} for p, v in highs],
    }


def trades(o: dict, name: str = "wave", stop_bars: int = 5) -> list[dict]:
    """
    Long entries and exits, walked forward bar by bar.
      entry      all three lines green AND the selected line just broke out upward, a blue dot
                 appeared, or a bearish fakeout closed back above a green line.  After a gap-up
                 open (open above the previous high) the entry waits for a close above that
                 gap bar's high.
      safe stop  lowest low of the `stop_bars` bars before the entry bar
      trail      the selected line while it is green and below the price; never moved down
      exit       a close below the trailing stop, or the selected line turning red
    Returns [{entry_i, entry_time, entry, safe_stop, stop, exit_i, exit_time, exit, open, ret_pct}].
    """
    c, h, l, op = o["close"], o["high"], o["low"], o["open"]
    ln, st = o[name], o[name + "_state"]
    N = len(c)
    idx = o["index"]
    with np.errstate(invalid="ignore"):
        fake = (st == 1) & (l < ln) & (c > ln)
    trig = (o["blue_dot"] | (o[name + "_flip"] == 1) | fake) & o["all_bull"]
    out: list[dict] = []
    pos = None
    gap_high = None
    for i in range(1, N):
        if pos is None:
            go = False
            if gap_high is not None:
                if c[i] > gap_high:
                    go, gap_high = True, None
                elif not o["all_bull"][i]:
                    gap_high = None
            elif trig[i]:
                if op[i] > h[i - 1]:                      # gap-up open: wait for a close above its high
                    gap_high = float(h[i])
                else:
                    go = True
            if go:
                s0 = max(0, i - stop_bars)
                safe = float(l[s0:i].min()) if i > s0 else float(l[i])
                pos = {"entry_i": i, "entry_time": idx[i], "entry": float(c[i]),
                       "safe_stop": safe, "stop": safe}
        else:
            if st[i] == 1 and not np.isnan(ln[i]) and ln[i] < c[i]:
                pos["stop"] = max(pos["stop"], float(ln[i]))   # trail up, never down
            if c[i] < pos["stop"] or st[i] == -1:
                pos.update({"exit_i": i, "exit_time": idx[i], "exit": float(c[i]), "open": False})
                pos["ret_pct"] = (pos["exit"] / pos["entry"] - 1) * 100
                out.append(pos)
                pos = None
    if pos is not None:
        pos.update({"exit_i": None, "exit_time": None, "exit": None, "open": True,
                    "ret_pct": (float(c[-1]) / pos["entry"] - 1) * 100})
        out.append(pos)
    return out


def extras(o: dict, a: dict, near_break_pct: float = 3.0, fresh_bars: int = 5) -> dict:
    """
    Extra per-stock fields for the screener table and its condition filters (bullish AND bearish).
    `a` is the dict returned by analyse().  Condition keys in `cats`:
      all_bull / all_bear         all three lines green / red
      blue_dot / pink_dot         the dot appeared within `fresh_bars` bars and the lines still agree
      above_bull / below_bear     price above the green bull line / below the red bear line
      strong_mom                  wave momentum "Strong bullish" (higher highs+lows, short segments)
      hh_hl                       higher highs and higher lows on the bars
      strong_trend                all_bull + hh_hl + strong_mom
      breakout                    wave or ripple up breakout within `fresh_bars` bars
      potential                   wave or ripple still red, price within `near_break_pct`% under it
      fakeout_rev                 bearish fakeout (dip below a green line, close above) in the last 3 bars
      fresh_flip                  any of the three lines broke out upward within `fresh_bars` bars
    """
    c = o["close"]
    price = float(c[-1])
    bl = o["bull_line"][-1]
    br = o["bear_line"][-1]
    bull_line = None if np.isnan(bl) else float(bl)
    bear_line = None if np.isnan(br) else float(br)
    all_bull, all_bear = bool(o["all_bull"][-1]), bool(o["all_bear"][-1])
    pink_age = _bars_since(o["pink_dot"]) if all_bear else None
    blue_age = a.get("blue_dot_age")
    mom = momentum(o, "wave")

    up_age = {n: _bars_since(o[n + "_flip"] == 1) for n in LINES}
    breakout_age = min([v for k, v in up_age.items() if k in ("wave", "ripple") and v is not None] or [None]) \
        if any(up_age[k] is not None for k in ("wave", "ripple")) else None
    flip_ages = [v for v in up_age.values() if v is not None]
    fresh_flip = bool(flip_ages and min(flip_ages) <= fresh_bars)
    fake_ages = [v for v in (_bars_since(_fakeouts(o, n)) for n in ("wave", "ripple")) if v is not None]
    tide_bull = o["tide_state"][-1] == 1

    potential = False
    for n in ("wave", "ripple"):
        if o[n + "_state"][-1] == -1:
            gap = (float(o[n][-1]) / price - 1) * 100
            potential = potential or (0 < gap <= near_break_pct)

    cats = []
    if all_bull: cats.append("all_bull")
    if all_bear: cats.append("all_bear")
    if all_bull and blue_age is not None and blue_age <= fresh_bars: cats.append("blue_dot")
    if all_bear and pink_age is not None and pink_age <= fresh_bars: cats.append("pink_dot")
    if bull_line is not None and price > bull_line: cats.append("above_bull")
    if bear_line is not None and price < bear_line: cats.append("below_bear")
    if mom["label"] == "Strong bullish": cats.append("strong_mom")
    if a.get("hh_hl"): cats.append("hh_hl")
    if all_bull and a.get("hh_hl") and mom["label"] == "Strong bullish": cats.append("strong_trend")
    if breakout_age is not None and breakout_age <= fresh_bars: cats.append("breakout")
    if potential: cats.append("potential")
    if tide_bull and fake_ages and min(fake_ages) <= 3: cats.append("fakeout_rev")
    if fresh_flip: cats.append("fresh_flip")

    trig_age = a.get("trigger_age")
    sig_i = len(c) - 1 - (trig_age or 0) if a.get("trigger") else len(c) - 1
    chg = (price / float(c[-2]) - 1) * 100 if len(c) > 1 else 0.0
    return {
        "daily_pct": round(chg, 2),
        "bull_line": None if bull_line is None else round(bull_line, 2),
        "bear_line": None if bear_line is None else round(bear_line, 2),
        "trend": "Bullish" if all_bull else "Bearish" if all_bear else "Mixed",
        "momentum": mom["label"], "momentum_segments": f'{mom["segment_now"]}/{mom["segment_prev"] if mom["segment_prev"] is not None else "-"}',
        "breakout": ("Up breakout" + (" (today)" if breakout_age == 0 else f" ({breakout_age}b ago)")) if breakout_age is not None and breakout_age <= fresh_bars
                    else "Potential breakout" if potential else "—",
        "dot": "Blue" if "blue_dot" in cats else "Pink" if "pink_dot" in cats else "—",
        "signal_date": o["index"][sig_i].strftime("%Y-%m-%d"),
        "entry_ref": round(price, 2),
        "cats": cats,
    }
