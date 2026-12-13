"""Kalshi AAA gas-price markets: does the market under-price wholesale-to-retail pass-through?

Retail gasoline follows wholesale with a lag of one to three weeks ("rockets and
feathers"). If Kalshi's weekly and monthly AAA national-average markets
(KXAAAGASW, KXAAAGASM) anchor on today's pump price, a recent move in wholesale
gasoline should predict where the settlement lands relative to the market's own
median.

For every settled event:
  * settlement AAA price: between the highest strike that settled YES and the
    lowest that settled NO ("strictly greater than" strikes), take the midpoint;
  * market median at entry: interpolate the strike where the YES mid crosses 50c,
    from hourly candles ending ENTRY_HOURS before close;
  * signal: 14-day change in NY Harbor conventional gasoline spot (FRED DGASNYH),
    using only observations dated at least LAG_DAYS before entry (FRED posts EIA
    spot prices with a few days' delay; RBOB futures are live, so this is a
    conservative stand-in for what a trader knows).

Model (fit on in-sample events only): settle = median + b * signal + noise,
noise ~ Normal(0, sigma). Every strike where the model's probability beats the
touch by EDGE after Kalshi's taker fee is bought (YES at the ask, NO at 1 - bid)
and held to settlement. A b = 0 version (market median, model width only) shows
how much comes from the signal itself.

Grids fixed before looking at results: ENTRY_HOURS in {48, 96}, EDGE = 3c.
In sample: events closing before 2025-07-01. Out of sample: later events.

    VENDORS_PATH=<vendors checkout with kalshi_history> python study.py
"""

from __future__ import annotations

import io
import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import requests

HERE = Path(__file__).resolve().parent
EXP = next(p for p in HERE.parents if p.name == "experiments")
sys.path.insert(0, str(EXP / "shared"))
import kalshi_settled as ks  # noqa: E402

SERIES = ["KXAAAGASW", "KXAAAGASM"]
SPLIT = pd.Timestamp("2025-07-01", tz="UTC")
ENTRY_GRID = [48, 96]
EDGE = 0.03
SIGNAL_DAYS = 14
LAG_DAYS = 3
MIN_STRIKES = 4
DATA = HERE / "data"


def fred(series_id: str) -> pd.Series:
    f = DATA / f"{series_id}.csv"
    if not f.exists():
        DATA.mkdir(parents=True, exist_ok=True)
        r = requests.get("https://fred.stlouisfed.org/graph/fredgraph.csv", params={"id": series_id}, timeout=60)
        r.raise_for_status()
        f.write_text(r.text)
    df = pd.read_csv(f, na_values=".")
    s = pd.Series(pd.to_numeric(df.iloc[:, 1], errors="coerce").to_numpy(), index=pd.to_datetime(df.iloc[:, 0]))
    return s.dropna().sort_index()


def settle_value(ev: pd.DataFrame) -> float:
    """Midpoint between the highest YES strike and the lowest NO strike (NaN if not bracketed)."""
    yes, no = ev.loc[ev.result == "yes", "floor_strike"], ev.loc[ev.result == "no", "floor_strike"]
    if yes.empty or no.empty:
        return math.nan
    lo, hi = yes.max(), no.min()
    return (lo + hi) / 2 if hi > lo else math.nan


def implied_median(ev: pd.DataFrame) -> float:
    """Strike where the (monotone-cleaned) YES mid crosses 0.5, by linear interpolation."""
    e = ev.dropna(subset=["mid"]).sort_values("floor_strike")
    if len(e) < 2:
        return math.nan
    k = e["floor_strike"].to_numpy()
    p = np.minimum.accumulate(e["mid"].to_numpy())  # P(> K) must fall with K
    if p[0] < 0.5 or p[-1] > 0.5:
        return math.nan
    i = int(np.argmax(p <= 0.5))
    if i == 0:
        return float(k[0])
    k0, k1, p0, p1 = k[i - 1], k[i], p[i - 1], p[i]
    return float(k0 + (p0 - 0.5) / (p0 - p1) * (k1 - k0)) if p0 != p1 else float((k0 + k1) / 2)


def signal_at(spot: pd.Series, t: pd.Timestamp) -> float:
    known = spot[spot.index <= (t.tz_convert(None).normalize() - pd.Timedelta(days=LAG_DAYS))]
    if known.empty:
        return math.nan
    last_date = known.index[-1]
    past = known[known.index <= last_date - pd.Timedelta(days=SIGNAL_DAYS)]
    return float(known.iloc[-1] - past.iloc[-1]) if not past.empty else math.nan


def build(hours: int, spot: pd.Series) -> tuple[pd.DataFrame, pd.DataFrame]:
    m = ks.settled_markets(SERIES, DATA)
    m = m.dropna(subset=["floor_strike"])
    n = m.groupby("event_ticker")["ticker"].transform("size")
    m = m[n >= MIN_STRIKES]
    q = ks.quotes_at(m, lambda r: r["close_time"] - pd.Timedelta(hours=hours), DATA / f"quotes_close_minus_{hours}h.csv")
    q["mid"] = np.where((q.yes_bid > 0) & (q.yes_ask < 1) & (q.yes_ask > q.yes_bid), (q.yes_bid + q.yes_ask) / 2, np.nan)
    rows = []
    for ev, g in q.groupby("event_ticker"):
        entry = g["close_time"].iloc[0] - pd.Timedelta(hours=hours)
        rows.append({"event": ev, "series": g["series"].iloc[0], "close_time": g["close_time"].iloc[0],
                     "settle": settle_value(g), "median": implied_median(g), "signal": signal_at(spot, entry),
                     "quoted": int(g["mid"].notna().sum())})
    evs = pd.DataFrame(rows).dropna(subset=["settle", "median", "signal"])
    evs["resid"] = evs["settle"] - evs["median"]
    return q, evs


def ols(x: np.ndarray, y: np.ndarray) -> dict:
    x1 = np.column_stack([np.ones_like(x), x])
    beta, *_ = np.linalg.lstsq(x1, y, rcond=None)
    e = y - x1 @ beta
    n = len(y)
    cov = np.linalg.inv(x1.T @ x1) * (e @ e) / (n - 2)
    return {"a": float(beta[0]), "b": float(beta[1]), "t_b": float(beta[1] / math.sqrt(cov[1, 1])),
            "sigma": float(e.std(ddof=2)), "n": n, "corr": float(np.corrcoef(x, y)[0, 1])}


def trades(q: pd.DataFrame, evs: pd.DataFrame, b: float, sigma: float) -> pd.DataFrame:
    d = ks.trade_table(q.merge(evs[["event", "median", "signal"]], left_on="event_ticker", right_on="event"))
    pred = d["median"] + b * d["signal"]
    z = (d["floor_strike"] - pred) / sigma
    d["model"] = 1 - 0.5 * (1 + np.vectorize(math.erf)(z / math.sqrt(2)))
    fee_yes = ks.taker_fee(d["yes_ask"], ks.CONTRACTS)
    fee_no = ks.taker_fee(1 - d["yes_bid"], ks.CONTRACTS)
    buy_yes = d["model"] - d["yes_ask"] - fee_yes > EDGE
    buy_no = (1 - d["model"]) - (1 - d["yes_bid"]) - fee_no > EDGE
    out = pd.concat([d[buy_yes].assign(side="yes", pnl=d.loc[buy_yes, "pnl_yes"]),
                     d[buy_no].assign(side="no", pnl=d.loc[buy_no, "pnl_no"])])
    return out


def summ(t: pd.DataFrame) -> dict:
    if t.empty:
        return {"n": 0}
    r = ks.cluster_bootstrap_mean(t["pnl"].to_numpy(), t["event_ticker"].to_numpy())
    return {"n": int(len(t)), "events": int(t["event_ticker"].nunique()), "mean_c": round(100 * r["mean"], 2),
            "ci_c": [round(100 * r["lo"], 2), round(100 * r["hi"], 2)], "p": round(r["p"], 3),
            "yes_share": round(float((t["side"] == "yes").mean()), 2)}


def main():
    spot = fred("DGASNYH")
    out = {"split": str(SPLIT.date()), "edge": EDGE, "signal_days": SIGNAL_DAYS, "lag_days": LAG_DAYS, "by_entry": {}}
    for h in ENTRY_GRID:
        q, evs = build(h, spot)
        is_, oos = evs[evs.close_time < SPLIT], evs[evs.close_time >= SPLIT]
        fit = ols(is_["signal"].to_numpy(), is_["resid"].to_numpy())
        oos_fit = ols(oos["signal"].to_numpy(), oos["resid"].to_numpy()) if len(oos) > 5 else {}
        print(f"\n=== entry {h}h before close: events IS {len(is_)}, OOS {len(oos)}")
        print(f"IS  resid ~ signal: b={fit['b']:.3f} (t {fit['t_b']:.2f}), corr {fit['corr']:.3f}, "
              f"sigma ${fit['sigma']:.4f}, mean resid ${is_['resid'].mean():.4f}")
        if oos_fit:
            print(f"OOS resid ~ signal (reference): b={oos_fit['b']:.3f} (t {oos_fit['t_b']:.2f}), corr {oos_fit['corr']:.3f}")
        full = ols(evs["signal"].to_numpy(), evs["resid"].to_numpy())
        print(f"ALL resid ~ signal: b={full['b']:.3f} (t {full['t_b']:.2f}), corr {full['corr']:.3f}, n {full['n']}")
        res = {"events_is": len(is_), "events_oos": len(oos), "is_fit": fit, "oos_fit_reference": oos_fit,
               "full_sample_fit": full}
        ev_is, ev_oos = set(is_["event"]), set(oos["event"])
        for name, b in (("signal", fit["b"]), ("width_only_b0", 0.0)):
            t = trades(q, evs, b, fit["sigma"])
            res[name] = {"is": summ(t[t.event_ticker.isin(ev_is)]), "oos": summ(t[t.event_ticker.isin(ev_oos)])}
            print(f"  {name:14s} IS {res[name]['is']}\n  {'':14s} OOS {res[name]['oos']}")
        out["by_entry"][str(h)] = res
    (HERE / "results.json").write_text(json.dumps(out, indent=2, default=float))


if __name__ == "__main__":
    main()
