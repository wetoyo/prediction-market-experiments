"""tnote_stale_quote: do Kalshi's daily 10-year Treasury yield brackets lag the live yield?

Run ``fetch.py`` first (Kalshi KXTNOTED markets and hourly candles). This script also
downloads Yahoo's 60-minute ^TNX bars and FRED's DGS10 into data/ (gitignored).

KXTNOTED settles on Treasury's 10-year par yield for the day (the same number as FRED
DGS10), quoted to 0.01. Markets trade until 15:25 ET. During the day the CBOE 10-year
yield index (^TNX) moves with the bond market, so a model can price each bracket off it:

    settle ~ Normal(TNX_now + basis, sigma_h)

* ``TNX_now``: close of the Yahoo 60-minute bar that ended at (H-1):20 ET, i.e. 40 minutes
  *before* the Kalshi quote it is compared with (Kalshi candles end on the hour). The model
  is therefore given stale information on purpose; any edge it finds is not look-ahead.
* ``basis``: yesterday's DGS10 minus yesterday's last ^TNX bar close (known before the open).
* ``sigma_h``: standard deviation of (settle - TNX_now - basis) at quote hour ``h``,
  measured on in-sample days only.

Trades cross the spread (YES at the ask, NO at 1 - bid) with Kalshi's taker fee and are
held to settlement. The quote hour and the minimum edge are picked in-sample
(before 2025-07-01) and tested on later events. P-values resample whole days.
"""
from __future__ import annotations

import io
import json
import math
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "shared"))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import requests  # noqa: E402
from kalshi_lifetime import interval_of  # noqa: E402
from kalshi_settled import settled_markets, taker_fee  # noqa: E402

DATA = HERE / "data"
ET = "America/New_York"
SPLIT = pd.Timestamp("2025-07-01")
HOURS = [10, 11, 12, 13, 14, 15]
EDGES = [0.0, 0.02, 0.05, 0.10]
UA = {"User-Agent": "Mozilla/5.0"}


def tnx() -> pd.Series:
    """^TNX 60-minute closes indexed by the time each bar *ended* (start + 60 min), ET."""
    f = DATA / "tnx_60m.csv"
    if not f.exists():
        r = requests.get("https://query1.finance.yahoo.com/v8/finance/chart/%5ETNX",
                         params={"range": "730d", "interval": "60m"}, headers=UA, timeout=60)
        r.raise_for_status()
        res = r.json()["chart"]["result"][0]
        pd.DataFrame({"start": res["timestamp"], "close": res["indicators"]["quote"][0]["close"]}).to_csv(f, index=False)
    d = pd.read_csv(f).dropna()
    end = pd.to_datetime(d["start"] + 3600, unit="s", utc=True).dt.tz_convert(ET)
    return pd.Series(d["close"].to_numpy(), index=end).sort_index()


def dgs10() -> pd.Series:
    f = DATA / "DGS10.csv"
    if not f.exists():
        r = requests.get("https://fred.stlouisfed.org/graph/fredgraph.csv", params={"id": "DGS10"}, timeout=180)
        r.raise_for_status()
        f.write_text(r.text)
    d = pd.read_csv(io.StringIO(f.read_text()), na_values=".")
    d.columns = ["date", "value"]
    return pd.Series(d["value"].to_numpy(), index=pd.to_datetime(d["date"])).dropna()


def norm_cdf(x):
    x = np.asarray(x, dtype=float)
    return 0.5 * (1 + np.vectorize(math.erf)(x / math.sqrt(2)))


def boot_p(pnl: pd.Series, cluster: pd.Series, n: int = 5000, seed: int = 0) -> float:
    by = pnl.groupby(cluster.values).sum()
    if len(by) < 2:
        return float("nan")
    rng = np.random.default_rng(seed)
    sims = rng.choice(by.to_numpy(), size=(n, len(by)), replace=True).sum(axis=1)
    return float((sims <= 0).mean())


def build() -> pd.DataFrame:
    m = settled_markets(["KXTNOTED"], DATA)
    m["day"] = pd.to_datetime(m.event_ticker.str.split("-").str[1], format="%y%b%d")
    m["step"] = 0.01
    m = m[m.strike_type.isin(["between", "greater", "less"])].copy()  # a few 2023 markets carry no strikes
    m[["lo", "hi"]] = m.apply(lambda r: pd.Series(interval_of(r)), axis=1)
    c = pd.read_csv(DATA / "candles_KXTNOTED.csv").dropna(subset=["end_period_ts", "yes_bid_close", "yes_ask_close"])
    c["t"] = pd.to_datetime(c.end_period_ts.astype("int64"), unit="s", utc=True).dt.tz_convert(ET)
    c = c[(c.t.dt.minute == 0)]
    c["hour"] = c.t.dt.hour
    c["day"] = c.t.dt.tz_localize(None).dt.normalize()
    c = c.merge(m[["ticker", "event_ticker", "day", "lo", "hi", "result"]], on=["ticker", "day"])

    x, y = tnx(), dgs10()
    daily_last = x.groupby(x.index.tz_localize(None).normalize()).last()
    days = sorted(c.day.unique())
    rows = []
    for day in days:
        day = pd.Timestamp(day)
        prev = y[y.index < day]
        prev_tnx = daily_last[daily_last.index < day]
        if day not in y.index or prev.empty or prev_tnx.empty or prev.index[-1] != prev_tnx.index[-1]:
            continue
        basis = prev.iloc[-1] - prev_tnx.iloc[-1]
        today = x[x.index.tz_localize(None).normalize() == day]
        for h in HOURS:
            seen = today[today.index.hour * 60 + today.index.minute <= (h - 1) * 60 + 20]
            if seen.empty or (seen.index[-1].hour * 60 + seen.index[-1].minute) < (h - 1) * 60 + 20 - 1:
                continue
            rows.append({"day": day, "hour": h, "mu": seen.iloc[-1] + basis, "mu0": prev.iloc[-1],
                         "settle": y[day]})
    mu = pd.DataFrame(rows)
    d = c.merge(mu, on=["day", "hour"])
    d["yes"] = d.result == "yes"
    # Sanity: the winning bracket should contain DGS10.
    win = d[d.yes].drop_duplicates("event_ticker")
    d.attrs["settle_mismatch"] = int(((win.settle < win.lo) | (win.settle >= win.hi)).sum())
    return d


def priced(d: pd.DataFrame, sig: dict, mu: str = "mu") -> pd.DataFrame:
    d = d.copy()
    s = d.hour.map(sig)
    d["p"] = norm_cdf((d.hi - d[mu]) / s) - norm_cdf((d.lo - d[mu]) / s)
    d["fee_y"] = taker_fee(d.yes_ask_close, 100)
    d["fee_n"] = taker_fee(1 - d.yes_bid_close, 100)
    d["edge_yes"] = d.p - d.yes_ask_close - d.fee_y
    d["edge_no"] = (1 - d.p) - (1 - d.yes_bid_close) - d.fee_n
    return d


def trades(d: pd.DataFrame, hour: int, e: float) -> pd.DataFrame:
    s = d[(d.hour == hour) & (d.yes_bid_close >= 0.01) & (d.yes_ask_close <= 0.99) & (d.yes_ask_close > d.yes_bid_close)]
    y = s.yes.astype(float)
    a = s[s.edge_yes > e]
    b = s[(s.edge_no > e) & ~(s.edge_yes > e)]
    t1 = pd.DataFrame({"day": a.day, "pnl": y[a.index] - a.yes_ask_close - a.fee_y, "side": "yes", "price": a.yes_ask_close})
    t2 = pd.DataFrame({"day": b.day, "pnl": (1 - y[b.index]) - (1 - b.yes_bid_close) - b.fee_n, "side": "no",
                       "price": 1 - b.yes_bid_close})
    return pd.concat([t1, t2], ignore_index=True)


def summ(t: pd.DataFrame) -> dict:
    if t.empty:
        return {"n": 0}
    return {"n": int(len(t)), "days": int(t.day.nunique()), "pnl_c": round(100 * float(t.pnl.mean()), 2),
            "total": round(float(t.pnl.sum()), 2), "hit": round(float((t.pnl > 0).mean()), 3),
            "p": round(boot_p(t.pnl, t.day), 3)}


def main():
    d = build()
    is_mask = d.day < SPLIT
    print(f"{d.event_ticker.nunique()} days, {len(d)} market-hours "
          f"({d.day.min().date()} .. {d.day.max().date()}); in-sample days {d[is_mask].day.nunique()}, "
          f"out-of-sample {d[~is_mask].day.nunique()}; winning bracket misses DGS10 on {d.attrs['settle_mismatch']} days")
    res = (d.settle - d.mu).groupby([is_mask, d.hour]).std()
    sig = {h: float(res.loc[(True, h)]) for h in HOURS}
    print("in-sample residual sd (bp) by quote hour:", {h: round(100 * v, 2) for h, v in sig.items()})
    bias = (d.settle - d.mu)[is_mask].mean()
    print(f"in-sample mean residual {100*bias:.2f} bp (not corrected)")
    raw = d
    d = priced(d, sig)

    out = {"days": int(d.event_ticker.nunique()), "sigma_bp": {h: round(100 * v, 2) for h, v in sig.items()},
           "settle_mismatch_days": d.attrs["settle_mismatch"]}
    # Calibration: Brier of model vs Kalshi mid, per hour, out of sample.
    o = d[~is_mask]
    mid = (o.yes_bid_close + o.yes_ask_close) / 2
    tight = (o.yes_ask_close - o.yes_bid_close) <= 0.10
    br = pd.DataFrame({"hour": o.hour, "model": (o.p - o.yes) ** 2, "kalshi": (mid - o.yes) ** 2})[tight]
    br = br.groupby("hour").mean()
    print("\nOOS Brier by hour, markets quoted <= 10c wide (model vs Kalshi mid):\n", br.round(4).to_string())
    out["oos_brier"] = br.round(4).to_dict()

    grid = {}
    print("\nhour edge | in-sample n c/contract p | out-of-sample n c/contract p")
    for h in HOURS:
        for e in EDGES:
            a, b = summ(trades(d[is_mask], h, e)), summ(trades(d[~is_mask], h, e))
            grid[f"{h}_{e}"] = {"is": a, "oos": b}
            print(f"{h:4d} {e:4.2f} | {a['n']:5d} {a.get('pnl_c', float('nan')):6.2f} {a.get('p', float('nan')):5.2f} "
                  f"| {b['n']:5d} {b.get('pnl_c', float('nan')):6.2f} {b.get('p', float('nan')):5.2f}")
    cands = [(v["is"].get("total", -1e9), k) for k, v in grid.items() if v["is"]["n"] >= 50]
    pick = max(cands)[1]
    out["grid"], out["pick"] = grid, {"cell": pick, **grid[pick]}
    print(f"\nin-sample pick (max total P&L, >= 50 trades): {pick} -> OOS {grid[pick]['oos']}")
    # Bonferroni-style view: how many OOS cells are positive with p < 0.05?
    good = [k for k, v in grid.items() if v["oos"].get("p", 1) < 0.05 and v["oos"].get("pnl_c", 0) > 0]
    out["oos_cells_p05"] = good
    print(f"OOS cells with p < 0.05 (of {len(grid)}): {good}")

    # Placebo: same rule, but the model only knows yesterday's close (no intraday ^TNX).
    # If this also wins, the edge is Kalshi mispricing brackets in general, not stale quotes.
    res0 = (raw.settle - raw.mu0).groupby([is_mask, raw.hour]).std()
    sig0 = {h: float(res0.loc[(True, h)]) for h in HOURS}
    d0 = priced(raw, sig0, mu="mu0")
    h, e = pick.split("_")
    plc = {"is": summ(trades(d0[is_mask], int(h), float(e))), "oos": summ(trades(d0[~is_mask], int(h), float(e)))}
    out["placebo_prior_close"] = {"sigma_bp": {k: round(100 * v, 2) for k, v in sig0.items()}, **plc}
    print(f"placebo (yesterday's close only, same cell {pick}): {plc}")
    pk = trades(d[~is_mask], int(h), float(e))
    out["pick_oos_by_side"] = {k: summ(g) for k, g in pk.groupby("side")}
    out["pick_oos_price_quartiles"] = pk.price.quantile([0.25, 0.5, 0.75]).round(3).tolist()
    print(f"OOS pick by side: {out['pick_oos_by_side']}; entry price quartiles {out['pick_oos_price_quartiles']}")
    (HERE / "results").mkdir(exist_ok=True)
    (HERE / "results" / "summary.json").write_text(json.dumps(out, indent=2, default=str))


if __name__ == "__main__":
    main()
