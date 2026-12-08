import os
import json
import uuid
import threading
from datetime import datetime

import pandas as pd
from flask import Blueprint, render_template, request, redirect, url_for, jsonify
from werkzeug.utils import secure_filename

from app.services.minervini_fundamentals import apply_fundamentals
from app.services.minervini_trend_template_screener import screen_universe_with_data, market_trend, keep_quality, MIN_TT_SCORE
from app.services.market_data_cache import us_cache

minervini_us_bp = Blueprint("minervini_us", __name__)

_PROJECT_ROOT     = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
UPLOAD_FOLDER     = os.path.join(_PROJECT_ROOT, 'uploads', 'minervini_us')
RESULTS_JSON      = os.path.join(UPLOAD_FOLDER, 'last_minervini_us_results.json')
LAST_CSV_CONFIG   = os.path.join(UPLOAD_FOLDER, 'last_csv_path.json')
HISTORY_CACHE_DIR = os.path.join(UPLOAD_FOLDER, 'history_cache')
FUND_CACHE        = os.path.join(UPLOAD_FOLDER, 'fund_cache.json')
TECHFUND_RESULTS  = os.path.join(_PROJECT_ROOT, 'uploads', 'techfund_us', 'last_techfund_us_results.json')
DEFAULT_SP500_CSV = os.path.join(_PROJECT_ROOT, 'data', 'sp500.csv')
BENCHMARK_SYMBOL  = "^GSPC"
LOOKBACK_DAYS     = 504   # ~2 years

os.makedirs(UPLOAD_FOLDER, exist_ok=True)
os.makedirs(HISTORY_CACHE_DIR, exist_ok=True)

# ── In-memory scan state ──────────────────────────────────────────────────────
_progress_lock = threading.Lock()
_progress      = {"current": 0, "total": 0, "percent": 0, "symbol": "", "running": False, "error": None}
_scan_lock     = threading.Lock()


def _reset_progress(total):
    with _progress_lock:
        _progress.update({"current": 0, "total": total, "percent": 0, "symbol": "", "running": True, "error": None})


def _update_progress(index, total, symbol):
    with _progress_lock:
        _progress.update({
            "current": index,
            "total":   total,
            "percent": int((index / total) * 100) if total else 0,
            "symbol":  symbol,
            "running": index < total,
        })


@minervini_us_bp.route("/minervini-us/progress")
def minervini_us_progress():
    with _progress_lock:
        d = dict(_progress)
        d["pct"] = d.get("percent", 0)          # alias for scan_suite.html
        d["processed"] = d.get("current", 0)    # alias for scan_suite.html
        return jsonify(d)


# ── Source resolution ─────────────────────────────────────────────────────────
def _get_active_source():
    if os.path.exists(LAST_CSV_CONFIG):
        with open(LAST_CSV_CONFIG, 'r') as f:
            cfg = json.load(f)
        filepath = cfg.get('path')
        if filepath and os.path.exists(filepath):
            return filepath, cfg.get('name', os.path.basename(filepath)), False
    return DEFAULT_SP500_CSV, "S&P 500 Default", True


def _load_symbols(filepath):
    if filepath.lower().endswith('.csv'):
        try:
            df = pd.read_csv(filepath, encoding='utf-8-sig')
        except Exception:
            df = pd.read_csv(filepath, encoding='latin-1')
    else:
        df = pd.read_excel(filepath)
    df.columns = [str(c).lstrip('﻿').strip() for c in df.columns]
    col = next((c for c in ('symbol', 'Symbol', 'ticker', 'Ticker') if c in df.columns), df.columns[0])
    # US tickers: strip .NS if accidentally present, normalise dots → dashes (BRK.B → BRK-B)
    syms = []
    for s in df[col].dropna().unique():
        s = str(s).strip().upper().replace('.NS', '').replace('.', '-')
        if s:
            syms.append(s)
    return syms


# ── Scan execution ────────────────────────────────────────────────────────────
def _run_scan_and_save(filepath, source_name):
    symbols = _load_symbols(filepath)
    total   = len(symbols)
    _reset_progress(total)

    old_stocks = []
    old_ranks  = {}
    if os.path.exists(RESULTS_JSON):
        try:
            with open(RESULTS_JSON, 'r') as f:
                cache = json.load(f)
            old_stocks = cache.get('stocks', [])
            old_ranks  = {s.get('symbol_clean', s['symbol']): s['rank'] for s in old_stocks}
        except Exception:
            pass
    old_rs_history = {s.get('symbol_clean', s['symbol']): s.get('rs_h', []) for s in old_stocks}

    # ── Step 1: fetch benchmark via us_cache ──────────────────────────────
    _update_progress(0, total, BENCHMARK_SYMBOL)
    bench_data, _ = us_cache.get_price_history_bulk(
        [BENCHMARK_SYMBOL], interval="1d", lookback_days=LOOKBACK_DAYS
    )
    bench_df    = bench_data.get(BENCHMARK_SYMBOL)
    bench_close = bench_df["Close"].dropna() if (bench_df is not None and not bench_df.empty) else pd.Series(dtype=float)

    # ── Step 2: bulk-fetch all US symbols via us_cache ────────────────────
    price_data, fetch_report = us_cache.get_price_history_bulk(
        symbols,
        interval          = "1d",
        lookback_days     = LOOKBACK_DAYS,
        progress_callback = _update_progress,
    )

    cache_hits      = fetch_report.get('from_cache', 0)
    yf_fetches      = fetch_report.get('fetched',    0)
    price_data_asof = fetch_report.get('price_data_asof')
    stale_count     = fetch_report.get('stale_count', 0)
    stale_sample    = fetch_report.get('stale_sample', [])

    # ── Step 3: run Minervini screen with pre-fetched data ────────────────
    results_df = screen_universe_with_data(
        symbols,
        price_data        = price_data,
        bench_close       = bench_close,
        progress_callback = _update_progress,
    )

    scanned_count            = total
    insufficient_data_count  = total - len(results_df)

    enriched = []
    if not results_df.empty:
        results_df = results_df.sort_values("rs_rating", ascending=False).reset_index(drop=True)
        # RS Rating was ranked on the full universe above; now keep only quality stocks (6+ of 8 criteria)
        results_df = results_df[results_df["tt_score"] >= MIN_TT_SCORE].reset_index(drop=True)
        results_df["rank"] = results_df.index + 1

        for _, row in results_df.iterrows():
            stock       = row.to_dict()
            sym_clean   = stock["symbol"].replace(".NS", "").replace("-", ".")
            stock["symbol_clean"] = sym_clean

            prev_rank = old_ranks.get(sym_clean)
            if prev_rank is None:
                stock["rank_status"], stock["rank_diff"] = "new", 0
            else:
                diff = prev_rank - stock["rank"]
                stock["rank_diff"]   = diff
                stock["rank_status"] = "up" if diff > 0 else ("down" if diff < 0 else "stable")

            rs_h       = (old_rs_history.get(sym_clean, []) + [int(stock["rs_rating"])])[-5:]
            stock["rs_h"]  = rs_h
            stock["rs_up"] = len(rs_h) > 1 and all(x < y for x, y in zip(rs_h, rs_h[1:]))

            enriched.append(stock)

    # SEPA fundamentals - only for stocks that pass Trend Template + RS
    fund_stats = apply_fundamentals(enriched, FUND_CACHE, TECHFUND_RESULTS) if enriched else {}
    print(f"[Minervini US] fundamentals: {fund_stats}")
    sepa_count  = sum(1 for s in enriched if s.get("sepa_candidate"))
    ready_count = sum(1 for s in enriched if s.get("passes_all") and s.get("setup") in ("Breakout", "Buy Zone"))

    last_processed_time = datetime.now().strftime("%d-%b-%Y %H:%M:%S")
    passed_count        = sum(1 for s in enriched if s.get("passes_all"))
    rs80_count          = sum(1 for s in enriched if s.get("rs_pass"))
    qualifiers          = [s["symbol_clean"] for s in enriched if s.get("passes_all")]

    # Save snapshot
    snapshot_id = f"snapshot_{uuid.uuid4().hex}"
    with open(os.path.join(HISTORY_CACHE_DIR, f"{snapshot_id}.json"), 'w') as f:
        json.dump(enriched, f)

    meta_history_file = os.path.join(HISTORY_CACHE_DIR, 'meta_history.json')
    history_meta = []
    if os.path.exists(meta_history_file):
        try:
            with open(meta_history_file, 'r') as f:
                history_meta = json.load(f)
        except Exception:
            pass
    history_meta.insert(0, {
        "snapshot_id":      snapshot_id,
        "time":             last_processed_time,
        "source":           source_name,
        "count":            scanned_count,
        "qualifiers_count": passed_count,
        "qualifiers":       qualifiers,
    })
    history_meta = history_meta[:5]
    with open(meta_history_file, 'w') as f:
        json.dump(history_meta, f)

    with open(RESULTS_JSON, 'w') as f:
        json.dump({
            'stocks':                   [s for s in enriched if s.get('passes_all')],
            'all_stocks':               enriched,
            'time':                     last_processed_time,
            'source':                   source_name,
            'scanned_count':            scanned_count,
            'passed_count':             passed_count,
            'rs80_count':               rs80_count,
            'sepa_count':               sepa_count,
            'ready_count':              ready_count,
            'market_trend':             market_trend(bench_close),
            'insufficient_data_count':  insufficient_data_count,
            'cache_hits':               cache_hits,
            'yf_fetches':               yf_fetches,
            'price_data_asof':          price_data_asof,
            'stale_count':              stale_count,
            'stale_sample':             stale_sample,
        }, f)

    with _progress_lock:
        _progress.update({"percent": 100, "running": False})


def _threaded_scan(filepath, source_name):
    with _scan_lock:
        try:
            _run_scan_and_save(filepath, source_name)
        except Exception as e:
            with _progress_lock:
                _progress.update({"running": False, "error": str(e)})


# ── Routes ────────────────────────────────────────────────────────────────────
@minervini_us_bp.route("/minervini-us", methods=["GET", "POST"])
def minervini_us_process():
    if request.method == "POST":
        if request.form.get('clear_source') == '1':
            if os.path.exists(LAST_CSV_CONFIG):
                os.remove(LAST_CSV_CONFIG)
            return redirect(url_for('minervini_us.minervini_us_process'))

        file        = request.files.get('file')
        use_default = request.form.get('use_default') == '1'

        if file and file.filename != '':
            filename = secure_filename(file.filename)
            filepath = os.path.join(UPLOAD_FOLDER, filename)
            file.save(filepath)
            with open(LAST_CSV_CONFIG, 'w') as f:
                json.dump({'path': filepath, 'name': filename}, f)
            source_name = filename
        elif use_default:
            filepath, source_name = DEFAULT_SP500_CSV, "S&P 500 Default"
        else:
            filepath, source_name, _ = _get_active_source()

        if not os.path.exists(filepath):
            return jsonify({"status": "error", "message": f"File not found: {filepath}"}), 404

        if _scan_lock.locked():
            return jsonify({"status": "already_running"}), 409

        thread = threading.Thread(target=_threaded_scan, args=(filepath, source_name))
        thread.daemon = True
        thread.start()
        return jsonify({"status": "started"})

    # GET
    stocks = []
    last_processed_time = None
    source_name         = "None"
    scanned_count = passed_count = rs80_count = insufficient_data_count = 0
    sepa_count = ready_count = 0
    mkt_trend = {}
    cache_hits = yf_fetches = stale_count = 0
    price_data_asof = stale_sample = None

    if os.path.exists(RESULTS_JSON):
        try:
            with open(RESULTS_JSON, 'r') as f:
                cache = json.load(f)
            stocks                  = keep_quality(cache.get('all_stocks') or cache.get('stocks', []))
            last_processed_time     = cache.get('time')
            source_name             = cache.get('source', 'Cached Scan')
            scanned_count           = cache.get('scanned_count', 0)
            passed_count            = cache.get('passed_count', 0)
            rs80_count              = cache.get('rs80_count', 0)
            sepa_count              = cache.get('sepa_count', 0)
            ready_count             = cache.get('ready_count', 0)
            mkt_trend               = cache.get('market_trend', {})
            insufficient_data_count = cache.get('insufficient_data_count', 0)
            cache_hits              = cache.get('cache_hits', 0)
            yf_fetches              = cache.get('yf_fetches', 0)
            price_data_asof         = cache.get('price_data_asof')
            stale_count             = cache.get('stale_count', 0)
            stale_sample            = cache.get('stale_sample', [])
        except Exception:
            pass

    compare_mode      = request.args.get('compare') == 'true'
    meta_history_file = os.path.join(HISTORY_CACHE_DIR, 'meta_history.json')
    history_meta      = []
    if os.path.exists(meta_history_file):
        try:
            with open(meta_history_file, 'r') as f:
                history_meta = json.load(f)
        except Exception:
            pass

    if compare_mode and len(history_meta) >= 3:
        qualifier_sets    = [set(h.get('qualifiers', [])) for h in history_meta[:3]]
        consistent_symbols = set.intersection(*qualifier_sets) if qualifier_sets else set()
        for s in stocks:
            if s.get('symbol_clean') in consistent_symbols:
                s['is_consistent'] = True

    _, _, is_default_source = _get_active_source()

    return render_template(
        "minervini_screener_us.html",
        stocks                  = stocks,
        last_processed_time     = last_processed_time,
        source_name             = source_name,
        is_default_source       = is_default_source,
        history                 = history_meta,
        compare_mode            = compare_mode,
        currency_symbol         = "$",
        scanned_count           = scanned_count,
        passed_count            = passed_count,
        rs80_count              = rs80_count,
        sepa_count              = sepa_count,
        ready_count             = ready_count,
        market_trend            = mkt_trend,
        insufficient_data_count = insufficient_data_count,
        cache_hits              = cache_hits,
        yf_fetches              = yf_fetches,
        price_data_asof         = price_data_asof,
        stale_count             = stale_count,
        stale_sample            = stale_sample,
        is_scanning             = _progress.get("running", False),
    )


@minervini_us_bp.route("/restore-minervini-us/<snapshot_id>")
def restore_minervini_us_snapshot(snapshot_id):
    snapshot_file = os.path.join(HISTORY_CACHE_DIR, f"{snapshot_id}.json")
    meta_history_file = os.path.join(HISTORY_CACHE_DIR, 'meta_history.json')

    if os.path.exists(snapshot_file):
        with open(snapshot_file, 'r') as f:
            restored_records = json.load(f)

        restored_time   = datetime.now().strftime("%d-%b-%Y %H:%M:%S") + " (Restored Snapshot)"
        restored_source = "Snapshot"
        scanned_count   = passed_count = 0

        if os.path.exists(meta_history_file):
            with open(meta_history_file, 'r') as f:
                meta_list = json.load(f)
            for m in meta_list:
                if m.get('snapshot_id') == snapshot_id:
                    restored_time   = m.get('time') + " (Restored Snapshot)"
                    restored_source = m.get('source')
                    scanned_count   = m.get('count', 0)
                    passed_count    = m.get('qualifiers_count', 0)
                    break

        restored_records = keep_quality(restored_records)
        rs80_count = sum(1 for s in restored_records if s.get('rs_pass'))

        with open(RESULTS_JSON, 'w') as f:
            json.dump({
                'stocks':                  [s for s in restored_records if s.get('passes_all')],
                'all_stocks':              restored_records,
                'time':                    restored_time,
                'source':                  restored_source,
                'scanned_count':           scanned_count,
                'passed_count':            passed_count,
                'rs80_count':              rs80_count,
                'insufficient_data_count': 0,
            }, f)

    return redirect(url_for('minervini_us.minervini_us_process'))


# --- Full-data export (every backend column; the page itself shows only the essentials) ---

_EXPORT_FIRST = ["rank", "symbol_clean", "setup", "passes_all", "sepa_candidate", "price", "entry", "stop",
                 "risk_pct", "target_3r", "pivot", "pct_to_pivot", "rs_rating", "tt_score", "eps_yoy", "rev_yoy",
                 "eps_accel", "fund_pass", "fund_source", "vcp", "vol_ratio", "vol_dry_ratio", "vol_dryup"]


@minervini_us_bp.route("/minervini-us/export")
def export_csv():
    import csv, io
    from flask import Response
    rows = []
    if os.path.exists(RESULTS_JSON):
        with open(RESULTS_JSON, 'r') as f:
            cache = json.load(f)
        rows = keep_quality(cache.get('all_stocks') or cache.get('stocks', []))
    cols = list(_EXPORT_FIRST)
    for r in rows:
        for k in r:
            if k not in cols and k != 'symbol':
                cols.append(k)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(cols)
    for r in rows:
        w.writerow([("|".join(map(str, r[c])) if isinstance(r.get(c), list) else r.get(c, "")) for c in cols])
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename=Minervini_SEPA_US_{stamp}.csv"})
