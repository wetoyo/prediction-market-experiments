"""Kalshi monthly core PCE markets vs a core-CPI bridge.

Core CPI for a month comes out about two weeks before core PCE for the same
month, and the two measure overlapping prices. The idea: a bridge fitted on
1995-2019 FRED data (before Kalshi existed)

    core_pce_mom = a + b * core_cpi_mom   (same reference month, both SA, %)

gives a normal forecast. Each market pays YES if the one-decimal change is
above a strike, i.e. if the unrounded change >= strike + 0.05. Two entry
times are tested, both fixed in advance:

* ``after_cpi``: 10:00 ET the day after that month's core CPI release (from the
  close time of Kalshi's core CPI event, ``KXCPICORE`` / ``CPICORE``), when
  the bridge has its input and PPI may not be out yet;
* ``pre_release``: the last candle 2 hours before the PCE release.

Buy the side with model edge > theta after the taker fee, crossing the
spread; theta is picked on events that closed before 2025-07-01, the rest is
out of sample.

Caveat: FRED's keyless CSV is the current vintage, so the CPI input includes
later seasonal-factor revisions (usually a few hundredths of a point).
Outcomes are Kalshi's own first-print settlements.

Run: ``VENDORS_PATH=<vendors checkout> python backtest.py``. Backtest only.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(next(p for p in HERE.parents if (p / "shared" / "nowcast.py").exists())))
from shared.kalshi_settled import quotes_at, settled_markets  # noqa: E402
from shared.nowcast import add_trades, evaluate, fmt_eval, prob_above, trades_at  # noqa: E402

DATA = HERE / "data"
SERIES = ["KXPCECORE"]
CPI_SERIES = ["KXCPICORE"]
FIT = ("1995-01-01", "2019-12-31")
SPLIT = pd.Timestamp("2025-07-01", tz="UTC")
THETAS = [0.0, 0.02, 0.05, 0.08, 0.12, 0.16]
ET = "America/New_York"
MONTHS = {m: i for i, m in enumerate(["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT",
                                      "NOV", "DEC"], start=1)}


def fred_csv(series_id: str) -> pd.Series:
    f = DATA / f"{series_id}.csv"
    if not f.exists():
        from shared.kalshi_settled import _vendor
        _vendor()  # puts VENDORS_PATH on sys.path
        from vendors.fred import csv_observations  # noqa: PLC0415

        DATA.mkdir(parents=True, exist_ok=True)
        csv_observations(series_id).to_csv(f, index=False)
    df = pd.read_csv(f)
    df.columns = ["date", "v"]
    return pd.Series(pd.to_numeric(df["v"], errors="coerce").to_numpy(), index=pd.to_datetime(df["date"])).dropna()


def ref_month(event_ticker: str) -> pd.Timestamp:
    """KXPCECORE-26AUG / CPICORE-23SEP / KXCPICORE-25DECT -> first day of that month."""
    code = event_ticker.split("-")[1]
    return pd.Timestamp(2000 + int(code[:2]), MONTHS[code[2:5]], 1)


def strike(row) -> float:
    if not pd.isna(row.get("floor_strike")):
        return float(row["floor_strike"])
    return float(re.search(r"-T(-?[\d.]+)$", row["ticker"]).group(1))


def fit_bridge(pce: pd.Series, cpi: pd.Series) -> dict:
    d = pd.DataFrame({"p": pce.pct_change() * 100, "c": cpi.pct_change() * 100}).dropna()
    f = d[FIT[0]:FIT[1]]
    X = np.c_[np.ones(len(f)), f["c"]]
    b, *_ = np.linalg.lstsq(X, f["p"], rcond=None)
    r = f["p"] - X @ b
    return {"a": float(b[0]), "b": float(b[1]), "sigma": float(r.std(ddof=2)),
            "r2": float(1 - r.var() / f["p"].var()), "n": len(f)}


def main() -> None:
    pce, cpi = fred_csv("PCEPILFE"), fred_csv("CPILFESL")
    cpi_mom = cpi.pct_change() * 100
    fit = fit_bridge(pce, cpi)
    print(f"bridge fit {FIT[0]}..{FIT[1]}: core PCE = {fit['a']:+.3f} + {fit['b']:.3f} * core CPI, "
          f"sigma {fit['sigma']:.4f}, R2 {fit['r2']:.3f}, n {fit['n']}")

    cpi_ev = settled_markets(CPI_SERIES, DATA)
    cpi_release = cpi_ev.groupby(cpi_ev["event_ticker"].map(ref_month))["close_time"].min()

    mk = settled_markets(SERIES, DATA)
    mk["strike"] = mk.apply(strike, axis=1)
    mk["ref"] = mk["event_ticker"].map(ref_month)
    mk["mu"] = fit["a"] + fit["b"] * mk["ref"].map(cpi_mom)
    pce_mom = pce.pct_change() * 100
    mk["actual_fred"] = mk["ref"].map(pce_mom)

    ev = mk.drop_duplicates("event_ticker")
    err = (ev["mu"] - ev["actual_fred"]).dropna()
    print(f"bridge point error vs FRED core PCE over {len(err)} events: MAE {err.abs().mean():.4f}, "
          f"bias {err.mean():+.4f}")

    def after_cpi(row):
        rel = cpi_release.get(row["ref"])
        if rel is None or pd.isna(rel):
            return pd.NaT
        day = rel.tz_convert(ET).normalize() + pd.Timedelta(days=1)
        t = pd.Timestamp(day.year, day.month, day.day, 10, tz=ET).tz_convert("UTC")
        return t if t < row["close_time"] - pd.Timedelta(hours=2) else pd.NaT

    def pre_release(row):
        return row["close_time"] - pd.Timedelta(hours=2)

    results = {"fit": fit, "point_error": {"n": int(len(err)), "mae": float(err.abs().mean())}}
    for name, fn in (("after_cpi", after_cpi), ("pre_release", pre_release)):
        m2 = mk.copy()
        m2["entry"] = m2.apply(fn, axis=1)
        m2 = m2.dropna(subset=["entry", "mu"])
        q = quotes_at(m2, lambda r: r["entry"], DATA / f"quotes_{name}.csv", lookback=pd.Timedelta(hours=12))
        q["p_model"] = prob_above(q["mu"], fit["sigma"], q["strike"] + 0.05)
        d = add_trades(q)
        r = evaluate(d, d["close_time"] < SPLIT, THETAS, min_trades=8)
        print(fmt_eval(f"entry {name}", r))
        # placebo: CPI input from a random other month (theta fixed at the pick)
        if r.get("pick"):
            plac = []
            evs = d["event_ticker"].unique()
            for seed in range(500):
                perm = dict(zip(evs, np.random.default_rng(seed).permutation(evs)))
                mu_ev = d.drop_duplicates("event_ticker").set_index("event_ticker")["mu"]
                pdd = d.copy()
                pdd["p_model"] = prob_above(pdd["event_ticker"].map(perm).map(mu_ev), fit["sigma"], pdd["strike"] + 0.05)
                pdd = add_trades(pdd.drop(columns=["y", "mid", "edge_yes", "edge_no", "pnl_yes", "pnl_no"]))
                t = trades_at(pdd[pdd["close_time"] >= SPLIT], r["pick"]["theta"])
                plac.append(float(t["pnl"].mean()) if len(t) else np.nan)
            plac = np.array(plac)
            r["placebo_mean"] = float(np.nanmean(plac))
            r["placebo_p"] = float(np.nanmean(plac >= r["pick"]["oos"]["mean"]))
            print(f"  placebo (CPI from a random other month, OOS): mean {r['placebo_mean']:+.4f}, "
                  f"share >= observed {r['placebo_p']:.3f}")
        results[name] = r
    (HERE / "results").mkdir(exist_ok=True)
    (HERE / "results" / "summary.json").write_text(json.dumps(results, indent=2, default=float))


if __name__ == "__main__":
    main()
