"""
sigma_line_screener.py - Sigma Line swing screener + Sigma Line chart.

Routes
  /sigma-line-india, /sigma-line-us      screener pages (scan, history, export, clear source)
  /sigma-chart                            Sigma Line chart page (tide / wave / ripple, bull & bear lines)
  /sigma-chart/data                       JSON for that chart

Method: Dr. Pravin Mokashi's sigma line charts, rebuilt from the published rules
(see app/services/sigma_line.py).  Long-side only: Fresh Buy / Trending / Pullback.
"""
import io
import os
import json
import threading
import numpy as np
import pandas as pd
from datetime import datetime
from flask import (Blueprint, render_template, request, redirect,
                   url_for, jsonify, send_file, Response)

from app.services.market_data_cache import ind_cache, us_cache
from app.services import sigma_line as SL

sigma_bp = Blueprint("sigma_line", __name__)

_PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
UPLOAD_FOLDER = os.path.join(_PROJECT_ROOT, 'uploads', 'sigma_line')
DEFAULT_CSV   = {'IND': os.path.join(_PROJECT_ROOT, 'data', 'nifty_500.csv'),
                 'US':  os.path.join(_PROJECT_ROOT, 'data', 'sp500.csv')}
DEFAULT_LABEL = {'IND': 'Nifty 500 (default)', 'US': 'S&P 500 (default)'}
BENCH         = {'IND': '^CRSLDX', 'US': '^GSPC'}
TF_LABEL      = {'1d': 'Daily', '1wk': 'Weekly'}
LOOKBACK      = {'1d': 520, '1wk': 1820, '1mo': 3650}
# Chart-only timeframes: consecutive 5 / 25 trading-day bars (as TradingView's 5D / 25D), built from daily data
AGG_DAYS      = {'5d': 5, '25d': 25}
CHART_TF      = ('1d', '1wk', '5d', '25d')
AGG_ANCHOR    = pd.Timestamp('2014-01-01')   # bars are counted from here, so they do not shift from day to day
MIN_PRICE     = {'IND': 50.0, 'US': 5.0}
MIN_AVG_VOL   = 50_000

os.makedirs(UPLOAD_FOLDER, exist_ok=True)

_progress = {m: {"running": False, "pct": 0, "msg": "", "error": ""} for m in ('IND', 'US')}
_plock    = {m: threading.Lock() for m in ('IND', 'US')}
_scan_lock = {m: threading.Lock() for m in ('IND', 'US')}


def _p(market, **kw):
    with _plock[market]:
        _progress[market].update(kw)


def _get_p(market):
    with _plock[market]:
        return dict(_progress[market])


def _cache(market):
    return ind_cache if market == 'IND' else us_cache


def _results_path(market):
    return os.path.join(UPLOAD_FOLDER, f'last_{market.lower()}.json')


def _cfg_path(market):
    return os.path.join(UPLOAD_FOLDER, f'source_{market.lower()}.json')


def _history_path(market):
    return os.path.join(UPLOAD_FOLDER, f'history_{market.lower()}.json')


def _get_active_source(market):
    cfg = _cfg_path(market)
    if os.path.exists(cfg):
        try:
            d = json.load(open(cfg))
            p = d.get('path', '')
            if p and os.path.exists(p):
                return p, d.get('name', os.path.basename(p)), False
        except Exception:
            pass
    return DEFAULT_CSV[market], DEFAULT_LABEL[market], True


def _read_tickers_ex(path, market):
    """-> (rows, stats).  stats = {total, valid, invalid, duplicates, ok} for the file report."""
    stats = {'total': 0, 'valid': 0, 'invalid': 0, 'duplicates': 0, 'ok': False}
    try:
        if path.lower().endswith(('.xlsx', '.xls')):
            df = pd.read_excel(path)
        else:
            df = pd.read_csv(path, encoding='utf-8-sig')
    except Exception:
        try:
            df = pd.read_csv(path, encoding='latin-1')
        except Exception:
            return [], stats
    df.columns = [str(c).strip() for c in df.columns]
    sym_col = next((c for c in df.columns if c.lower() in ('symbol', 'ticker', 'symb')), df.columns[0])
    sec_col = next((c for c in df.columns if 'sector' in c.lower() or 'industry' in c.lower()), None)
    name_col = next((c for c in df.columns if c.lower() in ('security', 'company', 'company name', 'name')), None)
    rows, seen = [], set()
    for _, r in df.iterrows():
        stats['total'] += 1
        s = str(r[sym_col]).strip().upper()
        if not s or s in ('NAN', 'SYMBOL', 'TICKER') or len(s) > 20 or ' ' in s:
            stats['invalid'] += 1
            continue
        if s in seen:
            stats['duplicates'] += 1
            continue
        seen.add(s)
        stats['valid'] += 1
        if market == 'IND' and not s.endswith('.NS') and not s.startswith('^'):
            s += '.NS'
        rows.append({'symbol': s, 'sector': str(r[sec_col]).strip() if sec_col else 'Unknown',
                     'name': str(r[name_col]).strip() if name_col else ''})
    stats['ok'] = True
    return rows, stats


def _read_tickers(path, market):
    return _read_tickers_ex(path, market)[0]


def _favorites(market):
    """Symbols already on the India / US watchlist (same files the Volar screeners write)."""
    fn = os.path.join(_PROJECT_ROOT, 'uploads', 'volar_ind' if market == 'IND' else 'volar_us',
                      'favorites_india.json' if market == 'IND' else 'favorites_us.json')
    try:
        with open(fn) as f:
            return sorted({(e if isinstance(e, str) else e.get('symbol', '')).upper() for e in json.load(f)})
    except Exception:
        return []


def _norm(df):
    if df is None or df.empty:
        return None
    if isinstance(df.columns, pd.MultiIndex):
        df = df.copy()
        df.columns = df.columns.get_level_values(0)
    if getattr(df.index, 'tz', None) is not None:
        df = df.copy()
        df.index = df.index.tz_localize(None)
    return df


# ── scan ─────────────────────────────────────────────────────────────────────

def _score(r):
    """0-100: signal quality 30, closeness to the line 25, momentum (RS) 25, volume 10, clean 10."""
    s = {"Fresh Buy": 30, "Trending": 22, "Pullback": 12}.get(r['signal'], 0)
    if r.get('seg_strong'):
        s += 0   # shown as a column; kept out of the score so it never hides a setup
    near = max(0.0, 1 - max(r['dist_wave'], 0) / 15.0)
    s += 25 * near
    s += 25 * (r.get('rs_pct', 50) / 100.0)
    s += 10 * min(1.0, max(0.0, (r.get('vol_ratio', 1.0) - 0.8) / 0.8))
    s += 10 * max(0.0, 1 - 0.34 * len(r['flags']))
    if r.get('hh_hl'):
        s += 0
    return round(min(s, 100), 1)


def _run_scan(market, source_path, source_name, tf):
    cache = _cache(market)
    _p(market, running=True, pct=2, msg="Loading ticker list…", error="")
    tickers, file_stats = _read_tickers_ex(source_path, market)
    if not tickers:
        _p(market, running=False, error="Could not read the ticker file.")
        return
    syms = [t['symbol'] for t in tickers]
    meta = {t['symbol']: t for t in tickers}

    def _prog(i, t, sym):
        if i % 20 == 0:
            _p(market, pct=5 + int(i / max(t, 1) * 80), msg=f"Fetching {sym.replace('.NS', '')}… ({i}/{t})")

    _p(market, pct=5, msg="Fetching price data…")
    data, rep = cache.get_price_history_bulk(syms, interval=tf, lookback_days=LOOKBACK[tf],
                                             progress_callback=_prog)
    _p(market, pct=88, msg="Computing sigma lines…")
    roc_bars = 63 if tf == '1d' else 13
    rows, analysed = [], 0
    skipped = {'No price data': 0, 'Too little history (< 80 bars)': 0, 'Sigma lines not computable': 0,
               'Price below minimum': 0, 'Low volume (50-bar avg)': 0, 'Errors': 0}
    skipped_detail = []

    def skip(reason, sym):
        skipped[reason] += 1
        skipped_detail.append({'symbol': sym.replace('.NS', ''), 'reason': reason})

    t_start = datetime.now()
    for sym in syms:
        try:
            df = _norm(data.get(sym))
            if df is None or df.empty:
                skip('No price data', sym)
                continue
            if len(df) < 80:
                skip('Too little history (< 80 bars)', sym)
                continue
            o = SL.compute(df, tf)
            a = SL.analyse(o) if o else None
            if not a:
                skip('Sigma lines not computable', sym)
                continue
            c = o['close']
            vol = df['Volume'].reindex(o['index']).fillna(0).to_numpy(float) if 'Volume' in df.columns else np.zeros(len(c))
            avg_vol = float(vol[-50:].mean()) if len(vol) >= 50 else float(vol.mean())
            if a['price'] < MIN_PRICE[market]:
                skip('Price below minimum', sym)
                continue
            if avg_vol < MIN_AVG_VOL:
                skip('Low volume (50-bar avg)', sym)
                continue
            analysed += 1
            roc = float(c[-1] / c[-roc_bars - 1] - 1) * 100 if len(c) > roc_bars + 1 else 0.0
            v10 = float(vol[-10:].mean()) if len(vol) >= 10 else 0.0
            v50 = avg_vol if avg_vol else 1.0
            a.update(SL.extras(o, a))
            a.update({'symbol': sym.replace('.NS', ''), 'sector': meta[sym]['sector'], 'name': meta[sym].get('name', ''),
                      'roc': round(roc, 1), 'vol_ratio': round(v10 / v50, 2) if v50 else 1.0,
                      'avg_vol': int(avg_vol)})
            a['volume_status'] = ('High' if a['vol_ratio'] >= 1.5 else 'Low' if a['vol_ratio'] < 0.8 else 'Normal')
            if a['vol_ratio'] >= 1.5:
                a['cats'].append('vol_confirm')
            rows.append(a)
        except Exception as e:
            skip('Errors', sym)
            print(f"[SigmaLine-{market}] {sym}: {e}")

    # momentum percentile across everything analysed, then keep only the signals
    if rows:
        rocs = pd.Series([r['roc'] for r in rows])
        ranks = rocs.rank(pct=True)
        for r, rk in zip(rows, ranks):
            r['rs_pct'] = int(round(float(rk) * 100))
    stocks = [r for r in rows if r['signal']]
    for r in stocks:
        r['score'] = _score(r)
        r['cats'] += ['setup', {'Fresh Buy': 'fresh', 'Trending': 'trending', 'Pullback': 'pullback'}[r['signal']]]
        if r['score'] >= 60:
            r['cats'].append('candidate')
    order = {"Fresh Buy": 0, "Trending": 1, "Pullback": 2}
    stocks.sort(key=lambda r: (order[r['signal']], -r['score']))
    others = sorted([r for r in rows if not r['signal']], key=lambda r: -r.get('rs_pct', 0))
    for r in others:
        r['score'] = None
    all_stocks = stocks + others                       # every analysed stock, setups first

    asof = None
    try:
        for s in syms[:5]:
            d = _norm(data.get(s))
            if d is not None and not d.empty:
                asof = d.index.max().strftime("%Y-%m-%d")
                break
    except Exception:
        pass
    scan_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    payload = {
        'stocks': stocks, 'all_stocks': all_stocks, 'skipped_detail': skipped_detail, 'file_stats': file_stats,
        'bullish_count': sum(1 for r in rows if r['trend'] == 'Bullish'),
        'bearish_count': sum(1 for r in rows if r['trend'] == 'Bearish'),
        'yf_failed': len(rep.get('failed', []) or []) if not isinstance(rep.get('failed'), int) else rep.get('failed', 0),
        'time': datetime.now().strftime("%d-%b-%Y %H:%M:%S"),
        'source': source_name, 'tf': tf, 'scanned_count': len(syms), 'analysed_count': analysed,
        'skipped': {k: v for k, v in skipped.items() if v}, 'skipped_total': sum(skipped.values()),
        'no_setup_count': analysed - len(stocks), 'params': SL.PARAMS[tf],
        'benchmark': BENCH[market], 'duration_sec': round((datetime.now() - t_start).total_seconds(), 1),
        'fresh_count': sum(1 for r in stocks if r['signal'] == 'Fresh Buy'),
        'trending_count': sum(1 for r in stocks if r['signal'] == 'Trending'),
        'pullback_count': sum(1 for r in stocks if r['signal'] == 'Pullback'),
        'price_data_asof': asof,
        'cache_hits': rep.get('from_cache', 0), 'yf_fetches': rep.get('fetched', 0),
    }
    with open(_results_path(market), 'w') as f:
        json.dump(payload, f)
    _append_history(market, scan_id, payload)
    _p(market, pct=100, running=False,
       msg=f"Done: {payload['fresh_count']} fresh, {payload['trending_count']} trending, {payload['pullback_count']} pullback")


def _threaded(market, path, name, tf):
    with _scan_lock[market]:
        try:
            _run_scan(market, path, name, tf)
        except Exception as e:
            _p(market, running=False, error=str(e))


def _load_history(market):
    hp = _history_path(market)
    if os.path.exists(hp):
        try:
            return json.load(open(hp))
        except Exception:
            pass
    return []


def _append_history(market, scan_id, payload):
    arch = os.path.join(UPLOAD_FOLDER, f'scan_{market.lower()}_{scan_id}.json')
    with open(arch, 'w') as f:
        json.dump(payload, f)
    hist = _load_history(market)
    hist.insert(0, {'scan_id': scan_id, 'time': payload['time'], 'source': payload['source'],
                    'tf': payload['tf'], 'fresh': payload['fresh_count'],
                    'setups': len(payload['stocks']), 'bullish': payload.get('bullish_count', 0),
                    'bearish': payload.get('bearish_count', 0), 'skipped_total': payload.get('skipped_total', 0),
                    'duration_sec': payload.get('duration_sec'), 'cache_hits': payload.get('cache_hits', 0),
                    'yf_fetches': payload.get('yf_fetches', 0),
                    'trending': payload['trending_count'], 'pullback': payload['pullback_count'],
                    'scanned_count': payload['scanned_count'], 'archive': arch})
    for old in hist[5:]:
        try:
            if os.path.exists(old.get('archive', '')):
                os.remove(old['archive'])
        except Exception:
            pass
    with open(_history_path(market), 'w') as f:
        json.dump(hist[:5], f)


# ── views ────────────────────────────────────────────────────────────────────

def _view(market, template):
    if request.method == 'POST':
        if _get_p(market)['running']:
            return redirect(url_for(f'sigma_line.sigma_{market.lower()}_view', scanning=1))
        tf = request.form.get('tf', '1d')
        tf = tf if tf in TF_LABEL else '1d'
        file = request.files.get('file')
        if file and file.filename:
            from werkzeug.utils import secure_filename
            ext = os.path.splitext(file.filename)[1].lower()
            if ext in ('.csv', '.xlsx', '.xls'):
                try:
                    old = json.load(open(_cfg_path(market))).get('path', '') if os.path.exists(_cfg_path(market)) else ''
                    if old and os.path.exists(old) and os.path.abspath(old).startswith(os.path.abspath(UPLOAD_FOLDER)):
                        os.remove(old)
                except Exception:
                    pass
                fn = secure_filename(file.filename)
                fp = os.path.join(UPLOAD_FOLDER, f"src_{market.lower()}_{fn}")
                file.save(fp)
                with open(_cfg_path(market), 'w') as f:
                    json.dump({'path': fp, 'name': fn}, f)
        path, name, _ = _get_active_source(market)
        if not path or not os.path.exists(path):
            _p(market, running=False, error=f"Ticker file not found: {path}")
            return redirect(url_for(f'sigma_line.sigma_{market.lower()}_view'))
        _p(market, running=True, pct=1, msg="Starting scan…", error="")
        threading.Thread(target=_threaded, args=(market, path, name, tf), daemon=True).start()
        return redirect(url_for(f'sigma_line.sigma_{market.lower()}_view', scanning=1))

    cached = {}
    rp = _results_path(market)
    if os.path.exists(rp):
        try:
            cached = json.load(open(rp))
        except Exception:
            cached = {}
    prog = _get_p(market)
    src_path, active_file, is_default = _get_active_source(market)
    file_now = _read_tickers_ex(src_path, market)[1] if src_path and os.path.exists(src_path) else None
    return render_template(
        template, market=market, cached=cached, stocks=cached.get('stocks', []),
        rows=cached.get('all_stocks') or cached.get('stocks', []), favorites=_favorites(market), file_now=file_now,
        history=_load_history(market), active_file=active_file, is_default=is_default,
        is_scanning=prog['running'] or request.args.get('scanning') == '1',
        scan_error=prog.get('error'), progress_pct=prog.get('pct', 0), progress_msg=prog.get('msg', ''),
        tf_label=TF_LABEL, current_tf=cached.get('tf', '1d'),
        restored=request.args.get('restored') == '1',
    )


@sigma_bp.route("/sigma-line-india", methods=["GET", "POST"])
def sigma_ind_view():
    return _view('IND', 'sigma_line_screener.html')


@sigma_bp.route("/sigma-line-us", methods=["GET", "POST"])
def sigma_us_view():
    return _view('US', 'sigma_line_screener.html')


@sigma_bp.route("/sigma-line/csrf")
def sigma_csrf():
    """Fresh CSRF token: pages left open for hours would otherwise fail with 'The CSRF token has expired'."""
    from flask_wtf.csrf import generate_csrf
    resp = jsonify({"token": generate_csrf()})
    resp.headers['Cache-Control'] = 'no-store'
    return resp


@sigma_bp.route("/sigma-line/progress/<market>")
def sigma_progress(market):
    market = market.upper()
    if market not in _progress:
        return jsonify({"error": "bad market"}), 400
    return jsonify(_get_p(market))


@sigma_bp.route("/sigma-line/clear-source/<market>", methods=["POST"])
def sigma_clear_source(market):
    market = market.upper()
    if market not in _progress:
        return jsonify({"status": "error"}), 400
    cfg = _cfg_path(market)
    try:
        if os.path.exists(cfg):
            try:
                old = json.load(open(cfg)).get('path', '')
                if old and os.path.exists(old) and os.path.abspath(old).startswith(os.path.abspath(UPLOAD_FOLDER)):
                    os.remove(old)
            except Exception:
                pass
            os.remove(cfg)
    except OSError:
        pass
    return jsonify({"status": "ok"})


@sigma_bp.route("/sigma-line/restore/<market>/<scan_id>", methods=["POST"])
def sigma_restore(market, scan_id):
    market = market.upper()
    if market not in _progress:
        return "bad market", 400
    for e in _load_history(market):
        if e.get('scan_id') == scan_id and os.path.exists(e.get('archive', '')):
            try:
                payload = json.load(open(e['archive']))
                with open(_results_path(market), 'w') as f:
                    json.dump(payload, f)
                return redirect(url_for(f'sigma_line.sigma_{market.lower()}_view', restored=1))
            except Exception:
                break
    return redirect(url_for(f'sigma_line.sigma_{market.lower()}_view'))


EXPORT_COLS = {"signal": "Signal", "symbol": "Symbol", "name": "Company", "sector": "Sector", "trend": "Trend",
               "score": "Score", "price": "Price", "daily_pct": "Daily %", "trigger": "Trigger",
               "trigger_age": "Trigger Age (bars)", "signal_date": "Signal Date",
               "ripple": "Ripple Line", "wave": "Wave Line", "tide": "Tide Line",
               "ripple_state": "Ripple State", "wave_state": "Wave State", "tide_state": "Tide State",
               "bull_line": "Bull Line", "bear_line": "Bear Line", "momentum": "Momentum", "breakout": "Breakout",
               "dot": "Dot", "volume_status": "Volume", "vol_ratio": "Vol 10d/50d",
               "dist_wave": "Pct Above Wave", "dist_tide": "Pct Above Tide", "entry_ref": "Entry Ref",
               "safe_stop": "Safe Stop", "trail_stop": "Trail Stop", "risk_pct": "Risk %",
               "roc": "ROC %", "rs_pct": "RS Percentile", "hh_hl": "HH/HL", "seg_strong": "Short Segments",
               "flags": "Flags"}


def _export_df(stocks, payload, filters=''):
    df = pd.DataFrame(stocks)
    if 'flags' in df.columns:
        df['flags'] = df['flags'].apply(lambda x: "; ".join(x) if isinstance(x, list) else x)
    df = df[[c for c in EXPORT_COLS if c in df.columns]].rename(columns=EXPORT_COLS)
    df.insert(0, "Scan Time", payload.get('time', ''))
    df["Filters"] = filters
    return df


def _export_response(payload, market, tag='', symbols=None, filters='', fmt='csv'):
    stocks = payload.get('all_stocks') or payload.get('stocks', [])
    if symbols:
        want = {s.strip().upper() for s in symbols.split(',') if s.strip()}
        stocks = [s for s in stocks if s['symbol'].upper() in want]
    elif payload.get('stocks') is not None and not request.args.get('scope') == 'all':
        stocks = payload.get('stocks', [])
    if not stocks:
        return "No scan data.", 404
    df = _export_df(stocks, payload, filters)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    base = f"SigmaLine_{market}{tag}_{ts}"
    if fmt == 'xlsx':
        info = pd.DataFrame({"Field": ["Scan time", "Market", "Source", "Timeframe", "Swing sizes", "Price data as of",
                                       "Stocks scanned", "Analysed", "Setups", "Skipped", "Cache hits", "yfinance fetches",
                                       "Filters (this export)"],
                             "Value": [payload.get('time'), market, payload.get('source'), TF_LABEL.get(payload.get('tf'), payload.get('tf')),
                                       json.dumps(payload.get('params')), payload.get('price_data_asof'),
                                       payload.get('scanned_count'), payload.get('analysed_count'), len(payload.get('stocks', [])),
                                       payload.get('skipped_total'), payload.get('cache_hits'), payload.get('yf_fetches'),
                                       filters or 'none (default: all setups)']})
        buf = io.BytesIO()
        with pd.ExcelWriter(buf, engine='openpyxl') as xw:
            df.to_excel(xw, sheet_name='Sigma Line', index=False)
            info.to_excel(xw, sheet_name='Scan info', index=False)
            sk = payload.get('skipped_detail') or []
            if sk:
                pd.DataFrame(sk).rename(columns={'symbol': 'Symbol', 'reason': 'Skip reason'}).to_excel(xw, sheet_name='Skipped', index=False)
        buf.seek(0)
        return send_file(buf, as_attachment=True, download_name=base + ".xlsx",
                         mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    buf = io.BytesIO(df.to_csv(index=False, encoding='utf-8-sig').encode('utf-8-sig'))
    return send_file(buf, as_attachment=True, mimetype='text/csv', download_name=base + ".csv")


def _fmt():
    return 'xlsx' if request.args.get('fmt') == 'xlsx' else 'csv'


@sigma_bp.route("/sigma-line/export/<market>")
def sigma_export(market):
    """CSV / Excel of the current scan: setups by default, ?symbols=A,B for a filtered/selected subset,
    ?scope=all for every analysed stock, ?fmt=xlsx for Excel, ?filters=text is stored in the file."""
    market = market.upper()
    rp = _results_path(market) if market in _progress else ''
    if rp and os.path.exists(rp):
        return _export_response(json.load(open(rp)), market, symbols=request.args.get('symbols', ''),
                                filters=request.args.get('filters', ''), fmt=_fmt())
    return "No scan data.", 404


@sigma_bp.route("/sigma-line/export-history/<market>/<scan_id>")
def sigma_export_history(market, scan_id):
    """CSV / Excel of one of the last 5 saved scans."""
    market = market.upper()
    if market in _progress:
        for e in _load_history(market):
            if e.get('scan_id') == scan_id and os.path.exists(e.get('archive', '')):
                return _export_response(json.load(open(e['archive'])), market, '_' + scan_id, fmt=_fmt())
    return "Scan not found.", 404


@sigma_bp.route("/sigma-line/delete-history/<market>/<scan_id>", methods=["POST"])
def sigma_delete_history(market, scan_id):
    market = market.upper()
    if market not in _progress:
        return "bad market", 400
    hist = _load_history(market)
    keep = []
    for e in hist:
        if e.get('scan_id') == scan_id:
            try:
                if os.path.exists(e.get('archive', '')):
                    os.remove(e['archive'])
            except OSError:
                pass
        else:
            keep.append(e)
    with open(_history_path(market), 'w') as f:
        json.dump(keep, f)
    return redirect(url_for(f'sigma_line.sigma_{market.lower()}_view'))


@sigma_bp.route("/sigma-line/compare/<market>")
def sigma_compare(market):
    """Compare two saved scans (a = older, b = newer, as chosen on the page)."""
    market = market.upper()
    if market not in _progress:
        return "bad market", 400
    ids = [request.args.get('a', ''), request.args.get('b', '')]
    hist = {e['scan_id']: e for e in _load_history(market)}
    if ids[0] == ids[1] or any(i not in hist or not os.path.exists(hist[i].get('archive', '')) for i in ids):
        return redirect(url_for(f'sigma_line.sigma_{market.lower()}_view'))
    ids.sort()                                         # scan ids are timestamps: older first
    pa, pb = (json.load(open(hist[i]['archive'])) for i in ids)
    sa = {s['symbol']: s for s in pa.get('stocks', [])}
    sb = {s['symbol']: s for s in pb.get('stocks', [])}
    new = [sb[k] for k in sb if k not in sa]
    gone = [sa[k] for k in sa if k not in sb]
    changed = [(sa[k], sb[k]) for k in sb if k in sa and sa[k]['signal'] != sb[k]['signal']]
    same = [sb[k] for k in sb if k in sa and sa[k]['signal'] == sb[k]['signal']]
    return render_template('sigma_line_compare.html', market=market, ea=hist[ids[0]], eb=hist[ids[1]],
                           new=new, gone=gone, changed=changed, same=same)


@sigma_bp.route("/sigma-line/guide")
def sigma_guide():
    return render_template('sigma_line_guide.html', pine_code=_pine_code(), params=SL.PARAMS)


PINE_FILE = os.path.join(_PROJECT_ROOT, 'app', 'static', 'downloads', 'SigmaLine_Swing.pine')


def _pine_code():
    try:
        with open(PINE_FILE, encoding='utf-8') as f:
            return f.read()
    except OSError:
        return "// Pine Script file not found."


@sigma_bp.route("/sigma-line/pinescript")
def sigma_pinescript():
    """Download the TradingView Pine Script (paste into the Pine Editor)."""
    if not os.path.exists(PINE_FILE):
        return "Pine Script file not found.", 404
    return send_file(PINE_FILE, as_attachment=True, mimetype='text/plain',
                     download_name='SigmaLine_Swing.pine')


# ── Sigma line chart ─────────────────────────────────────────────────────────

def _chart_symbol(symbol, market):
    s = symbol.strip().upper()
    if market == 'IND' and not s.startswith('^') and not s.endswith('.NS'):
        s += '.NS'
    return s


@sigma_bp.route("/sigma-chart")
def sigma_chart_page():
    market = request.args.get('market', 'IND').upper()
    market = market if market in ('IND', 'US') else 'IND'
    tf = request.args.get('tf', '1d')
    tf = tf if tf in CHART_TF else '1d'
    symbol = (request.args.get('symbol') or ('^NSEI' if market == 'IND' else '^GSPC')).strip()
    return render_template('sigma_line_chart.html', symbol=symbol, market=market, tf=tf,
                           defaults=SL.PARAMS)


def _level_json(lv, start, fmt):
    """Make levels() JSON-friendly; keep only pivots inside the visible window."""
    def pt(p):
        return None if p is None else {"time": fmt(p["time"]), "price": round(p["price"], 2)}
    return {
        "latest_trough": pt(lv["latest_trough"]), "latest_peak": pt(lv["latest_peak"]),
        "support": None if lv["support"] is None else round(lv["support"], 2),
        "resistance": None if lv["resistance"] is None else round(lv["resistance"], 2),
        "pivot_lows": [pt(p) for p in lv["pivot_lows"] if p["i"] >= start],
        "pivot_highs": [pt(p) for p in lv["pivot_highs"] if p["i"] >= start],
    }


RS_WIN = {'1d': (21, 63, 126), '1wk': (4, 13, 26), '1mo': (3, 6, 12), '5d': (4, 13, 26), '25d': (3, 6, 12)}
RS_MA = {'1d': 50, '1wk': 20, '1mo': 10, '5d': 20, '25d': 10}


def _agg_days(df, k):
    """Sequential k-trading-day bars counted from AGG_ANCHOR (the last bar may be partial, like a live
    TradingView bar).  Each bar is dated by its first day.  Returns (frame, array of each bar's last day)."""
    d = df[df.index >= AGG_ANCHOR].dropna(subset=['Close'])
    if d.empty:
        return None, None
    gid = np.arange(len(d)) // k
    g = d.groupby(gid)
    out = pd.DataFrame({'Open': g['Open'].first(), 'High': g['High'].max(),
                        'Low': g['Low'].min(), 'Close': g['Close'].last()})
    if 'Volume' in d.columns:
        out['Volume'] = g['Volume'].sum()
    ends = d.index.to_series().groupby(gid).last().to_numpy()
    out.index = pd.DatetimeIndex(d.index.to_series().groupby(gid).first().to_numpy())
    return out, ends


def _daily_lookback(tf):
    """Calendar days of daily history needed for a chart timeframe."""
    if tf in AGG_DAYS:
        return (pd.Timestamp.today().normalize() - AGG_ANCHOR).days + 30
    return LOOKBACK[tf] + 1100
BENCH_NAME = {'^CRSLDX': 'Nifty 500', '^GSPC': 'S&P 500'}


def _rs_block(market, tf, o, sym):
    """Relative strength of the stock against the market benchmark (Nifty 500 / S&P 500)."""
    bench = BENCH[market]
    out = {"bench": bench, "bench_name": BENCH_NAME.get(bench, bench), "ok": False}
    try:
        agg = tf in AGG_DAYS
        bd, _ = _cache(market).get_price_history_bulk([bench], interval='1d' if agg else tf,
                                                      lookback_days=_daily_lookback(tf))
        bdf = _norm(bd.get(bench))
        if bdf is None or len(bdf) < 30:
            return out
        s = pd.Series(o['close'], index=o['index'])
        if agg:        # benchmark close on the last day of each bar
            b = pd.Series(bdf['Close'].reindex(pd.DatetimeIndex(o['bar_end']), method='ffill').to_numpy(), index=s.index)
        else:
            b = bdf['Close'].reindex(s.index).ffill()
        ok = b.notna()
        s, b = s[ok], b[ok]
        if len(s) < 30:
            return out
        wins = RS_WIN[tf]
        rows = []
        for w in wins:
            if len(s) > w:
                sr = float(s.iloc[-1] / s.iloc[-1 - w] - 1) * 100
                br = float(b.iloc[-1] / b.iloc[-1 - w] - 1) * 100
                rows.append({"bars": w, "stock": round(sr, 1), "bench": round(br, 1), "diff": round(sr - br, 1)})
        ratio = s / b
        ma = ratio.rolling(RS_MA[tf]).mean()
        above = bool(ratio.iloc[-1] > ma.iloc[-1]) if not np.isnan(ma.iloc[-1]) else None
        mid = rows[1] if len(rows) > 1 else (rows[0] if rows else None)
        out.update({"ok": True, "rows": rows, "ratio_above_ma": above,
                    "outperforming": bool(mid and mid["diff"] > 0 and above is not False)})
        # percentile versus the stocks of the last screener scan, if this symbol was in it
        try:
            with open(_results_path(market), encoding='utf-8') as f:
                last = json.load(f)
            key = sym.replace('.NS', '')
            for r in last.get('all_stocks', []):
                if r.get('symbol') == key and r.get('rs_pct') is not None:
                    out["rs_pct"] = r['rs_pct']
                    out["rs_pct_scan"] = last.get('time')
                    break
        except Exception:
            pass
    except Exception as e:
        out["error"] = str(e)
    return out


def _verdict(o, rs):
    """Momentum verdict from the three lines' momentum plus the index comparison."""
    mom = {n: SL.momentum(o, n) for n in SL.LINES}
    bull = sum(1 for n in SL.LINES if mom[n]['state'] == 'Bull')
    strong = sum(1 for n in SL.LINES if mom[n]['label'] == 'Strong bullish')
    beating = bool(rs and rs.get('ok') and rs.get('outperforming'))
    if bull == 3 and strong >= 2 and beating:
        label = 'Good'
    elif bull >= 2 and (strong >= 1 or beating):
        label = 'Mixed'
    else:
        label = 'Weak'
    return {"label": label, "lines_green": bull, "strong": strong, "beating_index": beating}, mom


@sigma_bp.route("/sigma-chart/summary")
def sigma_chart_summary():
    """Compact read for one stock (entry status, stop, risk %, momentum, RS) used by the fast carousel."""
    market = request.args.get('market', 'IND').upper()
    market = {'NSE': 'IND', 'IND': 'IND', 'US': 'US'}.get(market, 'IND')
    tf = '1d'
    sym = _chart_symbol(request.args.get('symbol', ''), market)
    if not sym:
        return jsonify({"error": "symbol required"}), 400
    try:
        data, _ = _cache(market).get_price_history_bulk([sym], interval=tf, lookback_days=LOOKBACK[tf] + 1100)
        df = _norm(data.get(sym))
    except Exception as e:
        return jsonify({"error": f"data error: {e}"}), 500
    if df is None or len(df) < 60:
        return jsonify({"error": f"Not enough price data for {sym}"}), 404
    o = SL.compute(df, tf)
    a = SL.analyse(o) if o else None
    if not a:
        return jsonify({"error": "Could not compute sigma lines"}), 404
    rs = _rs_block(market, tf, o, sym)
    verdict, mom = _verdict(o, rs)
    tr = SL.trades(o, 'wave')
    last = tr[-1] if tr else None
    t = lambda ts: ts.strftime("%Y-%m-%d")
    open_trade = None
    if last and last['open']:
        open_trade = {"entry_time": t(last['entry_time']), "entry": round(last['entry'], 2),
                      "stop": round(last['stop'], 2), "ret_pct": round(last['ret_pct'], 1)}
    red = [n for n in SL.LINES if a[n + '_state'] == 'Bear']
    if open_trade:
        status = "In a long trade"
    elif a['signal'] == 'Fresh Buy':
        status = "Fresh entry signal"
    elif a['signal'] == 'Trending':
        status = "Trending (no fresh trigger)"
    elif a['signal'] == 'Pullback':
        status = "Pullback (tide and wave green, ripple red)"
    elif red:
        status = "No entry: " + ", ".join(red) + " line" + ("s" if len(red) > 1 else "") + " red"
    else:
        status = "All lines green, waiting for a trigger"
    return jsonify({
        "symbol": sym.replace('.NS', ''), "asof": t(o['index'][-1]), "analysis": a, "status": status,
        "momentum": mom, "verdict": verdict, "rs": rs, "open_trade": open_trade,
    })


@sigma_bp.route("/sigma-chart/cashflow")
def sigma_chart_cashflow():
    """Annual operating cash flow vs net profit. Extra info only: never raises, never affects the chart."""
    market = request.args.get('market', 'IND').upper()
    market = market if market in ('IND', 'US') else 'IND'
    sym = _chart_symbol(request.args.get('symbol', ''), market)
    if not sym or sym.startswith('^'):
        return jsonify({"ok": False, "message": "Cash flow is shown for individual stocks only."})
    try:
        from app.services import cashflow_service as CF
        return jsonify({"ok": True, **CF.get_cashflow(sym, market)})
    except Exception as e:
        return jsonify({"ok": False, "message": "Cash flow data is not available for this symbol (" + str(e)[:100] + ")."})


@sigma_bp.route("/sigma-chart/institutions")
def sigma_chart_institutions():
    """FII / DII holding trend (quarterly filings) and bulk / block deals for an NSE stock."""
    market = request.args.get('market', 'IND').upper()
    sym = (request.args.get('symbol') or '').strip()
    if market != 'IND':
        return jsonify({"ok": False, "message": "FII / DII data is available for Indian (NSE) stocks only."})
    if not sym:
        return jsonify({"ok": False, "message": "symbol required"}), 400
    # Extra data only: whatever goes wrong here must never affect the chart, so nothing escapes this route.
    out = {"ok": True, "symbol": sym.upper(), "holding": None, "deals": None, "errors": []}
    try:
        from app.services import institutional_service as INST
        out["symbol"] = INST._clean_symbol(sym)
        try:
            out["holding"] = INST.get_shareholding(sym)
        except Exception as e:
            out["errors"].append("Holding trend unavailable: " + str(e)[:120])
        try:
            out["deals"] = INST.get_deals(sym)
        except Exception as e:
            out["errors"].append("Deals unavailable: " + str(e)[:120])
    except Exception as e:                       # e.g. the service itself failed to import
        out["errors"].append("Institutional data unavailable: " + str(e)[:120])
    return jsonify(out)


@sigma_bp.route("/sigma-chart/data")
def sigma_chart_data():
    market = request.args.get('market', 'IND').upper()
    market = market if market in ('IND', 'US') else 'IND'
    tf = request.args.get('tf', '1d')
    tf = tf if tf in CHART_TF else '1d'
    sym = _chart_symbol(request.args.get('symbol', ''), market)
    if not sym:
        return jsonify({"error": "symbol required"}), 400
    pr = dict(SL.PARAMS[tf])
    for key, arg in (('ripple', 'r'), ('wave', 'w'), ('tide', 't')):
        try:
            v = int(request.args.get(arg, ''))
            if 1 <= v <= 60:
                pr[key] = v
        except ValueError:
            pass
    try:
        data, _ = _cache(market).get_price_history_bulk([sym], interval='1d' if tf in AGG_DAYS else tf,
                                                        lookback_days=_daily_lookback(tf))
        df = _norm(data.get(sym))
    except Exception as e:
        return jsonify({"error": f"data error: {e}"}), 500
    bar_end = None
    if df is not None and tf in AGG_DAYS:
        df = df[~df.index.duplicated()].sort_index()
        df, bar_end = _agg_days(df, AGG_DAYS[tf])
    if df is None or len(df) < (30 if tf == '25d' else 60):
        return jsonify({"error": f"Not enough price data for {sym}"}), 404
    o = SL.compute(df, tf, pr)
    if not o:
        return jsonify({"error": "Could not compute sigma lines"}), 404
    if bar_end is not None:
        o['bar_end'] = bar_end[:len(o['index'])]
    sel = request.args.get('line', 'wave')
    sel = sel if sel in SL.LINES else 'wave'

    def t(ts):
        return ts.strftime("%Y-%m-%d")

    idx = o['index']
    N = len(idx)
    start = 0 if tf == '25d' else max(0, N - 260) if tf == '5d' else max(0, N - (260 if tf == '1d' else 200) * 2)
    out_idx = range(start, N)
    f = lambda a, i: None if np.isnan(a[i]) else round(float(a[i]), 2)
    vol = (df['Volume'].reindex(idx).fillna(0).to_numpy(float) if 'Volume' in df.columns else np.zeros(N))
    bars = [{"time": t(idx[i]), "open": round(float(o['open'][i]), 2), "high": round(float(o['high'][i]), 2),
             "low": round(float(o['low'][i]), 2), "close": round(float(o['close'][i]), 2),
             "volume": int(vol[i])} for i in out_idx]
    lines, states = {}, {}
    for name in SL.LINES:
        lines[name] = [f(o[name], i) for i in out_idx]
        states[name] = [int(o[name + '_state'][i]) for i in out_idx]
    return jsonify({
        "symbol": sym, "tf": tf, "params": pr,
        "bars": bars, "lines": lines, "states": states,
        "bull_line": [f(o['bull_line'], i) for i in out_idx],
        "bear_line": [f(o['bear_line'], i) for i in out_idx],
        "avg_line": [f(o['avg_line'], i) for i in out_idx],
        "blue_dots": [t(idx[i]) for i in out_idx if o['blue_dot'][i]],
        "pink_dots": [t(idx[i]) for i in out_idx if o['pink_dot'][i]],
        "analysis": SL.analyse(o),
        "rs": _rs_block(market, tf, o, sym),
        # Phase A: markers and levels for the chart (only bars inside the visible window)
        "events": [{"time": t(e["time"]), "type": e["type"], "line": e["line"], "price": round(e["price"], 2)}
                   for e in SL.events(o) if e["i"] >= start],
        "momentum": {n: SL.momentum(o, n) for n in SL.LINES},
        "levels": {k: v for k, v in _level_json(SL.levels(o, sel), start, t).items()},
        "trades": [{"entry_time": t(x["entry_time"]), "entry": round(x["entry"], 2),
                    "safe_stop": round(x["safe_stop"], 2), "stop": round(x["stop"], 2),
                    "exit_time": t(x["exit_time"]) if x["exit_time"] is not None else None,
                    "exit": None if x["exit"] is None else round(x["exit"], 2),
                    "open": x["open"], "ret_pct": round(x["ret_pct"], 1)}
                   for x in SL.trades(o, sel) if x["entry_i"] >= start],
        "selected_line": sel,
    })
