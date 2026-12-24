"""
qullamaggie_screener.py

Screens stocks using Kristjan Kullamägi's (Qullamaggie) selection criteria:
  - Stage 2 uptrend: price > 200 SMA, 200 SMA trending up
  - RS percentile vs benchmark (prefers >80th, ideally >90th)
  - EPS YoY growth (prefers >100%, min >40%)
  - Revenue YoY growth (prefers >100%, min >30%)
  - EPS acceleration (current quarter YoY > prior quarter YoY)
  - Consolidation base: low volatility contraction over past 4–12 weeks
  - Small/mid float and market cap preferred
  - Q-Score: composite 0–10 score combining all factors

Two dedicated routes: India (/qullamaggie-india) and US (/qullamaggie-us)
"""
import os
import json
import glob
import uuid
import threading
import numpy as np
import pandas as pd
import yfinance as yf
from datetime import datetime
from flask import (Blueprint, render_template, request, redirect,
                   url_for, jsonify, send_file)

from app.services.market_data_cache import ind_cache, us_cache

qullamaggie_bp = Blueprint("qullamaggie", __name__)

_PROJECT_ROOT   = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
UPLOAD_FOLDER   = os.path.join(_PROJECT_ROOT, 'uploads', 'qullamaggie')
SNAPSHOT_DIR    = os.path.join(UPLOAD_FOLDER, 'snapshots')
RESULTS_IND     = os.path.join(UPLOAD_FOLDER, 'last_q_ind_results.json')
RESULTS_US      = os.path.join(UPLOAD_FOLDER, 'last_q_us_results.json')
HISTORY_IND     = os.path.join(UPLOAD_FOLDER, 'history_q_ind.json')
HISTORY_US      = os.path.join(UPLOAD_FOLDER, 'history_q_us.json')
DEFAULT_IND     = os.path.join(_PROJECT_ROOT, 'data', 'nifty_500.csv')
DEFAULT_US      = os.path.join(_PROJECT_ROOT, 'data', 'sp500.csv')
LAST_CFG_IND    = os.path.join(UPLOAD_FOLDER, 'last_csv_ind.json')
LAST_CFG_US     = os.path.join(UPLOAD_FOLDER, 'last_csv_us.json')
HISTORY_LIMIT   = 5

IND_BENCH    = ('^CRSLDX', 'Nifty 500')
US_BENCH     = ('^GSPC',  'S&P 500')
_SECTORS_DIR = os.path.join(_PROJECT_ROOT, 'data', 'sectors')


def _build_sector_map():
    """Read data/sectors/*.csv and return {SYMBOL: sector_name}."""
    mapping = {}
    if not os.path.isdir(_SECTORS_DIR):
        return mapping
    for fname in os.listdir(_SECTORS_DIR):
        if not fname.endswith('.csv'):
            continue
        sector_name = fname.replace('.csv', '').replace('nifty-', 'Nifty ').title()
        try:
            df = pd.read_csv(os.path.join(_SECTORS_DIR, fname), encoding='latin-1')
            col = next((c for c in df.columns if c.strip().lower() in ('symbol', 'ticker')), df.columns[0])
            for sym in df[col].dropna():
                mapping[str(sym).strip().upper()] = sector_name
        except Exception:
            pass
    return mapping


_IND_SECTOR_MAP = _build_sector_map()

os.makedirs(UPLOAD_FOLDER, exist_ok=True)
os.makedirs(SNAPSHOT_DIR,  exist_ok=True)

_progress_ind  = {"running": False, "pct": 0, "msg": "", "error": ""}
_progress_us   = {"running": False, "pct": 0, "msg": "", "error": ""}
_lock_ind      = threading.Lock()
_lock_us       = threading.Lock()
_scan_lock_ind = threading.Lock()
_scan_lock_us  = threading.Lock()


# ── Helpers ──────────────────────────────────────────────────────────────────

def _normalise_df(df):
    if df is None or df.empty:
        return None
    if isinstance(df.columns, pd.MultiIndex):
        df = df.copy()
        df.columns = df.columns.get_level_values(0)
    if hasattr(df.index, 'tz') and df.index.tz is not None:
        df.index = df.index.tz_localize(None)
    return df


def _set_progress(market, **kw):
    prog = _progress_ind if market == 'IND' else _progress_us
    lck  = _lock_ind     if market == 'IND' else _lock_us
    with lck:
        prog.update(kw)


def _get_progress(market):
    prog = _progress_ind if market == 'IND' else _progress_us
    lck  = _lock_ind     if market == 'IND' else _lock_us
    with lck:
        return dict(prog)


def _results_json(market):
    return RESULTS_IND if market == 'IND' else RESULTS_US


def _history_json(market):
    return HISTORY_IND if market == 'IND' else HISTORY_US


def _load_history(market):
    hf = _history_json(market)
    if os.path.exists(hf):
        try:
            with open(hf) as f:
                return json.load(f)
        except Exception:
            pass
    return []


def _prune_snapshots(keep_filenames):
    keep = set(keep_filenames)
    for fname in os.listdir(SNAPSHOT_DIR):
        if fname not in keep:
            try:
                os.remove(os.path.join(SNAPSHOT_DIR, fname))
            except OSError:
                pass


def _get_active_source(market):
    cfg_file = LAST_CFG_IND if market == 'IND' else LAST_CFG_US
    default  = DEFAULT_IND  if market == 'IND' else DEFAULT_US
    if os.path.exists(cfg_file):
        try:
            cfg = json.load(open(cfg_file))
            p   = cfg.get('path', '')
            if p and os.path.exists(p):
                return p, cfg.get('name', os.path.basename(p)), False
        except Exception:
            pass
    return default, os.path.basename(default), True


def _read_tickers(filepath, market):
    """Return list of {symbol, sector, industry} dicts."""
    try:
        try:
            df = pd.read_csv(filepath, encoding='utf-8-sig')
        except Exception:
            df = pd.read_csv(filepath, encoding='latin-1')
        df.columns = [str(c).lstrip('﻿').strip() for c in df.columns]
        sym_col = next((c for c in df.columns if c.lower() in ('symbol','ticker','symb')), df.columns[0])
        sec_col = next((c for c in df.columns if 'sector' in c.lower()), None)
        ind_col = next((c for c in df.columns if 'industry' in c.lower()), None)
        rows = []
        for _, row in df.iterrows():
            sym = str(row[sym_col]).strip().upper()
            if not sym or sym in ('NAN', 'SYMBOL', 'TICKER'):
                continue
            if market == 'IND' and not sym.endswith('.NS'):
                sym = sym + '.NS'
            rows.append({
                'symbol':   sym,
                'sector':   str(row[sec_col]).strip() if sec_col else 'Unknown',
                'industry': str(row[ind_col]).strip() if ind_col else '',
            })
        return rows
    except Exception:
        return []


def _quarterly_growth(symbol):
    """Returns (eps_yoy%, rev_yoy%, eps_accel). Reused from TechFund."""
    try:
        t   = yf.Ticker(symbol)
        fin = None
        for attr in ('quarterly_income_stmt', 'quarterly_financials'):
            try:
                f = getattr(t, attr, None)
                if f is not None and not f.empty:
                    fin = f; break
            except Exception:
                pass
        if fin is None or fin.empty:
            return None, None, False
        eps_row = rev_row = None
        for idx in fin.index:
            il = str(idx).lower()
            if eps_row is None and any(k in il for k in ('basic eps','diluted eps',' eps','net income')):
                eps_row = fin.loc[idx]
            if rev_row is None and 'total revenue' in il:
                rev_row = fin.loc[idx]
        cols      = list(fin.columns)
        eps_yoy   = rev_yoy = None
        eps_accel = False
        if rev_row is not None and len(cols) >= 5:
            try:
                r0, r4 = float(rev_row.iloc[0]), float(rev_row.iloc[4])
                if r4 and r4 != 0 and not pd.isna(r0) and not pd.isna(r4):
                    rev_yoy = round((r0 - r4) / abs(r4) * 100, 1)
            except Exception:
                pass
        if eps_row is not None and len(cols) >= 5:
            try:
                e0, e4 = float(eps_row.iloc[0]), float(eps_row.iloc[4])
                if e4 and e4 != 0 and not pd.isna(e0) and not pd.isna(e4):
                    eps_yoy = round((e0 - e4) / abs(e4) * 100, 1)
                    if len(cols) >= 6:
                        e1, e5 = float(eps_row.iloc[1]), float(eps_row.iloc[5])
                        if e5 and e5 != 0 and not pd.isna(e1) and not pd.isna(e5):
                            eps_accel = eps_yoy > (e1 - e5) / abs(e5) * 100
            except Exception:
                pass
        return eps_yoy, rev_yoy, eps_accel
    except Exception:
        return None, None, False


def _weekly_analysis(df):
    """
    Resample daily OHLCV to weekly and compute 3 higher-timeframe signals.
    Returns dict with:
      weekly_base_quality  bool  — ≥5 of last 8 weekly closes in upper half of weekly range
      weekly_vol_dryup     bool  — avg vol last 4 weeks < 75% of prior 8-week avg (volume contracting)
      near_weekly_pivot    bool  — price within 3% below the most recent weekly pivot high
      weekly_pivot_dist    float — % below the weekly pivot high (0 = at/above pivot)
    """
    result = {
        'weekly_base_quality': False,
        'weekly_vol_dryup':    False,
        'near_weekly_pivot':   False,
        'weekly_pivot_dist':   None,
    }
    try:
        if df is None or df.empty or len(df) < 60:
            return result
        # resample to weekly (week ending Friday)
        wk = df.resample('W-FRI').agg({
            'Open':   'first',
            'High':   'max',
            'Low':    'min',
            'Close':  'last',
            'Volume': 'sum',
        }).dropna(subset=['Close'])
        if len(wk) < 13:
            return result

        # ── 1. Weekly base quality: closes in upper half of weekly range ──────
        last8 = wk.tail(8)
        upper_half_count = 0
        for _, row in last8.iterrows():
            rng = row['High'] - row['Low']
            if rng > 0 and (row['Close'] - row['Low']) / rng >= 0.5:
                upper_half_count += 1
        result['weekly_base_quality'] = upper_half_count >= 5

        # ── 2. Weekly volume dry-up ───────────────────────────────────────────
        vol = wk['Volume']
        vol4  = float(vol.iloc[-4:].mean())
        vol8p = float(vol.iloc[-12:-4].mean())  # prior 8 weeks
        if vol8p > 0:
            result['weekly_vol_dryup'] = vol4 < vol8p * 0.75

        # ── 3. Near weekly pivot high ─────────────────────────────────────────
        # pivot high: week where high > prior 2 and next 2 weeks
        highs = wk['High'].values
        pivot_high = None
        for i in range(2, len(highs) - 2):
            if highs[i] > highs[i-1] and highs[i] > highs[i-2] \
               and highs[i] > highs[i+1] and highs[i] > highs[i+2]:
                pivot_high = highs[i]  # keep last one found
        if pivot_high is None:
            pivot_high = float(wk['High'].iloc[-13:-1].max())

        curr_price = float(wk['Close'].iloc[-1])
        dist_pct = (pivot_high - curr_price) / pivot_high * 100 if pivot_high > 0 else 0.0
        result['weekly_pivot_dist']  = round(max(0.0, dist_pct), 1)
        result['near_weekly_pivot']  = 0 <= dist_pct <= 3.0

    except Exception:
        pass
    return result


def _q_score(s):
    """Compute Q-Score 0–12 from a result dict (weekly signals add up to 2 extra pts)."""
    score = 0
    # Stage 2
    if s.get('above_sma200'):    score += 1
    if s.get('sma200_trending'): score += 1
    # RS
    rs = s.get('rs_percentile', 0)
    if rs >= 90:   score += 3
    elif rs >= 80: score += 2
    elif rs >= 60: score += 1
    # EPS growth
    eps = s.get('eps_yoy')
    if eps is not None:
        if eps >= 100:  score += 2
        elif eps >= 40: score += 1
    # Revenue growth
    rev = s.get('rev_yoy')
    if rev is not None:
        if rev >= 100:  score += 1
        elif rev >= 30: score += 0.5
    # EPS acceleration
    if s.get('eps_accel'): score += 1
    # Daily base / consolidation quality
    if s.get('base_tight'):   score += 0.5
    if s.get('vol_contract'): score += 0.5
    # ── Weekly signals (higher timeframe confirmation) ────────────────────────
    if s.get('weekly_base_quality'): score += 0.5   # weekly closes in upper range
    if s.get('weekly_vol_dryup'):    score += 0.5   # volume drying up on weekly
    if s.get('near_weekly_pivot'):   score += 1.0   # coiled near breakout point
    return min(12, round(score, 1))


# ── Core scan ────────────────────────────────────────────────────────────────

def _run_scan(market, source_path, source_name):
    cache     = ind_cache if market == 'IND' else us_cache
    bench_sym, bench_label = IND_BENCH if market == 'IND' else US_BENCH
    rjson     = _results_json(market)

    _set_progress(market, running=True, pct=2, msg="Loading ticker list…", error="")

    tickers = _read_tickers(source_path, market)
    if not tickers:
        _set_progress(market, running=False, error="Could not read ticker file.")
        return

    total = len(tickers)
    _set_progress(market, pct=5, msg=f"Fetching benchmark…")

    # Benchmark close
    try:
        bdf = cache.get_price_history(bench_sym, '1d', 260)       # shared cache first
        if bdf is None or bdf.empty:                              # exceptional: not in cache
            bdf = yf.download(bench_sym, period='1y', interval='1d',
                              auto_adjust=True, progress=False)
        bdf = _normalise_df(bdf)
        bench_close = bdf['Close'].dropna() if bdf is not None and 'Close' in bdf.columns else None
    except Exception:
        bench_close = None

    results = []
    scanned = 0
    passed  = 0

    for i, item in enumerate(tickers):
        sym      = item['symbol']
        sym_clean = sym.replace('.NS', '')
        pct = 5 + int((i / total) * 90)
        if i % 20 == 0:
            _set_progress(market, pct=pct, msg=f"Scanning {sym_clean}… ({i}/{total})")

        try:
            df = cache.get_price_history(sym)
            df = _normalise_df(df)
            if df is None or df.empty or len(df) < 200:
                continue
            if not {'Close', 'High', 'Low', 'Volume'}.issubset(df.columns):
                continue

            close  = df['Close'].dropna()
            high   = df['High'].dropna()
            low    = df['Low'].dropna()
            volume = df['Volume'].fillna(0)

            scanned += 1
            curr = float(close.iloc[-1])

            # ── Stage 2 filters (hard gates) ─────────────────────────
            sma200_s     = close.rolling(200).mean()
            sma200       = float(sma200_s.iloc[-1])
            sma200_20ago = float(sma200_s.iloc[-21]) if len(close) >= 221 and not pd.isna(sma200_s.iloc[-21]) else sma200

            if pd.isna(sma200) or sma200 == 0:
                continue
            if curr <= sma200:           # must be above 200 SMA
                continue

            sma200_trending = sma200 > sma200_20ago  # 200 SMA rising

            sma50  = float(close.rolling(50).mean().iloc[-1])
            above_sma50 = curr > sma50

            # ── Volume floor ─────────────────────────────────────────
            avg_vol_20 = float(volume.iloc[-20:].mean())
            if avg_vol_20 < 50_000:
                continue

            # ── Pullback cap ─────────────────────────────────────────
            high_52w    = float(high.tail(252).max()) if len(high) >= 252 else float(high.max())
            pullback_pct = (high_52w - curr) / high_52w * 100 if high_52w > 0 else 0.0
            if pullback_pct >= 35:
                continue

            # ── RS percentile vs benchmark ────────────────────────────
            rs_percentile = 0
            rs_raw        = 0.0
            if bench_close is not None and len(close) >= 63:
                try:
                    aligned = close.reindex(bench_close.index, method='ffill').dropna()
                    if len(aligned) >= 63:
                        lb = min(63, len(aligned) - 1)
                        s_ret = float(aligned.iloc[-1]) / float(aligned.iloc[-lb]) - 1
                        b_ret = float(bench_close.iloc[-1]) / float(bench_close.iloc[-lb]) - 1
                        rs_raw = round((1 + s_ret) / (1 + b_ret) * 100, 1)
                except Exception:
                    pass

            # ── Base / consolidation analysis (last 8 weeks) ──────────
            base_window = min(40, len(close))
            base_close  = close.iloc[-base_window:]
            base_high   = base_close.max()
            base_low    = base_close.min()
            base_range  = (base_high - base_low) / base_low * 100 if base_low > 0 else 0.0
            base_tight  = base_range < 20          # tight = within 20% range

            # Volume contraction in base: last 10d vs prior 30d
            vol_10d     = float(volume.iloc[-10:].mean())
            vol_prior   = float(volume.iloc[-40:-10].mean()) if len(volume) >= 40 else vol_10d
            vol_contract = vol_10d < vol_prior * 0.85 if vol_prior > 0 else False

            # ── ATR for SL calculation ────────────────────────────────
            prev_c  = close.shift(1)
            tr      = pd.concat([high - low,
                                  (high - prev_c).abs(),
                                  (low  - prev_c).abs()], axis=1)
            atr_val = tr.max(axis=1).rolling(14).mean().iloc[-1]
            atr     = float(atr_val) if not pd.isna(atr_val) else curr * 0.02

            low_10d  = float(low.iloc[-10:].min())
            sl_price = round(low_10d, 2)
            risk     = curr - sl_price
            if risk <= 0:
                risk = atr
            t1 = round(curr + 1.5 * risk, 2)
            t2 = round(curr + 3.0 * risk, 2)

            # ── Weekly higher-timeframe signals ──────────────────────
            wk = _weekly_analysis(df)

            sector = (
                _IND_SECTOR_MAP.get(sym_clean)
                if market == 'IND'
                else item.get('sector', '—')
            ) or '—'
            rec = {
                "symbol":               sym_clean,
                "sector":               sector,
                "price":                round(curr, 2),
                "sma200":               round(sma200, 2),
                "above_sma200":         True,
                "sma200_trending":      bool(sma200_trending),
                "above_sma50":          bool(above_sma50),
                "high_52w":             round(high_52w, 2),
                "pullback_pct":         round(pullback_pct, 1),
                "rs_raw":               rs_raw,
                "rs_percentile":        0,
                "base_range":           round(base_range, 1),
                "base_tight":           bool(base_tight),
                "vol_contract":         bool(vol_contract),
                "avg_vol_20":           int(avg_vol_20),
                "atr":                  round(atr, 2),
                "sl":                   sl_price,
                "t1":                   t1,
                "t2":                   t2,
                "eps_yoy":              None,
                "rev_yoy":              None,
                "eps_accel":            False,
                "weekly_base_quality":  bool(wk['weekly_base_quality']),
                "weekly_vol_dryup":     bool(wk['weekly_vol_dryup']),
                "near_weekly_pivot":    bool(wk['near_weekly_pivot']),
                "weekly_pivot_dist":    wk['weekly_pivot_dist'],
                "q_score":              0,
            }
            results.append(rec)
        except Exception as e:
            print(f"[Qullamaggie-{market}] {sym}: {e}")
            continue

    # ── RS percentile ranking ─────────────────────────────────────────────────
    _set_progress(market, pct=95, msg="Ranking RS percentiles…")
    if results:
        rs_vals = np.array([r['rs_raw'] for r in results])
        n = len(rs_vals)
        for r in results:
            rank = int(np.sum(rs_vals <= r['rs_raw']))
            r['rs_percentile'] = max(1, min(99, round(rank / n * 99)))

    # ── Fundamentals (parallel-ish, per-symbol) ───────────────────────────────
    _set_progress(market, pct=96, msg=f"Fetching fundamentals for {len(results)} stocks…")
    fund_sym = [r['symbol'] + ('.NS' if market == 'IND' else '') for r in results]
    for idx, r in enumerate(results):
        fsym = fund_sym[idx]
        try:
            eps, rev, accel = _quarterly_growth(fsym)
            r['eps_yoy']  = eps
            r['rev_yoy']  = rev
            r['eps_accel'] = bool(accel)
        except Exception:
            pass

    # ── Q-Score ───────────────────────────────────────────────────────────────
    for r in results:
        r['q_score'] = _q_score(r)

    results.sort(key=lambda x: (x['q_score'], x['rs_percentile']), reverse=True)
    passed = sum(1 for r in results if r['q_score'] >= 6)

    price_data_asof = None
    try:
        # derive from any cached ticker rather than calling latest_bar_date(cache)
        sample_sym = tickers[0]['symbol'] if tickers else None
        if sample_sym:
            _sdf = _normalise_df(cache.get_price_history(sample_sym))
            if _sdf is not None and not _sdf.empty:
                price_data_asof = _sdf.index.max().strftime("%Y-%m-%d")
    except Exception:
        pass

    payload = {
        'stocks':          [r for r in results if r['q_score'] >= 5],  # Signal Convergence
        'all_stocks':      results,
        'time':            datetime.now().strftime("%d-%b-%Y %H:%M:%S"),
        'source':          source_name,
        'benchmark':       bench_label,
        'scanned_count':   scanned,
        'passed_count':    passed,
        'total_count':     len(results),
        'price_data_asof': price_data_asof,
    }
    with open(rjson, 'w') as f:
        json.dump(payload, f)

    # ── Snapshot + history ────────────────────────────────────────────────────
    snap_file = f"snapshot_q_{market.lower()}_{uuid.uuid4().hex}.json"
    with open(os.path.join(SNAPSHOT_DIR, snap_file), 'w') as f:
        json.dump(payload, f)

    history = _load_history(market)
    history.insert(0, {
        "time":          payload['time'],
        "source":        source_name,
        "total_count":   len(results),
        "passed_count":  passed,
        "benchmark":     bench_label,
        "price_data_asof": price_data_asof,
        "snapshot_file": snap_file,
    })
    history = history[:HISTORY_LIMIT]
    with open(_history_json(market), 'w') as f:
        json.dump(history, f)
    _prune_snapshots([h['snapshot_file'] for h in history if h.get('snapshot_file')])

    _set_progress(market, pct=100, running=False,
                  msg=f"Done — {len(results)} qualified, {passed} high-conviction (Q≥6)")


def _threaded_scan(market, source_path, source_name):
    lock = _scan_lock_ind if market == 'IND' else _scan_lock_us
    with lock:
        try:
            _run_scan(market, source_path, source_name)
        except Exception as e:
            _set_progress(market, running=False, error=str(e))


# ── Views ─────────────────────────────────────────────────────────────────────

def _view(market, template):
    results_file = _results_json(market)
    all_stocks = last_time = source_name = benchmark = price_data_asof = None
    scanned_count = passed_count = total_count = 0

    if os.path.exists(results_file):
        try:
            cached = json.load(open(results_file))
            all_stocks      = cached.get('all_stocks', [])
            last_time       = cached.get('time')
            source_name     = cached.get('source')
            benchmark       = cached.get('benchmark')
            scanned_count   = cached.get('scanned_count', 0)
            passed_count    = cached.get('passed_count', 0)
            total_count     = cached.get('total_count', 0)
            price_data_asof = cached.get('price_data_asof')
        except Exception:
            pass

    if request.method == 'POST':
        if _get_progress(market)['running']:
            return redirect(url_for(f'qullamaggie.q_{market.lower()}_view', scanning=1))

        file        = request.files.get('file')
        use_default = request.form.get('use_default') == '1'
        cfg_file    = LAST_CFG_IND if market == 'IND' else LAST_CFG_US

        if file and file.filename:
            from werkzeug.utils import secure_filename
            fn  = secure_filename(file.filename)
            fp  = os.path.join(UPLOAD_FOLDER, f"q_{market.lower()}_{fn}")
            file.save(fp)
            with open(cfg_file, 'w') as f:
                json.dump({'path': fp, 'name': fn}, f)
            source_path, source_name = fp, fn
        elif use_default:
            source_path, source_name, _ = _get_active_source(market)
        else:
            source_path, source_name, _ = _get_active_source(market)

        if not source_path or not os.path.exists(source_path):
            _set_progress(market, running=False, error=f"Ticker file not found: {source_path}")
            return redirect(url_for(f'qullamaggie.q_{market.lower()}_view'))

        _set_progress(market, running=True, pct=1, msg="Starting scan…", error="")
        t = threading.Thread(target=_threaded_scan,
                             args=(market, source_path, source_name), daemon=True)
        t.start()
        return redirect(url_for(f'qullamaggie.q_{market.lower()}_view', scanning=1))

    progress    = _get_progress(market)
    is_scanning = progress['running'] or request.args.get('scanning') == '1'
    _, active_file, is_default = _get_active_source(market)
    history = _load_history(market)

    return render_template(
        template,
        all_stocks      = all_stocks or [],
        last_time       = last_time,
        source_name     = source_name,
        benchmark       = benchmark,
        scanned_count   = scanned_count,
        passed_count    = passed_count,
        total_count     = total_count,
        price_data_asof = price_data_asof,
        active_file     = active_file,
        is_default      = is_default,
        is_scanning     = is_scanning,
        scan_error      = progress.get('error'),
        progress_pct    = progress.get('pct', 0),
        progress_msg    = progress.get('msg', ''),
        history         = history,
        restored        = request.args.get('restored') == '1',
        restore_error   = request.args.get('restore_error') == '1',
        cache_hits      = 0,
        yf_fetches      = 0,
    )


@qullamaggie_bp.route("/qullamaggie-india", methods=["GET", "POST"])
def q_ind_view():
    return _view('IND', 'qullamaggie_india.html')


@qullamaggie_bp.route("/qullamaggie-us", methods=["GET", "POST"])
def q_us_view():
    return _view('US', 'qullamaggie_us.html')


@qullamaggie_bp.route("/qullamaggie/clear-source/<market>", methods=["POST"])
def qullamaggie_clear_source(market):
    """Forget the uploaded ticker file so the next scan uses the default index list."""
    market = market.upper()
    if market not in ('IND', 'US'):
        return jsonify({"status": "error"}), 400
    cfg_file = LAST_CFG_IND if market == 'IND' else LAST_CFG_US
    try:
        if os.path.exists(cfg_file):
            try:
                old_fp = json.load(open(cfg_file)).get('path', '')
                if old_fp and os.path.exists(old_fp) and os.path.abspath(old_fp).startswith(os.path.abspath(UPLOAD_FOLDER)):
                    os.remove(old_fp)
            except Exception:
                pass
            os.remove(cfg_file)
    except OSError:
        pass
    return jsonify({"status": "ok"})


@qullamaggie_bp.route("/qullamaggie-method")
def q_method_view():
    return render_template('qullamaggie_method.html')


@qullamaggie_bp.route("/qullamaggie/restore/<market>/<snapshot_file>", methods=["POST"])
def q_restore(market, snapshot_file):
    market = market.upper()
    safe   = os.path.basename(snapshot_file)
    snap   = os.path.join(SNAPSHOT_DIR, safe)
    if not (safe.startswith('snapshot_') and safe.endswith('.json') and os.path.exists(snap)):
        view_fn = 'qullamaggie.q_ind_view' if market == 'IND' else 'qullamaggie.q_us_view'
        return redirect(url_for(view_fn, restore_error=1))
    try:
        with open(snap) as f:
            data = json.load(f)
        rjson = _results_json(market)
        with open(rjson, 'w') as f:
            json.dump(data, f)
    except Exception:
        view_fn = 'qullamaggie.q_ind_view' if market == 'IND' else 'qullamaggie.q_us_view'
        return redirect(url_for(view_fn, restore_error=1))
    view_fn = 'qullamaggie.q_ind_view' if market == 'IND' else 'qullamaggie.q_us_view'
    return redirect(url_for(view_fn, restored=1))


@qullamaggie_bp.route("/qullamaggie/export/<market>")
def q_export(market):
    market = market.upper()
    rjson  = _results_json(market)
    if not os.path.exists(rjson):
        return "No scan data available.", 404
    try:
        with open(rjson) as f:
            data = json.load(f)
        all_stocks = data.get('all_stocks', [])
        if not all_stocks:
            return "No results to export.", 404
        timestamp  = datetime.now().strftime("%Y%m%d_%H%M%S")
        label      = 'India' if market == 'IND' else 'US'
        temp_path  = os.path.join(UPLOAD_FOLDER, f'temp_export_q_{market.lower()}.csv')
        pd.DataFrame(all_stocks).to_csv(temp_path, index=False)
        return send_file(temp_path, as_attachment=True,
                         download_name=f"Qullamaggie_{label}_{timestamp}.csv")
    except Exception as e:
        return f"Export failed: {e}", 500


@qullamaggie_bp.route("/qullamaggie/progress/<market>")
def q_progress(market):
    return jsonify(_get_progress(market.upper()))
