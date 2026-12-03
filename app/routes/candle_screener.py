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
    "Bull Flag", "Inside Bar", "Pocket Pivot",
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


def detect_patterns(df):
    if len(df) < 3:
        return {}

    def _row(i):
        o = float(df["Open"].iloc[i])
        h = float(df["High"].iloc[i])
        l = float(df["Low"].iloc[i])
        c = float(df["Close"].iloc[i])
        body       = abs(c - o)
        full_range = h - l
        upper_wick = h - max(o, c)
        lower_wick = min(o, c) - l
        bull = c > o
        bear = c < o
        mid  = (o + c) / 2
        return o, h, l, c, body, full_range, upper_wick, lower_wick, bull, bear, mid

    o0, h0, l0, c0, b0, r0, uw0, lw0, bull0, bear0, mid0 = _row(-1)
    o1, h1, l1, c1, b1, r1, uw1, lw1, bull1, bear1, mid1 = _row(-2)
    o2, h2, l2, c2, b2, r2, uw2, lw2, bull2, bear2, mid2 = _row(-3)

    patterns = {}

    if r0 > 0 and b0 / r0 < 0.10:
        patterns["Doji"] = 0

    if r0 > 0 and b0 / r0 < 0.30 and uw0 > b0 * 0.5 and lw0 > b0 * 0.5:
        patterns["Spinning Top"] = 0

    if b0 > 0 and lw0 >= 2.0 * b0 and uw0 <= 0.3 * b0:
        patterns["Hammer"] = 1

    if b0 > 0 and uw0 >= 2.0 * b0 and lw0 <= 0.3 * b0 and bull0:
        patterns["Inverted Hammer"] = 1

    if b0 > 0 and uw0 >= 2.0 * b0 and lw0 <= 0.3 * b0 and bear0:
        patterns["Shooting Star"] = -1

    if bull0 and r0 > 0 and b0 / r0 >= 0.92:
        patterns["Marubozu Bullish"] = 1

    if bear0 and r0 > 0 and b0 / r0 >= 0.92:
        patterns["Marubozu Bearish"] = -1

    if bear1 and bull0 and c0 > o1 and o0 < c1:
        patterns["Bullish Engulfing"] = 1

    if bull1 and bear0 and c0 < o1 and o0 > c1:
        patterns["Bearish Engulfing"] = -1

    if bear1 and bull0 and o0 > c1 and c0 < o1 and b0 < b1 * 0.5:
        patterns["Bullish Harami"] = 1

    if bull1 and bear0 and o0 < c1 and c0 > o1 and b0 < b1 * 0.5:
        patterns["Bearish Harami"] = -1

    if bear1 and bull0 and o0 < l1 and c0 > mid1 and c0 < o1:
        patterns["Piercing Line"] = 1

    if bull1 and bear0 and o0 > h1 and c0 < mid1 and c0 > o1:
        patterns["Dark Cloud Cover"] = -1

    small1 = r1 > 0 and b1 / r1 < 0.35
    if bear2 and small1 and bull0 and c0 > mid2:
        patterns["Morning Star"] = 1

    if bull2 and small1 and bear0 and c0 < mid2:
        patterns["Evening Star"] = -1

    if bull2 and bull1 and bull0 and c0 > c1 > c2 and o2 < o1 < o0:
        patterns["Three White Soldiers"] = 1

    if bear2 and bear1 and bear0 and c0 < c1 < c2 and o2 > o1 > o0:
        patterns["Three Black Crows"] = -1

    return patterns


def detect_continuation(df):
    """Trend continuation patterns. df must include Open,High,Low,Close,Volume columns."""
    patterns = {}
    if len(df) < 12:
        return patterns

    c = df["Close"]
    h = df["High"]
    l = df["Low"]
    o = df["Open"]

    # Inside Bar: last bar's range fully inside prior bar
    if float(h.iloc[-1]) < float(h.iloc[-2]) and float(l.iloc[-1]) > float(l.iloc[-2]):
        direction = 1 if float(c.iloc[-1]) >= float(o.iloc[-1]) else -1
        patterns["Inside Bar"] = direction

    # Bull Flag: ≥10% move in bars -11 to -6, then tight ≤8% range in last 5 bars
    if len(c) >= 12:
        base = float(c.iloc[-11]) if float(c.iloc[-11]) > 0 else None
        if base:
            prior_move = (float(c.iloc[-6]) - base) / base * 100
            flag_hi    = float(h.iloc[-5:].max())
            flag_lo    = float(l.iloc[-5:].min())
            flag_range = (flag_hi - flag_lo) / float(c.iloc[-1]) * 100 if float(c.iloc[-1]) > 0 else 999
            if prior_move >= 10 and flag_range <= 8:
                patterns["Bull Flag"] = 1

    # Pocket Pivot: up day whose volume exceeds the highest down-day volume of prior 10 sessions
    if "Volume" in df.columns:
        vol = df["Volume"]
        today_up = float(c.iloc[-1]) > float(o.iloc[-1])
        if today_up and len(df) >= 12:
            down_vols = [float(vol.iloc[i]) for i in range(-11, -1)
                         if float(c.iloc[i]) < float(o.iloc[i])]
            if down_vols and float(vol.iloc[-1]) > max(down_vols):
                patterns["Pocket Pivot"] = 1

    return patterns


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

def run_candle_screen(stock_list, market, selected_patterns, interval):
    from app.services.market_data_cache import ind_cache, us_cache

    yf_symbols = [f"{s['symbol']}.NS" if market == "INDIA" else s["symbol"] for s in stock_list]
    sector_map = {s["symbol"]: s.get("sector", "Unknown") for s in stock_list}

    tf_info     = TIMEFRAMES.get(interval, TIMEFRAMES["monthly"])
    yf_interval = tf_info["interval"]
    lookback    = tf_info["lookback_days"]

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
        yf_symbols, interval=yf_interval, lookback_days=lookback,
        progress_callback=_cb)

    if not price_data:
        return [], 0, 0, 0, 0, "—", 0

    results         = []
    total           = len(stock_list)
    yf_fetches      = fetch_report.get("fetched", 0)
    cache_hits      = fetch_report.get("hits", 0)
    scanned         = 0
    illiquid_count  = 0
    price_data_asof = "—"
    min_avg_vol     = MIN_AVG_VOL.get(market, 100_000)

    with _lock:
        _progress.update({"stage": "screening", "msg": "Scanning patterns…"})

    for idx, item in enumerate(stock_list):
        sym    = item["symbol"]
        yf_sym = f"{sym}.NS" if market == "INDIA" else sym

        with _lock:
            _progress.update({"processed": idx + 1, "pct": int(65 + (idx + 1) / total * 30),
                               "msg": f"Scanning {sym}…"})
        try:
            ohlcv = price_data.get(yf_sym)
            if ohlcv is None or ohlcv.empty:
                continue
            available_cols = [c for c in ["Open", "High", "Low", "Close", "Volume"]
                              if c in ohlcv.columns]
            ohlcv = ohlcv[available_cols].dropna(subset=["Close"])

            ohlcv = _get_last_closed_bar(ohlcv, yf_interval)
            ohlc  = ohlcv[["Open", "High", "Low", "Close"]]
            if len(ohlc) < 3:
                continue

            # Volume liquidity filter — skip stocks with thin trading activity
            if "Volume" in ohlcv.columns:
                avg_vol_20 = float(ohlcv["Volume"].tail(20).mean())
                if avg_vol_20 < min_avg_vol:
                    illiquid_count += 1
                    continue

            scanned += 1
            if price_data_asof == "—" and not ohlc.empty:
                ts = ohlc.index[-1]
                if hasattr(ts, 'tzinfo') and ts.tzinfo:
                    ts = ts.tz_localize(None)
                price_data_asof = ts.strftime("%d-%b-%Y")

            fired   = {**detect_patterns(ohlc), **detect_continuation(ohlcv)}
            matched = {p: s for p, s in fired.items() if p in selected_patterns}

            # Trend context (SMA50 / SMA200)
            close_s  = ohlc["Close"]
            sma50    = float(close_s.rolling(50).mean().iloc[-1])  if len(close_s) >= 50  else None
            sma200   = float(close_s.rolling(200).mean().iloc[-1]) if len(close_s) >= 200 else None
            price_   = float(close_s.iloc[-1])
            trend_up = bool(sma50 and sma200 and price_ > sma50 > sma200)
            is_continuation = any(p in CONTINUATION_PATTERNS for p in matched)
            if not matched:
                continue

            last_close  = float(ohlc["Close"].iloc[-1])
            entry_price = round(float(ohlc["High"].iloc[-1]) * 1.002, 2)
            prev_close  = float(ohlc["Close"].iloc[-2]) if len(ohlc) > 1 else last_close
            pct_chg     = round((last_close / prev_close - 1) * 100, 2) if prev_close else 0.0
            ts          = ohlc.index[-1]
            if hasattr(ts, 'tzinfo') and ts.tzinfo:
                ts = ts.tz_localize(None)
            bar_label   = ts.strftime("%d %b %Y") if hasattr(ts, "strftime") else str(ts)[:10]

            bull_c = sum(1 for s in matched.values() if s == 1)
            bear_c = sum(1 for s in matched.values() if s == -1)
            neut_c = sum(1 for s in matched.values() if s == 0)
            direction = 1 if bull_c >= bear_c else -1

            levels = calc_atr_levels(ohlc, direction)

            results.append({
                "symbol":          sym,
                "sector":          sector_map.get(sym, "Unknown"),
                "price":           round(last_close, 2),
                "entry":           entry_price,
                "pct_chg":         pct_chg,
                "bar_date":        bar_label,
                "patterns":        [{"name": p, "signal": s} for p, s in matched.items()],
                "bullish_count":   bull_c,
                "bearish_count":   bear_c,
                "neutral_count":   neut_c,
                "direction":       direction,
                "trend_up":        trend_up,
                "is_continuation": is_continuation,
                "atr":             levels.get("atr"),
                "sl":              levels.get("sl"),
                "t1":              levels.get("t1"),
                "t2":              levels.get("t2"),
                "move_t1":         levels.get("move_t1"),
                "move_t1_pct":     levels.get("move_t1_pct"),
                "rr":              levels.get("rr", "1.5R"),
            })

        except Exception as e:
            print(f"  skip {sym}: {e}")
            continue

    results.sort(key=lambda x: (-x["bullish_count"], -x["bearish_count"]))
    for i, r in enumerate(results):
        r["rank"] = i + 1

    return results, scanned, len(results), yf_fetches, cache_hits, price_data_asof, illiquid_count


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

        results, scanned, passed, yf_fetches, cache_hits, price_data_asof, illiquid_count = run_candle_screen(
            stock_list, market, selected_patterns, interval)

        last_time = datetime.now().strftime("%d-%b-%Y %H:%M:%S")
        tf_label  = TIMEFRAMES.get(interval, TIMEFRAMES["monthly"])["label"]

        payload = {
            "stocks":           results,
            "time":             last_time,
            "market":           market,
            "source_name":      source_label,
            "patterns":         selected_patterns,
            "timeframe":        interval,
            "timeframe_label":  tf_label,
            "scanned_count":    scanned,
            "passed_count":     passed,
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
        data   = yf.download(all_dl, period="6mo", interval="1d",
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
    tf_label       = cache.get("timeframe_label", "Monthly")

    # Sector summary for top-sector cards
    sector_counts = {}
    for s in stocks:
        sector_counts[s["sector"]] = sector_counts.get(s["sector"], 0) + 1
    top_sectors = [{"name": k, "count": v}
                   for k, v in sorted(sector_counts.items(), key=lambda x: -x[1])[:5]]

    with _lock:
        is_scanning = _progress.get("running", False)

    return render_template(
        template,
        history=_load_history(market),
        stocks=stocks,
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
        excluded_count=(scanned_count - passed_count) if scanned_count and passed_count else None,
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

    lines = ["#,Symbol,Sector,Price,Chg%,Bar Date,Bullish Count,Bearish Count,Neutral Count,Direction,Patterns,ATR,SL,T1,T2,Move to T1,Move to T1%"]
    for s in stocks:
        pats = "; ".join(p["name"] for p in s.get("patterns", []))
        direction = "Bullish" if s.get("direction", 1) == 1 else "Bearish"
        lines.append(",".join(str(x) for x in [
            s.get("rank", ""),
            s.get("symbol", ""),
            s.get("sector", ""),
            s.get("price", ""),
            s.get("pct_chg", ""),
            s.get("bar_date", ""),
            s.get("bullish_count", ""),
            s.get("bearish_count", ""),
            s.get("neutral_count", ""),
            direction,
            f'"{pats}"',
            s.get("atr", ""),
            s.get("sl", ""),
            s.get("t1", ""),
            s.get("t2", ""),
            s.get("move_t1", ""),
            s.get("move_t1_pct", ""),
        ]))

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
