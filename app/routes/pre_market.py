"""
Pre-Market Checklist Blueprint
Routes:
  GET  /pre-market                – main page
  GET  /api/pre-market/data       – live market data (yfinance)
  POST /api/pre-market/save       – save today's checklist + note
  GET  /api/pre-market/today      – load today's saved state
  GET  /api/pre-market/history    – last 30 saved days
"""
import os
import json
from datetime import datetime, date
import yfinance as yf
import pandas as pd
from flask import Blueprint, render_template, jsonify, request
from app.extensions import csrf

pre_market_bp = Blueprint("pre_market", __name__)

_ROOT  = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_STORE = os.path.join(_ROOT, "uploads", "pre_market")
os.makedirs(_STORE, exist_ok=True)

_SYMBOLS = {
    "nifty50":   {"sym": "^NSEI",     "label": "Nifty 50",   "market": "IND", "vix": False},
    "banknifty": {"sym": "^NSEBANK",  "label": "Bank Nifty", "market": "IND", "vix": False},
    "sp500":     {"sym": "^GSPC",     "label": "S&P 500",    "market": "US",  "vix": False},
    "nasdaq":    {"sym": "^IXIC",     "label": "Nasdaq",     "market": "US",  "vix": False},
    "india_vix": {"sym": "^INDIAVIX", "label": "India VIX",  "market": "IND", "vix": True},
    "us_vix":    {"sym": "^VIX",      "label": "CBOE VIX",   "market": "US",  "vix": True},
}

_IND_SECTORS = [
    {"key": "it",       "sym": "^CNXIT",        "label": "IT"},
    {"key": "bank",     "sym": "^NSEBANK",       "label": "Bank"},
    {"key": "auto",     "sym": "^CNXAUTO",       "label": "Auto"},
    {"key": "pharma",   "sym": "^CNXPHARMA",     "label": "Pharma"},
    {"key": "fmcg",     "sym": "^CNXFMCG",       "label": "FMCG"},
    {"key": "metal",    "sym": "^CNXMETAL",       "label": "Metal"},
    {"key": "realty",   "sym": "^CNXREALTY",      "label": "Realty"},
    {"key": "energy",   "sym": "^CNXENERGY",      "label": "Energy"},
    {"key": "infra",    "sym": "^CNXINFRA",       "label": "Infra"},
    {"key": "psubank",  "sym": "^CNXPSUBANK",     "label": "PSU Bank"},
    {"key": "finserv",  "sym": "^CNXFINANCE",     "label": "Fin Services"},
    {"key": "media",    "sym": "^CNXMEDIA",       "label": "Media"},
]

_US_SECTORS = [
    {"key": "xlk",  "sym": "XLK",  "label": "Technology"},
    {"key": "xlf",  "sym": "XLF",  "label": "Financials"},
    {"key": "xlv",  "sym": "XLV",  "label": "Healthcare"},
    {"key": "xle",  "sym": "XLE",  "label": "Energy"},
    {"key": "xli",  "sym": "XLI",  "label": "Industrials"},
    {"key": "xlc",  "sym": "XLC",  "label": "Comm Services"},
    {"key": "xly",  "sym": "XLY",  "label": "Consumer Disc"},
    {"key": "xlp",  "sym": "XLP",  "label": "Consumer Staples"},
    {"key": "xlb",  "sym": "XLB",  "label": "Materials"},
    {"key": "xlre", "sym": "XLRE", "label": "Real Estate"},
    {"key": "xlu",  "sym": "XLU",  "label": "Utilities"},
]


def _score_sector(col: pd.Series) -> dict:
    """Score a sector 0-5 based on trend strength."""
    price  = float(col.iloc[-1])
    prev   = float(col.iloc[-2]) if len(col) >= 2 else price
    ma20   = float(col.tail(20).mean()) if len(col) >= 20 else None
    ma50   = float(col.tail(50).mean()) if len(col) >= 50 else None
    high52 = float(col.tail(252).max()) if len(col) >= 20 else None
    roc21  = round((price / float(col.iloc[-22]) - 1) * 100, 2) if len(col) >= 22 else None
    pct_chg = round((price - prev) / prev * 100, 2) if prev else 0

    score = 0
    if ma20  and price > ma20:  score += 1
    if ma50  and price > ma50:  score += 1
    if roc21 and roc21 > 0:     score += 1
    if roc21 and roc21 > 5:     score += 1  # extra point for strong momentum
    if high52 and price >= high52 * 0.95: score += 1  # within 5% of 52w high

    return {
        "price":    round(price, 2),
        "pct_chg":  pct_chg,
        "ma20":     round(ma20, 2)  if ma20  else None,
        "ma50":     round(ma50, 2)  if ma50  else None,
        "roc21":    roc21,
        "high52":   round(high52, 2) if high52 else None,
        "above_20ma": price > ma20  if ma20  else None,
        "above_50ma": price > ma50  if ma50  else None,
        "pct_from_52h": round((price - high52) / high52 * 100, 2) if high52 else None,
        "score":    score,
    }


def _fetch_sectors():
    """Fetch and score India + US sectors. Returns {ind: [...], us: [...]}."""
    all_sectors = _IND_SECTORS + _US_SECTORS
    syms = [s["sym"] for s in all_sectors]
    try:
        raw = yf.download(syms, period="1y", interval="1d",
                          auto_adjust=True, progress=False, threads=True)
        closes = raw["Close"] if isinstance(raw.columns, pd.MultiIndex) else raw
        closes = closes.dropna(how="all")
    except Exception as e:
        return {"error": str(e), "ind": [], "us": []}

    def _build(sector_list):
        out = []
        for s in sector_list:
            sym = s["sym"]
            if sym not in closes.columns:
                out.append({**s, "score": -1, "error": "no data"})
                continue
            col = closes[sym].dropna()
            if len(col) < 2:
                out.append({**s, "score": -1, "error": "insufficient data"})
                continue
            stats = _score_sector(col)
            out.append({**s, **stats})
        out.sort(key=lambda x: x.get("score", -1), reverse=True)
        return out

    return {
        "ind": _build(_IND_SECTORS),
        "us":  _build(_US_SECTORS),
    }


def _fetch_market_data():
    syms = [v["sym"] for v in _SYMBOLS.values()]
    try:
        raw  = yf.download(syms, period="1y", interval="1d",
                           auto_adjust=True, progress=False, threads=True)
        closes = raw["Close"] if isinstance(raw.columns, pd.MultiIndex) else raw
        closes = closes.dropna(how="all")
    except Exception as e:
        return {"error": str(e)}

    result = {}
    for key, info in _SYMBOLS.items():
        sym = info["sym"]
        if sym not in closes.columns:
            result[key] = None
            continue
        col = closes[sym].dropna()
        if len(col) < 2:
            result[key] = None
            continue

        price   = round(float(col.iloc[-1]), 2)
        prev    = round(float(col.iloc[-2]), 2)
        pct_chg = round((price - prev) / prev * 100, 2) if prev else 0
        ma20    = round(float(col.tail(20).mean()), 2)  if len(col) >= 20  else None
        ma50    = round(float(col.tail(50).mean()), 2)  if len(col) >= 50  else None
        high52  = round(float(col.tail(252).max()), 2)  if len(col) >= 20  else None

        result[key] = {
            "label":        info["label"],
            "market":       info["market"],
            "is_vix":       info["vix"],
            "price":        price,
            "pct_chg":      pct_chg,
            "ma20":         ma20,
            "ma50":         ma50,
            "high52":       high52,
            "vs_20ma":      round((price - ma20) / ma20 * 100, 2) if ma20 else None,
            "vs_50ma":      round((price - ma50) / ma50 * 100, 2) if ma50 else None,
            "pct_from_52h": round((price - high52) / high52 * 100, 2) if high52 else None,
            "above_20ma":   (price > ma20) if ma20 else None,
            "above_50ma":   (price > ma50) if ma50 else None,
        }
    return result


def _today_path():
    return os.path.join(_STORE, f"{date.today().isoformat()}.json")


# ── Routes ────────────────────────────────────────────────────────────────────

@pre_market_bp.route("/pre-market")
def pre_market_view():
    return render_template("pre_market.html")


@pre_market_bp.route("/api/pre-market/data")
def pre_market_data():
    return jsonify(_fetch_market_data())


@pre_market_bp.route("/api/pre-market/sectors")
def pre_market_sectors():
    return jsonify(_fetch_sectors())


@pre_market_bp.route("/api/pre-market/save", methods=["POST"])
@csrf.exempt
def pre_market_save():
    body = request.get_json(force=True, silent=True) or {}
    body["saved_at"] = datetime.now().isoformat()
    body["date"]     = date.today().isoformat()
    with open(_today_path(), "w", encoding="utf-8") as f:
        json.dump(body, f)
    return jsonify({"ok": True})


@pre_market_bp.route("/api/pre-market/today")
def pre_market_today():
    fp = _today_path()
    if os.path.exists(fp):
        with open(fp, encoding="utf-8") as f:
            return jsonify(json.load(f))
    return jsonify({})


@pre_market_bp.route("/api/pre-market/history")
def pre_market_history():
    files = sorted(
        [fn for fn in os.listdir(_STORE) if fn.endswith(".json")],
        reverse=True
    )[:30]
    out = []
    for fn in files:
        try:
            with open(os.path.join(_STORE, fn), encoding="utf-8") as f:
                d = json.load(f)
            out.append({
                "date":   d.get("date", fn[:-5]),
                "bias":   d.get("bias", ""),
                "note":   d.get("note", ""),
                "checks": d.get("checks", {}),
                "events": d.get("events", []),
            })
        except Exception:
            pass
    return jsonify(out)
