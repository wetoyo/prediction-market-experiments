"""Offline checks for the settlement and market-median helpers (python -m pytest test_study.py)."""

import math
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import study  # noqa: E402


def test_settle_value_is_midpoint_between_last_yes_and_first_no():
    ev = pd.DataFrame({"floor_strike": [3.00, 3.02, 3.04, 3.06], "result": ["yes", "yes", "no", "no"]})
    assert math.isclose(study.settle_value(ev), 3.03)


def test_settle_value_nan_when_not_bracketed():
    ev = pd.DataFrame({"floor_strike": [3.00, 3.02], "result": ["yes", "yes"]})
    assert math.isnan(study.settle_value(ev))


def test_implied_median_interpolates_and_cleans_non_monotone_mids():
    ev = pd.DataFrame({"floor_strike": [3.00, 3.02, 3.04, 3.06], "mid": [0.9, 0.7, 0.3, 0.35]})
    assert math.isclose(study.implied_median(ev), 3.03)


def test_signal_uses_only_lagged_observations():
    spot = pd.Series([1.0, 1.1, 1.5, 9.0], index=pd.to_datetime(["2026-01-01", "2026-01-15", "2026-01-29", "2026-02-01"]))
    t = pd.Timestamp("2026-02-02 12:00", tz="UTC")  # 2026-02-01 is inside the 3-day lag
    assert math.isclose(study.signal_at(spot, t), 1.5 - 1.1)
