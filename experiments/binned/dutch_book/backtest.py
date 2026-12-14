"""dutch_book: are complete sets of Kalshi bracket markets ever mispriced after fees?

In an event whose markets cover every outcome exactly once (temperature or yield brackets,
the five Fed-decision outcomes), buying YES on every market pays exactly $1 and buying NO
on every market pays exactly $(n - 1). So at any moment:

* ``all_yes`` locks ``1 - sum(yes ask) - fees`` per set,
* ``all_no`` locks ``(n - 1) - sum(1 - yes bid) - fees`` = ``sum(yes bid) - 1 - fees``.

This script scans every hourly candle close of every settled event in the series below and
counts the hours where either set costs less than its payout after Kalshi's taker fee
(0.07 * p * (1 - p) per contract, rounded up per 100-contract order). A missing ask counts as
$1 and a missing bid as $0, so a half-empty book never shows a fake arbitrage.

Hourly candle closes are the best bid/ask at the end of each hour, so all legs are read at
the same instant; what they can't show is size. The report therefore also says whether an
opening lasted into the next hour (a stale book that could still be hit) or vanished.

Data: run ``fetch.py`` here (KXHIGHNY), ``../../tnote_stale_quote/fetch.py`` (KXTNOTED) and
``../../fed_cross_venue/fetch.py`` (Fed decisions, last 30 days before each meeting).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "shared"))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from kalshi_lifetime import interval_of  # noqa: E402
from kalshi_settled import settled_markets, taker_fee  # noqa: E402

SOURCES = {
    "KXHIGHNY": {"dir": HERE / "data", "step": 1.0, "kind": "brackets"},
    "KXTNOTED": {"dir": HERE.parents[1] / "tnote_stale_quote" / "data", "step": 0.01, "kind": "brackets"},
    "FED": {"dir": HERE.parents[1] / "fed_cross_venue" / "data", "series": ["KXFEDDECISION", "FEDDECISION"],
            "kind": "categorical"},
}
FED_CODES = {"H0", "C25", "C26", "H25", "H26"}


def complete(g: pd.DataFrame, kind: str) -> bool:
    """True if the markets quoted at this hour form a partition of the outcome space."""
    if kind == "categorical":
        return set(g.code) == FED_CODES
    g = g.sort_values("lo")
    if not (np.isneginf(g.lo.iloc[0]) and np.isposinf(g.hi.iloc[-1])):
        return False
    return bool(np.allclose(g.hi.iloc[:-1].to_numpy(), g.lo.iloc[1:].to_numpy(), atol=1e-9))


def scan(name: str, cfg: dict) -> pd.DataFrame:
    m = settled_markets(cfg.get("series", [name]), cfg["dir"])
    if cfg["kind"] == "brackets":
        m["step"] = cfg["step"]
        m = m[m.strike_type.isin(["between", "greater", "less", "greater_or_equal", "less_or_equal"])]
        m[["lo", "hi"]] = m.apply(lambda r: pd.Series(interval_of(r)), axis=1)
    else:
        m["code"] = m.ticker.str.split("-").str[-1]
    c = pd.read_csv(cfg["dir"] / f"candles_{name}.csv").dropna(subset=["end_period_ts"])
    c["end_period_ts"] = c["end_period_ts"].astype("int64")
    c = c.merge(m, on="ticker")
    c["bid"] = c.yes_bid_close.fillna(0.0).clip(0, 1)
    c["ask"] = c.yes_ask_close.fillna(1.0).clip(0, 1)
    c["fee_yes"] = taker_fee(c.ask, 100) * (c.ask < 1)
    c["fee_no"] = taker_fee(1 - c.bid, 100) * (c.bid > 0)
    rows = []
    for (ev, ts), g in c.groupby(["event_ticker", "end_period_ts"]):
        if len(g) < 2 or not complete(g, cfg["kind"]):
            continue
        rows.append({"series": name, "event": ev, "ts": ts, "n": len(g),
                     "sum_ask": g.ask.sum(), "sum_bid": g.bid.sum(),
                     "all_yes": 1 - g.ask.sum() - g.fee_yes.sum(),
                     "all_no": g.bid.sum() - 1 - g.fee_no.sum(),
                     "min_volume": g.volume.fillna(0).min()})
    return pd.DataFrame(rows)


def report(s: pd.DataFrame) -> dict:
    s = s.sort_values(["event", "ts"]).copy()
    s["best"] = s[["all_yes", "all_no"]].max(axis=1)
    s["side"] = np.where(s.all_yes >= s.all_no, "all_yes", "all_no")
    nxt = s.groupby("event").best.shift(-1)
    gap = s.groupby("event").ts.shift(-1) - s.ts
    opp = s[s.best > 0]
    lasted = opp.index.isin(s.index[(nxt > 0) & (gap == 3600)])
    first = opp.groupby("event").head(1)
    return {
        "event_hours": int(len(s)), "events": int(s.event.nunique()),
        "median_sum_ask": round(float(s.sum_ask.median()), 3), "median_sum_bid": round(float(s.sum_bid.median()), 3),
        "hours_with_arb": int(len(opp)), "share_hours": round(len(opp) / max(len(s), 1), 4),
        "events_with_arb": int(opp.event.nunique()),
        "by_side": opp.side.value_counts().to_dict(),
        "median_lock_c": round(100 * float(opp.best.median()), 2) if len(opp) else None,
        "p90_lock_c": round(100 * float(opp.best.quantile(0.9)), 2) if len(opp) else None,
        "share_lasting_next_hour": round(float(lasted.mean()), 3) if len(opp) else None,
        "first_per_event_total_c": round(100 * float(first.best.sum()), 1) if len(opp) else 0.0,
        "per_year": {str(k): int(v) for k, v in
                     pd.to_datetime(opp.ts, unit="s").dt.year.value_counts().sort_index().items()},
    }


def main():
    out = {}
    for name, cfg in SOURCES.items():
        if not (cfg["dir"] / f"candles_{name}.csv").exists():
            print(f"{name}: no candles cached, run its fetch.py first")
            continue
        s = scan(name, cfg)
        r = report(s)
        out[name] = r
        print(f"\n{name}: {r['events']} events, {r['event_hours']} complete event-hours; "
              f"median sum of asks {r['median_sum_ask']}, of bids {r['median_sum_bid']}")
        print(f"  hours where a full set locks a profit after fees: {r['hours_with_arb']} "
              f"({100*r['share_hours']:.2f}%) in {r['events_with_arb']} events; sides {r['by_side']}")
        print(f"  lock per set: median {r['median_lock_c']}c, p90 {r['p90_lock_c']}c; "
              f"still open an hour later: {r['share_lasting_next_hour']}; by year {r['per_year']}")
        print(f"  taking the first opening per event: {r['first_per_event_total_c']}c in total per 1-contract set")
    (HERE / "results").mkdir(exist_ok=True)
    (HERE / "results" / "summary.json").write_text(json.dumps(out, indent=2, default=str))


if __name__ == "__main__":
    main()
