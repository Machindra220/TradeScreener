"""
weekly_uptrend.py — "Weekly Uptrend" watch-list built from weekly bars (Weinstein-style Stage 2).

Used by the India and US Stage2 screeners: after the scan fetches weekly bars for every scanned
symbol, this module lists the stocks that are in a healthy weekly uptrend:

  1. Weekly close above a RISING 30-week moving average
  2. Within 10% of the 52-week high
  3. 13-week return beats the benchmark's 13-week return
  4. Weekly volume expanding (average of the last 4 weeks > the 4 weeks before)
  5. Liquidity: average weekly volume >= 5 x 100,000 shares, price >= minimum price

Weekly bars are only used once the week is complete. If the newest daily bar is before that
week's Friday, the partial week is dropped (so a mid-week run reports the last completed week
and a Friday-close or weekend run includes the week that just ended).

It is a ranked watch-list, not a forecast. Everything is wrapped so a failure returns an empty
list and never affects the host screener's scan.
"""
from __future__ import annotations

import pandas as pd

MA_WEEKS = 30
NEAR_HIGH_MAX_PCT = 10.0       # max % below the 52-week high
MIN_WEEKLY_VOLUME = 500_000    # ~100k shares a day
MIN_BARS = 40


def _week_friday(ts: pd.Timestamp) -> pd.Timestamp:
    ts = pd.Timestamp(ts).normalize()
    return ts - pd.Timedelta(days=ts.weekday()) + pd.Timedelta(days=4)


def _completed(wdf: pd.DataFrame | None, daily_asof: pd.Timestamp) -> pd.DataFrame | None:
    """Weekly frame without a still-open final week."""
    if wdf is None or wdf.empty:
        return None
    wdf = wdf[~wdf.index.duplicated()].sort_index()
    if getattr(wdf.index, "tz", None) is not None:
        wdf = wdf.copy()
        wdf.index = wdf.index.tz_localize(None)
    if pd.Timestamp(daily_asof).normalize() < _week_friday(wdf.index[-1]):
        wdf = wdf.iloc[:-1]
    return wdf if len(wdf) else None


def find_weekly_uptrend(sym_meta: dict, weekly_data: dict, bench_weekly: pd.DataFrame | None,
                        daily_asof, min_price: float) -> dict:
    """
    sym_meta    {key: {"symbol": clean ticker, "sector": str}}; key matches weekly_data keys
    weekly_data {key: weekly OHLCV DataFrame}
    Returns {"stocks": [...], "asof": "dd-Mon-YYYY" (last completed week's Friday), "universe": n}
    """
    empty = {"stocks": [], "asof": None, "universe": 0}
    try:
        daily_asof = pd.Timestamp(daily_asof)
        bw = _completed(bench_weekly, daily_asof)
        if bw is None or len(bw) < 15:
            return empty
        bclose = bw["Close"].dropna()
        bench_ret13 = float(bclose.iloc[-1] / bclose.iloc[-14] - 1)
        asof = _week_friday(bw.index[-1]).strftime("%d-%b-%Y")

        rows, universe = [], 0
        for key, raw in weekly_data.items():
            try:
                w = _completed(raw, daily_asof)
                if w is None or len(w) < MIN_BARS or not {"Open", "High", "Close", "Volume"}.issubset(w.columns):
                    continue
                universe += 1
                c, v = w["Close"], w["Volume"].fillna(0)
                if c.isna().tail(14).any():
                    continue
                price = float(c.iloc[-1])
                if price < min_price or float(v.tail(13).mean()) < MIN_WEEKLY_VOLUME:
                    continue
                ma = c.rolling(MA_WEEKS).mean()
                ma_now, ma_prev = float(ma.iloc[-1]), float(ma.iloc[-5])
                if pd.isna(ma_now) or pd.isna(ma_prev) or not (price > ma_now and ma_now > ma_prev):
                    continue
                hi52 = float(w["High"].tail(52).max())
                from_high = (price / hi52 - 1) * 100
                if from_high < -NEAR_HIGH_MAX_PCT:
                    continue
                ret13 = float(price / c.iloc[-14] - 1)
                excess = (ret13 - bench_ret13) * 100
                if excess <= 0:
                    continue
                vol_ratio = float(v.tail(4).mean() / max(float(v.iloc[-8:-4].mean()), 1.0))
                if vol_ratio <= 1.0:
                    continue
                up_pct = float((w["Close"] > w["Open"]).tail(13).mean() * 100)
                ext = (price / ma_now - 1) * 100

                score = (
                    min(35.0, excess / 30.0 * 35.0)                                   # relative strength
                    + 25.0 * (1 - min(1.0, abs(from_high) / NEAR_HIGH_MAX_PCT))       # near the high
                    + (15.0 if ext <= 25 else max(0.0, 15.0 * (1 - (ext - 25) / 25)))  # not over-extended
                    + min(10.0, (vol_ratio - 1.0) / 0.5 * 10.0)                       # volume expansion
                    + 15.0 * max(0.0, min(1.0, (up_pct - 40.0) / 40.0))               # consistent up-weeks
                )
                meta = sym_meta.get(key, {})
                rows.append({
                    "symbol": meta.get("symbol", str(key)),
                    "sector": meta.get("sector", "Unknown"),
                    "price": round(price, 2),
                    "ma30w": round(ma_now, 2),
                    "ext_pct": round(ext, 1),
                    "ret_13w": round(ret13 * 100, 1),
                    "excess_13w": round(excess, 1),
                    "from_high_pct": round(from_high, 1),
                    "up_weeks_pct": round(up_pct),
                    "vol_ratio": round(vol_ratio, 2),
                    "score": round(score, 1),
                })
            except Exception:
                continue

        if rows:
            ranks = pd.Series({r["symbol"]: r["ret_13w"] for r in rows}).rank(pct=True)
            for r in rows:
                r["rs_pct"] = int(round(float(ranks[r["symbol"]]) * 100))
        rows.sort(key=lambda r: -r["score"])
        return {"stocks": rows, "asof": asof, "universe": universe}
    except Exception:
        return empty
