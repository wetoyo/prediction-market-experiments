"""Longshot bias in Kalshi mention markets ("what will X say?"), outside earnings calls.

Mention markets are a retail favourite: a word either gets said or it doesn't,
and buyers like cheap YES tickets. The idea: cheap YES contracts are
overpriced, so buying NO on them (or fading some other price band) pays after
the taker fee.

Data (keyless): settled markets of every Kalshi series in the Mentions
category except ``KXEARNINGSMENTION*`` (tested separately in
``../mention_persistence``), hourly candles via the ``kalshi_history`` vendor
(wetoyo/vendors). A random sample of ``N_EVENTS`` events (seed 0) keeps the
candle download to about half an hour; events whose markets were already
closing at the entry time are dropped first (see
``shared.mention_markets.event_entry_times``: the day before for markets
listed early, one hour after listing for same-day ones).

Test: ``shared.kalshi_settled.pick_and_test`` searches 10 mid-price bands x
{YES, NO} on events ending before ``SPLIT`` and reports the winner after it,
with an event-clustered bootstrap. Taker fee, crossing the spread, markets
with a spread over 10c skipped. Also reports results by series family.

Run: ``VENDORS_PATH=<vendors checkout> python backtest.py``. Backtest only.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(next(p for p in HERE.parents if (p / "shared" / "mention_markets.py").exists())))
from shared.kalshi_settled import band_table, cluster_bootstrap_mean, pick_and_test, quotes_at, settled_markets, trade_table  # noqa: E402,E501
from shared.mention_markets import event_entry_times  # noqa: E402

DATA = HERE / "data"
SPLIT = pd.Timestamp("2026-06-01", tz="UTC")
N_EVENTS = 450
MAX_SPREAD = 0.10


def family(series: str) -> str:
    s = series.upper()
    if "TRUMP" in s or s.startswith("KXDJT"):
        return "trump"
    if any(k in s for k in ("NBA", "NFL", "MLB", "NHL", "NCAA", "WC", "UEFA", "EPL", "FIGHT", "ATP", "WNBA", "SNF",
                            "TNF", "MVE", "SB", "ATHLETE")):
        return "sports broadcast"
    return "other people/shows"


def main() -> None:
    series = [s for s in pd.read_csv(DATA / "series_list.csv").iloc[:, 0] if not s.startswith("KXEARNINGSMENTION")]
    m = settled_markets(series, DATA)
    ev = event_entry_times(m)
    clean = ev[ev["clean"]]
    rng = np.random.default_rng(0)
    pick_ev = rng.choice(clean.index.to_numpy(), size=min(N_EVENTS, len(clean)), replace=False)
    s = m[m["event_ticker"].isin(pick_ev)].merge(clean[["entry", "last_close"]], left_on="event_ticker",
                                                 right_index=True)
    print(f"mention markets (ex earnings) {len(m)} in {m['event_ticker'].nunique()} events; clean events "
          f"{len(clean)}; sampled {len(pick_ev)} events, {len(s)} markets")
    q = quotes_at(s, lambda r: r["entry"], DATA / "quotes_mentions_sample.csv", period_interval=60,
                  lookback=pd.Timedelta(hours=72), workers=6, per_sec=8.0)
    d = trade_table(q, max_spread=MAX_SPREAD)
    d["close_time"] = d["last_close"]  # split on the event's end, not the market's own (outcome-dependent) close
    d["family"] = d["series"].map(family)
    print(f"quoted: {len(d)} markets in {d['event_ticker'].nunique()} events; "
          f"IS {(d['close_time'] < SPLIT).sum()} OOS {(d['close_time'] >= SPLIT).sum()}")
    res = {"split": str(SPLIT.date()), "n_events_sampled": int(len(pick_ev)), "n_quoted": int(len(d))}
    for name, part in [("is", d[d["close_time"] < SPLIT]), ("oos", d[d["close_time"] >= SPLIT])]:
        bt = band_table(part, "event_ticker")
        print(f"\nbands {name}:\n{bt.round(3).to_string()}")
        res[f"bands_{name}"] = bt.to_dict("records")
    pt = pick_and_test(d, SPLIT, "event_ticker", min_n=100)
    print(f"\npicked in sample: {json.dumps(pt, default=str)}")
    res["pick"] = pt
    # the hypothesis as stated, fixed in advance: NO on every market with mid < 20c
    fixed = {}
    for name, part in [("is", d[d["close_time"] < SPLIT]), ("oos", d[d["close_time"] >= SPLIT])]:
        x = part[part["mid"] < 0.20]
        fixed[name] = cluster_bootstrap_mean(x["pnl_no"].to_numpy(), x["event_ticker"].to_numpy()) | {"n": len(x)}
        for fam, g in x.groupby("family"):
            fixed[f"{name} {fam}"] = cluster_bootstrap_mean(g["pnl_no"].to_numpy(), g["event_ticker"].to_numpy()) | {
                "n": len(g)}
    print("\nfixed rule NO on mid < 20c:")
    for k, v in fixed.items():
        print(f"  {k:28s} n {v['n']:5d}  {100*v['mean']:+.2f}c  [{100*v['lo']:+.2f}, {100*v['hi']:+.2f}]  p {v['p']:.3f}")
    res["fixed_no_under_20c"] = fixed
    (HERE / "results").mkdir(exist_ok=True)
    (HERE / "results" / "summary.json").write_text(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    main()
