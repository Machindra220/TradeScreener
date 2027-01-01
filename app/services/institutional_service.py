"""
institutional_service.py - FII / DII holding trend and bulk / block deals for NSE stocks.

Sources (all public NSE data):
  * Shareholding pattern: the quarterly XBRL filing of each company (FII, DII, mutual funds,
    insurance, promoter, public). Past quarters never change, so each filing is parsed once
    and kept on disk.
  * Bulk / block deals: NSE's historical deals API when it answers (it is sometimes down),
    plus the daily bulk.csv / block.csv files. Those daily files are saved by this service every
    time it runs, so a history builds up over time even when the historical API is unavailable.

Nothing here is real-time. Holdings are quarterly and arrive 3 to 4 weeks after quarter end; the
deals files are end-of-day. It shows institutions' footprints, not intraday FII / DII flow.
"""
from __future__ import annotations

import csv
import io
import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timedelta

import requests

log = logging.getLogger(__name__)

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_DIR = os.path.join(_ROOT, "uploads", "institutional")
_FILINGS = os.path.join(_DIR, "filings_parsed.json")      # recordId -> parsed holding figures (permanent)
_DEALS = os.path.join(_DIR, "deals_archive.json")          # "YYYY-MM-DD" -> [deal rows]
_lock = threading.Lock()

_HDR = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.nseindia.com/",
}
_FIELDS = {                      # output key -> XBRL context name
    "fii": "InstitutionsForeign",
    "dii": "InstitutionsDomestic",
    "mf": "MutualFundsOrUTI",
    "insurance": "InsuranceCompanies",
    "promoter": "ShareholdingOfPromoterAndPromoterGroup",
    "public": "PublicShareholding",
}
_summary_cache: dict[str, tuple[float, dict]] = {}
_SUMMARY_TTL = 6 * 3600
_last_deals_ingest = 0.0


def _session():
    s = requests.Session()
    s.headers.update(_HDR)
    s.get("https://www.nseindia.com", timeout=8)            # cookies
    return s


def _load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _save(path, obj):
    os.makedirs(_DIR, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f)
    os.replace(tmp, path)


def _clean_symbol(sym: str) -> str:
    return re.sub(r"\.(NS|BO)$", "", (sym or "").strip().upper())


# ── shareholding pattern ──────────────────────────────────────────────────────

def _parse_filing(xml: str) -> dict:
    def raw(ctx):
        m = re.search(r'<in-bse-shp:ShareholdingAsAPercentageOfTotalNumberOfShares[^>]*contextRef="'
                      + re.escape(ctx) + r'_ContextI"[^>]*>([^<]*)<', xml)
        try:
            return float(m.group(1)) if m else None
        except ValueError:
            return None
    # newer filings give fractions (1 = 100%), older ones give percentages (100 = 100%):
    # the whole-company total tells which
    total = raw("ShareholdingPattern")
    scale = 1.0 if total and total > 1.5 else 100.0
    out = {}
    for key, ctx in _FIELDS.items():
        v = raw(ctx)
        if v is not None:
            out[key] = round(v * scale, 2)
    return out


def _d(s):
    try:
        return datetime.strptime(s, "%d-%b-%Y")
    except Exception:
        return None


def get_shareholding(symbol: str, quarters: int = 6) -> dict:
    sym = _clean_symbol(symbol)
    now = time.time()
    hit = _summary_cache.get(sym)
    if hit and now - hit[0] < _SUMMARY_TTL:
        return hit[1]

    s = _session()
    r = s.get("https://www.nseindia.com/api/corporate-share-holdings-master?index=equities&symbol=" + sym, timeout=12)
    r.raise_for_status()
    recs = r.json()
    if not isinstance(recs, list) or not recs:
        raise ValueError("No shareholding filings found for " + sym)

    by_quarter = {}                                          # quarter end -> newest filing
    for rec in recs:
        qd = _d((rec.get("date") or "").title())
        if not qd or not rec.get("xbrl"):
            continue
        bd = _d((rec.get("broadcastDate") or "")[:11].title()) or qd
        cur = by_quarter.get(qd)
        if cur is None or bd >= cur[0]:
            by_quarter[qd] = (bd, rec)
    picked = sorted(by_quarter.items(), reverse=True)[:quarters]

    with _lock:
        parsed = _load(_FILINGS, {})
    changed = False
    rows = []
    for qd, (_bd, rec) in picked:
        rid = str(rec.get("recordId"))
        vals = parsed.get(rid)
        if not vals:
            try:
                x = s.get(rec["xbrl"], timeout=20)
                x.raise_for_status()
                vals = _parse_filing(x.text)
                if vals:
                    parsed[rid] = vals
                    changed = True
            except Exception as e:
                log.warning("[Institutional] %s %s filing failed: %s", sym, qd.date(), e)
                vals = {}
        rows.append({"quarter": qd.strftime("%b %Y"), "date": qd.strftime("%Y-%m-%d"), **vals})
    if changed:
        with _lock:
            _save(_FILINGS, {**_load(_FILINGS, {}), **parsed})

    rows.sort(key=lambda x: x["date"])                       # oldest -> newest
    for i, row in enumerate(rows):
        prev = rows[i - 1] if i else None
        for k in ("fii", "dii", "mf"):
            row["d_" + k] = round(row[k] - prev[k], 2) if prev and k in row and k in prev else None

    result = {"symbol": sym, "quarters": rows, "verdict": _verdict(rows)}
    _summary_cache[sym] = (now, result)
    return result


def _verdict(rows: list[dict]) -> dict:
    """Plain read of the last two quarter-on-quarter changes in FII and DII holding."""
    if len(rows) < 2:
        return {"text": "Not enough filings to compare.", "tone": "neutral"}
    last = rows[-1]
    parts, buying = [], 0
    for k, label in (("fii", "FII"), ("dii", "DII")):
        d1 = last.get("d_" + k)
        d2 = rows[-2].get("d_" + k) if len(rows) >= 3 else None
        if d1 is None:
            continue
        tag = "adding" if d1 > 0.1 else "cutting" if d1 < -0.1 else "steady"
        buying += 1 if d1 > 0.1 else -1 if d1 < -0.1 else 0
        two = ""
        if d2 is not None and ((d1 > 0.1 and d2 > 0.1) or (d1 < -0.1 and d2 < -0.1)):
            two = ", 2nd quarter in a row"
        parts.append(f"{label} {tag} ({d1:+.2f} pts last quarter{two})")
    tone = "buy" if buying > 0 else "sell" if buying < 0 else "neutral"
    return {"text": "; ".join(parts) or "No change data.", "tone": tone}


# ── bulk / block deals ────────────────────────────────────────────────────────

def _ingest_daily_files(s):
    """Save today's bulk.csv and block.csv into the local archive (at most once an hour)."""
    global _last_deals_ingest
    if time.time() - _last_deals_ingest < 3600:
        return
    _last_deals_ingest = time.time()
    with _lock:
        arch = _load(_DEALS, {})
    added = 0
    for kind, url in (("BULK", "https://nsearchives.nseindia.com/content/equities/bulk.csv"),
                      ("BLOCK", "https://nsearchives.nseindia.com/content/equities/block.csv")):
        try:
            r = s.get(url, timeout=10)
            if r.status_code != 200:
                continue
            for row in csv.DictReader(io.StringIO(r.text.lstrip("\ufeff"))):
                row = {(k or "").strip(): (v or "").strip() for k, v in row.items()}
                dt = _d((row.get("Date") or "").title())
                if not dt or not row.get("Symbol"):
                    continue
                key = dt.strftime("%Y-%m-%d")
                deal = {"kind": kind, "symbol": row["Symbol"].upper(), "client": row.get("Client Name", ""),
                        "side": (row.get("Buy/Sell") or "").upper(), "qty": _num(row.get("Quantity Traded")),
                        "price": _num(row.get("Trade Price / Wght. Avg. Price"))}
                day = arch.setdefault(key, [])
                if deal not in day:
                    day.append(deal)
                    added += 1
        except Exception as e:
            log.warning("[Institutional] %s deals file failed: %s", kind, e)
    if added:
        cutoff = (datetime.now() - timedelta(days=400)).strftime("%Y-%m-%d")
        arch = {k: v for k, v in arch.items() if k >= cutoff}
        with _lock:
            _save(_DEALS, {**_load(_DEALS, {}), **arch})


def _num(v):
    try:
        return float(str(v).replace(",", ""))
    except Exception:
        return None


def _historical_deals(s, sym: str, days: int = 180) -> list[dict]:
    """NSE's historical bulk / block deals API. It returns 503 at times; any failure just returns []."""
    to = datetime.now()
    frm = to - timedelta(days=days)
    out = []
    for kind, path in (("BULK", "bulk-deals"), ("BLOCK", "block-deals")):
        try:
            r = s.get(f"https://www.nseindia.com/api/historical/{path}?symbol={sym}"
                      f"&from={frm.strftime('%d-%m-%Y')}&to={to.strftime('%d-%m-%Y')}", timeout=10)
            if r.status_code != 200:
                continue
            for d in (r.json().get("data") or []):
                dt = _d((d.get("BD_DT_DATE") or d.get("date") or "").title())
                if not dt:
                    continue
                out.append({"date": dt.strftime("%Y-%m-%d"), "kind": kind, "symbol": sym,
                            "client": d.get("BD_CLIENT_NAME") or d.get("clientName") or "",
                            "side": (d.get("BD_BUY_SELL") or d.get("buySell") or "").upper(),
                            "qty": _num(d.get("BD_QTY_TRD") or d.get("qty")),
                            "price": _num(d.get("BD_TP_WATP") or d.get("watp"))})
        except Exception as e:
            log.info("[Institutional] historical %s unavailable: %s", path, e)
    return out


def get_deals(symbol: str, limit: int = 12) -> dict:
    sym = _clean_symbol(symbol)
    deals = []
    s = None
    try:
        s = _session()
        _ingest_daily_files(s)
        deals = _historical_deals(s, sym)
    except Exception as e:                    # NSE unreachable: still show what the local archive has
        log.info("[Institutional] live deals unavailable, using local archive: %s", e)
    with _lock:
        arch = _load(_DEALS, {})
    for day, rows in arch.items():
        for d in rows:
            if d["symbol"] == sym:
                deals.append({"date": day, **d})
    seen, uniq = set(), []
    for d in sorted(deals, key=lambda x: x["date"], reverse=True):
        key = (d["date"], d["kind"], d["client"], d["side"], d["qty"], d["price"])
        if key in seen:
            continue
        seen.add(key)
        d["value_cr"] = round(d["qty"] * d["price"] / 1e7, 2) if d.get("qty") and d.get("price") else None
        uniq.append(d)
    days_archived = len(arch)
    first = min(arch) if arch else None
    return {"symbol": sym, "deals": uniq[:limit], "total": len(uniq),
            "archive_days": days_archived, "archive_since": first}
