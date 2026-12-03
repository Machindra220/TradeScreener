"""
NSE Delivery Data Service — real delivery % from NSE's official bhavcopy.

WHY THIS EXISTS:
  Dhan API, yfinance and most broker APIs do NOT provide delivery % data.
  NSE publishes free daily bhavcopy files that include:
    DELIV_QTY   — deliverable quantity (shares actually delivered, not intraday)
    DELIV_PER   — delivery % = DELIV_QTY / TOTTRDQTY * 100

  High delivery % = genuine investor accumulation (not intraday speculation).
  This is one of the strongest conviction signals for Indian equities.

DATA SOURCE:
  NSE official bhavcopy (equity segment, full delivery data):
  https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_DDMMYYYY.csv

  Published: same trading day, usually available after ~18:00–19:00 IST.
  For scans run before that, we use T-1 data with a clear UI warning.

CACHING:
  SQLite table in data/market_cache/enrichment_cache.db
  TTL: data for a given trade_date is cached permanently (delivery % doesn't change).

FAILURES (graceful):
  - NSE website unreachable → returns status='unavailable' with reason
  - Holiday / file not yet published → returns status='not_published'
  - Column format changed by NSE → returns status='format_changed'
  - Network error → returns status='error'

  None of these break the screener — calling code checks status and shows
  an appropriate UI message instead of crashing.
"""

import os
import sqlite3
import requests
import pandas as pd
from datetime import datetime, date, timedelta
from io import StringIO

_PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
_CACHE_DB     = os.path.join(_PROJECT_ROOT, 'data', 'market_cache', 'enrichment_cache.db')

# NSE requires browser-like headers to avoid 403
_NSE_HEADERS = {
    'User-Agent':      'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                       '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
    'Accept':          'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
    'Accept-Language': 'en-IN,en;q=0.9',
    'Referer':         'https://www.nseindia.com/',
    'Connection':      'keep-alive',
}


class NSEDeliveryService:
    """
    Fetches and caches NSE delivery % from official bhavcopy files.
    All public methods return a result dict — never raise exceptions to callers.
    """

    def __init__(self):
        self._init_db()

    # ── Schema ──────────────────────────────────────────────────────────────

    def _get_conn(self):
        os.makedirs(os.path.dirname(_CACHE_DB), exist_ok=True)
        conn = sqlite3.connect(_CACHE_DB, timeout=30)
        conn.execute("PRAGMA journal_mode=WAL")
        self._ensure_schema(conn)
        return conn

    def _ensure_schema(self, conn):
        conn.execute("""
            CREATE TABLE IF NOT EXISTS nse_delivery (
                symbol    TEXT NOT NULL,
                date      TEXT NOT NULL,
                deliv_qty REAL,
                deliv_pct REAL,
                total_qty REAL,
                fetched_at TEXT,
                PRIMARY KEY (symbol, date)
            )""")
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_nse_del_sym
            ON nse_delivery (symbol, date)""")

    def _init_db(self):
        try:
            with self._get_conn():
                pass
        except Exception as e:
            print(f"[NSEDelivery] DB init warning: {e}")

    # ── Trading day helpers ──────────────────────────────────────────────────

    def _prev_trading_day(self, d: date | None = None) -> date:
        """Last weekday on or before d (default: today)."""
        d = d or date.today()
        while d.weekday() >= 5:
            d -= timedelta(days=1)
        return d

    def _bhav_expected_date(self) -> date:
        """
        Bhavcopy is published after ~18:30 IST on the SAME trading day.
        Before that cutoff, use T-1 data to avoid stale/404 responses.
        """
        now = datetime.now()
        # Using server local time — adjust if server is not IST
        if now.hour >= 19:
            return self._prev_trading_day(date.today())
        else:
            # Before 19:00 — use previous trading day
            return self._prev_trading_day(date.today() - timedelta(days=1))

    # ── Cache ────────────────────────────────────────────────────────────────

    def _get_cached_for_date(self, symbols: list[str], trade_date: date) -> dict:
        ds = trade_date.isoformat()
        if not symbols:
            return {}
        try:
            with self._get_conn() as conn:
                placeholders = ','.join('?' * len(symbols))
                rows = conn.execute(f"""
                    SELECT symbol, deliv_qty, deliv_pct, total_qty, fetched_at
                    FROM nse_delivery
                    WHERE date=? AND symbol IN ({placeholders})
                """, [ds] + [s.upper() for s in symbols]).fetchall()
        except Exception:
            return {}
        return {r[0]: {'deliv_qty': r[1], 'deliv_pct': r[2],
                       'total_qty': r[3], 'fetched_at': r[4]}
                for r in rows}

    def _store_batch(self, rows: list[tuple]):
        """rows: (symbol, date_str, deliv_qty, deliv_pct, total_qty)"""
        now = datetime.now().isoformat()
        try:
            with self._get_conn() as conn:
                conn.executemany("""
                    INSERT OR REPLACE INTO nse_delivery
                    (symbol, date, deliv_qty, deliv_pct, total_qty, fetched_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                """, [(r[0], r[1], r[2], r[3], r[4], now) for r in rows])
        except Exception as e:
            print(f"[NSEDelivery] Cache write error: {e}")

    # ── Bhavcopy download ────────────────────────────────────────────────────

    def _download_bhav(self, trade_date: date) -> pd.DataFrame | None:
        """
        Download NSE bhavcopy for given trade_date.
        Returns DataFrame or None if file not available (holiday / not yet published).
        """
        ds  = trade_date.strftime("%d%m%Y")
        url = (f"https://nsearchives.nseindia.com/products/content/"
               f"sec_bhavdata_full_{ds}.csv")
        session = requests.Session()
        # Get a session cookie first (NSE rejects cookie-less requests)
        try:
            session.get("https://www.nseindia.com", headers=_NSE_HEADERS, timeout=10)
        except Exception:
            pass  # proceed anyway — sometimes works without cookie

        try:
            r = session.get(url, headers=_NSE_HEADERS, timeout=25)
            if r.status_code == 404:
                return None   # holiday or file not yet published
            r.raise_for_status()
            df = pd.read_csv(StringIO(r.text))
            df.columns = [c.strip() for c in df.columns]
            return df
        except requests.exceptions.ConnectionError:
            raise ConnectionError("NSE website unreachable — check your internet connection")
        except requests.exceptions.Timeout:
            raise TimeoutError("NSE website timed out — try again later")
        except Exception as e:
            raise RuntimeError(f"NSE bhavcopy download error: {e}")

    def _parse_bhav(self, df: pd.DataFrame, symbols: list[str]) -> tuple[dict, str | None]:
        """
        Parse bhavcopy DataFrame, extract delivery data for requested symbols.
        Returns (data_dict, error_or_None).
        """
        col_upper = {c.upper().strip(): c for c in df.columns}

        sym_col  = col_upper.get('SYMBOL') or col_upper.get(' SYMBOL')
        dqty_col = col_upper.get('DELIV_QTY')
        dpct_col = col_upper.get('DELIV_PER')
        tqty_col = col_upper.get('TOTTRDQTY') or col_upper.get('TTL_TRD_QNTY')

        if not sym_col:
            return {}, f"Column SYMBOL not found in bhavcopy. Columns: {list(df.columns[:8])}"
        if not dqty_col or not dpct_col:
            return {}, (f"Delivery columns missing (DELIV_QTY / DELIV_PER). "
                        f"NSE may have changed the format. Columns: {list(df.columns[:8])}")

        df[sym_col] = df[sym_col].astype(str).str.strip().str.upper()
        sym_set     = {s.upper() for s in symbols}
        df_sub      = df[df[sym_col].isin(sym_set)]

        data = {}
        for _, row in df_sub.iterrows():
            sym = row[sym_col]
            try:
                dqty = float(row[dqty_col]) if dqty_col else None
                dpct = float(row[dpct_col]) if dpct_col else None
                tqty = float(row[tqty_col]) if tqty_col else None
                data[sym] = {'deliv_qty': dqty, 'deliv_pct': dpct, 'total_qty': tqty}
            except (ValueError, TypeError):
                pass
        return data, None

    # ── Public API ───────────────────────────────────────────────────────────

    def get_delivery_data(self, symbols: list[str]) -> dict:
        """
        Get NSE delivery % for a list of symbols (clean NSE symbols, no .NS).

        Returns:
            {
              'data': {
                'SYMBOL': {'deliv_pct': float, 'deliv_qty': float, 'total_qty': float}
              },
              'trade_date':  'YYYY-MM-DD' | None,
              'status':      'ok' | 'stale' | 'not_published' | 'unavailable' | 'error',
              'days_old':    int | None,
              'reason':      str   # always set — shown in the UI
            }
        """
        if not symbols:
            return {'data': {}, 'trade_date': None, 'status': 'ok',
                    'days_old': 0, 'reason': 'No symbols requested'}

        symbols_upper = [s.upper() for s in symbols]
        expected_date = self._bhav_expected_date()

        # --- Check cache for expected date ---
        cached = self._get_cached_for_date(symbols_upper, expected_date)
        if len(cached) >= len(symbols_upper) * 0.8:   # 80% hit = good enough
            days_old = (date.today() - expected_date).days
            return {
                'data':       {s: {'deliv_pct': v['deliv_pct'], 'deliv_qty': v['deliv_qty'],
                                   'total_qty': v['total_qty']} for s, v in cached.items()},
                'trade_date': expected_date.isoformat(),
                'status':     'ok' if days_old <= 1 else 'stale',
                'days_old':   days_old,
                'reason':     (f'NSE bhavcopy cached — {expected_date.isoformat()}'
                               + ('' if days_old == 0 else f' ({days_old}d old, today\'s not yet published)'))
            }

        # --- Download bhavcopy (try up to 3 past trading days) ---
        bhav_df    = None
        actual_date = None
        last_error  = None

        for attempt in range(3):
            try_date = self._prev_trading_day(expected_date - timedelta(days=attempt))
            try:
                bhav_df = self._download_bhav(try_date)
                if bhav_df is not None:
                    actual_date = try_date
                    break
                # None = 404 (holiday/not published yet) → try previous day
            except (ConnectionError, TimeoutError) as e:
                last_error = str(e)
                break   # network issue — no point retrying different dates
            except Exception as e:
                last_error = str(e)

        if bhav_df is None:
            if last_error:
                return {'data': {}, 'trade_date': None, 'status': 'error',
                        'days_old': None,
                        'reason': f'NSE bhavcopy download failed — {last_error}. '
                                  f'Delivery % not available. yfinance volume data shown instead.'}
            return {'data': {}, 'trade_date': None, 'status': 'not_published',
                    'days_old': None,
                    'reason': ("NSE bhavcopy not yet published for recent trading days "
                               "(usually available after 19:00 IST). "
                               "Delivery % not available. yfinance volume data shown instead.")}

        # --- Parse ---
        data, parse_err = self._parse_bhav(bhav_df, symbols_upper)
        if parse_err:
            return {'data': {}, 'trade_date': actual_date.isoformat(), 'status': 'error',
                    'days_old': None,
                    'reason': f'NSE bhavcopy format issue — {parse_err}. '
                              f'Delivery % not available. yfinance volume data shown instead.'}

        # --- Cache results ---
        store_rows = [(sym, actual_date.isoformat(), v['deliv_qty'], v['deliv_pct'], v['total_qty'])
                      for sym, v in data.items()]
        if store_rows:
            self._store_batch(store_rows)

        days_old = (date.today() - actual_date).days
        status   = 'ok' if days_old == 0 else 'stale'
        reason   = (f'NSE bhavcopy — {actual_date.isoformat()} (today)'
                    if days_old == 0
                    else f'NSE bhavcopy — {actual_date.isoformat()} '
                         f'({days_old}d old — today\'s not yet published, usually after 19:00 IST)')

        return {
            'data':       data,
            'trade_date': actual_date.isoformat(),
            'status':     status,
            'days_old':   days_old,
            'reason':     reason
        }


# Module-level singleton
nse_delivery_service = NSEDeliveryService()
