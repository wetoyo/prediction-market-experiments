"""Kalshi GDP advance-estimate markets priced off the Atlanta Fed's GDPNow.

GDPNow's final nowcast for a quarter is public before BEA's advance estimate.
The idea: Kalshi's GDP strikes ("real GDP growth greater than X%") might not
fully use it, so a normal distribution centred on GDPNow (plus a bias) with a
spread fitted on past nowcast errors could price the strikes better than the
book an hour before the 8:30 ET release.

Data (keyless): Kalshi ``GDP`` (2021-2024) and ``KXGDP`` (2025-2026) settled
markets and hourly candles via the ``kalshi_history`` vendor (wetoyo/vendors);
FRED ``GDPNOW`` (final nowcast per quarter) and ``A191RL1Q225SBEA`` (current
vintage real GDP growth) via ``vendors.fred``. The advance print each market
settled on is Kalshi's ``expiration_value``.

Model: P(advance > X) = Phi((GDPNow + b - X) / s). ``b`` and ``s`` are fitted
on errors known before the Kalshi period:
  * ``fred``: GDPNow vs current-vintage GDP, 2011Q3-2019Q4 (revisions inflate s);
  * ``kalshi_is``: GDPNow vs the advance prints of the in-sample Kalshi events.
In sample: events released before 2024-07-01; out of sample: the rest.

Entry: the last hourly candle ending at or before one hour before the
market's close (the close is a few minutes before the 8:30 ET release).
Buy the side with model edge > theta after the Kalshi taker fee, crossing the
spread; theta picked in sample. P&L per contract, event-clustered bootstrap.
Placebo: each event's nowcast replaced by another event's. Backtest only.

Run: ``VENDORS_PATH=<vendors checkout> python backtest.py``.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(next(p for p in HERE.parents if (p / "shared" / "kalshi_settled.py").exists())))
from shared.kalshi_settled import cluster_bootstrap_mean, quotes_at, taker_fee  # noqa: E402

DATA = HERE / "data"
SPLIT = pd.Timestamp("2024-07-01", tz="UTC")
THETAS = [0.0, 0.03, 0.06, 0.10, 0.15]
MAX_SPREAD = 0.15


def fred(sid: str) -> pd.Series:
    f = DATA / f"{sid}.csv"
    if not f.exists():
        from shared.kalshi_settled import _vendor
        _vendor()  # puts VENDORS_PATH on sys.path
        from vendors.fred import csv_observations
        csv_observations(sid).to_csv(f, index=False)
    df = pd.read_csv(f)
    return pd.Series(pd.to_numeric(df.iloc[:, 1], errors="coerce").to_numpy(),
                     index=pd.to_datetime(df.iloc[:, 0])).dropna()


def markets() -> pd.DataFrame:
    f = DATA / "markets_full.csv"
    if not f.exists():
        from shared.kalshi_settled import _vendor
        v = _vendor()
        pd.concat([v.fetch("series_markets", series_ticker=s) for s in ["GDP", "KXGDP"]],
                  ignore_index=True).to_csv(f, index=False)
    m = pd.read_csv(f)
    m = m[m["result"].isin(["yes", "no"])].copy()
    m["series"] = m["ticker"].str.split("-").str[0]
    m["close_time"] = pd.to_datetime(m["close_time"], utc=True, format="ISO8601")
    m["value"] = pd.to_numeric(m["expiration_value"].astype(str).str.rstrip("%"), errors="coerce")
    m["strike"] = m["ticker"].map(parse_strike)
    m["y"] = (m["result"] == "yes").astype(int)
    return m


def parse_strike(ticker: str) -> float:
    """'GDP-23APR27-TN0.6' -> -0.6, 'KXGDP-26JAN30-T.5' -> 0.5, 'GDP-24APR25-T-1.1' -> -1.1."""
    s = ticker.rsplit("-T", 1)[1]
    neg = s.startswith("N") or s.startswith("-")
    return (-1 if neg else 1) * float(s.lstrip("N-"))


def quarter_of(close: pd.Timestamp) -> pd.Timestamp:
    """The quarter an advance release covers: the one before the release's quarter.
    (Q4 2025's release slipped to 2026-02-20; still the previous quarter.)"""
    q = pd.Timestamp(close.tz_convert(None)).to_period("Q") - 1
    return q.start_time


def phi(x):
    return 0.5 * (1 + np.vectorize(math.erf)(np.asarray(x, float) / math.sqrt(2)))


def fit_errors(err: pd.Series) -> dict:
    e = err.dropna()
    return {"bias": float(e.mean()), "sd": float(e.std(ddof=1)), "n": int(len(e))}


def run(d: pd.DataFrame, nowcast_col: str, fit: dict, theta: float) -> pd.DataFrame:
    p = phi((d[nowcast_col] + fit["bias"] - d["strike"]) / fit["sd"])
    out = d.assign(p_model=p)
    bid, ask = out["yes_bid"], out["yes_ask"]
    edge_yes = out["p_model"] - ask - taker_fee(ask)
    edge_no = (1 - out["p_model"]) - (1 - bid) - taker_fee(1 - bid)
    side = np.where(edge_yes > theta, "yes", np.where(edge_no > theta, "no", ""))
    cost = np.where(side == "yes", ask + taker_fee(ask), (1 - bid) + taker_fee(1 - bid))
    payoff = np.where(side == "yes", out["y"], 1 - out["y"])
    out = out.assign(side=side, pnl=payoff - cost)
    return out[out["side"] != ""]


def summary(t: pd.DataFrame) -> dict:
    if t.empty:
        return {"n": 0, "events": 0}
    b = cluster_bootstrap_mean(t["pnl"].to_numpy(), t["event_ticker"].to_numpy())
    return {"n": int(len(t)), "events": int(t["event_ticker"].nunique()),
            "pnl_c": round(100 * float(t["pnl"].mean()), 2), "boot": b}


def brier(p, y) -> float:
    return float(np.mean((np.asarray(p) - np.asarray(y)) ** 2))


def main() -> None:
    DATA.mkdir(exist_ok=True)
    gdpnow, gdp = fred("GDPNOW"), fred("A191RL1Q225SBEA")
    m = markets()
    m["quarter"] = m["close_time"].map(quarter_of)
    m["gdpnow"] = m["quarter"].map(gdpnow)
    m = m.dropna(subset=["gdpnow", "strike", "value"])
    # consistency: every settled result must agree with "value > strike"
    bad = m[(m["value"] > m["strike"]).astype(int) != m["y"]]
    print(f"markets {len(m)}, events {m['event_ticker'].nunique()}, result/strike mismatches {len(bad)}")

    q = quotes_at(m.drop(columns=["quarter"]), lambda r: (r["close_time"] - pd.Timedelta(hours=1)).floor("h"),
                  DATA / "quotes_close_minus_1h.csv", period_interval=60, lookback=pd.Timedelta(hours=48))
    q = q.merge(m[["ticker", "quarter"]], on="ticker")
    q = q.dropna(subset=["yes_bid", "yes_ask"])
    q = q[(q["yes_ask"] - q["yes_bid"] <= MAX_SPREAD) & (q["yes_ask"] > 0) & (q["yes_bid"] < 1)]
    q["is"] = q["close_time"] < SPLIT
    q["mid"] = (q["yes_bid"] + q["yes_ask"]) / 2
    print(f"quoted (spread <= {MAX_SPREAD}): {len(q)} markets, IS {q['is'].sum()} / OOS {(~q['is']).sum()}")

    ev = m.groupby("event_ticker").agg(close=("close_time", "max"), value=("value", "first"),
                                       gdpnow=("gdpnow", "first"), quarter=("quarter", "first")).sort_values("close")
    ev["err"] = ev["value"] - ev["gdpnow"]
    fred_err = (gdp - gdpnow)["2011-07-01":"2019-10-01"]
    fits = {"fred_2011_2019": fit_errors(fred_err),
            "kalshi_is": fit_errors(ev.loc[ev["close"] < SPLIT, "err"])}
    print("error fits:", json.dumps(fits))
    print("event errors (advance - GDPNow):")
    print(ev[["quarter", "gdpnow", "value", "err"]].assign(quarter=ev["quarter"].dt.date).round(2).to_string())

    res = {"fits": fits, "n_markets_quoted": int(len(q)), "events": ev.reset_index().astype(str).to_dict("records")}
    rng = np.random.default_rng(0)
    for name, fit in fits.items():
        p = phi((q["gdpnow"] + fit["bias"] - q["strike"]) / fit["sd"])
        r = {"brier_model_is": brier(p[q["is"]], q.loc[q["is"], "y"]),
             "brier_mid_is": brier(q.loc[q["is"], "mid"], q.loc[q["is"], "y"]),
             "brier_model_oos": brier(p[~q["is"]], q.loc[~q["is"], "y"]),
             "brier_mid_oos": brier(q.loc[~q["is"], "mid"], q.loc[~q["is"], "y"])}
        grid = {}
        for th in THETAS:
            grid[th] = {"is": summary(run(q[q["is"]], "gdpnow", fit, th)),
                        "oos": summary(run(q[~q["is"]], "gdpnow", fit, th))}
        ok = {th: g["is"] for th, g in grid.items() if g["is"]["n"] >= 10}
        pick = max(ok, key=lambda th: ok[th]["pnl_c"]) if ok else THETAS[0]
        # placebo: shuffle nowcasts across OOS events (200 draws)
        oos = q[~q["is"]].copy()
        evs = oos["event_ticker"].unique()
        nc = oos.groupby("event_ticker")["gdpnow"].first()
        plc = []
        for _ in range(200):
            perm = dict(zip(evs, rng.permutation(nc.loc[evs].to_numpy())))
            t = run(oos.assign(gdpnow=oos["event_ticker"].map(perm)), "gdpnow", fit, pick)
            plc.append(t["pnl"].mean() * 100 if len(t) else np.nan)
        real = grid[pick]["oos"].get("pnl_c", np.nan)
        r.update(theta_pick=pick, grid=grid,
                 placebo_mean_c=float(np.nanmean(plc)),
                 placebo_share_beating_real=float(np.nanmean(np.array(plc) >= real)))
        res[name] = r
        print(f"\n[{name}] bias {fit['bias']:+.2f} sd {fit['sd']:.2f} (n {fit['n']})")
        print(f"  Brier IS model {r['brier_model_is']:.3f} vs mid {r['brier_mid_is']:.3f}; "
              f"OOS model {r['brier_model_oos']:.3f} vs mid {r['brier_mid_oos']:.3f}")
        for th, g in grid.items():
            print(f"  theta {th:.2f}: IS {g['is']}  OOS {g['oos']}")
        print(f"  pick theta {pick}: OOS {grid[pick]['oos']}; placebo mean {r['placebo_mean_c']:.2f}c, "
              f"share >= real {r['placebo_share_beating_real']:.2f}")
    (HERE / "results").mkdir(exist_ok=True)
    (HERE / "results" / "summary.json").write_text(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    main()
