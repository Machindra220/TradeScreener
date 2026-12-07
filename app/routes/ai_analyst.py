import os
import json
import sqlite3
from flask import Blueprint, render_template, request, jsonify
from dotenv import load_dotenv
from app.extensions import csrf

load_dotenv(override=True)

ai_analyst_bp = Blueprint('ai_analyst', __name__)

UPLOADS   = os.path.join(os.getcwd(), 'uploads')
DB_IND    = os.path.join(os.getcwd(), 'data', 'market_cache', 'market_data_ind.db')
DB_US     = os.path.join(os.getcwd(), 'data', 'market_cache', 'market_data_us.db')
BENCH_IND = '^CRSLDX'
BENCH_US  = '^GSPC'

# ── Screener registry ────────────────────────────────────────────────────────

SCREENERS_IND = [
    ("VOLAR Adaptive",   "volar_ind_adaptive/volar_results_ind_adaptive.json", "stocks"),
    ("VOLAR Stage2",     "volar_ind/last_volar_results.json",                  "stocks"),
    ("Minervini",        "minervini_ind/last_minervini_results.json",           "stocks"),
    ("VCP",              "vcp/vcp_ind_results.json",                            "stocks"),
    ("RS-ROC",           "rs_roc/last_rs_roc_results.json",                     "stocks"),
    ("Stage2 Launchpad", "stage2_launchpad_india/results.json",                 "stocks"),
    ("IBD India",        "ibd_india/last_ibd_india_results.json",               "stocks"),
    ("MA Screener",      "ma_screener/ma_ind_results.json",                     "stocks"),
    ("Staircase",        "staircase/staircase_ind_results.json",                "stocks"),
    ("Trendline",        "trendline/trendline_india_results.json",               None),
    ("Qullamaggie",      "qullamaggie/last_q_ind_results.json",                 "stocks"),
    ("Rocket Screener",  "rocket_screener/last_rocket_results_IND.json",        "stocks"),
    ("TechFund",         "techfund_ind/last_techfund_ind_results.json",         "stocks"),
    
]

SCREENERS_US = [
    ("VOLAR Adaptive",   "volar_us_adaptive/volar_results_adaptive.json",       "stocks"),
    ("VOLAR US",         "volar_us/last_volar_us_results.json",                 "stocks"),
    ("Minervini US",     "minervini_us/last_minervini_us_results.json",          "stocks"),
    ("VCP US",           "vcp/vcp_us_results.json",                             "stocks"),
    ("RS-ROC US",        "rs_roc_us/last_rs_roc_us_results.json",               "stocks"),
    ("Stage2 Launchpad US", "stage2_launchpad/last_launchpad_results_US.json",  "stocks"),
    ("IBD US",           "ibd_us/last_ibd_us_results.json",                     "stocks"),
    ("MA Screener US",   "ma_screener/ma_us_results.json",                      "stocks"),
    ("Staircase US",     "staircase/staircase_us_results.json",                 "stocks"),
    ("Trendline US",     "trendline/trendline_us_results.json",                 None),
    ("Qullamaggie US",   "qullamaggie/last_q_us_results.json",                  "stocks"),
    ("Rocket Screener US",  "rocket_screener/last_rocket_results_US.json",      "stocks"),
    ("TechFund US",      "techfund_us/last_techfund_us_results.json",           "stocks"),
]


# ── Screener loader ──────────────────────────────────────────────────────────

def _load_screener(path: str, stocks_key: str | None) -> list:
    full = os.path.join(UPLOADS, path)
    if not os.path.exists(full):
        return []
    try:
        with open(full) as f:
            data = json.load(f)
        if stocks_key:
            items = data.get(stocks_key, [])
        elif isinstance(data, list):
            items = data
        else:
            items = []
            for v in data.values():
                if isinstance(v, list):
                    items.extend(v)
        return [s for s in items if isinstance(s, dict) and s.get('symbol')]
    except Exception:
        return []


# ── Screener aggregation ─────────────────────────────────────────────────────

def _aggregate_screener_data(market: str) -> tuple[list, dict]:
    screeners = SCREENERS_IND if market == "IND" else SCREENERS_US
    symbol_data: dict = {}
    screener_counts: dict = {}

    for label, path, stocks_key in screeners:
        stocks = _load_screener(path, stocks_key)
        screener_counts[label] = len(stocks)
        for s in stocks:
            sym = s.get('symbol', '').upper().replace('.NS', '')
            if not sym:
                continue
            if sym not in symbol_data:
                symbol_data[sym] = {
                    'symbol':       sym,
                    'price':        s.get('price'),
                    'screeners':    [],
                    'rs_percentile':s.get('rs_percentile') or s.get('rs_rating'),
                    'rs_h':         s.get('rs_h'),
                    'roc_3m':       s.get('roc_3m'),
                    'roc_6m':       s.get('roc_6m'),
                    'sector':       s.get('sector'),
                    'pivot':        s.get('pivot'),
                    'volar':        s.get('volar_3m') or s.get('volar'),
                    'sma_50':       s.get('sma_50') or s.get('sma50'),
                    'sma_200':      s.get('sma_200') or s.get('sma200'),
                    'week52_high':  s.get('week52_high') or s.get('high_52w'),
                    'perf_3m':      s.get('perf_3m'),
                    'pullback_pct': s.get('pullback_pct'),
                }
            e = symbol_data[sym]
            if not e['price']        and s.get('price'):           e['price']        = s.get('price')
            if not e['rs_h']         and s.get('rs_h'):            e['rs_h']         = s.get('rs_h')
            if not e['rs_percentile'] and (s.get('rs_percentile') or s.get('rs_rating')):  e['rs_percentile']= s.get('rs_percentile') or s.get('rs_rating')
            if not e['sma_200']      and (s.get('sma_200') or s.get('sma200')):
                e['sma_200'] = s.get('sma_200') or s.get('sma200')
            if not e['sector']       and s.get('sector'):          e['sector']       = s.get('sector')
            if not e['week52_high']  and (s.get('week52_high') or s.get('high_52w')):
                e['week52_high'] = s.get('week52_high') or s.get('high_52w')
            symbol_data[sym]['screeners'].append(label)

    top = sorted(symbol_data.values(), key=lambda x: len(x['screeners']), reverse=True)
    return top[:40], screener_counts


# ── SQLite OHLCV helpers ─────────────────────────────────────────────────────

def _query_ohlcv(db_path: str, symbols: list, lookback: int = 60) -> dict:
    """Fetch last `lookback` daily bars for each symbol from SQLite. Returns {symbol: rows}."""
    if not os.path.exists(db_path):
        return {}
    result = {}
    try:
        conn = sqlite3.connect(db_path, timeout=10)
        for sym in symbols:
            cur = conn.execute(
                "SELECT date, open, high, low, close, volume FROM price_history "
                "WHERE symbol=? AND interval='1d' ORDER BY date DESC LIMIT ?",
                (sym, lookback)
            )
            rows = cur.fetchall()
            if rows:
                # reverse so oldest→newest
                result[sym] = list(reversed(rows))
        conn.close()
    except Exception:
        pass
    return result


def _safe_pct(new_val, old_val) -> float | None:
    if old_val and old_val != 0:
        return round(((new_val - old_val) / old_val) * 100, 1)
    return None


def _enrich_with_ohlcv(top_stocks: list, market: str) -> tuple[dict, dict]:
    """
    Feature 1 + 2 + 3: price action context, RS vs benchmark, stage analysis.
    Returns (stock_ctx dict keyed by symbol, benchmark_ctx dict).
    """
    db_path   = DB_IND if market == "IND" else DB_US
    suffix    = ".NS" if market == "IND" else ""
    benchmark = BENCH_IND if market == "IND" else BENCH_US
    currency  = "₹" if market == "IND" else "$"

    # Build fetch list: top 15 stocks + benchmark
    top15     = top_stocks[:15]
    yf_map    = {}   # clean_sym → yf_symbol
    for s in top15:
        sym    = s['symbol']
        yf_sym = f"{sym}{suffix}" if not sym.endswith('.NS') else sym
        yf_map[sym] = yf_sym

    fetch_syms = list(yf_map.values()) + [benchmark]
    raw        = _query_ohlcv(db_path, fetch_syms, lookback=180)

    # ── Benchmark context ────────────────────────────────────────────────────
    bench_ctx = {}
    bench_rows = raw.get(benchmark, [])
    if len(bench_rows) >= 5:
        bc = [r[4] for r in bench_rows]   # close prices
        bench_ctx = {
            'trend_1w':  _safe_pct(bc[-1], bc[-5])  if len(bc) >= 5  else None,
            'trend_1m':  _safe_pct(bc[-1], bc[-20]) if len(bc) >= 20 else None,
            'trend_3m':  _safe_pct(bc[-1], bc[-60]) if len(bc) >= 60 else None,
            'name':      'Nifty500' if market == 'IND' else 'S&P 500',
        }

    # ── Per-stock context ────────────────────────────────────────────────────
    stock_ctx = {}
    for s in top15:
        sym    = s['symbol']
        yf_sym = yf_map[sym]
        rows   = raw.get(yf_sym, [])
        if len(rows) < 5:
            continue

        dates   = [r[0] for r in rows]
        opens   = [r[1] for r in rows]
        highs   = [r[2] for r in rows]
        lows    = [r[3] for r in rows]
        closes  = [r[4] for r in rows]
        volumes = [r[5] for r in rows]

        # --- Feature 1: Price action ---
        trend_1w = _safe_pct(closes[-1], closes[-5])  if len(closes) >= 5  else None
        trend_1m = _safe_pct(closes[-1], closes[-20]) if len(closes) >= 20 else None

        # Volume pattern: last 3 days vs 10-day avg
        vol_pattern = None
        if len(volumes) >= 10 and volumes[-1]:
            avg_vol    = sum(volumes[-10:]) / 10
            recent_vol = sum(volumes[-3:]) / 3
            if avg_vol > 0:
                ratio = recent_vol / avg_vol
                vol_pattern = "CONTRACTING" if ratio < 0.7 else "EXPANDING" if ratio > 1.4 else "NORMAL"

        # ATR-14
        atr = None
        if len(closes) >= 15:
            trs = []
            for i in range(1, 15):
                idx = -(i)
                tr  = max(
                    highs[idx]  - lows[idx],
                    abs(highs[idx]  - closes[idx - 1]),
                    abs(lows[idx]   - closes[idx - 1])
                )
                trs.append(tr)
            atr = round(sum(trs) / len(trs), 2)

        # 52w high from price data (supplement screener data)
        high_52w = s.get('week52_high')
        if not high_52w and len(highs) >= 20:
            high_52w = round(max(highs[-min(252, len(highs)):]), 2)

        pct_from_high = _safe_pct(closes[-1], high_52w) if high_52w else None

        # --- Feature 2: RS vs benchmark ---
        rs_vs_bench_1w = rs_vs_bench_1m = None
        if bench_ctx:
            if trend_1w is not None and bench_ctx.get('trend_1w') is not None:
                rs_vs_bench_1w = round(trend_1w - bench_ctx['trend_1w'], 1)
            if trend_1m is not None and bench_ctx.get('trend_1m') is not None:
                rs_vs_bench_1m = round(trend_1m - bench_ctx['trend_1m'], 1)

        # --- Feature 3: Weinstein Stage Analysis (150-day / 30-week MA) ---
        # 200 EMA (ema200_pct) is kept separately via screener sma_200 — this is independent.
        stage = None
        stage_detail = None
        if len(closes) >= 150:
            # 30-week MA (Weinstein's definition: ~150 trading days)
            ma150_now  = sum(closes[-150:]) / 150

            # Slope: compare current 150MA to its value ~8 weeks (40 bars) ago
            # We compute a "past" 150MA using closes[-190:-40] when available, else shorter window
            if len(closes) >= 190:
                ma150_past = sum(closes[-190:-40]) / 150
            else:
                # fallback: compare first half vs second half of available 150-bar window
                ma150_past = sum(closes[-150:-75]) / 75

            slope_pct = ((ma150_now - ma150_past) / ma150_past) * 100 if ma150_past else 0
            if slope_pct > 0.5:
                ma150_slope = "RISING"
            elif slope_pct < -0.5:
                ma150_slope = "FALLING"
            else:
                ma150_slope = "FLAT"

            price_vs_150 = "ABOVE" if closes[-1] > ma150_now else "BELOW"

            # Prior-trend direction: where was price vs 150MA ~30 bars (6 weeks) ago?
            # This distinguishes Stage 1 (came from below) vs Stage 3 (came from above)
            price_30d_ago    = closes[-30] if len(closes) >= 30 else closes[0]
            ma150_30d_approx = sum(closes[-180:-30]) / 150 if len(closes) >= 180 else ma150_now
            prior_above = price_30d_ago > ma150_30d_approx

            if price_vs_150 == "ABOVE" and ma150_slope == "RISING":
                stage = 2
                stage_detail = f"Stage 2 ✅ (Weinstein) — price above rising 30W MA ({ma150_now:.1f}), ideal for longs"
            elif price_vs_150 == "BELOW" and ma150_slope == "FLAT" and not prior_above:
                # Base forming after Stage 4 — classic Stage 1 basing
                stage = 1
                stage_detail = f"Stage 1 (Weinstein) — basing: price near flat 30W MA ({ma150_now:.1f}), 30W MA flattening after downtrend"
            elif price_vs_150 == "ABOVE" and ma150_slope in ("FLAT", "FALLING"):
                # Was above, MA now rolling over — topping
                stage = 3
                stage_detail = f"Stage 3 ⚠️ (Weinstein) — topping: price above 30W MA ({ma150_now:.1f}) but MA flattening/falling"
            elif price_vs_150 == "BELOW" and ma150_slope == "FLAT" and prior_above:
                # Just broke below flat MA — early Stage 3→4 transition
                stage = 3
                stage_detail = f"Stage 3→4 ⚠️ (Weinstein) — breaking down through flat 30W MA ({ma150_now:.1f})"
            else:
                # price below falling MA
                stage = 4
                stage_detail = f"Stage 4 ❌ (Weinstein) — price below falling 30W MA ({ma150_now:.1f}), avoid longs"

        elif len(closes) >= 20:
            # Fallback if < 150 bars: simpler check using screener sma_200
            sma_200 = s.get('sma_200')
            if sma_200:
                ma_now   = sum(closes[-10:]) / 10
                ma_prev  = sum(closes[-20:-10]) / 10
                ma_slope = "RISING" if ma_now > ma_prev * 1.001 else "FALLING" if ma_now < ma_prev * 0.999 else "FLAT"
                if closes[-1] > sma_200 and ma_slope == "RISING":
                    stage, stage_detail = 2, "Stage 2 (est.) — price above rising 200MA [< 150 bars in cache]"
                elif closes[-1] < sma_200 and ma_slope == "FALLING":
                    stage, stage_detail = 4, "Stage 4 (est.) — price below falling 200MA [< 150 bars in cache]"
                else:
                    stage, stage_detail = None, f"Stage unclear [< 150 bars in cache]"

        stock_ctx[sym] = {
            'trend_1w':       trend_1w,
            'trend_1m':       trend_1m,
            'vol_pattern':    vol_pattern,
            'atr':            atr,
            'pct_from_high':  pct_from_high,
            'rs_vs_bench_1w': rs_vs_bench_1w,
            'rs_vs_bench_1m': rs_vs_bench_1m,
            'stage':          stage,
            'stage_detail':   stage_detail,
            'latest_close':   round(closes[-1], 2) if closes else None,
            'latest_date':    dates[-1] if dates else None,
        }

    return stock_ctx, bench_ctx


# ── Feature 6: Market breadth ────────────────────────────────────────────────

def _market_breadth(top_stocks: list, screener_counts: dict) -> dict:
    total_unique     = len(top_stocks)
    high_conviction  = sum(1 for s in top_stocks if len(s['screeners']) >= 3)
    stage2_count     = 0  # filled after OHLCV enrichment — placeholder here
    active_screeners = sum(1 for v in screener_counts.values() if v > 0)
    total_signals    = sum(screener_counts.values())

    return {
        'total_unique':    total_unique,
        'high_conviction': high_conviction,  # in 3+ screeners
        'active_screeners':active_screeners,
        'total_signals':   total_signals,
        'screener_counts': screener_counts,
    }


# ── Pre-computed derived flags ────────────────────────────────────────────────

def _compute_screener_derived(s: dict) -> dict:
    price   = s.get('price')
    sma_200 = s.get('sma_200')
    rs_h    = s.get('rs_h')

    rs_rising = rs_trend_detail = None
    if rs_h and isinstance(rs_h, list) and len(rs_h) >= 3:
        old_val, new_val = rs_h[-3], rs_h[-1]
        rs_rising      = new_val > old_val
        rs_trend_detail= f"{old_val}→{rs_h[-2]}→{new_val}({'RISING' if rs_rising else 'FALLING'})"

    ema200_pct = None
    if price and sma_200 and sma_200 > 0:
        ema200_pct = round(((price - sma_200) / sma_200) * 100, 1)

    return {'rs_rising': rs_rising, 'rs_trend_detail': rs_trend_detail, 'ema200_pct': ema200_pct}


# ── Prompt builder ────────────────────────────────────────────────────────────

def _build_prompt(query: str, market: str, top_stocks: list,
                  screener_counts: dict, stock_ctx: dict, bench_ctx: dict) -> str:
    currency     = "₹" if market == "IND" else "$"
    market_label = "India (NSE/BSE)" if market == "IND" else "US (NYSE/NASDAQ)"
    bench_name   = bench_ctx.get('name', 'Benchmark')

    # ── Feature 6: Market breadth summary ───────────────────────────────────
    breadth      = _market_breadth(top_stocks, screener_counts)
    stage2_in_ctx= sum(1 for sym, ctx in stock_ctx.items() if ctx.get('stage') == 2)

    bench_line = ""
    if bench_ctx:
        b1w = f"{bench_ctx['trend_1w']:+.1f}%" if bench_ctx.get('trend_1w') is not None else "N/A"
        b1m = f"{bench_ctx['trend_1m']:+.1f}%" if bench_ctx.get('trend_1m') is not None else "N/A"
        bench_line = f"{bench_name}: 1W={b1w}, 1M={b1m}"

    breadth_summary = (
        f"MARKET BREADTH: {breadth['total_unique']} unique stocks across {breadth['active_screeners']} screeners | "
        f"{breadth['high_conviction']} high-conviction (3+ screeners) | "
        f"{stage2_in_ctx} confirmed Stage 2 | "
        f"{bench_line}"
    )

    # ── Per-stock lines ──────────────────────────────────────────────────────
    lines = []
    for s in top_stocks[:30]:
        sym      = s['symbol']
        price    = s['price']
        derived  = _compute_screener_derived(s)
        ctx      = stock_ctx.get(sym, {})

        price_str    = f"{currency}{price}" if price else "N/A"
        screener_str = "+".join(s['screeners'])
        parts = []

        # Screener-derived
        if derived['rs_trend_detail']:  parts.append(f"RS_trend={derived['rs_trend_detail']}")
        if derived['ema200_pct'] is not None: parts.append(f"vs200EMA={derived['ema200_pct']:+.1f}%")
        if s.get('sma_200'):            parts.append(f"200EMA={currency}{round(s['sma_200'], 1)}")
        if s.get('rs_percentile') is not None: parts.append(f"RS%={s['rs_percentile']}")
        if s.get('roc_3m'):             parts.append(f"ROC3m={s['roc_3m']}%")
        if s.get('pivot'):              parts.append(f"Pivot={currency}{s['pivot']}")
        if s.get('pullback_pct'):       parts.append(f"Pullback={s['pullback_pct']}%")
        if s.get('perf_3m'):            parts.append(f"Perf3m={s['perf_3m']}%")
        if s.get('sector'):             parts.append(f"Sector={s['sector']}")

        # OHLCV-derived (Feature 1, 2, 3)
        if ctx.get('trend_1w') is not None: parts.append(f"1W={ctx['trend_1w']:+.1f}%")
        if ctx.get('trend_1m') is not None: parts.append(f"1M={ctx['trend_1m']:+.1f}%")
        if ctx.get('vol_pattern'):          parts.append(f"Vol={ctx['vol_pattern']}")
        if ctx.get('atr'):                  parts.append(f"ATR={currency}{ctx['atr']}")
        if ctx.get('pct_from_high') is not None: parts.append(f"from52wH={ctx['pct_from_high']:+.1f}%")
        if ctx.get('rs_vs_bench_1w') is not None:
            parts.append(f"RSvs{bench_name}_1W={ctx['rs_vs_bench_1w']:+.1f}%")
        if ctx.get('rs_vs_bench_1m') is not None:
            parts.append(f"RSvs{bench_name}_1M={ctx['rs_vs_bench_1m']:+.1f}%")
        if ctx.get('stage_detail'):         parts.append(ctx['stage_detail'])
        if ctx.get('latest_date'):          parts.append(f"DataAsOf={ctx['latest_date']}")

        lines.append(
            f"{sym} @ {price_str} | [{screener_str}] | {' | '.join(parts)}"
        )

    stock_data = "\n".join(lines) if lines else "No scan data — run screeners first."

    return f"""Market: {market_label}
{breadth_summary}

FIELD GUIDE (pre-computed — do NOT recalculate):
  RS_trend        = historical RS%tile oldest→newest (RISING/FALLING labelled)
  vs200EMA        = % price is above(+) or below(-) 200-day EMA
  ATR             = 14-day Average True Range in {currency}
  RSvs{bench_name} = stock % change minus benchmark % change (positive = outperforming)
  Stage           = Weinstein Stage 1-4 based on 30-week (150-day) MA slope + prior trend direction (Stage 2 = best for longs; 200EMA metric is separate)
  Vol             = recent volume vs 10-day avg (CONTRACTING/EXPANDING/NORMAL)
  from52wH        = % below 52-week high (negative = how far from high)
  1W / 1M         = actual price % change over 1 week / 1 month

STOCKS:
{stock_data}

TRADE SETUP INSTRUCTIONS (use when user asks for entry/stop/target):
  Entry:    current price or near Pivot if within 2%
  Stop:     Entry − 1.5 × ATR  (below recent support)
  Target:   Entry + 3.0 × ATR  (3:1 risk-reward)
  Risk%:    (Entry − Stop) / Entry × 100

USER QUERY: {query}

RULES:
- Only suggest stocks from the list above. Never invent symbols.
- Use EXACT pre-computed values — never recalculate from raw numbers.
- If a required data field is missing for a stock, skip it rather than guessing.
- When answering setup questions, always show Entry / Stop / Target / R:R.
- State the actual metric values so the user can verify your answer.
- Use **bold** for key numbers."""


# ── OpenAI call with conversation memory (Feature 4) ─────────────────────────

def _get_api_key() -> str:
    return os.getenv('OPENAI_API_KEY', '').strip()


def _call_openai(system_msg: str, history: list, user_prompt: str) -> str:
    from openai import OpenAI
    client   = OpenAI(api_key=_get_api_key())
    messages = [{"role": "system", "content": system_msg}]
    messages.extend(history)   # previous turns
    messages.append({"role": "user", "content": user_prompt})

    response = client.chat.completions.create(
        model       = "gpt-4o-mini",
        messages    = messages,
        max_tokens  = 1000,
        temperature = 0.2,
    )
    return response.choices[0].message.content.strip()


SYSTEM_MSG = (
    "You are a professional financial analyst specialising in momentum and swing trading "
    "(VOLAR, Minervini, VCP, Stage 2, Qullamaggie, Rocket, TechFund strategies). "
    "You ONLY analyse stocks from the data provided in the user message. "
    "NEVER invent symbols, prices, or metrics not present in the data. "
    "All prices and computed fields are REAL and CURRENT — use them exactly. "
    "Be concise, specific, and actionable. Use **bold** for key numbers. "
    "Format trade setups as: Entry / Stop / Target / R:R."
)


# ── Route ─────────────────────────────────────────────────────────────────────

def _call_openai_vision(system_msg: str, history: list, text_prompt: str, image_b64: str, mime: str) -> str:
    """Call GPT-4o (vision-capable) with text + image. Falls back to gpt-4o if mini doesn't handle image."""
    from openai import OpenAI
    client = OpenAI(api_key=_get_api_key())
    messages = [{"role": "system", "content": system_msg}]
    messages.extend(history)
    messages.append({
        "role": "user",
        "content": [
            {"type": "text",      "text": text_prompt},
            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{image_b64}", "detail": "high"}},
        ]
    })
    response = client.chat.completions.create(
        model       = "gpt-4o",   # vision; better chart pattern recognition than mini
        messages    = messages,
        max_tokens  = 1200,
        temperature = 0.2,
    )
    return response.choices[0].message.content.strip()


@ai_analyst_bp.route("/ai-analyst", methods=["GET", "POST"])
@csrf.exempt
def ai_chat():
    if request.method == "POST":
        # Accept both JSON and multipart/form-data (image upload)
        if request.content_type and 'multipart/form-data' in request.content_type:
            user_query  = (request.form.get('message') or '').strip()
            market      = (request.form.get('market') or 'IND').upper().strip()
            raw_history = json.loads(request.form.get('history') or '[]')
            image_file  = request.files.get('image')
        else:
            payload     = request.get_json(force=True, silent=True) or {}
            user_query  = payload.get('message', '').strip()
            market      = payload.get('market', 'IND').upper().strip()
            raw_history = payload.get('history', [])
            image_file  = None

        if market not in ('IND', 'US'):
            market = 'IND'

        if not user_query and not image_file:
            return jsonify({"response": "Please enter a question."})
        if not _get_api_key():
            return jsonify({"response": "OPENAI_API_KEY not set. Add it to your .env file."})

        # Validate and trim conversation history
        history = [
            {"role": h["role"], "content": str(h["content"])[:3000]}
            for h in raw_history
            if isinstance(h, dict)
            and h.get("role") in ("user", "assistant")
            and h.get("content")
        ][-8:]

        # Load screener data
        top_stocks, screener_counts = _aggregate_screener_data(market)
        if not top_stocks:
            return jsonify({"response": f"No scan data for {market} market. Run the screeners first."})

        # Enrich with OHLCV
        try:
            stock_ctx, bench_ctx = _enrich_with_ohlcv(top_stocks, market)
        except Exception:
            stock_ctx, bench_ctx = {}, {}

        try:
            if image_file:
                import base64
                mime     = image_file.mimetype or 'image/png'
                img_b64  = base64.b64encode(image_file.read()).decode('utf-8')
                # Augment user query with chart-matching instruction
                query_with_ctx = (
                    f"{user_query or 'Analyse this chart image.'}\n\n"
                    "CHART IMAGE TASK:\n"
                    "1. Identify the chart formation, trend direction, RS behaviour, volume pattern, "
                    "   price tightness, base structure and any notable technical signals in the attached image.\n"
                    "2. From the STOCKS list provided in the data, find the stocks that most closely "
                    "   match the SAME pattern/behaviour across: chart formation, Weinstein stage, "
                    "   RS trajectory (RISING/FALLING), volume pattern (CONTRACTING/EXPANDING), "
                    "   proximity to 52w high, momentum (1W/1M performance).\n"
                    "3. Rank the top 5–8 matches with a brief reason for each."
                )
                prompt = _build_prompt(query_with_ctx, market, top_stocks,
                                       screener_counts, stock_ctx, bench_ctx)
                answer = _call_openai_vision(SYSTEM_MSG, history, prompt, img_b64, mime)
            else:
                prompt = _build_prompt(user_query, market, top_stocks,
                                       screener_counts, stock_ctx, bench_ctx)
                answer = _call_openai(SYSTEM_MSG, history, prompt)
            return jsonify({"response": answer})
        except Exception as e:
            return jsonify({"response": f"API error: {str(e)}"}), 500

    return render_template("ai_analyst_chat.html")
