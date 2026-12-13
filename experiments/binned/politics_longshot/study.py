"""Kalshi politics markets: are cheap contracts overpriced a day after listing?

Takes the 60 Politics series with the most volume (as listed by Kalshi on the
day of the run, saved in data/series.csv), every settled market in them, and
the yes bid/ask on the last hourly candle ending 24 hours after the market
opened. That entry time is known in advance, unlike "N days before close",
which would leak markets that settled early. Score a taker buy of YES at the
ask or NO at 1 - bid, held to settlement, with Kalshi's fee. At most 150 markets
per series (the most recent), so one busy series can't dominate. Band and side
are picked on markets closed before 2026-06-01 and judged on later ones.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd
import requests

HERE = Path(__file__).resolve().parent
EXP = next(p for p in HERE.parents if p.name == "experiments")
sys.path.insert(0, str(EXP / "shared"))
import kalshi_settled as ks  # noqa: E402

N_SERIES = 60
PER_SERIES_CAP = 150
ENTRY_AFTER_OPEN = pd.Timedelta(hours=24)
SPLIT = pd.Timestamp("2026-06-01", tz="UTC")
DATA = HERE / "data"


def top_series() -> list[str]:
    f = DATA / "series.csv"
    if not f.exists():
        DATA.mkdir(parents=True, exist_ok=True)
        r = requests.get("https://api.elections.kalshi.com/trade-api/v2/series",
                         params={"category": "Politics", "include_volume": "true"}, timeout=60)
        r.raise_for_status()
        s = pd.DataFrame(r.json()["series"])
        s["volume"] = pd.to_numeric(s.get("volume_fp", s.get("volume")), errors="coerce")
        s.sort_values("volume", ascending=False).head(N_SERIES)[["ticker", "title", "frequency", "volume"]].to_csv(f, index=False)
    return pd.read_csv(f)["ticker"].tolist()


def entry_time(row) -> pd.Timestamp:
    return pd.Timestamp(row["open_time"]).tz_convert("UTC") + ENTRY_AFTER_OPEN


def load() -> pd.DataFrame:
    m = ks.settled_markets(top_series(), DATA)
    m["open_time"] = pd.to_datetime(m["open_time"], utc=True, format="ISO8601")
    m = m[m["close_time"] > m["open_time"] + ENTRY_AFTER_OPEN]  # still open at entry
    m = m.sort_values("close_time").groupby("series").tail(PER_SERIES_CAP)
    q = ks.quotes_at(m, entry_time, DATA / "quotes_open_plus_24h.csv")
    q["day"] = q["event_ticker"]  # cluster by event: brackets of one event are not independent
    return q


def main():
    q = load()
    d = ks.trade_table(q)
    print(f"markets {len(q)}, with a two-sided quote {len(d)}, events {d['event_ticker'].nunique()}, "
          f"series {d['series'].nunique()}")
    is_ = d[d["close_time"] < SPLIT]
    print("\nIn-sample calibration (taker P&L per $1 contract, after fees):")
    bt = ks.band_table(is_, "day")
    print(bt.rename(columns={"days": "events"}).to_string(index=False, float_format=lambda x: f"{x:.3f}"))
    print("\nOut-of-sample calibration (reference only):")
    bo = ks.band_table(d[d["close_time"] >= SPLIT], "day")
    print(bo.rename(columns={"days": "events"}).to_string(index=False, float_format=lambda x: f"{x:.3f}"))
    res = ks.pick_and_test(d, SPLIT, "day")
    print("\nPicked on in-sample, tested out of sample (clustered by event):")
    print(json.dumps(res, indent=2))
    top = {}
    if "band" in res:
        lo, hi = map(float, res["band"].split("-"))
        o = d[(d["close_time"] >= SPLIT) & (d["mid"] >= lo) & (d["mid"] < hi)]
        top = (o.groupby("series")[f"pnl_{res['side']}"].agg(["count", "sum"])
               .sort_values("count", ascending=False).head(8).round(3).to_dict("index"))
        print("OOS by series (largest):", top)
    (HERE / "results.json").write_text(json.dumps(
        {"picked": res, "oos_by_series": top, "is_bands": bt.to_dict("records"),
         "oos_bands": bo.to_dict("records"), "n_markets": len(q), "n_quoted": len(d)}, indent=2, default=float))


if __name__ == "__main__":
    main()
