import os
import json
import threading
import numpy as np
import pandas as pd
import yfinance as yf
from datetime import datetime
from flask import Blueprint, render_template, request, send_file, jsonify
from werkzeug.utils import secure_filename

stage2_launchpad_bp = Blueprint("stage2_launchpad", __name__)

_lock     = threading.Lock()
_progress = {"running": False, "pct": 0, "msg": "Idle", "processed": 0, "total": 0}

# --- PATH COMPARTMENTALIZATION ---
UPLOAD_FOLDER = os.path.abspath(os.path.join(os.getcwd(), 'uploads', 'stage2_launchpad'))
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

def _results_path(market):
    return os.path.join(UPLOAD_FOLDER, f'last_launchpad_results_{market.upper()}.json')

def calculate_ema(series, span):
    return series.ewm(span=span, adjust=False).mean()

def verify_chart_geometry(df, sym):
    if len(df) < 200:
        return None

    close = pd.to_numeric(df['Close'], errors='coerce').dropna()
    volume = pd.to_numeric(df['Volume'], errors='coerce').fillna(1.0)

    if len(close) < 200:
        return None

    ema10  = calculate_ema(close, 10)
    ema20  = calculate_ema(close, 20)
    ema50  = calculate_ema(close, 50)
    ema100 = calculate_ema(close, 100)
    ema200 = calculate_ema(close, 200)

    current_price = close.iloc[-1]

    is_fanned_out = (
        current_price > ema10.iloc[-1] and
        ema10.iloc[-1] > ema20.iloc[-1] and
        ema20.iloc[-1] > ema50.iloc[-1] and
        ema50.iloc[-1] > ema100.iloc[-1] and
        ema100.iloc[-1] > ema200.iloc[-1]
    )
    if not is_fanned_out:
        return None

    if len(ema50) >= 40:
        historical_ema50  = ema50.iloc[-40:-20]
        historical_ema200 = ema200.iloc[-40:-20]
        ema_spreads = (historical_ema50 - historical_ema200).abs() / historical_ema200
        if ema_spreads.mean() > 0.10:
            return None

    current_ema_spread = (ema10.iloc[-1] - ema50.iloc[-1]) / ema50.iloc[-1]
    if current_ema_spread > 0.05:
        return None

    current_vol  = volume.iloc[-1]
    avg_20d_vol  = volume.iloc[-21:-1].mean() if len(volume) >= 21 else 1.0
    volume_ratio = current_vol / avg_20d_vol if avg_20d_vol > 0 else 1.0
    if volume_ratio < 1.3:
        return None

    high_52w = close.max()
    pullback = (high_52w - current_price) / high_52w
    if pullback > 0.25:
        return None

    return {
        "price":        round(current_price, 2),
        "volume_ratio": round(volume_ratio, 2),
        "pullback_pct": round(pullback * 100, 2),
        "ema200":       round(ema200.iloc[-1], 2)
    }

def run_launchpad_pipeline(symbols, market_type="US"):
    results = []
    print(f"📥 Running strict structural trend geometry scan over {len(symbols)} tickers...")

    benchmark = "^GSPC" if market_type == "US" else "^CRSLDX"

    # Shared price cache first; yfinance is used only for symbols the cache cannot supply
    from app.services.market_data_cache import cached_history
    frames = cached_history(symbols, market_type, lookback_days=260)
    missing = [s for s in symbols if s not in frames]
    data = None
    if missing:                                    # exceptional: not in cache / fetch failed
        data = yf.download(missing + [benchmark], period="1y", interval="1d", auto_adjust=True)
        if data.empty:
            data = None
        else:
            data.index = data.index.tz_localize(None)
    if not frames and data is None:
        return []

    for sym in symbols:
        try:
            if sym in frames:
                stock_df = frames[sym].dropna(subset=['Close'])
            elif data is None:
                continue
            elif isinstance(data.columns, pd.MultiIndex):
                if sym not in data.columns.get_level_values(1):
                    continue
                stock_df = data.xs(sym, level=1, axis=1).dropna(subset=['Close'])
                if isinstance(stock_df.columns, pd.MultiIndex):
                    stock_df.columns = stock_df.columns.get_level_values(0)
            else:
                if sym in data.columns:
                    stock_df = data[[sym]].dropna()
                    stock_df.columns = ['Close']
                else:
                    continue

            if stock_df.empty or len(stock_df) < 100:
                continue

            # Volume liquidity filter — skip illiquid stocks (20-day avg vol < 100k)
            if 'Volume' in stock_df.columns:
                _avg_vol20 = float(stock_df['Volume'].tail(20).mean())
                if _avg_vol20 < 100_000:
                    continue

            metrics = verify_chart_geometry(stock_df, sym)
            if metrics:
                metrics["symbol"] = sym.replace(".NS", "")
                results.append(metrics)
                print(f"🔥 STRICT PASS: {sym} matches pattern.")
        except Exception as e:
            print(f"Error checking symbol {sym}: {e}")
            continue

    if not results:
        return []

    df_res = pd.DataFrame(results)
    df_res.sort_values(by=["volume_ratio", "pullback_pct"], ascending=[False, True], inplace=True)
    df_res.reset_index(drop=True, inplace=True)
    for idx, row in df_res.iterrows():
        df_res.at[idx, "rank"] = idx + 1

    return df_res.to_dict(orient="records")

# --- ASYNC BACKGROUND SCAN ---

def _resolve_symbols(market):
    if market == "INDIA":
        url = "https://archives.nseindia.com/content/indices/ind_nifty500list.csv"
        df_input = pd.read_csv(url)
        col_name = 'Symbol' if 'Symbol' in df_input.columns else 'symbol'
        return [str(s).strip().upper() + ".NS" for s in df_input[col_name].dropna().unique()]
    else:
        filepath = os.path.abspath(os.path.join(os.getcwd(), 'data', 'snp500.csv'))
        if not os.path.exists(filepath):
            url = 'https://en.wikipedia.org/wiki/List_of_S%26P_500_companies'
            tables = pd.read_html(url)
            return tables[0]['Symbol'].str.replace('.', '-', regex=False).tolist()
        df_input = pd.read_csv(filepath, encoding='latin-1')
        col_name = 'Symbol' if 'Symbol' in df_input.columns else 'symbol'
        return [str(s).strip().upper().replace('.', '-') for s in df_input[col_name].dropna().unique()]


def _resolve_custom_csv(filepath, market):
    df_input = pd.read_csv(filepath, encoding='latin-1')
    col_name = next((c for c in df_input.columns if c.lower() in ('symbol', 'ticker', 'stock')), df_input.columns[0])
    symbols = [str(s).strip().upper() for s in df_input[col_name].dropna().unique()]
    if market == "INDIA":
        return [s if s.endswith(".NS") else s + ".NS" for s in symbols]
    return [s.replace('.', '-') for s in symbols]


def _run_scan(market, custom_csv_path=None):
    try:
        with _lock:
            _progress.update({"msg": "Resolving symbols…", "pct": 2})

        if custom_csv_path and os.path.exists(custom_csv_path):
            symbols = _resolve_custom_csv(custom_csv_path, market)
        else:
            symbols = _resolve_symbols(market)[:150]

        total = len(symbols)
        with _lock:
            _progress.update({"total": total, "pct": 5, "msg": f"Downloading data for {total} symbols…"})

        stocks = run_launchpad_pipeline(symbols, market_type=market)
        last_time = datetime.now().strftime("%d-%b-%Y %H:%M:%S")
        results_path = _results_path(market)
        with open(results_path, 'w') as f:
            json.dump({'stocks': stocks, 'time': last_time, 'market': market}, f)
    except Exception as e:
        with _lock:
            _progress["msg"] = f"Error: {e}"
    finally:
        with _lock:
            _progress.update({"running": False, "pct": 100})


# --- FLASK VIEW INTERFACE CONTROLLERS ---

@stage2_launchpad_bp.route("/stage2-launchpad/progress")
def launchpad_progress():
    with _lock:
        return jsonify(dict(_progress))


@stage2_launchpad_bp.route("/stage-analysis-guide")
def stage_analysis_guide():
    return render_template("stage_analysis_guide_view.html")


@stage2_launchpad_bp.route("/stage2-launchpad-scan", methods=["GET", "POST"])
def launchpad_scan_process():
    stocks    = []
    last_time = None
    market    = request.args.get('market', 'US').upper()

    results_path = _results_path(market)
    if os.path.exists(results_path):
        with open(results_path, 'r') as f:
            cache = json.load(f)
            stocks    = cache.get('stocks', [])
            last_time = cache.get('time')

    if request.method == "POST":
        market = request.form.get('market', market).upper()
        with _lock:
            if _progress.get("running"):
                return jsonify({"status": "already_running"}), 409
            _progress.update({"running": True, "pct": 0, "msg": "Starting…", "processed": 0, "total": 0})

        custom_csv_path = None
        uploaded = request.files.get('custom_csv')
        if uploaded and uploaded.filename:
            fname = secure_filename(uploaded.filename)
            custom_csv_path = os.path.join(UPLOAD_FOLDER, 'last_custom_symbols.csv')
            uploaded.save(custom_csv_path)
        elif request.form.get('use_last_csv') == '1':
            last_path = os.path.join(UPLOAD_FOLDER, 'last_custom_symbols.csv')
            if os.path.exists(last_path):
                custom_csv_path = last_path

        threading.Thread(target=_run_scan, args=(market, custom_csv_path), daemon=True).start()
        return jsonify({"status": "started"})

    with _lock:
        scan_running = _progress.get("running", False)
    return render_template("stage2_launchpad.html", stocks=stocks, last_time=last_time, market=market, scan_running=scan_running)


@stage2_launchpad_bp.route("/export-launchpad")
def export_launchpad_csv():
    market       = request.args.get('market', 'US').upper()
    results_path = _results_path(market)
    if os.path.exists(results_path):
        with open(results_path, 'r') as f:
            data = json.load(f)
        stocks = data.get('stocks', [])
        if stocks:
            df = pd.DataFrame(stocks)
            export_path = os.path.join(UPLOAD_FOLDER, f'temp_launchpad_export_{market}.csv')
            df.to_csv(export_path, index=False)
            return send_file(export_path, as_attachment=True, download_name=f"{market}_Stage2_Launchpad_Strict_Trends.csv")
    return "No active data layer cached to export", 404
