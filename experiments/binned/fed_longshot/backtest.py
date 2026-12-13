"""Favourite-longshot bias in Kalshi Fed funds markets (KXFED).

KXFED markets ask "is the upper bound of the fed funds target above X% after
meeting M?"; KXFEDDECISION asks "cut / hold / hike by N bp at meeting M?". Both
are pooled. The classic betting-market bias says cheap contracts (longshots)
are overpriced, so buying the favourite side of every cheap contract should
earn a premium. This backtest:

1. pulls every settled KXFED market (live + /historical endpoints) and its
   daily bid/ask candles through the vendors ``kalshi`` vendor;
2. snapshots each market ``h`` days before it closes (last daily candle that
   ended at least ``h`` days before close, so no look-ahead);
3. shows calibration (price bucket vs how often YES happened);
4. trades two rules, crossing the spread and paying Kalshi taker fees:
   - ``fade_longshot``: yes ask <= p_max -> buy NO at 1 - yes bid;
   - ``buy_longshot``: yes ask <= p_max -> buy YES at the ask (control);
5. picks (h, p_max) on meetings that closed before 2025 only, then reports the
   2025-2026 meetings out of sample, with an event-clustered bootstrap p-value.

Run: ``python backtest.py`` (or name series: ``python backtest.py KXFED``) (first run fetches ~450 markets, a few minutes).
Backtest only: nothing here places orders.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(next(p for p in HERE.parents if (p / "shared" / "kalshi_history.py").exists())))
from shared.kalshi_history import (  # noqa: E402
    cached, fee, fetch_candles, snapshot, summarize, to_unix, trade_pnl, tradable,
)

SERIES = sys.argv[1:] or ["KXFED", "KXFEDDECISION"]  # pooled: rate-level thresholds + cut/hold/hike
MIN_TRADES = 15
SPLIT = pd.Timestamp("2025-01-01", tz="UTC")
HORIZONS_DAYS = [1, 3, 7, 14, 28]
P_MAX = [0.03, 0.05, 0.10, 0.15, 0.20, 0.30]
DATA = HERE / "data"
DAY = 86400


def load() -> tuple[pd.DataFrame, pd.DataFrame]:
    parts = [load_series(s) for s in SERIES]
    return pd.concat([p[0] for p in parts], ignore_index=True), pd.concat([p[1] for p in parts], ignore_index=True)


def load_series(series: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    from vendors import get_vendor

    data = DATA / series
    mk = cached(data / "markets.pkl", lambda: get_vendor("kalshi").fetch("settled_markets", series_ticker=series))
    mk = mk[mk.result.isin(["yes", "no"])].copy()
    mk["open_ts"] = to_unix(mk.open_time).to_numpy()
    mk["close_ts"] = to_unix(mk.close_time).to_numpy()
    # only the last 60 days of each market matter for the horizons tested
    start = np.maximum(mk.open_ts, mk.close_ts - 60 * DAY)
    cd = cached(data / "candles_1440.pkl",
                lambda: fetch_candles(mk.ticker.tolist(), start.tolist(), mk.close_ts.tolist(), 1440, series))
    return mk, cd


def snapshots(mk: pd.DataFrame, cd: pd.DataFrame) -> pd.DataFrame:
    by = {t: g for t, g in cd.groupby("ticker")}
    rows = []
    for m in mk.itertuples():
        g = by.get(m.ticker)
        if g is None:
            continue
        for h in HORIZONS_DAYS:
            s = snapshot(g, m.close_ts - h * DAY)
            if s is None or not tradable(s.yes_bid_close, s.yes_ask_close):
                continue
            rows.append({
                "ticker": m.ticker, "event": m.event_ticker, "h": h,
                "close": pd.Timestamp(m.close_ts, unit="s", tz="UTC"),
                "bid": s.yes_bid_close, "ask": s.yes_ask_close,
                "mid": (s.yes_bid_close + s.yes_ask_close) / 2, "yes": m.result == "yes",
            })
    return pd.DataFrame(rows)


def trades(snap: pd.DataFrame, rule: str, h: int, p_max: float) -> pd.DataFrame:
    s = snap[(snap.h == h) & (snap.ask <= p_max)]
    side = "no" if rule == "fade_longshot" else "yes"
    out = []
    for r in s.itertuples():
        pnl, cost = trade_pnl(side, r.bid, r.ask, r.yes)
        price = r.ask if side == "yes" else 1 - r.bid
        out.append({"event": r.event, "ticker": r.ticker, "close": r.close, "pnl": pnl, "cost": cost,
                    "fee_paid": fee(price)})
    return pd.DataFrame(out, columns=["event", "ticker", "close", "pnl", "cost", "fee_paid"])


def fair_odds_check(snap: pd.DataFrame, h: int, p_max: float) -> dict:
    """If the market mid were the true probability, how likely is the observed longshot record?

    The event bootstrap can't see risk when every trade won, so this asks the
    direct question: chance of <= the observed number of YES outcomes under the
    market's own mids (Poisson-binomial, exact by convolution).
    """
    s = snap[(snap.h == h) & (snap.ask <= p_max)]
    if s.empty:
        return {}
    dist = np.array([1.0])
    for q in s.mid:
        dist = np.convolve(dist, [1 - q, q])
    k = int(s.yes.sum())
    return {"n": int(len(s)), "expected_yes_at_mid": round(float(s.mid.sum()), 2), "observed_yes": k,
            "p_at_most_observed_if_mid_fair": round(float(dist[: k + 1].sum()), 4),
            "mean_no_price": round(float((1 - s.bid).mean()), 3),
            "loss_per_upset_in_wins": round(float((1 - s.bid).mean() / max(1e-9, s.bid.mean())), 1)}


def calibration(snap: pd.DataFrame, h: int) -> pd.DataFrame:
    s = snap[snap.h == h]
    bins = [0, 0.05, 0.10, 0.20, 0.40, 0.60, 0.80, 0.90, 0.95, 1.0]
    s = s.assign(bucket=pd.cut(s.mid, bins))
    return s.groupby("bucket", observed=True).agg(n=("yes", "size"), mean_mid=("mid", "mean"),
                                                  yes_rate=("yes", "mean"), events=("event", "nunique"))


def main() -> None:
    mk, cd = load()
    snap = snapshots(mk, cd)
    ins, oos = snap[snap.close < SPLIT], snap[snap.close >= SPLIT]
    print(f"{'+'.join(SERIES)}: {mk.event_ticker.nunique()} meetings, {len(mk)} settled markets, "
          f"{snap[snap.h == 7].ticker.nunique()} tradable at h=7d")
    print(f"in-sample meetings: {ins.event.nunique()}  out-of-sample meetings: {oos.event.nunique()}\n")

    print("Calibration, all meetings, h=7 days (mid price vs YES rate):")
    print(calibration(snap, 7).round(3).to_string(), "\n")

    grid = []
    for rule in ["fade_longshot", "buy_longshot"]:
        for h in HORIZONS_DAYS:
            for p in P_MAX:
                t = trades(ins, rule, h, p)
                grid.append({"rule": rule, "h": h, "p_max": p, "n": len(t),
                             "pnl": round(t.pnl.sum(), 2) if len(t) else 0.0})
    grid = pd.DataFrame(grid)
    print("In-sample grid (total $ P&L per 1 contract per signal):")
    print(grid.pivot_table(index=["rule", "h"], columns="p_max", values="pnl").to_string(), "\n")

    results = {"series": SERIES, "min_trades_for_selection": MIN_TRADES, "split": str(SPLIT.date()), "grid_in_sample": grid.to_dict("records"), "chosen": {}}
    n_tests = len(grid)
    for rule in ["fade_longshot", "buy_longshot"]:
        g = grid[(grid.rule == rule) & (grid.n >= MIN_TRADES)]
        best = g.sort_values("pnl", ascending=False).iloc[0]
        h, p = int(best.h), float(best.p_max)
        is_s = summarize(trades(ins, rule, h, p), f"{rule} IS h={h} p_max={p}")
        oos_s = summarize(trades(oos, rule, h, p), f"{rule} OOS h={h} p_max={p}")
        fair = {"in_sample": fair_odds_check(ins, h, p), "out_of_sample": fair_odds_check(oos, h, p)}
        results["chosen"][rule] = {"h": h, "p_max": p, "in_sample": is_s, "out_of_sample": oos_s,
                                   "fair_odds_check": fair, "grid_size": n_tests}
        print(json.dumps(is_s))
        print(json.dumps(oos_s))
        print("fair-odds check:", json.dumps(fair))
    oos_rows = trades(oos, "fade_longshot", results["chosen"]["fade_longshot"]["h"],
                      results["chosen"]["fade_longshot"]["p_max"])
    print("\nOOS fade_longshot trades:\n" + oos_rows.round(4).to_string(index=False))
    results["calibration_h7"] = calibration(snap, 7).reset_index().astype({"bucket": str}).to_dict("records")
    (HERE / "results").mkdir(exist_ok=True)
    (HERE / "results" / "summary.json").write_text(json.dumps(results, indent=2, default=str))


if __name__ == "__main__":
    main()
