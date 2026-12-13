"""Offline tests for kalshi_settled: fees, P&L per side, band picking and the cluster bootstrap."""

import numpy as np
import pandas as pd
import pytest

import kalshi_settled as ks


def test_taker_fee_rounds_up_per_order():
    # 100 contracts at 50c: 0.07*100*0.25 = $1.75 -> 1.75c per contract
    assert ks.taker_fee(0.5, 100) == pytest.approx(0.0175)
    # one contract at 1c pays a full cent
    assert ks.taker_fee(0.01, 1) == pytest.approx(0.01)


def test_trade_table_pnl_and_filters():
    q = pd.DataFrame({
        "ticker": ["a", "b", "c", "d"], "result": ["yes", "no", "yes", "no"],
        "yes_bid": [0.40, 0.05, 0.0, 0.30], "yes_ask": [0.42, 0.07, 0.03, 0.60],
        "close_time": pd.Timestamp("2026-01-01", tz="UTC"),
    })
    d = ks.trade_table(q)
    assert d["ticker"].tolist() == ["a", "b"]  # c has no bid, d's spread is too wide
    a = d.set_index("ticker").loc["a"]
    assert a["pnl_yes"] == pytest.approx(1 - 0.42 - ks.taker_fee(0.42, 100))
    b = d.set_index("ticker").loc["b"]
    assert b["pnl_no"] == pytest.approx(1 - 0.95 - ks.taker_fee(0.95, 100))


def test_pick_and_test_uses_only_in_sample_to_pick():
    rng = np.random.default_rng(0)
    n = 4000
    mid = rng.uniform(0.02, 0.98, n)
    close = pd.to_datetime("2026-01-01", utc=True) + pd.to_timedelta(rng.integers(0, 300, n), unit="D")
    d = pd.DataFrame({"mid": mid, "close_time": close, "day": close.strftime("%Y-%m-%d"),
                      "pnl_yes": -0.02, "pnl_no": -0.02})
    # in sample only, the 0.05-0.10 band's NO side looks great
    is_mask = (d["close_time"] < "2026-06-01") & (d["mid"] >= 0.05) & (d["mid"] < 0.10)
    d.loc[is_mask, "pnl_no"] = 0.05
    res = ks.pick_and_test(d, pd.Timestamp("2026-06-01", tz="UTC"), "day")
    assert res["band"] == "0.05-0.10" and res["side"] == "no"
    assert res["is"]["mean"] == pytest.approx(0.05) and res["oos"]["mean"] == pytest.approx(-0.02)


def test_cluster_bootstrap_p_value_direction():
    rng = np.random.default_rng(1)
    good = rng.normal(0.05, 0.1, 2000)
    bad = rng.normal(-0.05, 0.1, 2000)
    cl = np.repeat(np.arange(200), 10)
    assert ks.cluster_bootstrap_mean(good, cl)["p"] < 0.01
    assert ks.cluster_bootstrap_mean(bad, cl)["p"] > 0.99
