"""Offline tests for kalshi_minute: no-look-ahead quotes, taker trades, cell picking, bar timing."""

import numpy as np
import pandas as pd
import pytest

import kalshi_minute as km


def _candles():
    return pd.DataFrame({
        "ticker": ["A", "A", "A", "B"],
        "end_period_ts": [60, 120, 300, 120],
        "yes_bid_close": [0.40, 0.45, 0.70, 0.10],
        "yes_ask_close": [0.42, 0.47, 0.72, 0.12],
        "volume": [1, 1, 1, 1],
    })


def test_quote_at_uses_last_candle_ended_by_t():
    q = km.quote_at(_candles(), 200).set_index("ticker")
    assert q.loc["A", "yes_bid"] == 0.45 and q.loc["A", "quote_ts"] == 120  # the 300 candle is in the future
    assert q.loc["B", "yes_ask"] == 0.12
    # per-ticker times: B asked before its only candle -> dropped
    q2 = km.quote_at(_candles(), pd.Series({"A": 300, "B": 60})).set_index("ticker")
    assert list(q2.index) == ["A"] and q2.loc["A", "yes_bid"] == 0.70


def test_quote_at_ignores_future_changes():
    c = _candles()
    before = km.quote_at(c, 200)
    c.loc[c["end_period_ts"] > 200, "yes_bid_close"] = 0.99
    after = km.quote_at(c, 200)
    pd.testing.assert_frame_equal(before, after)


def test_taker_trades_side_price_and_pnl():
    d = pd.DataFrame({"p_model": [0.80, 0.10, 0.50], "yes_bid": [0.50, 0.40, 0.00],
                      "yes_ask": [0.52, 0.42, 0.03], "y": [1, 1, 0]})
    t = km.taker_trades(d, 0.0)
    assert len(t) == 2  # third book has no bid
    yes, no = t.iloc[0], t.iloc[1]
    assert yes["side"] == "yes" and yes["price"] == 0.52
    assert yes["pnl"] == pytest.approx(1 - 0.52 - yes["fee"])
    assert no["side"] == "no" and no["price"] == pytest.approx(0.60)
    assert no["pnl"] == pytest.approx(-0.60 - no["fee"])  # YES settled, NO loses its price
    assert km.taker_trades(d, 0.5).empty


def test_pick_cell_picks_in_sample_only():
    rng = np.random.default_rng(1)
    n = 400
    t = pd.DataFrame({"cell": np.tile([0, 1], n // 2), "close_ts": np.repeat([100, 10_000], n // 2),
                      "day": np.repeat(np.arange(20), n // 20)})
    # cell 1 is best in sample, cell 0 best out of sample
    t["pnl"] = np.where(t["close_ts"] < 5000, np.where(t["cell"] == 1, 0.05, -0.05),
                        np.where(t["cell"] == 0, 0.05, -0.05)) + rng.normal(0, 0.01, n)
    r = km.pick_cell(t, ["cell"], pd.Timestamp(5000, unit="s", tz="UTC"), min_n=10)
    assert r["pick"]["cell"] == 1
    assert r["oos"]["mean"] < 0


def test_bar_close_by_end_and_asof():
    bars = pd.DataFrame({"time": pd.to_datetime(["2026-12-14 14:30", "2026-12-14 14:35"], utc=True),
                         "close": [100.0, 101.0]})
    s = km.bar_close_by_end(bars, 5)
    t0 = int(pd.Timestamp("2026-12-14 14:35", tz="UTC").timestamp())
    assert s.index[0] == t0  # first bar ends at 14:35
    v = km.asof(s, [t0 - 1, t0, t0 + 299, t0 + 300])
    assert np.isnan(v[0]) and v[1] == 100.0 and v[2] == 100.0 and v[3] == 101.0


def test_norm_cdf():
    assert km.norm_cdf(0.0) == pytest.approx(0.5)
    assert km.norm_cdf(1.96) == pytest.approx(0.975, abs=1e-3)
