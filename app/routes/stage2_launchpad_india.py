import os
import json
import uuid
import threading
import pandas as pd
from datetime import datetime
from flask import Blueprint, render_template, request, send_file, jsonify, redirect, url_for
from werkzeug.utils import secure_filename

from app.services.market_data_cache import get_price_history_bulk, latest_bar_date

stage2_launchpad_india_bp = Blueprint("stage2_launchpad_india", __name__)

_lock     = threading.Lock()
_progress = {"running": False, "pct": 0, "msg": "Idle", "processed": 0, "total": 0}

_PROJECT_ROOT   = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
UPLOAD_FOLDER   = os.path.join(_PROJECT_ROOT, 'uploads', 'stage2_launchpad_india')
RESULTS_JSON    = os.path.join(UPLOAD_FOLDER, 'results.json')
LAST_CSV_CONFIG = os.path.join(UPLOAD_FOLDER, 'last_csv_path.json')
HISTORY_DIR     = os.path.join(UPLOAD_FOLDER, 'history')
HISTORY_LIMIT   = 5
BENCHMARK     = "^CRSLDX"
DEFAULT_CSV   = os.path.join(_PROJECT_ROOT, 'data', 'nifty_500.csv')
DEFAULT_LABEL = "Nifty 500 Default (nifty_500.csv)"
os.makedirs(UPLOAD_FOLDER, exist_ok=True)
os.makedirs(HISTORY_DIR,   exist_ok=True)


def _load_history():
    meta = os.path.join(HISTORY_DIR, 'meta.json')
    if os.path.exists(meta):
        try:
            with open(meta) as f: return json.load(f)
        except (json.JSONDecodeError, OSError): pass
    return []

def _save_history(meta_list):
    with open(os.path.join(HISTORY_DIR, 'meta.json'), 'w') as f:
        json.dump(meta_list, f)

def _prune_history(keep_ids):
    keep = {f"{sid}.json" for sid in keep_ids}
    for fn in os.listdir(HISTORY_DIR):
        if fn == 'meta.json': continue
        if fn not in keep:
            try: os.remove(os.path.join(HISTORY_DIR, fn))
            except OSError: pass


def _get_active_source():
    if os.path.exists(LAST_CSV_CONFIG):
        try:
            with open(LAST_CSV_CONFIG) as f:
                cfg = json.load(f)
            fp = cfg.get('path', '')
            if fp and os.path.exists(fp):
                return fp, cfg.get('name', os.path.basename(fp)), False
        except (json.JSONDecodeError, OSError):
            pass
    return DEFAULT_CSV, DEFAULT_LABEL, True


def _ema(series, span):
    return series.ewm(span=span, adjust=False).mean()


def _normalise_df(df, sym=None):
    if df is None or df.empty:
        return None
    cols = df.columns
    if isinstance(cols, pd.MultiIndex) or (len(cols) > 0 and isinstance(cols[0], tuple)):
        if sym is not None:
            for cand in [sym, sym.replace('.NS',''), sym.upper()]:
                try:
                    s = df.xs(cand, axis=1, level=1)
                    s.columns = [c.title() for c in s.columns]
                    return s
                except KeyError:
                    pass
        flat = {}
        for c in cols:
            field = c[0] if isinstance(c, tuple) else c
            if field.lower() in ('open','high','low','close','volume'):
                flat[c] = field.title()
        if flat:
            df = df[list(flat.keys())].copy()
            df.columns = list(flat.values())
            return df
        return None
    df = df.copy()
    df.columns = [c.title() if isinstance(c,str) and c.lower() in ('open','high','low','close','volume') else c for c in df.columns]
    return df


def _verify(df, bench_close):
    if df is None or df.empty or 'Close' not in df.columns:
        return None
    close  = pd.to_numeric(df['Close'],  errors='coerce').dropna()
    volume = pd.to_numeric(df.get('Volume', pd.Series(dtype=float)), errors='coerce').fillna(1.0)
    if len(close) < 200:
        return None

    e10  = _ema(close, 10);  e20 = _ema(close, 20)
    e50  = _ema(close, 50);  e100 = _ema(close, 100);  e200 = _ema(close, 200)
    cp   = close.iloc[-1]

    if not (cp > e10.iloc[-1] > e20.iloc[-1] > e50.iloc[-1] > e100.iloc[-1] > e200.iloc[-1]):
        return None
    if len(e50) >= 40:
        spreads = (e50.iloc[-40:-20] - e200.iloc[-40:-20]).abs() / e200.iloc[-40:-20]
        if spreads.mean() > 0.10:
            return None
    if (e10.iloc[-1] - e50.iloc[-1]) / e50.iloc[-1] > 0.05:
        return None

    cur_vol   = volume.iloc[-1] if len(volume) > 0 else 1.0
    avg_vol   = volume.iloc[-21:-1].mean() if len(volume) >= 21 else 1.0
    vol_ratio = cur_vol / avg_vol if avg_vol > 0 else 1.0
    if vol_ratio < 1.3:
        return None

    high_52w = close.max()
    pullback = (high_52w - cp) / high_52w
    if pullback > 0.25:
        return None

    # RS% vs benchmark (63-day ratio-of-relatives)
    rs_pct = None
    if bench_close is not None and len(bench_close) > 0:
        try:
            bc = bench_close.copy()
            cl = close.copy()
            if getattr(bc.index, 'tz', None): bc.index = bc.index.tz_localize(None)
            if getattr(cl.index, 'tz', None): cl.index = cl.index.tz_localize(None)
            aligned = bc.reindex(cl.index, method='ffill').dropna()
            common  = cl.reindex(aligned.index).dropna()
            aligned = aligned.reindex(common.index)
            rsp = 63
            if len(common) >= rsp:
                s_ret  = float(common.iloc[-1])  / float(common.iloc[-rsp])  - 1
                b_ret  = float(aligned.iloc[-1]) / float(aligned.iloc[-rsp]) - 1
                rs_pct = round(((1 + s_ret) / (1 + b_ret) - 1) * 100, 2) if (1 + b_ret) != 0 else 0.0
        except Exception:
            pass

    return {
        "price":        round(cp, 2),
        "volume_ratio": round(vol_ratio, 2),
        "pullback_pct": round(pullback * 100, 2),
        "ema200":       round(e200.iloc[-1], 2),
        "rs_pct":       rs_pct,
    }


def _resolve_symbols(custom_csv=None):
    fp = custom_csv or DEFAULT_CSV
    if os.path.exists(fp):
        df = pd.read_csv(fp, encoding='latin-1')
        col_map = {c.lower(): c for c in df.columns}
        col = next((col_map[k] for k in ('symbol','ticker','symbols','tickers') if k in col_map), df.columns[0])
        syms = [str(s).strip().upper() for s in df[col].dropna().unique() if str(s).strip()]
        return [s if s.endswith(".NS") else s + ".NS" for s in syms]
    # fallback: NSE live
    url = "https://archives.nseindia.com/content/indices/ind_nifty500list.csv"
    df = pd.read_csv(url)
    col = 'Symbol' if 'Symbol' in df.columns else df.columns[0]
    return [str(s).strip().upper() + ".NS" for s in df[col].dropna().unique()]


def _run_scan(custom_csv=None):
    try:
        with _lock:
            _progress.update({"msg": "Resolving symbols…", "pct": 2})
        symbols = _resolve_symbols(custom_csv)
        total   = len(symbols)

        with _lock:
            _progress.update({"total": total, "pct": 4, "msg": "Fetching benchmark…"})

        # Fetch benchmark from India cache
        idx_data, _ = get_price_history_bulk(
            [BENCHMARK], interval="1d", lookback_days=500, progress_callback=lambda *a: None
        )
        bench_raw   = idx_data.get(BENCHMARK)
        bench_norm  = _normalise_df(bench_raw, BENCHMARK)
        bench_close = bench_norm['Close'].dropna() if bench_norm is not None and 'Close' in bench_norm.columns else None

        # Bulk-fetch all symbols from India cache
        def _cb(i, t, sym):
            with _lock:
                _progress.update({"pct": 5 + int((i / t) * 80), "processed": i, "msg": f"Fetching {sym}…"})

        price_data, fetch_report = get_price_history_bulk(
            symbols, interval="1d", lookback_days=500, progress_callback=_cb
        )
        price_data_asof = latest_bar_date(price_data)

        with _lock:
            _progress.update({"pct": 86, "msg": "Scanning…"})

        results = []
        for i, sym in enumerate(symbols):
            with _lock:
                _progress.update({"pct": 86 + int((i / total) * 12), "processed": i + 1, "msg": f"Scanning {sym}…"})
            try:
                df = _normalise_df(price_data.get(sym), sym)
                metrics = _verify(df, bench_close)
                if metrics:
                    metrics["symbol"] = sym.replace(".NS", "")
                    results.append(metrics)
            except Exception as e:
                print(f"[Launchpad-IND] {sym}: {e}")

        scanned_count  = total
        excluded_count = total - len(results)

        if results:
            df_r = pd.DataFrame(results)
            df_r.sort_values(["volume_ratio","pullback_pct"], ascending=[False, True], inplace=True)
            df_r.reset_index(drop=True, inplace=True)
            for i in df_r.index: df_r.at[i, "rank"] = i + 1
            results = df_r.to_dict(orient="records")

        now = datetime.now().strftime("%d-%b-%Y %H:%M:%S")
        source_name = os.path.basename(custom_csv) if custom_csv else DEFAULT_LABEL
        payload = {
            "stocks":          results,
            "time":            now,
            "source":          source_name,
            "scanned_count":   scanned_count,
            "excluded_count":  excluded_count,
            "cache_hits":      fetch_report.get("from_cache", 0),
            "yf_fetches":      fetch_report.get("fetched", 0),
            "price_data_asof": price_data_asof,
        }
        snap_id = f"snap_{uuid.uuid4().hex}"
        with open(os.path.join(HISTORY_DIR, f"{snap_id}.json"), 'w') as f:
            json.dump(payload, f)
        with open(RESULTS_JSON, 'w') as f:
            json.dump(payload, f)
        meta = _load_history()
        meta.insert(0, {
            "snapshot_id":    snap_id,
            "time":           now,
            "source":         source_name,
            "count":          len(results),
            "price_data_asof": price_data_asof,
        })
        meta = meta[:HISTORY_LIMIT]
        _save_history(meta)
        _prune_history([m["snapshot_id"] for m in meta])
    except Exception as e:
        with _lock: _progress["msg"] = f"Error: {e}"
        print(f"[Launchpad-IND] scan error: {e}")
    finally:
        with _lock: _progress.update({"running": False, "pct": 100})


# ── Routes ──────────────────────────────────────────────────────────────────

@stage2_launchpad_india_bp.route("/stage2-launchpad-india/progress")
def progress():
    with _lock: return jsonify(dict(_progress))


@stage2_launchpad_india_bp.route("/stage2-launchpad-india", methods=["GET", "POST"])
def view():
    stocks = []; last_time = None
    scanned_count = excluded_count = cache_hits = yf_fetches = 0
    price_data_asof = None

    if os.path.exists(RESULTS_JSON):
        with open(RESULTS_JSON) as f:
            cache = json.load(f)
            stocks          = cache.get("stocks", [])
            last_time       = cache.get("time")
            scanned_count   = cache.get("scanned_count", 0)
            excluded_count  = cache.get("excluded_count", 0)
            cache_hits      = cache.get("cache_hits", 0)
            yf_fetches      = cache.get("yf_fetches", 0)
            price_data_asof = cache.get("price_data_asof")

    if request.method == "POST":
        with _lock:
            if _progress.get("running"):
                return jsonify({"status": "already_running"}), 409
            _progress.update({"running": True, "pct": 0, "msg": "Starting…", "processed": 0, "total": 0})

        custom_csv = None
        uploaded = request.files.get("custom_csv")
        if uploaded and uploaded.filename:
            fname = secure_filename(uploaded.filename)
            save_path = os.path.join(UPLOAD_FOLDER, f"uploaded_{fname}")
            uploaded.save(save_path)
            with open(LAST_CSV_CONFIG, 'w') as f:
                json.dump({"path": save_path, "name": fname}, f)
            custom_csv = save_path
        elif request.form.get("use_last_csv") == "1":
            fp, _, _ = _get_active_source()
            if fp and os.path.exists(fp):
                custom_csv = fp

        threading.Thread(target=_run_scan, args=(custom_csv,), daemon=True).start()
        return jsonify({"status": "started"})

    active_fp, active_name, is_default = _get_active_source()
    with _lock: scan_running = _progress.get("running", False)
    return render_template("stage2_launchpad_india.html",
                           stocks=stocks, last_time=last_time,
                           scan_running=scan_running,
                           has_last_csv=not is_default,
                           active_file=active_name,
                           scanned_count=scanned_count,
                           excluded_count=excluded_count,
                           cache_hits=cache_hits,
                           yf_fetches=yf_fetches,
                           price_data_asof=price_data_asof,
                           history=_load_history(),
                           restored=request.args.get('restored') == '1',
                           restore_error=request.args.get('restore_error') == '1')


@stage2_launchpad_india_bp.route("/stage2-launchpad-india/restore/<snapshot_id>", methods=["POST"])
def restore(snapshot_id):
    safe_id = os.path.basename(snapshot_id)
    snap_path = os.path.join(HISTORY_DIR, f"{safe_id}.json")
    if not (safe_id.startswith('snap_') and os.path.exists(snap_path)):
        return redirect(url_for('stage2_launchpad_india.view', restore_error=1))
    try:
        with open(snap_path) as f: payload = json.load(f)
        for m in _load_history():
            if m.get('snapshot_id') == safe_id:
                payload.setdefault('time', m.get('time', ''))
                payload.setdefault('source', m.get('source', ''))
                payload.setdefault('price_data_asof', m.get('price_data_asof'))
                break
        payload['time'] = payload.get('time', '') + ' (Restored)'
        with open(RESULTS_JSON, 'w') as f: json.dump(payload, f)
    except (json.JSONDecodeError, OSError):
        return redirect(url_for('stage2_launchpad_india.view', restore_error=1))
    return redirect(url_for('stage2_launchpad_india.view', restored=1))


@stage2_launchpad_india_bp.route("/stage2-launchpad-india/clear-source", methods=["POST"])
def clear_source():
    try:
        if os.path.exists(LAST_CSV_CONFIG): os.remove(LAST_CSV_CONFIG)
    except OSError:
        pass
    return jsonify({"status": "ok"})


@stage2_launchpad_india_bp.route("/stage2-launchpad-india/export")
def export():
    if os.path.exists(RESULTS_JSON):
        with open(RESULTS_JSON) as f:
            data = json.load(f)
        stocks = data.get("stocks", [])
        if stocks:
            path = os.path.join(UPLOAD_FOLDER, "export.csv")
            pd.DataFrame(stocks).to_csv(path, index=False)
            return send_file(path, as_attachment=True, download_name="India_Stage2_Launchpad.csv")
    return "No results cached", 404
