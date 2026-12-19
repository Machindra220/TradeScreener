"""
Candlestick Pattern Screener — US (S&P 500) and India (Nifty 500)
Pure pandas/numpy implementation — no additional libraries required.
Detects patterns on the last CLOSED candle for Daily / Weekly / Monthly timeframes.
"""
import os, json, uuid, threading
import pandas as pd
import numpy as np
import yfinance as yf  # kept for _compute_rs benchmark download
import requests
from io import StringIO
from datetime import datetime, timedelta
from flask import Blueprint, render_template, request, redirect, jsonify

candle_bp = Blueprint("candle", __name__)

_lock     = threading.Lock()
_progress = {"running": False, "pct": 0, "msg": "Idle", "processed": 0, "total": 0, "stage": "idle"}

UPLOAD_DIR    = os.path.abspath(os.path.join(os.getcwd(), "uploads", "candle_screener"))
HISTORY_DIR   = os.path.join(UPLOAD_DIR, "history_cache")
SNAP_DIR_US   = os.path.join(HISTORY_DIR, "us")
SNAP_DIR_INDIA= os.path.join(HISTORY_DIR, "india")
for _d in (UPLOAD_DIR, HISTORY_DIR, SNAP_DIR_US, SNAP_DIR_INDIA):
    os.makedirs(_d, exist_ok=True)

RESULTS_US    = os.path.join(UPLOAD_DIR, "last_results_us.json")
RESULTS_INDIA = os.path.join(UPLOAD_DIR, "last_results_india.json")
META_US       = os.path.join(HISTORY_DIR, "meta_us.json")
META_INDIA    = os.path.join(HISTORY_DIR, "meta_india.json")
HISTORY_LIMIT = 5

# ── Liquidity filter ──────────────────────────────────────────────────────────
# 20-day average volume must exceed this threshold.
# Stocks below are illiquid — spreads are wide and candle signals are unreliable.
MIN_AVG_VOL = {
    "INDIA": 100_000,   # 1 lakh shares/day — NSE liquidity floor
    "US":    100_000,   # 100 k shares/day  — US institutional liquidity floor
}

def _snap_dir(market: str) -> str:
    return SNAP_DIR_US if market == "US" else SNAP_DIR_INDIA

TIMEFRAMES = {
    "daily":   {"label": "Daily",   "interval": "1d",  "lookback_days": 365},
    "weekly":  {"label": "Weekly",  "interval": "1wk", "lookback_days": 365 * 3},
    "monthly": {"label": "Monthly", "interval": "1mo", "lookback_days": 365 * 4},
}

# ── Universe sources ──────────────────────────────────────────────────────────

SCREENER_SOURCES = {
    "default":   ("Full Index (Default)",               None,                                              None),
    "ibd":       ("IBD SmartSelect",
                  "uploads/ibd_india/last_ibd_india_results.json",
                  "uploads/ibd_us/last_ibd_us_results.json"),
    "volar":     ("Volar Stage-2",
                  "uploads/volar_ind/last_volar_results.json",
                  "uploads/volar_us/last_volar_us_results.json"),
    "rs_roc":    ("RS/ROC Momentum",
                  "uploads/rs_roc/last_rs_roc_results.json",
                  "uploads/rs_roc_us/last_rs_roc_us_results.json"),
    "launchpad": ("Stage-2 Launchpad",
                  "uploads/stage2_launchpad/last_launchpad_results.json",
                  None),
}


def _load_screener_json(path):
    if not path or not os.path.exists(path):
        return []
    with open(path) as f:
        try:
            d = json.load(f)
        except Exception:
            return []
    stocks = d.get("stocks", d) if isinstance(d, dict) else d
    if not isinstance(stocks, list):
        return []
    result = []
    for s in stocks:
        sym = s.get("symbol_clean") or s.get("symbol", "")
        sym = str(sym).strip().upper().replace(".NS", "")
        if sym:
            result.append({"symbol": sym, "sector": s.get("sector", "Unknown")})
    return result


PIN_JSON = {m: os.path.join(UPLOAD_DIR, f"candle_{m.lower()}_source.json") for m in ("US", "INDIA")}

def _pinned_csv(market):
    p = PIN_JSON[market]
    if os.path.exists(p):
        try:
            with open(p) as f:
                cfg = json.load(f)
            fp = cfg.get("path", "")
            if fp and os.path.exists(fp):
                return fp, cfg.get("name", os.path.basename(fp))
        except (json.JSONDecodeError, OSError):
            pass
    return None, None

def _read_candle_csv(path):
    try:
        df = pd.read_csv(path, encoding='utf-8-sig')
    except UnicodeDecodeError:
        df = pd.read_csv(path, encoding='latin-1')
    df.columns = [str(c).lstrip('﻿').strip() for c in df.columns]
    return df

def _get_stock_list(source_key, market, csv_path=None):
    if csv_path and os.path.exists(csv_path):
        try:
            df = _read_candle_csv(csv_path)
            col = next((c for c in ["Symbol", "symbol"] if c in df.columns), df.columns[0])
            stocks = []
            for s in df[col].dropna().unique():
                sym = str(s).strip().upper().replace(".NS", "")
                sector = str(df.loc[df[col] == s, "Sector"].iloc[0]) if "Sector" in df.columns else "Custom"
                stocks.append({"symbol": sym, "sector": sector})
            return stocks, os.path.basename(csv_path)
        except Exception:
            pass

    src  = SCREENER_SOURCES.get(source_key, SCREENER_SOURCES["default"])
    path = src[1] if market == "INDIA" else src[2]
    if path:
        stocks = _load_screener_json(path)
        if stocks:
            if market == "US":
                # Enrich missing sectors from S&P 500 sector map
                sec_map = _get_snp500_sector_map()
                for s in stocks:
                    if s.get("sector", "Unknown") == "Unknown" and s["symbol"] in sec_map:
                        s["sector"] = sec_map[s["symbol"]]
            return stocks, src[0]

    if market == "INDIA":
        return _fetch_nifty500(), "Nifty 500 Index (Default)"
    return _fetch_snp500(), "S&P 500 Index (Default)"


_snp500_sector_cache: dict = {}

def _fetch_snp500():
    try:
        headers = {"User-Agent": "Mozilla/5.0"}
        r = requests.get("https://en.wikipedia.org/wiki/List_of_S%26P_500_companies", headers=headers, timeout=10)
        df = pd.read_html(StringIO(r.text))[0]
        df["Symbol"] = df["Symbol"].str.replace(".", "-", regex=False)
        records = df[["Symbol", "GICS Sector"]].rename(columns={"Symbol": "symbol", "GICS Sector": "sector"}).to_dict("records")
        # cache symbol→sector for enrichment
        global _snp500_sector_cache
        _snp500_sector_cache = {r["symbol"]: r["sector"] for r in records}
        return records
    except Exception as e:
        print(f"S&P 500 fetch error: {e}")
        return []


def _get_snp500_sector_map():
    """Return cached S&P 500 symbol→sector map, fetching once if needed."""
    global _snp500_sector_cache
    if not _snp500_sector_cache:
        _fetch_snp500()
    return _snp500_sector_cache


def _fetch_nifty500():
    try:
        df = pd.read_csv("https://archives.nseindia.com/content/indices/ind_nifty500list.csv")
        return df[["Symbol", "Industry"]].rename(columns={"Symbol": "symbol", "Industry": "sector"}).to_dict("records")
    except Exception as e:
        print(f"Nifty 500 fetch error: {e}")
        return []


# ── Candlestick pattern detection ─────────────────────────────────────────────

ALL_PATTERNS = [
    "Doji",
    "Hammer",
    "Inverted Hammer",
    "Shooting Star",
    "Bullish Engulfing",
    "Bearish Engulfing",
    "Bullish Harami",
    "Bearish Harami",
    "Piercing Line",
    "Dark Cloud Cover",
    "Morning Star",
    "Evening Star",
    "Three White Soldiers",
    "Three Black Crows",
    "Spinning Top",
    "Marubozu Bullish",
    "Marubozu Bearish",
    # Trend continuation
    "Bull Flag",
    "Inside Bar",
    "Pocket Pivot",
]

BULLISH_PATTERNS = {
    "Hammer", "Inverted Hammer", "Bullish Engulfing", "Bullish Harami",
    "Piercing Line", "Morning Star", "Three White Soldiers", "Marubozu Bullish",
    "Bull Flag", "Pocket Pivot",
}
BEARISH_PATTERNS = {
    "Shooting Star", "Bearish Engulfing", "Bearish Harami", "Dark Cloud Cover",
    "Evening Star", "Three Black Crows", "Marubozu Bearish",
}
CONTINUATION_PATTERNS = {"Bull Flag", "Inside Bar", "Pocket Pivot"}


def calc_atr_levels(ohlc, direction, period=14):
    """
    Compute ATR(period) on the last closed bar and return SL / T1 / T2.
    direction: 1 = bullish (long), -1 = bearish (short)
    Returns dict with keys: atr, sl, t1, t2, move_t1, move_t1_pct, rr
    """
    if len(ohlc) < period + 1:
        return {}
    try:
        high  = ohlc["High"]
        low   = ohlc["Low"]
        close = ohlc["Close"]
        prev_close = close.shift(1)
        tr = pd.concat([
            high - low,
            (high - prev_close).abs(),
            (low  - prev_close).abs(),
        ], axis=1).max(axis=1)
        atr = float(tr.rolling(period).mean().iloc[-1])
        if atr <= 0 or pd.isna(atr):
            return {}
        entry = float(close.iloc[-1])
        if direction == 1:   # bullish
            sl = round(entry - 1.0 * atr, 2)
            t1 = round(entry + 1.5 * atr, 2)
            t2 = round(entry + 3.0 * atr, 2)
        else:                # bearish
            sl = round(entry + 1.0 * atr, 2)
            t1 = round(entry - 1.5 * atr, 2)
            t2 = round(entry - 3.0 * atr, 2)
        move_t1     = round(abs(t1 - entry), 2)
        move_t1_pct = round(abs(t1 - entry) / entry * 100, 2)
        return {
            "atr":          round(atr, 2),
            "sl":           sl,
            "t1":           t1,
            "t2":           t2,
            "move_t1":      move_t1,
            "move_t1_pct":  move_t1_pct,
            "rr":           "1.5R",
            "direction":    direction,
        }
    except Exception:
        return {}


# ── Pattern rules ─────────────────────────────────────────────────────────────
# A reversal pattern only counts when it appears at the end of the right trend
# (bullish reversals after a decline, bearish reversals after a rally), with candle
# sizes that are meaningful against the stock's own ATR. Anything else is noise.

TREND_LOOKBACK   = 8      # bars before the pattern used to judge the prior trend
TREND_MIN_ATR    = 1.5    # net move over the lookback must be at least 1.5 x ATR


def _atr_last(df, period=14):
    high, low, close = df["High"], df["Low"], df["Close"]
    prev = close.shift(1)
    tr = pd.concat([high - low, (high - prev).abs(), (low - prev).abs()], axis=1).max(axis=1)
    v = tr.rolling(period).mean().iloc[-1]
    return float(v) if v == v else 0.0


def _prior_trend(close, ref_idx, atr):
    """-1 = down, +1 = up, 0 = sideways: net move of the TREND_LOOKBACK bars ending at ref_idx."""
    if ref_idx - TREND_LOOKBACK < 0 or atr <= 0:
        return 0
    mv = float(close[ref_idx]) - float(close[ref_idx - TREND_LOOKBACK])
    if mv <= -TREND_MIN_ATR * atr:
        return -1
    if mv >= TREND_MIN_ATR * atr:
        return 1
    return 0


def detect_patterns(df):
    """Candlestick patterns on the last closed bar. Returns {pattern: +1 / -1 / 0}."""
    n = len(df)
    if n < 20:
        return {}
    atr = _atr_last(df)
    if atr <= 0:
        return {}
    O = df["Open"].values.astype(float)
    H = df["High"].values.astype(float)
    L = df["Low"].values.astype(float)
    C = df["Close"].values.astype(float)

    def bar(i):
        o, h, l, c = O[i], H[i], L[i], C[i]
        return dict(o=o, h=h, l=l, c=c, body=abs(c - o), rng=h - l,
                    uw=h - max(o, c), lw=min(o, c) - l, bull=c > o, bear=c < o,
                    mid=(o + c) / 2, top=max(o, c), bot=min(o, c))

    b0, b1, b2 = bar(n - 1), bar(n - 2), bar(n - 3)
    tr1 = _prior_trend(C, n - 2, atr)      # trend before a single-candle pattern
    tr2 = _prior_trend(C, n - 3, atr)      # ... before a 2-candle pattern
    tr3 = _prior_trend(C, n - 4, atr)      # ... before a 3-candle pattern
    P = {}

    r0 = b0["rng"]
    if r0 <= 0:
        return {}

    # ── neutral ──
    if b0["body"] / r0 < 0.10 and r0 >= 0.5 * atr:
        P["Doji"] = 0
    elif b0["body"] / r0 < 0.30 and r0 >= 0.5 * atr and b0["uw"] > b0["body"] * 0.5 and b0["lw"] > b0["body"] * 0.5:
        P["Spinning Top"] = 0

    # ── single candle (needs a normal-sized candle) ──
    if r0 >= 0.8 * atr and b0["body"] / r0 >= 0.10:
        close_pos = (b0["c"] - b0["l"]) / r0           # 1 = closed at the high
        if tr1 == -1 and b0["lw"] >= 2 * b0["body"] and b0["uw"] <= 0.10 * r0 and close_pos >= 0.66:
            P["Hammer"] = 1
        if tr1 == -1 and b0["uw"] >= 2 * b0["body"] and b0["lw"] <= 0.10 * r0 and close_pos <= 0.34 and b0["bull"]:
            P["Inverted Hammer"] = 1
        if tr1 == 1 and b0["uw"] >= 2 * b0["body"] and b0["lw"] <= 0.10 * r0 and close_pos <= 0.34:
            P["Shooting Star"] = -1
    if r0 >= 1.0 * atr and b0["body"] / r0 >= 0.92:
        if b0["bull"]:
            P["Marubozu Bullish"] = 1
        elif b0["bear"]:
            P["Marubozu Bearish"] = -1

    # ── two candle ──
    big1 = b1["body"] >= 0.8 * atr
    if tr2 == -1 and b1["bear"] and b0["bull"] and b0["o"] <= b1["c"] and b0["c"] >= b1["o"] \
            and b0["body"] > b1["body"] and b1["body"] >= 0.4 * atr and b0["body"] >= 0.8 * atr:
        P["Bullish Engulfing"] = 1
    if tr2 == 1 and b1["bull"] and b0["bear"] and b0["o"] >= b1["c"] and b0["c"] <= b1["o"] \
            and b0["body"] > b1["body"] and b1["body"] >= 0.4 * atr and b0["body"] >= 0.8 * atr:
        P["Bearish Engulfing"] = -1

    inside = b0["top"] <= b1["top"] and b0["bot"] >= b1["bot"] and b0["body"] <= 0.5 * b1["body"]
    if tr2 == -1 and big1 and b1["bear"] and b0["bull"] and inside:
        P["Bullish Harami"] = 1
    if tr2 == 1 and big1 and b1["bull"] and b0["bear"] and inside:
        P["Bearish Harami"] = -1

    strong1 = b1["rng"] > 0 and b1["body"] / b1["rng"] >= 0.6 and big1
    if tr2 == -1 and strong1 and b1["bear"] and b0["bull"] and b0["o"] < b1["c"] \
            and b0["c"] > b1["mid"] and b0["c"] < b1["o"] and b0["body"] >= 0.6 * atr:
        P["Piercing Line"] = 1
    if tr2 == 1 and strong1 and b1["bull"] and b0["bear"] and b0["o"] > b1["c"] \
            and b0["c"] < b1["mid"] and b0["c"] > b1["o"] and b0["body"] >= 0.6 * atr:
        P["Dark Cloud Cover"] = -1

    # ── three candle ──
    big2 = b2["rng"] > 0 and b2["body"] / b2["rng"] >= 0.6 and b2["body"] >= 0.8 * atr
    star = b1["body"] <= 0.3 * b2["body"]
    if tr3 == -1 and big2 and b2["bear"] and star and b1["top"] <= b2["c"] + 0.1 * b2["body"] \
            and b0["bull"] and b0["c"] > b2["mid"] and b0["body"] >= 0.6 * atr:
        P["Morning Star"] = 1
    if tr3 == 1 and big2 and b2["bull"] and star and b1["bot"] >= b2["c"] - 0.1 * b2["body"] \
            and b0["bear"] and b0["c"] < b2["mid"] and b0["body"] >= 0.6 * atr:
        P["Evening Star"] = -1

    bars3 = (b2, b1, b0)
    if tr3 <= 0 and all(b["bull"] and b["body"] >= 0.5 * atr and b["uw"] <= 0.3 * b["body"] for b in bars3) \
            and b0["c"] > b1["c"] > b2["c"] \
            and b2["bot"] <= b1["o"] <= b2["top"] and b1["bot"] <= b0["o"] <= b1["top"]:
        P["Three White Soldiers"] = 1
    if tr3 >= 0 and all(b["bear"] and b["body"] >= 0.5 * atr and b["lw"] <= 0.3 * b["body"] for b in bars3) \
            and b0["c"] < b1["c"] < b2["c"] \
            and b2["bot"] <= b1["o"] <= b2["top"] and b1["bot"] <= b0["o"] <= b1["top"]:
        P["Three Black Crows"] = -1
    return P


def detect_continuation(df):
    """Daily trend-continuation setups. df needs Open, High, Low, Close, Volume."""
    P = {}
    n = len(df)
    if n < 60:
        return P
    atr = _atr_last(df)
    c, h, l, o = df["Close"], df["High"], df["Low"], df["Open"]
    sma50 = float(c.rolling(50).mean().iloc[-1])
    last = float(c.iloc[-1])

    # Inside bar: compression inside a meaningful "mother" bar (neutral until it breaks out)
    if float(h.iloc[-1]) < float(h.iloc[-2]) and float(l.iloc[-1]) > float(l.iloc[-2]) \
            and (float(h.iloc[-2]) - float(l.iloc[-2])) >= 1.0 * atr:
        P["Inside Bar"] = 0

    has_vol = "Volume" in df.columns
    vol = df["Volume"] if has_vol else None

    # Bull flag: 10%+ pole, tight quiet flag, still above the 50-day, closing in the top of the flag
    base = float(c.iloc[-11])
    if base > 0 and last > sma50:
        pole = (float(c.iloc[-6]) - base) / base * 100
        fh, fl = float(h.iloc[-5:].max()), float(l.iloc[-5:].min())
        frange = (fh - fl) / last * 100
        near_top = fh > fl and (last - fl) / (fh - fl) >= 0.6
        quiet = (not has_vol) or float(vol.iloc[-5:].mean()) < float(vol.iloc[-11:-5].mean())
        if pole >= 10 and frange <= 8 and near_top and quiet:
            P["Bull Flag"] = 1

    # Pocket pivot: up day closing in its upper half on volume above every down-day of the last 10
    if has_vol and last > float(o.iloc[-1]) and last > sma50 and last <= sma50 * 1.15:
        rng = float(h.iloc[-1]) - float(l.iloc[-1])
        if rng > 0 and (last - float(l.iloc[-1])) / rng >= 0.5:
            down = [float(vol.iloc[i]) for i in range(-11, -1) if float(c.iloc[i]) < float(o.iloc[i])]
            if down and float(vol.iloc[-1]) > max(down):
                P["Pocket Pivot"] = 1
    return P


# ── Confidence score ──────────────────────────────────────────────────────────
PATTERN_QUALITY = {
    "Morning Star": 45, "Evening Star": 45,
    "Three White Soldiers": 40, "Three Black Crows": 40,
    "Bullish Engulfing": 40, "Bearish Engulfing": 40,
    "Piercing Line": 35, "Dark Cloud Cover": 35,
    "Hammer": 32, "Shooting Star": 32,
    "Pocket Pivot": 32, "Bull Flag": 32,
    "Inverted Hammer": 22, "Marubozu Bullish": 22, "Marubozu Bearish": 22,
    "Bullish Harami": 20, "Bearish Harami": 20,
}
CONTINUATION_LIKE = {"Pocket Pivot", "Bull Flag", "Marubozu Bullish", "Marubozu Bearish",
                     "Three White Soldiers", "Three Black Crows"}
CONF_MIN = {"daily": 45, "weekly": 45, "monthly": 40}
CONF_MAX = {"daily": 60, "weekly": 40, "monthly": 30}
TF_BONUS = 15


def score_setup(matched, direction, df, vol_ratio):
    """0-100 confidence for one direction. Returns (score, [reasons])."""
    dirs = {p: s for p, s in matched.items() if s == direction and p in PATTERN_QUALITY}
    if direction == 0 or not dirs:
        return 0, []
    best = max(dirs, key=lambda p: PATTERN_QUALITY[p])
    score = PATTERN_QUALITY[best]
    reasons = [f"{best}"]
    if len(dirs) > 1:
        score += 10
        reasons.append(f"{len(dirs)} patterns agree")

    # volume on the signal bar
    if vol_ratio >= 1.5:
        score += 20; reasons.append(f"volume {vol_ratio:.1f}x")
    elif vol_ratio >= 1.2:
        score += 13; reasons.append(f"volume {vol_ratio:.1f}x")
    elif vol_ratio >= 1.0:
        score += 7

    # location / trend
    atr = _atr_last(df)
    close = df["Close"]
    last = float(close.iloc[-1])
    sma50 = float(close.rolling(50).mean().iloc[-1]) if len(close) >= 50 else None
    sma200 = float(close.rolling(200).mean().iloc[-1]) if len(close) >= 200 else None
    if best in CONTINUATION_LIKE:
        if direction == 1 and sma50 and sma200 and last > sma50 > sma200:
            score += 20; reasons.append("in uptrend")
        elif direction == 1 and sma50 and last > sma50:
            score += 10
        elif direction == -1 and sma50 and sma200 and last < sma50 < sma200:
            score += 20; reasons.append("in downtrend")
        elif direction == -1 and sma50 and last < sma50:
            score += 10
    elif atr > 0:
        look = df.tail(20)
        if direction == 1:
            gap = (float(df["Low"].iloc[-3:].min()) - float(look["Low"].min())) / atr
        else:
            gap = (float(look["High"].max()) - float(df["High"].iloc[-3:].max())) / atr
        if gap <= 1.0:
            score += 20; reasons.append("at 20-bar " + ("low" if direction == 1 else "high"))
        elif gap <= 2.0:
            score += 10
    return int(min(score, 100)), reasons


def _get_last_closed_bar(ohlc, interval):
    """
    Drop the current in-progress bar.
    For daily: drop today's bar if market may still be open.
    For weekly: drop if last bar started this ISO week.
    For monthly: drop if last bar started this calendar month.
    """
    if ohlc.empty:
        return ohlc
    today = pd.Timestamp.today().normalize()
    last_idx = ohlc.index[-1]
    if hasattr(last_idx, 'tzinfo') and last_idx.tzinfo:
        last_idx = last_idx.tz_localize(None)

    if interval == "1mo":
        if last_idx.year == today.year and last_idx.month == today.month:
            ohlc = ohlc.iloc[:-1]
    elif interval == "1wk":
        # Only drop if we're mid-week (Mon–Fri market days); Sat/Sun = week closed
        if today.weekday() < 5:  # 0=Mon … 4=Fri
            if last_idx.isocalendar()[1] == today.isocalendar()[1] and last_idx.year == today.year:
                ohlc = ohlc.iloc[:-1]
    else:  # 1d — always drop last bar (could be partial)
        if last_idx.date() == today.date():
            ohlc = ohlc.iloc[:-1]
    return ohlc


# ── Screening pipeline ────────────────────────────────────────────────────────

def _resample_ohlcv(ohlcv, rule):
    agg = {"Open": "first", "High": "max", "Low": "min", "Close": "last"}
    if "Volume" in ohlcv.columns:
        agg["Volume"] = "sum"
    out = ohlcv.resample(rule).agg(agg).dropna(subset=["Close"])
    return out


def _drop_open_bar(df, tf):
    """Keep only completed bars. W-FRI / month-end labels are the period end date."""
    if df.empty:
        return df
    today = pd.Timestamp.today().normalize()
    label = df.index[-1]
    if tf == "weekly":
        if label >= today and today.weekday() < 5:
            return df.iloc[:-1]
    elif tf == "monthly":
        if label >= today:
            return df.iloc[:-1]
    else:
        if label.date() == today.date():
            return df.iloc[:-1]
    return df


def _analyse_frame(df, tf, selected_patterns):
    """Patterns + confidence for one timeframe's closed bars. None when nothing fired."""
    if len(df) < 25:
        return None
    ohlc = df[["Open", "High", "Low", "Close"]]
    fired = dict(detect_patterns(ohlc))
    if tf == "daily":                       # flags / pocket pivots / inside bars are daily setups
        fired.update(detect_continuation(df))
    matched = {p: s for p, s in fired.items() if p in selected_patterns}
    if not matched:
        return None

    vol_ratio = 1.0
    if "Volume" in df.columns and len(df) >= 21:
        avg = float(df["Volume"].iloc[-21:-1].mean())
        if avg > 0:
            vol_ratio = float(df["Volume"].iloc[-1]) / avg

    bull_c = sum(1 for s in matched.values() if s == 1)
    bear_c = sum(1 for s in matched.values() if s == -1)
    bull_score, bull_why = score_setup(matched, 1, df, vol_ratio)
    bear_score, bear_why = score_setup(matched, -1, df, vol_ratio)
    if bull_score > bear_score:
        direction, score, why = 1, bull_score, bull_why
    elif bear_score > bull_score:
        direction, score, why = -1, bear_score, bear_why
    else:
        direction, score, why = 0, 0, []

    close = df["Close"]
    last_close = float(close.iloc[-1])
    prev_close = float(close.iloc[-2])
    sma50 = float(close.rolling(50).mean().iloc[-1]) if len(close) >= 50 else None
    sma200 = float(close.rolling(200).mean().iloc[-1]) if len(close) >= 200 else None
    if direction == -1:
        entry = round(float(df["Low"].iloc[-1]) * 0.998, 2)     # sell below the signal candle's low
    else:
        entry = round(float(df["High"].iloc[-1]) * 1.002, 2)    # buy above the signal candle's high
    levels = calc_atr_levels(ohlc, direction) if direction else {}
    ts = ohlc.index[-1]
    return {
        "price":           round(last_close, 2),
        "entry":           entry,
        "pct_chg":         round((last_close / prev_close - 1) * 100, 2) if prev_close else 0.0,
        "bar_date":        ts.strftime("%d %b %Y"),
        "patterns":        [{"name": p, "signal": s} for p, s in matched.items()],
        "bullish_count":   bull_c,
        "bearish_count":   bear_c,
        "neutral_count":   sum(1 for s in matched.values() if s == 0),
        "direction":       direction,
        "score":           score,
        "why":             ", ".join(why),
        "vol_ratio":       round(vol_ratio, 2),
        "trend_up":        bool(sma50 and sma200 and last_close > sma50 > sma200),
        "is_continuation": any(p in CONTINUATION_PATTERNS for p in matched),
        "atr":             levels.get("atr"),
        "sl":              levels.get("sl"),
        "t1":              levels.get("t1"),
        "t2":              levels.get("t2"),
        "move_t1":         levels.get("move_t1"),
        "move_t1_pct":     levels.get("move_t1_pct"),
        "rr":              levels.get("rr", "1.5R"),
    }


def run_candle_screen(stock_list, market, selected_patterns, interval=None):
    """One scan covers Daily, Weekly and Monthly (weekly / monthly bars are built from daily data)."""
    from app.services.market_data_cache import ind_cache, us_cache

    yf_symbols = [f"{s['symbol']}.NS" if market == "INDIA" else s["symbol"] for s in stock_list]
    sector_map = {s["symbol"]: s.get("sector", "Unknown") for s in stock_list}

    with _lock:
        _progress.update({"stage": "fetching_prices", "msg": "Fetching price data from cache…", "pct": 5})

    cache = ind_cache if market == "INDIA" else us_cache

    def _cb(i, total_syms, sym):
        if total_syms:
            with _lock:
                _progress.update({
                    "pct": int(5 + (i / total_syms) * 60),
                    "msg": f"Fetching data… ({i}/{total_syms})",
                })

    price_data, fetch_report = cache.get_price_history_bulk(
        yf_symbols, interval="1d", lookback_days=1500, progress_callback=_cb)

    empty = dict(daily=[], weekly=[], monthly=[], found=0, scanned=0, fetched=0, hits=0,
                 asof="—", illiquid=0)
    if not price_data:
        return empty

    total       = len(stock_list)
    min_avg_vol = MIN_AVG_VOL.get(market, 100_000)
    daily, weekly, monthly = [], [], []
    scanned = illiquid = 0
    asof = "—"

    with _lock:
        _progress.update({"stage": "screening", "msg": "Scanning patterns…"})

    for idx, item in enumerate(stock_list):
        sym    = item["symbol"]
        yf_sym = f"{sym}.NS" if market == "INDIA" else sym
        with _lock:
            _progress.update({"processed": idx + 1, "pct": int(65 + (idx + 1) / total * 30),
                              "msg": f"Scanning {sym}…"})
        try:
            raw = price_data.get(yf_sym)
            if raw is None or raw.empty:
                continue
            cols = [c for c in ["Open", "High", "Low", "Close", "Volume"] if c in raw.columns]
            d = raw[cols].dropna(subset=["Close"]).copy()
            if getattr(d.index, "tz", None) is not None:
                d.index = d.index.tz_localize(None)
            if len(d) < 60:
                continue
            if "Volume" in d.columns and float(d["Volume"].tail(20).mean()) < min_avg_vol:
                illiquid += 1
                continue
            scanned += 1

            frames = {
                "daily":   _drop_open_bar(d, "daily"),
                "weekly":  _drop_open_bar(_resample_ohlcv(d, "W-FRI"), "weekly"),
                "monthly": _drop_open_bar(_resample_ohlcv(d, "ME" if _pd_has_me() else "M"), "monthly"),
            }
            if asof == "—" and not frames["daily"].empty:
                asof = frames["daily"].index[-1].strftime("%d-%b-%Y")
            for tf, bucket in (("daily", daily), ("weekly", weekly), ("monthly", monthly)):
                rec = _analyse_frame(frames[tf], tf, selected_patterns)
                if rec:
                    rec.update({"symbol": sym, "sector": sector_map.get(sym, "Unknown"), "tf": tf})
                    bucket.append(rec)
        except Exception as e:
            print(f"  skip {sym}: {e}")

    # higher-timeframe agreement: same direction on a longer timeframe adds confidence
    wk = {r["symbol"]: r for r in weekly}
    mo = {r["symbol"]: r for r in monthly}
    for r in daily:
        if r["direction"] and any(x.get(r["symbol"], {}).get("direction") == r["direction"] for x in (wk, mo)):
            r["score"] = min(100, r["score"] + TF_BONUS)
            r["why"] = (r["why"] + ", " if r["why"] else "") + "weekly/monthly agrees"
    for r in weekly:
        if r["direction"] and mo.get(r["symbol"], {}).get("direction") == r["direction"]:
            r["score"] = min(100, r["score"] + TF_BONUS)
            r["why"] = (r["why"] + ", " if r["why"] else "") + "monthly agrees"

    out = {}
    for tf, rows in (("daily", daily), ("weekly", weekly), ("monthly", monthly)):
        rows.sort(key=lambda r: (-r["score"], -(r["vol_ratio"] or 0)))
        ranked = 0
        for r in rows:
            ok = r["direction"] != 0 and r["score"] >= CONF_MIN[tf] and ranked < CONF_MAX[tf]
            r["confident"] = bool(ok)
            ranked += 1 if ok else 0
        out[tf] = rows
    for i, r in enumerate(out["daily"]):
        r["rank"] = i + 1
    # weekly / monthly tables list confident setups only
    for tf in ("weekly", "monthly"):
        out[tf] = [r for r in out[tf] if r["confident"]]
        for i, r in enumerate(out[tf]):
            r["rank"] = i + 1

    return dict(daily=out["daily"], weekly=out["weekly"], monthly=out["monthly"],
                found=len(daily), scanned=scanned,
                fetched=fetch_report.get("fetched", 0), hits=fetch_report.get("hits", 0),
                asof=asof, illiquid=illiquid)


def _pd_has_me():
    try:
        pd.tseries.frequencies.to_offset("ME")
        return True
    except Exception:
        return False


# ── Background runner ─────────────────────────────────────────────────────────

def _save_history(market, meta_entry):
    meta_file = META_US if market == "US" else META_INDIA
    history = []
    if os.path.exists(meta_file):
        try:
            with open(meta_file) as f:
                history = json.load(f)
        except Exception:
            history = []
    history.insert(0, meta_entry)
    history = history[:HISTORY_LIMIT]
    with open(meta_file, "w") as f:
        json.dump(history, f)


def _load_history(market):
    meta_file = META_US if market == "US" else META_INDIA
    if not os.path.exists(meta_file):
        return []
    try:
        with open(meta_file) as f:
            return json.load(f)
    except Exception:
        return []


def _run_scan(stock_list, market, selected_patterns, source_label, interval):
    results_file = RESULTS_US if market == "US" else RESULTS_INDIA
    try:
        with _lock:
            _progress.update({"running": True, "pct": 5, "msg": "Starting…",
                               "processed": 0, "total": len(stock_list), "stage": "loading_symbols"})

        res = run_candle_screen(stock_list, market, selected_patterns, interval)
        results, weekly, monthly = res["daily"], res["weekly"], res["monthly"]
        scanned, yf_fetches, cache_hits = res["scanned"], res["fetched"], res["hits"]
        price_data_asof, illiquid_count = res["asof"], res["illiquid"]
        confident = sum(1 for r in results if r.get("confident"))
        passed = confident

        last_time = datetime.now().strftime("%d-%b-%Y %H:%M:%S")
        tf_label  = "Daily + Weekly + Monthly"

        payload = {
            "stocks":           results,            # every daily match; "confident" marks the shortlist
            "weekly":           weekly,             # confident setups only
            "monthly":          monthly,            # confident setups only
            "time":             last_time,
            "market":           market,
            "source_name":      source_label,
            "patterns":         selected_patterns,
            "timeframe":        "daily",
            "timeframe_label":  tf_label,
            "scanned_count":    scanned,
            "found_count":      len(results),
            "passed_count":     passed,
            "confident_count":  confident,
            "illiquid_count":   illiquid_count,
            "yf_fetches":       yf_fetches,
            "cache_hits":       cache_hits,
            "price_data_asof":  price_data_asof,
        }
        with open(results_file, "w") as f:
            json.dump(payload, f)

        # Save a timestamped snapshot so history entries can be restored
        snap_dir  = _snap_dir(market)
        snap_name = f"snapshot_{market.lower()}_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}.json"
        snap_path = os.path.join(snap_dir, snap_name)
        with open(snap_path, "w") as f:
            json.dump(payload, f)

        _save_history(market, {
            "time":            last_time,
            "source_name":     source_label,
            "timeframe_label": tf_label,
            "scanned_count":   scanned,
            "passed_count":    passed,
            "found_count":     len(results),
            "price_data_asof": price_data_asof,
            "pattern_count":   len(selected_patterns),
            "snapshot_file":   snap_name,
        })

        # Prune snapshots older than HISTORY_LIMIT — only within this market's dir
        history = _load_history(market)
        keep = {h["snapshot_file"] for h in history if h.get("snapshot_file")}
        for fn in os.listdir(snap_dir):
            if fn not in keep:
                try: os.remove(os.path.join(snap_dir, fn))
                except OSError: pass
    except Exception as e:
        with _lock:
            _progress["msg"] = f"Error: {e}"
        import traceback; traceback.print_exc()
    finally:
        with _lock:
            _progress.update({"running": False, "pct": 100, "stage": "done"})


# ── Helpers ───────────────────────────────────────────────────────────────────

def _source_options(market):
    opts = []
    for key, info in SCREENER_SOURCES.items():
        path = info[1] if market == "INDIA" else info[2]
        if path is None or os.path.exists(path):
            count = 0
            if path and os.path.exists(path):
                try:
                    with open(path) as f:
                        d = json.load(f)
                    lst = d.get("stocks", d) if isinstance(d, dict) else d
                    count = len(lst) if isinstance(lst, list) else 0
                except Exception:
                    pass
            opts.append({"key": key, "label": info[0], "count": count})
    return opts


# ── RS vs Benchmark ──────────────────────────────────────────────────────────

_RS_BENCH   = {"INDIA": "^CRSLDX", "US": "^GSPC"}
_RS_LOOKBACK = 63  # ~3 months

def _compute_rs(symbols, market):
    """symbols: plain list of tickers (no .NS). Returns {symbol: rs_value}."""
    bench = _RS_BENCH.get(market, "^GSPC")
    yf_syms = [f"{s}.NS" for s in symbols] if market == "INDIA" else list(symbols)
    try:
        all_dl = yf_syms + [bench]
        # Shared price cache first (the scan just refreshed these); yfinance only if it has nothing
        from app.services.market_data_cache import cached_history
        cached = cached_history(all_dl, "INDIA" if market == "INDIA" else "US", lookback_days=140)
        closes = pd.DataFrame({s: d["Close"] for s, d in cached.items() if "Close" in d.columns})
        if closes.empty or bench not in closes.columns:
            data = yf.download(all_dl, period="6mo", interval="1d",
                               auto_adjust=True, progress=False, threads=True)
            if data.empty:
                return {}
            closes = data["Close"] if isinstance(data.columns, pd.MultiIndex) else data
        closes = closes.dropna(how="all")
        if len(closes) < 20 or bench not in closes.columns:
            return {}
        lb = min(_RS_LOOKBACK, len(closes) - 1)
        bench_start = closes[bench].iloc[-lb]
        bench_end   = closes[bench].iloc[-1]
        if not bench_start or bench_start == 0:
            return {}
        bench_ret = (bench_end / bench_start) - 1
        rs_map = {}
        for sym, yf_sym in zip(symbols, yf_syms):
            if yf_sym not in closes.columns:
                continue
            col = closes[yf_sym].dropna()
            if len(col) < lb:
                continue
            stock_ret = (col.iloc[-1] / col.iloc[-lb]) - 1
            rs = round((1 + stock_ret) / (1 + bench_ret) * 100, 1) if bench_ret != 0 else 100.0
            rs_map[sym] = rs
        return rs_map
    except Exception:
        return {}


# ── Routes ────────────────────────────────────────────────────────────────────

def _load_results(market):
    results_file = RESULTS_US if market == "US" else RESULTS_INDIA
    if not os.path.exists(results_file):
        return {}
    try:
        with open(results_file) as f:
            return json.load(f)
    except Exception:
        return {}


def _render(market, template):
    cache = _load_results(market)
    stocks         = cache.get("stocks", [])
    weekly_stocks  = cache.get("weekly", [])
    monthly_stocks = cache.get("monthly", [])
    last_time      = cache.get("time")
    source_name    = cache.get("source_name", "—")
    last_patterns  = cache.get("patterns", [])
    last_tf        = cache.get("timeframe", "monthly")
    scanned_count   = cache.get("scanned_count")
    passed_count    = cache.get("passed_count")
    illiquid_count  = cache.get("illiquid_count", 0)
    yf_fetches      = cache.get("yf_fetches", 0)
    cache_hits      = cache.get("cache_hits", 0)
    price_data_asof = cache.get("price_data_asof")
    tf_label       = cache.get("timeframe_label", "Daily + Weekly + Monthly")
    confident_count = sum(1 for s in stocks if s.get("confident"))

    # Sector summary for top-sector cards
    sector_counts = {}
    for s in ([x for x in stocks if x.get("confident")] or stocks):
        sector_counts[s["sector"]] = sector_counts.get(s["sector"], 0) + 1
    top_sectors = [{"name": k, "count": v}
                   for k, v in sorted(sector_counts.items(), key=lambda x: -x[1])[:5]]

    with _lock:
        is_scanning = _progress.get("running", False)

    return render_template(
        template,
        history=_load_history(market),
        stocks=stocks,
        weekly_stocks=weekly_stocks,
        monthly_stocks=monthly_stocks,
        confident_count=confident_count,
        conf_min=CONF_MIN,
        last_time=last_time,
        market=market,
        source_name=source_name,
        source_options=_source_options(market),
        all_patterns=ALL_PATTERNS,
        bullish_patterns=BULLISH_PATTERNS,
        bearish_patterns=BEARISH_PATTERNS,
        last_patterns=last_patterns,
        last_tf=last_tf,
        timeframes=TIMEFRAMES,
        scanned_count=scanned_count,
        passed_count=passed_count,
        illiquid_count=illiquid_count,
        excluded_count=None,
        yf_fetches=yf_fetches,
        cache_hits=cache_hits,
        price_data_asof=price_data_asof,
        tf_label=tf_label,
        top_sectors=top_sectors,
        is_scanning=is_scanning,
        active_file=_pinned_csv(market)[1],
        is_default_source=_pinned_csv(market)[0] is None,
        default_label="Nifty 500 Index (Default)" if market == "INDIA" else "S&P 500 Index (Default)",
        continuation_patterns=list(CONTINUATION_PATTERNS),
        restored=request.args.get("restored") == "1",
        restore_error=request.args.get("restore_error") == "1",
    )


def _run_scheduled(market):
    """Entry point for the auto-run scheduler (no HTTP context needed)."""
    market = "US" if market.upper() == "US" else "INDIA"
    stock_list, source_label = _get_stock_list("default", market, _pinned_csv(market)[0])
    if not stock_list or _progress.get("running"):
        return
    _progress.update({"running": True, "pct": 0, "msg": "Starting…",
                       "processed": 0, "total": len(stock_list), "stage": "loading_symbols"})
    threading.Thread(
        target=_run_scan,
        args=(stock_list, market, ALL_PATTERNS, source_label, "daily"),
        daemon=True,
    ).start()


@candle_bp.route("/candle-screener/progress")
def candle_progress():
    with _lock:
        return jsonify(dict(_progress))


@candle_bp.route("/api/candle-screener/rs", methods=["POST"])
def candle_rs():
    body    = request.get_json(force=True, silent=True) or {}
    symbols = body.get("symbols", [])
    market  = body.get("market", "US").upper()
    if not symbols:
        return jsonify({}), 400
    return jsonify(_compute_rs(symbols, market))


@candle_bp.route("/candle-pattern-guide")
def candle_pattern_guide():
    return render_template("candle_pattern_guide_view.html")


@candle_bp.route("/candle-screener-us", methods=["GET", "POST"])
def candle_us():
    if request.method == "POST":
        resp = _handle_post("US")
        if isinstance(resp, tuple):
            return resp
        return resp
    return _render("US", "candle_screener_us.html")


@candle_bp.route("/candle-screener-india", methods=["GET", "POST"])
def candle_india():
    if request.method == "POST":
        resp = _handle_post("INDIA")
        if isinstance(resp, tuple):
            return resp
        return resp
    return _render("INDIA", "candle_screener_india.html")


@candle_bp.route("/candle-screener/clear-source/<market>", methods=["POST"])
def candle_clear_source(market):
    market = "US" if market.upper() == "US" else "INDIA"
    try:
        if os.path.exists(PIN_JSON[market]):
            os.remove(PIN_JSON[market])
    except OSError:
        pass
    return redirect("/candle-screener-us" if market == "US" else "/candle-screener-india")


@candle_bp.route("/candle-screener/export-csv")
def candle_export_csv():
    from flask import Response
    market = request.args.get("market", "US").upper()
    cache  = _load_results(market)
    stocks = cache.get("stocks", [])
    if not stocks:
        return "No results to export.", 404

    lines = ["Timeframe,Rank,Symbol,Sector,Price,Chg%,Bar Date,Direction,Score,Confident,Why,Patterns,Vol Ratio,Entry,ATR,SL,T1,T2"]
    def _rows(tf, rows):
        for s in rows:
            d = s.get("direction", 0)
            pats = "; ".join(p["name"] for p in s.get("patterns", []))
            lines.append(",".join(str(x) for x in [
                tf, s.get("rank", ""), s.get("symbol", ""), f'"{s.get("sector", "")}"', s.get("price", ""),
                s.get("pct_chg", ""), s.get("bar_date", ""),
                "Bullish" if d == 1 else "Bearish" if d == -1 else "Neutral",
                s.get("score", ""), "Yes" if s.get("confident") else "No", f'"{s.get("why", "")}"', f'"{pats}"',
                s.get("vol_ratio", ""), s.get("entry", ""), s.get("atr", ""), s.get("sl", ""), s.get("t1", ""), s.get("t2", ""),
            ]))
    _rows("Daily", stocks)
    _rows("Weekly", cache.get("weekly", []))
    _rows("Monthly", cache.get("monthly", []))

    tf_label = cache.get("timeframe_label", "").replace(" ", "_")
    ts       = datetime.now().strftime("%Y%m%d_%H%M")
    filename = f"candle_screener_{market.lower()}_{tf_label}_{ts}.csv"

    return Response(
        "\n".join(lines),
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"}
    )


@candle_bp.route("/candle-screener/restore/<market>/<path:snapshot_file>", methods=["POST"])
def candle_restore(market, snapshot_file):
    market = market.upper()
    dest   = "/candle-screener-us" if market == "US" else "/candle-screener-india"
    snap_path = os.path.join(_snap_dir(market), os.path.basename(snapshot_file))
    if not os.path.exists(snap_path):
        return redirect(dest + "?restore_error=1")
    try:
        with open(snap_path) as f:
            payload = json.load(f)
        results_file = RESULTS_US if market == "US" else RESULTS_INDIA
        with open(results_file, "w") as f:
            json.dump(payload, f)
    except Exception:
        return redirect(dest + "?restore_error=1")
    return redirect(dest + "?restored=1")


def _handle_post(market):
    file       = request.files.get("file")
    source_key = request.form.get("source_key", "default")
    selected   = request.form.getlist("patterns") or ALL_PATTERNS
    interval   = request.form.get("timeframe", "monthly")
    if interval not in TIMEFRAMES:
        interval = "monthly"

    csv_path = None
    if file and file.filename:
        fname    = f"{market.lower()}_{uuid.uuid4().hex[:6]}_{file.filename}"
        csv_path = os.path.join(UPLOAD_DIR, fname)
        file.save(csv_path)
        with open(PIN_JSON[market], "w") as f:
            json.dump({"path": csv_path, "name": file.filename}, f)
    elif request.form.get("use_default") != "1":
        csv_path = _pinned_csv(market)[0]

    stock_list, source_label = _get_stock_list(source_key, market, csv_path)
    if not stock_list:
        return jsonify({"status": "error", "msg": "No stocks found in selected source"}), 400

    with _lock:
        if _progress.get("running"):
            return jsonify({"status": "already_running"}), 409
        _progress.update({"running": True, "pct": 0, "msg": "Starting…",
                           "processed": 0, "total": len(stock_list), "stage": "loading_symbols"})

    import threading
    threading.Thread(
        target=_run_scan,
        args=(stock_list, market, selected, source_label, interval),
        daemon=True
    ).start()
    return jsonify({"status": "started", "total": len(stock_list)})


@candle_bp.route("/api/candle-screener/suite-run", methods=["POST"])
def candle_suite_run():
    body     = request.get_json(force=True, silent=True) or {}
    market   = body.get("market", "US").upper()
    interval = body.get("timeframe", "daily")
    if interval not in TIMEFRAMES:
        interval = "daily"

    stock_list, source_label = _get_stock_list("default", market, None)
    if not stock_list:
        return jsonify({"status": "error", "msg": "No stocks found"}), 400

    with _lock:
        if _progress.get("running"):
            return jsonify({"status": "already_running"}), 409
        _progress.update({"running": True, "pct": 0, "msg": "Starting…",
                           "processed": 0, "total": len(stock_list), "stage": "loading_symbols"})

    import threading
    threading.Thread(
        target=_run_scan,
        args=(stock_list, market, ALL_PATTERNS, source_label, interval),
        daemon=True
    ).start()
    return jsonify({"status": "started", "total": len(stock_list)})
