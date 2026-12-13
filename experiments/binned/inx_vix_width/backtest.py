"""Kalshi daily S&P 500 range markets (KXINX) vs a VIX-implied lognormal.

Each KXINX event (e.g. ``KXINX-26DEC10H1600``) lists 25-point brackets for the
S&P 500 official close that day. VIX is the market's own 30-day implied vol.
If Kalshi's bracket prices put too much (or too little) weight near the prior
close compared with a lognormal of width ``k * VIX / sqrt(252)`` centred on
the prior close, buying the cheap side should pay after spread and fees.

Decision time: the last hourly candle that ended by ``max(open + 2h, 05:30 UTC)``
(about 00:30-01:30 ET), so the prior close (FRED ``SP500``) and VIX close
(``VIXCLS``) are known and overnight futures have moved little. Every trade
crosses the spread and pays the Kalshi taker fee; one contract per signal.

Sampling: fetching every bracket of every day is ~24k candle calls, so we take
every 5th trading day and only "between" brackets whose middle is within
1.25 sigma of the prior close (the ones that trade). (k, theta) are chosen on
events before 2025 only; 2025-2026 is out of sample. Significance: bootstrap
over whole days (all brackets of a day settle on one number).

Run: ``python backtest.py``. Backtest only: nothing here places orders.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(next(p for p in HERE.parents if (p / "shared" / "kalshi_history.py").exists())))
from shared.kalshi_history import (  # noqa: E402
    cached, fee, fetch_candles, norm_cdf, snapshot, summarize, to_unix, trade_pnl, tradable,
)

SERIES = "KXINX"
SPLIT = pd.Timestamp("2025-01-01", tz="UTC")
EVERY_NTH_DAY = 5
NEAR_SIGMA = 1.25
K_GRID = [0.6, 0.7, 0.8, 0.9, 1.0, 1.1, 1.25]
THETAS = [0.0, 0.02, 0.04, 0.06, 0.08, 0.10]
DATA = HERE / "data"
HOUR = 3600
MONTHS = {m: i for i, m in enumerate(["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT",
                                      "NOV", "DEC"], start=1)}


def fred(series_id: str) -> pd.Series:
    from vendors.fred import csv_observations

    df = cached(DATA / f"fred_{series_id}.pkl", lambda: csv_observations(series_id))
    return df.set_index(pd.to_datetime(df.date)).value.dropna()


def event_date(event: str) -> pd.Timestamp | None:
    """Daily close events -> their date: 'KXINX-26DEC10H1600', 'KXINX-25JAN17', 'INXD-23NOV13', 'INX-22MAY02'.

    Weekly (INXW) and non-4pm (H1200 ...) events return None.
    """
    prefix, code = event.split("-", 1)[0], event.split("-")[-1]
    if prefix not in ("INX", "INXD", "KXINX") or ("H" in code[7:] and not code.endswith("H1600")):
        return None
    try:
        return pd.Timestamp(year=2000 + int(code[:2]), month=MONTHS[code[2:5]], day=int(code[5:7]))
    except (KeyError, ValueError):
        return None


def bracket_prob(lo: float, hi: float, s0: float, sigma: float) -> float:
    """P(lo <= S_T <= hi) for log S_T ~ N(log s0 - sigma^2/2, sigma^2)."""
    def cdf(x: float) -> float:
        if x <= 0:
            return 0.0
        return norm_cdf((math.log(x / s0) + 0.5 * sigma**2) / sigma)
    return max(0.0, cdf(hi) - cdf(lo))


def universe() -> pd.DataFrame:
    from vendors import get_vendor

    mk = cached(DATA / "markets.pkl", lambda: get_vendor("kalshi").fetch("settled_markets", series_ticker=SERIES))
    mk = mk[mk.result.isin(["yes", "no"]) & (mk.strike_type == "between")].copy()
    mk["date"] = mk.event_ticker.map(event_date)
    mk = mk.dropna(subset=["date"])
    spx, vix = fred("SP500"), fred("VIXCLS")
    days = sorted(mk.date.unique())
    keep = set(days[::EVERY_NTH_DAY])
    mk = mk[mk.date.isin(keep)].copy()
    prev = []
    for d in mk.date:
        s = spx[spx.index < d]
        v = vix[vix.index < d]
        prev.append((s.iloc[-1] if len(s) else np.nan, v.iloc[-1] if len(v) else np.nan,
                     s.index[-1] if len(s) else pd.NaT))
    mk["s0"], mk["vix0"], mk["prev_day"] = zip(*prev)
    mk = mk.dropna(subset=["s0", "vix0"])
    mk = mk[(d := (mk.date - mk.prev_day).dt.days) <= 4]  # skip events whose prior close is missing in FRED
    mk["sig_pts"] = mk.s0 * mk.vix0 / 100 / math.sqrt(252)
    mid = (mk.floor_strike + mk.cap_strike) / 2
    mk = mk[(mid - mk.s0).abs() <= NEAR_SIGMA * mk.sig_pts].copy()
    mk["open_ts"] = to_unix(mk.open_time).to_numpy()
    day_ts = to_unix(mk.date.dt.tz_localize("UTC")).to_numpy()
    # 2h after the market opens, but never before 05:30 UTC on the day (prior close and VIX long known)
    mk["decision_ts"] = np.maximum(mk.open_ts + 2 * HOUR, day_ts + int(5.5 * HOUR))
    mk = mk[mk.decision_ts < day_ts + 13 * HOUR]  # and always before the 9:30 ET open
    return mk


def build() -> pd.DataFrame:
    mk = universe()
    cd = cached(DATA / f"candles_60_every{EVERY_NTH_DAY}.pkl",
                lambda: fetch_candles(mk.ticker.tolist(),
                                      np.maximum(mk.open_ts, mk.decision_ts - 6 * HOUR).tolist(),
                                      (mk.decision_ts + HOUR).tolist(), 60, SERIES))
    by = {t: g for t, g in cd.groupby("ticker")} if not cd.empty else {}
    rows = []
    for m in mk.itertuples():
        g = by.get(m.ticker)
        if g is None:
            continue
        s = snapshot(g, m.decision_ts)
        if s is None or not tradable(s.yes_bid_close, s.yes_ask_close):
            continue
        rows.append({"event": m.event_ticker, "ticker": m.ticker, "date": m.date,
                     "close": pd.Timestamp(m.date, tz="UTC"), "lo": m.floor_strike, "hi": m.cap_strike,
                     "s0": m.s0, "vix0": m.vix0, "bid": s.yes_bid_close, "ask": s.yes_ask_close,
                     "mid": (s.yes_bid_close + s.yes_ask_close) / 2, "yes": m.result == "yes",
                     "dist_sig": ((m.floor_strike + m.cap_strike) / 2 - m.s0) / m.sig_pts})
    return pd.DataFrame(rows)


def with_model(b: pd.DataFrame, k: float) -> pd.DataFrame:
    sig = k * b.vix0 / 100 / math.sqrt(252)
    p = [bracket_prob(lo, hi, s0, sg) for lo, hi, s0, sg in zip(b.lo, b.hi, b.s0, sig)]
    return b.assign(p=np.clip(p, 0.001, 0.999))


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
        out.append({"event": r.event, "ticker": r.ticker, "side": side, "pnl": pnl, "cost": cost,
                    "fee_paid": fee(price)})
    return pd.DataFrame(out, columns=["event", "ticker", "side", "pnl", "cost", "fee_paid"])


def brier(b: pd.DataFrame) -> dict:
    y = b.yes.astype(float)
    return {"n": int(len(b)), "days": int(b.event.nunique()),
            "brier_model": round(float(((b.p - y) ** 2).mean()), 4),
            "brier_market_mid": round(float(((b.mid - y) ** 2).mean()), 4)}


def by_distance(b: pd.DataFrame) -> pd.DataFrame:
    """Market mid vs realised YES rate vs model, by bracket distance from the prior close."""
    cut = pd.cut(b.dist_sig.abs(), [0, 0.25, 0.5, 0.75, 1.0, 1.5])
    return b.groupby(cut, observed=True).agg(n=("yes", "size"), mid=("mid", "mean"), model=("p", "mean"),
                                             yes_rate=("yes", "mean"))


def main() -> None:
    b = build()
    ins, oos = b[b.close < SPLIT], b[b.close >= SPLIT]
    print(f"{SERIES}: {b.event.nunique()} sampled days, {len(b)} brackets with a two-sided quote at open+2h; "
          f"IS days {ins.event.nunique()}, OOS days {oos.event.nunique()}\n")
    grid = []
    for k in K_GRID:
        bi = with_model(ins, k)
        for th in THETAS:
            t = trades(bi, th)
            grid.append({"k": k, "theta": th, "n": len(t), "pnl": round(float(t.pnl.sum()), 2) if len(t) else 0.0,
                         "brier_model": brier(bi)["brier_model"]})
    grid = pd.DataFrame(grid)
    print("In-sample grid, total $ P&L (rows k = VIX multiplier, cols theta):")
    print(grid.pivot_table(index="k", columns="theta", values="pnl").to_string())
    print("\nIn-sample Brier of model by k (market mid Brier "
          f"{brier(with_model(ins, 1.0))['brier_market_mid']}):")
    print(grid.groupby("k").brier_model.first().to_string(), "\n")
    best = grid[grid.n >= 30].sort_values("pnl", ascending=False).iloc[0]
    k, th = float(best.k), float(best.theta)
    bi, bo = with_model(ins, k), with_model(oos, k)
    is_s, oos_s = summarize(trades(bi, th), f"IS k={k} theta={th}"), summarize(trades(bo, th), f"OOS k={k} theta={th}")
    print(json.dumps(is_s) + "\n" + json.dumps(oos_s))
    print("\nBrier:", json.dumps({"in_sample": brier(bi), "out_of_sample": brier(bo)}))
    print("\nOOS by distance from prior close (sigma units):\n" + by_distance(bo).round(3).to_string())
    res = {"split": str(SPLIT.date()), "every_nth_day": EVERY_NTH_DAY, "grid_in_sample": grid.to_dict("records"),
           "chosen": {"k": k, "theta": th, "grid_size": len(grid)}, "in_sample": is_s, "out_of_sample": oos_s,
           "brier": {"in_sample": brier(bi), "out_of_sample": brier(bo)},
           "oos_by_distance": by_distance(bo).reset_index().astype({"dist_sig": str}).to_dict("records")}
    (HERE / "results").mkdir(exist_ok=True)
    (HERE / "results" / "summary.json").write_text(json.dumps(res, indent=2, default=str))


if __name__ == "__main__":
    main()
