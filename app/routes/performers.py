from flask import request, redirect, url_for, Blueprint, render_template, flash, jsonify
from werkzeug.utils import secure_filename
import json
import threading
from functools import lru_cache
import pandas as pd
import yfinance as yf
import os
from datetime import datetime, timedelta
from sqlalchemy import and_
from app.extensions import db
from app.models import DeliverySurgeStock

performers_bp = Blueprint("performers", __name__)

# Kept for the Momentum Strategy page (routes/momentum_strategy.py). The Top Performers scan above no longer uses it.
@lru_cache(maxsize=128)
def get_1yr_return(symbol, suffix=".NS"):
    try:
        from app.services.market_data_cache import cached_history
        full = symbol + suffix
        hist = cached_history([full], "IND" if suffix == ".NS" else "US",
                              lookback_days=260, calendar_days=365).get(full)
        if hist is None or hist.empty:                 # exceptional: not in cache
            hist = yf.Ticker(full).history(period="1y", interval="1d")
        if hist.empty or len(hist) < 2:
            return None
        start_price = hist["Close"].iloc[0]
        end_price = hist["Close"].iloc[-1]
        last_processed_time = datetime.now()  # or from your data pipeline
        return {
            "start_price": round(start_price, 2),
            "end_price": round(end_price, 2),
            "return_pct": round(((end_price - start_price) / start_price) * 100, 2),
            "last_processed_time": last_processed_time 
        }
    except Exception as e:
        print(f"Error fetching {symbol}: {e}")
        return None

def get_top_performers(csv_file, top_n=12, suffix=".NS"):
    if not os.path.exists(csv_file):
        flash(f"CSV file not found: {csv_file}", "error")
        return []

    try:
        df = pd.read_csv(csv_file)
        df.columns = df.columns.str.strip().str.lower()
        results = []

        for symbol in df["symbol"]:
            data = get_1yr_return(symbol, suffix)
            if data:
                results.append({
                    "symbol": symbol,
                    "start_price": float(data["start_price"]),
                    "end_price": float(data["end_price"]),
                    "return_pct": float(data["return_pct"]),
                    "current_price": float(data["end_price"]),
                })

        top_df = pd.DataFrame(results).sort_values(by="return_pct", ascending=False).head(top_n)
        top_df.reset_index(drop=True, inplace=True)
        top_df["rank"] = top_df.index + 1
        return top_df.to_dict(orient="records")
    except Exception as e:
        flash(f"Error processing {csv_file}: {e}", "error")
        return []


_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_STORE_DIR = os.path.join(_ROOT, "uploads", "top_performers")
RESULTS_JSON = os.path.join(_STORE_DIR, "last_results.json")

# (key, csv file, suffix). The screener scans these three lists.
_LISTS = [
    ("nifty_200", "nifty_200.csv", ".NS"),
    ("nifty_500", "nifty_500.csv", ".NS"),
    ("bse_200", "bse_200.csv", ".BO"),
]
TOP_N = 25

_lock = threading.Lock()
_PROG = {"active": False, "stage": "idle", "processed": 0, "total": 0, "error": None, "finished_at": None}


def _set_progress(**kw):
    with _lock:
        _PROG.update(kw)


def _get_progress():
    with _lock:
        return dict(_PROG)


def _return_from_history(hist):
    if hist is None or hist.empty or len(hist) < 2:
        return None
    start_price = float(hist["Close"].iloc[0])
    end_price = float(hist["Close"].iloc[-1])
    if not start_price:
        return None
    return {
        "start_price": round(start_price, 2),
        "end_price": round(end_price, 2),
        "return_pct": round(((end_price - start_price) / start_price) * 100, 2),
    }


def _read_symbols(csv_file):
    df = pd.read_csv(csv_file)
    df.columns = df.columns.str.strip().str.lower()
    return [str(s).strip() for s in df["symbol"].dropna().unique() if str(s).strip()]


def _run_scan():
    """Background job: compute the 1-year return for every symbol once, rank each list, save to disk."""
    from app.services.market_data_cache import cached_history
    try:
        lists, wanted = {}, {}
        for key, fname, suffix in _LISTS:
            path = os.path.join(_ROOT, "data", fname)
            if not os.path.exists(path):
                lists[key] = []
                continue
            syms = _read_symbols(path)
            lists[key] = [(s, suffix) for s in syms]
            for s in syms:
                wanted[s + suffix] = suffix
        full_syms = list(wanted)
        _set_progress(active=True, stage="fetching_prices", processed=0, total=len(full_syms), error=None)

        hist = {}
        for suffix, market in ((".NS", "IND"), (".BO", "IND")):
            batch = [f for f in full_syms if wanted[f] == suffix]
            if batch:
                hist.update(cached_history(batch, market, lookback_days=260, calendar_days=365))

        returns = {}
        for i, full in enumerate(full_syms, 1):
            data = _return_from_history(hist.get(full))
            if data is None:                                   # not in the shared cache: one direct fetch
                try:
                    data = _return_from_history(yf.Ticker(full).history(period="1y", interval="1d"))
                except Exception:
                    data = None
            returns[full] = data
            if i % 10 == 0 or i == len(full_syms):
                _set_progress(processed=i)

        out = {}
        for key, _f, _s in _LISTS:
            rows = []
            for sym, suffix in lists.get(key, []):
                d = returns.get(sym + suffix)
                if d:
                    rows.append({"symbol": sym, "start_price": d["start_price"], "end_price": d["end_price"],
                                 "return_pct": d["return_pct"], "current_price": d["end_price"]})
            rows.sort(key=lambda r: r["return_pct"], reverse=True)
            rows = rows[:TOP_N]
            for n, r in enumerate(rows, 1):
                r["rank"] = n
            out[key] = rows

        n200, n500, bse = (set(r["symbol"] for r in out[k]) for k in ("nifty_200", "nifty_500", "bse_200"))
        payload = {
            "nifty_200": out["nifty_200"], "nifty_500": out["nifty_500"], "bse_200": out["bse_200"],
            "overlap_n200_bse": sorted(n200 & bse), "overlap_n200_n500": sorted(n200 & n500),
            "overlap_bse_n500": sorted(bse & n500), "overlap_all": sorted(n200 & bse & n500),
            "last_processed_time": datetime.now().isoformat(timespec="seconds"),
        }
        os.makedirs(_STORE_DIR, exist_ok=True)
        tmp = RESULTS_JSON + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f)
        os.replace(tmp, RESULTS_JSON)                           # the old results stay until the new run fully succeeds
        _set_progress(active=False, stage="done", finished_at=payload["last_processed_time"])
    except Exception as e:
        _set_progress(active=False, stage="error", error=str(e))


def _load_saved():
    try:
        with open(RESULTS_JSON, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


@performers_bp.route("/top-performers", methods=["GET"])
def top_performers_view():
    saved = _load_saved() or {}
    when = None
    if saved.get("last_processed_time"):
        try:
            when = datetime.fromisoformat(saved["last_processed_time"])
        except ValueError:
            when = None
    prog = _get_progress()
    return render_template("top_performers.html",
                           nifty_200=saved.get("nifty_200", []),
                           nifty_500=saved.get("nifty_500", []),
                           bse_200=saved.get("bse_200", []),
                           overlap_n200_bse=set(saved.get("overlap_n200_bse", [])),
                           overlap_n200_n500=set(saved.get("overlap_n200_n500", [])),
                           overlap_bse_n500=set(saved.get("overlap_bse_n500", [])),
                           overlap_all=set(saved.get("overlap_all", [])),
                           last_processed_time=when,
                           has_saved=bool(saved),
                           scanning=prog["active"],
                           scan_error=prog.get("error") if prog.get("stage") == "error" else None,
                           summary_message=None)


@performers_bp.route("/top-performers", methods=["POST"])
def top_performers_process():
    """Start a scan in the background (returns at once). The page polls /top-performers/progress."""
    wants_json = request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.accept_mimetypes.best == "application/json"
    with _lock:
        already = _PROG["active"]
        if not already:
            _PROG.update(active=True, stage="starting", processed=0, total=0, error=None)
    if not already:
        threading.Thread(target=_run_scan, daemon=True, name="top-performers-scan").start()
    if wants_json:
        return jsonify({"status": "running" if already else "started"})
    return redirect(url_for("performers.top_performers_view"))


@performers_bp.route("/top-performers/progress")
def top_performers_progress():
    return jsonify(_get_progress())


@performers_bp.route("/top-performers/export")
def top_performers_export():
    """Excel export of the saved results (nothing is recalculated)."""
    import io
    from flask import send_file
    saved = _load_saved()
    if not saved:
        flash("No saved results to export yet. Run the scan first.", "error")
        return redirect(url_for("performers.top_performers_view"))
    n200, n500, bse = (set(r["symbol"] for r in saved.get(k, [])) for k in ("nifty_200", "nifty_500", "bse_200"))
    out = io.BytesIO()
    with pd.ExcelWriter(out, engine="openpyxl") as writer:
        for key, title in (("nifty_200", "Nifty 200"), ("nifty_500", "Nifty 500"), ("bse_200", "BSE 200")):
            rows = []
            for r in saved.get(key, []):
                sym = r["symbol"]
                rows.append({
                    "Rank": r.get("rank"), "Symbol": sym,
                    "Start Price": r.get("start_price"), "Current Price": r.get("end_price"),
                    "1-Year Return %": r.get("return_pct"),
                    "In Nifty 200": "Yes" if sym in n200 else "", "In Nifty 500": "Yes" if sym in n500 else "",
                    "In BSE 200": "Yes" if sym in bse else "",
                })
            pd.DataFrame(rows, columns=["Rank", "Symbol", "Start Price", "Current Price", "1-Year Return %",
                                        "In Nifty 200", "In Nifty 500", "In BSE 200"]).to_excel(writer, sheet_name=title, index=False)
    out.seek(0)
    return send_file(out, as_attachment=True,
                     download_name=f"Top_Performers_{datetime.now().strftime('%Y%m%d')}.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@performers_bp.route("/upload-csv", methods=["POST"])
def upload_csv():
    file = request.files.get("csv_file")
    if not file or not file.filename.lower().endswith(".csv"):
        flash("Please upload a valid CSV file.", "error")
        return redirect(url_for("performers.top_performers_view"))

    save_path = os.path.join(_ROOT, "data", secure_filename(file.filename))
    file.save(save_path)
    flash(f"Uploaded {file.filename} successfully.", "info")
    return redirect(url_for("performers.top_performers_view"))

# delivery_surge screener code -MCAPge250cr/nifty_750
def load_nifty500_tickers():
    df = pd.read_csv("data/MCAPge250cr.csv")
    df.columns = df.columns.str.strip().str.lower()
    return [s + ".NS" for s in df["symbol"].dropna().unique()]

def _hist_30d(ticker):
    """Last ~30 calendar days of daily bars: shared cache first, yfinance only if the cache has none."""
    from app.services.market_data_cache import cached_history
    market = "IND" if ticker.endswith(".NS") or ticker.startswith("^NSE") or ticker.startswith("^CRSL") else "US"
    df = cached_history([ticker], market, lookback_days=60, calendar_days=30).get(ticker)
    if df is not None and not df.empty:
        return df
    return yf.Ticker(ticker).history(period="30d")

def analyze_stock(ticker, benchmark_hist=None):
    try:
        stock = yf.Ticker(ticker)
        info = stock.info
        market_cap = info.get("marketCap", 0)
        if market_cap < 100 * 10**7:
            return None

        hist = _hist_30d(ticker)
        if hist.empty or len(hist) < 22:
            return None

        latest = hist.iloc[-1]
        avg_volume = hist["Volume"][:-1].mean()
        delivery_spike = latest["Volume"] / avg_volume

        roc = ((latest["Close"] - hist["Close"].iloc[-22]) / hist["Close"].iloc[-22]) * 100

        # ✅ Use cached benchmark history
        if benchmark_hist is None or benchmark_hist.empty or len(benchmark_hist) < 22:
            return None
        benchmark_roc = ((benchmark_hist["Close"].iloc[-1] - benchmark_hist["Close"].iloc[-22]) / benchmark_hist["Close"].iloc[-22]) * 100
        rs_vs_index = roc - benchmark_roc

        return {
            "ticker": ticker,
            "current_price": float(latest["Close"]),
            "price_change": float(latest["Close"] - latest["Open"]),
            "price_change_pct": round(float((latest["Close"] - latest["Open"]) / latest["Open"]) * 100, 2),
            "volume": int(latest["Volume"]),
            "delivery_spike": round(float(delivery_spike), 2),
            "market_cap": int(market_cap),
            "roc_21d": round(float(roc), 2),
            "rs_vs_index_21d": round(float(rs_vs_index), 2)
        }

    except Exception as e:
        print(f"Error analyzing {ticker}: {e}")
        return None

def filter_delivery_surge_stocks(save_to_db=True):
    tickers = load_nifty500_tickers()
    benchmark_hist = _hist_30d("^NSEI")
    today = datetime.today().date()
    results = []
    inserted = 0
    updated = 0

    for ticker in tickers:
        data = analyze_stock(ticker, benchmark_hist=benchmark_hist)
        if not data:
            continue
        if (
            data["price_change"] > 0 and
            data["volume"] > 20000 and
            data["delivery_spike"] >= 4
        ):
            results.append(data)

            if save_to_db:
                existing = DeliverySurgeStock.query.filter(
                    and_(
                        DeliverySurgeStock.symbol == ticker,
                        DeliverySurgeStock.date == today
                    )
                ).first()

                if existing:
                    fields = {
                        "price": data["current_price"],
                        "volume": data["volume"],
                        "delivery_spike": data["delivery_spike"],
                        "roc_21d": data["roc_21d"],
                        "rs_vs_index_21d": data["rs_vs_index_21d"]
                    }
                    changed = False
                    for field, new_val in fields.items():
                        if getattr(existing, field) != new_val:
                            setattr(existing, field, new_val)
                            changed = True
                    if changed:
                        db.session.add(existing)
                        updated += 1
                else:
                    db.session.add(DeliverySurgeStock(
                        symbol=ticker,
                        date=today,
                        price=data["current_price"],
                        volume=data["volume"],
                        delivery_spike=data["delivery_spike"],
                        roc_21d=data["roc_21d"],
                        rs_vs_index_21d=data["rs_vs_index_21d"]
                    ))
                    inserted += 1

    if save_to_db:
        db.session.commit()

    summary_message = f"✅ Updated {updated} stocks, added {inserted} new"
    return results, summary_message


# app/routes/performers.py
delivery_bp = Blueprint("delivery", __name__)

@delivery_bp.route("/delivery-surge", methods=["GET"])
def delivery_surge_view():
    return render_template("delivery_surge.html",
                           stocks=[],
                           summary_message=None,
                           last_processed_time=None,
                           sort_by="delivery_spike")

@delivery_bp.route("/delivery-surge", methods=["POST"])
def delivery_surge_process():
    sort_by = request.form.get("sort", "delivery_spike")

    stocks, summary_message = filter_delivery_surge_stocks(save_to_db=True)

    if sort_by == "roc":
        stocks.sort(key=lambda x: x["roc_21d"], reverse=True)
    elif sort_by == "rs":
        stocks.sort(key=lambda x: x["rs_vs_index_21d"], reverse=True)
    else:
        stocks.sort(key=lambda x: x["delivery_spike"], reverse=True)

    return render_template("delivery_surge.html",
                           stocks=stocks,
                           summary_message=summary_message,
                           last_processed_time=datetime.now(),
                           sort_by=sort_by)



# Delivery Surge History Route
@delivery_bp.route("/delivery/history")
def delivery_history():
    cutoff = datetime.today().date() - timedelta(days=30)
    symbol_filter = request.args.get("symbol", "").upper().strip()
    date_filter = request.args.get("date", "").strip()

    query = DeliverySurgeStock.query.filter(DeliverySurgeStock.date >= cutoff)

    if symbol_filter:
        query = query.filter(DeliverySurgeStock.symbol.ilike(f"%{symbol_filter}%"))

    if date_filter:
        try:
            parsed_date = datetime.strptime(date_filter, "%Y-%m-%d").date()
            query = query.filter(DeliverySurgeStock.date == parsed_date)
        except ValueError:
            flash("⚠️ Invalid date format. Please use YYYY-MM-DD.", "error")

    stocks = query.order_by(DeliverySurgeStock.date.desc()).all()

    counts = db.session.query(
        DeliverySurgeStock.symbol,
        db.func.count(DeliverySurgeStock.date).label("days_present")
    ).filter(DeliverySurgeStock.date >= cutoff).group_by(DeliverySurgeStock.symbol).all()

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

    return render_template("delivery_history.html",
                           stocks=enriched,
                           symbol_filter=symbol_filter,
                           date_filter=date_filter)
