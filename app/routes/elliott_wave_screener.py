import os
import json
import uuid
import threading
import numpy as np
import pandas as pd
from datetime import datetime
from flask import Blueprint, render_template, request, redirect, url_for, jsonify, send_file
from flask_login import login_required

from app.services.market_data_cache import ind_cache, latest_bar_date

elliott_bp = Blueprint("elliott_wave_screener", __name__)

_PROJECT_ROOT   = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
UPLOAD_FOLDER   = os.path.join(_PROJECT_ROOT, 'uploads', 'elliott_wave_screener')
SNAPSHOT_DIR    = os.path.join(UPLOAD_FOLDER, 'snapshots')
RESULTS_JSON    = os.path.join(UPLOAD_FOLDER, 'last_results.json')
HISTORY_JSON    = os.path.join(UPLOAD_FOLDER, 'scan_history.json')
LAST_CSV_CONFIG = os.path.join(UPLOAD_FOLDER, 'last_csv_config.json')
DEFAULT_IND_CSV = os.path.join(_PROJECT_ROOT, 'data', 'nifty_500.csv')
DEFAULT_IND_LABEL = "Nifty 500 Default (nifty_500.csv)"

os.makedirs(UPLOAD_FOLDER, exist_ok=True)
os.makedirs(SNAPSHOT_DIR,  exist_ok=True)

HISTORY_LIMIT = 15

_progress_lock = threading.Lock()
_SCAN_PROGRESS = {
    "active": False, "processed": 0, "total": 0,
    "current_symbol": "", "stage": "idle", "error": None,
}

def _set_progress(**kwargs):
    with _progress_lock:
        _SCAN_PROGRESS.update(kwargs)

def _get_progress():
    with _progress_lock:
        return dict(_SCAN_PROGRESS)

def _get_active_source():
    if os.path.exists(LAST_CSV_CONFIG):
        try:
            with open(LAST_CSV_CONFIG) as f:
                cfg = json.load(f)
            fp   = cfg.get('path', '')
            name = cfg.get('name', os.path.basename(fp))
            if fp and os.path.exists(fp):
                return fp, name, False
        except (json.JSONDecodeError, OSError):
            pass
    return DEFAULT_IND_CSV, DEFAULT_IND_LABEL, True

def _read_ticker_file(filepath):
    ext = os.path.splitext(filepath)[1].lower()
    try:
        if ext in ('.xlsx', '.xls'):
            df = pd.read_excel(filepath)
        else:
            try:
                df = pd.read_csv(filepath, encoding='utf-8-sig')
            except UnicodeDecodeError:
                df = pd.read_csv(filepath, encoding='latin-1')
    except Exception as e:
        raise ValueError(f"Could not read file: {e}")
    df.columns = [str(c).lstrip('﻿ï»¿').strip() for c in df.columns]
    col_map = {c.lower(): c for c in df.columns}
    found = next((col_map[k] for k in ('symbol', 'ticker', 'symbols', 'tickers') if k in col_map), None)
    if found is None:
        raise ValueError(f"File must have a Symbol/Ticker column. Found: {', '.join(df.columns.tolist())}")
    sec_col = next((col_map[k] for k in ('industry', 'sector', 'gics sector') if k in col_map), None)
    results = []
    for _, row in df.iterrows():
        sym = str(row[found]).strip().upper()
        sec = str(row[sec_col]).strip() if sec_col else 'Unknown'
        if sym:
            results.append({'Symbol': sym, 'Sector': sec})
    return results

def load_symbols():
    source_path, _, _ = _get_active_source()
    if os.path.exists(source_path):
        try:
            return _read_ticker_file(source_path)
        except Exception:
            pass
    return []

def _load_history():
    if os.path.exists(HISTORY_JSON):
        try:
            with open(HISTORY_JSON) as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            pass
    return []

def _prune_snapshots(keep_filenames):
    keep = set(keep_filenames)
    for fname in os.listdir(SNAPSHOT_DIR):
        if fname not in keep:
            try: os.remove(os.path.join(SNAPSHOT_DIR, fname))
            except OSError: pass


# ---------------------------------------------------------------------------
# Benchmark for RS calculation (India)
# ---------------------------------------------------------------------------
_IND_BENCHMARKS = [("^CRSLDX", "Nifty 500"), ("^NSEI", "Nifty 50")]

def _fetch_ind_benchmark():
    for ticker, label in _IND_BENCHMARKS:
        data, _ = ind_cache.get_price_history_bulk(
            [ticker], interval='1d', lookback_days=500, progress_callback=lambda *a: None
        )
        df = data.get(ticker)
        if df is not None and 'Close' in df.columns and len(df) >= 63:
            return df['Close'].dropna(), label
    return None, None


# ---------------------------------------------------------------------------
# Elliott Wave Analysis Engines
# ---------------------------------------------------------------------------

def _calculate_atr(df, period=14):
    high_low   = df['High'] - df['Low']
    high_close = (df['High'] - df['Close'].shift()).abs()
    low_close  = (df['Low']  - df['Close'].shift()).abs()
    tr = pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)
    return float(tr.rolling(window=period).mean().iloc[-1])


def _calculate_adx(df, period=14):
    high, low, close = df['High'], df['Low'], df['Close']
    up   = high.diff()
    down = -low.diff()
    plus_dm  = up.where((up > down) & (up > 0), 0.0)
    minus_dm = down.where((down > up) & (down > 0), 0.0)
    tr = pd.concat([high - low, (high - close.shift()).abs(), (low - close.shift()).abs()], axis=1).max(axis=1)
    atr14    = tr.ewm(alpha=1/period, adjust=False).mean()
    plus_di  = 100 * plus_dm.ewm(alpha=1/period, adjust=False).mean() / atr14
    minus_di = 100 * minus_dm.ewm(alpha=1/period, adjust=False).mean() / atr14
    dx = (100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)).fillna(0)
    adx = dx.ewm(alpha=1/period, adjust=False).mean()
    return round(float(adx.iloc[-1]), 1)


def _compute_rs(stock_close, bench_close):
    """Ratio-of-relatives RS over 63 trading days (consistent with rs_roc screener)."""
    try:
        s = stock_close.iloc[-63:] if len(stock_close) >= 63 else stock_close
        b = bench_close.reindex(s.index, method='ffill').dropna()
        s = s.reindex(b.index)
        if len(s) < 2 or len(b) < 2:
            return None
        s_ret = (s.iloc[-1] / s.iloc[0]) - 1
        b_ret = (b.iloc[-1] / b.iloc[0]) - 1
        if (1 + b_ret) == 0:
            return None
        return round(((1 + s_ret) / (1 + b_ret) - 1) * 100, 1)
    except Exception:
        return None


def _clean_pivots(raw_pivots):
    """Merge consecutive same-type pivots, keeping the more extreme one."""
    clean = []
    for p in raw_pivots:
        if not clean:
            clean.append(p)
        elif clean[-1]['type'] == p['type']:
            if p['type'] == 'HIGH' and p['price'] > clean[-1]['price']:
                clean[-1] = p
            elif p['type'] == 'LOW' and p['price'] < clean[-1]['price']:
                clean[-1] = p
        else:
            clean.append(p)
    return clean

def _wave2_setup(p0, p1, p2, df, atr, retrace_lo, retrace_hi, staleness_bars=12):
    """Given three pivots LOW→HIGH→LOW, check for Wave 2 completion setup."""
    if p0['type'] != 'LOW' or p1['type'] != 'HIGH' or p2['type'] != 'LOW':
        return None
    w1_height = p1['price'] - p0['price']
    if w1_height <= 0 or p2['price'] <= p0['price']:
        return None
    retrace = (p1['price'] - p2['price']) / w1_height
    bars_since_w2 = len(df) - 1 - p2['idx']
    if not (retrace_lo <= retrace <= retrace_hi and bars_since_w2 <= staleness_bars):
        return None
    entry  = round(float(df['Close'].iloc[-1]), 2)
    sl     = round(p2['price'] - 0.5 * atr, 2)
    tgt2   = round(p2['price'] + 1.618 * w1_height, 2)
    risk   = entry - sl
    if risk <= 0:
        return None
    rr = (tgt2 - entry) / risk
    if rr < 1.5:
        return None
    return {
        'entry':      entry,
        'stop_loss':  sl,
        'target_1':   round(p1['price'], 2),
        'target_2':   tgt2,
        'rr':         round(rr, 2),
        'retrace':    f"{round(retrace * 100, 1)}%",
        'w1_high':    round(p1['price'], 2),
        'w2_low':     round(p2['price'], 2),
        'bars_since': bars_since_w2,
    }


# Engine 1 — NumPy local-extrema (scipy-compatible peak detection without scipy)
def scan_numpy_extrema(df, symbol, sector):
    """
    Finds local highs/lows using a rolling window comparison.
    Distance = 5 bars minimum between pivots (mirrors scipy find_peaks distance=5).
    Fibonacci retracement window: 38.2% – 78.6%
    """
    if len(df) < 60:
        return None
    try:
        atr    = _calculate_atr(df)
        highs  = df['High'].values
        lows   = df['Low'].values
        n      = len(df)
        dist   = 5

        peak_idxs   = [i for i in range(dist, n - dist)
                       if highs[i] == max(highs[i - dist: i + dist + 1])]
        valley_idxs = [i for i in range(dist, n - dist)
                       if lows[i]  == min(lows[i - dist: i + dist + 1])]

        raw = sorted(
            [{'type': 'HIGH', 'price': highs[i], 'idx': i} for i in peak_idxs] +
            [{'type': 'LOW',  'price': lows[i],  'idx': i} for i in valley_idxs],
            key=lambda x: x['idx']
        )
        clean = _clean_pivots(raw)
        if len(clean) < 3:
            return None

        result = _wave2_setup(clean[-3], clean[-2], clean[-1], df, atr, 0.382, 0.786)
        if result:
            result.update({'symbol': symbol, 'sector': sector})
            return result
    except Exception:
        pass
    return None


# Engine 2 — ZigZag percentage swing reversal
def scan_zigzag(df, symbol, sector, threshold=0.05):
    """
    Only registers a pivot after a threshold% directional reversal.
    Cleans out micro-noise and identifies structural macro swings.
    Fibonacci retracement window: 38.2% – 70%
    """
    if len(df) < 60:
        return None
    try:
        atr    = _calculate_atr(df)
        closes = df['Close'].values
        pivots = []
        trend  = 1
        last_high, last_low = closes[0], closes[0]
        last_high_idx = last_low_idx = 0

        for i, p in enumerate(closes):
            if trend == 1:
                if p > last_high:
                    last_high, last_high_idx = p, i
                elif p < last_high * (1 - threshold):
                    pivots.append({'type': 'HIGH', 'price': last_high, 'idx': last_high_idx})
                    last_low, last_low_idx = p, i
                    trend = -1
            else:
                if p < last_low:
                    last_low, last_low_idx = p, i
                elif p > last_low * (1 + threshold):
                    pivots.append({'type': 'LOW', 'price': last_low, 'idx': last_low_idx})
                    last_high, last_high_idx = p, i
                    trend = 1

        if len(pivots) < 3:
            return None

        result = _wave2_setup(pivots[-3], pivots[-2], pivots[-1], df, atr, 0.382, 0.70, staleness_bars=15)
        if result:
            result.update({'symbol': symbol, 'sector': sector})
            return result
    except Exception:
        pass
    return None


# Engine 3 — Rolling window extrema + volume confirmation
def scan_rolling_volume(df, symbol, sector, window=5):
    """
    5-day rolling window extrema, requires above-average volume at the time
    of Wave 2 low to confirm accumulation / institutional demand.
    """
    if len(df) < 60:
        return None
    try:
        atr     = _calculate_atr(df)
        rolling_high = df['High'].rolling(window=window, center=True).max()
        rolling_low  = df['Low'].rolling(window=window, center=True).min()
        vol_avg = df['Volume'].rolling(20).mean()

        raw = []
        for i in range(window, len(df) - window):
            if df['High'].iloc[i] == rolling_high.iloc[i]:
                raw.append({'type': 'HIGH', 'price': float(df['High'].iloc[i]), 'idx': i})
            elif df['Low'].iloc[i] == rolling_low.iloc[i]:
                raw.append({'type': 'LOW', 'price': float(df['Low'].iloc[i]), 'idx': i})

        clean = _clean_pivots(raw)
        if len(clean) < 3:
            return None

        p0, p1, p2 = clean[-3], clean[-2], clean[-1]

        # Volume confirmation at the Wave 2 bottom
        w2_vol    = float(df['Volume'].iloc[p2['idx']])
        w2_avgvol = float(vol_avg.iloc[p2['idx']]) if not pd.isna(vol_avg.iloc[p2['idx']]) else 0
        vol_confirm = (w2_vol >= 0.8 * w2_avgvol) if w2_avgvol > 0 else True

        if not vol_confirm:
            return None

        result = _wave2_setup(p0, p1, p2, df, atr, 0.35, 0.65)
        if result:
            result.update({
                'symbol':     symbol,
                'sector':     sector,
                'vol_ratio':  round(w2_vol / w2_avgvol, 2) if w2_avgvol > 0 else None,
            })
            return result
    except Exception:
        pass
    return None


# ---------------------------------------------------------------------------
# Background Scan
# ---------------------------------------------------------------------------

def run_scan(source_path, source_name, use_vol_filter=True):
    _set_progress(active=True, processed=0, total=0, current_symbol="", stage="loading_symbols", error=None)

    stock_list = load_symbols()
    if not stock_list:
        _set_progress(active=False, stage="error", error="Could not load symbols.")
        return

    yf_symbols  = [s['Symbol'] if s['Symbol'].endswith('.NS') else f"{s['Symbol']}.NS" for s in stock_list]
    sym_to_item = {yf: item for yf, item in zip(yf_symbols, stock_list)}

    _set_progress(stage="fetching_benchmark", total=len(yf_symbols))
    bench_close, bench_label = _fetch_ind_benchmark()

    _set_progress(stage="fetching_prices", total=len(yf_symbols))
    price_data, fetch_report = ind_cache.get_price_history_bulk(
        yf_symbols, interval='1d', lookback_days=400,
        progress_callback=lambda i, t, s: _set_progress(stage="fetching_prices", processed=i, total=t, current_symbol=s)
    )
    price_data_asof = latest_bar_date(price_data)

    _set_progress(stage="screening", processed=0, total=len(yf_symbols))

    scipy_results   = []
    zigzag_results  = []
    rolling_results = []

    for i, yf_sym in enumerate(yf_symbols):
        _set_progress(processed=i, current_symbol=yf_sym)
        item = sym_to_item[yf_sym]
        df   = price_data.get(yf_sym)
        if df is None or len(df) < 60:
            continue

        symbol = item['Symbol']
        sector = item.get('Sector', 'Unknown')

        try:
            close   = df['Close'].dropna()
            ema200  = close.ewm(span=200, adjust=False).mean()
            vol_avg = df['Volume'].rolling(20).mean()

            if close.iloc[-1] <= ema200.iloc[-1]:
                continue
            if pd.isna(vol_avg.iloc[-1]) or vol_avg.iloc[-1] < 50_000:
                continue

            # ADX filter — trend must be established (ADX >= 15)
            adx_val = _calculate_adx(df)
            if adx_val < 15:
                continue

            # RS filter — stock must outperform benchmark over 63 days (RS > 0)
            rs_val = _compute_rs(close, bench_close) if bench_close is not None else None
            if rs_val is not None and rs_val <= 0:
                continue

            # Today's volume confirmation — current bar volume >= 1× 20-day avg (optional filter)
            today_vol     = float(df['Volume'].iloc[-1])
            today_avg_vol = float(vol_avg.iloc[-1]) if not pd.isna(vol_avg.iloc[-1]) else 0
            today_vol_ratio = round(today_vol / today_avg_vol, 2) if today_avg_vol > 0 else None
            if use_vol_filter and today_vol_ratio is not None and today_vol_ratio < 1.0:
                continue

            def _tag(r):
                if r:
                    r['adx']            = adx_val
                    r['rs']             = rs_val
                    r['today_vol_ratio'] = today_vol_ratio
                return r

            # Engine 1
            r = _tag(scan_numpy_extrema(df, symbol, sector))
            if r:
                scipy_results.append(r)

            # Engine 2
            r = _tag(scan_zigzag(df, symbol, sector))
            if r:
                zigzag_results.append(r)

            # Engine 3
            r = _tag(scan_rolling_volume(df, symbol, sector))
            if r:
                rolling_results.append(r)
        except Exception as e:
            print(f"[elliott] Error {yf_sym}: {e}")

    # Sort each by R:R descending
    for lst in (scipy_results, zigzag_results, rolling_results):
        lst.sort(key=lambda x: x['rr'], reverse=True)

    last_time    = datetime.now().strftime("%d-%b-%Y %H:%M:%S")
    scanned_count = len(yf_symbols)
    total_passed  = len(scipy_results) + len(zigzag_results) + len(rolling_results)

    # Flat deduplicated list for Signal Convergence (_load_json looks for 'results' key)
    seen_flat = set()
    flat_results = []
    for s in scipy_results + zigzag_results + rolling_results:
        sym = s.get('symbol', '')
        if sym and sym not in seen_flat:
            seen_flat.add(sym)
            flat_results.append({'symbol': sym, 'sector': s.get('sector', '')})

    payload = {
        'sections': {
            'scipy':   scipy_results,
            'zigzag':  zigzag_results,
            'rolling': rolling_results,
        },
        'results':         flat_results,
        'time':            last_time,
        'source':          source_name,
        'scanned_count':   scanned_count,
        'passed_count':    total_passed,
        'price_data_asof': price_data_asof,
        'cache_hits':      fetch_report['from_cache'],
        'yf_fetches':      fetch_report['fetched'],
    }

    snapshot_filename = f"snapshot_ew_{uuid.uuid4().hex}.json"
    with open(os.path.join(SNAPSHOT_DIR, snapshot_filename), 'w') as f:
        json.dump(payload, f)
    with open(RESULTS_JSON, 'w') as f:
        json.dump(payload, f)

    history = _load_history()
    history.insert(0, {
        "time":            last_time,
        "source":          source_name,
        "count":           total_passed,
        "count_scipy":     len(scipy_results),
        "count_zigzag":    len(zigzag_results),
        "count_rolling":   len(rolling_results),
        "price_data_asof": price_data_asof,
        "snapshot_file":   snapshot_filename,
    })
    history = history[:HISTORY_LIMIT]
    with open(HISTORY_JSON, 'w') as f:
        json.dump(history, f)

    _prune_snapshots([h['snapshot_file'] for h in history if h.get('snapshot_file')])
    _set_progress(active=False, stage="done", current_symbol="")


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@elliott_bp.route("/elliott-wave-screener-ind", methods=["GET", "POST"])
@login_required
def elliott_wave_view():
    if request.method == "POST":
        if _get_progress()["active"]:
            return redirect(url_for('elliott_wave_screener.elliott_wave_view', scanning=1))

        file           = request.files.get('file')
        use_default    = request.form.get('use_default') == '1'
        use_vol_filter = request.form.get('vol_filter', '1') == '1'

        if file and file.filename != '':
            from werkzeug.utils import secure_filename
            fname = secure_filename(file.filename)
            dest  = os.path.join(UPLOAD_FOLDER, fname)
            file.save(dest)
            with open(LAST_CSV_CONFIG, 'w') as f:
                json.dump({'path': dest, 'name': fname}, f)
            source_path, source_name = dest, fname
        elif use_default:
            source_path, source_name = DEFAULT_IND_CSV, DEFAULT_IND_LABEL
        else:
            source_path, source_name, _ = _get_active_source()

        t = threading.Thread(target=run_scan, args=(source_path, source_name, use_vol_filter), daemon=True)
        t.start()
        return redirect(url_for('elliott_wave_screener.elliott_wave_view', scanning=1))

    # GET — load last results
    scanning    = request.args.get('scanning') == '1'
    scan_error  = None
    restored    = False
    sections    = {'scipy': [], 'zigzag': [], 'rolling': []}
    meta        = {}

    restore_id = request.args.get('restore')
    if restore_id:
        snap_path = os.path.join(SNAPSHOT_DIR, restore_id)
        if os.path.exists(snap_path):
            try:
                with open(snap_path) as f:
                    data = json.load(f)
                sections = data.get('sections', sections)
                meta     = data
                restored = True
            except Exception:
                scan_error = "Could not restore snapshot."
    elif os.path.exists(RESULTS_JSON):
        try:
            with open(RESULTS_JSON) as f:
                data = json.load(f)
            sections = data.get('sections', sections)
            meta     = data
        except Exception:
            pass

    source_path, source_name, is_default = _get_active_source()
    history = _load_history()

    return render_template(
        "elliott_wave_screener_ind.html",
        scanning=scanning,
        scan_error=scan_error,
        restored=restored,
        scipy_stocks=sections.get('scipy', []),
        zigzag_stocks=sections.get('zigzag', []),
        rolling_stocks=sections.get('rolling', []),
        last_time=meta.get('time'),
        source_name=meta.get('source', source_name),
        scanned_count=meta.get('scanned_count'),
        passed_count=meta.get('passed_count'),
        price_data_asof=meta.get('price_data_asof'),
        cache_hits=meta.get('cache_hits'),
        yf_fetches=meta.get('yf_fetches'),
        history=history,
        is_default_source=is_default,
        active_file=None if is_default else source_name,
        default_label=DEFAULT_IND_LABEL,
    )


@elliott_bp.route("/elliott-wave-screener-ind/clear-source", methods=["POST"])
@login_required
def elliott_wave_ind_clear_source():
    try:
        if os.path.exists(LAST_CSV_CONFIG):
            os.remove(LAST_CSV_CONFIG)
    except OSError:
        pass
    return redirect(url_for('elliott_wave_screener.elliott_wave_view'))


@elliott_bp.route("/elliott-wave-screener-ind/progress")
@login_required
def elliott_wave_progress():
    return jsonify(_get_progress())


@elliott_bp.route("/elliott-wave-screener-ind/export")
@login_required
def elliott_wave_export():
    if not os.path.exists(RESULTS_JSON):
        return redirect(url_for('elliott_wave_screener.elliott_wave_view'))
    with open(RESULTS_JSON) as f:
        data = json.load(f)
    sections = data.get('sections', {})
    rows = []
    for engine, stocks in sections.items():
        for s in stocks:
            rows.append({
                'Engine': engine.upper(),
                'Symbol': s.get('symbol', ''),
                'Sector': s.get('sector', ''),
                'Entry':  s.get('entry', ''),
                'StopLoss': s.get('stop_loss', ''),
                'Target1':  s.get('target_1', ''),
                'Target2':  s.get('target_2', ''),
                'RR':       s.get('rr', ''),
                'Retrace':  s.get('retrace', ''),
                'W1High':   s.get('w1_high', ''),
                'W2Low':    s.get('w2_low', ''),
            })
    if not rows:
        return redirect(url_for('elliott_wave_screener.elliott_wave_view'))
    df_out = pd.DataFrame(rows)
    csv_path = os.path.join(UPLOAD_FOLDER, 'elliott_wave_export.csv')
    df_out.to_csv(csv_path, index=False)
    return send_file(csv_path, as_attachment=True, download_name='elliott_wave_screener.csv')


@elliott_bp.route("/elliott-wave-screener-ind/theory-guide")
@login_required
def elliott_wave_theory_guide():
    return render_template("elliott_wave_theory_guide.html")


@elliott_bp.route("/elliott-wave-screener-ind/screener-guide")
@login_required
def elliott_wave_screener_guide():
    return render_template("elliott_wave_screener_guide.html")
