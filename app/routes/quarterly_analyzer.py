import os
import io
import csv
import json
import time
import threading
import requests
import yfinance as yf
from datetime import datetime, timedelta
from flask import Blueprint, render_template, request, jsonify, Response
from flask_login import login_required, current_user
from dotenv import load_dotenv

load_dotenv(override=True)

quarterly_bp = Blueprint('quarterly_analyzer', __name__)

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
RESULTS_DIR   = os.path.join(os.getcwd(), "uploads", "quarterly_analyzer")
HISTORY_DIR   = os.path.join(RESULTS_DIR, "history")
os.makedirs(os.path.join(HISTORY_DIR, "india"), exist_ok=True)
os.makedirs(os.path.join(HISTORY_DIR, "us"),    exist_ok=True)
HISTORY_KEEP  = 5

# ── Shared progress state ─────────────────────────────────────────────────────
_progress_lock = threading.Lock()
_PROGRESS = {"active": False, "stage": "idle", "done": 0, "total": 0, "market": "", "skipped": 0, "count": 0, "error": ""}
_RESULTS  = {"india": [], "us": []}

def _set_progress(**kw):
    with _progress_lock:
        _PROGRESS.update(kw)

def _get_progress():
    with _progress_lock:
        return dict(_PROGRESS)

def _set_results(market, data):
    with _progress_lock:
        _RESULTS[market] = data

def _get_results(market):
    with _progress_lock:
        return list(_RESULTS.get(market, []))

def _save_results(market, data, filters=None):
    now     = datetime.now()
    ts      = now.isoformat()
    payload = {"saved_at": ts, "market": market, "count": len(data),
               "filters": filters or {}, "results": data}

    # Overwrite latest
    latest_path = os.path.join(RESULTS_DIR, f"results_{market}.json")
    with open(latest_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)

    # Write timestamped history file for THIS market only
    fname   = f"{now.strftime('%Y%m%d_%H%M%S')}.json"
    hpath   = os.path.join(HISTORY_DIR, market, fname)
    with open(hpath, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)

    # Prune: keep only last HISTORY_KEEP files for THIS market (never touch other market's folder)
    mdir = os.path.join(HISTORY_DIR, market)
    files = sorted(
        [f for f in os.listdir(mdir) if f.endswith(".json")],
        reverse=True
    )
    for old in files[HISTORY_KEEP:]:
        try:
            os.remove(os.path.join(mdir, old))
        except OSError:
            pass

def _load_saved_results(market):
    path = os.path.join(RESULTS_DIR, f"results_{market}.json")
    if not os.path.exists(path):
        return [], None
    try:
        with open(path, "r", encoding="utf-8") as f:
            d = json.load(f)
        return d.get("results", []), d.get("saved_at")
    except Exception:
        return [], None

# ── NSE fetcher ───────────────────────────────────────────────────────────────
NSE_HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Accept": "application/json",
    "Referer": "https://www.nseindia.com/companies-listing/corporate-filings-financial-results",
}

def fetch_nse_results(period="Quarterly", days_back=30, max_count=200):
    session = requests.Session()
    session.get("https://www.nseindia.com", headers=NSE_HEADERS, timeout=10)
    time.sleep(1)
    url = f"https://www.nseindia.com/api/corporates-financial-results?index=equities&period={period}"
    resp = session.get(url, headers=NSE_HEADERS, timeout=15)
    resp.raise_for_status()
    data = resp.json()
    cutoff = datetime.now() - timedelta(days=days_back)
    seen = set()
    symbols = []
    for row in data:
        sym = row.get("symbol", "")
        if not sym or sym in seen:
            continue
        try:
            filed = datetime.strptime(row["filingDate"][:10], "%d-%b-%Y")
        except Exception:
            try:
                filed = datetime.strptime(row["filingDate"][:10], "%Y-%m-%d")
            except Exception:
                filed = datetime.now()
        if filed < cutoff:
            continue
        # prefer consolidated
        if sym in seen and row.get("consolidated") != "Consolidated":
            continue
        seen.add(sym)
        symbols.append({
            "symbol": sym,
            "company": row.get("companyName", sym),
            "period": row.get("relatingTo", ""),
            "filed": row.get("filingDate", ""),
            "consolidated": row.get("consolidated", ""),
        })
    return symbols[:max_count]

# ── yfinance financials ───────────────────────────────────────────────────────

def get_financials(ticker_symbol, market="india"):
    ticker = (ticker_symbol + ".NS") if market == "india" else ticker_symbol
    try:
        t = yf.Ticker(ticker)
        info = t.info or {}

        def find_row(df, *keys):
            if df is None or df.empty:
                return None
            for k in keys:
                if k in df.index:
                    return df.loc[k].dropna()
            return None

        # Try quarterly_income_stmt first (more reliable), fall back to quarterly_financials
        qi = t.quarterly_income_stmt
        qf = t.quarterly_financials

        # yfinance uses varied key names across versions/markets — try all known variants
        REV_KEYS = ("Total Revenue", "TotalRevenue", "Revenue", "totalRevenue",
                    "Total Revenues", "Net Revenue", "Sales")
        NI_KEYS  = ("Net Income", "NetIncome", "Net Income Common Stockholders",
                    "netIncome", "Net Profit", "Profit After Tax",
                    "Net Income Including Noncontrolling Interests")

        rev_vals = None
        for df in (qi, qf):
            rev_vals = find_row(df, *REV_KEYS)
            if rev_vals is not None and len(rev_vals) >= 1:
                break

        ni_vals = None
        for df in (qi, qf):
            ni_vals = find_row(df, *NI_KEYS)
            if ni_vals is not None and len(ni_vals) >= 1:
                break

        if rev_vals is None or len(rev_vals) < 1:
            return None

        def fv(series, idx):
            return float(series.iloc[idx]) if series is not None and len(series) > idx else None

        rev_latest = fv(rev_vals, 0)
        rev_prev_q = fv(rev_vals, 1) if rev_vals is not None and len(rev_vals) > 1 else None
        rev_yoy_v  = fv(rev_vals, 4) if rev_vals is not None and len(rev_vals) > 4 else None
        ni_latest  = fv(ni_vals, 0)  if ni_vals  is not None and len(ni_vals)  > 0 else None
        ni_prev_q  = fv(ni_vals, 1)  if ni_vals  is not None and len(ni_vals)  > 1 else None
        ni_yoy_v   = fv(ni_vals, 4)  if ni_vals  is not None and len(ni_vals)  > 4 else None

        def pct_chg(new, old):
            if new is None or old is None or old == 0:
                return None
            return round((new - old) / abs(old) * 100, 1)

        rev_qoq = pct_chg(rev_latest, rev_prev_q)
        rev_yoy = pct_chg(rev_latest, rev_yoy_v)
        ni_qoq  = pct_chg(ni_latest, ni_prev_q)
        ni_yoy  = pct_chg(ni_latest, ni_yoy_v)

        margin      = round(ni_latest / rev_latest * 100, 1) if rev_latest and ni_latest else None
        margin_prev = round(ni_prev_q / rev_prev_q * 100, 1) if rev_prev_q and ni_prev_q else None
        margin_exp  = round(margin - margin_prev, 1) if margin is not None and margin_prev is not None else None

        # Consistency: quarters with YoY rev growth out of available YoY pairs (up to 4)
        consistency = 0
        consistency_total = 0
        rv_len = len(rev_vals) if rev_vals is not None else 0
        if rv_len >= 5:
            for i in range(min(4, rv_len - 4)):
                consistency_total += 1
                if float(rev_vals.iloc[i]) > float(rev_vals.iloc[i + 4]):
                    consistency += 1
        elif rv_len >= 2:
            # Fallback: QoQ consecutive growth
            consistency_total = min(rv_len - 1, 4)
            for i in range(consistency_total):
                if float(rev_vals.iloc[i]) > float(rev_vals.iloc[i + 1]):
                    consistency += 1

        # Profit streak (consecutive quarters of QoQ improvement)
        profit_streak = 0
        if ni_vals is not None and len(ni_vals) >= 2:
            for i in range(len(ni_vals) - 1):
                if float(ni_vals.iloc[i]) > float(ni_vals.iloc[i + 1]):
                    profit_streak += 1
                else:
                    break

        price  = info.get("currentPrice") or info.get("regularMarketPrice") or 0
        mcap   = info.get("marketCap") or 0
        sector = info.get("sector", "")
        pe     = info.get("trailingPE")
        avg_vol = (info.get("averageVolume") or info.get("averageDailyVolume10Day") or
                   info.get("averageVolume10days") or 0)

        return {
            "price": round(float(price), 2) if price else None,
            "mcap_cr": round(mcap / 1e7, 0) if mcap and market == "india" else round(mcap / 1e9, 1) if mcap else None,
            "sector": sector,
            "pe": round(float(pe), 1) if pe else None,
            "rev_latest": rev_latest,
            "rev_qoq": rev_qoq,
            "rev_yoy": rev_yoy,
            "ni_latest": ni_latest,
            "ni_qoq": ni_qoq,
            "ni_yoy": ni_yoy,
            "margin": margin,
            "margin_expansion": margin_exp,
            "consistency": consistency,
            "consistency_total": consistency_total,
            "profit_streak": profit_streak,
            "avg_volume":    int(avg_vol) if avg_vol else None,
        }
    except Exception:
        return None

# ── Scoring engine ────────────────────────────────────────────────────────────

def score_stock(fin):
    if not fin:
        return 0, "Unknown", {}
    s = 0
    breakdown = {}

    rev_yoy    = fin.get("rev_yoy") or 0
    rev_qoq    = fin.get("rev_qoq") or 0
    ni_yoy     = fin.get("ni_yoy") or 0
    ni_qoq     = fin.get("ni_qoq") or 0
    margin_exp = fin.get("margin_expansion") or 0
    consistency= fin.get("consistency") or 0
    streak     = fin.get("profit_streak") or 0

    if rev_yoy > 30:   s += 20; breakdown["rev_yoy"] = 20
    elif rev_yoy > 15: s += 14; breakdown["rev_yoy"] = 14
    elif rev_yoy > 5:  s += 8;  breakdown["rev_yoy"] = 8
    else:               breakdown["rev_yoy"] = 0

    if rev_qoq > 10:   s += 10; breakdown["rev_qoq"] = 10
    elif rev_qoq > 3:  s += 6;  breakdown["rev_qoq"] = 6
    else:               breakdown["rev_qoq"] = 0

    if ni_yoy > 50:    s += 20; breakdown["ni_yoy"] = 20
    elif ni_yoy > 20:  s += 14; breakdown["ni_yoy"] = 14
    elif ni_yoy > 5:   s += 8;  breakdown["ni_yoy"] = 8
    else:               breakdown["ni_yoy"] = 0

    if ni_qoq > 10:    s += 10; breakdown["ni_qoq"] = 10
    elif ni_qoq > 0:   s += 5;  breakdown["ni_qoq"] = 5
    else:               breakdown["ni_qoq"] = 0

    if margin_exp > 2:   s += 10; breakdown["margin"] = 10
    elif margin_exp > 0: s += 5;  breakdown["margin"] = 5
    else:                 breakdown["margin"] = 0

    s += consistency * 5; breakdown["consistency"] = consistency * 5

    if streak >= 3:    s += 10; breakdown["streak"] = 10
    elif streak >= 2:  s += 5;  breakdown["streak"] = 5
    else:               breakdown["streak"] = 0

    if s >= 70:    bucket = "Long Term"
    elif s >= 50:  bucket = "Medium Term"
    elif s >= 30:  bucket = "Short Term"
    else:          bucket = "Watch"

    if (rev_qoq or 0) > 15 or (ni_qoq or 0) > 25:
        if bucket == "Watch":
            bucket = "Short Term"

    return min(s, 100), bucket, breakdown

# ── OpenAI summary ────────────────────────────────────────────────────────────

def ai_summary(company, fin, bucket, market):
    if not OPENAI_API_KEY or not fin:
        return ""
    prompt = (
        f"Analyze {company} quarterly results briefly (2 sentences max).\n"
        f"Revenue YoY: {fin.get('rev_yoy')}%, QoQ: {fin.get('rev_qoq')}%\n"
        f"Net Profit YoY: {fin.get('ni_yoy')}%, QoQ: {fin.get('ni_qoq')}%\n"
        f"Net Margin: {fin.get('margin')}%, Margin change: {fin.get('margin_expansion')}%\n"
        f"Consistency ({fin.get('consistency_total', 4)}Q rev growth): {fin.get('consistency')}/{fin.get('consistency_total', 4)}, Profit streak: {fin.get('profit_streak')} qtrs\n"
        f"Categorized as: {bucket}\n"
        f"Give a concise investment thesis for {bucket} horizon. Be direct, no fluff."
    )
    try:
        resp = requests.post(
            "https://api.openai.com/v1/chat/completions",
            headers={"Authorization": f"Bearer {OPENAI_API_KEY}", "Content-Type": "application/json"},
            json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": prompt}], "max_tokens": 120},
            timeout=15
        )
        return resp.json()["choices"][0]["message"]["content"].strip()
    except Exception:
        return ""

# ── Background scan ───────────────────────────────────────────────────────────

def _nv(val, fallback):
    """Return val if not None, else fallback. Avoids `val or fallback` which treats 0 as None."""
    return val if val is not None else fallback


def _passes_filters(fin, filters):
    """Return (passes: bool, reason: str). fin is None-safe."""
    if fin is None:
        return False, "no data"

    try:
        checks = [
            (filters.get("exclude_loss") and fin.get("ni_latest") is not None and fin["ni_latest"] < 0,
             "loss-making"),
            (filters.get("min_rev_yoy") is not None and _nv(fin.get("rev_yoy"), -999) < filters["min_rev_yoy"],
             f"rev YoY {fin.get('rev_yoy')}% < {filters['min_rev_yoy']}%"),
            (filters.get("min_pat_yoy") is not None and _nv(fin.get("ni_yoy"), -999) < filters["min_pat_yoy"],
             f"PAT YoY {fin.get('ni_yoy')}% < {filters['min_pat_yoy']}%"),
            (filters.get("min_rev_qoq") is not None and _nv(fin.get("rev_qoq"), -999) < filters["min_rev_qoq"],
             f"rev QoQ {fin.get('rev_qoq')}% < {filters['min_rev_qoq']}%"),
            (filters.get("min_pat_qoq") is not None and _nv(fin.get("ni_qoq"), -999) < filters["min_pat_qoq"],
             f"PAT QoQ {fin.get('ni_qoq')}% < {filters['min_pat_qoq']}%"),
            (filters.get("min_margin") is not None and _nv(fin.get("margin"), -999) < filters["min_margin"],
             f"margin {fin.get('margin')}% < {filters['min_margin']}%"),
            (filters.get("min_consistency") is not None and _nv(fin.get("consistency"), 0) < filters["min_consistency"],
             f"consistency {fin.get('consistency')} < {filters['min_consistency']}"),
            (filters.get("min_streak") is not None and _nv(fin.get("profit_streak"), 0) < filters["min_streak"],
             f"streak {fin.get('profit_streak')} < {filters['min_streak']}"),
            (filters.get("min_price") is not None and _nv(fin.get("price"), 0) < filters["min_price"],
             f"price {fin.get('price')} < {filters['min_price']}"),
            (filters.get("min_mcap") is not None and _nv(fin.get("mcap_cr"), 0) < filters["min_mcap"],
             f"mcap {fin.get('mcap_cr')} < {filters['min_mcap']}"),
        ]
        for failed, reason in checks:
            if failed:
                return False, reason
        return True, ""
    except Exception as ex:
        return True, ""  # on unexpected error, don't block the stock


# ── Built-in liquidity gate (always on, not user-configurable) ────────────────
# India : price < ₹10  OR  avg daily volume < 50,000 shares
# US    : price < $10  OR  avg daily volume < 100,000 shares
_LIQ = {
    "india": {"min_price": 10,  "min_vol": 50_000},
    "us":    {"min_price": 10,  "min_vol": 100_000},
}

def _passes_liquidity(fin, market):
    """Return (passes: bool, reason: str). Hard-coded; not user-adjustable."""
    if fin is None:
        return False, "no data"
    cfg   = _LIQ.get(market, _LIQ["india"])
    price = fin.get("price") or 0
    vol   = fin.get("avg_volume") or 0
    if price and price < cfg["min_price"]:
        sym = "₹" if market == "india" else "$"
        return False, f"price {sym}{price} < {sym}{cfg['min_price']}"
    if vol and vol < cfg["min_vol"]:
        return False, f"avg vol {vol:,} < {cfg['min_vol']:,}"
    return True, ""


def _parse_filters(form):
    def _int(k):
        v = form.get(k, "").strip()
        return int(v) if v.lstrip("-").isdigit() else None
    def _float(k):
        v = form.get(k, "").strip()
        try: return float(v)
        except ValueError: return None
    return {
        "exclude_loss":    form.get("exclude_loss") == "1",
        "min_rev_yoy":     _float("min_rev_yoy"),
        "min_pat_yoy":     _float("min_pat_yoy"),
        "min_rev_qoq":     _float("min_rev_qoq"),
        "min_pat_qoq":     _float("min_pat_qoq"),
        "min_margin":      _float("min_margin"),
        "min_consistency": _int("min_consistency"),
        "min_streak":      _int("min_streak"),
        "min_price":       _float("min_price"),
        "min_mcap":        _float("min_mcap"),
        "min_score":       _int("min_score") if _int("min_score") is not None else 0,
    }


def _run_scan(symbols, market, use_ai, top_n, filters, filters_raw):
    _set_progress(active=True, stage="scanning", done=0, total=len(symbols),
                  market=market, skipped=0, liq_skipped=0, count=0, error="")
    results = []
    skipped = 0
    liq_skipped = 0
    try:
        min_score = filters.get("min_score") if filters.get("min_score") is not None else 0
        for i, item in enumerate(symbols):
            _set_progress(done=i, stage=f"Fetching {item['symbol']}…",
                          skipped=skipped, liq_skipped=liq_skipped)
            try:
                fin = get_financials(item["symbol"], market)
                if not fin:
                    skipped += 1
                    continue
                # Built-in liquidity gate (always applied)
                liq_ok, liq_reason = _passes_liquidity(fin, market)
                if not liq_ok:
                    liq_skipped += 1
                    continue
                score, bucket, breakdown = score_stock(fin)
                if score < min_score:
                    skipped += 1
                    continue
                passes, reason = _passes_filters(fin, filters)
                if not passes:
                    skipped += 1
                    continue
                results.append({
                    "symbol":    item["symbol"],
                    "company":   item["company"],
                    "filed":     item.get("filed", ""),
                    "period":    item.get("period", ""),
                    "sector":    fin.get("sector", ""),
                    "price":     fin.get("price"),
                    "mcap_cr":   fin.get("mcap_cr"),
                    "pe":        fin.get("pe"),
                    "rev_yoy":   fin.get("rev_yoy"),
                    "rev_qoq":   fin.get("rev_qoq"),
                    "ni_yoy":    fin.get("ni_yoy"),
                    "ni_qoq":    fin.get("ni_qoq"),
                    "margin":    fin.get("margin"),
                    "margin_expansion": fin.get("margin_expansion"),
                    "consistency":       fin.get("consistency"),
                    "consistency_total": fin.get("consistency_total", 4),
                    "profit_streak":     fin.get("profit_streak"),
                    "score":    score,
                    "bucket":   bucket,
                    "breakdown": breakdown,
                    "summary":  "",
                })
            except Exception:
                skipped += 1
                continue

        results.sort(key=lambda x: x["score"], reverse=True)
        if top_n:
            results = results[:top_n]

        # AI summaries only for kept stocks
        if use_ai:
            for j, r in enumerate(results):
                _set_progress(done=len(symbols), stage=f"AI insight {j+1}/{len(results)}: {r['symbol']}…", skipped=skipped)
                fin_mini = {k: r.get(k) for k in ("rev_yoy","rev_qoq","ni_yoy","ni_qoq","margin","margin_expansion","consistency","consistency_total","profit_streak")}
                r["summary"] = ai_summary(r["company"], fin_mini, r["bucket"], market)

        _set_results(market, results)
        try:
            _save_results(market, results, filters_raw)
        except Exception:
            pass  # don't fail the scan if file write fails
        _set_progress(active=False, stage="done", done=len(symbols), total=len(symbols),
                      count=len(results), skipped=skipped, liq_skipped=liq_skipped, error="")

    except Exception as ex:
        _set_progress(active=False, stage="error", done=0, total=len(symbols),
                      count=0, skipped=skipped, liq_skipped=liq_skipped, error=str(ex))

# ── CSV parser ────────────────────────────────────────────────────────────────

def parse_csv(file_bytes, market):
    text = file_bytes.decode("utf-8", errors="ignore")
    reader = csv.DictReader(io.StringIO(text))
    symbols = []
    for row in reader:
        sym = (row.get("Symbol") or row.get("symbol") or row.get("SYMBOL") or "").strip().upper()
        if not sym:
            continue
        symbols.append({
            "symbol":  sym,
            "company": row.get("Company") or row.get("company") or row.get("Name") or sym,
            "period":  row.get("Period") or row.get("period") or "",
            "filed":   row.get("Filed") or row.get("filed") or "",
        })
    return symbols

# ── US symbols list ───────────────────────────────────────────────────────────

US_SYMBOLS_500 = [
    # Technology
    "AAPL","MSFT","NVDA","GOOGL","GOOG","META","AVGO","TSLA","ORCL","CRM",
    "ADBE","CSCO","INTC","TXN","QCOM","AMAT","AMD","MU","LRCX","KLAC",
    "SNPS","CDNS","ANSS","PTC","FTNT","PANW","CRWD","ZS","OKTA","DDOG",
    "SNOW","PLTR","NOW","WDAY","VEEV","HUBS","TEAM","DOCU","ZM","SHOP",
    # Financials
    "JPM","BAC","WFC","GS","MS","C","BLK","SCHW","USB","PNC",
    "TFC","COF","AXP","V","MA","PYPL","SQ","ICE","CME","SPGI",
    "MCO","MSCI","FIS","FI","GPN","DFS","SYF","ALLY","KEY","RF",
    # Healthcare
    "UNH","JNJ","LLY","ABBV","MRK","TMO","ABT","DHR","BMY","AMGN",
    "GILD","ISRG","MDT","BDX","ZTS","CI","HUM","CVS","ELV","CNC",
    "VRTX","REGN","BIIB","MRNA","ILMN","IQV","A","MTD","WAT","PKI",
    # Consumer
    "AMZN","HD","MCD","SBUX","NKE","TGT","COST","WMT","LOW","TJX",
    "BKNG","MAR","HLT","DIS","NFLX","CMCSA","CHTR","EA","TTWO","ATVI",
    "PG","KO","PEP","PM","MO","KHC","GIS","K","CPB","SJM",
    # Industrials
    "HON","CAT","DE","UPS","FDX","GE","MMM","RTX","LMT","NOC",
    "GD","BA","EMR","ETN","ROK","PH","IR","XYL","CARR","OTIS",
    # Energy / Materials
    "XOM","CVX","COP","EOG","SLB","PSX","VLO","MPC","OXY","HAL",
    "LIN","APD","ECL","DD","PPG","SHW","NEM","FCX","ALB","MP",
    # Real Estate / Utilities
    "NEE","DUK","SO","AEP","EXC","SRE","D","PCG","XEL","WEC",
    "AMT","PLD","CCI","EQIX","SPG","PSA","AVB","EQR","VTR","DLR",
]

# ── Routes ────────────────────────────────────────────────────────────────────

def _render_quarterly(default_market="india"):
    india_saved, india_ts = _load_saved_results("india")
    us_saved, us_ts       = _load_saved_results("us")
    if india_saved and not _get_results("india"):
        _set_results("india", india_saved)
    if us_saved and not _get_results("us"):
        _set_results("us", us_saved)
    return render_template("quarterly_analyzer.html",
                           default_market=default_market,
                           india_saved_at=india_ts,
                           us_saved_at=us_ts)

@quarterly_bp.route("/quarterly-analyzer")
@quarterly_bp.route("/quarterly-analyzer/india")
@login_required
def quarterly_analyzer():
    return _render_quarterly("india")

@quarterly_bp.route("/quarterly-analyzer/us")
@login_required
def quarterly_analyzer_us():
    return _render_quarterly("us")

@quarterly_bp.route("/quarterly-analyzer/scan", methods=["POST"])
@login_required
def quarterly_scan():
    market    = request.form.get("market", "india").lower()
    source    = request.form.get("source", "auto")
    use_ai    = request.form.get("use_ai", "1") == "1"
    days_back = int(request.form.get("days_back", 30))
    top_n_raw = request.form.get("top_n", "")
    top_n     = int(top_n_raw) if top_n_raw.isdigit() else None
    filters   = _parse_filters(request.form)

    prog = _get_progress()
    if prog["active"]:
        return jsonify({"ok": False, "message": "Scan already running."})

    if source == "csv" and "csv_file" in request.files:
        f = request.files["csv_file"]
        symbols = parse_csv(f.read(), market)
        if not symbols:
            return jsonify({"ok": False, "message": "No symbols found in CSV."})
    elif market == "india":
        try:
            fetch_count = top_n if top_n else 200
            symbols = fetch_nse_results(days_back=days_back, max_count=max(fetch_count, 200))
        except Exception as e:
            return jsonify({"ok": False, "message": f"NSE fetch failed: {e}"})
    else:
        symbols = [{"symbol": s, "company": s, "period": "", "filed": ""} for s in US_SYMBOLS_500]

    if not symbols:
        return jsonify({"ok": False, "message": "No symbols to scan."})

    filters_raw = {k: request.form.get(k, "") for k in
                   ["exclude_loss","min_rev_yoy","min_pat_yoy","min_rev_qoq","min_pat_qoq",
                    "min_margin","min_consistency","min_streak","min_price","min_mcap","min_score"]}
    t = threading.Thread(target=_run_scan, args=(symbols, market, use_ai, top_n, filters, filters_raw), daemon=True)
    t.start()
    return jsonify({"ok": True, "total": len(symbols)})

@quarterly_bp.route("/quarterly-analyzer/progress")
@login_required
def quarterly_progress():
    return jsonify(_get_progress())

@quarterly_bp.route("/quarterly-analyzer/results")
@login_required
def quarterly_results():
    market = request.args.get("market", "india").lower()
    data = _get_results(market)
    if not data:
        data, _ = _load_saved_results(market)
    return jsonify(data)

@quarterly_bp.route("/quarterly-analyzer/export")
@login_required
def quarterly_export():
    market = request.args.get("market", "india").lower()
    bucket = request.args.get("bucket", "all")
    data, _ = _load_saved_results(market)
    if not data:
        data = _get_results(market)
    if bucket != "all":
        data = [r for r in data if r.get("bucket") == bucket]
    currency = "INR" if market == "india" else "USD"
    si = io.StringIO()
    writer = csv.writer(si)
    writer.writerow(["#", "Symbol", "Company", "Sector", "Score", "Horizon",
                     "Rev YoY%", "Rev QoQ%", "PAT YoY%", "PAT QoQ%",
                     f"Net Margin%", "Margin Δ%", "Consistency", "Profit Streak",
                     f"Price ({currency})", "P/E", "MCap", "Filed", "Period", "AI Insight"])
    for i, r in enumerate(data, 1):
        con = f"{r.get('consistency', 0)}/{r.get('consistency_total', 4)}"
        writer.writerow([
            i, r.get("symbol"), r.get("company"), r.get("sector"),
            r.get("score"), r.get("bucket"),
            r.get("rev_yoy"), r.get("rev_qoq"),
            r.get("ni_yoy"), r.get("ni_qoq"),
            r.get("margin"), r.get("margin_expansion"),
            con, r.get("profit_streak"),
            r.get("price"), r.get("pe"), r.get("mcap_cr"),
            r.get("filed"), r.get("period"),
            r.get("summary", "").replace("\n", " "),
        ])
    fname = f"quarterly_{market}_{datetime.now().strftime('%Y%m%d_%H%M')}.csv"
    return Response(
        si.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename={fname}"}
    )


@quarterly_bp.route("/quarterly-analyzer/history")
@login_required
def quarterly_history():
    market = request.args.get("market", "india").lower()
    mdir   = os.path.join(HISTORY_DIR, market)
    if not os.path.isdir(mdir):
        return jsonify([])
    files  = sorted(
        [f for f in os.listdir(mdir) if f.endswith(".json")],
        reverse=True
    )[:HISTORY_KEEP]
    history = []
    for fname in files:
        try:
            with open(os.path.join(mdir, fname), "r", encoding="utf-8") as f:
                d = json.load(f)
            filters = d.get("filters", {})
            filter_parts = []
            if filters.get("exclude_loss") == "1": filter_parts.append("No losses")
            if filters.get("min_rev_yoy"):  filter_parts.append(f"RevYoY≥{filters['min_rev_yoy']}%")
            if filters.get("min_pat_yoy"):  filter_parts.append(f"PATYoY≥{filters['min_pat_yoy']}%")
            if filters.get("min_rev_qoq"):  filter_parts.append(f"RevQoQ≥{filters['min_rev_qoq']}%")
            if filters.get("min_margin"):   filter_parts.append(f"Margin≥{filters['min_margin']}%")
            if filters.get("min_consistency"): filter_parts.append(f"Cons≥{filters['min_consistency']}/4")
            history.append({
                "file":       fname,
                "saved_at":   d.get("saved_at", ""),
                "count":      d.get("count", len(d.get("results", []))),
                "market":     d.get("market", market),
                "filter_summary": ", ".join(filter_parts) if filter_parts else "No filters",
            })
        except Exception:
            continue
    return jsonify(history)


@quarterly_bp.route("/quarterly-analyzer/restore")
@login_required
def quarterly_restore():
    market = request.args.get("market", "india").lower()
    fname  = request.args.get("file", "")
    if not fname or ".." in fname or "/" in fname or "\\" in fname:
        return jsonify({"ok": False, "message": "Invalid file."})
    path = os.path.join(HISTORY_DIR, market, fname)
    if not os.path.exists(path):
        return jsonify({"ok": False, "message": "File not found."})
    try:
        with open(path, "r", encoding="utf-8") as f:
            d = json.load(f)
        results = d.get("results", [])
        _set_results(market, results)
        return jsonify({"ok": True, "count": len(results), "saved_at": d.get("saved_at", "")})
    except Exception as e:
        return jsonify({"ok": False, "message": str(e)})
