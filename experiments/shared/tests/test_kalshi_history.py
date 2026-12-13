"""Offline tests for the settled-market backtest helpers."""

import math

import pandas as pd
import pytest

from kalshi_history import cluster_bootstrap_p, fee, norm_cdf, snapshot, to_unix, trade_pnl, tradable


def test_fee_matches_kalshi_formula_and_rounds_up():
    # 0.07 * 0.5 * 0.5 = 0.0175 (float noise can tip the ceil to 0.0176, as in btc_implied_prob/fees.py)
    assert 0.0175 <= fee(0.5) <= 0.0176
    # 0.07 * 0.97 * 0.03 = 0.002037 -> rounds up to 0.0021
    assert fee(0.97) == pytest.approx(0.0021)
    assert fee(0.4, contracts=0) == 0.0


def test_trade_pnl_crosses_the_spread():
    # buy YES at the 40c ask, wins
    pnl, cost = trade_pnl("yes", yes_bid=0.37, yes_ask=0.40, result_yes=True)
    assert pnl == pytest.approx(1 - 0.40 - fee(0.40))
    assert cost == pytest.approx(0.40 + fee(0.40))
    # buy NO at 1 - 37c bid = 63c, YES happens -> lose the stake and fee
    pnl, _ = trade_pnl("no", yes_bid=0.37, yes_ask=0.40, result_yes=True)
    assert pnl == pytest.approx(-0.63 - fee(0.63))
    with pytest.raises(ValueError):
        trade_pnl("maybe", 0.1, 0.2, True)


def test_tradable_needs_a_real_two_sided_quote():
    assert tradable(0.10, 0.12)
    assert not tradable(0.0, 0.05)  # no bid
    assert not tradable(0.95, 1.0)  # no ask
    assert not tradable(0.30, 0.30)
    assert not tradable(float("nan"), 0.2)


def test_snapshot_never_looks_ahead():
    c = pd.DataFrame({"end_period_ts": [100, 200, 300], "yes_bid_close": [0.1, None, 0.3],
                      "yes_ask_close": [0.2, 0.25, 0.4]})
    assert snapshot(c, 250).end_period_ts == 100  # 200 has no bid, 300 is after the decision
    assert snapshot(c, 300).yes_bid_close == 0.3
    assert snapshot(c, 50) is None


def test_to_unix_handles_microsecond_isoformat():
    s = to_unix(["1970-01-01T00:01:40Z", "2026-12-10T13:29:00.123456Z"])
    assert s.iloc[0] == 100
    assert s.iloc[1] == 1796909340  # datetime(2026, 12, 10, 13, 29, tzinfo=utc).timestamp()


def test_norm_cdf():
    assert norm_cdf(0) == 0.5
    assert norm_cdf(1.96) == pytest.approx(0.975, abs=1e-3)


def test_cluster_bootstrap_groups_by_event():
    pnl = pd.Series([1.0, 1.0, -0.1, -0.1])
    ev = pd.Series(["a", "a", "b", "c"])
    p = cluster_bootstrap_p(pnl, ev, n=2000)
    assert 0 < p < 0.5
    assert math.isnan(cluster_bootstrap_p(pd.Series([1.0]), pd.Series(["a"])))
