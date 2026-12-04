from app.sector_style import sector_theme
import os
import json
import uuid
import threading
import pandas as pd
from flask import Blueprint, render_template, request, send_file, jsonify, redirect, url_for
from werkzeug.utils import secure_filename
from datetime import datetime
from app.services.market_data_cache import ind_cache, latest_bar_date

ll_lh_bp = Blueprint("ll_lh_india", __name__)

_lock     = threading.Lock()
_progress = {"running": False, "pct": 0, "msg": "Idle", "processed": 0, "total": 0}

_PROJECT_ROOT   = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
UPLOAD_FOLDER   = os.path.abspath(os.path.join(os.getcwd(), 'uploads', 'india_lllh'))
RESULTS_JSON    = os.path.join(UPLOAD_FOLDER, 'last_india_lllh_results.json')
LAST_CSV_CONFIG = os.path.join(UPLOAD_FOLDER, 'last_csv_path.json')
HISTORY_JSON    = os.path.join(UPLOAD_FOLDER, 'history.json')
SNAP_DIR        = os.path.join(UPLOAD_FOLDER, 'snapshots')
HISTORY_LIMIT   = 5
DEFAULT_CSV     = os.path.join(_PROJECT_ROOT, 'data', 'nifty_500.csv')
DEFAULT_LABEL   = "Nifty 500"

os.makedirs(SNAP_DIR, exist_ok=True)


def _get_active_source():
    """Returns (filepath, display_name, is_default)."""
    if os.path.exists(LAST_CSV_CONFIG):
        try:
            with open(LAST_CSV_CONFIG) as f:
                c = json.load(f)
            fp = c.get("path", "")
            if fp and os.path.exists(fp):
                return fp, c.get("name", os.path.basename(fp)), False
        except (json.JSONDecodeError, OSError):
            pass
    return DEFAULT_CSV, DEFAULT_LABEL, True


def _normalise_df(df, sym=None):
    """Handle simple-string and MultiIndex column formats from cache."""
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
    df.columns = [
        c.title() if isinstance(c, str) and c.lower() in
        ('open', 'high', 'low', 'close', 'volume') else c
        for c in df.columns
    ]
    return df


def _read_ticker_file(filepath):
    ext = os.path.splitext(filepath)[1].lower()
    try:
        if ext in ('.xlsx', '.xls'):
            df = pd.read_excel(filepath)
        else:
            try:
                df = pd.read_csv(filepath, encoding='utf-8-sig')
            except Exception:
                df = pd.read_csv(filepath, encoding='latin-1')
    except Exception as e:
        raise ValueError(f"Could not read file: {e}")
    df.columns = [c.lstrip('﻿').strip() for c in df.columns]
    return df


def _load_history():
    if os.path.exists(HISTORY_JSON):
        try:
            with open(HISTORY_JSON) as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            pass
    return []


def _load_results():
    if os.path.exists(RESULTS_JSON):
        try:
            with open(RESULTS_JSON) as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            pass
    return {}


def _analyze_symbol(symbol, df, sector='N/A'):
    try:
        if df is None or df.empty or len(df) < 200:
            return None

        close = df['Close']
        curr_price = close.iloc[-1]
        ma200_series = close.rolling(window=200).mean()
        curr_ma200 = ma200_series.iloc[-1]

        if curr_price > (curr_ma200 * 1.05):
            return None

        df = df.copy()
        df['is_high'] = (df['High'] < df['High'].shift(1)) & (df['High'].shift(1) > df['High'].shift(2))
        df['is_low']  = (df['Low']  > df['Low'].shift(1))  & (df['Low'].shift(1)  < df['Low'].shift(2))

        highs_df = df[df['is_high']]
        lows_df  = df[df['is_low']]

        if len(highs_df) < 2 or len(lows_df) < 2:
            return None

        last_sh = highs_df['High'].iloc[-1]
        prev_sh = highs_df['High'].iloc[-2]
        last_sl = lows_df['Low'].iloc[-1]
        prev_sl = lows_df['Low'].iloc[-2]

        if last_sh < prev_sh and last_sl < prev_sl:
            high_52     = df['High'].max()
            retracement = round(((high_52 - curr_price) / high_52) * 100, 2)
            rs_score    = round(curr_price / curr_ma200, 2)
            sl_percent  = round(((last_sh - curr_price) / curr_price) * 100, 2)

            price_20d_ago = float(close.iloc[-20])
            ma200_20d     = float(ma200_series.iloc[-20])
            rs_20d_ago    = round(price_20d_ago / ma200_20d, 2)
            rs_change     = round(((rs_score - rs_20d_ago) / rs_20d_ago) * 100, 1)

            if rs_change < -3.0:
                rs_trend = "⚠️ Collapsing"
            elif rs_change <= 0:
                rs_trend = "🔴 Fading"
            else:
                rs_trend = "🟢 Bouncing"

            return {
                "symbol":          symbol,
                "sector":          sector,
                "price":           round(curr_price, 2),
                "swing_low":       round(last_sl, 2),
                "last_swing_high": round(last_sh, 2),
                "sl_percent":      sl_percent,
                "retracement":     retracement,
                "rs":              rs_score,
                "rs_trend":        rs_trend,
                "rs_change":       rs_change,
            }
    except Exception as e:
        print(f"Error processing {symbol}: {e}")
    return None


def _run_scan(filepath, source_name):
    try:
        df_input = _read_ticker_file(filepath)
        col_map = {c.lower(): c for c in df_input.columns}
        sym_col = next((col_map[k] for k in ('symbol', 'ticker', 'symbols') if k in col_map), None)
        if not sym_col:
            with _lock:
                _progress.update({"running": False, "msg": "No symbol column found."})
            return
        symbols = [str(s).strip().upper() for s in df_input[sym_col].dropna().unique()]

        sec_col = next((col_map[k] for k in ('sector', 'gics sector', 'industry') if k in col_map), None)
        sector_map = {}
        if sec_col:
            for _, row in df_input.iterrows():
                sym = str(row[sym_col]).strip().upper()
                sector_map[sym] = str(row[sec_col])

        total = len(symbols)
        with _lock:
            _progress.update({"total": total, "processed": 0, "pct": 0, "msg": f"Fetching data for {total} stocks…"})

        yf_symbols = [f"{s}.NS" for s in symbols]

        def _cb(i, t, sym):
            if t:
                with _lock:
                    _progress.update({"pct": int(i / t * 50), "msg": f"Fetching ({i}/{t})"})

        price_data, fetch_report = ind_cache.get_price_history_bulk(
            yf_symbols, interval="1d", lookback_days=365, progress_callback=_cb)

        price_data_asof = latest_bar_date(price_data)
        _ch = fetch_report.get("from_cache", 0)
        _yf = fetch_report.get("fetched", 0)

        stocks = []
        with _lock:
            _progress.update({"processed": 0, "msg": "Screening…"})
        for i, sym in enumerate(symbols):
            yf_sym = f"{sym}.NS"
            pct = int(50 + (i + 1) / total * 50) if total else 100
            with _lock:
                _progress.update({"processed": i + 1, "pct": pct, "msg": f"Scanning {sym} ({i+1}/{total})"})
            df_raw = price_data.get(yf_sym)
            df = _normalise_df(df_raw, yf_sym)
            if df is None or df.empty:
                continue
            sector = sector_map.get(sym, 'N/A')
            res = _analyze_symbol(sym, df, sector)
            if res:
                stocks.append(res)

        stocks.sort(key=lambda x: x['rs'])

        last_time = datetime.now().strftime("%d-%b-%Y %H:%M:%S")
        snap_filename = f"lllh_ind_{uuid.uuid4().hex}.json"

        payload = {
            "stocks":          stocks,
            "time":            last_time,
            "scanned_count":   total,
            "source":          source_name,
            "price_data_asof": price_data_asof,
            "cache_hits":      _ch,
            "yf_fetches":      _yf,
        }

        with open(os.path.join(SNAP_DIR, snap_filename), 'w') as f:
            json.dump(payload, f, default=str)
        with open(RESULTS_JSON, 'w') as f:
            json.dump(payload, f, default=str)

        # Update history
        history = _load_history()
        history.insert(0, {
            "time":          last_time,
            "count":         len(stocks),
            "scanned_count": total,
            "source":        source_name,
            "snapshot_file": snap_filename,
        })
        history = history[:HISTORY_LIMIT]

        keep = {h["snapshot_file"] for h in history if h.get("snapshot_file")}
        for fn in os.listdir(SNAP_DIR):
            if fn not in keep:
                try: os.remove(os.path.join(SNAP_DIR, fn))
                except OSError: pass

        with open(HISTORY_JSON, 'w') as f:
            json.dump(history, f)

    except Exception as e:
        with _lock:
            _progress["msg"] = f"Error: {e}"
    finally:
        with _lock:
            _progress.update({"running": False, "pct": 100})


@ll_lh_bp.route("/ll-lh-india/progress")
def ll_lh_progress():
    with _lock:
        return jsonify(dict(_progress))


@ll_lh_bp.route("/ll-lh-india/clear-source", methods=["POST"])
def ll_lh_clear_source():
    if os.path.exists(LAST_CSV_CONFIG):
        try: os.remove(LAST_CSV_CONFIG)
        except OSError: pass
    return jsonify({"status": "ok"})


@ll_lh_bp.route("/ll-lh-india/restore/<snap>", methods=["POST"])
def ll_lh_restore(snap):
    safe = os.path.basename(snap)
    path = os.path.join(SNAP_DIR, safe)
    if not os.path.exists(path):
        return redirect(url_for("ll_lh_india.ll_lh_view"))
    try:
        with open(path) as f:
            payload = json.load(f)
        with open(RESULTS_JSON, 'w') as f:
            json.dump(payload, f, default=str)
    except Exception:
        pass
    return redirect(url_for("ll_lh_india.ll_lh_view", restored=1))


@ll_lh_bp.route("/ll-lh-india", methods=["GET", "POST"])
def ll_lh_view():
    _, active_name, is_default = _get_active_source()

    if request.method == "POST":
        uploaded = request.files.get('file')
        source_name = active_name

        if uploaded and uploaded.filename:
            fname = secure_filename(uploaded.filename)
            save_path = os.path.join(UPLOAD_FOLDER, f"uploaded_{fname}")
            uploaded.save(save_path)
            with open(LAST_CSV_CONFIG, 'w') as f:
                json.dump({"path": save_path, "name": fname}, f)
            source_name = fname
            _, active_name, is_default = _get_active_source()

        filepath, source_name, _ = _get_active_source()

        if not filepath or not os.path.exists(filepath):
            return jsonify({"status": "error", "message": "No CSV file found. Upload one first."}), 400

        with _lock:
            if _progress.get("running"):
                return jsonify({"status": "already_running"}), 409
            _progress.update({"running": True, "pct": 0, "msg": "Starting…", "processed": 0, "total": 0})

        threading.Thread(target=_run_scan, args=(filepath, source_name), daemon=True).start()
        return jsonify({"status": "started"})

    # GET
    data    = _load_results()
    history = _load_history()
    stocks  = data.get("stocks", [])
    prog    = dict(_progress)

    # Sector breakdown
    sector_counts = {}
    for s in stocks:
        sec = s.get('sector', 'N/A')
        sector_counts[sec] = sector_counts.get(sec, 0) + 1

    sorted_sectors = sorted(sector_counts.items(), key=lambda x: x[1], reverse=True)
    top_5 = [s[0] for s in sorted_sectors[:5] if s[0] != 'N/A']

    color_palette = [
        {"bg": "rgba(244,63,94,0.15)",  "text": "#f43f5e", "badge": "#f43f5e", "border": "rgba(244,63,94,0.3)"},
        {"bg": "rgba(239,68,68,0.15)",  "text": "#f87171", "badge": "#ef4444", "border": "rgba(239,68,68,0.3)"},
        {"bg": "rgba(245,158,11,0.15)", "text": "#fbbf24", "badge": "#f59e0b", "border": "rgba(245,158,11,0.3)"},
        {"bg": "rgba(168,85,247,0.15)", "text": "#c084fc", "badge": "#a855f7", "border": "rgba(168,85,247,0.3)"},
        {"bg": "rgba(100,116,139,0.15)","text": "#94a3b8", "badge": "#64748b", "border": "rgba(100,116,139,0.3)"},
    ]

    top_sectors_meta = []
    sector_color_map = {}
    for idx, sec in enumerate(top_5):
        theme = sector_theme(sec)
        sector_color_map[sec] = theme
        top_sectors_meta.append({"name": sec, "count": sector_counts[sec], "theme": theme})

    _, active_disp, is_def = _get_active_source()

    return render_template(
        "ll_lh_india.html",
        stocks           = stocks,
        last_run_time    = data.get("time"),
        scanned_count    = data.get("scanned_count", 0),
        price_data_asof  = data.get("price_data_asof"),
        cache_hits       = data.get("cache_hits", 0),
        yf_fetches       = data.get("yf_fetches", 0),
        active_file      = active_disp,
        has_last_csv     = not is_def,
        default_label    = DEFAULT_LABEL,
        history          = history,
        top_sectors      = top_sectors_meta,
        sector_color_map = sector_color_map,
        is_scanning      = prog["running"],
        scan_error       = prog.get("msg") if not prog["running"] and prog.get("msg","").startswith("Error") else None,
        restored         = request.args.get("restored") == "1",
    )


@ll_lh_bp.route("/export-lllh")
def export_lllh():
    data = _load_results()
    stocks = data.get("stocks", []) if isinstance(data, dict) else data
    if not stocks:
        return "No dataset found to export.", 404
    df = pd.DataFrame(stocks)
    export_path = os.path.join(UPLOAD_FOLDER, 'lllh_export.csv')
    df.to_csv(export_path, index=False)
    return send_file(export_path, as_attachment=True,
                     download_name=f"LLLH_India_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv")
