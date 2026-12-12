"""Kalshi daily-high temperature brackets: is the morning-of quote mispriced by price band?

For every settled bracket in four cities (NYC, Chicago, Miami, Austin), read
the yes bid/ask at 10:00 local time on the day being measured, then score a
taker buy of YES (at the ask) or NO (at 1 - bid) to settlement with Kalshi's
fee. The band and side are picked on markets that closed before 2026-06-01 and
judged only on later ones. See README.md.

    python study.py            # fetch (cached in data/) and print results
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
EXP = next(p for p in HERE.parents if p.name == "experiments")
sys.path.insert(0, str(EXP / "shared"))
import kalshi_settled as ks  # noqa: E402

SERIES = {"KXHIGHNY": "America/New_York", "KXHIGHCHI": "America/Chicago",
          "KXHIGHMIA": "America/New_York", "KXHIGHAUS": "America/Chicago"}
START = pd.Timestamp("2025-09-01", tz="UTC")
SPLIT = pd.Timestamp("2026-06-01", tz="UTC")
DATA = HERE / "data"


def event_day(event_ticker: str) -> pd.Timestamp:
    return pd.to_datetime(event_ticker.split("-")[1], format="%y%b%d")


def entry_time(row) -> pd.Timestamp:
    day = event_day(row["event_ticker"])
    return (day + pd.Timedelta(hours=10)).tz_localize(SERIES[row["series"]]).tz_convert("UTC")


def load() -> pd.DataFrame:
    m = ks.settled_markets(list(SERIES), DATA)
    m = m[m["close_time"] >= START].copy()
    q = ks.quotes_at(m, entry_time, DATA / "quotes_10am_local.csv")
    q["day"] = q["event_ticker"].map(lambda e: e.split("-")[1])
    return q


def main():
    q = load()
    d = ks.trade_table(q)
    print(f"markets {len(q)}, with a two-sided quote {len(d)}, events {d['event_ticker'].nunique()}")
    is_ = d[d["close_time"] < SPLIT]
    print("\nIn-sample calibration (taker P&L per $1 contract, after fees):")
    bt = ks.band_table(is_, "day")
    print(bt.to_string(index=False, float_format=lambda x: f"{x:.3f}"))
    print("\nOut-of-sample calibration (for reference, not used to pick):")
    bo = ks.band_table(d[d["close_time"] >= SPLIT], "day")
    print(bo.to_string(index=False, float_format=lambda x: f"{x:.3f}"))
    res = ks.pick_and_test(d, SPLIT, "day")
    print("\nPicked on in-sample, tested out of sample:")
    print(json.dumps(res, indent=2))
    (HERE / "results.json").write_text(json.dumps(
        {"picked": res, "is_bands": bt.to_dict("records"), "oos_bands": bo.to_dict("records"),
         "n_markets": len(q), "n_quoted": len(d)}, indent=2, default=float))


if __name__ == "__main__":
    main()
