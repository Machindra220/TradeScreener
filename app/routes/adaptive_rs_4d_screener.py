import os
import json
import uuid
import threading
import numpy as np
import pandas as pd
import yfinance as yf
from datetime import datetime, timedelta
from io import StringIO
import requests
from flask import Blueprint, render_template, request, send_file, session, redirect, jsonify

from app.services.market_data_cache import ind_cache, us_cache, latest_bar_date

adaptive_4d_bp = Blueprint("adaptive_4d", __name__)

_lock     = threading.Lock()
_progress = {"running": False, "pct": 0, "msg": "Idle", "processed": 0, "total": 0}

_PROJECT_ROOT     = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
UPLOAD_FOLDER     = os.path.join(_PROJECT_ROOT, 'uploads', 'adaptive_4d')
_SECTORS_DIR      = os.path.join(_PROJECT_ROOT, 'data', 'sectors')
RESULTS_JSON      = os.path.join(UPLOAD_FOLDER, 'last_adaptive_4d_results.json')       # legacy combined
RESULTS_JSON_IND  = os.path.join(UPLOAD_FOLDER, 'last_adaptive_4d_results_ind.json')
RESULTS_JSON_US   = os.path.join(UPLOAD_FOLDER, 'last_adaptive_4d_results_us.json')
HISTORY_CACHE_DIR = os.path.join(UPLOAD_FOLDER, 'history_cache')
DEFAULT_IND_CSV   = os.path.join(_PROJECT_ROOT, 'data', 'nifty_500.csv')

os.makedirs(UPLOAD_FOLDER,     exist_ok=True)
os.makedirs(HISTORY_CACHE_DIR, exist_ok=True)

def _results_json(market):
    return RESULTS_JSON_IND if market == 'INDIA' else RESULTS_JSON_US

LB_3M = 55
LB_6M = 122
MIN_RS_STREAK = 3   # minimum consecutive positive RS ratio days required

# ── Sector lookup from data/sectors/*.csv ────────────────────────────────────

def _build_sector_lookup() -> dict:
    """Build {SYMBOL: sector_name} from data/sectors/*.csv filenames."""
    lookup = {}
    if not os.path.isdir(_SECTORS_DIR):
        return lookup
    for fname in os.listdir(_SECTORS_DIR):
        if not fname.endswith('.csv'):
            continue
        raw  = fname.replace('nifty-', '').replace('.csv', '')
        name = ' '.join(w.upper() if w.lower() in ('it', 'fmcg') else w.capitalize()
                        for w in raw.split('-'))
        try:
            df  = pd.read_csv(os.path.join(_SECTORS_DIR, fname), encoding='latin-1')
            col = next((c for c in df.columns if c.strip().lower() in ('symbol', 'ticker')), None)
            if col is None:
                continue
            for sym in df[col].dropna():
                lookup[str(sym).strip().upper()] = name
        except Exception:
            pass
    return lookup

_SECTOR_LOOKUP: dict = {}   # populated lazily on first scan


# ── Universe loaders ──────────────────────────────────────────────────────────

def _load_screener_json(path):
    if not os.path.exists(path):
        return []
    with open(path) as f:
        try:
            d = json.load(f)
        except Exception:
            return []
    stocks = d.get('stocks', d) if isinstance(d, dict) else d
    if not isinstance(stocks, list):
        return []
    result = []
    for s in stocks:
        sym = s.get('symbol_clean') or s.get('symbol', '')
        sym = str(sym).strip().upper().replace('.NS', '')
        if sym:
            result.append({'symbol': sym, 'sector': s.get('sector', 'Unknown')})
    return result


SCREENER_SOURCES = {
    # key: (label, india_path, us_path)
    'default':  ('Full Index (Default)',   None, None),
    'ibd':      ('IBD SmartSelect',
                 'uploads/ibd_india/last_ibd_india_results.json',
                 'uploads/ibd_us/last_ibd_us_results.json'),
    'volar':    ('Volar Stage-2',
                 'uploads/volar_ind/last_volar_results.json',
                 'uploads/volar_us/last_volar_us_results.json'),
    'rs_roc':   ('RS/ROC Momentum',
                 'uploads/rs_roc/last_rs_roc_results.json',
                 'uploads/rs_roc_us/last_rs_roc_us_results.json'),
    'launchpad': ('Stage-2 Launchpad (India)',
                  'uploads/stage2_launchpad/last_launchpad_results.json',
                  None),
}


def get_stock_list(source_key, market):
    src = SCREENER_SOURCES.get(source_key, SCREENER_SOURCES['default'])
    path = src[1] if market == 'INDIA' else src[2]
    if path:
        stocks = _load_screener_json(path)
        if stocks:
            return stocks, src[0]
    # fallback to full index
    if market == 'INDIA':
        return fetch_nifty500_with_sectors(), "Nifty 500 Index (Default)"
    else:
        return fetch_snp500_with_sectors(), "S&P 500 Index (Default)"


def fetch_snp500_with_sectors():
    url = 'https://en.wikipedia.org/wiki/List_of_S%26P_500_companies'
    headers = {'User-Agent': 'Mozilla/5.0'}
    try:
        response = requests.get(url, headers=headers, timeout=10)
        tables = pd.read_html(StringIO(response.text))
        df = tables[0]
        df['Symbol'] = df['Symbol'].str.replace('.', '-', regex=False)
        return df[['Symbol', 'GICS Sector']].rename(columns={'Symbol': 'symbol', 'GICS Sector': 'sector'}).to_dict('records')
    except Exception as e:
        print(f"Error fetching S&P 500: {e}")
        return []


def fetch_nifty500_with_sectors():
    global _SECTOR_LOOKUP
    if not _SECTOR_LOOKUP:
        _SECTOR_LOOKUP = _build_sector_lookup()

    # Use local CSV first (reliable); fall back to live NSE URL
    if os.path.exists(DEFAULT_IND_CSV):
        try:
            try:
                df = pd.read_csv(DEFAULT_IND_CSV, encoding='utf-8-sig')
            except Exception:
                df = pd.read_csv(DEFAULT_IND_CSV, encoding='latin-1')
            df.columns = [str(c).lstrip('﻿').strip() for c in df.columns]
            col_map = {c.lower(): c for c in df.columns}
            sym_col = next((col_map[k] for k in ('symbol', 'ticker') if k in col_map), None)
            sec_col = next((col_map[k] for k in ('industry', 'sector', 'gics sector') if k in col_map), None)
            if sym_col:
                records = []
                for _, row in df.iterrows():
                    sym = str(row[sym_col]).strip().upper().replace('.NS', '')
                    # Prefer CSV sector; fall back to sectors-dir lookup
                    if sec_col:
                        sec = str(row[sec_col]).strip()
                        if sec.lower() in ('unknown', 'nan', ''):
                            sec = _SECTOR_LOOKUP.get(sym, 'Unknown')
                    else:
                        sec = _SECTOR_LOOKUP.get(sym, 'Unknown')
                    if sym:
                        records.append({'symbol': sym, 'sector': sec})
                return records
        except Exception as e:
            print(f"[Adaptive 4D] Local CSV read failed: {e}")
    # Fallback: live NSE URL
    try:
        df = pd.read_csv("https://archives.nseindia.com/content/indices/ind_nifty500list.csv")
        records = []
        for _, row in df.iterrows():
            sym = str(row['Symbol']).strip().upper()
            sec = str(row.get('Industry', '')).strip() or _SECTOR_LOOKUP.get(sym, 'Unknown')
            records.append({'symbol': sym, 'sector': sec})
        return records
    except Exception as e:
        print(f"[Adaptive 4D] NSE URL fetch failed: {e}")
        return []


# ── DataFrame column normaliser (handles MultiIndex from cache bulk fetch) ────

def _normalise_df(df, sym=None):
    if df is None or df.empty:
        return None
    cols = df.columns
    if isinstance(cols, pd.MultiIndex) or (len(cols) > 0 and isinstance(cols[0], tuple)):
        if sym is not None:
            for cand in [sym, sym.replace('.NS', ''), sym + '.NS']:
                try:
                    sliced = df.xs(cand, axis=1, level=1)
                    sliced.columns = [c.title() for c in sliced.columns]
                    return sliced
                except KeyError:
                    pass
        flat = {}
        for c in cols:
            field = c[0] if isinstance(c, tuple) else c
            if field.lower() in ('open', 'high', 'low', 'close', 'volume'):
                flat[c] = field.title()
        if flat:
            df = df[list(flat.keys())].copy()
            df.columns = list(flat.values())
            return df
        return None
    df = df.copy()
    df.columns = [c.title() if isinstance(c, str) and c.lower() in
                  ('open', 'high', 'low', 'close', 'volume') else c for c in df.columns]
    return df


# ── Core screening logic ──────────────────────────────────────────────────────

def _consecutive_up_streak(series):
    """Return count of consecutive positive values ending at the tail of series."""
    streak = 0
    for v in reversed(series.values.tolist()):
        if v > 0:
            streak += 1
        else:
            break
    return streak


def compute_volar_metric(prices):
    if len(prices) < 2:
        return 0.0
    returns = prices.pct_change().dropna()
    std = returns.std()
    total_ret = (prices.iloc[-1] / prices.iloc[0]) - 1
    return round(total_ret / std, 2) if std != 0 else 0.0


def process_screening_pipeline(stock_list, market_type="US"):
    global _SECTOR_LOOKUP
    if market_type == "INDIA" and not _SECTOR_LOOKUP:
        _SECTOR_LOOKUP = _build_sector_lookup()

    cache      = ind_cache if market_type == "INDIA" else us_cache
    benchmark  = "^NSEI"  if market_type == "INDIA" else "^GSPC"
    sector_map = {s['symbol']: s['sector'] for s in stock_list}

    yf_symbols = [
        f"{s['symbol']}.NS" if market_type == "INDIA" else s['symbol']
        for s in stock_list
    ]
    sym_to_clean = {yf: s['symbol'] for yf, s in zip(yf_symbols, stock_list)}

    lookback_days = (LB_6M + 50) * 2  # ~340 calendar days covers 6M trading days

    # ── Fetch benchmark ───────────────────────────────────────────────────────
    bench_data, _ = cache.get_price_history_bulk(
        [benchmark], interval='1d', lookback_days=lookback_days,
        progress_callback=lambda *a: None,
    )
    bench_df = _normalise_df(bench_data.get(benchmark), benchmark)
    if bench_df is None or 'Close' not in bench_df.columns or len(bench_df) < LB_6M:
        print(f"[Adaptive 4D] Benchmark {benchmark} unavailable.")
        return []
    bench_close = bench_df['Close'].dropna()
    if getattr(bench_close.index, 'tz', None) is not None:
        bench_close.index = bench_close.index.tz_localize(None)

    # ── Bulk-fetch all symbols via shared cache ───────────────────────────────
    print(f"[Adaptive 4D] Fetching {len(yf_symbols)} symbols via cache ({market_type})…")
    price_data, fetch_report = cache.get_price_history_bulk(
        yf_symbols, interval='1d', lookback_days=lookback_days,
        progress_callback=lambda *a: None,
    )
    _n, _ch, _yf, _fl = (len(yf_symbols), fetch_report['from_cache'],
                          fetch_report['fetched'],  fetch_report['failed'])
    print(f"[Adaptive 4D] Cache: {_ch}/{_n}  Fetched: {_yf}  Failed: {len(_fl)}")

    raw_candidates = []
    _data_gaps     = 0
    _below_streak  = 0

    for yf_sym in yf_symbols:
        sym = sym_to_clean[yf_sym]
        df  = _normalise_df(price_data.get(yf_sym), yf_sym)
        if df is None or df.empty or 'Close' not in df.columns:
            _data_gaps += 1
            continue
        try:
            stock_close = df['Close'].dropna()
            if getattr(stock_close.index, 'tz', None) is not None:
                stock_close.index = stock_close.index.tz_localize(None)

            if len(stock_close) < LB_6M:
                _data_gaps += 1
                continue

            # Align benchmark to this stock's trading dates
            bench_aligned = bench_close.reindex(stock_close.index).ffill()

            # ── RS ratio streak filter ────────────────────────────────────────
            lookback = 15
            aligned_stock = stock_close.tail(lookback)
            aligned_bench = bench_aligned.reindex(aligned_stock.index).dropna()
            aligned_stock = aligned_stock.reindex(aligned_bench.index)

            if len(aligned_bench) < MIN_RS_STREAK:
                _below_streak += 1
                continue

            rs_ratio_series = aligned_stock / aligned_bench
            rs_deltas = rs_ratio_series.diff().dropna()

            if len(rs_deltas) < MIN_RS_STREAK:
                _below_streak += 1
                continue

            streak = _consecutive_up_streak(rs_deltas)
            if streak < MIN_RS_STREAK:
                _below_streak += 1
                continue

            # ── 3M metrics ───────────────────────────────────────────────────
            current_price = float(stock_close.iloc[-1])
            s_3m          = float(stock_close.iloc[-LB_3M])
            b_3m          = float(bench_aligned.iloc[-LB_3M])
            perf_3m       = (current_price / s_3m) - 1
            bench_perf_3m = (float(bench_aligned.iloc[-1]) / b_3m) - 1
            rs_raw_3m     = perf_3m - bench_perf_3m
            volar_3m      = compute_volar_metric(stock_close.iloc[-LB_3M:])

            # ── 6M metrics ───────────────────────────────────────────────────
            s_6m          = float(stock_close.iloc[-LB_6M])
            b_6m          = float(bench_aligned.iloc[-LB_6M])
            perf_6m       = (current_price / s_6m) - 1
            bench_perf_6m = (float(bench_aligned.iloc[-1]) / b_6m) - 1
            rs_raw_6m     = perf_6m - bench_perf_6m

            # ── Phase 1: next-day conviction metrics ─────────────────────────
            # Close-to-High % (last day): how close the close was to the day's high
            day_high = float(df['High'].iloc[-1]) if 'High' in df.columns else current_price
            close_to_high_pct = round((current_price / day_high) * 100, 1) if day_high > 0 else 0.0

            # Relative Volume (RVOL): today's volume vs 20-day average
            # vol_expanding: last 10-day avg > prior 10-day avg (Weinstein volume trend)
            rvol = 0.0
            vol_expanding = False
            if 'Volume' in df.columns:
                vol_series = df['Volume'].dropna()
                if len(vol_series) >= 21:
                    avg_vol = float(vol_series.iloc[-21:-1].mean())
                    today_vol = float(vol_series.iloc[-1])
                    rvol = round(today_vol / avg_vol, 2) if avg_vol > 0 else 0.0
                if len(vol_series) >= 20:
                    avg_vol_recent = float(vol_series.iloc[-10:].mean())
                    avg_vol_prior  = float(vol_series.iloc[-20:-10].mean())
                    vol_expanding  = avg_vol_prior > 0 and avg_vol_recent > avg_vol_prior

            # Distance from 52-week high %
            lookback_52w = min(252, len(stock_close))
            high_52w = float(stock_close.iloc[-lookback_52w:].max())
            dist_52w_high_pct = round((high_52w - current_price) / high_52w * 100, 1) if high_52w > 0 else 0.0

            # RS slope: linear regression of RS line (stock/benchmark ratio) over 15 days.
            LB_SLOPE = 15
            rs_slope = 0.0
            if len(stock_close) >= LB_SLOPE:
                rs_line   = stock_close.iloc[-LB_SLOPE:].values / bench_aligned.reindex(stock_close.iloc[-LB_SLOPE:].index).ffill().values
                x         = np.arange(LB_SLOPE, dtype=float)
                slope_raw = np.polyfit(x, rs_line, 1)[0]
                mean_rs   = rs_line.mean()
                rs_slope  = round(float(slope_raw / mean_rs * 100), 4) if mean_rs > 0 else 0.0

            # sector: use sector_map first, fall back to sector lookup for India
            sector = sector_map.get(sym, 'Unknown')
            if sector == 'Unknown' and _SECTOR_LOOKUP:
                sector = _SECTOR_LOOKUP.get(sym, 'Unknown')

            raw_candidates.append({
                "symbol":            sym,
                "sector":            sector,
                "price":             round(current_price, 2),
                "rs_streak":         streak,
                "rs_slope":          rs_slope,
                "rs_raw_3m":         rs_raw_3m,
                "rs_raw_6m":         rs_raw_6m,
                "volar_3m":          volar_3m,
                "perf_3m":           round(perf_3m * 100, 2),
                "perf_6m":           round(perf_6m * 100, 2),
                "close_to_high_pct": close_to_high_pct,
                "rvol":              rvol,
                "vol_expanding":     vol_expanding,
                "dist_52w_high_pct": dist_52w_high_pct,
            })
        except Exception as e:
            print(f"  [Adaptive 4D] Error {yf_sym}: {e}")
            continue

    if not raw_candidates:
        return []

    df = pd.DataFrame(raw_candidates)
    df['rs_pct_3m'] = df['rs_raw_3m'].rank(pct=True).mul(100).round(0).astype(int)
    df['rs_pct_6m'] = df['rs_raw_6m'].rank(pct=True).mul(100).round(0).astype(int)

    # ── Composite Next-Day Score (0–100) ─────────────────────────────────────
    # Weights: RS streak (30%) + RVOL (35%) + Close-to-High (25%) + 52W proximity (10%)
    streak_max = df['rs_streak'].max() or 1
    rvol_cap   = df['rvol'].clip(upper=4.0)
    cth_norm   = (df['close_to_high_pct'] - 90).clip(lower=0) / 10  # 90–100% → 0–1
    prox_norm  = (1 - df['dist_52w_high_pct'].clip(upper=20) / 20)   # 0% away=1, 20%+=0

    streak_score = (df['rs_streak'] / streak_max) * 30
    rvol_score   = (rvol_cap / 4.0) * 35
    cth_score    = cth_norm * 25
    prox_score   = prox_norm * 10

    df['nd_score'] = (streak_score + rvol_score + cth_score + prox_score).round(1)

    # Inject rolling RS history
    existing_history = {}
    if os.path.exists(RESULTS_JSON):
        with open(RESULTS_JSON) as f:
            try:
                old = json.load(f).get('stocks', [])
                existing_history = {s['symbol']: {'rs3_h': s.get('rs3_h', []), 'rs6_h': s.get('rs6_h', [])} for s in old}
            except Exception:
                pass

    def inject_history(row):
        h = existing_history.get(row['symbol'], {'rs3_h': [], 'rs6_h': []})
        row['rs3_h'] = (h['rs3_h'] + [row['rs_pct_3m']])[-5:]
        row['rs6_h'] = (h['rs6_h'] + [row['rs_pct_6m']])[-5:]
        row['rs3_up'] = len(row['rs3_h']) > 1 and all(x < y for x, y in zip(row['rs3_h'], row['rs3_h'][1:]))
        row['rs6_up'] = len(row['rs6_h']) > 1 and all(x < y for x, y in zip(row['rs6_h'], row['rs6_h'][1:]))
        return row

    df = df.apply(inject_history, axis=1)
    df.sort_values(by=['rs_streak', 'rs_pct_3m'], ascending=[False, False], inplace=True)
    df.reset_index(drop=True, inplace=True)
    df['rank'] = df.index + 1

    scan_stats = {
        "scanned_count":  len(yf_symbols),
        "passed_count":   len(df),
        "data_gaps":      _data_gaps,
        "below_streak":   _below_streak,
        "cache_hits":     fetch_report.get('from_cache', 0),
        "yf_fetches":     fetch_report.get('fetched', 0),
    }
    return df.to_dict(orient="records"), scan_stats


# ── Background scan runner ────────────────────────────────────────────────────

def _run_scan(stock_list, market, source_display):
    try:
        total = len(stock_list)
        with _lock:
            _progress.update({"total": total, "pct": 5, "msg": f"Downloading data for {total} symbols…"})

        results, scan_stats = process_screening_pipeline(stock_list, market_type=market)
        last_time = datetime.now().strftime("%d-%b-%Y %H:%M:%S")

        snapshot_id   = f"snap_4d_{uuid.uuid4().hex}"
        snapshot_path = os.path.join(HISTORY_CACHE_DIR, f"{snapshot_id}.json")
        with open(snapshot_path, 'w') as f:
            json.dump(results, f)

        meta_file = os.path.join(HISTORY_CACHE_DIR, f'meta_history_{market.lower()}.json')
        history_meta = []
        if os.path.exists(meta_file):
            with open(meta_file) as f:
                history_meta = json.load(f)
        history_meta.insert(0, {"snapshot_id": snapshot_id, "time": last_time, "count": len(results), "source": source_display})
        history_meta = history_meta[:5]
        with open(meta_file, 'w') as f:
            json.dump(history_meta, f)

        rj = _results_json(market)
        with open(rj, 'w') as f:
            json.dump({'stocks': results, 'time': last_time, 'market': market,
                       'source_name': source_display, **scan_stats}, f)
        # keep legacy file in sync for backward compat
        with open(RESULTS_JSON, 'w') as f:
            json.dump({'stocks': results, 'time': last_time, 'market': market, 'source_name': source_display}, f)

    except Exception as e:
        with _lock:
            _progress["msg"] = f"Error: {e}"
        import traceback; traceback.print_exc()
    finally:
        with _lock:
            _progress.update({"running": False, "pct": 100})


# ── Routes ────────────────────────────────────────────────────────────────────

@adaptive_4d_bp.route("/adaptive-rs-4d/progress")
def adaptive_4d_progress():
    with _lock:
        return jsonify(dict(_progress))


@adaptive_4d_bp.route("/adaptive-rs-4d", methods=["GET", "POST"])
def adaptive_4d_process():
    """Legacy combined route — redirects to the dedicated India/US pages."""
    market = request.args.get('market', 'INDIA').upper()
    if market == 'US':
        return redirect('/adaptive-rs-4d-us')
    return redirect('/adaptive-rs-4d-india')


@adaptive_4d_bp.route("/restore-adaptive-4d/<snapshot_id>", methods=["GET", "POST"])
def restore_adaptive_4d_snapshot(snapshot_id):
    market = request.args.get('market', 'US').upper()
    snap   = os.path.join(HISTORY_CACHE_DIR, f"{snapshot_id}.json")
    if os.path.exists(snap):
        with open(snap) as f:
            records = json.load(f)
        payload = {'stocks': records, 'time': datetime.now().strftime("%d-%b-%Y %H:%M:%S") + " (Restored)",
                   'market': market, 'source_name': 'Snapshot Recovery'}
        with open(_results_json(market), 'w') as f:
            json.dump(payload, f)
        with open(RESULTS_JSON, 'w') as f:
            json.dump(payload, f)
    dest = '/adaptive-rs-4d-india' if market == 'INDIA' else '/adaptive-rs-4d-us'
    return redirect(dest)


# ── Dedicated India / US views ────────────────────────────────────────────────

def _dedicated_view(market, template):
    rj = _results_json(market)
    stocks, last_time, source_display = [], None, None

    meta_file    = os.path.join(HISTORY_CACHE_DIR, f'meta_history_{market.lower()}.json')
    history_meta = []
    if os.path.exists(meta_file):
        with open(meta_file) as f:
            try: history_meta = json.load(f)
            except Exception: pass

    scanned_count = excluded_count = cache_hits = yf_fetches = price_data_asof = None
    if os.path.exists(rj):
        with open(rj) as f:
            try:
                cache          = json.load(f)
                stocks         = cache.get('stocks', [])
                last_time      = cache.get('time')
                source_display = cache.get('source_name')
                scanned_count  = cache.get('scanned_count')
                excluded_count = (cache.get('scanned_count', 0) - cache.get('passed_count', 0)) or None
                cache_hits     = cache.get('cache_hits')
                yf_fetches     = cache.get('yf_fetches')
                price_data_asof = cache.get('price_data_asof')
            except Exception:
                pass

    if request.method == "POST":
        file       = request.files.get('file')
        source_key = request.form.get('source_key', 'default')

        if file and file.filename:
            filename = f"{market.lower()}_{uuid.uuid4().hex[:6]}_{file.filename}"
            filepath = os.path.join(UPLOAD_FOLDER, filename)
            file.save(filepath)
            session[f'adaptive_csv_path_{market}'] = filepath
            session[f'adaptive_csv_name_{market}'] = file.filename
            session.modified = True

        saved_path = session.get(f'adaptive_csv_path_{market}')
        if saved_path and os.path.exists(saved_path):
            try:
                df_input = pd.read_csv(saved_path, encoding='utf-8-sig')
            except Exception:
                df_input = pd.read_csv(saved_path, encoding='latin-1')
            df_input.columns = [str(c).lstrip('﻿').strip() for c in df_input.columns]
            col_name = 'Symbol' if 'Symbol' in df_input.columns else ('symbol' if 'symbol' in df_input.columns else df_input.columns[0])
            stock_list = []
            for s in df_input[col_name].dropna().unique():
                sym_str  = str(s).strip().upper().replace('.NS', '')
                sect_str = str(df_input['Sector'].iloc[0]) if 'Sector' in df_input.columns else "Custom Pool"
                stock_list.append({"symbol": sym_str, "sector": sect_str})
            src_display = session.get(f'adaptive_csv_name_{market}', 'Custom Upload')
        else:
            stock_list, src_display = get_stock_list(source_key, market)

        if stock_list:
            with _lock:
                if _progress.get("running"):
                    return jsonify({"status": "already_running"}), 409
                _progress.update({"running": True, "pct": 0, "msg": "Starting…", "processed": 0, "total": 0})
            threading.Thread(target=_run_scan, args=(stock_list, market, src_display), daemon=True).start()
            return jsonify({"status": "started"})

    if not source_display:
        source_display = "Nifty 500 (nifty_500.csv)" if market == "INDIA" else "S&P 500 Index (Default)"

    sector_counts = {}
    for s in stocks:
        sector_counts[s['sector']] = sector_counts.get(s['sector'], 0) + 1
    sorted_sectors = sorted(sector_counts.items(), key=lambda x: x[1], reverse=True)
    top_3_sectors  = [item[0] for item in sorted_sectors[:3]]

    source_options = []
    for key, info in SCREENER_SOURCES.items():
        path = info[1] if market == 'INDIA' else info[2]
        available = (path is None) or os.path.exists(path)
        if available:
            count = 0
            if path and os.path.exists(path):
                try:
                    with open(path) as fp:
                        d = json.load(fp)
                    lst = d.get('stocks', d) if isinstance(d, dict) else d
                    count = len(lst) if isinstance(lst, list) else 0
                except Exception:
                    pass
            source_options.append({'key': key, 'label': info[0], 'count': count})

    return render_template(
        template,
        stocks=stocks,
        last_time=last_time,
        market=market,
        history=history_meta,
        top_3_sectors=top_3_sectors,
        active_file=session.get(f'adaptive_csv_name_{market}'),
        source_name=source_display,
        source_options=source_options,
        min_streak=MIN_RS_STREAK,
        scanned_count=scanned_count,
        excluded_count=excluded_count,
        cache_hits=cache_hits,
        yf_fetches=yf_fetches,
        price_data_asof=price_data_asof,
    )


@adaptive_4d_bp.route("/adaptive-rs-4d-india", methods=["GET", "POST"])
def adaptive_4d_india_view():
    return _dedicated_view("INDIA", "adaptive_rs_4d_india.html")


@adaptive_4d_bp.route("/adaptive-rs-4d-us", methods=["GET", "POST"])
def adaptive_4d_us_view():
    return _dedicated_view("US", "adaptive_rs_4d_us.html")
