"""
price_guard.py - a rate-limit-safe front door for the chart pages' Yahoo Finance price downloads.

Use `download(...)` and `history(...)` exactly like `yf.download(...)` / `yf.Ticker(sym).history(...)`.
  - identical requests inside a short window share one result (daily data 10 min, intraday 3 min)
  - every successful result is also saved to disk; if Yahoo errors, returns nothing or refuses, the
    last saved copy (up to 7 days old) is served instead of an error
  - a rate-limit answer pauses all chart downloads for 5 minutes (saved copies keep working)
  - calls run one at a time, at least 0.4 s apart, and the same request is never made twice at once
"""
from __future__ import annotations

import hashlib
import logging
import os
import pickle
import threading
import time

log = logging.getLogger(__name__)

_FRESH_DAILY, _FRESH_INTRADAY, _STALE_MAX, _COOLDOWN, _MIN_GAP = 600, 180, 7 * 86400, 300, 0.4
_mem: dict[str, tuple[float, object]] = {}
_cooldown_until = 0.0
_last_call = 0.0
_gate = threading.Lock()
_inflight: dict[str, threading.Lock] = {}
_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "uploads", "price_guard")
_last_clean = 0.0


class RateLimited(RuntimeError):
    pass


def _key(kind: str, args, kwargs) -> str:
    kw = {k: v for k, v in kwargs.items() if k not in ("progress", "threads")}
    return hashlib.sha1(repr((kind, args, sorted(kw.items()))).encode()).hexdigest()[:24]


def _fresh_for(kwargs) -> int:
    iv = str(kwargs.get("interval", "1d"))
    return _FRESH_DAILY if iv in ("1d", "5d", "1wk", "1mo", "3mo") else _FRESH_INTRADAY


def _disk_get(k):
    try:
        p = os.path.join(_DIR, k + ".pkl")
        with open(p, "rb") as f:
            return pickle.load(f)                     # (ts, DataFrame) written only by this module
    except Exception:
        return None


def _disk_put(k, ts, df):
    global _last_clean
    try:
        os.makedirs(_DIR, exist_ok=True)
        tmp = os.path.join(_DIR, k + ".tmp")
        with open(tmp, "wb") as f:
            pickle.dump((ts, df), f)
        os.replace(tmp, os.path.join(_DIR, k + ".pkl"))
        if ts - _last_clean > 6 * 3600:               # drop copies too old to ever be served
            _last_clean = ts
            for fn in os.listdir(_DIR):
                fp = os.path.join(_DIR, fn)
                if os.path.getmtime(fp) < ts - _STALE_MAX:
                    os.remove(fp)
    except Exception as e:
        log.info("[PriceGuard] could not save copy: %s", e)


def _is_rate_limit(e) -> bool:
    m = (type(e).__name__ + " " + str(e)).lower()
    return "ratelimit" in m or "too many requests" in m or "429" in m


def _guarded(kind, call, args, kwargs):
    global _cooldown_until, _last_call
    k = _key(kind, args, kwargs)
    now = time.time()
    hit = _mem.get(k)
    if hit and now - hit[0] < _fresh_for(kwargs):
        return hit[1].copy()
    saved = hit or _disk_get(k)
    stale = saved[1] if saved and now - saved[0] < _STALE_MAX else None
    if saved and now - saved[0] < _fresh_for(kwargs):
        _mem[k] = saved
        return saved[1].copy()
    if now < _cooldown_until:
        if stale is not None:
            return stale.copy()
        raise RateLimited("Yahoo Finance is limiting requests right now. Try again in a few minutes.")
    with _inflight.setdefault(k, threading.Lock()):
        hit = _mem.get(k)
        if hit and time.time() - hit[0] < _fresh_for(kwargs):        # filled by a parallel request
            return hit[1].copy()
        try:
            with _gate:
                gap = _MIN_GAP - (time.time() - _last_call)
                if gap > 0:
                    time.sleep(gap)
                try:
                    df = call()
                finally:
                    _last_call = time.time()
        except Exception as e:
            if _is_rate_limit(e):
                _cooldown_until = time.time() + _COOLDOWN
                log.warning("[PriceGuard] Yahoo rate limit: pausing chart downloads for 5 min")
                if stale is not None:
                    return stale.copy()
                raise RateLimited("Yahoo Finance is limiting requests right now. Try again in a few minutes.")
            if stale is not None:
                log.info("[PriceGuard] download failed (%s); serving saved copy", e)
                return stale.copy()
            raise
        if df is None or getattr(df, "empty", True):
            return stale.copy() if stale is not None else df     # nothing new: keep showing what we had
        ts = time.time()
        _mem[k] = (ts, df)
        _disk_put(k, ts, df)
        return df.copy()


def download(*args, **kwargs):
    import yfinance as yf
    return _guarded("dl", lambda: yf.download(*args, **kwargs), args, kwargs)


def history(symbol: str, **kwargs):
    import yfinance as yf
    return _guarded("hist", lambda: yf.Ticker(symbol).history(**kwargs), (symbol,), kwargs)


# ── Cache-first daily prices ─────────────────────────────────────────────────
def _days_for(kwargs):
    """Calendar days covered by a yf.download-style period/start argument (None = everything)."""
    import re
    from datetime import datetime
    if kwargs.get("start"):
        try:
            return max(30, (datetime.now() - datetime.strptime(str(kwargs["start"])[:10], "%Y-%m-%d")).days + 5)
        except ValueError:
            return None
    m = re.fullmatch(r"(\d+)(d|mo|y)", str(kwargs.get("period", "")).strip().lower())
    if not m:
        return None
    n, u = int(m.group(1)), m.group(2)
    return n * {"d": 1, "mo": 31, "y": 366}[u] + 5


def _market_of(symbols) -> str:
    return "IND" if any(str(s).endswith(".NS") or str(s) in ("^CRSLDX", "^NSEI") for s in symbols) else "US"


def daily(symbols, **kwargs):
    """
    Daily OHLCV for a stock and its benchmark, read from the app's shared price database
    (data/market_cache) instead of Yahoo. The database tops itself up with one small request when a
    symbol is a day behind, and only that symbol. Returns the same (Price, Ticker) column layout as
    yf.download, so callers need no other change. A symbol the database does not hold yet is fetched once
    and stored. Only if the database itself fails does it fall back to the guarded Yahoo download.
    """
    import pandas as pd
    symbols = list(symbols)
    try:
        from app.services import market_data_cache as M
        market = _market_of(symbols)
        cache = M.us_cache if market == "US" else M.ind_cache
        days = _days_for(kwargs)
        rows = int(days * 5 / 7) + 15 if days else None
        data, _ = cache.get_price_history_bulk(symbols, interval="1d", lookback_days=rows)
        frames = {}
        for s in symbols:
            df = (data or {}).get(s)
            if df is None or df.empty or "Close" not in df.columns:
                continue
            df = df[~df.index.duplicated()].sort_index()
            if getattr(df.index, "tz", None) is not None:
                df.index = df.index.tz_localize(None)
            if days:
                df = df[df.index >= pd.Timestamp.today().normalize() - pd.Timedelta(days=days)]
            if not df.empty:
                frames[s] = df[["Open", "High", "Low", "Close", "Volume"]]
        if symbols[0] in frames:
            out = pd.concat(frames, axis=1).swaplevel(0, 1, axis=1).sort_index(axis=1)
            out.columns.names = ["Price", "Ticker"]
            return out
        return pd.DataFrame()           # the database already tried Yahoo for this symbol: no data, no second request
    except Exception as e:
        log.info("[PriceGuard] price database unavailable (%s); using Yahoo", e)
    return download(symbols, **kwargs)
