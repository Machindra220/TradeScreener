"""
Regression tests for the Sigma Line engine (app/services/sigma_line.py).

Run:  .venv/Scripts/python.exe -m pytest tests/test_sigma_line.py -q

The sigma line formula is not published, so these tests pin down the *documented rules* the engine
must keep obeying (breakout flips, fakeouts, dots, gap-up entry, stops) and the engineering rules
that make it safe to trade from (no look-ahead / no repainting, mirror symmetry).
"""
import os
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.services import sigma_line as SL  # noqa: E402


# ───────────────────────────── helpers ─────────────────────────────

def frame(close, spread=0.6):
    close = np.asarray(close, float)
    op = np.concatenate([[close[0]], close[:-1]])
    idx = pd.bdate_range("2020-01-01", periods=len(close))
    return pd.DataFrame({"Open": op, "High": np.maximum(op, close) + spread,
                         "Low": np.minimum(op, close) - spread, "Close": close}, index=idx)


def walk(seed=1, n=400, drift=0.0, vol=1.2):
    rng = np.random.default_rng(seed)
    return 100 + np.cumsum(rng.normal(drift, vol, n))


def zigzag(points, per_leg=25):
    """Piece-wise linear path through the given turning prices, with a small saw-tooth."""
    out = []
    for a, b in zip(points[:-1], points[1:]):
        leg = np.linspace(a, b, per_leg, endpoint=False)
        saw = np.where(np.arange(per_leg) % 4 == 3, -0.6 * np.sign(b - a), 0.0)
        out.extend(leg + saw)
    out.append(points[-1])
    return np.array(out)


def fake_o(close, high, low, open_, wave, wave_state, **extra):
    """Hand-made engine output for event / trade unit tests."""
    N = len(close)
    o = {"index": pd.bdate_range("2021-01-01", periods=N), "close": np.array(close, float),
         "high": np.array(high, float), "low": np.array(low, float), "open": np.array(open_, float),
         "wave": np.array(wave, float), "wave_state": np.array(wave_state, int),
         "wave_flip": np.zeros(N, int), "wave_settle": np.zeros(N, int),
         "blue_dot": np.zeros(N, bool), "pink_dot": np.zeros(N, bool),
         "all_bull": np.ones(N, bool), "all_bear": np.zeros(N, bool)}
    for k in ("ripple", "tide"):
        o[k] = o["wave"].copy()
        o[k + "_state"] = o["wave_state"].copy()
        o[k + "_flip"] = np.zeros(N, int)
        o[k + "_settle"] = np.zeros(N, int)
    o.update(extra)
    return o


# ───────────────────────── engine: structure ─────────────────────────

def test_5d_25d_bars_are_consecutive_trading_days_from_the_anchor():
    from app.routes import sigma_line_screener as R
    idx = pd.bdate_range("2014-01-01", periods=62)
    df = pd.DataFrame({"Open": np.arange(62.0), "High": np.arange(62.0) + 2, "Low": np.arange(62.0) - 1,
                       "Close": np.arange(62.0) + 1, "Volume": np.ones(62)}, index=idx)
    out, ends = R._agg_days(df, 5)
    assert len(out) == 13 and ends[0] == idx[4] and out.index[1] == idx[5]
    assert out["Open"].iloc[0] == 0 and out["Close"].iloc[0] == 5 and out["High"].iloc[0] == 6
    assert out["Low"].iloc[0] == -1 and out["Volume"].iloc[0] == 5
    assert out["Volume"].iloc[-1] == 2            # last bar is partial (62 = 12 * 5 + 2)
    assert len(R._agg_days(df, 25)[0]) == 3
    assert SL.compute(out, "5d") is None or SL.compute(out, "5d")["params"] == SL.PARAMS["5d"]


def test_lines_are_nan_only_in_warmup_and_states_are_binary():
    o = SL.compute(frame(walk()), "1d")
    for name, n in SL.PARAMS["1d"].items():
        ln, st = o[name], o[name + "_state"]
        w = o["left"][name] + n                      # warm-up = bars on the left + bars on the right
        assert np.isnan(ln[:w]).all()
        assert not np.isnan(ln[w:]).any()
        assert set(np.unique(st[w:])) <= {-1, 1}


def test_daily_ripple_and_tide_use_one_bar_on_the_left():
    o = SL.compute(frame(walk()), "1d")
    assert o["left"] == {"ripple": 1, "wave": 3, "tide": 1}
    assert SL.PARAMS["1d"]["tide"] == 6


def test_nifty_calibration_levels_if_cached_data_present():
    """The author's published Nifty values on 22/23-Nov-2022: ripple/wave/tide levels."""
    import os, pandas as pd
    p = os.environ.get("SIGMA_NIFTY_PKL")
    if not p or not os.path.exists(p):
        return
    d = pd.read_pickle(p)
    o = SL.compute(d, "1d")
    assert abs(o["wave"][-1] - 17969.4) < 0.5 and abs(o["tide"][-1] - 17969.4) < 0.5


def test_bull_line_is_mean_of_three_lines_only_when_all_agree():
    o = SL.compute(frame(walk(seed=3)), "1d")
    mean3 = np.mean([o[n] for n in SL.LINES], axis=0)
    m = o["all_bull"]
    assert m.any()
    assert np.allclose(o["bull_line"][m], mean3[m])
    assert np.isnan(o["bull_line"][~m]).all()
    m = o["all_bear"]
    assert np.allclose(o["bear_line"][m], mean3[m]) and np.isnan(o["bear_line"][~m]).all()


def test_blue_and_pink_dots_fire_on_the_first_bar_all_three_agree():
    o = SL.compute(frame(walk(seed=4)), "1d")
    ab, ar = o["all_bull"], o["all_bear"]
    assert np.array_equal(o["blue_dot"], ab & ~np.concatenate([[False], ab[:-1]]))
    assert np.array_equal(o["pink_dot"], ar & ~np.concatenate([[False], ar[:-1]]))
    assert not (o["blue_dot"] & o["pink_dot"]).any()


# ───────────────────────── engine: documented rules ─────────────────────────

def test_up_breakout_flips_line_down_to_the_recent_trough():
    """Fall, then rally: bar that closes above the red line -> green, line then drops below price."""
    path = zigzag([150, 80, 150, 110, 190])
    o = SL.compute(frame(path), "1d")
    for name in SL.LINES:
        up = np.flatnonzero(o[name + "_flip"] == 1)
        assert len(up), name
        i = up[0]
        assert o[name + "_state"][i] == 1 and o["close"][i] > o[name][i]      # closed above the old red line
        se = np.flatnonzero(o[name + "_settle"][i:] == 1)
        assert len(se), name                                                  # then flips down
        j = i + se[0]
        assert o[name][j] < o["close"][j] and o[name][j] < o[name][i]         # now sits under the price, lower


def test_down_breakout_flips_line_up_to_the_recent_peak():
    path = zigzag([80, 150, 80, 120, 40])
    o = SL.compute(frame(path), "1d")
    for name in SL.LINES:
        dn = np.flatnonzero(o[name + "_flip"] == -1)
        assert len(dn), name
        i = dn[0]
        assert o[name + "_state"][i] == -1 and o["close"][i] < o[name][i]
        se = np.flatnonzero(o[name + "_settle"][i:] == -1)
        assert len(se), name
        j = i + se[0]
        assert o[name][j] > o["close"][j]


def test_bullish_line_only_steps_up_and_bearish_line_only_steps_down_between_flips():
    o = SL.compute(frame(walk(seed=7, drift=0.05)), "1d")
    for name in SL.LINES:
        ln, st, fl, se = o[name], o[name + "_state"], o[name + "_flip"], o[name + "_settle"]
        for t in range(1, len(ln)):
            if np.isnan(ln[t - 1]) or fl[t] != 0 or se[t] != 0 or st[t] != st[t - 1]:
                continue
            if st[t] == 1:
                assert ln[t] >= ln[t - 1] - 1e-9, (name, t)
            else:
                assert ln[t] <= ln[t - 1] + 1e-9, (name, t)


def test_bull_line_never_above_a_bullish_close_after_it_has_settled():
    """A settled bullish line sits at or below the close (it would have flipped otherwise)."""
    o = SL.compute(frame(walk(seed=11, drift=0.08)), "1d")
    for name in SL.LINES:
        ln, st, c = o[name], o[name + "_state"], o["close"]
        ok = (st == 1) & ~np.isnan(ln)
        assert (c[ok] >= ln[ok] - 1e-9).all(), name


# ───────────────────────── engine: no look-ahead / repainting ─────────────────────────

@pytest.mark.parametrize("seed", [1, 2, 5])
def test_history_does_not_repaint_when_more_bars_arrive(seed):
    df = frame(walk(seed=seed, n=420))
    full = SL.compute(df, "1d")
    for cut in (150, 233, 300, 377):
        part = SL.compute(df.iloc[:cut], "1d")
        for name in SL.LINES:
            a, b = part[name], full[name][:cut]
            assert np.allclose(a, b, equal_nan=True), (name, cut)
            assert np.array_equal(part[name + "_state"], full[name + "_state"][:cut])
            assert np.array_equal(part[name + "_flip"], full[name + "_flip"][:cut])
        assert np.array_equal(part["blue_dot"], full["blue_dot"][:cut])
        assert np.array_equal(part["pink_dot"], full["pink_dot"][:cut])


def test_events_and_closed_trades_do_not_repaint():
    df = frame(walk(seed=9, n=420, drift=0.04))
    full = SL.compute(df, "1d")
    cut = 300
    part = SL.compute(df.iloc[:cut], "1d")
    f_ev = [(e["i"], e["type"], e["line"]) for e in SL.events(full) if e["i"] < cut]
    p_ev = [(e["i"], e["type"], e["line"]) for e in SL.events(part)]
    assert f_ev == p_ev
    ft = [(t["entry_i"], t["exit_i"]) for t in SL.trades(full) if t["exit_i"] is not None and t["exit_i"] < cut]
    pt = [(t["entry_i"], t["exit_i"]) for t in SL.trades(part) if t["exit_i"] is not None]
    assert ft == pt


def test_levels_use_only_confirmed_pivots():
    o = SL.compute(frame(walk(seed=2, n=300)), "1d")
    n = o["params"]["wave"]
    lv = SL.levels(o, "wave")
    last_ok = len(o["close"]) - 1 - n
    assert all(p["i"] <= last_ok for p in lv["pivot_lows"] + lv["pivot_highs"])
    if lv["support"] is not None:
        assert lv["support"] < o["close"][-1]
    if lv["resistance"] is not None:
        assert lv["resistance"] > o["close"][-1]


# ───────────────────────── engine: mirror symmetry ─────────────────────────

def test_mirrored_prices_give_mirrored_lines():
    df = frame(walk(seed=13, n=350))
    K = 1000.0
    mir = pd.DataFrame({"Open": K - df["Open"], "High": K - df["Low"], "Low": K - df["High"],
                        "Close": K - df["Close"]}, index=df.index)
    a, b = SL.compute(df, "1d"), SL.compute(mir, "1d")
    for name, n in SL.PARAMS["1d"].items():
        s = slice(2 * n + 1, None)          # the very first bar's tie rule (close >= mean) is not symmetric
        assert np.allclose(a[name][s], K - b[name][s], equal_nan=True), name
        assert np.array_equal(a[name + "_state"][s], -b[name + "_state"][s])


# ───────────────────────── events ─────────────────────────

def test_fakeouts_both_directions():
    #           0     1     2     3     4
    close = [10.5, 10.6, 10.5, 9.4, 9.3]
    high = [10.7, 10.8, 10.7, 9.9, 9.6]
    low = [10.2, 10.3, 9.6, 9.2, 9.1]
    op = [10.4, 10.5, 10.6, 10.5, 9.4]
    # bars 0-2: bullish line at 10, bar 2 dips to 9.6 and closes 10.5 (bearish fakeout)
    # bars 3-4: bearish line at 9.5, bar 3 pokes to 9.9 and closes 9.4 (bullish fakeout)
    wave = [10, 10, 10, 9.5, 9.5]
    state = [1, 1, 1, -1, -1]
    ev = SL.events(fake_o(close, high, low, op, wave, state))
    got = {(e["i"], e["type"]) for e in ev if e["line"] == "wave"}
    assert (2, "fakeout_bear") in got
    assert (3, "fakeout_bull") in got
    assert not any(e["type"] == "fakeout_bear" and e["i"] != 2 for e in ev if e["line"] == "wave")


def test_event_types_for_breakout_flip_and_dots():
    N = 6
    o = fake_o([10] * N, [11] * N, [9] * N, [10] * N, [9] * N, [1] * N)
    o["wave_flip"][2] = 1
    o["wave_settle"][4] = 1
    o["wave_flip"][5] = -1
    o["blue_dot"][2] = True
    o["pink_dot"][5] = True
    types = {(e["i"], e["type"]) for e in SL.events(o) if e["line"] in ("wave", "all")}
    assert {(2, "breakout_up"), (4, "flip"), (5, "breakout_down"), (2, "blue_dot"), (5, "pink_dot")} <= types


# ───────────────────────── trades: entry, stops, gap-up ─────────────────────────

def test_entry_safe_stop_trail_and_exit():
    close = [10, 10.2, 10.4, 10.9, 11.4, 11.8, 12.2, 11.0, 10.5]
    low = [9.8, 10.0, 10.2, 10.5, 11.0, 11.5, 11.9, 10.8, 10.3]
    high = [10.2, 10.4, 10.6, 11.0, 11.5, 11.9, 12.3, 11.9, 11.0]
    op = [10, 10, 10.2, 10.4, 10.9, 11.4, 11.8, 12.0, 11.0]
    wave = [9.0, 9.0, 9.0, 9.5, 10.0, 10.5, 11.0, 11.0, 11.0]
    o = fake_o(close, high, low, op, wave, [1] * 9)
    o["blue_dot"][3] = True
    tr = SL.trades(o, "wave", stop_bars=3)
    assert len(tr) == 1
    t = tr[0]
    assert t["entry_i"] == 3 and t["entry"] == 10.9
    assert t["safe_stop"] == min(low[0:3])                       # lowest low of the 3 bars before
    assert t["stop"] >= 11.0 - 1e-9                              # trailed up with the line
    assert t["exit_i"] == 8 and t["exit"] == 10.5 and not t["open"]   # bar 7 closes AT the stop (held); bar 8 closes below


def test_trail_never_moves_down():
    close = [10, 10.5, 11, 11.5, 12, 11.6, 11.7, 12.1]
    low = [x - 0.3 for x in close]
    high = [x + 0.3 for x in close]
    wave = [9, 9, 9.5, 10.5, 11.2, 10.0, 10.0, 10.0]             # line falls back (should be ignored)
    o = fake_o(close, high, low, [10] + close[:-1], wave, [1] * 8)
    o["blue_dot"][1] = True
    tr = SL.trades(o, "wave", stop_bars=1)
    assert tr and tr[0]["stop"] >= 11.2 - 1e-9


def test_gap_up_entry_waits_for_close_above_the_gap_bar_high():
    close = [10, 10.1, 10.2, 11.2, 11.0, 11.3, 11.9, 12.0]
    high = [10.2, 10.3, 10.4, 11.6, 11.4, 11.5, 12.0, 12.1]
    low = [9.9, 10.0, 10.1, 11.0, 10.9, 11.0, 11.5, 11.8]
    op = [10, 10, 10.1, 11.1, 11.2, 11.0, 11.4, 11.9]            # bar 3 opens 11.1 > previous high 10.4
    wave = [9] * 8
    o = fake_o(close, high, low, op, wave, [1] * 8)
    o["blue_dot"][3] = True
    tr = SL.trades(o, "wave", stop_bars=2)
    assert len(tr) == 1
    assert tr[0]["entry_i"] == 6, "must wait for the first close above the gap bar's high (11.6)"
    assert tr[0]["entry"] == 11.9


def test_gap_setup_is_dropped_if_the_lines_stop_agreeing():
    close = [10, 10.1, 10.2, 11.2, 10.8, 11.8]
    high = [10.2, 10.3, 10.4, 11.6, 11.1, 11.9]
    low = [9.9, 10.0, 10.1, 11.0, 10.6, 11.2]
    op = [10, 10, 10.1, 11.1, 11.0, 10.9]
    o = fake_o(close, high, low, op, [9] * 6, [1] * 6)
    o["blue_dot"][3] = True
    o["all_bull"][4] = False
    assert SL.trades(o, "wave", stop_bars=2) == []


# ───────────────────────── momentum ─────────────────────────

def test_momentum_labels_follow_the_documented_rules():
    N = 40
    up = np.linspace(100, 140, N)
    o = SL.compute(frame(np.concatenate([walk(seed=1, n=200) * 0 + 100, np.linspace(100, 160, 160)])), "1d")
    m = SL.momentum(o, "wave")
    assert m["state"] == "Bull" and m["hh_hl"] and m["label"] in ("Strong bullish", "Weak bullish")
    down = SL.compute(frame(np.concatenate([np.full(200, 100.0), np.linspace(100, 40, 160)])), "1d")
    m = SL.momentum(down, "wave")
    assert m["state"] == "Bear" and m["lh_ll"] and "bearish" in m["label"]


def test_screener_analyse_still_works_on_new_engine():
    o = SL.compute(frame(walk(seed=21, n=300, drift=0.1)), "1d")
    a = SL.analyse(o)
    assert a is not None and a["tide_state"] in ("Bull", "Bear")


def test_known_limitation_is_documented():
    """The real indicator's formula is unpublished: keep the module docstring honest."""
    assert "approximation" in SL.__doc__


# ───────────────────────── screener extras ─────────────────────────

def test_extras_fields_and_categories_are_consistent():
    o = SL.compute(frame(walk(seed=21, n=300, drift=0.1)), "1d")
    a = SL.analyse(o)
    x = SL.extras(o, a)
    assert x["trend"] in ("Bullish", "Bearish", "Mixed")
    assert (x["trend"] == "Bullish") == ("all_bull" in x["cats"])
    assert (x["trend"] == "Bearish") == ("all_bear" in x["cats"])
    assert not ({"all_bull", "all_bear"} <= set(x["cats"]))
    if "above_bull" in x["cats"]:
        assert x["bull_line"] is not None and a["price"] > x["bull_line"]
    if "below_bear" in x["cats"]:
        assert x["bear_line"] is not None and a["price"] < x["bear_line"]
    if "strong_trend" in x["cats"]:
        assert {"all_bull", "hh_hl", "strong_mom"} <= set(x["cats"])
    assert abs(x["daily_pct"] - (o["close"][-1] / o["close"][-2] - 1) * 100) < 0.01


def test_extras_bearish_stock():
    o = SL.compute(frame(np.concatenate([np.full(200, 100.0), np.linspace(100, 40, 160)])), "1d")
    a = SL.analyse(o)
    x = SL.extras(o, a)
    assert x["trend"] == "Bearish" and "all_bear" in x["cats"] and "all_bull" not in x["cats"]
    assert x["bear_line"] is not None and x["bull_line"] is None


def test_potential_breakout_needs_a_red_line_just_above_price():
    o = SL.compute(frame(np.concatenate([np.full(200, 100.0), np.linspace(100, 40, 130)])), "1d")
    a = SL.analyse(o)
    base = SL.extras(o, a)
    assert "potential" not in base["cats"] or any(
        o[n + "_state"][-1] == -1 and 0 < (o[n][-1] / o["close"][-1] - 1) * 100 <= 3 for n in ("wave", "ripple"))
