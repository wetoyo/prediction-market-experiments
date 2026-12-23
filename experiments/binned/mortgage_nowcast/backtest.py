"""Kalshi weekly 30-year mortgage rate markets vs a 10-year Treasury nowcast.

Freddie Mac's PMMS 30-year rate (published Thursday noon ET) tracks the
10-year Treasury yield over the survey week, and the daily 10-year yield is
public every evening. The idea: a regression fitted on 2000-2020 FRED data
(before any Kalshi market existed)

    dPMMS_t = a + b0 * dX_t + b1 * dX_{t-1},  X_t = mean DGS10 over Thu..Wed before release

gives a normal forecast for this week's print. Each market pays YES if the
two-decimal PMMS rate is above a strike, i.e. if the value >= strike + 0.005.
Compare the model with the book on Thursday morning (09:00 ET, or 30 minutes
before the market's close if that is earlier) and buy the side with edge >
theta after the taker fee, crossing the spread.

Series: ``KXFRM`` (2021-07..2024-02, tickers FRM-...) and ``KX30YMORTW``
(2026-08..2026-12). In-sample: events before 2023-01-01 (theta picked there);
out-of-sample: 2023 onward. A placebo feeds the model a random other week's
yield change.

Yields: a day's DGS10 counts as known from 18:00 ET that day (Treasury posts
its daily par curve in the afternoon; FRED copies it the next day). PMMS
values are never revised, and last week's print comes from FRED.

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
from shared.nowcast import add_trades, evaluate, fmt_eval, prob_above  # noqa: E402

DATA = HERE / "data"
SERIES = ["KXFRM", "KX30YMORTW"]
FIT = ("2000-01-01", "2020-12-31")
SPLIT = pd.Timestamp("2023-01-01", tz="UTC")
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

        csv_observations(series_id).rename(columns={"value": series_id})[["date", series_id]].to_csv(f, index=False)
    df = pd.read_csv(f)
    df.columns = ["date", "v"]
    s = pd.to_numeric(df["v"], errors="coerce")
    return pd.Series(s.to_numpy(), index=pd.to_datetime(df["date"])).dropna()


def window_mean(y: pd.Series, release: pd.Timestamp, known_until: pd.Timestamp | None = None) -> float:
    """Mean DGS10 over the Thursday..Wednesday before ``release`` (a date), using only days known by then."""
    s = y[(y.index > release - pd.Timedelta(days=7)) & (y.index < release)]
    if known_until is not None:
        s = s[s.index <= known_until]
    return float(s.mean()) if len(s) else np.nan


def fit_model(m: pd.Series, y: pd.Series) -> dict:
    rows = []
    for t in m.index[(m.index >= FIT[0]) & (m.index <= FIT[1])]:
        prev = t - pd.Timedelta(days=7)
        if prev not in m.index:
            continue
        x0, x1, x2 = window_mean(y, t), window_mean(y, prev), window_mean(y, prev - pd.Timedelta(days=7))
        rows.append((m[t] - m[prev], x0 - x1, x1 - x2))
    d = pd.DataFrame(rows, columns=["dm", "dx", "dx1"]).dropna()
    X = np.c_[np.ones(len(d)), d["dx"], d["dx1"]]
    b, *_ = np.linalg.lstsq(X, d["dm"], rcond=None)
    r = d["dm"] - X @ b
    return {"a": float(b[0]), "b0": float(b[1]), "b1": float(b[2]), "sigma": float(r.std(ddof=3)),
            "r2": float(1 - r.var() / d["dm"].var()), "n": len(d)}


def release_date(event_ticker: str) -> pd.Timestamp:
    """FRM-21SEP02 / KX30YMORTW-26OCT15 -> 2021-09-02 / 2026-10-15."""
    code = event_ticker.split("-")[-1]
    return pd.Timestamp(2000 + int(code[:2]), MONTHS[code[2:5]], int(code[5:7]))


def strike(row) -> float:
    if not pd.isna(row.get("floor_strike")):
        return float(row["floor_strike"])
    return float(re.search(r"-T([\d.]+)$", row["ticker"]).group(1))


def entry_time(row) -> pd.Timestamp:
    rel = release_date(row["event_ticker"])
    at_9 = pd.Timestamp(rel.year, rel.month, rel.day, 9, tz=ET).tz_convert("UTC")
    return min(at_9, row["close_time"] - pd.Timedelta(minutes=30))


def model_probs(d: pd.DataFrame, m: pd.Series, y: pd.Series, fit: dict, shuffle_seed: int | None = None) -> pd.Series:
    """P(YES) per market. With ``shuffle_seed`` the yield changes are drawn from a random other event (placebo)."""
    feats = {}
    for ev, g in d.groupby("event_ticker"):
        rel = release_date(ev)
        entry = g["entry_ts"].iloc[0]
        known = pd.Timestamp(entry.tz_convert(ET).date()) if entry.tz_convert(ET).hour >= 18 else \
            pd.Timestamp(entry.tz_convert(ET).date()) - pd.Timedelta(days=1)
        prev = rel - pd.Timedelta(days=7)
        last = m.get(prev, np.nan)
        x0, x1, x2 = window_mean(y, rel, known), window_mean(y, prev), window_mean(y, prev - pd.Timedelta(days=7))
        feats[ev] = (last, x0 - x1, x1 - x2)
    f = pd.DataFrame(feats, index=["last", "dx", "dx1"]).T
    if shuffle_seed is not None:
        perm = np.random.default_rng(shuffle_seed).permutation(len(f))
        f[["dx", "dx1"]] = f[["dx", "dx1"]].to_numpy()[perm]
    f["mu"] = f["last"] + fit["a"] + fit["b0"] * f["dx"] + fit["b1"] * f["dx1"]
    mu = d["event_ticker"].map(f["mu"])
    return pd.Series(prob_above(mu, fit["sigma"], d["strike"] + 0.005), index=d.index), f


def main() -> None:
    DATA.mkdir(exist_ok=True)
    m, y = fred_csv("MORTGAGE30US"), fred_csv("DGS10")
    fit = fit_model(m, y)
    print(f"model fit {FIT[0]}..{FIT[1]}: dPMMS = {fit['a']:+.4f} + {fit['b0']:.3f} dX + {fit['b1']:.3f} dX(-1), "
          f"sigma {fit['sigma']:.4f}, R2 {fit['r2']:.3f}, n {fit['n']}")

    mk = settled_markets(SERIES, DATA)
    mk["strike"] = mk.apply(strike, axis=1)
    q = quotes_at(mk, entry_time, DATA / "quotes.csv")
    q["entry_ts"] = pd.to_datetime(q["entry_ts"], utc=True)
    q["release"] = q["event_ticker"].map(release_date)
    q["p_model"], feats = model_probs(q, m, y, fit)
    # sanity: model mean vs the actual print, from FRED
    feats["actual"] = [m.get(release_date(ev), np.nan) for ev in feats.index]
    err = (feats["mu"] - feats["actual"]).dropna()
    print(f"point forecast vs actual print over {len(err)} events: MAE {err.abs().mean():.4f}, "
          f"bias {err.mean():+.4f}, sd {err.std():.4f}")

    d = add_trades(q)
    is_mask = d["close_time"] < SPLIT
    r = evaluate(d, is_mask, THETAS)
    print(fmt_eval("model vs book", r))

    # placebo: same model, yield changes from a random other event; theta fixed at the pick
    plac = []
    if r.get("pick"):
        from shared.nowcast import trades_at  # noqa: PLC0415

        for seed in range(200):
            pq = q.copy()
            pq["p_model"], _ = model_probs(pq, m, y, fit, shuffle_seed=seed)
            pd_ = add_trades(pq)
            t = trades_at(pd_[pd_["close_time"] >= SPLIT], r["pick"]["theta"])
            plac.append(float(t["pnl"].mean()) if len(t) else np.nan)
        plac = np.array(plac)
        obs = r["pick"]["oos"]["mean"]
        print(f"placebo (shuffled yield changes, OOS, theta {r['pick']['theta']}): mean {np.nanmean(plac):+.4f}, "
              f"share >= observed {np.nanmean(plac >= obs):.3f}")

    out = {"fit": fit, "point_error": {"n": int(len(err)), "mae": float(err.abs().mean()), "bias": float(err.mean())},
           "eval": r, "placebo_mean": float(np.nanmean(plac)) if len(plac) else None,
           "placebo_p": float(np.nanmean(plac >= r["pick"]["oos"]["mean"])) if len(plac) else None}
    (HERE / "results").mkdir(exist_ok=True)
    (HERE / "results" / "summary.json").write_text(json.dumps(out, indent=2, default=float))


if __name__ == "__main__":
    main()
