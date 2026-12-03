import os
import json
import uuid
import threading
import numpy as np
import pandas as pd
import yfinance as yf
from datetime import datetime, timedelta
from flask import Blueprint, render_template, request, send_file, jsonify, redirect, url_for
from werkzeug.utils import secure_filename

from app.services.market_data_cache import ind_cache, us_cache, latest_bar_date

ipo_screener_bp = Blueprint("ipo_screener", __name__)

_PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
UPLOAD_FOLDER = os.path.join(_PROJECT_ROOT, 'uploads', 'ipo_screener')
SNAPSHOT_DIR  = os.path.join(UPLOAD_FOLDER, 'snapshots')

# Per-market result / history / last-CSV files
_CFG = {
    "IND": {
        "results_json": os.path.join(UPLOAD_FOLDER, 'ipo_ind_results.json'),
        "history_json": os.path.join(UPLOAD_FOLDER, 'ipo_ind_history.json'),
        "last_csv":     os.path.join(UPLOAD_FOLDER, 'ipo_ind_last.csv'),
        "cache":        ind_cache,
        "suffix":       ".NS",
        "benchmarks":   [("^CRSLDX", "Nifty 500"), ("^NSEI", "Nifty 50")],
        "currency":     "₹",
        "turnover_label": "Cr",
    },
    "US": {
        "results_json": os.path.join(UPLOAD_FOLDER, 'ipo_us_results.json'),
        "history_json": os.path.join(UPLOAD_FOLDER, 'ipo_us_history.json'),
        "last_csv":     os.path.join(UPLOAD_FOLDER, 'ipo_us_last.csv'),
        "cache":        us_cache,
        "suffix":       "",
        "benchmarks":   [("^GSPC", "S&P 500"), ("^DJI", "Dow Jones")],
        "currency":     "$",
        "turnover_label": "M",
    },
}

os.makedirs(UPLOAD_FOLDER, exist_ok=True)
os.makedirs(SNAPSHOT_DIR, exist_ok=True)

# Minimum composite score to be included in results (excludes "Weak" stocks)
MIN_SCORE = 50

# Background Progress Tracker
_progress_lock = threading.Lock()
_SCAN_PROGRESS = {"active": False, "processed": 0, "total": 0,
                  "current_symbol": "", "stage": "idle", "error": None, "market": ""}
_stop_requested = False

def _set_progress(**kwargs):
    with _progress_lock:
        _SCAN_PROGRESS.update(kwargs)

def _get_progress():
    with _progress_lock:
        return dict(_SCAN_PROGRESS)

def _request_stop():
    global _stop_requested
    with _progress_lock:
        _stop_requested = True

def _clear_stop():
    global _stop_requested
    with _progress_lock:
        _stop_requested = False

def _is_stop_requested():
    with _progress_lock:
        return _stop_requested


# ---------------------------------------------------------------------------
# Quantitative Core & Indicator Logic
# ---------------------------------------------------------------------------

def calculate_ema(series, span):
    return series.ewm(span=span, adjust=False).mean()

def calculate_rsi(series, period=14):
    delta = series.diff()
    gain = (delta.where(delta > 0, 0)).rolling(window=period).mean()
    loss = (-delta.where(delta < 0, 0)).rolling(window=period).mean()
    rs = gain / loss.replace(0, np.nan)
    return 100 - (100 / (1 + rs.fillna(0)))

def detect_pivots_and_structure(df):
    if len(df) < 15:
        return {"hh": False, "hl": False, "consecutive_hh_hl": 0,
                "last_sh": 0, "last_sl": 0, "structure": "Neutral"}

    highs = df['High']
    lows  = df['Low']

    is_pivot_low  = (lows < lows.shift(1)) & (lows < lows.shift(2)) & (lows < lows.shift(-1)) & (lows < lows.shift(-2))
    is_pivot_high = (highs > highs.shift(1)) & (highs > highs.shift(2)) & (highs > highs.shift(-1)) & (highs > highs.shift(-2))

    pivot_lows  = df[is_pivot_low]['Low'].dropna()
    pivot_highs = df[is_pivot_high]['High'].dropna()

    if len(pivot_lows) < 2 or len(pivot_highs) < 2:
        return {"hh": False, "hl": False, "consecutive_hh_hl": 0,
                "last_sh": float(highs.iloc[-1]), "last_sl": float(lows.iloc[-1]), "structure": "Developing"}

    sl1, sl2 = pivot_lows.iloc[-1],  pivot_lows.iloc[-2]
    sh1, sh2 = pivot_highs.iloc[-1], pivot_highs.iloc[-2]

    hl = sl1 > sl2
    hh = sh1 > sh2

    consecutive = 0
    if hh and hl:
        consecutive = 2 if (len(pivot_lows) >= 3 and pivot_lows.iloc[-2] > pivot_lows.iloc[-3]) else 1

    structure = ("Strong Bullish (HH+HL)" if (hh and hl) else
                 "Higher Low Detected" if hl else
                 "Higher High Detected" if hh else "Consolidating")

    return {"hh": bool(hh), "hl": bool(hl), "consecutive_hh_hl": consecutive,
            "last_sh": round(float(sh1), 2), "last_sl": round(float(sl1), 2), "structure": structure}

def calculate_anchored_vwap(df):
    if 'Volume' not in df.columns or df['Volume'].sum() == 0:
        return float(df['Close'].iloc[-1])
    typical_price = (df['High'] + df['Low'] + df['Close']) / 3.0
    vp      = typical_price * df['Volume']
    cum_vp  = vp.cumsum()
    cum_vol = df['Volume'].cumsum()
    avwap   = cum_vp / cum_vol.replace(0, np.nan)
    return round(float(avwap.iloc[-1]), 2)

def evaluate_ipo_candidate(df, bench_close, symbol, sector="N/A", listing_date_str=None, market="IND"):
    bars = len(df)
    if bars < 40:
        return None

    close      = df['Close']
    curr_price = float(close.iloc[-1])
    if not (curr_price > 0):   # catches 0, NaN, and negative prices
        return None
    curr_vol   = int(df['Volume'].iloc[-1])

    if listing_date_str:
        try:
            l_date   = datetime.strptime(listing_date_str, "%Y-%m-%d")
            age_days = (datetime.today() - l_date).days
        except Exception:
            age_days = int(bars * 1.45)
    else:
        age_days = int(bars * 1.45)

    ema10 = calculate_ema(close, 10)
    ema20 = calculate_ema(close, 20)
    ema50 = calculate_ema(close, 50)

    c_ema10 = float(ema10.iloc[-1])
    c_ema20 = float(ema20.iloc[-1])
    c_ema50 = float(ema50.iloc[-1]) if bars >= 50 else c_ema20

    ema10_slope = (c_ema10 - float(ema10.iloc[-3])) / float(ema10.iloc[-3]) * 100
    ema20_slope = (c_ema20 - float(ema20.iloc[-3])) / float(ema20.iloc[-3]) * 100

    vol20     = df['Volume'].rolling(20).mean()
    c_vol20   = float(vol20.iloc[-1]) if not np.isnan(vol20.iloc[-1]) else 1.0
    rvol      = round(curr_vol / c_vol20, 2) if c_vol20 > 0 else 1.0

    # Turnover: ₹Cr for IND, $M for US
    if market == "IND":
        daily_turnover = round((curr_price * curr_vol) / 10_000_000.0, 2)   # Cr
    else:
        daily_turnover = round((curr_price * curr_vol) / 1_000_000.0, 2)    # $M

    bench_aligned  = bench_close.reindex(close.index).ffill()
    stock_ret_3m   = (curr_price / float(close.iloc[-min(bars, 55)])) - 1
    bench_ret_3m   = (float(bench_aligned.iloc[-1]) / float(bench_aligned.iloc[-min(bars, 55)])) - 1
    rs_raw_3m      = ((1 + stock_ret_3m) / (1 + bench_ret_3m)) - 1 if (1 + bench_ret_3m) != 0 else 0

    stock_ret_6m   = (curr_price / float(close.iloc[-min(bars, 122)])) - 1
    bench_ret_6m   = (float(bench_aligned.iloc[-1]) / float(bench_aligned.iloc[-min(bars, 122)])) - 1
    rs_raw_6m      = ((1 + stock_ret_6m) / (1 + bench_ret_6m)) - 1 if (1 + bench_ret_6m) != 0 else 0

    pivots       = detect_pivots_and_structure(df)
    high_50d     = float(df['High'].tail(min(bars, 50)).max())
    high_ipo     = float(df['High'].max())
    dist_50d_high = round(((high_50d - curr_price) / high_50d) * 100, 1)
    dist_ipo_high = round(((high_ipo - curr_price) / high_ipo) * 100, 1)

    prev_close  = float(close.iloc[-2])
    today_open  = float(df['Open'].iloc[-1])
    gap_pct     = round(((today_open - prev_close) / prev_close) * 100, 2)
    has_gap     = gap_pct >= 2.0
    gap_holding = has_gap and (curr_price >= prev_close)

    recent_range_pct = ((df['High'].tail(15).max() - df['Low'].tail(15).min()) / df['Low'].tail(15).min()) * 100
    is_tight_base    = recent_range_pct <= 12.0

    avwap  = calculate_anchored_vwap(df)
    rsi14  = round(float(calculate_rsi(close).iloc[-1]), 1)

    return {
        "symbol":          symbol,
        "sector":          sector,
        "listing_age_days":age_days,
        "price":           round(curr_price, 2),
        "volume":          curr_vol,
        "vol20_avg":       int(c_vol20),
        "rvol":            rvol,
        "turnover_cr":     daily_turnover,
        "ema10":           round(c_ema10, 2),
        "ema20":           round(c_ema20, 2),
        "ema50":           round(c_ema50, 2),
        "ema10_slope":     round(ema10_slope, 2),
        "ema20_slope":     round(ema20_slope, 2),
        "rs_raw_3m":       rs_raw_3m,
        "rs_raw_6m":       rs_raw_6m,
        "rsi14":           rsi14,
        "hh":              pivots["hh"],
        "hl":              pivots["hl"],
        "last_sh":         pivots["last_sh"],
        "last_sl":         pivots["last_sl"],
        "structure":       pivots["structure"],
        "dist_50d_high":   dist_50d_high,
        "dist_ipo_high":   dist_ipo_high,
        "breakout_50d":    curr_price >= high_50d,
        "gap_pct":         gap_pct,
        "has_gap":         has_gap,
        "gap_holding":     gap_holding,
        "is_tight_base":   is_tight_base,
        "avwap":           avwap,
        "above_avwap":     curr_price > avwap,
        "extended":        curr_price > (1.20 * c_ema20),
    }

def calculate_composite_score(stock, market="IND"):
    score   = 0
    reasons = []

    if stock['price'] > stock['ema20']:
        score += 7; reasons.append("Price > 20 EMA")
    if stock['price'] > stock['ema50']:
        score += 7; reasons.append("Price > 50 EMA")
    if stock['ema20_slope'] > 0:
        score += 6; reasons.append("20 EMA Slope Positive")

    rs3_pct = stock.get('rs3_pct', 50)
    rs6_pct = stock.get('rs6_pct', 50)
    if rs3_pct >= 80:
        score += 15; reasons.append(f"Strong 3M Relative Strength ({rs3_pct}th %tile)")
    elif rs3_pct >= 60:
        score += 8;  reasons.append(f"Improving 3M Relative Strength ({rs3_pct}th %tile)")
    if rs6_pct >= 70:
        score += 10; reasons.append(f"Sustained 6M Relative Strength ({rs6_pct}th %tile)")

    if stock['rvol'] >= 2.5:
        score += 12; reasons.append(f"Institutional Volume Surge ({stock['rvol']}x RVOL)")
    elif stock['rvol'] >= 1.5:
        score += 8;  reasons.append(f"Volume Expansion ({stock['rvol']}x RVOL)")
    if stock['turnover_cr'] >= 1.0:
        lbl = "₹1Cr" if market == "IND" else "$1M"
        score += 8; reasons.append(f"High Liquidity (> {lbl} Turnover)")

    if stock['hh'] and stock['hl']:
        score += 15; reasons.append("Higher High + Higher Low Confirmed")
    elif stock['hl']:
        score += 8;  reasons.append("Higher Low Support Formed")
    if stock['breakout_50d']:
        score += 10; reasons.append("50-Day High Breakout")
    elif stock['dist_50d_high'] <= 5.0:
        score += 5;  reasons.append("Near Breakout Zone (<=5% from High)")

    if 50 <= stock['rsi14'] <= 70:
        score += 5; reasons.append(f"RSI Bullish Zone ({stock['rsi14']})")
    if stock['above_avwap']:
        score += 5; reasons.append("Price > Listing Date Anchored VWAP")

    if score >= 80:   signal = "Strong Bullish"
    elif score >= 70: signal = "Bullish"
    elif score >= 60: signal = "Developing"
    elif score >= 50: signal = "Watch"
    else:             signal = "Weak"

    stock['score']   = score
    stock['signal']  = signal
    stock['reasons'] = reasons
    return stock


# ---------------------------------------------------------------------------
# Background Scan Task
# ---------------------------------------------------------------------------

def run_ipo_scan(symbols_data, source_name, market="IND"):
    cfg = _CFG[market]
    _clear_stop()
    _set_progress(active=True, processed=0, total=len(symbols_data),
                  current_symbol="", stage="loading", error=None, market=market)

    suffix     = cfg["suffix"]
    cache      = cfg["cache"]
    benchmarks = cfg["benchmarks"]

    if market == "IND":
        yf_symbols = [s['Symbol'] if s['Symbol'].endswith('.NS') else f"{s['Symbol']}.NS"
                      for s in symbols_data]
    else:
        yf_symbols = [s['Symbol'] for s in symbols_data]
    sym_map = {yf: item for yf, item in zip(yf_symbols, symbols_data)}

    # Fetch Benchmark
    _set_progress(stage="benchmark")
    bench_df    = None
    bench_label = benchmarks[0][1]
    for b_ticker, b_label in benchmarks:
        res, _ = cache.get_price_history_bulk([b_ticker], interval='1d', lookback_days=400)
        df_b   = res.get(b_ticker)
        if df_b is not None and not df_b.empty and len(df_b) >= 100:
            bench_df    = df_b
            bench_label = f"{b_label} ({b_ticker})"
            break

    if bench_df is None:
        _set_progress(active=False, stage="error", error="Failed to fetch benchmark.")
        return

    def _progress_cb(i, total, sym):
        _set_progress(stage="fetching", processed=i, total=total, current_symbol=sym)

    price_data, report = cache.get_price_history_bulk(
        yf_symbols, interval='1d', lookback_days=400, progress_callback=_progress_cb)
    as_of_date = latest_bar_date(price_data)

    _set_progress(stage="evaluating", processed=0, total=len(yf_symbols))

    candidates = []
    for i, yf_sym in enumerate(yf_symbols):
        if _is_stop_requested():
            _set_progress(active=False, stage="stopped", current_symbol="")
            return
        _set_progress(processed=i, current_symbol=yf_sym)
        item     = sym_map[yf_sym]
        df_stock = price_data.get(yf_sym)
        if df_stock is None or df_stock.empty:
            continue
        res = evaluate_ipo_candidate(
            df_stock, bench_df['Close'].dropna(),
            item['Symbol'], sector=item.get('Sector', 'N/A'),
            listing_date_str=item.get('ListingDate'), market=market)
        if res:
            candidates.append(res)

    if not candidates:
        _set_progress(active=False, stage="done", current_symbol="")
        return

    cand_df = pd.DataFrame(candidates)
    cand_df['rs3_pct'] = cand_df['rs_raw_3m'].rank(pct=True).mul(100).round(0).astype(int)
    cand_df['rs6_pct'] = cand_df['rs_raw_6m'].rank(pct=True).mul(100).round(0).astype(int)

    evaluated  = cand_df.to_dict(orient='records')
    scored_all = [calculate_composite_score(s, market=market) for s in evaluated]

    # Keep only stocks that meet minimum score threshold (skip "Weak")
    scored_stocks = [s for s in scored_all if s['score'] >= MIN_SCORE]
    scored_stocks.sort(key=lambda x: x['score'], reverse=True)
    for idx, s in enumerate(scored_stocks):
        s['rank'] = idx + 1

    last_time = datetime.now().strftime("%d-%b-%Y %H:%M:%S")
    snap_file = f"ipo_{market.lower()}_{uuid.uuid4().hex[:8]}.json"

    payload = {
        "stocks":          scored_stocks,
        "time":            last_time,
        "source":          source_name,
        "benchmark_label": bench_label,
        "scanned_count":   len(symbols_data),
        "passed_count":    len(scored_stocks),
        "price_data_asof": as_of_date,
        "market":          market,
    }

    with open(os.path.join(SNAPSHOT_DIR, snap_file), 'w') as f:
        json.dump(payload, f)
    with open(cfg["results_json"], 'w') as f:
        json.dump(payload, f)

    # History
    history = _load_history(market)
    history.insert(0, {
        "time":          last_time,
        "source":        source_name,
        "count":         len(scored_stocks),
        "strong_count":  len([s for s in scored_stocks if s['score'] >= 70]),
        "snapshot_file": snap_file,
    })
    with open(cfg["history_json"], 'w') as f:
        json.dump(history[:5], f)

    _set_progress(active=False, stage="done", current_symbol="")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _load_results(market: str) -> dict:
    path = _CFG[market]["results_json"]
    if os.path.exists(path):
        try:
            with open(path) as f: return json.load(f)
        except Exception: pass
    return {}

def _load_history(market: str) -> list:
    path = _CFG[market]["history_json"]
    if os.path.exists(path):
        try:
            with open(path) as f: return json.load(f)
        except Exception: pass
    return []

def _parse_upload(file_storage) -> list[dict] | None:
    """Parse uploaded CSV/Excel into list of {Symbol, Sector, ListingDate}."""
    if not file_storage or not file_storage.filename:
        return None
    fname = secure_filename(file_storage.filename).lower()
    try:
        if fname.endswith('.csv'):
            df = pd.read_csv(file_storage, encoding='utf-8-sig')
        elif fname.endswith(('.xlsx', '.xls')):
            df = pd.read_excel(file_storage)
        else:
            return None
        col_map  = {c.lower(): c for c in df.columns}
        sym_col  = next((col_map[k] for k in ('symbol', 'ticker') if k in col_map), None)
        sec_col  = next((col_map[k] for k in ('sector', 'industry') if k in col_map), None)
        date_col = next((col_map[k] for k in ('listingdate', 'listing_date', 'date') if k in col_map), None)
        if not sym_col:
            sym_col = df.columns[0]
        out = []
        for _, row in df.iterrows():
            sym = str(row[sym_col]).strip().upper()
            if sym and sym not in ('SYMBOL', 'TICKER', 'NAN'):
                out.append({
                    "Symbol": sym,
                    "Sector": str(row[sec_col]).strip() if sec_col and pd.notna(row[sec_col]) else "IPO / New Listing",
                    "ListingDate": str(row[date_col]).strip() if date_col and pd.notna(row[date_col]) else None,
                })
        return out or None
    except Exception as e:
        print(f"[IPO] _parse_upload error: {e}")
        return None

def _save_last_csv(file_storage, market: str):
    """Save the uploaded file as the market's last-used CSV."""
    try:
        file_storage.stream.seek(0)
        dest = _CFG[market]["last_csv"]
        fname = secure_filename(file_storage.filename).lower()
        if fname.endswith(('.xlsx', '.xls')):
            df = pd.read_excel(file_storage)
        else:
            df = pd.read_csv(file_storage)
        df.to_csv(dest, index=False)
        file_storage.stream.seek(0)
    except Exception as e:
        print(f"[IPO] _save_last_csv error: {e}")

def _load_last_csv(market: str) -> list[dict] | None:
    """Reload previously uploaded CSV as symbols list."""
    path = _CFG[market]["last_csv"]
    if not os.path.exists(path):
        return None
    try:
        df      = pd.read_csv(path, encoding='latin-1')
        col_map = {c.lower(): c for c in df.columns}
        sym_col = next((col_map[k] for k in ('symbol', 'ticker') if k in col_map), None)
        if not sym_col:
            sym_col = df.columns[0]
        sec_col  = next((col_map[k] for k in ('sector', 'industry') if k in col_map), None)
        date_col = next((col_map[k] for k in ('listingdate', 'listing_date', 'date') if k in col_map), None)
        out = []
        for _, row in df.iterrows():
            sym = str(row[sym_col]).strip().upper()
            if sym and sym not in ('SYMBOL', 'TICKER', 'NAN'):
                out.append({
                    "Symbol": sym,
                    "Sector": str(row[sec_col]).strip() if sec_col and pd.notna(row[sec_col]) else "IPO / New Listing",
                    "ListingDate": str(row[date_col]).strip() if date_col and pd.notna(row[date_col]) else None,
                })
        return out or None
    except Exception:
        return None

def _render_ipo(market: str, template: str):
    data     = _load_results(market)
    history  = _load_history(market)
    progress = _get_progress()
    # Only show scanning state if the active scan belongs to this market
    this_market_scanning = progress["active"] and progress.get("market") == market
    has_last_csv = os.path.exists(_CFG[market]["last_csv"])
    return render_template(
        template,
        stocks           = data.get('stocks', []),
        last_time        = data.get('time'),
        source_name      = data.get('source'),
        benchmark_label  = data.get('benchmark_label'),
        scanned_count    = data.get('scanned_count', 0),
        passed_count     = data.get('passed_count', 0),
        price_data_asof  = data.get('price_data_asof'),
        history          = history,
        is_scanning      = this_market_scanning or request.args.get('scanning') == '1',
        scan_error       = progress.get("error") if not this_market_scanning else None,
        has_last_csv     = has_last_csv,
        currency         = _CFG[market]["currency"],
        turnover_label   = _CFG[market]["turnover_label"],
        market           = market,
        restored         = request.args.get("restored") == "1",
    )

def _handle_post(market: str, view_fn: str):
    prog = _get_progress()
    if prog["active"] and prog.get("market") == market:
        return redirect(url_for(f'ipo_screener.{view_fn}', scanning=1))

    file = request.files.get('file')
    use_last = request.form.get('use_last') == '1'

    symbols_data = None
    source_name  = None

    if file and file.filename:
        symbols_data = _parse_upload(file)
        if symbols_data:
            source_name = f"Uploaded ({file.filename})"
            _save_last_csv(file, market)

    if not symbols_data and use_last:
        symbols_data = _load_last_csv(market)
        if symbols_data:
            source_name = "Last Uploaded File"

    if not symbols_data:
        return redirect(url_for(f'ipo_screener.{view_fn}', error='no_file'))

    threading.Thread(target=run_ipo_scan, args=(symbols_data, source_name, market), daemon=True).start()
    return redirect(url_for(f'ipo_screener.{view_fn}', scanning=1))


# ---------------------------------------------------------------------------
# Routes — India
# ---------------------------------------------------------------------------

@ipo_screener_bp.route("/ipo-screener-india", methods=["GET", "POST"])
def ipo_india_view():
    if request.method == "POST":
        return _handle_post("IND", "ipo_india_view")
    return _render_ipo("IND", "ipo_screener_india.html")


@ipo_screener_bp.route("/ipo-screener-india/restore/<snapshot_file>", methods=["POST"])
def ipo_restore_india(snapshot_file):
    safe = os.path.basename(snapshot_file)
    snap = os.path.join(SNAPSHOT_DIR, safe)
    if not os.path.exists(snap):
        return redirect(url_for("ipo_screener.ipo_india_view"))
    try:
        with open(snap) as f: payload = json.load(f)
        with open(_CFG["IND"]["results_json"], 'w') as f: json.dump(payload, f)
    except Exception:
        pass
    return redirect(url_for("ipo_screener.ipo_india_view", restored=1))


# ---------------------------------------------------------------------------
# Routes — US
# ---------------------------------------------------------------------------

@ipo_screener_bp.route("/ipo-screener-us", methods=["GET", "POST"])
def ipo_us_view():
    if request.method == "POST":
        return _handle_post("US", "ipo_us_view")
    return _render_ipo("US", "ipo_screener_us.html")


@ipo_screener_bp.route("/ipo-screener-us/restore/<snapshot_file>", methods=["POST"])
def ipo_restore_us(snapshot_file):
    safe = os.path.basename(snapshot_file)
    snap = os.path.join(SNAPSHOT_DIR, safe)
    if not os.path.exists(snap):
        return redirect(url_for("ipo_screener.ipo_us_view"))
    try:
        with open(snap) as f: payload = json.load(f)
        with open(_CFG["US"]["results_json"], 'w') as f: json.dump(payload, f)
    except Exception:
        pass
    return redirect(url_for("ipo_screener.ipo_us_view", restored=1))


# ---------------------------------------------------------------------------
# Shared routes (progress, export, legacy redirect)
# ---------------------------------------------------------------------------

@ipo_screener_bp.route("/ipo-screener/stop", methods=["POST"])
def ipo_stop_scan():
    market = request.args.get("market", "").upper()
    prog   = _get_progress()
    if prog["active"] and (not market or prog.get("market") == market):
        _request_stop()
        return jsonify({"ok": True, "message": "Stop requested."})
    return jsonify({"ok": False, "message": "No active scan."})


@ipo_screener_bp.route("/ipo-screener/progress")
def ipo_progress_api():
    market = request.args.get("market", "").upper()
    prog   = _get_progress()
    # If a market filter is given and the active scan is for a different market,
    # report as idle so the calling page doesn't show a foreign scan's progress.
    if market and prog["active"] and prog.get("market") != market:
        return jsonify({"active": False, "stage": "idle", "processed": 0,
                        "total": 0, "current_symbol": "", "error": None, "market": market})
    return jsonify(prog)


@ipo_screener_bp.route("/ipo-screener/export")
def export_ipo_csv():
    market = request.args.get("market", "IND").upper()
    if market not in _CFG: market = "IND"
    data   = _load_results(market)
    stocks = data.get('stocks', [])
    if not stocks:
        return "No scan data available", 404
    df          = pd.DataFrame(stocks)
    df_export   = df.drop(columns=['reasons'], errors='ignore')
    export_path = os.path.join(UPLOAD_FOLDER, f'ipo_{market.lower()}_export.csv')
    df_export.to_csv(export_path, index=False)
    ts = datetime.now().strftime('%Y%m%d')
    return send_file(export_path, as_attachment=True,
                     download_name=f"IPO_Screener_{market}_{ts}.csv")


@ipo_screener_bp.route("/ipo-screener", methods=["GET", "POST"])
def ipo_screener_dashboard():
    """Legacy route — redirect to India page."""
    return redirect(url_for("ipo_screener.ipo_india_view"))
