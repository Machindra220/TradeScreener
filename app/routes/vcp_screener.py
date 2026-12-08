"""
vcp_screener.py — Volatility Contraction Pattern (VCP) Screener
Based on Mark Minervini's "Trade Like a Stock Market Wizard" methodology.

VCP gate (hard): >=2 contractions on the current base, each <= 80% of the previous depth
(measured on intraday highs/lows), first <= 35%, last <= 10%, volume drying up, base 3-65 weeks,
plus basic Stage-2 sanity (>= 5 of 7 trend criteria).
Layers (page chips, not gates): full Trend Template + RS >= 70, SEPA fundamentals,
Breakout / Buy Zone / Watch / Forming / Extended status, entry / stop / risk.

NSE: ind_cache / ^CRSLDX benchmark
US:  us_cache  / ^GSPC benchmark
Both markets in one UI — scans are stored separately, page shows active market scan.
"""

import os
import json
import uuid
import threading
import numpy as np
import pandas as pd
from datetime import datetime
from scipy.signal import find_peaks
from flask import Blueprint, render_template, request, redirect, url_for, jsonify, send_file
from werkzeug.utils import secure_filename

from app.services.market_data_cache import ind_cache, us_cache, latest_bar_date
from app.services.minervini_fundamentals import apply_fundamentals
from app.services.minervini_trend_template_screener import market_trend

vcp_bp = Blueprint("vcp", __name__, url_prefix="/vcp")

# ── Paths ─────────────────────────────────────────────────────────────────────
_PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
UPLOAD_DIR    = os.path.join(_PROJECT_ROOT, 'uploads', 'vcp')
SNAP_DIR      = os.path.join(UPLOAD_DIR, 'snapshots')
os.makedirs(SNAP_DIR, exist_ok=True)

# Per-market results / history files — scans stored independently
MARKET_CFG = {
    "IND": {
        "results_json":  os.path.join(UPLOAD_DIR, 'vcp_ind_results.json'),
        "history_json":  os.path.join(UPLOAD_DIR, 'vcp_ind_history.json'),
        "default_csv":   os.path.join(_PROJECT_ROOT, 'data', 'nifty_500.csv'),
        "default_label": "Nifty 500 (nifty_500.csv)",
        "cache":         None,   # filled at runtime
        "benchmark":     "^CRSLDX",
        "currency":      "₹",
        "suffix":        ".NS",
    },
    "US": {
        "results_json":  os.path.join(UPLOAD_DIR, 'vcp_us_results.json'),
        "history_json":  os.path.join(UPLOAD_DIR, 'vcp_us_history.json'),
        "default_csv":   os.path.join(_PROJECT_ROOT, 'data', 'sp500.csv'),
        "default_label": "S&P 500 (sp500.csv)",
        "cache":         None,
        "benchmark":     "^GSPC",
        "currency":      "$",
        "suffix":        "",
    },
}
HISTORY_LIMIT = 5
FUND_CACHE = {m: os.path.join(UPLOAD_DIR, f'vcp_{m.lower()}_fund_cache.json') for m in ('IND', 'US')}
TECHFUND_RESULTS = {
    "IND": os.path.join(_PROJECT_ROOT, 'uploads', 'techfund_ind', 'last_techfund_ind_results.json'),
    "US":  os.path.join(_PROJECT_ROOT, 'uploads', 'techfund_us',  'last_techfund_us_results.json'),
}
SETUP_ORDER = {"Breakout": 0, "Buy Zone": 1, "Watch": 2, "Forming": 3, "Extended": 4}
VCP_SOURCE_JSON = {m: os.path.join(UPLOAD_DIR, f'vcp_{m.lower()}_source.json') for m in ('IND', 'US')}

# ── Progress ──────────────────────────────────────────────────────────────────
_lock = threading.Lock()
_PROG = {"active": False, "market": "", "processed": 0,
          "total": 0, "stage": "idle", "error": None}

def _set(**kw):
    with _lock: _PROG.update(kw)

def _get():
    with _lock: return dict(_PROG)


# ── Symbol loader ─────────────────────────────────────────────────────────────

def _active_source(market: str):
    src_json = VCP_SOURCE_JSON[market]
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


def _symbols_from_path(path: str, market: str) -> list[dict]:
    if path.lower().endswith(('.xlsx', '.xls')):
        df = pd.read_excel(path)
    else:
        try:
            df = pd.read_csv(path, encoding='utf-8-sig')
        except UnicodeDecodeError:
            df = pd.read_csv(path, encoding='latin-1')
    df.columns = [str(c).lstrip('﻿ï»¿').strip() for c in df.columns]
    cfg  = MARKET_CFG[market]
    cols = {c.lower(): c for c in df.columns}
    col  = next((cols[k] for k in ('symbol', 'ticker', 'symbols', 'tickers') if k in cols), None)
    if col is None:
        raise ValueError(f"File must have a Symbol or Ticker column. Found: {', '.join(df.columns.tolist())}")
    sec_col = next((cols[k] for k in ('gics sector', 'sector', 'industry') if k in cols), None)
    out, seen = [], set()
    for _, row in df.iterrows():
        raw = str(row[col]).strip().upper().replace('.NS', '').replace('.BSE', '').replace('.', '-')
        if not raw or raw.startswith('$') or raw in ('SYMBOL', 'TICKER', 'N/A', 'NAN') or raw in seen:
            continue
        seen.add(raw)
        sec = str(row[sec_col]).strip() if sec_col else 'Unknown'
        out.append({'symbol': raw, 'yf_sym': f"{raw}{cfg['suffix']}", 'sector': sec})
    if not out:
        raise ValueError("No symbols found in file.")
    return out


def _load_symbols(market: str) -> list[dict]:
    path = _active_source(market)[0]
    if not os.path.exists(path):
        return []
    try:
        return _symbols_from_path(path, market)
    except Exception as e:
        print(f"[VCP] load_symbols error: {e}")
        return []


# ── Core VCP detection ────────────────────────────────────────────────────────
# Pattern gate (hard):  proper VCP = ≥2 contractions on the CURRENT base, each ≤ 80% of the
#                       previous depth, first ≤ 35%, last ≤ 10%, volume drying up, base 3–65 wks,
#                       and a basic Stage-2 sanity check (≥5 of 7 trend criteria).
# Quality layers (chips, not gates): full Trend Template + RS ≥ 70, SEPA fundamentals,
#                       Buy Zone / Breakout status, entry / stop / risk.

MIN_CONTRACTIONS = 2
TIGHTEN_RATIO    = 0.80     # each contraction ≤ 80% of the previous depth
FIRST_MAX_PCT    = 35.0
LAST_MAX_PCT     = 10.0
BASE_MIN_WEEKS   = 3
BASE_MAX_WEEKS   = 65
VOL_DRY_RATIO    = 0.90     # 10-day avg volume ≤ 90% of 50-day avg
BREAKOUT_VOL     = 1.4
BUY_ZONE_PCT     = 3.0      # within 3% below pivot
WATCH_PCT        = 10.0     # within 10% below pivot
EXTENDED_PCT     = 5.0      # more than 5% above pivot
MAX_STOP_PCT     = 8.0
RS_PASS          = 70
MIN_TREND_SCORE  = 5        # of 7 price criteria, for the pattern gate


def _detect_contractions(high: pd.Series, low: pd.Series, volume: pd.Series,
                         lookback_bars: int = 130):
    """
    Temporally-ordered peak→trough pairs from intraday highs / lows.
    drop_pct is POSITIVE. avg_vol is the mean volume of the pullback leg.
    """
    h = high.tail(lookback_bars)
    l = low.reindex(h.index)
    v = volume.reindex(h.index).fillna(0)
    if len(h) < 20 or l.isna().any():
        return []

    prom = float(h.std()) * 0.3
    peak_idxs, _ = find_peaks(h.values,  distance=5, prominence=prom)
    trou_idxs, _ = find_peaks(-l.values, distance=5, prominence=prom)

    pairs = {}
    for pi in peak_idxs:
        later = trou_idxs[trou_idxs > pi]
        if len(later) == 0:
            continue
        ti = int(later[0])
        top, bot = float(h.iloc[pi]), float(l.iloc[ti])
        if top <= 0:
            continue
        drop = round((top - bot) / top * 100, 2)
        leg_vol = float(v.iloc[pi:ti + 1].mean())
        p = {"peak_idx": int(pi), "trough_idx": ti, "high": round(top, 2), "low": round(bot, 2),
             "drop_pct": drop, "avg_vol": leg_vol}
        if ti not in pairs or drop > pairs[ti]["drop_pct"]:
            pairs[ti] = p                       # two peaks → same trough: keep the deeper one
    return sorted(pairs.values(), key=lambda x: x["trough_idx"])


def raw_rs_score(close: pd.Series, bench_close: pd.Series) -> float:
    """Ratio-of-relatives vs benchmark (same formula as the Minervini screener)."""
    try:
        c = close.tail(252)
        b = bench_close.reindex(c.index).ffill().bfill()
        if len(c) < 200 or len(b) < 200 or b.iloc[0] <= 0:
            return 0.0
        s_ret = float(c.iloc[-1]) / float(c.iloc[0]) - 1
        b_ret = float(b.iloc[-1]) / float(b.iloc[0]) - 1
        return float((1 + s_ret) / (1 + b_ret) - 1) if (1 + b_ret) != 0 else 0.0
    except Exception:
        return 0.0


def _is_vcp(df: pd.DataFrame, market: str) -> dict | None:
    """Returns a result dict if the stock has a proper VCP, else None. See header above."""
    if df is None or len(df) < 200:
        return None
    if not {'Close', 'High', 'Low', 'Volume'}.issubset(df.columns):
        return None

    close  = df['Close'].dropna()
    high_s = df['High'].dropna()
    low_s  = df['Low'].dropna()
    vol    = df['Volume'].fillna(0)

    if getattr(close.index, 'tz', None) is not None:
        for s_ in (close, high_s, low_s, vol):
            s_.index = s_.index.tz_localize(None)

    price = float(close.iloc[-1])
    hi52  = float(high_s.tail(252).max())
    lo52  = float(low_s.tail(252).min())

    if float(vol.tail(20).mean()) < 50_000:         # liquidity
        return None

    # ── Trend Template (7 price criteria; RS is the 8th, added after ranking) ──
    ma50, ma150, ma200 = (close.rolling(n).mean() for n in (50, 150, 200))
    if ma200.isna().iloc[-1]:
        return None
    m50, m150, m200 = float(ma50.iloc[-1]), float(ma150.iloc[-1]), float(ma200.iloc[-1])
    m200_ago = float(ma200.iloc[-22]) if len(ma200) >= 22 else m200
    tt = [
        price > m150 and price > m200,
        m150 > m200,
        m200 > m200_ago,
        m50 > m150 and m50 > m200,
        price > m50,
        price >= lo52 * 1.30,
        price >= hi52 * 0.75,
    ]
    tt_price_score = int(sum(bool(x) for x in tt))
    if tt_price_score < MIN_TREND_SCORE:
        return None

    # ── Contractions on the CURRENT base ──────────────────────────────────────
    pairs = _detect_contractions(high_s, low_s, vol, lookback_bars=130)
    if len(pairs) < MIN_CONTRACTIONS:
        return None

    run = [pairs[-1]]                                  # trailing run that ends at the latest pullback
    for i in range(len(pairs) - 2, -1, -1):
        if run[0]['drop_pct'] <= TIGHTEN_RATIO * pairs[i]['drop_pct']:
            run.insert(0, pairs[i])
        else:
            break
    if len(run) < MIN_CONTRACTIONS:
        return None
    if run[0]['drop_pct'] > FIRST_MAX_PCT or run[-1]['drop_pct'] > LAST_MAX_PCT:
        return None

    # The latest pullback must be recent (the base is live, not a stale pattern)
    n_bars = min(len(high_s), 130)
    if n_bars - 1 - run[-1]['trough_idx'] > 25:
        return None

    base_weeks = round((n_bars - run[0]['peak_idx']) / 5, 1)
    if not (BASE_MIN_WEEKS <= base_weeks <= BASE_MAX_WEEKS):
        return None

    # ── Volume dry-up (required) ──────────────────────────────────────────────
    v50 = float(vol.iloc[-51:-1].mean()) if len(vol) > 51 else float(vol.mean())
    v10 = float(vol.iloc[-10:].mean())
    vol_dry_ratio = round(v10 / v50, 2) if v50 > 0 else None
    leg_vols = [p['avg_vol'] for p in run]
    vol_dryup = bool(leg_vols[-1] < leg_vols[0] and vol_dry_ratio is not None and vol_dry_ratio <= VOL_DRY_RATIO)
    if not vol_dryup:
        return None

    # ── Pivot, status, entry / stop / risk ────────────────────────────────────
    peak_pos = len(high_s) - n_bars + run[-1]['peak_idx']
    pivot = float(high_s.iloc[peak_pos:-1].max()) if peak_pos < len(high_s) - 1 else float(run[-1]['high'])
    pct_to_pivot = round((pivot / price - 1) * 100, 2)          # + below pivot, - above
    vol_ratio = round(float(vol.iloc[-1]) / v50, 2) if v50 > 0 else None

    if price > pivot:
        ext = (price / pivot - 1) * 100
        if ext > EXTENDED_PCT:
            setup = "Extended"
        elif vol_ratio is not None and vol_ratio >= BREAKOUT_VOL:
            setup = "Breakout"
        else:
            setup = "Watch"
    elif pct_to_pivot <= BUY_ZONE_PCT:
        setup = "Buy Zone"
    elif pct_to_pivot <= WATCH_PCT:
        setup = "Watch"
    else:
        setup = "Forming"

    entry = round(price if setup in ("Breakout", "Extended") else pivot * 1.001, 2)
    stop_base = run[-1]['low'] * 0.995
    stop_cap = entry * (1 - MAX_STOP_PCT / 100)
    stop = round(max(stop_base, stop_cap), 2)
    stop_basis = "last contraction low" if stop_base >= stop_cap else "8% cap"
    risk_pct = round((entry - stop) / entry * 100, 2) if entry > stop > 0 else None
    target_3r = round(entry + 3 * (entry - stop), 2) if risk_pct else None

    # ── Backend-only extras (export) ──────────────────────────────────────────
    roc7  = round((price / float(close.iloc[-7])  - 1) * 100, 2) if len(close) >= 7  else None
    roc21 = round((price / float(close.iloc[-21]) - 1) * 100, 2) if len(close) >= 21 else None
    c63 = close.tail(63)
    r63 = c63.pct_change().dropna()
    volar_3m = round(abs(float(c63.iloc[-1]) / float(c63.iloc[0]) - 1) / (float(r63.std()) + 1e-9), 2) if len(r63) > 1 else None

    return {
        "price":            round(price, 2),
        "pivot":            round(pivot, 2),
        "pct_to_pivot":     pct_to_pivot,
        "pullback_pct":     max(pct_to_pivot, 0.0),
        "contractions":     [round(p['drop_pct'], 1) for p in run],
        "n_contractions":   len(run),
        "vol_dryup":        vol_dryup,
        "vol_dry_ratio":    vol_dry_ratio,
        "vol_ratio":        vol_ratio,
        "setup":            setup,
        "status":           setup,
        "entry":            entry,
        "stop":             stop,
        "stop_basis":       stop_basis,
        "risk_pct":         risk_pct,
        "target_3r":        target_3r,
        "tt_price_score":   tt_price_score,
        "trend_score":      tt_price_score,
        "base_weeks":       base_weeks,
        "hi52":             round(hi52, 2),
        "lo52":             round(lo52, 2),
        "roc7":             roc7,
        "roc21":            roc21,
        "ma200_ext":        round(price / m200, 3) if m200 > 0 else 0,
        "volar_3m":         volar_3m,
    }


# ── Background scan ───────────────────────────────────────────────────────────

def run_scan(market: str, custom_tickers: list | None = None):
    cfg   = MARKET_CFG[market]
    cache = ind_cache if market == "IND" else us_cache

    _set(active=True, market=market, processed=0, total=0, stage="loading", error=None)

    tickers = custom_tickers if custom_tickers else _load_symbols(market)
    if not tickers:
        _set(active=False, stage="error", error=f"Could not load symbols for {market}")
        return

    yf_syms  = [t['yf_sym'] for t in tickers]
    sym_meta = {t['yf_sym']: t for t in tickers}
    _set(total=len(yf_syms))

    # Bulk fetch
    _set(stage="fetching")
    price_data, fetch_report = cache.get_price_history_bulk(
        yf_syms, interval='1d', lookback_days=500,
        progress_callback=lambda i, t, s: _set(processed=i, total=t)
    )
    price_data_asof = latest_bar_date(price_data)
    bench_close = pd.Series(dtype=float)
    try:
        bdata, _ = cache.get_price_history_bulk([cfg["benchmark"]], interval='1d', lookback_days=500)
        bdf = bdata.get(cfg["benchmark"])
        if bdf is not None and not bdf.empty:
            bench_close = bdf['Close'].dropna()
            if getattr(bench_close.index, 'tz', None) is not None:
                bench_close.index = bench_close.index.tz_localize(None)
    except Exception as e:
        print(f"[VCP/{market}] benchmark fetch failed: {e}")
    _ch, _yf = fetch_report['from_cache'], fetch_report['fetched']

    print(f"[VCP/{market}] {len(yf_syms)} symbols | Cache:{_ch} | YF:{_yf}")

    # Screen
    _set(stage="screening")
    results = []
    rs_raw = {}
    for i, yf_sym in enumerate(yf_syms):
        _set(processed=i)
        meta = sym_meta[yf_sym]
        df   = price_data.get(yf_sym)
        try:
            cl = df['Close'].dropna()
            if getattr(cl.index, 'tz', None) is not None:
                cl.index = cl.index.tz_localize(None)
            rs_raw[yf_sym] = raw_rs_score(cl, bench_close)
        except Exception:
            rs_raw[yf_sym] = 0.0
        vcp  = _is_vcp(df, market)
        if vcp:
            results.append({
                "symbol":       meta['symbol'],
                "symbol_clean": meta['symbol'],
                "yf_sym":       yf_sym,
                "sector":       meta['sector'],
                **vcp,
            })

    # RS Rating = percentile of the raw score across the WHOLE scanned universe (1-99)
    ratings = (pd.Series(rs_raw).rank(pct=True) * 98 + 1).round(0).clip(1, 99).astype(int).to_dict() if rs_raw else {}
    for r in results:
        r["rs_rating"] = int(ratings.get(r["yf_sym"], 1))
        r["rs_pass"]   = r["rs_rating"] >= RS_PASS
        r["tt_score"]  = r["tt_price_score"] + int(r["rs_pass"])               # 0-8
        r["passes_all"] = bool(r["tt_price_score"] == 7 and r["rs_pass"])      # full Trend Template + RS

    # SEPA fundamentals - Trend Template passers only (Yahoo needs the exchange-suffixed symbol)
    _set(stage="fundamentals")
    proxies = [dict(symbol=r["yf_sym"], symbol_clean=r["symbol"], passes_all=r["passes_all"]) for r in results]
    try:
        fstats = apply_fundamentals(proxies, FUND_CACHE[market], TECHFUND_RESULTS[market]) if proxies else {}
        print(f"[VCP/{market}] fundamentals: {fstats}")
        for r, px in zip(results, proxies):
            for k in ("eps_yoy", "rev_yoy", "eps_accel", "fund_pass", "fund_source", "sepa_candidate"):
                if k in px:
                    r[k] = px[k]
    except Exception as e:
        print(f"[VCP/{market}] fundamentals failed: {e}")
    for r in results:
        r.setdefault("sepa_candidate", False)

    # Sort: Trend Template passers first, then Breakout > Buy Zone > Watch > Forming > Extended, then RS
    results.sort(key=lambda x: (0 if x.get("passes_all") else 1,
                                SETUP_ORDER.get(x["setup"], 9),
                                -x.get("rs_rating", 0)))
    trend_pass_count = sum(1 for r in results if r.get("passes_all"))
    sepa_count  = sum(1 for r in results if r.get("sepa_candidate"))
    ready_count = sum(1 for r in results if r.get("passes_all") and r["setup"] in ("Breakout", "Buy Zone"))

    last_time  = datetime.now().strftime("%d-%b-%Y %H:%M:%S")
    snap_file  = f"vcp_{market.lower()}_{uuid.uuid4().hex}.json"
    payload = {
        "stocks":          results,
        "time":            last_time,
        "market":          market,
        "scanned_count":   len(yf_syms),
        "passed_count":    len(results),
        "trend_pass_count": trend_pass_count,
        "sepa_count":      sepa_count,
        "ready_count":     ready_count,
        "market_trend":    market_trend(bench_close),
        "price_data_asof": price_data_asof,
        "cache_hits":      _ch,
        "yf_fetches":      _yf,
        "snapshot_file":   snap_file,
    }

    # Save results
    with open(os.path.join(SNAP_DIR, snap_file), 'w') as f:
        json.dump(payload, f)
    with open(cfg["results_json"], 'w') as f:
        json.dump(payload, f)

    # History (last 5 per market)
    history = []
    if os.path.exists(cfg["history_json"]):
        try:
            with open(cfg["history_json"]) as f:
                history = json.load(f)
        except (json.JSONDecodeError, OSError):
            pass
    history.insert(0, {
        "time":            last_time,
        "count":           len(results),
        "scanned_count":   len(yf_syms),
        "price_data_asof": price_data_asof,
        "snapshot_file":   snap_file,
    })
    history = history[:HISTORY_LIMIT]
    # Prune old snapshots
    keep = {h['snapshot_file'] for h in history if h.get('snapshot_file')}
    for f in os.listdir(SNAP_DIR):
        if f.startswith(f"vcp_{market.lower()}_") and f not in keep:
            try: os.remove(os.path.join(SNAP_DIR, f))
            except OSError: pass
    with open(cfg["history_json"], 'w') as f:
        json.dump(history, f)

    _set(active=False, stage="done")


# ── Helpers ───────────────────────────────────────────────────────────────────

def _load_results(market):
    cfg = MARKET_CFG[market]
    if os.path.exists(cfg["results_json"]):
        try:
            with open(cfg["results_json"]) as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            pass
    return {}

def _load_history(market):
    cfg = MARKET_CFG[market]
    if os.path.exists(cfg["history_json"]):
        try:
            with open(cfg["history_json"]) as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            pass
    return []


# ── Routes ────────────────────────────────────────────────────────────────────

@vcp_bp.route("/", methods=["GET"])
def vcp_view():
    market  = request.args.get("market", "IND").upper()
    if market not in MARKET_CFG: market = "IND"

    data    = _load_results(market)
    history = _load_history(market)
    prog    = _get()
    is_scanning = prog["active"] and prog["market"] == market

    return render_template("vcp.html",
        stocks          = data.get("stocks", []),
        last_time       = data.get("time"),
        scanned_count   = data.get("scanned_count", 0),
        passed_count    = data.get("passed_count", 0),
        trend_pass_count = data.get("trend_pass_count", 0),
        sepa_count      = data.get("sepa_count", 0),
        ready_count     = data.get("ready_count", 0),
        market_trend    = data.get("market_trend", {}),
        price_data_asof = data.get("price_data_asof"),
        cache_hits      = data.get("cache_hits", 0),
        yf_fetches      = data.get("yf_fetches", 0),
        history         = history,
        market          = market,
        currency        = MARKET_CFG[market]["currency"],
        is_scanning     = is_scanning,
        scan_error      = prog.get("error") if not prog["active"] else None,
        restored        = request.args.get("restored") == "1",
    )


@vcp_bp.route("/process", methods=["POST"])
def vcp_process():
    market = request.form.get("market", "IND").upper()
    if market not in MARKET_CFG: market = "IND"
    prog = _get()
    if not prog["active"]:
        t = threading.Thread(target=run_scan, args=(market,), daemon=True)
        t.start()
    return redirect(url_for("vcp.vcp_view", market=market, scanning=1))


@vcp_bp.route("/india", methods=["GET"])
def vcp_ind_view():
    data    = _load_results("IND")
    history = _load_history("IND")
    prog    = _get()
    _, active_name, is_default = _active_source("IND")
    return render_template("vcp_ind.html",
        is_default_source = is_default,
        active_file       = None if is_default else active_name,
        default_label     = MARKET_CFG["IND"]["default_label"],
        stocks          = data.get("stocks", []),
        last_time       = data.get("time"),
        scanned_count   = data.get("scanned_count", 0),
        passed_count    = data.get("passed_count", 0),
        trend_pass_count = data.get("trend_pass_count", 0),
        sepa_count      = data.get("sepa_count", 0),
        ready_count     = data.get("ready_count", 0),
        market_trend    = data.get("market_trend", {}),
        price_data_asof = data.get("price_data_asof"),
        cache_hits      = data.get("cache_hits", 0),
        yf_fetches      = data.get("yf_fetches", 0),
        history         = history,
        market          = "IND",
        currency        = MARKET_CFG["IND"]["currency"],
        is_scanning     = prog["active"] and prog["market"] == "IND",
        scan_error      = prog.get("error") if not prog["active"] else None,
        restored        = request.args.get("restored") == "1",
    )


@vcp_bp.route("/us", methods=["GET"])
def vcp_us_view():
    data    = _load_results("US")
    history = _load_history("US")
    prog    = _get()
    _, active_name, is_default = _active_source("US")
    return render_template("vcp_us.html",
        is_default_source = is_default,
        active_file       = None if is_default else active_name,
        default_label     = MARKET_CFG["US"]["default_label"],
        stocks          = data.get("stocks", []),
        last_time       = data.get("time"),
        scanned_count   = data.get("scanned_count", 0),
        passed_count    = data.get("passed_count", 0),
        trend_pass_count = data.get("trend_pass_count", 0),
        sepa_count      = data.get("sepa_count", 0),
        ready_count     = data.get("ready_count", 0),
        market_trend    = data.get("market_trend", {}),
        price_data_asof = data.get("price_data_asof"),
        cache_hits      = data.get("cache_hits", 0),
        yf_fetches      = data.get("yf_fetches", 0),
        history         = history,
        market          = "US",
        currency        = MARKET_CFG["US"]["currency"],
        is_scanning     = prog["active"] and prog["market"] == "US",
        scan_error      = prog.get("error") if not prog["active"] else None,
        restored        = request.args.get("restored") == "1",
    )


def _start_scan_from_request(market: str, view_endpoint: str):
    if _get()["active"]:
        return redirect(url_for(view_endpoint, scanning=1))

    file = request.files.get("file")
    if file and file.filename:
        filename = secure_filename(file.filename)
        ext      = os.path.splitext(filename)[1].lower()
        saved    = os.path.join(UPLOAD_DIR, f"uploaded_vcp_{market.lower()}_tickers{ext}")
        file.save(saved)
        with open(VCP_SOURCE_JSON[market], 'w') as f:
            json.dump({'path': saved, 'name': filename}, f)
        path, name = saved, filename
    elif request.form.get("use_default") == "1":
        path, name = MARKET_CFG[market]["default_csv"], MARKET_CFG[market]["default_label"]
    else:
        path, name, _ = _active_source(market)

    try:
        if not os.path.exists(path):
            raise FileNotFoundError(path)
        tickers = _symbols_from_path(path, market)
    except Exception as e:
        _set(active=False, market=market, stage="error", error=f"Could not read {name}: {e}")
        return redirect(url_for(view_endpoint))

    threading.Thread(target=run_scan, args=(market, tickers), daemon=True).start()
    return redirect(url_for(view_endpoint, scanning=1))


def _clear_source(market: str):
    try:
        if os.path.exists(VCP_SOURCE_JSON[market]):
            os.remove(VCP_SOURCE_JSON[market])
    except OSError:
        pass


@vcp_bp.route("/process-ind", methods=["POST"])
def vcp_process_ind():
    return _start_scan_from_request("IND", "vcp.vcp_ind_view")


@vcp_bp.route("/india/clear-source", methods=["POST"])
def vcp_ind_clear_source():
    _clear_source("IND")
    return redirect(url_for("vcp.vcp_ind_view"))


@vcp_bp.route("/process-us", methods=["POST"])
def vcp_process_us():
    return _start_scan_from_request("US", "vcp.vcp_us_view")


@vcp_bp.route("/us/clear-source", methods=["POST"])
def vcp_us_clear_source():
    _clear_source("US")
    return redirect(url_for("vcp.vcp_us_view"))


@vcp_bp.route("/restore-ind/<snapshot_file>", methods=["POST"])
def vcp_restore_ind(snapshot_file):
    safe      = os.path.basename(snapshot_file)
    snap_path = os.path.join(SNAP_DIR, safe)
    if not os.path.exists(snap_path):
        return redirect(url_for("vcp.vcp_ind_view"))
    try:
        with open(snap_path) as f: payload = json.load(f)
        with open(MARKET_CFG["IND"]["results_json"], 'w') as f: json.dump(payload, f)
    except Exception:
        pass
    return redirect(url_for("vcp.vcp_ind_view", restored=1))


@vcp_bp.route("/restore-us/<snapshot_file>", methods=["POST"])
def vcp_restore_us(snapshot_file):
    safe      = os.path.basename(snapshot_file)
    snap_path = os.path.join(SNAP_DIR, safe)
    if not os.path.exists(snap_path):
        return redirect(url_for("vcp.vcp_us_view"))
    try:
        with open(snap_path) as f: payload = json.load(f)
        with open(MARKET_CFG["US"]["results_json"], 'w') as f: json.dump(payload, f)
    except Exception:
        pass
    return redirect(url_for("vcp.vcp_us_view", restored=1))


@vcp_bp.route("/progress")
def vcp_progress():
    return jsonify(_get())


@vcp_bp.route("/restore/<snapshot_file>", methods=["POST"])
def vcp_restore(snapshot_file):
    market    = request.form.get("market", "IND").upper()
    safe      = os.path.basename(snapshot_file)
    snap_path = os.path.join(SNAP_DIR, safe)
    if not os.path.exists(snap_path):
        return redirect(url_for("vcp.vcp_view", market=market))
    try:
        with open(snap_path) as f: payload = json.load(f)
        with open(MARKET_CFG[market]["results_json"], 'w') as f: json.dump(payload, f)
    except Exception:
        pass
    return redirect(url_for("vcp.vcp_view", market=market, restored=1))


@vcp_bp.route("/export")
def vcp_export():
    market = request.args.get("market", "IND").upper()
    data   = _load_results(market)
    stocks = data.get("stocks", [])
    if not stocks:
        return "No data.", 404
    ts   = datetime.now().strftime("%Y%m%d_%H%M%S")
    tmp  = os.path.join(UPLOAD_DIR, f"tmp_vcp_{market}.csv")
    rows = []
    for st in stocks:
        r = dict(st)
        r["contractions"] = "|".join(str(x) for x in r.get("contractions", []))
        r.pop("status", None); r.pop("trend_score", None)
        rows.append(r)
    first = ["symbol", "setup", "passes_all", "sepa_candidate", "price", "entry", "stop", "risk_pct", "target_3r",
             "pivot", "pct_to_pivot", "rs_rating", "tt_score", "eps_yoy", "rev_yoy", "eps_accel", "fund_pass",
             "n_contractions", "contractions", "vol_dryup", "vol_dry_ratio", "vol_ratio", "base_weeks"]
    dfx = pd.DataFrame(rows)
    dfx = dfx[[c for c in first if c in dfx.columns] + [c for c in dfx.columns if c not in first]]
    dfx.to_csv(tmp, index=False)
    return send_file(tmp, as_attachment=True,
                     download_name=f"VCP_{market}_{ts}.csv")