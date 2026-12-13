"""Kalshi monthly CPI markets (KXCPI) vs a public gasoline + core-trend nowcast.

Headline CPI month-over-month (seasonally adjusted) moves mostly with energy,
and retail gasoline prices are public weekly (EIA via FRED ``GASREGW``) long
before the CPI release. The idea: a simple nowcast

    headline_mom = a + b * core_mom_3m_avg(lagged) + c * gas_change_deseasonalized

fitted on 1991-2019 FRED data (before Kalshi existed, so the fit never sees a
market), gives a normal distribution for the print. Each KXCPI market pays YES
if the published one-decimal MoM change is above a strike, i.e. if the
unrounded change >= strike + 0.05. Compare the model probability to the book
the evening before release and buy whichever side has edge > theta after
fees, crossing the spread.

theta is chosen on releases before 2025 only; 2025-2026 releases are out of
sample. We also compare Brier scores of the model and of the market mid.

Caveats: FRED keyless CSV gives the *current* vintage, so past CPI inputs
include later seasonal-factor revisions (small for the lagged core average;
the market outcome itself is Kalshi's own first-print settlement). GASREGW is
monthly-averaged over every week of the reference month, all published before
the release date.

Run: ``python backtest.py``. Backtest only: nothing here places orders.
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
    cached, fee, fetch_candles, norm_cdf, snapshot, summarize, to_unix, trade_pnl, tradable,
)

SERIES = "KXCPI"
FIT_END = "2019-12-01"
SPLIT = pd.Timestamp("2025-01-01", tz="UTC")
THETAS = [0.0, 0.02, 0.05, 0.08, 0.12, 0.16]
DATA = HERE / "data"
HOUR = 3600
MONTHS = {m: i for i, m in enumerate(["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT",
                                      "NOV", "DEC"], start=1)}


def fred(series_id: str) -> pd.Series:
    from vendors.fred import csv_observations

    df = cached(DATA / f"fred_{series_id}.pkl", lambda: csv_observations(series_id))
    return df.set_index(pd.to_datetime(df.date)).value.dropna()


def features() -> pd.DataFrame:
    """Monthly frame indexed by reference month (first of month)."""
    cpi, core, gas = fred("CPIAUCSL"), fred("CPILFESL"), fred("GASREGW")
    f = pd.DataFrame({"head": 100 * cpi.pct_change(), "core": 100 * core.pct_change()})
    f["core3_lag"] = f.core.shift(1).rolling(3).mean()  # months t-1..t-3: all published before t's release
    gas_m = gas.resample("MS").mean()
    f["gas"] = 100 * gas_m.pct_change()
    return f.dropna(subset=["core3_lag", "gas"])


def fit(f: pd.DataFrame) -> dict:
    tr = f.loc[:FIT_END].dropna(subset=["head"])
    gas_season = tr.groupby(tr.index.month).gas.mean()
    X = np.column_stack([np.ones(len(tr)), tr.core3_lag, tr.gas - gas_season.reindex(tr.index.month).to_numpy()])
    beta, *_ = np.linalg.lstsq(X, tr["head"].to_numpy(), rcond=None)
    resid = tr["head"].to_numpy() - X @ beta
    return {"beta": beta.tolist(), "sigma": float(resid.std(ddof=3)), "gas_season": gas_season.to_dict(),
            "n": int(len(tr)), "r2": float(1 - resid.var() / tr["head"].var())}


def predict(model: dict, row: pd.Series, month: int) -> float:
    b = model["beta"]
    return b[0] + b[1] * row.core3_lag + b[2] * (row.gas - model["gas_season"][month])


def ref_month(event: str) -> pd.Timestamp:
    """'KXCPI-26NOV' / 'CPI-22JAN' -> 2026-11-01."""
    code = event.split("-")[-1]
    return pd.Timestamp(year=2000 + int(code[:2]), month=MONTHS[code[2:5]], day=1)


def load_markets() -> tuple[pd.DataFrame, pd.DataFrame]:
    from vendors import get_vendor

    mk = cached(DATA / "markets.pkl", lambda: get_vendor("kalshi").fetch("settled_markets", series_ticker=SERIES))
    mk = mk[mk.result.isin(["yes", "no"]) & (mk.strike_type == "greater")].copy()
    mk["close_ts"] = to_unix(mk.close_time).to_numpy()
    mk["open_ts"] = to_unix(mk.open_time).to_numpy()
    start = np.maximum(mk.open_ts, mk.close_ts - 72 * HOUR)
    cd = cached(DATA / "candles_60.pkl",
                lambda: fetch_candles(mk.ticker.tolist(), start.tolist(), mk.close_ts.tolist(), 60, SERIES))
    return mk, cd


def build(mk: pd.DataFrame, cd: pd.DataFrame, f: pd.DataFrame, model: dict) -> pd.DataFrame:
    by = {t: g for t, g in cd.groupby("ticker")}
    rows = []
    for m in mk.itertuples():
        g = by.get(m.ticker)
        ref = ref_month(m.event_ticker)
        if g is None or ref not in f.index:
            continue
        s = snapshot(g, m.close_ts - 2 * HOUR)  # last quote at least 2h before the 8:30 ET release
        if s is None or not tradable(s.yes_bid_close, s.yes_ask_close):
            continue
        mu = predict(model, f.loc[ref], ref.month)
        p = 1 - norm_cdf((m.floor_strike + 0.05 - mu) / model["sigma"])
        rows.append({"event": m.event_ticker, "ticker": m.ticker, "strike": m.floor_strike, "ref": ref,
                     "close": pd.Timestamp(m.close_ts, unit="s", tz="UTC"), "bid": s.yes_bid_close,
                     "ask": s.yes_ask_close, "mid": (s.yes_bid_close + s.yes_ask_close) / 2,
                     "mu": mu, "p": float(np.clip(p, 0.001, 0.999)), "yes": m.result == "yes"})
    return pd.DataFrame(rows)


def trades(b: pd.DataFrame, theta: float) -> pd.DataFrame:
    out = []
    for r in b.itertuples():
        e_yes = r.p - r.ask - fee(r.ask)
        e_no = (1 - r.p) - (1 - r.bid) - fee(1 - r.bid)
        side, edge = ("yes", e_yes) if e_yes >= e_no else ("no", e_no)
        if edge <= theta:
            continue
        pnl, cost = trade_pnl(side, r.bid, r.ask, r.yes)
        price = r.ask if side == "yes" else 1 - r.bid
        out.append({"event": r.event, "ticker": r.ticker, "side": side, "edge": edge, "pnl": pnl, "cost": cost,
                    "fee_paid": fee(price)})
    return pd.DataFrame(out, columns=["event", "ticker", "side", "edge", "pnl", "cost", "fee_paid"])


def brier(b: pd.DataFrame) -> dict:
    y = b.yes.astype(float)
    return {"n_markets": int(len(b)), "events": int(b.event.nunique()),
            "brier_model": round(float(((b.p - y) ** 2).mean()), 4),
            "brier_market_mid": round(float(((b.mid - y) ** 2).mean()), 4)}


def main() -> None:
    f = features()
    model = fit(f)
    print(f"Nowcast fit on {model['n']} months to {FIT_END}: beta={np.round(model['beta'], 3).tolist()} "
          f"sigma={model['sigma']:.3f}pp R2={model['r2']:.2f}")
    mk, cd = load_markets()
    b = build(mk, cd, f, model)
    ins, oos = b[b.close < SPLIT], b[b.close >= SPLIT]
    print(f"{SERIES}: {mk.event_ticker.nunique()} releases, {len(b)} markets with a two-sided quote 2h before "
          f"release; IS releases {ins.event.nunique()}, OOS releases {oos.event.nunique()}")
    # point-forecast check vs actual published values (Kalshi's own expiration_value)
    act = mk.groupby("event_ticker").expiration_value.first().str.rstrip("%").astype(float)
    pts = b.groupby("event").mu.first()
    err = (pts - act.reindex(pts.index)).dropna()
    print(f"nowcast vs first print: MAE {err.abs().mean():.3f}pp over {len(err)} releases\n")
    print("Brier (lower is better):", json.dumps({"in_sample": brier(ins), "out_of_sample": brier(oos)}))

    grid = []
    for th in THETAS:
        t = trades(ins, th)
        grid.append({"theta": th, "n": len(t), "pnl": round(float(t.pnl.sum()), 2) if len(t) else 0.0})
    grid = pd.DataFrame(grid)
    print("\nIn-sample theta grid:\n" + grid.to_string(index=False))
    best = grid[grid.n >= 10].sort_values("pnl", ascending=False).iloc[0]
    th = float(best.theta)
    is_s, oos_s = summarize(trades(ins, th), f"IS theta={th}"), summarize(trades(oos, th), f"OOS theta={th}")
    print("\n" + json.dumps(is_s) + "\n" + json.dumps(oos_s))
    res = {"model": {k: v for k, v in model.items() if k != "gas_season"}, "split": str(SPLIT.date()),
           "nowcast_mae_pp": round(float(err.abs().mean()), 3),
           "brier": {"in_sample": brier(ins), "out_of_sample": brier(oos)}, "grid_in_sample": grid.to_dict("records"),
           "chosen_theta": th, "in_sample": is_s, "out_of_sample": oos_s,
           "out_of_sample_all_thetas": [summarize(trades(oos, t), f"OOS theta={t}") for t in THETAS]}
    (HERE / "results").mkdir(exist_ok=True)
    (HERE / "results" / "summary.json").write_text(json.dumps(res, indent=2, default=str))


if __name__ == "__main__":
    main()
