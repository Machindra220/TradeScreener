"""
EMA Squeeze Breakout Pattern Screener Blueprint
Uses the shared market_data_cache (same SQLite DBs as volar stage2 screeners)
so price data is never re-fetched if it was already pulled today.

Routes:
  /pattern-screener              (legacy combined page — kept for compatibility)
  /pattern-screener-ind          India page
  /pattern-screener-us           US page
  /api/pattern/scan              POST – start async scan
  /api/pattern/progress          GET  – poll progress
  /api/pattern/results           GET  – latest results JSON
  /api/pattern/history           GET  – last N scans per market
  /api/pattern/history/<id>      GET  – one scan's results
  /api/pattern/export            GET  – CSV download
"""
import io
import os
import json
import math
import sqlite3
import threading
import warnings
from datetime import datetime

import pandas as pd
import yfinance as yf
from flask import Blueprint, render_template, jsonify, request, send_file

from app.services.market_data_cache import (
    get_price_history_bulk,   # IND convenience shim
    us_cache,                 # US MarketCache instance
    latest_bar_date,
)

warnings.filterwarnings("ignore")

pattern_bp = Blueprint("pattern", __name__)

# ── Paths ─────────────────────────────────────────────────────────────────────
_PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
_UPLOAD       = os.path.join(_PROJECT_ROOT, 'uploads', 'pattern_screener')
_DATA_DIR     = os.path.join(_PROJECT_ROOT, 'data')
_DB           = os.path.join(_UPLOAD, 'pattern_history.db')
os.makedirs(_UPLOAD, exist_ok=True)

# ── Database ──────────────────────────────────────────────────────────────────
def _conn():
    return sqlite3.connect(_DB, check_same_thread=False)


def _init():
    with _conn() as c:
        c.execute("""
            CREATE TABLE IF NOT EXISTS scan_history (
                id               INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp        TEXT    NOT NULL,
                universe         TEXT    NOT NULL,
                market           TEXT    NOT NULL DEFAULT 'US',
                total_processed  INTEGER NOT NULL DEFAULT 0,
                passed_count     INTEGER NOT NULL DEFAULT 0,
                params_summary   TEXT,
                price_data_asof  TEXT,
                cache_hits       INTEGER DEFAULT 0,
                yf_fetches       INTEGER DEFAULT 0,
                results_json     TEXT
            )
        """)
        # migrate older DBs
        existing = {r[1] for r in c.execute("PRAGMA table_info(scan_history)")}
        for col, defn in [
            ("market",          "TEXT NOT NULL DEFAULT 'US'"),
            ("price_data_asof", "TEXT"),
            ("cache_hits",      "INTEGER DEFAULT 0"),
            ("yf_fetches",      "INTEGER DEFAULT 0"),
        ]:
            if col not in existing:
                c.execute(f"ALTER TABLE scan_history ADD COLUMN {col} {defn}")

        c.execute("""
            CREATE TABLE IF NOT EXISTS saved_params (
                market TEXT PRIMARY KEY,
                params_json TEXT NOT NULL
            )
        """)


_init()


def _save_scan(universe, market, total, passed, params_summary,
               price_data_asof, cache_hits, yf_fetches, results):
    rjson = json.dumps(results)
    with _conn() as c:
        c.execute(
            "INSERT INTO scan_history "
            "(timestamp,universe,market,total_processed,passed_count,"
            "params_summary,price_data_asof,cache_hits,yf_fetches,results_json) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
             universe, market, total, passed,
             params_summary, price_data_asof, cache_hits, yf_fetches, rjson),
        )
        c.execute("""
            DELETE FROM scan_history WHERE id NOT IN (
                SELECT id FROM scan_history WHERE market=? ORDER BY id DESC LIMIT 5
            ) AND market=?
        """, (market, market))


def _load_history(market=None):
    with _conn() as c:
        if market:
            rows = c.execute(
                "SELECT id,timestamp,universe,total_processed,passed_count,"
                "params_summary,price_data_asof,cache_hits,yf_fetches "
                "FROM scan_history WHERE market=? ORDER BY id DESC LIMIT 5",
                (market,)
            ).fetchall()
        else:
            rows = c.execute(
                "SELECT id,timestamp,universe,total_processed,passed_count,"
                "params_summary,price_data_asof,cache_hits,yf_fetches "
                "FROM scan_history ORDER BY id DESC LIMIT 5"
            ).fetchall()
    return [
        {"id": r[0], "timestamp": r[1], "universe": r[2],
         "total": r[3], "passed": r[4], "params": r[5],
         "price_data_asof": r[6], "cache_hits": r[7], "yf_fetches": r[8]}
        for r in rows
    ]


def _load_scan_results(scan_id):
    with _conn() as c:
        row = c.execute(
            "SELECT results_json FROM scan_history WHERE id=?", (scan_id,)
        ).fetchone()
    return json.loads(row[0]) if row else []


def _save_params(market, params):
    with _conn() as c:
        c.execute(
            "INSERT OR REPLACE INTO saved_params (market, params_json) VALUES (?,?)",
            (market, json.dumps(params))
        )


def _load_params(market):
    defaults = {
        "comp_pct": 4.0,
        "lookback": 25,
        "max_bars_since": 10,
        "max_ext_pct": 10.0,
        "max_tickers": 500,
    }
    with _conn() as c:
        row = c.execute(
            "SELECT params_json FROM saved_params WHERE market=?", (market,)
        ).fetchone()
    if row:
        try:
            return {**defaults, **json.loads(row[0])}
        except Exception:
            pass
    return defaults


def _load_last_scan_meta(market):
    with _conn() as c:
        row = c.execute(
            "SELECT timestamp,universe,total_processed,passed_count,params_summary,"
            "price_data_asof,cache_hits,yf_fetches "
            "FROM scan_history WHERE market=? ORDER BY id DESC LIMIT 1",
            (market,)
        ).fetchone()
    if row:
        return {
            "last_run": row[0], "universe": row[1],
            "total": row[2], "passed": row[3], "params": row[4],
            "price_data_asof": row[5], "cache_hits": row[6], "yf_fetches": row[7],
        }
    return {}


# ── Ticker loaders ────────────────────────────────────────────────────────────
def _load_nifty500():
    try:
        try:
            df = pd.read_csv(os.path.join(_DATA_DIR, "nifty_500.csv"), encoding="utf-8-sig")
        except Exception:
            df = pd.read_csv(os.path.join(_DATA_DIR, "nifty_500.csv"), encoding="latin-1")
        df.columns = [c.lstrip('﻿').strip() for c in df.columns]
        col = df.columns[0]
        return [s.strip() + ".NS" for s in df[col].dropna() if str(s).strip()]
    except Exception:
        return ["RELIANCE.NS", "TCS.NS", "HDFCBANK.NS", "INFY.NS", "ICICIBANK.NS"]


def _load_sp500():
    try:
        df = pd.read_csv(os.path.join(_DATA_DIR, "sp500.csv"), encoding='latin-1')
        col = "symbol" if "symbol" in df.columns else df.columns[0]
        return [str(s).strip().replace(".", "-") for s in df[col].dropna() if str(s).strip()]
    except Exception:
        return ["AAPL", "MSFT", "NVDA", "GOOGL", "META"]


# ── DataFrame normalisation (same as volar_us screener) ──────────────────────
def _normalise_df(df, sym=None):
    if df is None or df.empty:
        return None
    cols = df.columns
    if isinstance(cols, pd.MultiIndex) or (len(cols) > 0 and isinstance(cols[0], tuple)):
        if sym is not None:
            for cand in [sym, sym.replace('-', '.'), sym.upper()]:
                try:
                    sliced = df.xs(cand, axis=1, level=1)
                    sliced.columns = [c.title() for c in sliced.columns]
                    return sliced
                except KeyError:
                    pass
        flat_cols = {}
        for c in cols:
            field = c[0] if isinstance(c, tuple) else c
            if field.lower() in ('open', 'high', 'low', 'close', 'volume'):
                flat_cols[c] = field.title()
        if flat_cols:
            df = df[list(flat_cols.keys())].copy()
            df.columns = list(flat_cols.values())
            return df
        return None
    df = df.copy()
    df.columns = [c.title() if isinstance(c, str) and
                  c.lower() in ('open', 'high', 'low', 'close', 'volume')
                  else c for c in df.columns]
    return df


# ── EMA & pattern ─────────────────────────────────────────────────────────────
def _ema(series, period):
    return series.ewm(span=period, adjust=False).mean()


def _finite(value):
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _rs_vs_benchmark(stock_close, bench_close, rs_bars=63):
    try:
        if len(stock_close) < rs_bars or len(bench_close) < rs_bars:
            return None
        s_ret = float(stock_close.iloc[-1]) / float(stock_close.iloc[-rs_bars]) - 1
        b_ret = float(bench_close.iloc[-1]) / float(bench_close.iloc[-rs_bars]) - 1
        return _finite(round((1 + s_ret) / (1 + b_ret) * 100, 1))
    except Exception:
        return None


def detect_squeeze_breakout(hist, params):
    """Returns (matched, metrics) from a normalised DataFrame."""
    c = hist["Close"]
    v = hist["Volume"]
    if len(c) < 210:
        return False, {}

    e10  = _ema(c, 10)
    e20  = _ema(c, 20)
    e50  = _ema(c, 50)
    e200 = _ema(c, 200)

    price    = float(c.iloc[-1])
    cur_e10  = float(e10.iloc[-1])
    cur_e20  = float(e20.iloc[-1])
    cur_e50  = float(e50.iloc[-1])
    cur_e200 = float(e200.iloc[-1])

    if price < cur_e200 or cur_e50 < cur_e200:
        return False, {}

    lookback = int(params.get("lookback", 40))
    ema_mat  = pd.concat([e10, e20, e50], axis=1)
    ema_mat.columns = ["e10", "e20", "e50"]
    ema_mat["spread_pct"] = (
        (ema_mat.max(axis=1) - ema_mat.min(axis=1)) / ema_mat["e50"] * 100
    )
    window     = ema_mat["spread_pct"].iloc[-lookback:]
    min_spread = float(window.min())
    comp_pct   = float(params.get("comp_pct", 2.5))

    if min_spread > comp_pct:
        return False, {}

    squeeze_pos = int(window.values.argmin())
    bars_since  = len(window) - 1 - squeeze_pos
    max_bars    = int(params.get("max_bars_since", 25))

    if bars_since > max_bars:
        return False, {}

    if price < cur_e10 or price < cur_e20 or price < cur_e50:
        return False, {}

    ext_pct = (price - cur_e50) / cur_e50 * 100
    max_ext = float(params.get("max_ext_pct", 20.0))
    if ext_pct > max_ext:
        return False, {}

    avg_vol    = float(v.iloc[-50:-1].mean()) if len(v) > 50 else float(v.mean())
    recent_vol = float(v.iloc[-5:].mean())
    vol_ratio  = round(recent_vol / avg_vol, 2) if avg_vol > 0 else 1.0

    score = round(
        (comp_pct - min_spread) * 20
        + max(0, max_bars - bars_since) * 1.5
        + min(vol_ratio, 3.0) * 5,
        1,
    )

    return True, {
        "min_spread_pct":     round(min_spread, 2),
        "cur_spread_pct":     round(float(ema_mat["spread_pct"].iloc[-1]), 2),
        "bars_since_squeeze": int(bars_since),
        "ext_from_50ema":     round(ext_pct, 2),
        "vol_ratio":          vol_ratio,
        "score":              score,
    }


# ── Async scan state ──────────────────────────────────────────────────────────
_state = {
    "running":        False,
    "pct":            0,
    "msg":            "Idle",
    "results":        [],
    "total":          0,
    "passed":         0,
    "universe":       "",
    "market":         "US",
    "params":         "",
    "price_data_asof": None,
    "cache_hits":     0,
    "yf_fetches":     0,
    "error":          None,
}
_lock = threading.Lock()


def _set(key, val):
    with _lock:
        _state[key] = val


def _run_scan(tickers, universe, market, params, source_label):
    _set("running", True)
    _set("pct", 0)
    _set("msg", "Fetching price data from cache…")
    _set("results", [])
    _set("passed", 0)
    _set("error", None)
    _set("universe", universe)
    _set("market", market)
    _set("price_data_asof", None)
    _set("cache_hits", 0)
    _set("yf_fetches", 0)

    n = len(tickers)

    # ── Step 1: fetch all price data via shared cache ──────────────────────
    def _progress(idx, total, sym):
        pct = int(idx / max(total, 1) * 60)   # cache fetch = 0–60%
        with _lock:
            _state["pct"] = pct
            _state["msg"] = f"Loading cache… {idx}/{total}"

    if market == "INDIA":
        price_data, report = get_price_history_bulk(
            tickers, interval="1d", lookback_days=600,
            progress_callback=_progress,
        )
        # Fetch benchmark from cache too
        bench_data, _ = get_price_history_bulk(
            ["^NSEI"], interval="1d", lookback_days=600,
            progress_callback=lambda *a: None,
        )
        bench_df_raw = bench_data.get("^NSEI")
    else:
        price_data, report = us_cache.get_price_history_bulk(
            tickers, interval="1d", lookback_days=600,
            progress_callback=_progress,
        )
        bench_data, _ = us_cache.get_price_history_bulk(
            ["^GSPC"], interval="1d", lookback_days=600,
            progress_callback=lambda *a: None,
        )
        bench_df_raw = bench_data.get("^GSPC")

    cache_hits = report.get("from_cache", 0)
    yf_fetches = report.get("fetched", 0)
    _set("cache_hits", cache_hits)
    _set("yf_fetches", yf_fetches)

    # Normalise benchmark
    bench_sym = "^NSEI" if market == "INDIA" else "^GSPC"
    bench_df = _normalise_df(bench_df_raw, bench_sym)
    bench_close = bench_df["Close"] if (bench_df is not None and "Close" in bench_df.columns) else None

    # ── Step 2: screen each symbol ──────────────────────────────────────────
    rows = []
    processed = 0
    for sym, raw_df in price_data.items():
        processed += 1
        pct = 60 + int(processed / max(n, 1) * 40)   # screening = 60–100%
        with _lock:
            _state["pct"] = pct
            _state["msg"] = f"Screening {sym} ({processed}/{n})"
        try:
            hist = _normalise_df(raw_df, sym)
            if hist is None or hist.empty or "Close" not in hist.columns:
                continue
            hist = hist.dropna(subset=["Close"])
            if len(hist) < 210:
                continue
            # Volume liquidity filter — skip illiquid stocks (20-day avg vol < 50k)
            if "Volume" in hist.columns:
                _avg_vol20 = float(hist["Volume"].tail(20).mean())
                if _avg_vol20 < 50_000:
                    continue
            matched, metrics = detect_squeeze_breakout(hist, params)
            if not matched:
                continue

            price      = round(float(hist["Close"].iloc[-1]), 2)
            prev_close = float(hist["Close"].iloc[-2]) if len(hist) >= 2 else price
            day_chg    = round((price / prev_close - 1) * 100, 2) if prev_close else 0.0
            hi52       = float(hist["Close"].tail(252).max())
            dist_hi    = round((hi52 - price) / hi52 * 100, 2) if hi52 else None

            rs_val = _rs_vs_benchmark(hist["Close"], bench_close) if bench_close is not None else None

            rows.append({
                "ticker":         sym,
                "price":          _finite(price),
                "day_chg":        _finite(day_chg),
                "dist_52wh":      _finite(dist_hi),
                "score":          _finite(metrics["score"]) or 0.0,
                "squeeze_pct":    _finite(metrics["min_spread_pct"]),
                "bars_since_sqz": metrics["bars_since_squeeze"],
                "ext_50ema":      _finite(metrics["ext_from_50ema"]),
                "vol_ratio":      _finite(metrics["vol_ratio"]),
                "rs":             rs_val,
            })
        except Exception:
            continue

    rows.sort(key=lambda r: r["score"], reverse=True)

    # RS percentile within matched set
    rs_vals = [r["rs"] for r in rows if r["rs"] is not None]
    for r in rows:
        if r["rs"] is not None and rs_vals:
            rank = sum(1 for v in rs_vals if v <= r["rs"])
            r["rs_pctile"] = round(rank / len(rs_vals) * 100)
        else:
            r["rs_pctile"] = None

    # Best setup flag
    for r in rows:
        r["is_best"] = bool(
            (r["rs_pctile"] or 0) >= 70
            and r["score"] >= 40
            and r["ext_50ema"] <= 10.0
            and r["vol_ratio"] >= 1.2
            and r["bars_since_sqz"] <= 15
        )

    # Price data as-of date
    price_data_asof = latest_bar_date(
        {k: _normalise_df(v, k) for k, v in price_data.items() if v is not None}
    )

    params_str = (
        f"Spread≤{params['comp_pct']}% | Lookback={params['lookback']}bars | "
        f"MaxSinceSqz={params['max_bars_since']}bars | Ext≤{params['max_ext_pct']}%"
    )

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _lock:
        _state["results"]         = rows
        _state["passed"]          = len(rows)
        _state["total"]           = n
        _state["pct"]             = 100
        _state["msg"]             = f"Done — {len(rows)} matches found"
        _state["running"]         = False
        _state["params"]          = params_str
        _state["price_data_asof"] = price_data_asof
        _state["last_run"]        = now_str
        _state["universe"]        = universe
        _state["cache_hits"]      = cache_hits
        _state["yf_fetches"]      = yf_fetches
        _state["market"]          = market

    _save_scan(
        universe, market, n, len(rows), params_str,
        price_data_asof, cache_hits, yf_fetches, rows,
    )
    _save_params(market, params)


# ── Routes ─────────────────────────────────────────────────────────────────────
@pattern_bp.route("/pattern-screener")
def pattern_screener_view():
    with _lock:
        is_scanning = _state.get("running", False)
    return render_template("pattern_screener.html", is_scanning=is_scanning)


@pattern_bp.route("/pattern-screener-ind")
def pattern_screener_ind():
    with _lock:
        is_scanning = _state.get("running", False) and _state.get("market") == "INDIA"
    meta    = _load_last_scan_meta("INDIA")
    params  = _load_params("INDIA")
    history = _load_history("INDIA")
    last_results = _load_scan_results(history[0]["id"]) if history else []
    return render_template(
        "pattern_screener_ind.html",
        is_scanning=is_scanning,
        last_run=meta.get("last_run", "N/A"),
        source_name=meta.get("universe", "Nifty 500 Default (nifty_500.csv)"),
        benchmark_label="Nifty 50 (^NSEI)",
        scanned_count=meta.get("total"),
        passed_count=meta.get("passed"),
        params_summary=meta.get("params", ""),
        price_data_asof=meta.get("price_data_asof"),
        cache_hits=meta.get("cache_hits", 0),
        yf_fetches=meta.get("yf_fetches", 0),
        saved_params=params,
        history=history,
        initial_results=last_results,
    )


@pattern_bp.route("/pattern-screener-us")
def pattern_screener_us():
    with _lock:
        is_scanning = _state.get("running", False) and _state.get("market") == "US"
    meta    = _load_last_scan_meta("US")
    params  = _load_params("US")
    history = _load_history("US")
    last_results = _load_scan_results(history[0]["id"]) if history else []
    return render_template(
        "pattern_screener_us.html",
        is_scanning=is_scanning,
        last_run=meta.get("last_run", "N/A"),
        source_name=meta.get("universe", "S&P 500 Default (sp500.csv)"),
        benchmark_label="S&P 500 (^GSPC)",
        scanned_count=meta.get("total"),
        passed_count=meta.get("passed"),
        params_summary=meta.get("params", ""),
        price_data_asof=meta.get("price_data_asof"),
        cache_hits=meta.get("cache_hits", 0),
        yf_fetches=meta.get("yf_fetches", 0),
        saved_params=params,
        history=history,
        initial_results=last_results,
    )


def _parse_custom_tickers(file_storage, market: str) -> list[str] | None:
    """Parse an uploaded CSV/Excel into a ticker list for the pattern screener."""
    if not file_storage or not file_storage.filename:
        return None
    from werkzeug.utils import secure_filename
    fname = secure_filename(file_storage.filename).lower()
    try:
        if fname.endswith('.csv'):
            try:
                df = pd.read_csv(file_storage, encoding='utf-8-sig')
            except Exception:
                df = pd.read_csv(file_storage, encoding='latin-1')
        elif fname.endswith(('.xlsx', '.xls')):
            df = pd.read_excel(file_storage)
        else:
            return None
        df.columns = [c.lstrip('﻿').strip() for c in df.columns]
        cols = {c.lower().strip(): c for c in df.columns}
        col  = next((cols[k] for k in ('symbol', 'ticker', 'symbols') if k in cols), df.columns[0])
        suffix = ".NS" if market == "INDIA" else ""
        out = []
        for val in df[col].dropna():
            raw = str(val).strip().upper().replace('.NS', '').replace('.BSE', '').replace('.', '-')
            if raw and raw not in ('SYMBOL', 'TICKER', 'N/A', 'NAN'):
                out.append(raw + suffix)
        return out or None
    except Exception as e:
        print(f"[Pattern] _parse_custom_tickers error: {e}")
        return None


@pattern_bp.route("/api/pattern/scan", methods=["POST"])
def start_scan():
    with _lock:
        if _state["running"]:
            return jsonify({"error": "Scan already running"}), 409

    # Support both JSON and multipart/form-data (file upload)
    if request.content_type and 'application/json' in request.content_type:
        d = request.get_json(force=True) or {}
        file_storage = None
    else:
        d = request.form
        file_storage = request.files.get("file")

    universe = d.get("universe", "sp500")
    market   = d.get("market", "US").upper()
    max_t    = int(d.get("max_tickers", 500))
    params   = {
        "comp_pct":       float(d.get("comp_pct",       2.5)),
        "lookback":       int(d.get("lookback",          40)),
        "max_bars_since": int(d.get("max_bars_since",    20)),
        "max_ext_pct":    float(d.get("max_ext_pct",     20.0)),
    }

    custom_tickers = _parse_custom_tickers(file_storage, market) if file_storage else None

    if custom_tickers:
        tickers = custom_tickers[:max_t]
        label   = f"Custom Upload ({len(tickers)} tickers)"
    elif universe == "nifty500" or market == "INDIA":
        tickers = _load_nifty500()[:max_t]
        label   = "Nifty 500 Default (nifty_500.csv)"
        market  = "INDIA"
    else:
        tickers = _load_sp500()[:max_t]
        label   = "S&P 500 Default (sp500.csv)"
        market  = "US"

    if not tickers:
        return jsonify({"error": "No tickers provided"}), 400

    t = threading.Thread(
        target=_run_scan,
        args=(tickers, label, market, params, label),
        daemon=True,
    )
    t.start()
    return jsonify({"started": True, "total": len(tickers)})


@pattern_bp.route("/api/pattern/suite-run", methods=["POST"])
def suite_run():
    """Form-compatible POST for the Daily Scan Suite."""
    with _lock:
        if _state["running"]:
            return jsonify({"error": "Scan already running"}), 409
    universe = request.form.get("universe", "sp500")
    max_t    = int(request.form.get("max_tickers", 500))
    params   = {
        "comp_pct":       float(request.form.get("comp_pct",       2.5)),
        "lookback":       int(request.form.get("lookback",          40)),
        "max_bars_since": int(request.form.get("max_bars_since",    20)),
        "max_ext_pct":    float(request.form.get("max_ext_pct",     20.0)),
    }
    if universe == "nifty500":
        tickers, label, market = _load_nifty500()[:max_t], "Nifty 500 Default (nifty_500.csv)", "INDIA"
    else:
        tickers, label, market = _load_sp500()[:max_t], "S&P 500 Default (sp500.csv)", "US"

    if not tickers:
        return jsonify({"error": "No tickers"}), 400

    threading.Thread(
        target=_run_scan, args=(tickers, label, market, params, label), daemon=True
    ).start()
    return jsonify({"started": True, "total": len(tickers)})


@pattern_bp.route("/api/pattern/progress")
def scan_progress():
    with _lock:
        snap = dict(_state)
    snap.pop("results", None)
    return jsonify(snap)


@pattern_bp.route("/api/pattern/results")
def scan_results():
    with _lock:
        rows = list(_state["results"])
    return jsonify(rows)


@pattern_bp.route("/api/pattern/history")
def scan_history():
    market = request.args.get("market")
    return jsonify(_load_history(market))


@pattern_bp.route("/api/pattern/history/<int:scan_id>")
def scan_history_detail(scan_id):
    return jsonify(_load_scan_results(scan_id))


@pattern_bp.route("/api/pattern/export")
def export_csv():
    with _lock:
        rows = list(_state["results"])
    if not rows:
        return jsonify({"error": "No results to export"}), 404
    df  = pd.DataFrame(rows)
    buf = io.StringIO()
    df.to_csv(buf, index=False)
    buf.seek(0)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    return send_file(
        io.BytesIO(buf.getvalue().encode()),
        mimetype="text/csv",
        as_attachment=True,
        download_name=f"ema_squeeze_{ts}.csv",
    )
