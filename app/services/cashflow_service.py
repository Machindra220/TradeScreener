"""
cashflow_service.py - annual operating cash flow vs net profit (Yahoo Finance via yfinance).

A company whose profit is backed by cash (operating cash flow at or above net profit, year after
year) is usually reporting earnings of good quality; profit that keeps running ahead of cash is a
reason to look at receivables, inventory or accounting. This is a screen, not a verdict, and it is
not meaningful for banks and other financial companies (their operating cash flow includes loans
and deposits).
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time

log = logging.getLogger(__name__)

# Yahoo throttles heavy or repeated use, so this module is built to ask it as rarely as possible:
#  - annual figures change once a year, so results are kept on disk for 7 days (and in memory)
#  - if Yahoo fails or refuses, the last saved copy is served however old it is
#  - failures are remembered for a while so a bad symbol is not retried on every chart load
#  - a rate-limit answer pauses ALL Yahoo cash flow calls for 15 minutes
#  - calls are serialised and spaced at least 1.5 s apart; the same symbol is never fetched twice at once
_mem: dict[str, tuple[float, dict]] = {}
_fail: dict[str, tuple[float, str]] = {}
_TTL = 7 * 24 * 3600
_FAIL_TTL = 30 * 60
_COOLDOWN = 15 * 60
_MIN_GAP = 1.5
_cooldown_until = 0.0
_last_call = 0.0
_gate = threading.Lock()          # one Yahoo call at a time
_disk_lock = threading.Lock()
_inflight: dict[str, threading.Lock] = {}
_DISK = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "uploads", "cashflow", "cache.json")


def _disk_load() -> dict:
    try:
        with open(_DISK, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _disk_save(key: str, entry: dict) -> None:
    try:
        with _disk_lock:
            d = _disk_load()
            d[key] = entry
            os.makedirs(os.path.dirname(_DISK), exist_ok=True)
            tmp = _DISK + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(d, f)
            os.replace(tmp, _DISK)
    except Exception as e:
        log.info("[Cashflow] could not save cache: %s", e)


def _is_rate_limit(e: Exception) -> bool:
    m = (type(e).__name__ + " " + str(e)).lower()
    return "ratelimit" in m or "too many requests" in m or "429" in m


def get_cashflow(yf_symbol: str, market: str) -> dict:
    global _cooldown_until, _last_call
    key = f"{market}:{yf_symbol}"
    now = time.time()
    hit = _mem.get(key)
    if hit and now - hit[0] < _TTL:
        return hit[1]
    disk = _disk_load().get(key)
    if disk and now - disk.get("ts", 0) < _TTL:
        _mem[key] = (disk["ts"], disk["data"])
        return disk["data"]
    stale = disk["data"] if disk else (hit[1] if hit else None)

    f = _fail.get(key)
    if f and now - f[0] < _FAIL_TTL:
        if stale:
            return stale
        raise ValueError(f[1])
    if now < _cooldown_until:
        if stale:
            return stale
        raise ValueError("Yahoo Finance is busy; try again in a few minutes.")

    lock = _inflight.setdefault(key, threading.Lock())
    with lock:
        hit = _mem.get(key)                         # another request may have just filled it
        if hit and time.time() - hit[0] < _TTL:
            return hit[1]
        try:
            with _gate:
                gap = _MIN_GAP - (time.time() - _last_call)
                if gap > 0:
                    time.sleep(gap)
                try:
                    data = _fetch(yf_symbol, market)
                finally:
                    _last_call = time.time()
        except Exception as e:
            if _is_rate_limit(e):
                _cooldown_until = time.time() + _COOLDOWN
                log.warning("[Cashflow] Yahoo rate limit: pausing cash flow calls for 15 min")
                if stale:
                    return stale
                raise ValueError("Yahoo Finance is busy; try again in a few minutes.")
            _fail[key] = (time.time(), str(e)[:120])
            if stale:
                return stale
            raise
        ts = time.time()
        _mem[key] = (ts, data)
        _disk_save(key, {"ts": ts, "data": data})
        return data


def _pick(df, names):
    for n in names:
        if n in df.index:
            return df.loc[n]
    return None


def _fetch(yf_symbol: str, market: str) -> dict:
    import yfinance as yf
    t = yf.Ticker(yf_symbol)
    cf, fin = t.cashflow, t.financials
    if cf is None or cf.empty or fin is None or fin.empty:
        raise ValueError("No annual cash flow data for this symbol.")
    ocf_s = _pick(cf, ["Operating Cash Flow", "Cash Flow From Continuing Operating Activities"])
    ni_s = _pick(fin, ["Net Income Common Stockholders", "Net Income"])
    if ocf_s is None or ni_s is None:
        raise ValueError("Operating cash flow or net profit is not reported for this symbol.")

    if market == "IND":
        unit, div = "\u20b9 Cr", 1e7
    else:
        unit, div = "$ M", 1e6
    rows = []
    for col in sorted(cf.columns):
        if col not in fin.columns:
            continue
        o, n = ocf_s.get(col), ni_s.get(col)
        try:
            o, n = float(o), float(n)
        except (TypeError, ValueError):
            continue
        if o != o or n != n:                                  # NaN
            continue
        rows.append({"year": col.strftime("%b %Y"), "ocf": round(o / div, 1), "ni": round(n / div, 1),
                     "ratio": round(o / n, 2) if n > 0 else None})
    rows = rows[-5:]
    if not rows:
        raise ValueError("No matching years of cash flow and profit.")

    sector = None
    try:
        sector = (t.info or {}).get("sector")
    except Exception as e:
        if _is_rate_limit(e):
            raise                       # do not cache a result with a missing sector
        sector = None
    financial = sector == "Financial Services"
    verdict = ({"text": "Not meaningful for banks and financial companies (their operating cash flow includes loans and deposits)", "tone": "neutral"}
               if financial else _verdict(rows))
    out = {"symbol": yf_symbol, "unit": unit, "years": rows, "verdict": verdict,
           "financial": financial, "sector": sector}
    return out


def _verdict(rows: list[dict]) -> dict:
    n = len(rows)
    covered = sum(1 for r in rows if r["ni"] > 0 and r["ocf"] >= 0.9 * r["ni"])      # in line with, or above, profit
    profitable = sum(1 for r in rows if r["ni"] > 0)
    last = rows[-1]
    if profitable == 0:
        return {"text": "Loss-making in every year shown" + (": cash flow is positive" if last["ocf"] > 0 else ""), "tone": "neutral"}
    last2 = [r["ratio"] for r in rows[-2:] if r["ratio"] is not None]
    if profitable and covered == profitable and n >= 3:
        return {"text": f"Cash flow in line with or above profit in {covered} of {n} years: profits are backed by cash", "tone": "buy"}
    if len(last2) == 2 and all(x < 0.7 for x in last2):
        return {"text": "Cash flow below 70% of profit for 2 years running: check receivables and inventory", "tone": "sell"}
    ratio = f"{last['ratio']:.2f}\u00d7" if last["ratio"] is not None else "n/a"
    return {"text": f"Cash flow in line with or above profit in {covered} of {n} years (latest {ratio})", "tone": "neutral"}
