"""Kalshi game-winner markets (NBA, NHL, NFL, MLB): does the pre-game price carry a favourite-longshot bias?

For every settled game market, read the yes bid/ask on the last hourly candle
ending 4 hours before the market closed. Games settle a few minutes after the
final whistle, and these games run about 2.5 to 3.5 hours, so that quote is
taken before (or right at) the start. Score a taker buy of YES at the ask or
NO at 1 - bid, held to settlement, with Kalshi's fee. Band and side are picked
on markets closed before 2026-06-01 and judged on later ones. See README.md.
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

SERIES = ["KXNBAGAME", "KXNHLGAME", "KXNFLGAME", "KXMLBGAME"]
SPLIT = pd.Timestamp("2026-06-01", tz="UTC")
HOURS_BEFORE_CLOSE = 4
DATA = HERE / "data"


def entry_time(row) -> pd.Timestamp:
    return row["close_time"] - pd.Timedelta(hours=HOURS_BEFORE_CLOSE)


def load() -> pd.DataFrame:
    m = ks.settled_markets(SERIES, DATA)
    # one market per game: the two team markets are near-complements, so one side is enough
    m = m.sort_values("ticker").drop_duplicates("event_ticker", keep="first")
    q = ks.quotes_at(m, entry_time, DATA / f"quotes_close_minus_{HOURS_BEFORE_CLOSE}h.csv")
    q["day"] = q["close_time"].dt.strftime("%Y-%m-%d")
    return q


def main():
    q = load()
    d = ks.trade_table(q)
    # fold to the favourite's view: a YES at mid m on team A is a NO at 1-m on team B
    print(f"games {len(q)}, with a two-sided quote {len(d)}")
    print(d.groupby("series").size().to_string())
    is_ = d[d["close_time"] < SPLIT]
    print("\nIn-sample calibration (taker P&L per $1 contract, after fees):")
    bt = ks.band_table(is_, "day")
    print(bt.to_string(index=False, float_format=lambda x: f"{x:.3f}"))
    print("\nOut-of-sample calibration (reference only):")
    bo = ks.band_table(d[d["close_time"] >= SPLIT], "day")
    print(bo.to_string(index=False, float_format=lambda x: f"{x:.3f}"))
    res = ks.pick_and_test(d, SPLIT, "day")
    print("\nPicked on in-sample, tested out of sample:")
    print(json.dumps(res, indent=2))
    per_league = {}
    if "band" in res:
        lo, hi = map(float, res["band"].split("-"))
        o = d[(d["close_time"] >= SPLIT) & (d["mid"] >= lo) & (d["mid"] < hi)]
        per_league = o.groupby("series")[f"pnl_{res['side']}"].agg(["count", "mean"]).round(4).to_dict("index")
        print("OOS by league:", per_league)
    (HERE / "results.json").write_text(json.dumps(
        {"picked": res, "oos_by_league": per_league, "is_bands": bt.to_dict("records"),
         "oos_bands": bo.to_dict("records"), "n_games": len(q), "n_quoted": len(d)}, indent=2, default=float))


if __name__ == "__main__":
    main()
