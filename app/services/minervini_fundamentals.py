"""
Fundamentals check for the Minervini / SEPA screener.

Only stocks that already pass the Trend Template + RS are checked, so a Nifty 500 /
S&P 500 scan makes a few dozen lookups, not hundreds. Sources, cheapest first:
  1. this screener's own cache (valid for CACHE_TTL_DAYS - quarterly data changes slowly)
  2. the TechFund screener's last results for the same market (no network)
  3. yfinance quarterly statements (parallel, a handful of workers)

SEPA rule used: latest-quarter EPS up >= EPS_MIN_PCT year on year AND sales up >= REV_MIN_PCT.
Missing data is reported as n/a (fund_pass = None), never as a pass or a fail.
"""
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor

import pandas as pd

EPS_MIN_PCT = 25.0
REV_MIN_PCT = 20.0
CACHE_TTL_DAYS = 7


def _quarterly_growth(yf_sym):
    """(eps_yoy %, rev_yoy %, eps_accelerating) from yfinance; Nones when unavailable."""
    try:
        import yfinance as yf
        t = yf.Ticker(yf_sym)
        fin = None
        for attr in ('quarterly_income_stmt', 'quarterly_financials'):
            try:
                f = getattr(t, attr, None)
                if f is not None and not f.empty:
                    fin = f
                    break
            except Exception:
                pass
        if fin is None or fin.empty:
            return None, None, None
        eps_row = rev_row = None
        for idx in fin.index:
            low = str(idx).lower()
            if eps_row is None and any(k in low for k in ('basic eps', 'diluted eps', ' eps')):
                eps_row = fin.loc[idx]
            if rev_row is None and 'total revenue' in low:
                rev_row = fin.loc[idx]
            if eps_row is None and 'net income' in low:
                eps_row = fin.loc[idx]
        ncols = len(fin.columns)

        def yoy(row, i):
            a, b = float(row.iloc[i]), float(row.iloc[i + 4])
            if pd.isna(a) or pd.isna(b) or b == 0:
                return None
            return (a - b) / abs(b) * 100

        rev = round(yoy(rev_row, 0), 1) if rev_row is not None and ncols >= 5 and yoy(rev_row, 0) is not None else None
        eps = eps_acc = None
        if eps_row is not None and ncols >= 5:
            e0 = yoy(eps_row, 0)
            eps = round(e0, 1) if e0 is not None else None
            if e0 is not None and ncols >= 6:
                e1 = yoy(eps_row, 1)
                eps_acc = bool(e0 > e1) if e1 is not None else None
        return eps, rev, eps_acc
    except Exception:
        return None, None, None


def _load_json(path):
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return None


def _techfund_lookup(path):
    data = _load_json(path) or {}
    out = {}
    for s in (data.get('all_stocks') or data.get('stocks') or []):
        sym = str(s.get('symbol', '')).upper()
        if sym and (s.get('eps_yoy') is not None or s.get('rev_yoy') is not None):
            out[sym] = (s.get('eps_yoy'), s.get('rev_yoy'), s.get('eps_accel'))
    return out


def _verdict(eps, rev):
    checks = []
    if eps is not None:
        checks.append(eps >= EPS_MIN_PCT)
    if rev is not None:
        checks.append(rev >= REV_MIN_PCT)
    if not checks:
        return None
    return bool(all(checks))


def apply_fundamentals(stocks, cache_path, techfund_path, max_workers=4):
    """
    Adds eps_yoy, rev_yoy, eps_accel, fund_pass, fund_source and sepa_candidate to each stock
    dict in place (only stocks with passes_all=True are looked up). Returns the lookup stats.
    """
    cache = _load_json(cache_path) or {}
    now = time.time()
    ttl = CACHE_TTL_DAYS * 86400
    tf = _techfund_lookup(techfund_path)
    stats = {'cache': 0, 'techfund': 0, 'yfinance': 0, 'missing': 0}

    todo = []
    for s in stocks:
        s.setdefault('fund_pass', None)
        s['sepa_candidate'] = False
        if not s.get('passes_all'):
            continue
        clean = str(s.get('symbol_clean') or s['symbol']).upper()
        c = cache.get(clean)
        if c and now - c.get('ts', 0) < ttl and (c.get('eps') is not None or c.get('rev') is not None):
            s.update(eps_yoy=c.get('eps'), rev_yoy=c.get('rev'), eps_accel=c.get('acc'), fund_source='cache')
            stats['cache'] += 1
        elif clean in tf:
            eps, rev, acc = tf[clean]
            s.update(eps_yoy=eps, rev_yoy=rev, eps_accel=acc, fund_source='techfund')
            cache[clean] = {'eps': eps, 'rev': rev, 'acc': acc, 'ts': now}
            stats['techfund'] += 1
        else:
            todo.append((clean, s))

    if todo:
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            results = list(pool.map(lambda cs: _quarterly_growth(cs[1]['symbol']), todo))
        for (clean, s), (eps, rev, acc) in zip(todo, results):
            s.update(eps_yoy=eps, rev_yoy=rev, eps_accel=acc, fund_source='yfinance')
            if eps is not None or rev is not None:
                cache[clean] = {'eps': eps, 'rev': rev, 'acc': acc, 'ts': now}
                stats['yfinance'] += 1
            else:
                stats['missing'] += 1

    for s in stocks:
        if s.get('passes_all'):
            s['fund_pass'] = _verdict(s.get('eps_yoy'), s.get('rev_yoy'))
            s['sepa_candidate'] = bool(s['fund_pass'])
    try:
        with open(cache_path, 'w', encoding='utf-8') as f:
            json.dump(cache, f)
    except Exception:
        pass
    return stats
