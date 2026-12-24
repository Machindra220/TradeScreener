import io
import os
import csv
import json
import math
import uuid
import threading
from datetime import datetime

import numpy as np
import pandas as pd
import yfinance as yf
from flask import Blueprint, render_template, request, redirect, url_for, jsonify, send_file
from flask_login import login_required

from app.services.market_data_cache import ind_cache, us_cache
from werkzeug.utils import secure_filename

rocket_stocks_bp = Blueprint("rocket_stocks", __name__)

# ── Paths ─────────────────────────────────────────────────────────────────────
_PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
UPLOAD_FOLDER = os.path.join(_PROJECT_ROOT, 'uploads', 'rocket_screener')
SNAPSHOT_DIR  = os.path.join(UPLOAD_FOLDER, 'snapshots')
LAST_CSV_FILE = os.path.join(UPLOAD_FOLDER, 'last_csv_path.json')

# Per-market result + history files
RESULTS_JSON  = {
    "US":  os.path.join(UPLOAD_FOLDER, 'last_rocket_results_US.json'),
    "IND": os.path.join(UPLOAD_FOLDER, 'last_rocket_results_IND.json'),
}
HISTORY_JSON  = {
    "US":  os.path.join(UPLOAD_FOLDER, 'scan_history_rocket_US.json'),
    "IND": os.path.join(UPLOAD_FOLDER, 'scan_history_rocket_IND.json'),
}

DEFAULT_CSV = {
    "US":  os.path.join(_PROJECT_ROOT, 'data', 'sp500.csv'),
    "IND": os.path.join(_PROJECT_ROOT, 'data', 'nifty_500.csv'),
}
DEFAULT_LABEL = {
    "US":  "S&P 500 (default)",
    "IND": "Nifty 500 (default)",
}

HISTORY_LIMIT = 5

os.makedirs(UPLOAD_FOLDER, exist_ok=True)
os.makedirs(SNAPSHOT_DIR,  exist_ok=True)

ALLOWED_EXT = {'csv', 'xls', 'xlsx'}

# ── Progress state (one per market, so US and India scans never mix) ──────────
_lock = threading.Lock()


def _blank_progress(market: str) -> dict:
    return {"running": False, "current": 0, "total": 0, "percent": 0,
            "symbol": "", "stage": "idle", "error": None, "market": market}


_progress = {"US": _blank_progress("US"), "IND": _blank_progress("IND")}


def _set(market: str, **kw):
    with _lock:
        _progress[market].update(kw)


def _get(market: str) -> dict:
    with _lock:
        return dict(_progress[market])


# ── History helpers ───────────────────────────────────────────────────────────
def _load_history(market: str) -> list:
    hfile = HISTORY_JSON.get(market, HISTORY_JSON["US"])
    if os.path.exists(hfile):
        try:
            with open(hfile) as f:
                return json.load(f)
        except Exception:
            pass
    return []


def _save_history(market: str, payload: dict):
    """Save a snapshot and push an entry to the history list (last HISTORY_LIMIT kept)."""
    snap_id   = uuid.uuid4().hex
    snap_file = os.path.join(SNAPSHOT_DIR, f"rocket_{market}_{snap_id}.json")
    with open(snap_file, 'w') as f:
        json.dump(payload, f, default=str)

    entry = {
        "id":           snap_id,
        "filename":     os.path.basename(snap_file),
        "run_time":     payload.get("last_run_time", ""),
        "market":       market,
        "total":        payload.get("total_candidates", 0),
        "scanned":      payload.get("scanned_count", 0),
        "source_label": payload.get("source_label", ""),
    }
    history = _load_history(market)
    history.insert(0, entry)
    history = history[:HISTORY_LIMIT]

    # Prune orphaned snapshots for this market
    keep = {h["filename"] for h in history}
    for fname in os.listdir(SNAPSHOT_DIR):
        if fname.startswith(f"rocket_{market}_") and fname not in keep:
            try:
                os.remove(os.path.join(SNAPSHOT_DIR, fname))
            except OSError:
                pass

    hfile = HISTORY_JSON[market]
    with open(hfile, 'w') as f:
        json.dump(history, f, default=str)


# ── Helpers ───────────────────────────────────────────────────────────────────
def _allowed(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXT


def _load_symbols(filepath, market="US"):
    df = pd.read_csv(filepath, encoding='latin-1') if filepath.lower().endswith('.csv') else pd.read_excel(filepath)
    col = next((c for c in ('symbol', 'Symbol', 'ticker', 'Ticker', 'SYMBOL') if c in df.columns), df.columns[0])
    syms = []
    for s in df[col].dropna().unique():
        s = str(s).strip().upper()
        if not s:
            continue
        if market == "IND" and not s.endswith('.NS') and not s.endswith('.BO'):
            s = s + '.NS'
        syms.append(s)
    return syms


def _is_indian(symbol: str) -> bool:
    return symbol.endswith('.NS') or symbol.endswith('.BO')


def _safe_float(val, default=None):
    try:
        v = float(val)
        return None if (math.isnan(v) or math.isinf(v)) else v
    except (TypeError, ValueError):
        return default


# ── Market trend gate ─────────────────────────────────────────────────────────
def _check_market_trend(is_india: bool) -> dict:
    bench = "^NSEI" if is_india else "^IXIC"
    try:
        from app.services.market_data_cache import cached_history
        df = cached_history([bench], "IND" if is_india else "US", lookback_days=90).get(bench)
        if df is None or df.empty:      # exceptional: index not available from the cache
            df = yf.download(bench, period="3mo", interval="1d", progress=False, auto_adjust=True)
        if df.empty or len(df) < 25:
            return {"uptrend": None, "bench": bench, "label": "Data unavailable", "detail": ""}
        close = df["Close"].squeeze().dropna()
        sma10 = close.rolling(10).mean().iloc[-1]
        sma20 = close.rolling(20).mean().iloc[-1]
        sma50 = close.rolling(50).mean().iloc[-1]
        curr  = close.iloc[-1]
        uptrend = bool(curr > sma50 and sma10 > sma20)
        pct_vs_50 = round((curr / sma50 - 1) * 100, 2)
        label   = "UPTREND ACTIVE — Safe to Buy" if uptrend else "DOWNTREND / CAUTION — Sit in Cash"
        detail  = f"{bench}: {curr:.2f} | SMA50: {sma50:.2f} | {pct_vs_50:+.2f}% vs 50D SMA"
        return {"uptrend": uptrend, "bench": bench, "label": label, "detail": detail,
                "curr": round(float(curr), 2), "sma50": round(float(sma50), 2), "pct_vs_50": pct_vs_50}
    except Exception as exc:
        return {"uptrend": None, "bench": bench, "label": "Market data error", "detail": str(exc)}


# ── Stochastic (10,1) + GLB detection ────────────────────────────────────────
def _calc_stoch_and_glb(df: pd.DataFrame) -> dict:
    """Calculate 10,1 Super Fast Stochastic and detect Green Line Breakout (GLB)."""
    result = {"stoch_k": None, "blue_dot": False, "blue_dot_days_ago": None, "glb_detected": False}
    if df is None or len(df) < 15:
        return result
    try:
        close = df["Close"].squeeze().dropna()
        low   = df["Low"].squeeze().reindex(close.index).fillna(close)
        high  = df["High"].squeeze().reindex(close.index).fillna(close)

        low_10  = low.rolling(10).min()
        high_10 = high.rolling(10).max()
        denom   = (high_10 - low_10).replace(0, np.nan)
        stoch_k = ((close - low_10) / denom * 100).clip(0, 100)

        last_stoch = stoch_k.iloc[-1]
        result["stoch_k"] = round(float(last_stoch), 1) if not pd.isna(last_stoch) else None

        # Blue dot: stochastic crossed above 20 from below within last 5 trading days
        recent = stoch_k.tail(6).values
        for i in range(len(recent) - 1, 0, -1):
            if not (np.isnan(recent[i]) or np.isnan(recent[i - 1])):
                if recent[i] >= 20 and recent[i - 1] < 20:
                    result["blue_dot"] = True
                    result["blue_dot_days_ago"] = len(recent) - 1 - i
                    break

        # GLB detection: find most recent monthly "green line" (ATH rested 3+ months)
        # then check if current price is at or above that level
        if len(close) >= 90 and isinstance(close.index, pd.DatetimeIndex):
            monthly = close.resample("MS").last().dropna()
            if len(monthly) >= 6:
                curr_price = float(close.iloc[-1])
                vals = monthly.values
                for i in range(len(vals) - 4, -1, -1):
                    level = float(vals[i])
                    # Months i+1, i+2, i+3 must all stay at or below this level
                    if i + 3 < len(vals) and all(v <= level * 1.001 for v in vals[i + 1:i + 4]):
                        result["glb_detected"] = curr_price >= level * 0.98
                        break
    except Exception:
        pass
    return result


# ── Per-stock screening using cache ──────────────────────────────────────────
def _screen_one_from_df(symbol: str, df: pd.DataFrame, include_missing_fundamentals: bool) -> dict | None:
    """Screen one symbol using a pre-fetched price DataFrame."""
    is_india  = _is_indian(symbol)
    min_price = 50.0 if is_india else 5.0
    currency  = "₹" if is_india else "$"

    try:
        if df is None or df.empty or len(df) < 252:
            return None

        close = df["Close"].dropna()
        if close.empty:
            return None
        curr_price = float(close.iloc[-1])

        if curr_price < min_price:
            return None

        vol = df["Volume"].dropna()
        avg_vol_50 = float(vol.tail(50).mean()) if len(vol) >= 50 else float(vol.mean())
        if avg_vol_50 < 100_000:
            return None

        high_52wk = float(close.tail(252).max())
        pct_from_52wk = round((curr_price / high_52wk - 1) * 100, 2)
        if curr_price < high_52wk * 0.95:
            return None

        high_10yr = float(close.max())
        pct_from_10yr = round((curr_price / high_10yr - 1) * 100, 2)
        if curr_price < high_10yr * 0.95:
            return None

        is_10yr_ath = pct_from_10yr >= -2.0

        if len(close) >= 252:
            price_1yr_ago = float(close.iloc[-252])
            ret_1yr = round((curr_price / price_1yr_ago - 1) * 100, 2)
        else:
            ret_1yr = None
        is_doubler = ret_1yr is not None and ret_1yr >= 100.0

        # Fundamentals via yfinance info (not in cache — still fetched separately)
        info = {}
        try:
            info = yf.Ticker(symbol).info or {}
        except Exception:
            pass

        eps_growth  = _safe_float(info.get("earningsQuarterlyGrowth"))
        rev_growth  = _safe_float(info.get("revenueGrowth"))
        trailing_pe = _safe_float(info.get("trailingPE"))
        price_sales = _safe_float(info.get("priceToSalesTrailing12Months"))

        eps_pct = round(eps_growth * 100, 1) if eps_growth is not None else None
        rev_pct = round(rev_growth * 100, 1) if rev_growth is not None else None

        has_fundamentals = (eps_pct is not None and eps_pct >= 30) or \
                           (rev_pct is not None and rev_pct >= 12)
        if not has_fundamentals and not include_missing_fundamentals:
            return None

        wish_peg = None
        if trailing_pe is not None and eps_pct is not None and trailing_pe > 0 and eps_pct > 0:
            wish_peg = round(trailing_pe / eps_pct, 2)

        is_high_value = (wish_peg is not None and wish_peg < 1.0) or \
                        (price_sales is not None and price_sales < 2.0)

        stoch_data = _calc_stoch_and_glb(df)

        return {
            "symbol":         symbol,
            "price":          round(curr_price, 2),
            "currency":       currency,
            "pct_from_10yr":  pct_from_10yr,
            "pct_from_52wk":  pct_from_52wk,
            "ret_1yr":        ret_1yr,
            "is_doubler":     is_doubler,
            "is_10yr_ath":    is_10yr_ath,
            "eps_growth_pct": eps_pct,
            "rev_growth_pct": rev_pct,
            "trailing_pe":    round(trailing_pe, 1) if trailing_pe is not None else None,
            "wish_peg":       wish_peg,
            "price_sales":    round(price_sales, 2) if price_sales is not None else None,
            "is_high_value":       is_high_value,
            "avg_vol_50":          int(avg_vol_50),
            "stoch_k":             stoch_data["stoch_k"],
            "blue_dot":            stoch_data["blue_dot"],
            "blue_dot_days_ago":   stoch_data["blue_dot_days_ago"],
            "glb_detected":        stoch_data["glb_detected"],
        }
    except Exception:
        return None


# ── Doubler Candidates (watch-list of stocks that look like past doublers) ───────
CAND_HISTORY = {
    "US":  os.path.join(UPLOAD_FOLDER, 'doubler_candidates_history_US.jsonl'),
    "IND": os.path.join(UPLOAD_FOLDER, 'doubler_candidates_history_IND.jsonl'),
}
CAND_FUND_LIMIT = 40          # fundamentals are fetched only for the best-scoring candidates


def _candidate_metrics(symbol: str, df: pd.DataFrame, min_price: float):
    """Price-based traits of one stock, or None if it lacks history / liquidity."""
    try:
        if df is None or len(df) < 260:
            return None
        close = df["Close"].dropna()
        vol = df["Volume"].dropna()
        if len(close) < 260 or len(vol) < 200:
            return None
        price = float(close.iloc[-1])
        if price < min_price:
            return None
        avg_vol_50 = float(vol.tail(50).mean())
        if avg_vol_50 < 100_000:
            return None
        sma50, sma150, sma200 = (float(close.tail(n).mean()) for n in (50, 150, 200))
        sma200_prev = float(close.iloc[-221:-21].mean())
        hi, lo, cl = df["High"], df["Low"], df["Close"]
        tr = pd.concat([hi - lo, (hi - cl.shift()).abs(), (lo - cl.shift()).abs()], axis=1).max(axis=1)
        atr_pct = float(tr.tail(14).mean() / price * 100)
        return {
            "symbol": symbol,
            "price": round(price, 2),
            "ret_12m": float(price / close.iloc[-252] - 1),
            "ret_6m": float(price / close.iloc[-126] - 1),
            "vol_ratio": round(avg_vol_50 / float(vol.tail(200).mean()), 2),
            "atr_pct": round(atr_pct, 2),
            "pct_from_high": round((price / float(close.tail(252).max()) - 1) * 100, 1),
            "stage2": bool(price > sma150 > sma200 and sma200 > sma200_prev and price > sma50),
        }
    except Exception:
        return None


def _candidate_fundamentals(symbol: str) -> dict:
    out = {"eps_growth_pct": None, "rev_growth_pct": None, "roe_pct": None,
           "debt_equity": None, "market_cap": None}
    try:
        info = yf.Ticker(symbol).info or {}
    except Exception:
        return out
    eg, rg = _safe_float(info.get("earningsQuarterlyGrowth")), _safe_float(info.get("revenueGrowth"))
    roe, de = _safe_float(info.get("returnOnEquity")), _safe_float(info.get("debtToEquity"))
    out["eps_growth_pct"] = round(eg * 100, 1) if eg is not None else None
    out["rev_growth_pct"] = round(rg * 100, 1) if rg is not None else None
    out["roe_pct"] = round(roe * 100, 1) if roe is not None else None
    out["debt_equity"] = round(de, 1) if de is not None else None
    out["market_cap"] = _safe_float(info.get("marketCap"))
    return out


def _growth_badge(f: dict) -> str:
    eg, rg = f.get("eps_growth_pct"), f.get("rev_growth_pct")
    if eg is None and rg is None:
        return "no-data"
    if eg is not None and rg is not None and eg >= 40 and rg >= 20:
        return "tripler-growth"
    if (eg is not None and eg >= 25) and (rg is None or rg >= 15):
        return "strong"
    if (rg is not None and rg >= 15) and (eg is None or eg > 0):
        return "strong"
    return "weak"


def _find_doubler_candidates(price_data: dict, symbols: list, market: str) -> list:
    """
    Ranked watch-list built from what the 2010-2025 India study found raised the odds of a
    12-month doubling: top-40% 12-month relative strength within the scanned list, rising
    volume (50d avg >= 1.2x 200d avg), a lively daily range (ATR% >= 3) and a Stage 2 uptrend.
    Stocks that already doubled are left out (they are in the main table). It is a ranked
    watch-list, not a forecast: roughly 80% of such picks still do not double.
    """
    min_price = 50.0 if market == "IND" else 5.0
    rows = [m for m in (_candidate_metrics(s, price_data.get(s), min_price) for s in symbols) if m]
    if len(rows) < 30:
        return []
    r12 = pd.Series({m["symbol"]: m["ret_12m"] for m in rows})
    rank = r12.rank(pct=True)
    picks = []
    for m in rows:
        m["rs_pct"] = round(float(rank[m["symbol"]]) * 100)
        if m["ret_12m"] >= 1.0:
            continue
        if m["rs_pct"] < 60 or m["vol_ratio"] < 1.2 or m["atr_pct"] < 3 or not m["stage2"]:
            continue
        # score 0-100: strength, volume, volatility, nearness to highs
        m["score"] = round(min(40, (m["rs_pct"] - 60) / 40 * 40)
                           + min(25, (m["vol_ratio"] - 1.2) / 0.8 * 25)
                           + min(20, (m["atr_pct"] - 3) / 3 * 20)
                           + max(0, 15 + m["pct_from_high"] * 0.5), 1)
        m["ret_12m"] = round(m["ret_12m"] * 100, 1)
        m["ret_6m"] = round(m["ret_6m"] * 100, 1)
        picks.append(m)
    picks.sort(key=lambda m: -m["score"])

    # Fundamentals for the best candidates only (display + history log; never a hard filter)
    from concurrent.futures import ThreadPoolExecutor
    top = picks[:CAND_FUND_LIMIT]
    with ThreadPoolExecutor(max_workers=4) as ex:
        for m, f in zip(top, ex.map(lambda x: _candidate_fundamentals(x["symbol"]), top)):
            m.update(f)
    for m in picks:
        m.setdefault("eps_growth_pct", None); m.setdefault("rev_growth_pct", None)
        m.setdefault("roe_pct", None); m.setdefault("debt_equity", None); m.setdefault("market_cap", None)
        m["fund_checked"] = m in top
        m["growth_badge"] = _growth_badge(m) if m["fund_checked"] else "not-checked"
    return picks


def _log_candidates(market: str, picks: list):
    """Append this scan's candidates (with fundamentals) so a future study can test which
    fundamentals really raised the odds. One JSON line per scan; write errors are ignored."""
    try:
        line = {"date": datetime.now().strftime("%Y-%m-%d"), "market": market, "candidates": picks}
        with open(CAND_HISTORY[market], "a", encoding="utf-8") as f:
            f.write(json.dumps(line, default=str) + "\n")
    except Exception:
        pass


# ── Background scan ───────────────────────────────────────────────────────────
def _run_scan(filepath, include_missing, market="US", source_label=""):
    """Thread entry point: never leaves the market stuck in "running" if something fails."""
    try:
        _run_scan_inner(filepath, include_missing, market, source_label)
    except Exception as exc:
        import traceback
        traceback.print_exc()
        _set(market, running=False, stage="error", error=f"{type(exc).__name__}: {exc}")


def _run_scan_inner(filepath, include_missing, market="US", source_label=""):
    symbols = _load_symbols(filepath, market)
    total   = len(symbols)
    _set(market, running=True, current=0, total=total, percent=0, symbol="",
         stage="fetching", error=None)

    is_india = (market == "IND")
    cache    = ind_cache if is_india else us_cache

    # Bulk-fetch price history from cache (10 years = ~3650 days)
    _set(market, stage="fetching")
    price_data, fetch_report = cache.get_price_history_bulk(symbols, interval="1d", lookback_days=3650)

    market_status = _check_market_trend(is_india)
    _set(market, stage="screening")

    results = []
    for i, sym in enumerate(symbols, 1):
        _set(market, current=i, total=total, percent=int(i / total * 100), symbol=sym)
        df  = price_data.get(sym)
        row = _screen_one_from_df(sym, df, include_missing)
        if row:
            results.append(row)

    results.sort(
        key=lambda r: (
            -(r["eps_growth_pct"] if r["eps_growth_pct"] is not None else -9999),
            -(r["ret_1yr"]        if r["ret_1yr"]        is not None else -9999),
        )
    )

    for idx, r in enumerate(results, 1):
        r["rank"] = idx

    try:
        candidates = _find_doubler_candidates(price_data, symbols, market)
        _log_candidates(market, candidates)
    except Exception:
        candidates = []

    doublers_count   = sum(1 for r in results if r["is_doubler"])
    high_value_count = sum(1 for r in results if r["is_high_value"])

    payload = {
        "stocks":           results,
        "candidates":       candidates,
        "last_run_time":    datetime.now().strftime("%d-%b-%Y %H:%M:%S"),
        "market_status":    market_status,
        "total_candidates": len(results),
        "doublers_count":   doublers_count,
        "high_value_count": high_value_count,
        "scanned_count":    total,
        "include_missing":  include_missing,
        "market":           market,
        "source_label":     source_label,
        "cache_hits":       fetch_report.get("from_cache", 0),
        "cache_fetched":    fetch_report.get("fetched", 0),
    }

    rfile = RESULTS_JSON[market]
    with open(rfile, 'w') as f:
        json.dump(payload, f, default=str)

    _save_history(market, payload)
    _set(market, running=False, percent=100, stage="done")


# ── Routes ────────────────────────────────────────────────────────────────────
PAGE = {
    "US":  "rocket_stocks.rocket_stocks",
    "IND": "rocket_stocks.rocket_stocks_india",
}
TEMPLATE = {
    "US":  "rocket_stocks_us.html",
    "IND": "rocket_stocks_india.html",
}


def _handle(market: str):
    """Shared GET/POST handler for the two market pages."""
    if request.method == "POST":
        include_missing = request.form.get("include_missing") == "1"
        file = request.files.get("file")

        if file and file.filename and _allowed(file.filename):
            fname    = secure_filename(file.filename)
            filepath = os.path.join(UPLOAD_FOLDER, fname)
            file.save(filepath)
            source_label = fname
            existing_cfg = {}
            if os.path.exists(LAST_CSV_FILE):
                try:
                    existing_cfg = json.load(open(LAST_CSV_FILE))
                except Exception:
                    pass
            existing_cfg[f"path_{market}"] = filepath
            existing_cfg[f"name_{market}"] = fname
            with open(LAST_CSV_FILE, 'w') as f:
                json.dump(existing_cfg, f)
        else:
            filepath     = None
            source_label = None
            if os.path.exists(LAST_CSV_FILE):
                try:
                    cfg      = json.load(open(LAST_CSV_FILE))
                    filepath = cfg.get(f"path_{market}")
                    source_label = cfg.get(f"name_{market}")
                except Exception:
                    pass
            if not filepath or not os.path.exists(filepath):
                filepath     = DEFAULT_CSV[market]
                source_label = DEFAULT_LABEL[market]

        # claim the market under the lock so a double-click cannot start two scans
        with _lock:
            already = _progress[market]["running"]
            if not already:
                _progress[market].update(_blank_progress(market), running=True, stage="starting")
        if not already:
            threading.Thread(
                target=_run_scan,
                args=(filepath, include_missing, market, source_label),
                daemon=True,
            ).start()
        return redirect(url_for(PAGE[market]))

    cached = _load_results(market)
    _src_path, _src_name = resolve_source(market)
    return render_template(
        TEMPLATE[market],
        active_source=_src_name,
        is_default_source=(_src_path == DEFAULT_CSV[market]),
        market=market,
        cached=cached,
        history=_load_history(market),
        progress=_get(market),
        default_label=DEFAULT_LABEL[market],
    )


def resolve_source(market: str):
    if os.path.exists(LAST_CSV_FILE):
        try:
            cfg = json.load(open(LAST_CSV_FILE))
            fp  = cfg.get(f"path_{market}")
            if fp and os.path.exists(fp):
                return fp, cfg.get(f"name_{market}")
        except Exception:
            pass
    return DEFAULT_CSV[market], DEFAULT_LABEL[market]


def start_scheduled(market: str):
    filepath, source_label = resolve_source(market)
    with _lock:
        if _progress[market]["running"]:
            return
        _progress[market].update(_blank_progress(market), running=True, stage="starting")
    threading.Thread(
        target=_run_scan,
        args=(filepath, False, market, source_label),
        daemon=True,
    ).start()


@rocket_stocks_bp.route("/rocket-stocks", methods=["GET", "POST"])
def rocket_stocks():
    """US Rocket Stocks (old ?market=IND links go to the India page)."""
    if request.method == "GET" and request.args.get("market", "").upper() == "IND":
        return redirect(url_for("rocket_stocks.rocket_stocks_india"))
    return _handle("US")


@rocket_stocks_bp.route("/rocket-stocks-india", methods=["GET", "POST"])
def rocket_stocks_india():
    return _handle("IND")


def _load_results(market: str) -> dict:
    rfile = RESULTS_JSON.get(market)
    if rfile and os.path.exists(rfile):
        try:
            with open(rfile) as f:
                return json.load(f)
        except Exception:
            pass
    return {}


@rocket_stocks_bp.route("/rocket-stocks/clear-source/<market>", methods=["POST"])
def rocket_clear_source(market):
    """Forget the uploaded ticker file for one market; the next scan uses the default index list."""
    market = market.upper()
    if market not in DEFAULT_CSV:
        return jsonify({"status": "error"}), 400
    try:
        if os.path.exists(LAST_CSV_FILE):
            cfg = json.load(open(LAST_CSV_FILE))
            fp = cfg.pop(f"path_{market}", None)
            cfg.pop(f"name_{market}", None)
            others = {v for k, v in cfg.items() if k.startswith("path_")}
            if fp and fp not in others and os.path.exists(fp) \
                    and os.path.abspath(fp).startswith(os.path.abspath(UPLOAD_FOLDER)):
                os.remove(fp)
            with open(LAST_CSV_FILE, 'w') as f:
                json.dump(cfg, f)
    except Exception:
        pass
    return jsonify({"status": "ok"})


@rocket_stocks_bp.route("/rocket-stocks/progress")
def rocket_stocks_progress():
    market = request.args.get("market", "US").upper()
    return jsonify(_get(market if market in ("US", "IND") else "US"))


@rocket_stocks_bp.route("/rocket-stocks/restore/<market>/<snap_id>")
def rocket_stocks_restore(market, snap_id):
    market = market.upper()
    if market not in ("US", "IND"):
        return redirect(url_for("rocket_stocks.rocket_stocks"))

    history = _load_history(market)
    entry   = next((h for h in history if h["id"] == snap_id), None)
    if not entry:
        return redirect(url_for(PAGE[market]))

    snap_file = os.path.join(SNAPSHOT_DIR, entry["filename"])
    if not os.path.exists(snap_file):
        return redirect(url_for(PAGE[market]))

    try:
        with open(snap_file) as f:
            payload = json.load(f)
        rfile = RESULTS_JSON[market]
        with open(rfile, 'w') as f:
            json.dump(payload, f, default=str)
    except Exception:
        pass

    return redirect(url_for(PAGE[market]))


@rocket_stocks_bp.route("/rocket-stocks/export")
def rocket_stocks_export():
    market = request.args.get("market", "US").upper()
    if market not in ("US", "IND"):
        market = "US"

    cached = _load_results(market)
    stocks = cached.get("stocks", [])
    if not stocks:
        return redirect(url_for(PAGE[market]))

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "Rank", "Symbol", "Price", "Currency",
        "Pct From 10Y High", "Pct From 52W High",
        "1Y Return %", "EPS Growth %", "Rev Growth %",
        "P/E", "Wish PEG", "P/S",
        "Is 10Y ATH", "Is Doubler", "Is High Value",
        "Avg Vol 50D", "GLB Detected", "Stoch(10,1)", "Blue Dot", "Blue Dot Days Ago",
    ])
    for r in stocks:
        writer.writerow([
            r.get("rank"),
            r.get("symbol"),
            r.get("price"),
            r.get("currency"),
            r.get("pct_from_10yr"),
            r.get("pct_from_52wk"),
            r.get("ret_1yr"),
            r.get("eps_growth_pct"),
            r.get("rev_growth_pct"),
            r.get("trailing_pe"),
            r.get("wish_peg"),
            r.get("price_sales"),
            r.get("is_10yr_ath"),
            r.get("is_doubler"),
            r.get("is_high_value"),
            r.get("avg_vol_50"),
            r.get("glb_detected"),
            r.get("stoch_k"),
            r.get("blue_dot"),
            r.get("blue_dot_days_ago"),
        ])

    output.seek(0)
    run_time = cached.get("last_run_time", "export").replace(":", "-").replace(" ", "_")
    filename = f"rocket_stocks_{market}_{run_time}.csv"
    return send_file(
        io.BytesIO(output.getvalue().encode("utf-8-sig")),
        mimetype="text/csv",
        as_attachment=True,
        download_name=filename,
    )


@rocket_stocks_bp.route("/rocket-stocks/export-candidates")
def rocket_stocks_export_candidates():
    """CSV of the Next Doubler Candidates table (same data as shown on the page)."""
    market = request.args.get("market", "US").upper()
    if market not in ("US", "IND"):
        market = "US"

    cached = _load_results(market)
    cands = cached.get("candidates", [])
    if not cands:
        return redirect(url_for(PAGE[market]))

    labels = {"tripler-growth": "Tripler growth", "strong": "Strong", "weak": "Weak",
              "no-data": "Data missing", "not-checked": "Not checked"}
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "Rank", "Symbol", "Score", "Price", "1Y Return %", "6M Return %", "RS Percentile",
        "Vol 50D/200D", "ATR %", "Pct From 52W High", "Stage 2",
        "EPS Growth %", "Rev Growth %", "ROE %", "Debt/Equity", "Market Cap", "Growth Label",
    ])
    for i, c in enumerate(cands, 1):
        writer.writerow([
            i, c.get("symbol"), c.get("score"), c.get("price"), c.get("ret_12m"), c.get("ret_6m"),
            c.get("rs_pct"), c.get("vol_ratio"), c.get("atr_pct"), c.get("pct_from_high"), c.get("stage2"),
            c.get("eps_growth_pct"), c.get("rev_growth_pct"), c.get("roe_pct"), c.get("debt_equity"),
            c.get("market_cap"), labels.get(c.get("growth_badge"), c.get("growth_badge")),
        ])

    run_time = cached.get("last_run_time", "export").replace(":", "-").replace(" ", "_")
    return send_file(
        io.BytesIO(output.getvalue().encode("utf-8-sig")),
        mimetype="text/csv",
        as_attachment=True,
        download_name=f"doubler_candidates_{market}_{run_time}.csv",
    )


@rocket_stocks_bp.route("/rocket-stocks/guide")
@login_required
def rocket_stocks_guide():
    return render_template("rocket_stocks_guide.html")
