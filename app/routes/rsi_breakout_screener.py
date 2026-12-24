"""
rsi_breakout_screener.py

RSI Breakout Screener — two sections:
  Section 1 — RSI Breakout Strategy (Video 1):
    - Price above 20 EMA, 50 EMA, 200 EMA (stage 2 uptrend)
    - Chart pattern forming: Cup & Handle, Ascending Triangle, Bullish Basing, or Falling Wedge
    - RSI(14) breakout: RSI crossing above 50 or breaking out of its own consolidation zone
    - Price near breakout point (within 5% of pattern resistance)
    - Volume confirmation: recent volume > 1.5× 20-day average OR volume building

  Section 2 — Leif Soreide's 3 Patterns (Video 2):
    - High Tight Flag (HTF): 90%+ pole rise in ≤8 weeks, flag ≤25% depth
    - Low Tight Flag (LTF): 60–90% pole rise in ≤10 weeks, flag ≤25% depth
    - Rocket Base: 50%+ prior move, 6–10 week base with ≤50% depth (sweet spot ~33%)

Routes: /rsi-breakout-india and /rsi-breakout-us
"""
import io
import os
import json
import threading
import numpy as np
import pandas as pd
from datetime import datetime
from flask import (Blueprint, render_template, request, redirect,
                   url_for, jsonify, send_file)

from app.services.market_data_cache import ind_cache, us_cache

rsi_breakout_bp = Blueprint("rsi_breakout", __name__)

_PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
UPLOAD_FOLDER = os.path.join(_PROJECT_ROOT, 'uploads', 'rsi_breakout')
RESULTS_IND   = os.path.join(UPLOAD_FOLDER, 'last_rsi_breakout_ind.json')
RESULTS_US    = os.path.join(UPLOAD_FOLDER, 'last_rsi_breakout_us.json')
DEFAULT_IND   = os.path.join(_PROJECT_ROOT, 'data', 'nifty_500.csv')
DEFAULT_US    = os.path.join(_PROJECT_ROOT, 'data', 'sp500.csv')
LAST_CFG_IND  = os.path.join(UPLOAD_FOLDER, 'last_cfg_ind.json')
LAST_CFG_US   = os.path.join(UPLOAD_FOLDER, 'last_cfg_us.json')
HISTORY_IND   = os.path.join(UPLOAD_FOLDER, 'history_ind.json')
HISTORY_US    = os.path.join(UPLOAD_FOLDER, 'history_us.json')

VIDEO_LINKS = [
    {'url': 'https://www.youtube.com/watch?v=RLDEmajUSME',  'title': 'RSI Breakout Strategy (Video 1)'},
    {'url': 'https://www.youtube.com/watch?v=K8yQhbP0xCM',  'title': "Leif Soreide's 3 Chart Patterns (Video 2)"},
]

IND_BENCH = ('^CRSLDX', 'Nifty 500')
US_BENCH  = ('^GSPC',  'S&P 500')

os.makedirs(UPLOAD_FOLDER, exist_ok=True)


def _cleanup_orphan_archives():
    """Delete scan_*.json files not referenced by either history list."""
    try:
        referenced = set()
        for hf in (HISTORY_IND, HISTORY_US):
            if os.path.exists(hf):
                for entry in json.load(open(hf)):
                    p = entry.get('archive', '')
                    if p:
                        referenced.add(os.path.normpath(p))
        for fname in os.listdir(UPLOAD_FOLDER):
            if fname.startswith('scan_') and fname.endswith('.json'):
                full = os.path.normpath(os.path.join(UPLOAD_FOLDER, fname))
                if full not in referenced:
                    try:
                        os.remove(full)
                    except Exception:
                        pass
    except Exception:
        pass


_cleanup_orphan_archives()

_progress_ind  = {"running": False, "pct": 0, "msg": "", "error": ""}
_progress_us   = {"running": False, "pct": 0, "msg": "", "error": ""}
_lock_ind      = threading.Lock()
_lock_us       = threading.Lock()
_scan_lock_ind = threading.Lock()
_scan_lock_us  = threading.Lock()


# ── Helpers ───────────────────────────────────────────────────────────────────

def _normalise_df(df):
    if df is None or df.empty:
        return None
    if isinstance(df.columns, pd.MultiIndex):
        df = df.copy()
        df.columns = df.columns.get_level_values(0)
    if hasattr(df.index, 'tz') and df.index.tz is not None:
        df.index = df.index.tz_localize(None)
    return df


def _set_progress(market, **kw):
    prog = _progress_ind if market == 'IND' else _progress_us
    lck  = _lock_ind     if market == 'IND' else _lock_us
    with lck:
        prog.update(kw)


def _get_progress(market):
    prog = _progress_ind if market == 'IND' else _progress_us
    lck  = _lock_ind     if market == 'IND' else _lock_us
    with lck:
        return dict(prog)


def _results_json(market):
    return RESULTS_IND if market == 'IND' else RESULTS_US


def _get_active_source(market):
    cfg_file = LAST_CFG_IND if market == 'IND' else LAST_CFG_US
    default  = DEFAULT_IND  if market == 'IND' else DEFAULT_US
    if os.path.exists(cfg_file):
        try:
            cfg = json.load(open(cfg_file))
            p   = cfg.get('path', '')
            if p and os.path.exists(p):
                return p, cfg.get('name', os.path.basename(p)), False
        except Exception:
            pass
    return default, os.path.basename(default), True


def _read_tickers(filepath, market):
    try:
        df = pd.read_csv(filepath, encoding='latin-1')
        df.columns = [c.strip() for c in df.columns]
        sym_col = next((c for c in df.columns if c.lower() in ('symbol', 'ticker', 'symb')), df.columns[0])
        sec_col = next((c for c in df.columns if 'sector' in c.lower()), None)
        rows = []
        for _, row in df.iterrows():
            sym = str(row[sym_col]).strip().upper()
            if not sym or sym in ('NAN', 'SYMBOL', 'TICKER'):
                continue
            if market == 'IND' and not sym.endswith('.NS'):
                sym = sym + '.NS'
            rows.append({
                'symbol': sym,
                'sector': str(row[sec_col]).strip() if sec_col else 'Unknown',
            })
        return rows
    except Exception:
        return []


def _history_file(market):
    return HISTORY_IND if market == 'IND' else HISTORY_US


def _load_history(market):
    hf = _history_file(market)
    if os.path.exists(hf):
        try:
            return json.load(open(hf))
        except Exception:
            pass
    return []


def _append_history(market, scan_id, payload):
    """Archive full scan payload and add an entry to the history list (max 5).
    Evicted entries have their archive files deleted from disk."""
    archive_path = os.path.join(UPLOAD_FOLDER, f'scan_{market.lower()}_{scan_id}.json')
    with open(archive_path, 'w') as f:
        json.dump(payload, f)

    entry = {
        'scan_id':       scan_id,
        'time':          payload.get('time', ''),
        'source':        payload.get('source', ''),
        'scanned_count': payload.get('scanned_count', 0),
        'rsi_count':     payload.get('rsi_count', 0),
        'leif_count':    payload.get('leif_count', 0),
        'archive':       archive_path,
    }
    history = _load_history(market)
    history.insert(0, entry)
    evicted = history[5:]
    history = history[:5]
    for old in evicted:
        try:
            old_path = old.get('archive', '')
            if old_path and os.path.exists(old_path):
                os.remove(old_path)
        except Exception:
            pass
    with open(_history_file(market), 'w') as f:
        json.dump(history, f)


def _rsi(close, period=14):
    delta  = close.diff()
    gain   = delta.clip(lower=0)
    loss   = (-delta).clip(lower=0)
    avg_g  = gain.ewm(com=period - 1, min_periods=period).mean()
    avg_l  = loss.ewm(com=period - 1, min_periods=period).mean()
    rs     = avg_g / avg_l.replace(0, np.nan)
    return 100 - (100 / (1 + rs))


# ── Section 1: RSI Breakout ──────────────────────────────────────────────────

def _detect_pattern(close, high, low, volume):
    """
    Detect which continuation pattern is forming (last 20–60 bars).
    Returns (pattern_name, pattern_score 0-10, breakout_level, notes).
    """
    n = len(close)
    if n < 30:
        return None, 0, None, ""

    curr   = float(close.iloc[-1])
    high20 = float(high.iloc[-20:].max())
    low20  = float(low.iloc[-20:].min())
    range_pct = (high20 - low20) / low20 * 100 if low20 > 0 else 0.0

    vol_20  = float(volume.iloc[-20:].mean())
    vol_5   = float(volume.iloc[-5:].mean()) if len(volume) >= 5 else vol_20
    vol_ratio = vol_5 / vol_20 if vol_20 > 0 else 1.0

    scores = {}

    # ── Cup & Handle ──
    win = min(50, n - 1)
    cup_low   = float(low.iloc[-win:-5].min()) if win > 5 else low20
    cup_left  = float(close.iloc[-win]) if win > 0 else curr
    cup_right = float(close.iloc[-5])
    cup_pivot = float(high.iloc[-win:-5].max()) if win > 5 else high20
    left_right_sym = abs(cup_left - cup_right) / cup_pivot * 100 if cup_pivot > 0 else 100
    dist_from_pivot = (cup_pivot - curr) / cup_pivot * 100 if cup_pivot > 0 else 100
    cup_score = 0
    if left_right_sym < 10 and dist_from_pivot < 5:
        cup_score += 4
    elif left_right_sym < 15 and dist_from_pivot < 8:
        cup_score += 2
    if range_pct < 35:
        cup_score += 2
    if vol_ratio < 0.8:
        cup_score += 2
    if cup_score >= 4:
        scores['Cup & Handle'] = (cup_score, cup_pivot, f"Range {range_pct:.1f}%, Vol ratio {vol_ratio:.1f}x")

    # ── Ascending Triangle ──
    highs_w = high.iloc[-30:].values
    top_zone    = np.percentile(highs_w, 90)
    top_hits    = np.sum(highs_w >= top_zone * 0.98)
    lows_w      = low.iloc[-30:].values
    lows_first  = float(np.mean(lows_w[:10]))
    lows_last   = float(np.mean(lows_w[-10:]))
    rising_lows = lows_last > lows_first * 1.01
    asc_score   = 0
    if top_hits >= 3:
        asc_score += 3
    if rising_lows:
        asc_score += 3
    dist_top = (top_zone - curr) / top_zone * 100 if top_zone > 0 else 100
    if dist_top < 3:
        asc_score += 2
    if range_pct < 20:
        asc_score += 1
    if asc_score >= 4:
        scores['Ascending Triangle'] = (asc_score, top_zone, f"Top hits: {top_hits}, Rising lows: {rising_lows}")

    # ── Bullish Basing ──
    prior_high = float(high.iloc[-60:-20].max()) if n >= 60 else float(high.max())
    prior_low  = float(low.iloc[-60:-20].min())  if n >= 60 else float(low.min())
    prior_rise = (prior_high - prior_low) / prior_low * 100 if prior_low > 0 else 0
    base_score = 0
    if prior_rise >= 20:
        base_score += 2
    if range_pct < 15:
        base_score += 4
    elif range_pct < 25:
        base_score += 2
    if vol_ratio < 0.75:
        base_score += 2
    dist_base_top = (high20 - curr) / high20 * 100 if high20 > 0 else 100
    if dist_base_top < 3:
        base_score += 1
    if base_score >= 5:
        scores['Bullish Basing'] = (base_score, high20, f"Base range {range_pct:.1f}%, Prior rise {prior_rise:.0f}%")

    # ── Falling Wedge ──
    n_fw   = min(40, n - 1)
    h_vals = high.iloc[-n_fw:].values
    l_vals = low.iloc[-n_fw:].values
    x      = np.arange(len(h_vals))
    try:
        h_slope = np.polyfit(x, h_vals, 1)[0]
        l_slope = np.polyfit(x, l_vals, 1)[0]
        fw_score = 0
        if h_slope < 0 and l_slope < 0:
            fw_score += 3
        if h_slope < l_slope:
            fw_score += 2
        vol_first = float(volume.iloc[-n_fw:-n_fw//2].mean()) if n_fw > 4 else vol_20
        vol_last  = float(volume.iloc[-n_fw//2:].mean())
        if vol_last < vol_first * 0.9:
            fw_score += 2
        wedge_top = float(high.iloc[-5:].max())
        dist_wedge = (wedge_top - curr) / wedge_top * 100 if wedge_top > 0 else 100
        if dist_wedge < 3:
            fw_score += 2
        if fw_score >= 4:
            scores['Falling Wedge'] = (fw_score, wedge_top, f"H-slope {h_slope:.3f}, L-slope {l_slope:.3f}")
    except Exception:
        pass

    if not scores:
        return None, 0, None, ""

    best_pattern = max(scores, key=lambda k: scores[k][0])
    score, breakout_level, notes = scores[best_pattern]
    return best_pattern, score, round(breakout_level, 2) if breakout_level else None, notes


def _rsi_breakout_analysis(close, volume):
    """
    Analyze RSI breakout readiness.
    Returns dict with rsi_current, rsi_breakout, rsi_zone, vol_ratio, vol_surge, rsi_score.
    """
    result = {
        'rsi_current': None, 'rsi_prev5': None,
        'rsi_breakout': False, 'rsi_zone': 'unknown',
        'vol_ratio': 1.0, 'vol_surge': False,
        'rsi_score': 0
    }
    try:
        rsi_series = _rsi(close)
        if rsi_series.isna().all():
            return result

        rsi_curr  = float(rsi_series.iloc[-1])
        rsi_1ago  = float(rsi_series.iloc[-2]) if len(rsi_series) >= 2 else rsi_curr
        rsi_prev5 = float(rsi_series.iloc[-6:-1].mean()) if len(rsi_series) >= 6 else rsi_curr

        result['rsi_current'] = round(rsi_curr, 1)
        result['rsi_prev5']   = round(rsi_prev5, 1)

        if rsi_curr < 40:
            result['rsi_zone'] = 'oversold'
        elif rsi_curr < 50:
            result['rsi_zone'] = 'building'
        elif rsi_curr < 70:
            result['rsi_zone'] = 'breakout'
        else:
            result['rsi_zone'] = 'overbought'

        rsi_7ago = float(rsi_series.iloc[-8:-2].mean()) if len(rsi_series) >= 8 else rsi_prev5
        crossed_50          = rsi_1ago < 50 and rsi_curr >= 50
        rsi_making_new_high = rsi_curr > rsi_7ago + 5
        result['rsi_breakout'] = crossed_50 or rsi_making_new_high

        vol_20   = float(volume.iloc[-20:].mean()) if len(volume) >= 20 else float(volume.mean())
        vol_last = float(volume.iloc[-1]) if len(volume) >= 1 else vol_20
        vol_ratio = vol_last / vol_20 if vol_20 > 0 else 1.0
        result['vol_ratio'] = round(vol_ratio, 2)
        result['vol_surge']  = vol_ratio >= 1.5

        score = 0
        if 50 <= rsi_curr <= 70:  score += 3
        elif 45 <= rsi_curr < 50: score += 1
        if result['rsi_breakout']: score += 3
        if result['vol_surge']:    score += 2
        if vol_ratio >= 1.2:      score += 1
        result['rsi_score'] = min(10, score)

    except Exception:
        pass
    return result


# ── Section 2: Leif Soreide's 3 Patterns ─────────────────────────────────────

def _detect_leif_patterns(close, high, low, volume):
    """
    Detect High Tight Flag, Low Tight Flag, and Rocket Base.
    Returns list of best-scored dicts per pattern type.
    """
    patterns = []
    n = len(close)
    if n < 50:
        return patterns

    curr = float(close.iloc[-1])

    for lookback_days in [30, 40, 50, 60]:
        if n < lookback_days + 20:
            continue
        scan_start = lookback_days + 20
        if scan_start > n:
            continue

        h_window = high.iloc[-scan_start:]

        for pole_end_offset in [20, 15, 10]:
            if pole_end_offset >= len(h_window):
                continue

            pole_region = h_window.iloc[:len(h_window) - pole_end_offset]
            if pole_region.empty:
                continue

            pole_high_idx = pole_region.argmax()
            pole_high_val = float(pole_region.iloc[pole_high_idx])

            if pole_high_idx == 0:
                continue
            pole_low_val = float(close.iloc[-scan_start:-scan_start + pole_high_idx + 1].min())
            if pole_low_val <= 0:
                continue

            pole_rise = (pole_high_val - pole_low_val) / pole_low_val * 100

            flag_bars = pole_end_offset
            if flag_bars < 5:
                continue

            flag_high  = float(high.iloc[-flag_bars:].max())
            flag_low   = float(low.iloc[-flag_bars:].min())
            flag_depth = (flag_high - flag_low) / flag_high * 100 if flag_high > 0 else 100
            flag_weeks = flag_bars / 5.0

            if len(volume) >= scan_start:
                vol_pole  = float(volume.iloc[-scan_start:-pole_end_offset].mean())
                vol_flag  = float(volume.iloc[-pole_end_offset:].mean())
                vol_dryup = vol_flag < vol_pole * 0.8 if vol_pole > 0 else False
            else:
                vol_dryup = False

            dist_to_flag_top = (flag_high - curr) / flag_high * 100 if flag_high > 0 else 100

            if pole_rise >= 90 and flag_depth <= 25 and flag_weeks <= 8:
                score = 10
                if flag_depth <= 15:         score += 1
                if vol_dryup:                score += 1
                if dist_to_flag_top <= 3:    score += 1
                patterns.append({
                    'pattern':       'High Tight Flag',
                    'pattern_short': 'HTF',
                    'score':         min(13, score),
                    'pole_rise_pct': round(pole_rise, 1),
                    'flag_depth_pct':round(flag_depth, 1),
                    'base_depth_pct':None,
                    'weeks_in_flag': round(flag_weeks, 1),
                    'breakout_level':round(flag_high, 2),
                    'dist_to_bo':    round(dist_to_flag_top, 1),
                    'vol_dryup':     vol_dryup,
                    'notes':         f"Pole {pole_rise:.0f}%, Flag {flag_depth:.1f}%, {flag_weeks:.1f}w",
                })

            elif 60 <= pole_rise < 90 and flag_depth <= 25 and flag_weeks <= 10:
                score = 7
                if flag_depth <= 15:         score += 1
                if vol_dryup:                score += 1
                if dist_to_flag_top <= 3:    score += 1
                patterns.append({
                    'pattern':       'Low Tight Flag',
                    'pattern_short': 'LTF',
                    'score':         min(10, score),
                    'pole_rise_pct': round(pole_rise, 1),
                    'flag_depth_pct':round(flag_depth, 1),
                    'base_depth_pct':None,
                    'weeks_in_flag': round(flag_weeks, 1),
                    'breakout_level':round(flag_high, 2),
                    'dist_to_bo':    round(dist_to_flag_top, 1),
                    'vol_dryup':     vol_dryup,
                    'notes':         f"Pole {pole_rise:.0f}%, Flag {flag_depth:.1f}%, {flag_weeks:.1f}w",
                })

    # ── Rocket Base ───────────────────────────────────────────────────────────
    for base_days in [30, 35, 40, 45, 50]:
        if n < base_days + 60:
            continue

        base_h     = float(high.iloc[-base_days:].max())
        base_l     = float(low.iloc[-base_days:].min())
        base_depth = (base_h - base_l) / base_h * 100 if base_h > 0 else 100
        look_back  = min(base_days + 80, n)
        prior_low_val  = float(low.iloc[-look_back:-base_days].min())
        prior_high_val = float(high.iloc[-look_back:-base_days].max())
        prior_rise     = (prior_high_val - prior_low_val) / prior_low_val * 100 if prior_low_val > 0 else 0
        base_weeks     = base_days / 5.0

        if prior_rise >= 50 and base_depth <= 50 and 6 <= base_weeks <= 12:
            score = 7
            if base_depth <= 33: score += 2
            if base_depth <= 25: score += 1
            if prior_rise >= 100: score += 1

            if len(close) >= 50:
                ema50_now   = float(close.ewm(span=50, adjust=False).mean().iloc[-1])
                above_ema50 = curr > ema50_now
                if above_ema50:
                    score += 1
            else:
                above_ema50 = False

            vol_prior    = float(volume.iloc[-look_back:-base_days].mean()) if look_back - base_days > 0 else 0
            vol_base     = float(volume.iloc[-base_days:].mean())
            vol_dryup_rb = vol_base < vol_prior * 0.85 if vol_prior > 0 else False
            if vol_dryup_rb:
                score += 1

            dist_to_base_top = (base_h - curr) / base_h * 100 if base_h > 0 else 100

            patterns.append({
                'pattern':       'Rocket Base',
                'pattern_short': 'RB',
                'score':         min(13, score),
                'pole_rise_pct': round(prior_rise, 1),
                'flag_depth_pct':None,
                'base_depth_pct':round(base_depth, 1),
                'weeks_in_flag': round(base_weeks, 1),
                'breakout_level':round(base_h, 2),
                'dist_to_bo':    round(dist_to_base_top, 1),
                'vol_dryup':     vol_dryup_rb,
                'notes':         f"Prior rise {prior_rise:.0f}%, Base {base_depth:.1f}%, {base_weeks:.1f}w",
            })

    if not patterns:
        return []

    best = {}
    for p in patterns:
        pt = p['pattern']
        if pt not in best or p['score'] > best[pt]['score']:
            best[pt] = p
    return sorted(best.values(), key=lambda x: x['score'], reverse=True)


# ── Core scan ─────────────────────────────────────────────────────────────────

def _run_scan(market, source_path, source_name):
    cache = ind_cache if market == 'IND' else us_cache
    rjson = _results_json(market)

    _set_progress(market, running=True, pct=2, msg="Loading ticker list…", error="")

    tickers = _read_tickers(source_path, market)
    if not tickers:
        _set_progress(market, running=False, error="Could not read ticker file.")
        return

    total        = len(tickers)
    rsi_results  = []
    leif_results = []

    # ── Bulk-fetch all symbols so we can track cache vs yfinance counts ──────
    symbols_list = [item['symbol'] for item in tickers]
    sym_to_item  = {item['symbol']: item for item in tickers}

    def _bulk_progress(i, t, sym):
        pct = 5 + int((i / t) * 85) if t else 5
        if i % 20 == 0:
            _set_progress(market, pct=pct, msg=f"Fetching {sym.replace('.NS','')}… ({i}/{t})")

    _set_progress(market, pct=5, msg="Fetching price data…")
    price_data, fetch_report = cache.get_price_history_bulk(
        symbols_list, progress_callback=_bulk_progress
    )
    cache_hits  = fetch_report.get('from_cache', 0)
    yf_fetches  = fetch_report.get('fetched', 0)

    _set_progress(market, pct=90, msg="Analysing patterns…")

    for sym, item in sym_to_item.items():
        sym_clean = sym.replace('.NS', '')
        try:
            df = _normalise_df(price_data.get(sym))
            if df is None or df.empty or len(df) < 60:
                continue
            if not {'Close', 'High', 'Low', 'Volume'}.issubset(df.columns):
                continue

            close  = df['Close'].dropna()
            high   = df['High'].dropna()
            low    = df['Low'].dropna()
            volume = df['Volume'].fillna(0)

            if len(close) < 60:
                continue

            curr = float(close.iloc[-1])

            ema20  = float(close.ewm(span=20,  adjust=False).mean().iloc[-1])
            ema50  = float(close.ewm(span=50,  adjust=False).mean().iloc[-1])
            ema200 = float(close.ewm(span=200, adjust=False).mean().iloc[-1]) if len(close) >= 200 else None

            above_ema20  = curr > ema20
            above_ema50  = curr > ema50
            above_ema200 = (curr > ema200) if ema200 is not None else False

            avg_vol   = float(volume.iloc[-20:].mean())
            today_vol = float(volume.iloc[-1]) if len(volume) >= 1 else 0

            prev_c = close.shift(1)
            tr     = pd.concat([high - low,
                                 (high - prev_c).abs(),
                                 (low  - prev_c).abs()], axis=1)
            atr_v  = tr.max(axis=1).rolling(14).mean().iloc[-1]
            atr    = float(atr_v) if not pd.isna(atr_v) else curr * 0.02

            low10 = float(low.iloc[-10:].min())
            risk  = max(curr - low10, atr)
            t1    = round(curr + 1.5 * risk, 2)
            t2    = round(curr + 3.0 * risk, 2)
            sl    = round(low10, 2)

            # ── Section 2: RSI Breakout — strict filters (Sunil's criteria) ──
            # Price ≥ 80, today's volume > 20-day SMA
            if (curr >= 80 and today_vol > avg_vol
                    and above_ema50 and above_ema200):
                rsi_data = _rsi_breakout_analysis(close, volume)
                pattern_name, pat_score, bo_level, pat_notes = _detect_pattern(close, high, low, volume)

                total_score = rsi_data['rsi_score']
                if above_ema20:  total_score += 1
                if pattern_name: total_score += min(4, pat_score // 2)

                if total_score >= 5 and rsi_data['rsi_current'] is not None:
                    rsi_results.append({
                        'symbol':       sym_clean,
                        'sector':       item.get('sector', '—'),
                        'price':        round(curr, 2),
                        'ema20':        round(ema20, 2),
                        'ema50':        round(ema50, 2),
                        'ema200':       round(ema200, 2) if ema200 else None,
                        'above_ema20':  bool(above_ema20),
                        'above_ema50':  bool(above_ema50),
                        'above_ema200': bool(above_ema200),
                        'rsi':          rsi_data['rsi_current'],
                        'rsi_zone':     rsi_data['rsi_zone'],
                        'rsi_breakout': bool(rsi_data['rsi_breakout']),
                        'vol_ratio':    rsi_data['vol_ratio'],
                        'vol_surge':    bool(rsi_data['vol_surge']),
                        'pattern':      pattern_name or '—',
                        'bo_level':     bo_level,
                        'dist_to_bo':   round((bo_level - curr) / bo_level * 100, 1) if bo_level and bo_level > curr else 0.0,
                        'rsi_score':    rsi_data['rsi_score'],
                        'total_score':  round(total_score, 1),
                        'atr':          round(atr, 2),
                        'sl':           sl,
                        't1':           t1,
                        't2':           t2,
                        'avg_vol':      int(avg_vol),
                    })

            # ── Section 1: Leif's 3 Patterns — relaxed filters ───────────────
            # Price ≥ 50 (IND) / $30 (US), avg_vol ≥ 50,000 liquidity floor
            min_price = 50 if market == 'IND' else 30
            if curr >= min_price and avg_vol >= 50_000 and above_ema200:
                leif_patterns = _detect_leif_patterns(close, high, low, volume)
                for lp in leif_patterns:
                    if lp['score'] >= 7:
                        leif_results.append({
                            'symbol':        sym_clean,
                            'sector':        item.get('sector', '—'),
                            'price':         round(curr, 2),
                            'ema50':         round(ema50, 2),
                            'ema200':        round(ema200, 2) if ema200 else None,
                            'above_ema50':   bool(above_ema50),
                            'above_ema200':  bool(above_ema200),
                            'pattern':       lp['pattern'],
                            'pattern_short': lp['pattern_short'],
                            'score':         lp['score'],
                            'pole_rise_pct': lp['pole_rise_pct'],
                            'flag_depth_pct':lp['flag_depth_pct'],
                            'base_depth_pct':lp['base_depth_pct'],
                            'weeks_in_flag': lp['weeks_in_flag'],
                            'breakout_level':lp['breakout_level'],
                            'dist_to_bo':    lp['dist_to_bo'],
                            'vol_dryup':     bool(lp['vol_dryup']),
                            'notes':         lp['notes'],
                            'atr':           round(atr, 2),
                            'sl':            sl,
                            't1':            t1,
                            't2':            t2,
                            'avg_vol':       int(avg_vol),
                        })

        except Exception as e:
            print(f"[RSI-Breakout-{market}] {sym}: {e}")
            continue

    rsi_results.sort(key=lambda x: x['total_score'], reverse=True)
    leif_results.sort(key=lambda x: x['score'], reverse=True)

    price_data_asof = None
    try:
        sample_sym = tickers[0]['symbol'] if tickers else None
        if sample_sym:
            _sdf = _normalise_df(cache.get_price_history(sample_sym))
            if _sdf is not None and not _sdf.empty:
                price_data_asof = _sdf.index.max().strftime("%Y-%m-%d")
    except Exception:
        pass

    scan_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    payload = {
        'rsi_stocks':      rsi_results,
        'leif_stocks':     leif_results,
        'time':            datetime.now().strftime("%d-%b-%Y %H:%M:%S"),
        'source':          source_name,
        'scanned_count':   total,
        'rsi_count':       len(rsi_results),
        'leif_count':      len(leif_results),
        'price_data_asof': price_data_asof,
        'cache_hits':      cache_hits,
        'yf_fetches':      yf_fetches,
    }
    with open(rjson, 'w') as f:
        json.dump(payload, f)

    _append_history(market, scan_id, payload)

    _set_progress(market, pct=100, running=False,
                  msg=f"Done — RSI Breakout: {len(rsi_results)}, Leif Patterns: {len(leif_results)}")


def _threaded_scan(market, source_path, source_name):
    lock = _scan_lock_ind if market == 'IND' else _scan_lock_us
    with lock:
        try:
            _run_scan(market, source_path, source_name)
        except Exception as e:
            _set_progress(market, running=False, error=str(e))


# ── Views ─────────────────────────────────────────────────────────────────────

def _view(market, template):
    results_file = _results_json(market)
    rsi_stocks = leif_stocks = None
    last_time = source_name = price_data_asof = None
    scanned_count = rsi_count = leif_count = 0
    cache_hits = yf_fetches = None

    if os.path.exists(results_file):
        try:
            cached = json.load(open(results_file))
            rsi_stocks      = cached.get('rsi_stocks', [])
            leif_stocks     = cached.get('leif_stocks', [])
            last_time       = cached.get('time')
            source_name     = cached.get('source')
            scanned_count   = cached.get('scanned_count', 0)
            rsi_count       = cached.get('rsi_count', 0)
            leif_count      = cached.get('leif_count', 0)
            price_data_asof = cached.get('price_data_asof')
            cache_hits      = cached.get('cache_hits')
            yf_fetches      = cached.get('yf_fetches')
        except Exception:
            pass

    if request.method == 'POST':
        if _get_progress(market)['running']:
            return redirect(url_for(f'rsi_breakout.rsi_breakout_{market.lower()}_view', scanning=1))

        file     = request.files.get('file')
        cfg_file = LAST_CFG_IND if market == 'IND' else LAST_CFG_US

        if file and file.filename:
            from werkzeug.utils import secure_filename
            # Delete the previous upload before saving the new one
            if os.path.exists(cfg_file):
                try:
                    old_cfg = json.load(open(cfg_file))
                    old_fp  = old_cfg.get('path', '')
                    if old_fp and os.path.exists(old_fp) and old_fp.startswith(UPLOAD_FOLDER):
                        os.remove(old_fp)
                except Exception:
                    pass
            fn  = secure_filename(file.filename)
            fp  = os.path.join(UPLOAD_FOLDER, f"rsi_breakout_{market.lower()}_{fn}")
            file.save(fp)
            with open(cfg_file, 'w') as f:
                json.dump({'path': fp, 'name': fn}, f)
            source_path, source_name = fp, fn
        else:
            source_path, source_name, _ = _get_active_source(market)

        if not source_path or not os.path.exists(source_path):
            _set_progress(market, running=False, error=f"Ticker file not found: {source_path}")
            return redirect(url_for(f'rsi_breakout.rsi_breakout_{market.lower()}_view'))

        _set_progress(market, running=True, pct=1, msg="Starting scan…", error="")
        t = threading.Thread(target=_threaded_scan,
                             args=(market, source_path, source_name), daemon=True)
        t.start()
        return redirect(url_for(f'rsi_breakout.rsi_breakout_{market.lower()}_view', scanning=1))

    progress    = _get_progress(market)
    is_scanning = progress['running'] or request.args.get('scanning') == '1'
    _, active_file, is_default = _get_active_source(market)
    scan_history = _load_history(market)

    return render_template(
        template,
        rsi_stocks      = rsi_stocks or [],
        leif_stocks     = leif_stocks or [],
        last_time       = last_time,
        source_name     = source_name,
        scanned_count   = scanned_count,
        rsi_count       = rsi_count,
        leif_count      = leif_count,
        price_data_asof = price_data_asof,
        active_file     = active_file,
        is_default      = is_default,
        is_scanning     = is_scanning,
        scan_error      = progress.get('error'),
        progress_pct    = progress.get('pct', 0),
        progress_msg    = progress.get('msg', ''),
        scan_history    = scan_history,
        video_links     = VIDEO_LINKS,
        cache_hits      = cache_hits,
        yf_fetches      = yf_fetches,
    )


@rsi_breakout_bp.route("/rsi-breakout-india", methods=["GET", "POST"])
def rsi_breakout_ind_view():
    return _view('IND', 'rsi_breakout_india.html')


@rsi_breakout_bp.route("/rsi-breakout-us", methods=["GET", "POST"])
def rsi_breakout_us_view():
    return _view('US', 'rsi_breakout_us.html')


@rsi_breakout_bp.route("/rsi-breakout/clear-source/<market>", methods=["POST"])
def rsi_breakout_clear_source(market):
    """Forget the uploaded ticker file so the next scan uses the default index list."""
    market = market.upper()
    if market not in ('IND', 'US'):
        return jsonify({"status": "error"}), 400
    cfg_file = LAST_CFG_IND if market == 'IND' else LAST_CFG_US
    try:
        if os.path.exists(cfg_file):
            try:
                old_fp = json.load(open(cfg_file)).get('path', '')
                if old_fp and os.path.exists(old_fp) and os.path.abspath(old_fp).startswith(os.path.abspath(UPLOAD_FOLDER)):
                    os.remove(old_fp)
            except Exception:
                pass
            os.remove(cfg_file)
    except OSError:
        pass
    return jsonify({"status": "ok"})


@rsi_breakout_bp.route("/rsi-breakout/progress/<market>")
def rsi_breakout_progress(market):
    return jsonify(_get_progress(market.upper()))


def _csv_response(stocks, download_name):
    """Stream a list-of-dicts as a CSV download — no temp file written to disk."""
    buf = io.StringIO()
    pd.DataFrame(stocks).to_csv(buf, index=False)
    buf.seek(0)
    return send_file(
        io.BytesIO(buf.getvalue().encode('utf-8')),
        mimetype='text/csv',
        as_attachment=True,
        download_name=download_name,
    )


@rsi_breakout_bp.route("/rsi-breakout/export/<market>/<section>")
def rsi_breakout_export(market, section):
    market = market.upper()
    rjson  = _results_json(market)
    if not os.path.exists(rjson):
        return "No scan data available.", 404
    try:
        with open(rjson) as f:
            data = json.load(f)
        key    = 'rsi_stocks' if section == 'rsi' else 'leif_stocks'
        stocks = data.get(key, [])
        if not stocks:
            return "No results to export.", 404
        label     = 'India' if market == 'IND' else 'US'
        sec_label = 'RSI_Breakout' if section == 'rsi' else 'Leif_Patterns'
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        return _csv_response(stocks, f"{sec_label}_{label}_{timestamp}.csv")
    except Exception as e:
        return f"Export failed: {e}", 500


@rsi_breakout_bp.route("/rsi-breakout/export-history/<market>/<scan_id>/<section>")
def rsi_breakout_export_history(market, scan_id, section):
    market = market.upper()
    archive_path = os.path.join(UPLOAD_FOLDER, f'scan_{market.lower()}_{scan_id}.json')
    if not os.path.exists(archive_path):
        return "Scan archive not found.", 404
    try:
        with open(archive_path) as f:
            data = json.load(f)
        key    = 'rsi_stocks' if section == 'rsi' else 'leif_stocks'
        stocks = data.get(key, [])
        if not stocks:
            return "No results in this scan.", 404
        label     = 'India' if market == 'IND' else 'US'
        sec_label = 'RSI_Breakout' if section == 'rsi' else 'Leif_Patterns'
        return _csv_response(stocks, f"{sec_label}_{label}_{scan_id}.csv")
    except Exception as e:
        return f"Export failed: {e}", 500
