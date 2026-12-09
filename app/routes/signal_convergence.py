"""
Signal Convergence Blueprint
Routes: /signal-convergence              (main page)
        /api/convergence/scan            POST – build convergence matrix from cached results
        /api/convergence/symbol          GET  – convergence detail for one symbol
        /api/convergence/history         GET  – last 5 scans metadata
        /api/convergence/history/<id>    GET  – one scan's full results
        /api/convergence/export          GET  – CSV download of a scan
        /api/convergence/pullback        POST – pullback quality, SL, T1, T2 per symbol
"""
import os
import json
import re
import uuid
import csv
import io
import math
from datetime import datetime
import pandas as pd
import numpy as np
import yfinance as yf
from flask import Blueprint, render_template, jsonify, request, send_file
from app.services.market_data_cache import ind_cache, us_cache

convergence_bp = Blueprint("convergence", __name__)

_ROOT       = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_UPLOADS    = os.path.join(_ROOT, "uploads")
_HIST_DIR   = os.path.join(_UPLOADS, "signal_convergence")
_HIST_INDEX = os.path.join(_HIST_DIR, "history_index.json")
os.makedirs(_HIST_DIR, exist_ok=True)

# ── Screener registry ─────────────────────────────────────────────────────────
# Each entry: (label, market, json_path, symbol_key)
# symbol_key: field in each result row that holds the ticker
_IND_SCREENERS = [
    ("Volar Stage2 India",     "IND", os.path.join(_UPLOADS, "volar_ind",            "last_volar_results.json"),              "symbol"),
    ("RS/ROC India",           "IND", os.path.join(_UPLOADS, "rs_roc",               "last_rs_roc_results.json"),             "symbol"),
    ("HH/HL India",            "IND", os.path.join(_UPLOADS, "india_hhhl",           "last_india_hhhl_results.json"),         "symbol"),
    ("Stage2 India",           "IND", os.path.join(_UPLOADS, "india_screener",       "last_stage2_india_results.json"),       "symbol"),
    ("IBD SmartSelect India",  "IND", os.path.join(_UPLOADS, "ibd_india",            "last_ibd_india_results.json"),          "symbol"),
    ("Gap/Volume India",       "IND", os.path.join(_UPLOADS, "gap_volume_india",     "last_gap_vol_india_results.json"),      "symbol"),
    ("Adaptive Volar India",   "IND", os.path.join(_UPLOADS, "volar_ind_adaptive",   "volar_results_ind_adaptive.json"),      "symbol"),
    ("Minervini India",        "IND", os.path.join(_UPLOADS, "minervini_ind",        "last_minervini_results.json"),          "symbol"),
    ("VCP India",              "IND", os.path.join(_UPLOADS, "vcp",                  "vcp_ind_results.json"),                 "symbol"),
    ("Rocket India",           "IND", os.path.join(_UPLOADS, "rocket_screener",      "last_rocket_results_IND.json"),         "symbol"),
    ("Momentum Scanner India", "IND", os.path.join(_UPLOADS, "momentum_scanner",     "last_momentum_results.json"),           "symbol"),
    ("Stage2 Launchpad",       "IND", os.path.join(_UPLOADS, "stage2_launchpad",     "last_launchpad_results.json"),          "symbol"),
    # LL/LH India excluded — it screens Stage 3 (bearish breakdown) stocks
    ("Delivery Surge India",   "IND", os.path.join(_UPLOADS, "ind_delivery_surge",   "last_ind_delivery_surge_results.json"), "symbol"),
    ("TechFund India",         "IND", os.path.join(_UPLOADS, "techfund_ind",         "last_techfund_ind_results.json"),       "symbol"),
    ("Quant India",            "IND", os.path.join(_UPLOADS, "quant_screeners",      "last_quant_screeners_results.json"),    "symbol"),
    ("EMA Squeeze India",      "IND", os.path.join(_UPLOADS, "pattern_screener",     "pattern_history.db"),                  "_pattern_db_nse"),
    ("Adaptive RS 4D",         "IND", os.path.join(_UPLOADS, "adaptive_4d",          "last_adaptive_4d_results.json"),       "symbol"),
    ("Qullamaggie India",      "IND", os.path.join(_UPLOADS, "qullamaggie",           "last_q_ind_results.json"),              "symbol"),
    ("Elliott Wave India",     "IND", os.path.join(_UPLOADS, "elliott_wave_screener",  "last_results.json"),                   "symbol"),
]

_US_SCREENERS = [
    ("Volar Stage2 US",        "US",  os.path.join(_UPLOADS, "volar_us",             "last_volar_us_results.json"),           "symbol"),
    ("RS/ROC US",              "US",  os.path.join(_UPLOADS, "rs_roc_us",            "last_rs_roc_us_results.json"),          "symbol"),
    ("HH/HL US",               "US",  os.path.join(_UPLOADS, "us_hhhl",              "last_us_hhhl_results.json"),            "symbol"),
    ("Stage2 US",              "US",  os.path.join(_UPLOADS, "us_screener",          "last_stage2_us_results.json"),          "symbol"),
    ("IBD SmartSelect US",     "US",  os.path.join(_UPLOADS, "ibd_us",               "last_ibd_us_results.json"),             "symbol"),
    ("Gap/Volume US",          "US",  os.path.join(_UPLOADS, "gap_volume",           "last_gap_vol_us_results.json"),         "symbol"),
    ("Adaptive Volar US",      "US",  os.path.join(_UPLOADS, "volar_us_adaptive",    "volar_results_us_adaptive.json"),       "symbol"),
    ("Minervini US",          "US",  os.path.join(_UPLOADS, "minervini_us",         "last_minervini_us_results.json"),       "symbol"),
    ("VCP US",                "US",  os.path.join(_UPLOADS, "vcp",                  "vcp_us_results.json"),                  "symbol"),
    ("Rocket US",             "US",  os.path.join(_UPLOADS, "rocket_screener",      "last_rocket_results_US.json"),          "symbol"),
    ("US Volume Surge",        "US",  os.path.join(_UPLOADS, "us_volume_surge",      "last_us_vol_surge_results.json"),       "symbol"),
    ("TechFund US",            "US",  os.path.join(_UPLOADS, "techfund_us",          "last_techfund_us_results.json"),        "symbol"),
    ("Quant US",               "US",  os.path.join(_UPLOADS, "quant_screeners_us",   "last_quant_us_results.json"),           "symbol"),
    ("EMA Squeeze US",         "US",  os.path.join(_UPLOADS, "pattern_screener",     "pattern_history.db"),                  "_pattern_db_us"),
    ("Qullamaggie US",         "US",  os.path.join(_UPLOADS, "qullamaggie",           "last_q_us_results.json"),               "symbol"),
    ("Elliott Wave US",        "US",  os.path.join(_UPLOADS, "elliott_wave_screener_us", "last_results.json"),                 "symbol"),
]

ALL_SCREENERS = _IND_SCREENERS + _US_SCREENERS


# Result files that also hold lower-quality rows: only full Trend Template passers count
_MIN_RS = 70
_RS_GATED_FILES = {   # file -> RS-percentile field; these files list every stock above their basic filter
    "last_volar_results.json": "rs_percentile",   "last_volar_us_results.json": "rs_percentile",
    "last_rs_roc_results.json": "rs_percentile",  "last_rs_roc_us_results.json": "rs_percentile",
    "last_ibd_india_results.json": "rs_percentile", "last_ibd_us_results.json": "rs_percentile",
    "volar_results_ind_adaptive.json": "rs3_pct", "volar_results_us_adaptive.json": "rs3_pct",
}
_STRICT_FILES = {"last_minervini_results.json", "last_minervini_us_results.json",
                "vcp_ind_results.json", "vcp_us_results.json"}

# ── Helpers ───────────────────────────────────────────────────────────────────
def _normalise_sym(sym: str, market: str) -> str:
    """Return a clean uppercase symbol without .NS suffix for matching."""
    s = str(sym).strip().upper()
    s = re.sub(r'\.NS$', '', s)
    return s


def _load_json(path: str, sym_key: str) -> set:
    """Load a JSON result file and return a set of normalised symbols."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            # Some files wrap results under a key
            if "sections" in data and not (data.get("stocks") or data.get("results")):
                # Quant / Gap-Volume style: several named lists under "sections"
                data = [r for sec in data["sections"].values() if isinstance(sec, list) for r in sec]
            else:
                data = data.get("stocks") or data.get("results") or data.get("data") or []
        fname = os.path.basename(path)
        strict = fname in _STRICT_FILES
        rs_key = _RS_GATED_FILES.get(fname)
        syms = set()
        for row in data:
            if not isinstance(row, dict):
                continue
            if strict and not row.get("passes_all"):
                continue
            if rs_key and float(row.get(rs_key) or 0) < _MIN_RS:
                continue
            raw = row.get(sym_key) or row.get("symbol") or row.get("ticker") or ""
            if raw:
                syms.add(_normalise_sym(raw, ""))
        return syms
    except Exception:
        return set()


def _load_pattern_db(db_path: str, universe_filter: str) -> set:
    """Load latest scan results from pattern_screener SQLite DB."""
    try:
        import sqlite3
        with sqlite3.connect(db_path, check_same_thread=False) as conn:
            row = conn.execute(
                "SELECT results_json, universe FROM scan_history ORDER BY id DESC LIMIT 5"
            ).fetchall()
        syms = set()
        for results_json, universe in row:
            if universe_filter == "_pattern_db_nse" and "NSE" not in universe.upper():
                continue
            if universe_filter == "_pattern_db_us" and "NSE" in universe.upper():
                continue
            data = json.loads(results_json)
            for r in data:
                raw = r.get("ticker") or r.get("symbol") or ""
                if raw:
                    syms.add(_normalise_sym(raw, ""))
            break  # only latest matching scan
        return syms
    except Exception:
        return set()


def _load_screener_symbols(label, market, path, sym_key) -> set:
    if sym_key.startswith("_pattern_db"):
        return _load_pattern_db(path, sym_key)
    return _load_json(path, sym_key)


def _build_convergence(market_filter: str = "ALL"):
    """Return list of {symbol, count, score, screeners[], market} sorted by count desc."""
    screeners = [s for s in ALL_SCREENERS if market_filter == "ALL" or s[1] == market_filter]

    # Load symbols per screener
    per_screener = {}
    available    = []
    for label, market, path, sym_key in screeners:
        syms = _load_screener_symbols(label, market, path, sym_key)
        if syms:
            per_screener[label] = (market, syms)
            available.append(label)

    # Build symbol → screener list map; track market votes for majority assignment
    sym_map: dict[str, dict] = {}
    market_votes: dict[str, dict] = {}  # sym -> {"IND": n, "US": n}
    for label, (market, syms) in per_screener.items():
        for sym in syms:
            if sym not in sym_map:
                sym_map[sym] = {"symbol": sym, "market": market, "screeners": [], "count": 0}
                market_votes[sym] = {"IND": 0, "US": 0}
            market_votes[sym][market] = market_votes[sym].get(market, 0) + 1
            sym_map[sym]["screeners"].append(label)
            sym_map[sym]["count"] += 1

    # Assign market by majority vote (ties → US, since IND screeners are listed first)
    for sym, votes in market_votes.items():
        sym_map[sym]["market"] = "IND" if votes.get("IND", 0) > votes.get("US", 0) else "US"

    # Keep only symbols appearing in ≥2 screeners
    result = [v for v in sym_map.values() if v["count"] >= 2]
    result.sort(key=lambda x: x["count"], reverse=True)
    return result, available


# ── History helpers ───────────────────────────────────────────────────────────
def _load_history_index():
    if os.path.exists(_HIST_INDEX):
        try:
            with open(_HIST_INDEX, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return []


def _save_scan_history(market, available, results):
    scan_id   = uuid.uuid4().hex[:12]
    timestamp = datetime.now().strftime("%d-%b-%Y %H:%M:%S")
    data_file = os.path.join(_HIST_DIR, f"{scan_id}.json")
    with open(data_file, "w", encoding="utf-8") as f:
        json.dump(results, f)

    index = _load_history_index()
    index.insert(0, {
        "id":        scan_id,
        "timestamp": timestamp,
        "market":    market,
        "total":     len(results),
        "available": len(available),
    })
    index = index[:5]  # keep last 5
    with open(_HIST_INDEX, "w", encoding="utf-8") as f:
        json.dump(index, f)
    return scan_id, timestamp


def _load_scan_results(scan_id):
    data_file = os.path.join(_HIST_DIR, f"{scan_id}.json")
    if not os.path.exists(data_file):
        return None
    with open(data_file, encoding="utf-8") as f:
        return json.load(f)


# ── RS computation ────────────────────────────────────────────────────────────
_IND_BENCH = "^CRSLDX"
_US_BENCH  = "^GSPC"
_LOOKBACK  = 63  # ~3 months of trading days
ATR_SL_MULT = {"IND": 1.5, "US": 2.0}   # stop distance in ATRs, per market
MAX_SL_PCT  = 8.0   # never risk more than 8% below price


def _get_close_from_cache(symbol, market):
    """Fetch Close series from shared cache. Returns pd.Series or None."""
    try:
        cache = ind_cache if market == "IND" else us_cache
        ticker = f"{symbol}.NS" if market == "IND" else symbol
        df = cache.get_price_history(ticker)
        if df is None or df.empty:
            return None
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        if 'Close' not in df.columns:
            return None
        close = df['Close'].dropna()
        if hasattr(close.index, 'tz') and close.index.tz is not None:
            close.index = close.index.tz_localize(None)
        return close
    except Exception:
        return None


def _get_ohlcv_from_cache(symbol, market):
    """Fetch full OHLCV DataFrame from shared cache. Returns DataFrame or None."""
    try:
        cache = ind_cache if market == "IND" else us_cache
        ticker = f"{symbol}.NS" if market == "IND" else symbol
        df = cache.get_price_history(ticker)
        if df is None or df.empty:
            return None
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        for col in ('Close', 'High', 'Low', 'Volume'):
            if col not in df.columns:
                return None
        if hasattr(df.index, 'tz') and df.index.tz is not None:
            df.index = df.index.tz_localize(None)
        return df
    except Exception:
        return None


def _compute_rs_batch(items):
    """
    items: list of {"symbol": str, "market": "IND"|"US"}
    Returns dict {symbol: rs_value} where rs=100 means in-line with index,
    >100 outperforming, <100 underperforming.
    Uses shared cache (ind_cache/us_cache) per symbol to avoid bulk-fetch failures.
    """
    rs_map = {}

    for market, bench_sym in [("IND", _IND_BENCH), ("US", _US_BENCH)]:
        syms = [it["symbol"] for it in items if it["market"] == market]
        if not syms:
            continue

        # Fetch benchmark once via yfinance (benchmark not in stock cache)
        try:
            bench_df = yf.download(bench_sym, period="6mo", interval="1d",
                                   auto_adjust=True, progress=False)
            if bench_df.empty:
                continue
            if isinstance(bench_df.columns, pd.MultiIndex):
                bench_df.columns = bench_df.columns.get_level_values(0)
            bench_close = bench_df['Close'].dropna()
            if hasattr(bench_close.index, 'tz') and bench_close.index.tz is not None:
                bench_close.index = bench_close.index.tz_localize(None)
            lb = min(_LOOKBACK, len(bench_close) - 1)
            if lb < 10:
                continue
            bench_ret = (bench_close.iloc[-1] / bench_close.iloc[-lb]) - 1
        except Exception:
            continue

        # Per-symbol RS computation — isolated so one bad ticker doesn't block others
        for sym in syms:
            try:
                col = _get_close_from_cache(sym, market)
                if col is None or len(col) < lb:
                    continue
                # Align to same date range as benchmark
                col = col.reindex(bench_close.index[-lb:], method='ffill').dropna()
                if len(col) < lb // 2:
                    continue
                stock_ret = (col.iloc[-1] / col.iloc[0]) - 1
                if bench_ret == 0:
                    rs = 100.0
                else:
                    rs = round((1 + stock_ret) / (1 + bench_ret) * 100, 1)
                rs_map[sym] = rs
            except Exception:
                continue

    return rs_map


# ── Pullback quality + SL/Target computation ─────────────────────────────────
def _compute_pullback_sl_targets(items):
    """
    items: list of {"symbol": str, "market": "IND"|"US"}
    Returns dict {symbol: {sl, t1, t2, depth_pct, rs_5d_dir, vol_contracting, above_ema20, badge, price}}
    badge: "Breakout Setup" | "Strong Pullback" | "Normal Pullback" | "Losing Strength"
    Uses shared cache per symbol — one bad ticker never blocks others.
    """
    result = {}

    for market, bench_sym in [("IND", _IND_BENCH), ("US", _US_BENCH)]:
        syms = [it["symbol"] for it in items if it["market"] == market]
        if not syms:
            continue

        # Fetch benchmark 5d return once
        bench_ret_5d = 0.0
        try:
            bdf = yf.download(bench_sym, period="1mo", interval="1d",
                              auto_adjust=True, progress=False)
            if not bdf.empty:
                if isinstance(bdf.columns, pd.MultiIndex):
                    bdf.columns = bdf.columns.get_level_values(0)
                bc = bdf['Close'].dropna()
                if len(bc) >= 6:
                    bench_ret_5d = float(bc.iloc[-1] / bc.iloc[-6] - 1)
        except Exception:
            pass

        # Per-symbol computation — isolated so one bad ticker doesn't block others
        for sym in syms:
            try:
                df = _get_ohlcv_from_cache(sym, market)
                if df is None or len(df) < 20:
                    continue

                c = df['Close'].dropna()
                h = df['High'].reindex(c.index).dropna()
                l = df['Low'].reindex(c.index).dropna()
                v = df['Volume'].reindex(c.index).fillna(0)

                if len(c) < 20:
                    continue

                price = float(c.iloc[-1])

                # ATR(14)
                prev_c = c.shift(1)
                tr_df  = pd.concat([h - l,
                                    (h - prev_c).abs(),
                                    (l - prev_c).abs()], axis=1)
                atr_val = tr_df.max(axis=1).ewm(alpha=1 / 14, adjust=False).mean().iloc[-1]   # Wilder ATR(14)
                atr = float(atr_val) if not pd.isna(atr_val) else price * 0.02

                # 20-day high & low, EMA20
                high_20d = float(h.iloc[-20:].max())
                low_10d  = float(l.iloc[-10:].min())
                ema20    = float(c.ewm(span=20, adjust=False).mean().iloc[-1])

                # Pullback depth from recent high
                depth_pct = (high_20d - price) / high_20d * 100 if high_20d > 0 else 0.0

                # 5-day RS direction vs benchmark
                stock_ret_5d = float(c.iloc[-1] / c.iloc[-6] - 1) if len(c) >= 6 else 0.0
                rs_5d_dir    = stock_ret_5d - bench_ret_5d

                # Volume trend: last 3 days vs prior 7 days
                vol_3d = float(v.iloc[-3:].mean()) if len(v) >= 3 else 0.0
                vol_7d = float(v.iloc[-10:-3].mean()) if len(v) >= 10 else vol_3d
                vol_contracting = vol_3d < vol_7d * 0.85 if vol_7d > 0 else False

                above_ema20 = price > ema20

                # SL: the LOWER of the 10-day low (structure) and price - 2xATR (noise buffer),
                # but never more than MAX_SL_PCT below price. So the stop is never tighter than
                # 2xATR of normal daily noise and never wider than the 8% risk limit.
                sl_struct = low_10d
                sl_atr    = price - ATR_SL_MULT[market] * atr
                sl_cap    = price * (1 - MAX_SL_PCT / 100)
                sl_raw    = min(sl_struct, sl_atr)
                if sl_raw >= sl_cap:
                    sl = sl_raw
                    sl_basis = f"{ATR_SL_MULT[market]:g}xATR" if sl_atr <= sl_struct else "10d low"
                else:
                    sl = sl_cap
                    sl_basis = "8% cap"
                sl   = round(sl, 2)
                risk = price - sl
                if risk <= 0:
                    risk = atr  # defensive fallback

                t1 = round(price + 1.5 * risk, 2)
                t2 = round(price + 3.0 * risk, 2)

                # Badge logic
                if depth_pct < 2 and rs_5d_dir >= 0:
                    badge = "Breakout Setup"
                elif depth_pct <= 8 and rs_5d_dir >= 0 and vol_contracting and above_ema20:
                    badge = "Strong Pullback"
                elif depth_pct <= 15 and rs_5d_dir >= -0.02:
                    badge = "Normal Pullback"
                else:
                    badge = "Losing Strength"

                result[sym] = {
                    "price":           round(price, 2),
                    "sl":              sl,
                    "sl_basis":        sl_basis,
                    "risk_pct":        round(risk / price * 100, 1) if price > 0 else None,
                    "t1":              t1,
                    "t2":              t2,
                    "depth_pct":       round(depth_pct, 1),
                    "rs_5d_dir":       round(rs_5d_dir * 100, 2),
                    "vol_contracting": vol_contracting,
                    "above_ema20":     above_ema20,
                    "badge":           badge,
                }
            except Exception:
                continue

    return result


# ── Routes ────────────────────────────────────────────────────────────────────
@convergence_bp.route("/signal-convergence")
def signal_convergence_view():
    # Legacy redirect → India page
    from flask import redirect, url_for
    return redirect(url_for("convergence.signal_convergence_india_view"))


@convergence_bp.route("/signal-convergence-india")
def signal_convergence_india_view():
    screener_labels = [s[0] for s in _IND_SCREENERS]
    return render_template("signal_convergence_india.html",
                           screener_labels=screener_labels)


@convergence_bp.route("/signal-convergence-us")
def signal_convergence_us_view():
    screener_labels = [s[0] for s in _US_SCREENERS]
    return render_template("signal_convergence_us.html",
                           screener_labels=screener_labels)


@convergence_bp.route("/api/convergence/scan", methods=["POST"])
def convergence_scan():
    market = request.get_json(force=True, silent=True) or {}
    market = market.get("market", "ALL").upper()
    if market not in ("ALL", "IND", "US"):
        market = "ALL"
    results, available = _build_convergence(market)
    scan_id, timestamp = _save_scan_history(market, available, results)
    return jsonify({
        "results":   results,
        "available": available,
        "total":     len(results),
        "market":    market,
        "scan_id":   scan_id,
        "timestamp": timestamp,
    })


@convergence_bp.route("/api/convergence/history")
def convergence_history():
    return jsonify(_load_history_index())


@convergence_bp.route("/api/convergence/history/<scan_id>")
def convergence_history_detail(scan_id):
    results = _load_scan_results(scan_id)
    if results is None:
        return jsonify({"error": "Scan not found"}), 404
    return jsonify(results)


@convergence_bp.route("/api/convergence/rs", methods=["POST"])
def convergence_rs():
    """Compute RS vs benchmark for a list of symbols. Called async from the UI after results load."""
    body  = request.get_json(force=True, silent=True) or {}
    items = body.get("symbols", [])
    if not items:
        return jsonify({}), 400
    rs_map = _compute_rs_batch(items)
    return jsonify(rs_map)


@convergence_bp.route("/api/convergence/export/<scan_id>")
def convergence_export(scan_id):
    results = _load_scan_results(scan_id)
    if not results:
        return "No data found", 404

    items = [{"symbol": r["symbol"], "market": r["market"]} for r in results]
    try:
        rs_map = _compute_rs_batch(items)
    except Exception:
        rs_map = {}
    try:
        pb_map = _compute_pullback_sl_targets(items)
    except Exception:
        pb_map = {}

    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=["symbol", "market", "count", "rs_vs_index", "pullback", "sl", "t1", "t2", "screeners"])
    writer.writeheader()
    for r in results:
        sym = r.get("symbol", "")
        pb  = pb_map.get(sym, {})
        writer.writerow({
            "symbol":      sym,
            "market":      r.get("market", ""),
            "count":       r.get("count", 0),
            "rs_vs_index": rs_map.get(sym, ""),
            "pullback":    pb.get("badge", ""),
            "sl":          pb.get("sl", ""),
            "t1":          pb.get("t1", ""),
            "t2":          pb.get("t2", ""),
            "screeners":   "; ".join(r.get("screeners", [])),
        })
    buf.seek(0)
    return send_file(
        io.BytesIO(buf.getvalue().encode()),
        mimetype="text/csv",
        as_attachment=True,
        download_name=f"convergence_{scan_id}.csv",
    )


@convergence_bp.route("/api/convergence/pullback", methods=["POST"])
def convergence_pullback():
    """Compute pullback quality, SL, T1, T2 for a list of symbols. Called async from the UI."""
    body  = request.get_json(force=True, silent=True) or {}
    items = body.get("symbols", [])
    if not items:
        return jsonify({}), 400
    pb_map = _compute_pullback_sl_targets(items)
    return jsonify(pb_map)


@convergence_bp.route("/api/convergence/symbol")
def convergence_symbol():
    sym    = request.args.get("symbol", "").strip().upper()
    sym    = re.sub(r'\.NS$', '', sym)
    if not sym:
        return jsonify({"error": "No symbol provided"}), 400

    found_in = []
    for label, market, path, sym_key in ALL_SCREENERS:
        syms = _load_screener_symbols(label, market, path, sym_key)
        if sym in syms:
            found_in.append({"screener": label, "market": market})

    return jsonify({
        "symbol":   sym,
        "count":    len(found_in),
        "screeners": found_in,
    })
