"""Kalshi weekly initial jobless claims markets vs a naive time-series forecast.

Initial claims are persistent: next week's print is mostly last week's print
plus noise. The idea: the market may over-react to the consensus story, so a
mechanical forecast

    log claims_t = w * log claims_{t-1} + (1 - w) * log avg(claims_{t-1..t-4}) + e

with ``w`` and the empirical residual distribution fitted on FRED ``ICSA``
1995-2019 (before any Kalshi market) could price the brackets better than
the book the afternoon before the release.

Real-time inputs: the four prior weeks come from the settlement values of
the preceding Kalshi events (first prints, as the market saw them), so the
model never uses revised data; an event without four consecutive prior
events is skipped.

Markets: ``KXJOBLESS`` (2021-07..2022-12, "greater than X") is in-sample,
``KXJOBLESSCLAIMS`` (2025-06..2026-12, "at least X") is out of sample. Claims
are reported to the nearest thousand, so "greater than X" means >= X + 1000
and the forecast threshold is X + 500; "at least X" uses X - 500.

Entry: 16:00 ET the day before the Thursday release (or one hour before the
market's close if earlier). Buy the side with model edge > theta after the
taker fee, crossing the spread; theta is picked in sample. A placebo shifts
every event's inputs to a random other event of the same series.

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
from shared.nowcast import add_trades, evaluate, fmt_eval, trades_at  # noqa: E402

DATA = HERE / "data"
IS_SERIES, OOS_SERIES = "KXJOBLESS", "KXJOBLESSCLAIMS"
FIT = ("1995-01-01", "2019-12-31")
WEIGHTS = [0.0, 0.25, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0]
THETAS = [0.0, 0.02, 0.05, 0.08, 0.12, 0.16]
ET = "America/New_York"
MONTHS = {m: i for i, m in enumerate(["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT",
                                      "NOV", "DEC"], start=1)}


def icsa() -> pd.Series:
    f = DATA / "ICSA.csv"
    if not f.exists():
        from shared.kalshi_settled import _vendor
        _vendor()  # puts VENDORS_PATH on sys.path
        from vendors.fred import csv_observations  # noqa: PLC0415

        DATA.mkdir(parents=True, exist_ok=True)
        csv_observations("ICSA").to_csv(f, index=False)
    df = pd.read_csv(f)
    df.columns = ["date", "v"]
    return pd.Series(pd.to_numeric(df["v"], errors="coerce").to_numpy(), index=pd.to_datetime(df["date"])).dropna()


def fit_model(claims: pd.Series) -> dict:
    s = np.log(claims)
    lag1 = s.shift(1)
    avg4 = np.log(claims.rolling(4).mean().shift(1))
    best = None
    for w in WEIGHTS:
        r = (s - (w * lag1 + (1 - w) * avg4))[FIT[0]:FIT[1]].dropna()
        if best is None or r.std() < best[1].std():
            best = (w, r)
    w, r = best
    return {"w": w, "resid": r.to_numpy(), "sd": float(r.std()), "n": len(r)}


def p_at_least(forecast_log: np.ndarray, threshold: np.ndarray, resid: np.ndarray) -> np.ndarray:
    """P(claims >= threshold) from the empirical residual distribution around the log forecast."""
    gap = np.log(threshold) - forecast_log
    srt = np.sort(resid)
    return 1 - np.searchsorted(srt, gap, side="left") / len(srt)


def forecast_log(prev4: np.ndarray, w: float) -> float:
    """prev4 = claims for t-1, t-2, t-3, t-4 (first prints)."""
    return w * np.log(prev4[0]) + (1 - w) * np.log(np.mean(prev4))


def parse_value(v) -> float:
    """'225,000' -> 225000. Settlement text that is not a plain number (e.g. 'At least 200000') -> NaN."""
    m = re.fullmatch(r"\s*([\d,]+(?:\.\d+)?)\s*", str(v))
    return float(m.group(1).replace(",", "")) if m else np.nan


def week_ending(event_ticker: str) -> pd.Timestamp:
    """JOBLESS-22NOV26 -> 2022-11-26 (week ending). KXJOBLESSCLAIMS-26OCT08 is the release date: week ends 5 days earlier."""
    code = event_ticker.split("-")[-1]
    d = pd.Timestamp(2000 + int(code[:2]), MONTHS[code[2:5]], int(code[5:7]))
    return d if event_ticker.startswith("JOBLESS") else d - pd.Timedelta(days=5)


def threshold(row) -> float:
    if row["event_ticker"].startswith("JOBLESS"):
        raw = re.search(r"-C([\d.,]+)K?$", row["ticker"]).group(1).replace(",", "")
        x = float(raw) * (1000 if float(raw) < 10_000 else 1)   # C240 / C200K are thousands, C220,000 is not
        return x + 500          # "greater than X", reported to the nearest 1000
    return float(row["floor_strike"]) - 500   # "at least X"


def entry_time(row) -> pd.Timestamp:
    rel = week_ending(row["event_ticker"]) + pd.Timedelta(days=5)   # Thursday release
    day = rel - pd.Timedelta(days=1)
    t = pd.Timestamp(day.year, day.month, day.day, 16, tz=ET).tz_convert("UTC")
    return min(t, row["close_time"] - pd.Timedelta(hours=1))


def event_inputs(mk: pd.DataFrame) -> pd.DataFrame:
    """Per event: the four prior first prints from the chain of preceding events, and the settled value."""
    ev = mk.drop_duplicates("event_ticker")[["event_ticker", "series", "expiration_value"]].copy()
    ev["week"] = ev["event_ticker"].map(week_ending)
    ev["value"] = ev["expiration_value"].map(parse_value)
    by_week = dict(zip(ev["week"], ev["value"]))
    prevs = []
    for wk in ev["week"]:
        p = [by_week.get(wk - pd.Timedelta(weeks=k), np.nan) for k in range(1, 5)]
        prevs.append(p)
    ev[["p1", "p2", "p3", "p4"]] = np.array(prevs)
    return ev.set_index("event_ticker")


def main() -> None:
    fit = fit_model(icsa())
    print(f"model fit {FIT[0]}..{FIT[1]}: w = {fit['w']} (lag-1 weight vs 4-week mean), "
          f"residual sd {fit['sd']:.4f} log, n {fit['n']}, empirical residual distribution")

    mk = settled_markets([IS_SERIES, OOS_SERIES], DATA)
    ev = event_inputs(mk)
    ok = ev[["p1", "p2", "p3", "p4"]].notna().all(axis=1)
    ev["f"] = np.nan
    ev.loc[ok, "f"] = [forecast_log(r, fit["w"]) for r in ev.loc[ok, ["p1", "p2", "p3", "p4"]].to_numpy()]
    good = ev.dropna(subset=["f", "value"])
    err = np.log(good["value"]) - good["f"]
    for s in (IS_SERIES, OOS_SERIES):
        e = err[good["series"] == s]
        print(f"  {s}: {len(e)} events with 4 prior prints; log error mean {e.mean():+.4f}, sd {e.std():.4f}")

    mk = mk[mk["event_ticker"].isin(good.index)].copy()
    mk["thr"] = mk.apply(threshold, axis=1)
    q = quotes_at(mk, entry_time, DATA / "quotes.csv")
    q["f"] = q["event_ticker"].map(ev["f"])
    q["p_model"] = p_at_least(q["f"].to_numpy(), q["thr"].to_numpy(), fit["resid"])
    d = add_trades(q)
    is_mask = d["series"] == IS_SERIES
    r = evaluate(d, is_mask, THETAS)
    print(fmt_eval("naive model vs book", r))

    out = {"fit": {k: v for k, v in fit.items() if k != "resid"}, "eval": r}
    if r.get("pick"):
        plac = []
        for seed in range(500):
            pq = d.drop(columns=["y", "mid", "edge_yes", "edge_no", "pnl_yes", "pnl_no"]).copy()
            oos_ev = pq.loc[~is_mask, "event_ticker"].unique()
            perm = dict(zip(oos_ev, np.random.default_rng(seed).permutation(oos_ev)))
            pq = pq[~is_mask]
            pq["p_model"] = p_at_least(pq["event_ticker"].map(perm).map(ev["f"]).to_numpy(), pq["thr"].to_numpy(),
                                       fit["resid"])
            t = trades_at(add_trades(pq), r["pick"]["theta"])
            plac.append(float(t["pnl"].mean()) if len(t) else np.nan)
        plac = np.array(plac)
        out["placebo_mean"] = float(np.nanmean(plac))
        out["placebo_p"] = float(np.nanmean(plac >= r["pick"]["oos"]["mean"]))
        print(f"placebo (inputs from a random other OOS week): mean {out['placebo_mean']:+.4f}, "
              f"share >= observed {out['placebo_p']:.3f}")
    (HERE / "results").mkdir(exist_ok=True)
    (HERE / "results" / "summary.json").write_text(json.dumps(out, indent=2, default=float))


if __name__ == "__main__":
    main()
