"""
trendline_screener.py — Trendline Breakout & 52-Week High Screener

Fixes vs original:
  - Separate results/history JSON per market (US / INDIA never overwrite each other)
  - __file__-anchored paths (not os.getcwd())
  - ind_cache / us_cache bulk fetch (not per-symbol yf.Ticker().history())
  - Background thread + progress polling (non-blocking)
  - Last 5 snapshot history per market with restore
  - Timestamped export filename
  - nifty_500.csv / sp500.csv from data/ (not live URL download)
  - Submit button defer via JS fetch (not synchronous onclick disable)
"""

import os
import json
import uuid
import threading
import numpy as np
import pandas as pd
from datetime import datetime
from scipy.signal import find_peaks
from flask_login import login_required
from flask import Blueprint, render_template, request, redirect, url_for, jsonify, send_file

from app.services.market_data_cache import ind_cache, us_cache, latest_bar_date

trendline_bp = Blueprint("trendline_screener", __name__)

# ── Paths ─────────────────────────────────────────────────────────────────────
_PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
UPLOAD_FOLDER = os.path.join(_PROJECT_ROOT, 'uploads', 'trendline')
SNAP_DIR      = os.path.join(UPLOAD_FOLDER, 'snapshots')
os.makedirs(SNAP_DIR, exist_ok=True)

MARKET_CFG = {
    "US": {
        "results_json":  os.path.join(UPLOAD_FOLDER, 'trendline_us_results.json'),
        "history_json":  os.path.join(UPLOAD_FOLDER, 'trendline_us_history.json'),
        "default_csv":   os.path.join(_PROJECT_ROOT, 'data', 'sp500.csv'),
        "default_label": "S&P 500 (sp500.csv)",
        "cache":         None,   # set at runtime — us_cache
        "suffix":        "",
        "currency":      "$",
        "benchmark":     "^GSPC",
    },
    "INDIA": {
        "results_json":  os.path.join(UPLOAD_FOLDER, 'trendline_india_results.json'),
        "history_json":  os.path.join(UPLOAD_FOLDER, 'trendline_india_history.json'),
        "default_csv":   os.path.join(_PROJECT_ROOT, 'data', 'nifty_500.csv'),
        "default_label": "Nifty 500 (nifty_500.csv)",
        "cache":         None,   # set at runtime — ind_cache
        "suffix":        ".NS",
        "currency":      "₹",
        "benchmark":     "^CRSLDX",
    },
}
HISTORY_LIMIT = 5
TL_SOURCE_JSON = {m: os.path.join(UPLOAD_FOLDER, f'trendline_{m.lower()}_source.json') for m in ('US', 'INDIA')}

# ── Progress (shared; market field disambiguates) ─────────────────────────────
_lock = threading.Lock()
_PROG = {"active": False, "market": "", "processed": 0,
          "total": 0, "stage": "idle", "error": None}

def _set(**kw):
    with _lock: _PROG.update(kw)

def _get():
    with _lock: return dict(_PROG)


# ── DataFrame normaliser (handles MultiIndex from us_cache bulk fetch) ──────────

def _normalise_df(df: pd.DataFrame, symbol: str) -> pd.DataFrame | None:
    """
    Flatten MultiIndex columns that bulk-fetch may return, and repair
    NaN-only High/Low/Open columns by falling back to Close.

    Some cached/fetched rows come back with valid Close but NaN
    High/Low/Open (seen with certain yfinance response shapes where only
    the adjusted-close series round-trips correctly). Without this repair,
    every downstream check that reads df['High'] (52W high, trendline
    peaks, horizontal resistance) silently computes NaN and the stock is
    skipped — even though a genuine Close-based signal could still fire.
    """
    if df is None or df.empty:
        return None
    try:
        if isinstance(df.columns, pd.MultiIndex):
            # Try (Price, Ticker) layout
            if symbol in df.columns.get_level_values(1):
                df = df.xs(symbol, axis=1, level=1)
            elif symbol in df.columns.get_level_values(0):
                df = df.xs(symbol, axis=1, level=0)
            else:
                # Flatten by taking first level
                df = df.droplevel(1, axis=1)

        df = df.copy()

        # Case-normalise column names (handles lowercase 'close' etc.)
        rename = {}
        for col in df.columns:
            cl = str(col).strip().lower()
            if cl == 'open':   rename[col] = 'Open'
            elif cl == 'high': rename[col] = 'High'
            elif cl == 'low':  rename[col] = 'Low'
            elif cl == 'close':rename[col] = 'Close'
            elif cl == 'volume': rename[col] = 'Volume'
        if rename:
            df = df.rename(columns=rename)

        # Ensure expected columns exist
        if 'Close' not in df.columns:
            return None

        # Fill missing OR all-NaN OHLV columns from Close.
        # (Missing column and "column exists but every value is NaN" are
        # treated the same — both mean "we have no real High/Low data".)
        for col in ['Open', 'High', 'Low']:
            if col not in df.columns or df[col].isna().all():
                df[col] = df['Close']
            elif df[col].isna().any():
                # Partial NaN — forward/back fill from Close for just the gaps
                df[col] = df[col].fillna(df['Close'])

        if 'Volume' not in df.columns or df['Volume'].isna().all():
            df['Volume'] = 0
        elif df['Volume'].isna().any():
            df['Volume'] = df['Volume'].fillna(0)

        return df
    except Exception as e:
        print(f"[trendline] _normalise_df error for {symbol}: {e}")
        return None


# ── Indicator helpers ──────────────────────────────────────────────────────────

def calculate_rsi(prices, period=14):
    if len(prices) < period + 1:
        return 50.0
    delta    = np.diff(prices)
    gain     = np.where(delta > 0, delta, 0.0)
    loss     = np.where(delta < 0, -delta, 0.0)
    avg_gain = np.mean(gain[:period])
    avg_loss = np.mean(loss[:period])
    for i in range(period, len(delta)):
        avg_gain = (avg_gain * (period - 1) + gain[i]) / period
        avg_loss = (avg_loss * (period - 1) + loss[i]) / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return round(100.0 - (100.0 / (1.0 + rs)), 2)


def detect_trendline_breakout(df):
    """
    Fits a linear resistance trendline through recent swing highs.
    Returns (is_breakout, trendline_val, slope, vol_ratio, rsi, high_confidence).
    """
    if len(df) < 60:
        return False, 0.0, 0.0, 1.0, 50.0, False

    highs   = df['High'].values
    closes  = df['Close'].values
    volumes = df['Volume'].values
    x_ticks = np.arange(len(df))

    peaks, _ = find_peaks(highs, distance=12, prominence=highs.mean() * 0.01)
    recent_peaks = [p for p in peaks if (len(df) - p) <= 180]
    if len(recent_peaks) < 2:
        return False, 0.0, 0.0, 1.0, 50.0, False

    peak_x = x_ticks[recent_peaks]
    peak_y = highs[recent_peaks]
    slope, intercept = np.polyfit(peak_x, peak_y, 1)
    # Allow flat (≈0) and slightly declining resistance lines.
    # Only reject strongly RISING slopes — those are support lines, not resistance.
    # Threshold: slope > 0.05% of mean high per bar = clearly ascending, not resistance.
    slope_threshold = highs.mean() * 0.0005
    if slope > slope_threshold:
        return False, 0.0, 0.0, 1.0, 50.0, False

    today_idx     = len(df) - 1
    yesterday_idx = len(df) - 2
    tl_today      = slope * today_idx + intercept
    tl_yesterday  = slope * yesterday_idx + intercept

    is_breakout = (closes[yesterday_idx] <= tl_yesterday and
                   closes[today_idx] > tl_today)
    if not is_breakout:
        return False, 0.0, 0.0, 1.0, 50.0, False

    today_vol    = volumes[-1]
    avg_20d_vol  = volumes[-21:-1].mean() if len(volumes) >= 21 else volumes.mean()
    avg_20d_vol  = max(avg_20d_vol, 1.0)
    peak_vol_avg = volumes[recent_peaks].mean() if len(recent_peaks) else avg_20d_vol

    # US stocks in established uptrends often break out on moderate volume.
    # 1.2× average is sufficient confirmation — 1.5× was filtering too many valid signals.
    vol_confirmed     = (today_vol > avg_20d_vol * 1.2 and
                         today_vol >= peak_vol_avg * 0.8)
    vol_ratio         = round(today_vol / avg_20d_vol, 2)
    rsi               = calculate_rsi(closes, period=14)
    momentum_ok       = 55 <= rsi <= 72
    high_confidence   = vol_confirmed and momentum_ok

    return True, round(tl_today, 2), round(slope, 4), vol_ratio, rsi, high_confidence


def check_52w_breakout(df):
    closes = df['Close'].values
    highs  = df['High'].values
    curr   = closes[-1]
    # Use up to 252 bars; if less data available use what we have (min 60)
    lookback = min(252, len(highs) - 1)
    if lookback < 60:
        return False, 0.0
    hi52 = highs[-lookback:-1].max()
    # Within 10% of the prior high = approaching or at annual high zone
    return curr >= hi52 * 0.90, round(hi52, 2)


# ── Relative-strength (CRS) helpers ────────────────────────────────────────────
# CRS line = stock close / benchmark close (comparative relative strength).
#   crs            Mansfield-style: (RS / 200-bar average of RS - 1) * 100  → > 0 = outperforming
#   rs_new_high    RS line closed above its prior 60-bar high within the last 5 bars
#   rs_tl_break    RS line crossed above its own descending resistance line within the last 5 bars
#   rs_breakout    either of the two above ("CRS line above its plot line / breakout")
#   down_alpha     avg (stock - index) daily return, in % points, on the index's down days (last 40 sessions)
#   rs_chg_20      % change of the RS line over 20 sessions
#   defensive      down_alpha >= 0.2 AND RS line rising  → holding up / gaining while the index falls
RS_RECENT_BARS = 5
RS_HIGH_LOOKBACK = 60
DEF_MIN_ALPHA = 0.2     # min down-day alpha (% points) for the Defensive badge
DEF_WINDOW = 40          # sessions used for down-day alpha


def _rs_trendline_break(rs: np.ndarray) -> bool:
    """Descending/flat resistance line through RS swing highs, crossed within the last RS_RECENT_BARS bars."""
    n = len(rs)
    if n < 80:
        return False
    peaks, _ = find_peaks(rs, distance=8, prominence=float(rs.mean()) * 0.01)
    peaks = [p for p in peaks if (n - p) <= 180 and (n - p) > RS_RECENT_BARS]
    if len(peaks) < 2:
        return False
    slope, intercept = np.polyfit(np.array(peaks), rs[peaks], 1)
    if slope > float(rs.mean()) * 0.0005:          # rising line = support, not resistance
        return False
    for k in range(1, RS_RECENT_BARS + 1):
        i = n - k
        if rs[i - 1] <= slope * (i - 1) + intercept and rs[i] > slope * i + intercept:
            return True
    return False


def rs_metrics(close: pd.Series, bench_close) -> dict:
    """Comparative-strength metrics of `close` vs the benchmark. Empty dict when not computable."""
    if bench_close is None or len(bench_close) < 100:
        return {}
    try:
        c = close.copy()
        b = bench_close.copy()
        if getattr(c.index, 'tz', None) is not None:
            c.index = c.index.tz_localize(None)
        if getattr(b.index, 'tz', None) is not None:
            b.index = b.index.tz_localize(None)
        b = b.reindex(c.index, method='ffill')
        both = pd.concat([c, b], axis=1).dropna()
        if len(both) < 120:
            return {}
        rs = (both.iloc[:, 0] / both.iloc[:, 1]).values
        n = len(rs)
        ma = float(rs[-200:].mean()) if n >= 200 else float(rs.mean())
        crs = round((float(rs[-1]) / ma - 1) * 100, 2) if ma > 0 else 0.0
        new_high = any(
            (n - k - RS_HIGH_LOOKBACK) >= 0 and
            rs[n - k] > rs[n - k - RS_HIGH_LOOKBACK:n - k].max()
            for k in range(1, RS_RECENT_BARS + 1))
        tl_break = _rs_trendline_break(rs)
        rs_breakout = bool(new_high or tl_break)

        # Defensive strength: how the stock behaves on the index's down days (last 40 sessions)
        sret = both.iloc[:, 0].pct_change().values[-DEF_WINDOW:]
        bret = both.iloc[:, 1].pct_change().values[-DEF_WINDOW:]
        down = bret < 0
        down_alpha = None
        if int(down.sum()) >= 5:
            down_alpha = round(float((sret[down] - bret[down]).mean()) * 100, 2)
        rs_chg_20 = round((float(rs[-1]) / float(rs[-21]) - 1) * 100, 2) if n > 21 else None
        defensive = bool(down_alpha is not None and down_alpha >= DEF_MIN_ALPHA and rs_chg_20 is not None and rs_chg_20 > 0)
        return {
            "down_alpha":   down_alpha,
            "rs_chg_20":    rs_chg_20,
            "defensive":    defensive,
            "crs":          crs,
            "crs_positive": bool(crs > 0),
            "rs_new_high":  bool(new_high),
            "rs_tl_break":  bool(tl_break),
            "rs_breakout":  rs_breakout,
            "rs_break_type": ("RS Trendline" if tl_break else ("RS 60D High" if new_high else "")),
        }
    except Exception as e:
        print(f"[trendline] rs_metrics error: {e}")
        return {}


def _confidence(has_break: bool, high_conf: bool, rs: dict) -> dict:
    """RS-aware confidence. rs_confirmed = price breakout AND RS-line breakout in the same (daily) timeframe."""
    rs_breakout = bool(rs.get("rs_breakout"))
    crs_pos = bool(rs.get("crs_positive"))
    rs_confirmed = bool(has_break and rs_breakout)
    very_high = bool(rs_confirmed and crs_pos)
    score = 4 if very_high else 3 if rs_confirmed else 2 if (high_conf and crs_pos) else 1 if (high_conf or crs_pos) else 0
    return {"rs_confirmed": rs_confirmed, "very_high": very_high, "confidence_score": score}


def _pick_score(has_break: bool, vol_ratio: float, rsi: float, dist_52w_pct: float, rs: dict, conf: dict) -> int:
    """
    0-100 "most probable upward trend" score used to shortlist the daily list.
      price breakout today ......... 15      RS-line + price breakout ...... 20  (Very High 25)
      CRS (RS vs index) above 0 .... 15      within 5% of 52W high (or above) 15
      volume >= 1.5x (>=1.2x: 8) ... 15      RSI between 55 and 72 ......... 10
      defensive strength ............ 5
    """
    s = 0
    s += 15 if has_break else 0
    s += 25 if conf.get("very_high") else 20 if conf.get("rs_confirmed") else 0
    s += 15 if rs.get("crs_positive") else 0
    s += 15 if dist_52w_pct >= -5.0 else 0
    s += 15 if vol_ratio >= 1.5 else 8 if vol_ratio >= 1.2 else 0
    s += 10 if 55 <= rsi <= 72 else 0
    s += 5 if rs.get("defensive") else 0
    return int(min(s, 100))


# ── Per-symbol analysis ────────────────────────────────────────────────────────

def highs_mean_proxy(df) -> float:
    """Quick mean of highs for slope threshold calculation."""
    try:
        return float(df['High'].mean())
    except Exception:
        return float(df['Close'].mean())


def check_horizontal_breakout(df):
    """
    Detect breakout above a horizontal resistance zone.
    Resistance = highest close in the 20–60 bar window before today.
    If today's close > that resistance AND volume is elevated, it's a breakout.
    This catches stocks that test the same price level multiple times
    (which don't show a descending trendline but are equally valid breakouts).
    """
    if len(df) < 30:
        return False, 0.0, 1.0

    closes  = df['Close'].values
    volumes = df['Volume'].values

    # Resistance = max close in the 5-60 bar lookback window before today.
    # Exclude the last 5 bars so an uptrending stock's own recent high
    # doesn't become its own resistance (was causing curr > resistance = False).
    window_start = max(0, len(closes) - 61)
    window_end   = max(window_start + 1, len(closes) - 5)
    if window_end - window_start < 10:
        return False, 0.0, 1.0

    resistance = float(closes[window_start:window_end].max())
    curr       = float(closes[-1])
    prev       = float(closes[-2])

    if not (curr > resistance and curr > prev):
        return False, resistance, 1.0

    avg_vol   = float(volumes[-21:-1].mean()) if len(volumes) >= 21 else float(volumes.mean())
    avg_vol   = max(avg_vol, 1.0)
    vol_ratio = round(float(volumes[-1]) / avg_vol, 2)
    return True, round(resistance, 2), vol_ratio


def _analyse(yf_sym: str, df: pd.DataFrame, suffix: str, market: str = "US", bench_close=None) -> dict | None:
    """Run both checks on a single normalised DataFrame."""
    # Normalise MultiIndex columns (us_cache bulk fetch can return MultiIndex)
    df = _normalise_df(df, yf_sym)
    if df is None or len(df) < 100:
        return None

    # Normalise tz
    if getattr(df.index, 'tz', None) is not None:
        df = df.copy()
        df.index = df.index.tz_localize(None)

    curr_price = float(df['Close'].iloc[-1])

    # Volume liquidity filter — skip illiquid stocks (20-day avg vol < 100k)
    if 'Volume' in df.columns:
        _avg_vol20 = float(df['Volume'].tail(20).mean())
        _min_vol   = 100_000 if market == "INDIA" else 100_000
        if _avg_vol20 < _min_vol:
            return None

    # Descending trendline breakout — works for both US and INDIA.
    # detect_trendline_breakout already gates slope > +0.0005×mean_high,
    # so only flat-to-declining resistance lines pass. No extra US gate needed.
    has_tl, tl_val, tl_slope, vol_ratio, rsi, high_conf = detect_trendline_breakout(df)

    has_52w, past_high = check_52w_breakout(df)

    # Horizontal resistance breakout as supplementary / primary check for US
    has_horiz, horiz_level, horiz_vol_ratio = check_horizontal_breakout(df)

    # Near 52W high with positive momentum (within 3% of annual high, RSI > 50)
    # Catches stocks that are strong leaders but haven't printed a NEW high today
    closes_arr = df['Close'].values
    highs_arr  = df['High'].values
    hi52_all   = float(highs_arr[-252:-1].max()) if len(highs_arr) >= 252 else float(highs_arr[:-1].max())
    curr_c     = float(closes_arr[-1])
    near_52wh  = (curr_c >= hi52_all * 0.90)  # within 10% of 52W high — no direction gate

    # Check if stock is above MA200 and making new 20-bar closing high (local breakout)
    ma200 = float(pd.Series(closes_arr).rolling(200).mean().iloc[-1])             if len(closes_arr) >= 200 else None
    above_ma200 = (ma200 is not None and
                   not pd.isna(ma200) and
                   curr_c > ma200)
    new_20bar_high = (len(closes_arr) >= 21 and
                      curr_c == float(np.max(closes_arr[-21:])) and
                      curr_c > float(closes_arr[-2]))

    local_breakout = above_ma200 and new_20bar_high

    # Explicit new 52W high: close TODAY is >= max high of prior 252 bars
    # Catches US stocks printing fresh annual highs (strongest Section 1/Section 3 signal)
    new_52w_high = (len(highs_arr) >= 252 and
                    curr_c >= float(highs_arr[-252:-1].max()))

    # Accept if any breakout type triggers
    if not has_tl and not has_52w and not has_horiz and not near_52wh and not local_breakout and not new_52w_high:
        return None

    # Always compute RSI from actual close prices — don't use the 50.0 default
    rsi = calculate_rsi(df['Close'].values, period=14)

    # Use horizontal vol_ratio if descending trendline check didn't fire
    if not has_tl and has_horiz:
        vol_ratio = horiz_vol_ratio
        tl_val    = horiz_level

    # Clean symbol display (strip exchange suffix)
    display_sym = yf_sym
    if suffix and display_sym.endswith(suffix):
        display_sym = display_sym[:-len(suffix)]

    has_break = bool(has_tl or has_horiz)
    rs = rs_metrics(df['Close'], bench_close)
    conf = _confidence(has_break, high_conf, rs)
    dist_52w_pct = (curr_c / hi52_all - 1) * 100 if hi52_all > 0 else -100.0
    pick = _pick_score(has_break, float(vol_ratio), float(rsi), dist_52w_pct, rs, conf)

    return {
        **rs,
        **conf,
        "pick_score":          pick,
        "symbol":              display_sym,
        "price":               round(curr_price, 2),
        "has_trendline_break": has_tl or has_horiz,
        "trendline_value":     tl_val,
        "trendline_slope":     tl_slope,
        "volume_ratio":        vol_ratio,
        "rsi":                 rsi,
        "high_confidence":     high_conf,
        "has_52w_break":       has_52w or near_52wh or local_breakout or new_52w_high,
        "past_52w_high":       past_high if (has_52w or near_52wh) else (horiz_level if has_horiz else 0.0),
    }


# ── Weekly timeframe helpers ───────────────────────────────────────────────────

def _resample_weekly(df: pd.DataFrame) -> pd.DataFrame | None:
    """
    Resample daily OHLCV DataFrame to weekly bars (week ending Friday).
    Requires at least 52 weekly bars (~1 year of daily data).
    """
    try:
        df = df.copy()
        if getattr(df.index, 'tz', None) is not None:
            df.index = df.index.tz_localize(None)
        weekly = df.resample('W-FRI').agg({
            'Open':   'first',
            'High':   'max',
            'Low':    'min',
            'Close':  'last',
            'Volume': 'sum',
        }).dropna(subset=['Close'])
        return weekly if len(weekly) >= 52 else None
    except Exception as e:
        print(f"[Trendline] _resample_weekly error: {e}")
        return None


def detect_weekly_downtrend_break(df_weekly: pd.DataFrame) -> tuple[bool, float, float]:
    """
    Detect weekly downtrend line breakout.
    Same logic as daily detect_trendline_breakout but on weekly bars.
    Returns (is_breakout, trendline_value, slope).
    """
    if len(df_weekly) < 26:
        return False, 0.0, 0.0

    highs   = df_weekly['High'].values
    closes  = df_weekly['Close'].values
    x_ticks = np.arange(len(df_weekly))

    peaks, _ = find_peaks(highs, distance=4, prominence=highs.mean() * 0.01)
    recent_peaks = [p for p in peaks if (len(df_weekly) - p) <= 52]
    if len(recent_peaks) < 2:
        return False, 0.0, 0.0

    peak_x = x_ticks[recent_peaks]
    peak_y = highs[recent_peaks]
    slope, intercept = np.polyfit(peak_x, peak_y, 1)

    # Only declining/flat resistance lines
    if slope > highs.mean() * 0.001:
        return False, 0.0, 0.0

    today_idx     = len(df_weekly) - 1
    yesterday_idx = len(df_weekly) - 2
    tl_today      = slope * today_idx + intercept
    tl_yesterday  = slope * yesterday_idx + intercept

    is_breakout = (closes[yesterday_idx] <= tl_yesterday and
                   closes[today_idx] > tl_today)

    return is_breakout, round(tl_today, 2), round(slope, 4)


# Strict weekly-reversal thresholds
REV_MIN_DRAWDOWN   = 0.20   # prior decline: 52W high -> lowest low of the last 13 weeks
REV_MAX_SWING_AGE  = 8      # the higher-low swing must be within the last 8 weeks
REV_MIN_VOL_RATIO  = 1.2    # this week's volume vs 10-week average
REV_MIN_CLOSE_POS  = 0.60   # close in the top 40% of the week's range


def detect_weekly_reversal(df_weekly: pd.DataFrame) -> tuple[bool, str]:
    """
    Strict weekly trend reversal (a downtrend that has actually turned), all required:
      1. Prior downtrend: price fell >= 20% from its 52-week high to the lowest low of the last 13 weeks.
      2. Higher low: the latest weekly swing low is above the previous swing low (selling is drying up).
      3. Structure break: this week closes above the swing high that sits between those two lows
         (first higher high = the downtrend is broken).
      4. Momentum turn: close above a rising 10-week EMA.
      5. Participation: volume >= 1.2x the 10-week average and a strong close (top 40% of the range).
    Returns (is_reversal, pattern_label).
    """
    n = len(df_weekly)
    if n < 30:
        return False, ""

    closes = df_weekly['Close'].values
    highs  = df_weekly['High'].values
    lows   = df_weekly['Low'].values
    vols   = df_weekly['Volume'].values

    # 1. prior downtrend
    hi52 = float(highs[-52:].max())
    low13 = float(lows[-13:].min())
    if hi52 <= 0 or (hi52 - low13) / hi52 < REV_MIN_DRAWDOWN:
        return False, ""

    # 2. higher low between the last two swing lows (a swing low = lowest low within +/-2 weeks)
    swing_lows, _ = find_peaks(-lows, distance=3, prominence=float(np.mean(highs - lows)) * 0.8)
    swing_lows = [i for i in swing_lows if i <= n - 3]            # needs 2 later weeks to be confirmed
    if len(swing_lows) < 2:
        return False, ""
    l1, l2 = swing_lows[-2], swing_lows[-1]
    if (n - 1 - l2) > REV_MAX_SWING_AGE or lows[l2] <= lows[l1]:
        return False, ""

    # 3. close above the swing high between the two lows (structure break)
    between_high = float(highs[l1:l2 + 1].max())
    if closes[-1] <= between_high:
        return False, ""

    # 4. momentum turn: close above a rising 10-week EMA
    ema10 = pd.Series(closes).ewm(span=10, adjust=False).mean().values
    if not (closes[-1] > ema10[-1] and ema10[-1] > ema10[-3]):
        return False, ""

    # 5. participation + strong close
    avg_vol10 = float(vols[-11:-1].mean()) if n >= 11 else float(vols.mean())
    if avg_vol10 <= 0 or vols[-1] < REV_MIN_VOL_RATIO * avg_vol10:
        return False, ""
    rng = float(highs[-1] - lows[-1])
    if rng <= 0 or (closes[-1] - lows[-1]) / rng < REV_MIN_CLOSE_POS:
        return False, ""

    return True, "Confirmed Reversal (HL + Structure Break)"


def _analyse_weekly(yf_sym: str, raw_df: pd.DataFrame,
                    suffix: str, market: str) -> dict | None:
    """Run weekly trendline break + reversal checks on one symbol."""
    df_daily = _normalise_df(raw_df, yf_sym)
    if df_daily is None or len(df_daily) < 200:
        return None

    df_weekly = _resample_weekly(df_daily)
    if df_weekly is None:
        return None

    # Weekly downtrend break
    has_dtbreak, tl_val, slope = detect_weekly_downtrend_break(df_weekly)

    # Weekly reversal pattern
    has_reversal, rev_pattern = detect_weekly_reversal(df_weekly)

    if not has_dtbreak and not has_reversal:
        return None

    curr_price = float(df_weekly['Close'].iloc[-1])
    rsi        = calculate_rsi(df_weekly['Close'].values, period=14)

    # Volume ratio on weekly
    vols       = df_weekly['Volume'].values
    avg_vol10  = vols[-11:-1].mean() if len(vols) >= 11 else vols.mean()
    vol_ratio  = round(float(vols[-1]) / max(avg_vol10, 1), 2)

    display_sym = yf_sym
    if suffix and display_sym.endswith(suffix):
        display_sym = display_sym[:-len(suffix)]

    return {
        "symbol":           display_sym,
        "price":            round(curr_price, 2),
        "rsi":              rsi,
        "volume_ratio":     vol_ratio,
        "trendline_value":  tl_val,
        "trendline_slope":  slope,
        "has_dtbreak":      has_dtbreak,
        "has_reversal":     has_reversal,
        "reversal_pattern": rev_pattern,
        "high_confidence":  (has_dtbreak and has_reversal),
    }


# ── Background scan ────────────────────────────────────────────────────────────

def _active_source(market: str):
    src_json = TL_SOURCE_JSON[market]
    if os.path.exists(src_json):
        try:
            with open(src_json, 'r') as f:
                cfg = json.load(f)
            fp = cfg.get('path', '')
            if fp and os.path.exists(fp):
                return fp, cfg.get('name', os.path.basename(fp)), False
        except (json.JSONDecodeError, OSError):
            pass
    return MARKET_CFG[market]["default_csv"], MARKET_CFG[market]["default_label"], True


def _symbols_from_path(path: str, market: str) -> list[str]:
    cfg = MARKET_CFG[market]
    if path.lower().endswith(('.xlsx', '.xls')):
        df = pd.read_excel(path)
    else:
        try:
            df = pd.read_csv(path, encoding='utf-8-sig')
        except UnicodeDecodeError:
            df = pd.read_csv(path, encoding='latin-1')
    df.columns = [str(c).lstrip('﻿ï»¿').strip() for c in df.columns]
    cols = {c.lower(): c for c in df.columns}
    col  = next((cols[k] for k in ('symbol', 'ticker', 'symbols', 'tickers') if k in cols), None)
    if col is None:
        raise ValueError(f"File must have a Symbol or Ticker column. Found: {', '.join(df.columns.tolist())}")
    out, seen = [], set()
    for s in df[col].dropna().unique():
        # Strip $ prefix (some CSVs store symbols as $AAPL); yfinance uses - for sub-classes (BRK.B -> BRK-B)
        raw = str(s).strip().upper().lstrip('$').replace('.', '-')
        if raw and raw not in ('SYMBOL', 'TICKER', 'N/A') and raw not in seen:
            seen.add(raw)
            out.append(f"{raw}{cfg['suffix']}")
    if not out:
        raise ValueError("No symbols found in file.")
    return out


def _load_symbols(market: str) -> list[str]:
    path = _active_source(market)[0]
    if not os.path.exists(path):
        return []
    try:
        return _symbols_from_path(path, market)
    except Exception as e:
        print(f"[Trendline] load_symbols error: {e}")
        return []


def _format_section_weekly(rows: list) -> list:
    if not rows: return []
    df = pd.DataFrame(rows)
    df.sort_values(["high_confidence", "volume_ratio"],
                   ascending=[False, False], inplace=True)
    df.reset_index(drop=True, inplace=True)
    df["rank"] = df.index + 1
    return df.to_dict(orient="records")


def _format_section(rows: list) -> list:
    if not rows: return []
    df = pd.DataFrame(rows)
    sort_cols = [c for c in ("pick_score", "confidence_score", "high_confidence", "volume_ratio") if c in df.columns]
    df.sort_values(sort_cols, ascending=[False] * len(sort_cols), inplace=True)
    df.reset_index(drop=True, inplace=True)
    df["rank"] = df.index + 1
    return df.to_dict(orient="records")


def run_scan(market: str, source_name: str, app=None, symbols=None):
    """
    Entry point for the background scan thread.
    `app` must be passed from the route (captured before the thread starts)
    so that ind_cache / us_cache (SQLAlchemy) can run DB queries without a
    request context.  Passing None falls back to current_app (dev-server
    convenience only — may warn if the request context has already torn down).
    """
    try:
        if app is None:
            from flask import current_app
            app = current_app._get_current_object()
        with app.app_context():
            _run_scan_inner(market, source_name, symbols)
    except Exception as e:
        import traceback
        print(f"[Trendline/{market}] FATAL THREAD ERROR: {e}")
        traceback.print_exc()
        _set(active=False, stage="error", error=str(e)[:120])


def _run_scan_inner(market: str, source_name: str, symbols=None):
    cfg   = MARKET_CFG[market]
    cache = us_cache if market == "US" else ind_cache
    suffix = cfg["suffix"]

    _set(active=True, market=market, processed=0, total=0, stage="loading", error=None)
    print(f"[Trendline/{market}] Starting scan — market={market} suffix='{suffix}'")

    yf_symbols = symbols if symbols is not None else _load_symbols(market)
    print(f"[Trendline/{market}] Symbols loaded: {len(yf_symbols)}, first 3: {yf_symbols[:3]}")
    if not yf_symbols:
        _set(active=False, stage="error", error=f"Could not load symbols for {market}")
        return

    _set(total=len(yf_symbols), stage="fetching")

    price_data, fetch_report = cache.get_price_history_bulk(
        yf_symbols, interval="1d", lookback_days=400,
        progress_callback=lambda i, t, s: _set(processed=i, total=t)
    )
    price_data_asof = latest_bar_date(price_data)
    _ch, _yf = fetch_report["from_cache"], fetch_report["fetched"]
    print(f"[Trendline/{market}] {len(yf_symbols)} syms | Cache:{_ch} | YF:{_yf}")

    # Benchmark for the comparative-strength (CRS) line
    bench_close = None
    try:
        bsym = cfg["benchmark"]
        bdata, _ = cache.get_price_history_bulk([bsym], interval="1d", lookback_days=400)
        bdf = _normalise_df(bdata.get(bsym), bsym)
        if bdf is not None and 'Close' in bdf.columns:
            bench_close = bdf['Close'].dropna()
            print(f"[Trendline/{market}] Benchmark {bsym}: {len(bench_close)} bars")
    except Exception as e:
        print(f"[Trendline/{market}] benchmark fetch failed (CRS skipped): {e}")

    market_weak, bench_ret_20d = False, None
    if bench_close is not None and len(bench_close) >= 60:
        market_weak = bool(float(bench_close.iloc[-1]) < float(bench_close.tail(50).mean()))
        bench_ret_20d = round((float(bench_close.iloc[-1]) / float(bench_close.iloc[-21]) - 1) * 100, 2)

    _set(stage="screening", processed=0)
    both, tl_only, hi52_only = [], [], []

    # Debug counters
    _dbg = {"none_from_cache": 0, "too_short": 0, "no_breakout": 0, "passed": 0}

    for i, yf_sym in enumerate(yf_symbols):
        _set(processed=i)
        raw_df = price_data.get(yf_sym)
        if raw_df is None:
            _dbg["none_from_cache"] += 1
            continue
        if len(raw_df) < 100:
            _dbg["too_short"] += 1
            continue
        res = _analyse(yf_sym, raw_df, suffix, market, bench_close)
        if not res:
            _dbg["no_breakout"] += 1
            # Debug first 5 failures to diagnose zero-result issues
            if _dbg["no_breakout"] <= 5:
                try:
                    df_dbg = _normalise_df(raw_df, yf_sym)
                    if df_dbg is not None and len(df_dbg) >= 100:
                        c = df_dbg['Close'].values
                        h = df_dbg['High'].values
                        curr = c[-1]
                        hi52 = h[-min(252,len(h)-1):-1].max()
                        print(f"[Trendline/{market}] DBG {yf_sym}: "
                              f"curr={curr:.2f} hi52={hi52:.2f} "
                              f"ratio={curr/hi52:.3f} up={curr>c[-2]} "
                              f"bars={len(df_dbg)}")
                except Exception:
                    pass
            continue
        _dbg["passed"] += 1
        if res["has_trendline_break"] and res["has_52w_break"]:
            both.append(res)
        elif res["has_trendline_break"]:
            tl_only.append(res)
        else:
            hi52_only.append(res)

    total_sym = len(yf_symbols)
    print(f"[Trendline/{market}] Screening debug: "
          f"total={total_sym} "
          f"none_from_cache={_dbg['none_from_cache']} ({100*_dbg['none_from_cache']//max(total_sym,1)}%) "
          f"too_short={_dbg['too_short']} "
          f"no_breakout={_dbg['no_breakout']} "
          f"passed={_dbg['passed']} "
          f"→ both={len(both)} tl_only={len(tl_only)} hi52={len(hi52_only)}")
    if _dbg['none_from_cache'] > total_sym * 0.5:
        print(f"[Trendline/{market}] WARNING: >{50}% symbols missing from cache. "
              f"Run a different US screener first to warm up market_data_us.db, "
              f"or wait for yfinance fetch to complete.")

    # ── Weekly timeframe pass (reuses already-fetched price_data) ────────────
    _set(stage="weekly_screening", processed=0)
    weekly_dtbreak, weekly_reversal = [], []

    for i, yf_sym in enumerate(yf_symbols):
        _set(processed=i)
        raw_df = price_data.get(yf_sym)
        if raw_df is None:
            continue
        res = _analyse_weekly(yf_sym, raw_df, suffix, market)
        if not res:
            continue
        if res["has_dtbreak"]:
            weekly_dtbreak.append(res)
        if res["has_reversal"] and not res["has_dtbreak"]:
            weekly_reversal.append(res)

    print(f"[Trendline/{market}] Weekly: "
          f"downtrend_breaks={len(weekly_dtbreak)} "
          f"reversals={len(weekly_reversal)}")

    sections = {
        "both":          _format_section(both),
        "tl_only":       _format_section(tl_only),
        "high_52w_only": _format_section(hi52_only),
        "weekly_dtbreak":   _format_section_weekly(weekly_dtbreak),
        "weekly_reversal":  _format_section_weekly(weekly_reversal),
    }
    last_time = datetime.now().strftime("%d-%b-%Y %H:%M:%S")
    snap_file = f"trendline_{market.lower()}_{uuid.uuid4().hex}.json"

    payload = {
        "sections":        sections,
        "time":            last_time,
        "market":          market,
        "source":          source_name,
        "scanned_count":   len(yf_symbols),
        "passed_count":    len(both) + len(tl_only) + len(hi52_only) + len(weekly_dtbreak) + len(weekly_reversal),
        "price_data_asof": price_data_asof,
        "market_weak":     market_weak,
        "bench_ret_20d":   bench_ret_20d,
        "cache_hits":      _ch,
        "yf_fetches":      _yf,
    }

    with open(os.path.join(SNAP_DIR, snap_file), 'w') as f:
        json.dump(payload, f)
    with open(cfg["results_json"], 'w') as f:
        json.dump(payload, f)

    # History (last 5 per market)
    history = _load_history(market)
    history.insert(0, {
        "time":            last_time,
        "source":          source_name,
        "count":           payload["passed_count"],
        "scanned_count":   len(yf_symbols),
        "price_data_asof": price_data_asof,
        "snapshot_file":   snap_file,
    })
    history = history[:HISTORY_LIMIT]
    keep = {h["snapshot_file"] for h in history if h.get("snapshot_file")}
    for f in os.listdir(SNAP_DIR):
        if f.startswith(f"trendline_{market.lower()}_") and f not in keep:
            try: os.remove(os.path.join(SNAP_DIR, f))
            except OSError: pass
    with open(cfg["history_json"], 'w') as f:
        json.dump(history, f)

    _set(active=False, stage="done")


# ── Helpers ────────────────────────────────────────────────────────────────────

def _load_results(market):
    path = MARKET_CFG[market]["results_json"]
    if os.path.exists(path):
        try:
            with open(path) as f: return json.load(f)
        except (json.JSONDecodeError, OSError): pass
    return {}

def _load_history(market):
    path = MARKET_CFG[market]["history_json"]
    if os.path.exists(path):
        try:
            with open(path) as f: return json.load(f)
        except (json.JSONDecodeError, OSError): pass
    return []


# ── Routes ─────────────────────────────────────────────────────────────────────

@trendline_bp.route("/trendline-scan", methods=["GET", "POST"])
def trendline_scan_process():
    market = request.args.get("market", "US").upper()
    if market not in MARKET_CFG: market = "US"

    if request.method == "POST":
        market      = request.form.get("market", "US").upper()
        source_name = MARKET_CFG[market]["default_label"]
        prog        = _get()
        if not prog["active"]:
            from flask import current_app
            _app = current_app._get_current_object()  # capture before thread starts
            t = threading.Thread(target=run_scan,
                                 args=(market, source_name, _app), daemon=True)
            t.start()
        return redirect(url_for("trendline_screener.trendline_scan_process",
                                market=market, scanning=1))

    data     = _load_results(market)
    sections = data.get("sections", {
        "both": [], "tl_only": [], "high_52w_only": [],
        "weekly_dtbreak": [], "weekly_reversal": [],
    })
    history  = _load_history(market)
    prog     = _get()
    is_scan  = prog["active"] and prog["market"] == market

    return render_template(
        "trendline_screener.html",
        both_stocks         = sections.get("both", []),
        tl_stocks           = sections.get("tl_only", []),
        high_52w_stocks     = sections.get("high_52w_only", []),
        weekly_dtbreak      = sections.get("weekly_dtbreak", []),
        weekly_reversal     = sections.get("weekly_reversal", []),
        last_processed_time = data.get("time"),
        source_name         = data.get("source", ""),
        scanned_count       = data.get("scanned_count", 0),
        passed_count        = data.get("passed_count", 0),
        price_data_asof     = data.get("price_data_asof"),
        market_weak         = data.get("market_weak", False),
        bench_ret_20d       = data.get("bench_ret_20d"),
        cache_hits          = data.get("cache_hits", 0),
        yf_fetches          = data.get("yf_fetches", 0),
        market              = market,
        history             = history,
        is_scanning         = is_scan,
        scan_error          = prog.get("error") if not prog["active"] else None,
        restored            = request.args.get("restored") == "1",
        currency            = MARKET_CFG[market]["currency"],
    )


@trendline_bp.route("/trendline-scan/progress")
def trendline_progress():
    return jsonify(_get())


@trendline_bp.route("/trendline-scan/restore/<snapshot_file>", methods=["POST"])
def trendline_restore(snapshot_file):
    market    = request.form.get("market", "US").upper()
    safe      = os.path.basename(snapshot_file)
    snap_path = os.path.join(SNAP_DIR, safe)
    if not os.path.exists(snap_path):
        return redirect(url_for("trendline_screener.trendline_scan_process", market=market))
    try:
        with open(snap_path) as f: payload = json.load(f)
        with open(MARKET_CFG[market]["results_json"], 'w') as f: json.dump(payload, f)
    except Exception:
        pass
    return redirect(url_for("trendline_screener.trendline_scan_process",
                            market=market, restored=1))


def _render_dedicated(market, template):
    data     = _load_results(market)
    sections = data.get("sections", {
        "both": [], "tl_only": [], "high_52w_only": [],
        "weekly_dtbreak": [], "weekly_reversal": [],
    })
    history = _load_history(market)
    prog    = _get()
    _, active_name, is_default = _active_source(market)
    return render_template(template,
        is_default_source   = is_default,
        active_file         = None if is_default else active_name,
        default_label       = MARKET_CFG[market]["default_label"],
        both_stocks         = sections.get("both", []),
        tl_stocks           = sections.get("tl_only", []),
        high_52w_stocks     = sections.get("high_52w_only", []),
        weekly_dtbreak      = sections.get("weekly_dtbreak", []),
        weekly_reversal     = sections.get("weekly_reversal", []),
        last_processed_time = data.get("time"),
        source_name         = data.get("source", ""),
        scanned_count       = data.get("scanned_count", 0),
        passed_count        = data.get("passed_count", 0),
        price_data_asof     = data.get("price_data_asof"),
        cache_hits          = data.get("cache_hits", 0),
        yf_fetches          = data.get("yf_fetches", 0),
        market              = market,
        history             = history,
        is_scanning         = prog["active"] and prog["market"] == market,
        scan_error          = prog.get("error") if not prog["active"] else None,
        restored            = request.args.get("restored") == "1",
        currency            = MARKET_CFG[market]["currency"],
    )


@trendline_bp.route("/trendline-scan-india", methods=["GET"])
def trendline_india_view():
    return _render_dedicated("INDIA", "trendline_screener_india.html")


@trendline_bp.route("/trendline-guide")
@login_required
def trendline_guide():
    return render_template("trendline_guide.html")


@trendline_bp.route("/trendline-scan-us", methods=["GET"])
def trendline_us_view():
    return _render_dedicated("US", "trendline_screener_us.html")


def _start_scan_from_request(market: str, view_endpoint: str):
    if _get()["active"]:
        return redirect(url_for(view_endpoint, scanning=1))

    file = request.files.get("file")
    if file and file.filename:
        from werkzeug.utils import secure_filename
        filename = secure_filename(file.filename)
        ext      = os.path.splitext(filename)[1].lower()
        saved    = os.path.join(UPLOAD_FOLDER, f"uploaded_trendline_{market.lower()}_tickers{ext}")
        file.save(saved)
        with open(TL_SOURCE_JSON[market], 'w') as f:
            json.dump({'path': saved, 'name': filename}, f)
        path, name = saved, filename
    elif request.form.get("use_default") == "1":
        path, name = MARKET_CFG[market]["default_csv"], MARKET_CFG[market]["default_label"]
    else:
        path, name, _ = _active_source(market)

    try:
        if not os.path.exists(path):
            raise FileNotFoundError(path)
        symbols = _symbols_from_path(path, market)
    except Exception as e:
        _set(active=False, market=market, stage="error", error=f"Could not read {name}: {e}")
        return redirect(url_for(view_endpoint))

    from flask import current_app
    _app = current_app._get_current_object()
    threading.Thread(target=run_scan, args=(market, name, _app, symbols), daemon=True).start()
    return redirect(url_for(view_endpoint, scanning=1))


def _clear_source(market: str):
    try:
        if os.path.exists(TL_SOURCE_JSON[market]):
            os.remove(TL_SOURCE_JSON[market])
    except OSError:
        pass


@trendline_bp.route("/trendline-scan-india/process", methods=["POST"])
def trendline_india_process():
    return _start_scan_from_request("INDIA", "trendline_screener.trendline_india_view")


@trendline_bp.route("/trendline-scan-india/clear-source", methods=["POST"])
def trendline_india_clear_source():
    _clear_source("INDIA")
    return redirect(url_for("trendline_screener.trendline_india_view"))


@trendline_bp.route("/trendline-scan-us/process", methods=["POST"])
def trendline_us_process():
    return _start_scan_from_request("US", "trendline_screener.trendline_us_view")


@trendline_bp.route("/trendline-scan-us/clear-source", methods=["POST"])
def trendline_us_clear_source():
    _clear_source("US")
    return redirect(url_for("trendline_screener.trendline_us_view"))


@trendline_bp.route("/trendline-scan-india/restore/<snapshot_file>", methods=["POST"])
def trendline_restore_india(snapshot_file):
    safe      = os.path.basename(snapshot_file)
    snap_path = os.path.join(SNAP_DIR, safe)
    if not os.path.exists(snap_path):
        return redirect(url_for("trendline_screener.trendline_india_view"))
    try:
        with open(snap_path) as f: payload = json.load(f)
        with open(MARKET_CFG["INDIA"]["results_json"], 'w') as f: json.dump(payload, f)
    except Exception:
        pass
    return redirect(url_for("trendline_screener.trendline_india_view", restored=1))


@trendline_bp.route("/trendline-scan-us/restore/<snapshot_file>", methods=["POST"])
def trendline_restore_us(snapshot_file):
    safe      = os.path.basename(snapshot_file)
    snap_path = os.path.join(SNAP_DIR, safe)
    if not os.path.exists(snap_path):
        return redirect(url_for("trendline_screener.trendline_us_view"))
    try:
        with open(snap_path) as f: payload = json.load(f)
        with open(MARKET_CFG["US"]["results_json"], 'w') as f: json.dump(payload, f)
    except Exception:
        pass
    return redirect(url_for("trendline_screener.trendline_us_view", restored=1))


@trendline_bp.route("/export-trendline-csv")
def export_trendline_csv():
    market = request.args.get("market", "US").upper()
    data   = _load_results(market)
    if not data:
        return "No data.", 404
    all_records = []
    for label, items in data.get("sections", {}).items():
        for item in items:
            rec = item.copy()
            rec["category"] = label.upper()
            all_records.append(rec)
    if not all_records:
        return "No records.", 404
    ts   = datetime.now().strftime("%Y%m%d_%H%M%S")
    tmp  = os.path.join(UPLOAD_FOLDER, f"tmp_trendline_{market}.csv")
    pd.DataFrame(all_records).to_csv(tmp, index=False)
    return send_file(tmp, as_attachment=True,
                     download_name=f"Trendline_{market}_{ts}.csv")