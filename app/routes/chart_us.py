import os
import json
import numpy as np
import pandas as pd
import yfinance as yf
from app.services import price_guard
from datetime import datetime, timedelta
from flask import Blueprint, render_template, jsonify, request

chart_us_bp = Blueprint("chart_engine_us", __name__)

_PROJECT_ROOT    = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
UPLOAD_FOLDER    = os.path.join(_PROJECT_ROOT, 'uploads', 'volar_us')
RESULTS_JSON     = os.path.join(UPLOAD_FOLDER, 'last_volar_us_results.json')
BENCHMARK_SYMBOL = "^GSPC"

def calculate_ema(series, span):
    return series.ewm(span=span, adjust=False).mean()

def calculate_sma(series, window):
    return series.rolling(window=window).mean()

def calculate_slope(series, window=5):
    """Calculates the short-term directional slope using a rolling linear regression."""
    y = series.tail(window).values
    x = np.arange(len(y))
    if len(y) < window:
        return 0.0
    slope, _ = np.polyfit(x, y, 1)
    return slope

@chart_us_bp.route("/analytics-chart-us")
def chart_us_dashboard():
    default_stock = request.args.get("symbol", "NVDA")
    return render_template("chart_us.html", default_stock=default_stock)

# display months → exact download window (EMA-200 needs ~200 bars ≈ 10 months warm-up)
RANGE_OPTIONS = {
    "3M": {"months": 3,  "download_days": 420},   # 14 months
    "6M": {"months": 6,  "download_days": 540},   # 18 months
    "1Y": {"months": 12, "download_days": 730},   # 24 months
    "2Y": {"months": 24, "download_days": 1095},  # 36 months
}

@chart_us_bp.route("/api/v1/chart-telemetry-us/<symbol>")
def get_chart_telemetry_us(symbol):
    try:
        symbol_clean = symbol.strip().upper().replace(".NS", "").replace(".", "-")

        range_key = request.args.get("range", "1Y").strip().upper()
        if range_key not in RANGE_OPTIONS:
            range_key = "1Y"
        range_cfg = RANGE_OPTIONS[range_key]

        # Use precise start date so we only download what we need for this range.
        start_date = (datetime.today() - timedelta(days=range_cfg["download_days"])).strftime("%Y-%m-%d")
        data = price_guard.daily(
            [symbol_clean, BENCHMARK_SYMBOL],
            start=start_date,
            interval="1d",
            auto_adjust=True,
            progress=False
        )

        if data.empty:
            return jsonify({"status": "error", "message": f"No data returned for '{symbol_clean}'."}), 400

        # Enforce standard yfinance MultiIndex layout conventions
        if isinstance(data.columns, pd.MultiIndex):
            if data.columns.names[0] != 'Price':
                try: data.columns = data.columns.swaplevel(0, 1)
                except Exception: pass
            data.columns.names = ['Price', 'Ticker']

        if 'Close' not in data or symbol_clean not in data['Close'].columns:
            return jsonify({"status": "error", "message": f"Invalid US ticker '{symbol_clean}'."}), 400

        volume_series = data['Volume'][symbol_clean] if 'Volume' in data else pd.Series(dtype=float)

        combined = pd.DataFrame({
            "open":   data['Open'][symbol_clean],
            "high":   data['High'][symbol_clean],
            "low":    data['Low'][symbol_clean],
            "stock":  data['Close'][symbol_clean],
            "bench":  data['Close'][BENCHMARK_SYMBOL],
            "volume": volume_series
        })

        combined = combined.dropna(subset=["stock", "open", "high", "low"])
        combined["bench"]  = combined["bench"].ffill().bfill()
        combined["volume"] = combined["volume"].fillna(0)
        combined = combined.sort_index()
        combined = combined[~combined.index.duplicated(keep='first')]

        # Show whatever history exists (new listings too); only refuse when there is nothing to draw.
        if len(combined) < 2:
            return jsonify({"status": "error", "message": f"'{symbol_clean}' has too little price history to draw a chart."}), 400

        # --- Indicator Calculations ---
        combined['ema10']  = calculate_ema(combined['stock'], 10)
        combined['ema20']  = calculate_ema(combined['stock'], 20)
        combined['ema50']  = calculate_ema(combined['stock'], 50)
        combined['ema100'] = calculate_ema(combined['stock'], 100)
        combined['ema150'] = calculate_ema(combined['stock'], 150)
        combined['ema200'] = calculate_ema(combined['stock'], 200)

        # 1. Base RS Ratio Line Metrics
        combined['rs_ratio'] = combined['stock'] / combined['bench']
        combined['rs_sma10'] = calculate_sma(combined['rs_ratio'], 10)
        combined['rs_ema21'] = calculate_ema(combined['rs_ratio'], 21)
        combined['rs_sma50'] = calculate_sma(combined['rs_ratio'], 50)

        # 2. RS Divergence Phase Matrix
        combined['rs_slope']    = combined['rs_ratio'].rolling(window=5).apply(calculate_slope)
        combined['bench_slope'] = combined['bench'].rolling(window=5).apply(calculate_slope)

        def assign_divergence_strength(row):
            rs_m = row['rs_slope']
            sp_m = row['bench_slope']
            
            # True Alpha Divergence (RS rises, S&P drops) -> Blue Bar
            if rs_m > 0 and sp_m < 0:
                return 2.0
            # Outperformance (Both rise, RS faster than S&P) -> Light Blue Bar
            elif rs_m > 0 and sp_m >= 0 and rs_m > sp_m:
                return 1.0
            # Relative Underperformance -> Light Red Bar
            elif rs_m <= 0 and sp_m > 0:
                return -1.0
            # Flushing Phase (Both indicators drop) -> Dark Red Bar
            elif rs_m < 0 and sp_m <= 0:
                return -2.0
            return 0.0

        combined['div_strength'] = combined.apply(assign_divergence_strength, axis=1)

        cached_rs_pct = 50
        if os.path.exists(RESULTS_JSON):
            with open(RESULTS_JSON, 'r') as f:
                try:
                    for s in json.load(f).get('stocks', []):
                        if s['symbol'].strip().upper() == symbol_clean:
                            cached_rs_pct = int(s.get('rs_percentile', 50))
                            break
                except Exception: pass

        # RS rising 3-day flag: True when RS has increased for 3 consecutive sessions.
        # Must be computed on the FULL combined DataFrame BEFORE slicing to display
        # range — otherwise the 'display' view won't have the column and row['rs_up_3d']
        # raises KeyError ("Couldn't load APA: 'rs_up_3d'").
        combined['rs_inc']   = combined['rs_ratio'] > combined['rs_ratio'].shift(1)
        combined['rs_up_3d'] = (
            combined['rs_inc'].rolling(window=3).sum()
            .apply(lambda x: 1 if x == 3 else 0)
            .fillna(0)
        )

        # Rolling 252-day self-percentile: for each day, what % of the past 252 days
        # had a lower RS ratio than today — shows RS momentum cycle highs/lows.
        combined['rs_pct_rolling'] = (
            combined['rs_ratio']
            .rolling(252, min_periods=20)
            .apply(lambda x: round(100.0 * (x < x.iloc[-1]).sum() / len(x)), raw=False)
            .fillna(50)
            .astype(int)
        )

        # Trim outputs down to the requested display range to keep payloads lightweight
        range_start = combined.index[-1] - pd.DateOffset(months=range_cfg["months"])
        display = combined[combined.index >= range_start].copy()
        # Fill any NaN in indicator columns so LightweightCharts never receives null
        for _col in ['ema10','ema20','ema50','ema100','ema150','ema200',
                     'rs_sma10','rs_ema21','rs_sma50']:
            display[_col] = display[_col].bfill().ffill()
        # very short histories: an average can be empty for every bar; fall back to the raw series
        for _col, _base in [('ema10','stock'),('ema20','stock'),('ema50','stock'),('ema100','stock'),('ema150','stock'),
                            ('ema200','stock'),('rs_sma10','rs_ratio'),('rs_ema21','rs_ratio'),('rs_sma50','rs_ratio')]:
            display[_col] = display[_col].fillna(display[_base])

        series_data = {
            "candles": [], "ema10": [], "ema20": [], "ema50": [], "ema100": [], "ema150": [], "ema200": [],
            "rs_ratio": [], "rs_sma10": [], "rs_ema21": [], "rs_sma50": [],
            "spx_line": [], "div_hist": [], "rs_up_markers": []
        }

        for idx, row in display.iterrows():
            date_str = idx.strftime("%Y-%m-%d")

            series_data["candles"].append({
                "time": date_str, "open": round(float(row['open']), 2), "high": round(float(row['high']), 2),
                "low": round(float(row['low']), 2), "close": round(float(row['stock']), 2),
                "volume": int(row['volume']), "rs_pct": int(row['rs_pct_rolling'])
            })

            # Append core trend metrics
            for key in ["ema10", "ema20", "ema50", "ema100", "ema150", "ema200"]:
                series_data[key].append({"time": date_str, "value": round(float(row[key]), 2)})

            # Append custom RS profile fields
            series_data["rs_ratio"].append({"time": date_str, "value": round(float(row['rs_ratio']), 6)})
            series_data["rs_sma10"].append({"time": date_str, "value": round(float(row['rs_sma10']), 6)})
            series_data["rs_ema21"].append({"time": date_str, "value": round(float(row['rs_ema21']), 6)})
            series_data["rs_sma50"].append({"time": date_str, "value": round(float(row['rs_sma50']), 6)})

            # Track benchmark index values
            series_data["spx_line"].append({"time": date_str, "value": round(float(row['bench']), 2)})

            # Map divergence strength metrics to standard hexadecimal color codes
            v_strength = row['div_strength']
            color = '#3B82F6' if v_strength == 2.0 else ('#60A5FA' if v_strength == 1.0 else ('#F87171' if v_strength == -1.0 else '#B91C1C'))
            series_data["div_hist"].append({"time": date_str, "value": float(v_strength), "color": color})

            if int(row['rs_up_3d']) == 1:
                series_data["rs_up_markers"].append({
                    "time":  date_str,
                    "price": round(float(row['low']), 2)
                })

        # ── RS trend state for toolbar badge and line colour ramp ──────────
        rs_vals    = [p["value"] for p in series_data["rs_ratio"]]
        rs_sma10_v = [p["value"] for p in series_data["rs_sma10"]]
        rs_ema21_v = [p["value"] for p in series_data["rs_ema21"]]

        rs_trend_state = "neutral"
        if len(rs_vals) >= 2 and rs_sma10_v and rs_ema21_v:
            rising  = rs_vals[-1] > rs_sma10_v[-1] and rs_sma10_v[-1] > rs_ema21_v[-1]
            falling = rs_vals[-1] < rs_sma10_v[-1] and rs_sma10_v[-1] < rs_ema21_v[-1]
            if rising:   rs_trend_state = "rising"
            elif falling: rs_trend_state = "falling"

        # RS outperformance vs S&P 500 over last 3 months (~63 bars)
        rs_outperf_3m = None
        if len(rs_vals) >= 63:
            rs_outperf_3m = round((rs_vals[-1] / rs_vals[-63] - 1) * 100, 1)

        # Sector from screener cache
        cached_sector = ""
        if os.path.exists(RESULTS_JSON):
            try:
                with open(RESULTS_JSON) as f:
                    for s in json.load(f).get("stocks", []):
                        if s.get("symbol", "").strip().upper() == symbol_clean:
                            cached_sector = s.get("sector", "")
                            break
            except Exception:
                pass

        # 52-week high proximity
        w52_high = float(combined['high'].tail(252).max()) if 'high' in combined.columns else None
        last_close = float(combined['stock'].iloc[-1])
        pct_from_52w = round((last_close / w52_high - 1) * 100, 1) if w52_high else None

        return jsonify({
            "status":          "success",
            "symbol":          symbol_clean,
            "range":           range_key,
            "rs_percentile":   cached_rs_pct,
            "rs_trend_state":  rs_trend_state,
            "rs_outperf_3m":   rs_outperf_3m,
            "sector":          cached_sector,
            "w52_high":        round(w52_high, 2) if w52_high else None,
            "pct_from_52w":    pct_from_52w,
            "series":          series_data,
        })

    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500