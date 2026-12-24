import csv
import io
import json
import os
import uuid
from datetime import datetime, timedelta

import pandas as pd
from flask import Blueprint, render_template, request, flash, redirect, url_for, send_file
from sqlalchemy import and_

from app.extensions import db
from app.models import Stage2DeliveryStock

stage2_delivery_bp = Blueprint("stage2_delivery", __name__)

# ── Paths / settings ─────────────────────────────────────────────────────────
_PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
UPLOAD_FOLDER = os.path.join(_PROJECT_ROOT, 'uploads', 'stage2_delivery')
HISTORY_DIR = os.path.join(UPLOAD_FOLDER, 'history')
RESULTS_JSON = os.path.join(UPLOAD_FOLDER, 'last_results.json')
LAST_CSV_CONFIG = os.path.join(UPLOAD_FOLDER, 'last_csv_path.json')
META_HISTORY = os.path.join(HISTORY_DIR, 'meta_history.json')
os.makedirs(HISTORY_DIR, exist_ok=True)

HISTORY_LIMIT = 5
DEFAULT_CSV = os.path.join(_PROJECT_ROOT, 'data', 'nifty_500.csv')
DEFAULT_LABEL = "Nifty 500 Default (nifty_500.csv)"
SPIKE_MIN = 3.0          # latest volume vs average of the previous 20 sessions
SYMBOL_COLUMNS = ('symbol', 'ticker', 'symbols', 'tickers')


# ── Source file handling (BOM-safe) ──────────────────────────────────────────
def _clean_header(name) -> str:
    """Strip a UTF-8 BOM (and its mis-decoded latin-1 form) plus whitespace from a header."""
    return str(name).replace('\ufeff', '').replace('\xef\xbb\xbf', '').replace('ï»¿', '').strip()


def _read_symbols_file(filepath: str) -> list:
    """Symbols from a CSV / XLSX, as NSE tickers with a .NS suffix. Raises ValueError on a bad file."""
    ext = os.path.splitext(filepath)[1].lower()
    if ext in ('.xlsx', '.xls'):
        df = pd.read_excel(filepath)
    else:
        try:
            df = pd.read_csv(filepath, encoding='utf-8-sig')
        except UnicodeDecodeError:
            df = pd.read_csv(filepath, encoding='latin-1')
    df.columns = [_clean_header(c) for c in df.columns]
    col_map = {c.lower(): c for c in df.columns}
    col = next((col_map[k] for k in SYMBOL_COLUMNS if k in col_map), None)
    if col is None:
        raise ValueError("No 'Symbol' or 'Ticker' column found. Found columns: " + ", ".join(df.columns[:8]))
    out, seen = [], set()
    for raw in df[col].dropna():
        s = _clean_header(raw).upper()
        if not s or s == 'NAN':
            continue
        for suffix in ('.NS', '.BO'):
            if s.endswith(suffix):
                s = s[:-len(suffix)]
        s += '.NS'
        if s not in seen:
            seen.add(s)
            out.append(s)
    return out


def _active_source():
    """(filepath, display_name, is_default)."""
    if os.path.exists(LAST_CSV_CONFIG):
        try:
            with open(LAST_CSV_CONFIG, 'r', encoding='utf-8') as f:
                cfg = json.load(f)
            fp = cfg.get('path', '')
            if fp and os.path.exists(fp):
                return fp, cfg.get('name', os.path.basename(fp)), False
        except (json.JSONDecodeError, OSError):
            pass
    return DEFAULT_CSV, DEFAULT_LABEL, True


# ── Analysis ─────────────────────────────────────────────────────────────────
def _tag_for(spike: float) -> str:
    return "Strong" if spike >= 6 else "Moderate" if spike >= 4 else "Mild"


def _is_stage2(close: pd.Series) -> bool:
    if len(close) < 221:
        return False
    price = float(close.iloc[-1])
    sma50, sma150, sma200 = (float(close.tail(n).mean()) for n in (50, 150, 200))
    sma200_prev = float(close.iloc[-221:-21].mean())
    return bool(price > sma150 > sma200 and sma200 > sma200_prev and price > sma50)


def analyze_symbol(symbol: str, df: pd.DataFrame, bench_close: pd.Series):
    """Delivery-spike analysis of one stock from cached daily bars; None if the spike is too small.
    The caller applies the Stage 2 trend filter using the returned "stage2" flag."""
    try:
        if df is None or len(df) < 30:
            return None
        close = df["Close"].dropna()
        vol = df["Volume"].dropna()
        if len(close) < 30 or len(vol) < 21:
            return None
        stage2 = _is_stage2(close)
        avg_volume = float(vol.iloc[-21:-1].mean())
        if avg_volume <= 0:
            return None
        spike = float(vol.iloc[-1]) / avg_volume
        if spike < SPIKE_MIN:
            return None
        roc = (float(close.iloc[-1]) / float(close.iloc[-22]) - 1) * 100
        bench_roc = (float(bench_close.iloc[-1]) / float(bench_close.iloc[-22]) - 1) * 100
        hi52 = float(close.tail(252).max())
        return {
            "symbol": symbol,
            "symbol_clean": symbol.replace(".NS", ""),
            "date": close.index[-1].strftime("%Y-%m-%d"),
            "price": round(float(close.iloc[-1]), 2),
            "volume": int(vol.iloc[-1]),
            "delivery_spike": round(spike, 2),
            "roc_21d": round(roc, 2),
            "rs_vs_index_21d": round(roc - bench_roc, 2),
            "pct_from_52w_high": round((float(close.iloc[-1]) / hi52 - 1) * 100, 1),
            "stage2": stage2,
            "tag": _tag_for(spike),
        }
    except Exception:
        return None


def _persist_hits(results: list):
    """Daily record used by the Stage 2 Delivery History page (only for Stage 2-filtered scans)."""
    today = datetime.today().date()
    inserted = updated = 0
    for d in results:
        existing = Stage2DeliveryStock.query.filter(
            and_(Stage2DeliveryStock.symbol == d["symbol"], Stage2DeliveryStock.date == today)
        ).first()
        vals = {"price": d["price"], "volume": d["volume"], "delivery_spike": d["delivery_spike"],
                "roc_21d": d["roc_21d"], "rs_vs_index_21d": d["rs_vs_index_21d"]}
        if existing:
            changed = False
            for k, v in vals.items():
                if getattr(existing, k) != v:
                    setattr(existing, k, v)
                    changed = True
            if changed:
                updated += 1
        else:
            db.session.add(Stage2DeliveryStock(symbol=d["symbol"], date=today, **vals))
            inserted += 1
    db.session.commit()
    return inserted, updated


def _load_last() -> dict:
    if os.path.exists(RESULTS_JSON):
        try:
            with open(RESULTS_JSON, 'r', encoding='utf-8') as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            pass
    return {}


def _load_meta() -> list:
    if os.path.exists(META_HISTORY):
        try:
            with open(META_HISTORY, 'r', encoding='utf-8') as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            pass
    return []


def _save_snapshot(payload: dict):
    sid = f"snapshot_{uuid.uuid4().hex}"
    with open(os.path.join(HISTORY_DIR, f"{sid}.json"), 'w', encoding='utf-8') as f:
        json.dump(payload, f)
    meta = _load_meta()
    meta.insert(0, {"snapshot_id": sid, "time": payload["time"], "source": payload["source"],
                    "count": len(payload["stocks"]), "scanned": payload.get("scanned_count"),
                    "stage2_only": payload.get("stage2_only")})
    meta = meta[:HISTORY_LIMIT]
    with open(META_HISTORY, 'w', encoding='utf-8') as f:
        json.dump(meta, f)
    keep = {f"{m['snapshot_id']}.json" for m in meta} | {'meta_history.json'}
    for fname in os.listdir(HISTORY_DIR):
        if fname not in keep:
            try:
                os.remove(os.path.join(HISTORY_DIR, fname))
            except OSError:
                pass


def _filter_sort(stocks: list, symbol_filter: str, sort_by: str) -> list:
    rows = [s for s in stocks if not symbol_filter or symbol_filter in s["symbol"]]
    key = {"volume": "volume", "roc": "roc_21d", "rs": "rs_vs_index_21d"}.get(sort_by, "delivery_spike")
    return sorted(rows, key=lambda x: x.get(key) or 0, reverse=True)


# ── Routes ───────────────────────────────────────────────────────────────────
def _render(stocks_all, sort_by="delivery_spike", symbol_filter=""):
    last = _load_last()
    _, active_name, is_default = _active_source()
    return render_template(
        "stage2_delivery_screener.html",
        stocks=_filter_sort(stocks_all, symbol_filter, sort_by),
        total_hits=len(stocks_all),
        sort_by=sort_by,
        symbol_filter=symbol_filter,
        last=last,
        history=_load_meta(),
        is_default_source=is_default,
        active_file=active_name,
        default_label=DEFAULT_LABEL,
        spike_min=SPIKE_MIN,
    )


@stage2_delivery_bp.route("/stage2-delivery-screener", methods=["GET"])
def stage2_delivery_screener_view():
    sort_by = request.args.get("sort", "delivery_spike")
    symbol_filter = request.args.get("symbol", "").upper().strip()
    return _render(_load_last().get("stocks", []), sort_by, symbol_filter)


@stage2_delivery_bp.route("/stage2-delivery-screener", methods=["POST"])
def stage2_delivery_screener_process():
    from app.services.market_data_cache import ind_cache

    file = request.files.get("file")
    use_default = request.form.get("use_default") == "1"
    stage2_only = (request.form.getlist("stage2_only") or ["1"])[-1] == "1"   # hidden 0 + checkbox 1

    if file and file.filename:
        from werkzeug.utils import secure_filename
        filename = secure_filename(file.filename)
        ext = os.path.splitext(filename)[1].lower()
        if ext not in ('.csv', '.xlsx', '.xls'):
            flash("Please upload a .csv, .xlsx or .xls file.", "error")
            return redirect(url_for("stage2_delivery.stage2_delivery_screener_view"))
        filepath = os.path.join(UPLOAD_FOLDER, f"uploaded_tickers{ext}")
        file.save(filepath)
        source_name = filename
        try:
            symbols = _read_symbols_file(filepath)
        except Exception as exc:
            flash(f"Could not read file: {exc}", "error")
            return redirect(url_for("stage2_delivery.stage2_delivery_screener_view"))
        with open(LAST_CSV_CONFIG, 'w', encoding='utf-8') as f:
            json.dump({'path': filepath, 'name': filename}, f)
    else:
        if use_default:
            filepath, source_name = DEFAULT_CSV, DEFAULT_LABEL
        else:
            filepath, source_name, _ = _active_source()
        if not os.path.exists(filepath):
            flash(f"Source file not found: {filepath}. Upload a CSV with a Symbol column.", "error")
            return redirect(url_for("stage2_delivery.stage2_delivery_screener_view"))
        try:
            symbols = _read_symbols_file(filepath)
        except Exception as exc:
            flash(f"Could not read file: {exc}", "error")
            return redirect(url_for("stage2_delivery.stage2_delivery_screener_view"))

    if not symbols:
        flash("The file has no symbols.", "error")
        return redirect(url_for("stage2_delivery.stage2_delivery_screener_view"))

    # Shared price cache first; yfinance only for symbols the cache is missing
    try:
        frames, fetch_report = ind_cache.get_price_history_bulk(symbols + ["^NSEI"], interval="1d", lookback_days=330)
    except Exception as exc:
        flash(f"Price data could not be loaded: {exc}", "error")
        return redirect(url_for("stage2_delivery.stage2_delivery_screener_view"))
    frames = frames or {}
    fetch_report = fetch_report or {}
    bench = frames.get("^NSEI")
    if bench is None or len(bench) < 23:
        flash("Benchmark (Nifty 50) data is unavailable right now. Try again shortly.", "error")
        return redirect(url_for("stage2_delivery.stage2_delivery_screener_view"))
    bench_close = bench["Close"].dropna()

    spiked = [r for r in (analyze_symbol(s, frames.get(s), bench_close) for s in symbols) if r]
    results = [r for r in spiked if r["stage2"]] if stage2_only else spiked
    results.sort(key=lambda x: x["delivery_spike"], reverse=True)

    payload = {
        "stocks": results,
        "time": datetime.now().strftime("%d-%b-%Y %H:%M:%S"),
        "source": source_name,
        "scanned_count": len(symbols),
        "with_data": sum(1 for s in symbols if s in frames),
        "no_data_count": sum(1 for s in symbols if s not in frames),
        "spike_total": len(spiked),
        "excluded_count": len(spiked) - len(results),
        "benchmark_label": "Nifty 50 (^NSEI)",
        "cache_hits": fetch_report.get("from_cache", 0),
        "yf_fetches": fetch_report.get("fetched", 0),
        "stage2_only": stage2_only,
        "price_data_asof": bench_close.index[-1].strftime("%d-%b-%Y"),
    }
    if stage2_only:
        ins, upd = _persist_hits(results)
        payload["history_note"] = f"Saved to Stage 2 Delivery History: {ins} new, {upd} updated"
    with open(RESULTS_JSON, 'w', encoding='utf-8') as f:
        json.dump(payload, f)
    _save_snapshot(payload)
    return redirect(url_for("stage2_delivery.stage2_delivery_screener_view", scanned=1))


@stage2_delivery_bp.route("/stage2-delivery-screener/clear-source", methods=["POST"])
def stage2_delivery_clear_source():
    try:
        if os.path.exists(LAST_CSV_CONFIG):
            os.remove(LAST_CSV_CONFIG)
    except OSError:
        pass
    return redirect(url_for("stage2_delivery.stage2_delivery_screener_view"))


@stage2_delivery_bp.route("/stage2-delivery-screener/restore/<snapshot_id>", methods=["POST"])
def stage2_delivery_restore(snapshot_id):
    safe_id = os.path.basename(snapshot_id)
    path = os.path.join(HISTORY_DIR, f"{safe_id}.json")
    if not os.path.exists(path):
        flash("That scan is no longer available.", "error")
        return redirect(url_for("stage2_delivery.stage2_delivery_screener_view"))
    try:
        with open(path, 'r', encoding='utf-8') as f:
            payload = json.load(f)
        payload["time"] = payload.get("time", "") + " (Restored)"
        with open(RESULTS_JSON, 'w', encoding='utf-8') as f:
            json.dump(payload, f)
    except (json.JSONDecodeError, OSError):
        flash("Could not restore that scan.", "error")
    return redirect(url_for("stage2_delivery.stage2_delivery_screener_view"))


@stage2_delivery_bp.route("/stage2-delivery-screener/export")
def stage2_delivery_export():
    """CSV of the current results (same filter and sort as on screen). UTF-8 with BOM so Excel opens it cleanly."""
    sort_by = request.args.get("sort", "delivery_spike")
    symbol_filter = request.args.get("symbol", "").upper().strip()
    last = _load_last()
    rows = _filter_sort(last.get("stocks", []), symbol_filter, sort_by)
    if not rows:
        return redirect(url_for("stage2_delivery.stage2_delivery_screener_view"))
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["Rank", "Symbol", "Date", "Price", "Volume", "Delivery Spike (x)", "ROC 21D %",
                "RS vs Nifty 21D %", "Pct From 52W High", "Stage 2", "Tag"])
    for i, r in enumerate(rows, 1):
        w.writerow([i, r["symbol_clean"], r["date"], r["price"], r["volume"], r["delivery_spike"],
                    r["roc_21d"], r["rs_vs_index_21d"], r.get("pct_from_52w_high"), r.get("stage2"), r["tag"]])
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return send_file(io.BytesIO(out.getvalue().encode("utf-8-sig")), mimetype="text/csv",
                     as_attachment=True, download_name=f"Stage2_Delivery_{stamp}.csv")


@stage2_delivery_bp.route("/stage2-delivery-history")
def stage2_delivery_history():
    cutoff = datetime.today().date() - timedelta(days=30)
    symbol_filter = request.args.get("symbol", "").upper().strip()
    date_filter = request.args.get("date", "").strip()

    query = Stage2DeliveryStock.query.filter(Stage2DeliveryStock.date >= cutoff)

    if symbol_filter:
        query = query.filter(Stage2DeliveryStock.symbol.ilike(f"%{symbol_filter}%"))

    if date_filter:
        try:
            parsed_date = datetime.strptime(date_filter, "%Y-%m-%d").date()
            query = query.filter(Stage2DeliveryStock.date == parsed_date)
        except ValueError:
            flash("⚠️ Invalid date format. Please use YYYY-MM-DD.", "error")

    stocks = query.order_by(Stage2DeliveryStock.date.desc()).all()

    counts = db.session.query(
        Stage2DeliveryStock.symbol,
        db.func.count(Stage2DeliveryStock.date).label("days_present")
    ).filter(Stage2DeliveryStock.date >= cutoff).group_by(Stage2DeliveryStock.symbol).all()

    presence_map = {symbol: days for symbol, days in counts}

    enriched = []
    for stock in stocks:
        days = presence_map.get(stock.symbol, 0)
        tag = (
            "🔥 30D" if days >= 30 else
            "📆 15D" if days >= 15 else
            "🕒 7D" if days >= 7 else
            "⏳ 3D" if days >= 3 else ""
        )
        enriched.append({
            "date": stock.date,
            "symbol": stock.symbol,
            "symbol_clean": stock.symbol.replace(".NS", ""),
            "price": stock.price,
            "volume": stock.volume,
            "delivery_spike": stock.delivery_spike,
            "roc_21d": stock.roc_21d,
            "rs_vs_index_21d": stock.rs_vs_index_21d,
            "days_present": days,
            "tag": tag
        })

    return render_template("stage2_delivery_history.html",
                           stocks=enriched,
                           symbol_filter=symbol_filter,
                           date_filter=date_filter)