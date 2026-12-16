"""Offline tests for nowcast: probabilities, side choice, theta pick and Brier."""

import numpy as np
import pandas as pd
import pytest

import nowcast as nc
from kalshi_settled import CONTRACTS, taker_fee


def test_prob_above_is_normal_tail():
    assert nc.prob_above(0.0, 1.0, 0.0) == pytest.approx(0.5)
    assert nc.prob_above(1.0, 1.0, 0.0) == pytest.approx(0.8413, abs=1e-4)
    assert nc.prob_above(0.0, 0.1, 1.0) < 1e-6


def _book():
    return pd.DataFrame({
        "event_ticker": ["e1", "e1", "e2", "e3"],
        "result": ["yes", "no", "no", "yes"],
        "yes_bid": [0.40, 0.60, 0.30, 0.0],
        "yes_ask": [0.42, 0.62, 0.32, 0.05],
        "p_model": [0.80, 0.20, 0.31, 0.90],
    })


def test_add_trades_edges_and_filters():
    d = nc.add_trades(_book())
    assert d["event_ticker"].tolist() == ["e1", "e1", "e2"]  # e3 has no bid
    r = d.iloc[0]
    assert r["edge_yes"] == pytest.approx(0.80 - 0.42 - taker_fee(0.42, CONTRACTS))
    assert r["pnl_yes"] == pytest.approx(1 - 0.42 - taker_fee(0.42, CONTRACTS))
    r = d.iloc[1]
    assert r["edge_no"] == pytest.approx(0.80 - 0.40 - taker_fee(0.40, CONTRACTS))


def test_trades_at_picks_best_side_and_threshold():
    d = nc.add_trades(_book())
    t = nc.trades_at(d, 0.05)
    assert t["side"].tolist() == ["yes", "no"]  # e2's model agrees with the book
    assert (t["edge"] > 0.05).all()
    assert len(nc.trades_at(d, 0.9)) == 0


def test_evaluate_picks_theta_in_sample_only():
    rng = np.random.default_rng(0)
    n = 200
    p_true = rng.uniform(0.1, 0.9, n)
    y = rng.uniform(size=n) < p_true
    d = pd.DataFrame({"event_ticker": [f"e{i // 2}" for i in range(n)],
                      "result": np.where(y, "yes", "no"),
                      "yes_bid": 0.49, "yes_ask": 0.51, "p_model": p_true})
    d = nc.add_trades(d)
    is_mask = pd.Series(np.arange(len(d)) < 100, index=d.index)
    r = nc.evaluate(d, is_mask, [0.0, 0.1, 0.2], min_trades=5)
    assert r["is"]["markets"] == 100 and r["oos"]["markets"] == 100
    assert r["is"]["brier_model"] < r["is"]["brier_mid"]  # the model knows the true probability
    assert r["pick"]["theta"] in (0.0, 0.1, 0.2)
    assert r["pick"]["oos"]["mean"] > 0
    assert "theta" in nc.fmt_eval("x", r)


def test_brier():
    assert nc.brier([1.0, 0.0], [1, 0]) == 0.0
    assert nc.brier([0.5], [1]) == pytest.approx(0.25)
