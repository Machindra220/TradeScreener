"""
app/services/minervini_trend_template_screener.py

Minervini Trend Template screener — CACHE-FIRST implementation.

The original version called yf.download() or yf.Ticker().history() per symbol
inside screen_universe(), causing 500 individual yfinance network calls and
frequent 429 rate-limit errors on a Nifty 500 scan.

This rewrite splits the work into two layers:

  screen_universe(symbols, benchmark_symbol, progress_callback)
      ↳ Public API — unchanged signature so minervini_ind_screener.py needs
        NO modification. Internally it now calls ind_cache.get_price_history_bulk()
        for a single bulk fetch before any per-symbol work begins, then delegates
        to _screen_from_cache() for the actual indicator calculations.

  screen_universe_with_data(symbols, price_data, bench_close, progress_callback)
      ↳ Optional lower-level entry point if the route already has the bulk
        DataFrames (e.g. it shares a cache fetch with another screener running
        in the same request). Skips the cache call entirely.

  _screen_symbol(symbol, df, bench_close)
      ↳ Pure calculation — NO network I/O. Receives a pre-fetched DataFrame,
        computes all Minervini Trend Template conditions plus RS Rating, and
        returns a result dict matching the HTML contract exactly.

Output schema (one dict per qualifying symbol):
    symbol, price,
    sma_50, sma_150, sma_200,
    week52_low, week52_high,
    pct_above_52w_low, pct_below_52w_high,
    ma_alignment_pass, ma_slope_pass, boundary_pass,
    rs_raw_score, rs_rating, rs_pass,
    fundamentals_pass,   ← always True (no fundamental data needed)
    passes_all           ← True only when ALL five conditions pass
"""

import numpy as np
import pandas as pd

# ── shared IND SQLite cache ────────────────────────────────────────────────
from app.services.market_data_cache import ind_cache, latest_bar_date

# ── Minervini Trend Template thresholds ───────────────────────────────────
# All five conditions must be True for passes_all = True.
#
# Condition 1 (ma_alignment_pass):
#   price > SMA50 > SMA150 > SMA200
#
# Condition 2 (ma_slope_pass):
#   SMA150 > SMA200  AND  SMA200 today > SMA200 ~1 month ago (rising)
#
# Condition 3 (boundary_pass):
#   price ≥ 52W low × 1.30  (at least 30% above the 52-week low)
#   price ≥ 52W high × 0.75 (within 25% of the 52-week high)
#
# Condition 4 (rs_pass):
#   RS Rating ≥ 70  (computed as a percentile within the scanned universe)
#
# Condition 5 (fundamentals_pass):
#   Always True — we don't fetch fundamental data to avoid extra API calls.
#   Set to False here and override in screen_universe() if you add EPS data.

MA_SLOPE_LOOKBACK = 22        # sessions (~1 month) for "SMA200 rising" check (Minervini: at least 1 month)
MIN_ABOVE_52W_LOW = 1.30      # Minervini: at least 30% above the 52-week low
MAX_BELOW_52W_HIGH = 0.75     # Minervini: within 25% of the 52-week high
RS_WINDOW         = 252       # RS = relative return over the last 252 sessions (12 months), same as TechFund / VCP
RS_PASS_THRESHOLD = 70        # RS Rating percentile minimum
LOOKBACK_DAYS     = 500       # cache lookback — enough for 252-session SMA200 + margin

_noop = lambda *_: None       # default no-op progress callback



# ── SEPA entry-point helpers (pure) ────────────────────────────────────────
BASE_DAYS        = 60      # ~12 weeks: the base we measure
SEG_DAYS         = 15      # 4 segments of 15 sessions to see contraction
TIGHT_PCT        = 10.0    # last segment range ≤ 10% = tight
BUY_ZONE_PCT     = 3.0     # within 3% below the pivot
WATCH_PCT        = 10.0    # within 10% below the pivot
EXTENDED_PCT     = 5.0     # more than 5% above the pivot = chasing
BREAKOUT_VOL     = 1.4     # breakout volume ≥ 140% of 50-day average
DRYUP_RATIO      = 0.85    # 10-day avg volume ≤ 85% of 50-day avg
MAX_STOP_PCT     = 8.0     # Minervini: never risk more than ~8%


def _get_series(df, symbol, name):
    """Return df[name] for this symbol (handles MultiIndex and flat columns) or None."""
    try:
        if isinstance(df.columns, pd.MultiIndex):
            for cand in (symbol, symbol.replace('.NS', '')):
                try:
                    return df[name][cand]
                except (KeyError, TypeError):
                    pass
                try:
                    return df.xs(cand, level=1, axis=1)[name]
                except Exception:
                    pass
            return None
        return df[name] if name in df.columns else None
    except Exception:
        return None


def _seg_range_pct(high, low):
    hi, lo = float(high.max()), float(low.min())
    return round((hi - lo) / hi * 100, 2) if hi > 0 else 0.0


MIN_TT_SCORE = 6   # list only stocks meeting at least 6 of the 8 Trend Template criteria


def keep_quality(records):
    """Drop stocks below MIN_TT_SCORE. Older results without tt_score keep only full passers."""
    out = []
    for s in records:
        score = s.get('tt_score')
        if score is None:
            score = 8 if s.get('passes_all') else -1
        if score >= MIN_TT_SCORE:
            out.append(s)
    return out


def setup_metrics(close, high, low, volume):
    """
    Pivot / volatility-contraction / volume / stop metrics from the latest ~60 sessions.
    Approximation of Minervini's VCP: four consecutive 15-session windows whose price
    ranges shrink, with a tight last window and quiet volume.
    Returns {} when there is not enough data.
    """
    n = len(close)
    if n < BASE_DAYS + 1 or high is None or low is None:
        return {}
    price = float(close.iloc[-1])
    high = high.reindex(close.index).ffill()
    low = low.reindex(close.index).ffill()
    if high.isna().iloc[-BASE_DAYS:].any() or low.isna().iloc[-BASE_DAYS:].any():
        return {}

    pivot = float(high.iloc[-(BASE_DAYS + 1):-1].max())          # highest high of the base, excl. today
    pct_to_pivot = round((pivot / price - 1) * 100, 2)           # + = below pivot, - = above

    ranges = []
    for k in range(4):
        a = -BASE_DAYS + k * SEG_DAYS
        b = a + SEG_DAYS
        hs = high.iloc[a:b] if b < 0 else high.iloc[a:]
        ls = low.iloc[a:b] if b < 0 else low.iloc[a:]
        ranges.append(_seg_range_pct(hs, ls))
    steps = sum(1 for i in range(3) if ranges[i + 1] < ranges[i])
    vcp = bool(steps >= 2 and ranges[3] <= TIGHT_PCT and ranges[3] < ranges[0])
    base_depth = _seg_range_pct(high.iloc[-BASE_DAYS:], low.iloc[-BASE_DAYS:])

    vol_ratio = vol_dry = None
    vol_dryup = False
    if volume is not None:
        v = volume.reindex(close.index).fillna(0)
        avg50 = float(v.iloc[-51:-1].mean()) if len(v) > 51 else float(v.mean())
        avg10 = float(v.iloc[-10:].mean())
        if avg50 > 0:
            vol_ratio = round(float(v.iloc[-1]) / avg50, 2)
            vol_dry = round(avg10 / avg50, 2)
            vol_dryup = bool(vol_dry <= DRYUP_RATIO)

    above = price > pivot
    if above:
        ext = (price / pivot - 1) * 100
        if ext > EXTENDED_PCT:
            status = "Extended"
        elif vol_ratio is not None and vol_ratio >= BREAKOUT_VOL:
            status = "Breakout"
        else:
            status = "Watch"
    elif pct_to_pivot <= BUY_ZONE_PCT and vcp:
        status = "Buy Zone"
    elif pct_to_pivot <= WATCH_PCT:
        status = "Watch"
    else:
        status = ""

    entry = round(price if status in ("Breakout", "Extended") else pivot * 1.001, 2)
    swing_low = float(low.iloc[-SEG_DAYS:].min())
    stop_swing = swing_low * 0.995
    stop_cap = entry * (1 - MAX_STOP_PCT / 100)
    stop = round(max(stop_swing, stop_cap), 2)
    stop_basis = "base low" if stop_swing >= stop_cap else "8% cap"
    risk_pct = round((entry - stop) / entry * 100, 2) if entry > stop > 0 else None
    target_3r = round(entry + 3 * (entry - stop), 2) if risk_pct else None

    return {
        "pivot": round(pivot, 2), "pct_to_pivot": pct_to_pivot,
        "base_depth_pct": base_depth, "contraction_ranges": ranges, "contraction_steps": steps,
        "vcp": vcp, "vol_ratio": vol_ratio, "vol_dry_ratio": vol_dry, "vol_dryup": vol_dryup,
        "setup": status, "entry": entry, "stop": stop, "stop_basis": stop_basis,
        "risk_pct": risk_pct, "target_3r": target_3r,
    }


def market_trend(bench_close):
    """Is the broad market in a Stage-2 type uptrend? Used as a page banner, not a per-stock filter."""
    try:
        c = bench_close.dropna()
        if len(c) < 200:
            return {}
        p = float(c.iloc[-1]); s50 = float(c.rolling(50).mean().iloc[-1]); s200 = float(c.rolling(200).mean().iloc[-1])
        if p > s50 and p > s200:
            state = "Uptrend"
        elif p > s200:
            state = "Pullback"
        else:
            state = "Downtrend"
        return {"state": state, "pct_vs_50": round((p / s50 - 1) * 100, 1),
                "pct_vs_200": round((p / s200 - 1) * 100, 1)}
    except Exception:
        return {}


# ── per-symbol calculation (pure, no I/O) ─────────────────────────────────

def _screen_symbol(symbol: str, df: pd.DataFrame, bench_close: pd.Series) -> dict | None:
    """
    Apply all Minervini Trend Template conditions to a single pre-fetched
    DataFrame.  Returns a result dict or None if the symbol should be skipped
    (insufficient data, bad data, etc.).

    Parameters
    ----------
    symbol      : yfinance ticker string (e.g. "RELIANCE.NS")
    df          : OHLCV DataFrame from ind_cache — must have a 'Close' column
    bench_close : benchmark Close series (e.g. ^CRSLDX) aligned to trading dates
    """
    try:
        if df is None or df.empty:
            return None

        # ── Use _normalise_df helper pattern from other cache-aware screeners
        # Handle both simple-string and MultiIndex column formats (Memory #8).
        if isinstance(df.columns, pd.MultiIndex):
            # MultiIndex: (field, ticker) — extract the ticker level
            try:
                close = df['Close'][symbol].dropna()
            except (KeyError, TypeError):
                # Try xs approach
                try:
                    close = df.xs(symbol, level=1, axis=1)['Close'].dropna()
                except Exception:
                    return None
        else:
            close = df['Close'].dropna()

        if len(close) < 252:           # need a full year for 52W stats + SMA200
            return None

        current_price = float(close.iloc[-1])
        if current_price <= 0:
            return None

        # ── Volume liquidity filter — skip illiquid stocks (20-day avg vol < 50k)
        try:
            vol_col = None
            if 'Volume' in df.columns:
                vol_col = df['Volume']
            elif isinstance(df.columns, pd.MultiIndex):
                for _cand in [symbol, symbol.replace('.NS', '')]:
                    try:
                        vol_col = df.xs(_cand, axis=1, level=1)['Volume']
                        break
                    except (KeyError, TypeError):
                        pass
            if vol_col is not None:
                avg_vol_20 = float(vol_col.tail(20).mean())
                if avg_vol_20 < 50_000:
                    return None
        except Exception:
            pass   # if volume unavailable don't skip

        # ── Moving averages ───────────────────────────────────────────────
        sma_50  = float(close.rolling(50).mean().iloc[-1])
        sma_150 = float(close.rolling(150).mean().iloc[-1])
        sma_200 = float(close.rolling(200).mean().iloc[-1])
        sma_200_month_ago = float(close.rolling(200).mean().iloc[-(MA_SLOPE_LOOKBACK + 1)])

        if any(np.isnan(v) for v in [sma_50, sma_150, sma_200, sma_200_month_ago]):
            return None

        # Condition 1: MA alignment — price > SMA50 > SMA150 > SMA200
        ma_alignment_pass = bool(
            current_price > sma_50 > sma_150 > sma_200
        )

        # Condition 2: MA slope — SMA150 > SMA200 AND SMA200 is rising
        ma_slope_pass = bool(
            sma_150 > sma_200 and sma_200 > sma_200_month_ago
        )

        # ── 52-week range ─────────────────────────────────────────────────
        week52_low  = float(close.iloc[-252:].min())
        week52_high = float(close.iloc[-252:].max())

        pct_above_52w_low  = round((current_price / week52_low  - 1) * 100, 2) if week52_low  > 0 else 0.0
        pct_below_52w_high = round((1 - current_price / week52_high) * 100, 2) if week52_high > 0 else 0.0

        # Condition 3: price ≥ 30% above 52W low AND within 25% of 52W high
        boundary_pass = bool(
            current_price >= week52_low * MIN_ABOVE_52W_LOW and
            current_price >= week52_high * MAX_BELOW_52W_HIGH
        )

        # ── Relative Strength raw score ───────────────────────────────────
        # Ratio-of-relatives vs benchmark (Memory #1 — never simple subtraction)
        # ffill fills weekend/holiday gaps; bfill handles any leading NaN so a
        # single gap anywhere doesn't silently zero the score for the whole run.
        rs_close      = close.iloc[-RS_WINDOW:]          # last 12 months only, not the whole cached history
        bench_aligned = bench_close.reindex(rs_close.index).ffill().bfill()
        rs_raw_score  = 0.0

        b_start = bench_aligned.iloc[0]  if len(bench_aligned) > 0 else float("nan")
        b_end   = bench_aligned.iloc[-1] if len(bench_aligned) > 0 else float("nan")
        if (len(bench_aligned) >= 252
                and pd.notna(b_start) and pd.notna(b_end)
                and b_start > 0):
            stock_ret = (float(rs_close.iloc[-1]) / float(rs_close.iloc[0])) - 1
            bench_ret = (b_end / b_start) - 1
            if (1 + bench_ret) != 0:
                rs_raw_score = float(((1 + stock_ret) / (1 + bench_ret)) - 1)

        # Individual Trend Template criteria (1-7 are price based; 8 = RS, added after ranking)
        tt = [
            current_price > sma_150 and current_price > sma_200,     # 1 price above 150 & 200
            sma_150 > sma_200,                                       # 2
            sma_200 > sma_200_month_ago,                             # 3 200-day rising
            sma_50 > sma_150 and sma_50 > sma_200,                   # 4
            current_price > sma_50,                                  # 5
            current_price >= week52_low * MIN_ABOVE_52W_LOW,         # 6 ≥30% above low
            current_price >= week52_high * MAX_BELOW_52W_HIGH,       # 7 within 25% of high
        ]
        setup = setup_metrics(close, _get_series(df, symbol, 'High'), _get_series(df, symbol, 'Low'),
                              _get_series(df, symbol, 'Volume'))

        return {
            **setup,
            "tt_price_score":    int(sum(bool(x) for x in tt)),
            "symbol":            symbol,
            "price":             round(current_price, 2),
            "sma_50":            round(sma_50, 2),
            "sma_150":           round(sma_150, 2),
            "sma_200":           round(sma_200, 2),
            "week52_low":        round(week52_low, 2),
            "week52_high":       round(week52_high, 2),
            "pct_above_52w_low": pct_above_52w_low,
            "pct_below_52w_high": pct_below_52w_high,
            "ma_alignment_pass": ma_alignment_pass,
            "ma_slope_pass":     ma_slope_pass,
            "boundary_pass":     boundary_pass,
            "rs_raw_score":      rs_raw_score,
            "rs_rating":         0,    # filled in after percentile ranking below
            "rs_pass":           False, # filled in after percentile ranking
            "fundamentals_pass": True,  # no fundamental filter — always passes
            "passes_all":        False, # filled in after RS percentile is computed
        }

    except Exception as e:
        print(f"  [Minervini] Error screening {symbol}: {e}")
        return None


# ── percentile ranking + final pass/fail ──────────────────────────────────

def _rank_and_finalise(raw_results: list[dict]) -> pd.DataFrame:
    """
    Given a list of raw result dicts from _screen_symbol(), compute the RS
    Rating percentile within the scanned universe, apply the RS threshold,
    and set passes_all.
    """
    if not raw_results:
        return pd.DataFrame()

    df = pd.DataFrame(raw_results)
    df["rs_raw_score"] = pd.to_numeric(df["rs_raw_score"], errors="coerce").fillna(0.0)

    # RS Rating = percentile rank within this scan's universe (1-99 scale)
    df["rs_rating"] = (
        df["rs_raw_score"]
        .rank(pct=True)
        .mul(98)           # scale to 1-99 range
        .add(1)
        .round(0)
        .clip(1, 99)
        .astype(int)
    )

    df["rs_pass"] = df["rs_rating"] >= RS_PASS_THRESHOLD
    df["tt_score"] = df["tt_price_score"] + df["rs_pass"].astype(int)     # 0-8 criteria met

    df["passes_all"] = (
        df["ma_alignment_pass"] &
        df["ma_slope_pass"]     &
        df["boundary_pass"]     &
        df["rs_pass"]           &
        df["fundamentals_pass"]
    )

    return df


# ── public entry points ───────────────────────────────────────────────────

def screen_universe_with_data(
    symbols:           list[str],
    price_data:        dict,          # {symbol: DataFrame} from bulk cache fetch
    bench_close:       pd.Series,
    progress_callback  = None,
) -> pd.DataFrame:
    """
    Screen `symbols` using pre-fetched DataFrames — no network I/O.

    Parameters
    ----------
    symbols           : list of yfinance ticker strings (e.g. ["RELIANCE.NS", …])
    price_data        : dict mapping each symbol to its OHLCV DataFrame
    bench_close       : benchmark Close series (^CRSLDX or ^NSEI fallback)
    progress_callback : optional fn(index, total, symbol) called per symbol

    Returns
    -------
    pd.DataFrame with all output columns; may be empty if nothing passes.
    """
    callback = progress_callback or _noop
    total    = len(symbols)
    raw      = []

    for i, sym in enumerate(symbols):
        callback(i, total, sym)
        df     = price_data.get(sym)
        result = _screen_symbol(sym, df, bench_close)
        if result:
            raw.append(result)

    callback(total, total, "")
    return _rank_and_finalise(raw)


def screen_universe(
    symbols:           list[str],
    benchmark_symbol:  str  = "^CRSLDX",
    progress_callback       = None,
) -> pd.DataFrame:
    """
    Original public API — unchanged signature.

    Now routes ALL data fetching through ind_cache (single bulk call) instead
    of per-symbol yfinance calls. This eliminates 500 individual HTTP requests
    on a full Nifty 500 scan and re-uses any data already in the SQLite cache.

    Cache source log printed to terminal (Memory #13).
    """
    callback = progress_callback or _noop
    total    = len(symbols)

    # ── Step 1: fetch benchmark ONCE via shared cache ─────────────────────
    callback(0, total, benchmark_symbol)
    bench_data, _ = ind_cache.get_price_history_bulk(
        [benchmark_symbol], interval="1d", lookback_days=LOOKBACK_DAYS
    )
    bench_df    = bench_data.get(benchmark_symbol)
    bench_close = bench_df["Close"].dropna() if (bench_df is not None and not bench_df.empty) else None

    # Fallback: ^NSEI if ^CRSLDX unavailable
    if bench_close is None or len(bench_close) < 252:
        print(f"[Minervini] {benchmark_symbol} unavailable — trying ^NSEI fallback")
        fb_data, _ = ind_cache.get_price_history_bulk(
            ["^NSEI"], interval="1d", lookback_days=LOOKBACK_DAYS
        )
        fb_df = fb_data.get("^NSEI")
        if fb_df is not None and not fb_df.empty:
            bench_close = fb_df["Close"].dropna()
        else:
            print("[Minervini] Both benchmarks unavailable — RS will be 0 for all")
            bench_close = pd.Series(dtype=float)

    # ── Step 2: bulk-fetch all symbols via shared cache (Memory #8) ───────
    # Progress callback wired through the cache call so the button fill moves
    # during the network phase (not just after it completes).
    def _cache_progress(i, t, sym):
        callback(i, t, sym)

    price_data, fetch_report = ind_cache.get_price_history_bulk(
        symbols,
        interval      = "1d",
        lookback_days = LOOKBACK_DAYS,
        progress_callback = _cache_progress,
    )

    # ── Terminal cache source log (Memory #13) ────────────────────────────
    _n  = len(symbols)
    _ch = fetch_report.get("from_cache", 0)
    _yf = fetch_report.get("fetched",    0)
    _fl = fetch_report.get("failed",     [])
    sep = "=" * 55
    print(f"\n{sep}")
    print(f"  [CACHE] Minervini IND — {benchmark_symbol}")
    print(f"{sep}")
    print(f"  Total  : {_n}")
    print(f"  Cache  : {_ch} ({round(_ch / _n * 100) if _n else 0}%)  ← no yfinance call")
    print(f"  Fetched: {_yf} ({round(_yf / _n * 100) if _n else 0}%)  ← yfinance + DB updated")
    print(f"  Failed : {len(_fl)}")
    if _fl:
        extra = f" …+{len(_fl) - 10} more" if len(_fl) > 10 else ""
        print(f"  Symbols: {', '.join(_fl[:10])}{extra}")
    print(f"  As of  : {latest_bar_date(price_data)}")
    print(f"{sep}\n")

    # ── Step 3: per-symbol screening (pure calculation, no I/O) ──────────
    results_df = screen_universe_with_data(
        symbols,
        price_data,
        bench_close,
        progress_callback = callback,
    )

    # Return DataFrame + fetch stats so the route can surface
    # cache_hits / yf_fetches / price_data_asof to the template
    # (Memory #13 -- show 💾 Cache badge and Price Data As Of).
    fetch_stats = {
        'cache_hits':      _ch,
        'yf_fetches':      _yf,
        'stale_count':     len(_fl),
        'stale_sample':    _fl[:10],
        'price_data_asof': latest_bar_date(price_data),
        'market_trend':    market_trend(bench_close),
    }
    return results_df, fetch_stats