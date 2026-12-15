"""inxu_stale_quote backtest: price Kalshi's hourly S&P 500 above/below markets (KXINXU) off the
index itself a minute or more earlier, and trade the quotes that disagree.

Run fetch.py first. Reads data/ only; no network, no orders.

Model at quote time t (offset k minutes before the settle hour T):
  S_T ~ lognormal around S_ref with log-sd sigma_k, where
  S_ref = close of the last Yahoo ^GSPC bar that ended at or before t - lag (5-minute bars,
          lag 1 minute, so the reference is 1 to 6 minutes older than the Kalshi quote);
  sigma_k = in-sample standard deviation of ln(S_T / S_ref) at that offset.
  P(yes) = P(S_T > floor_strike).
Trades cross the spread (YES at the ask, NO at 1 - bid), pay Kalshi's taker fee and are held
to settlement. Offset and minimum edge are picked in sample by total P&L; only the
out-of-sample row of that pick counts. P-values resample whole trading days.
"""
import json
import math
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent / "shared"))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from kalshi_minute import asof as ref_at, bar_close_by_end as ref_series, norm_cdf, pick_cell, quote_at, taker_trades  # noqa: E402

DATA = HERE / "data"
OFFSETS = [60, 30, 15, 5]          # minutes before settle
EDGES = [0.0, 0.02, 0.05, 0.10]    # minimum edge after fee, dollars per contract
SPLIT = "2026-11-20"               # in sample before, out of sample from (first ~half of days), 5-min bars
SPLIT_1M = "2026-12-02"            # same for the 1-minute-bar subset (Yahoo keeps ~30 days of 1-min bars)
NY = "America/New_York"


def build_rows(m: pd.DataFrame, c: pd.DataFrame, ref: pd.Series, lag_s: int, extra_stale_s: int = 0) -> pd.DataFrame:
    """One row per (market, offset) with the Kalshi quote at t and the S&P reference before t."""
    rows = []
    for k in OFFSETS:
        t = m["close_time_ts"] - 60 * k
        q = quote_at(c, pd.Series(t.to_numpy(), index=m["ticker"].to_numpy()))
        d = m.merge(q, on="ticker")
        d["offset"] = k
        d["t"] = d["close_time_ts"] - 60 * k
        d["s_ref"] = ref_at(ref, (d["t"] - lag_s - extra_stale_s).to_numpy())
        d["quote_age"] = d["t"] - d["quote_ts"]
        rows.append(d)
    d = pd.concat(rows, ignore_index=True)
    t_ny = pd.to_datetime(d["t"], unit="s", utc=True).dt.tz_convert(NY)
    d = d[(t_ny.dt.hour * 60 + t_ny.dt.minute) >= 9 * 60 + 35]  # skip quotes before the open settles in
    d["day"] = t_ny.dt.date.astype(str)
    d["y"] = (d["result"] == "yes").astype(int)
    d["close_ts"] = d["close_time_ts"]
    return d.dropna(subset=["s_ref", "yes_bid", "yes_ask"])


def add_model(d: pd.DataFrame, sig: dict) -> pd.DataFrame:
    d = d.copy()
    s = d["offset"].map(sig)
    d["p_model"] = 1 - norm_cdf(np.log(d["floor_strike"] / d["s_ref"]) / s)
    return d


def evaluate(m, c, ref, split: str, variants: dict, lines: list) -> dict:
    split_ts = int(pd.Timestamp(split, tz=NY).timestamp())
    res = {}
    for name, lag in variants.items():
        d = build_rows(m, c, ref, lag)
        ev1 = d.drop_duplicates(["event_ticker", "offset"])
        is_ev = ev1[ev1["close_ts"] < split_ts]
        sig = {k: float(np.log(g["expiration_value"] / g["s_ref"]).std()) for k, g in is_ev.groupby("offset")}
        d = add_model(d, sig)
        b = d[(d["yes_ask"] - d["yes_bid"] <= 0.05) & (d["yes_bid"] >= 0.01) & (d["yes_ask"] <= 0.99)].copy()
        b["mid"] = (b["yes_bid"] + b["yes_ask"]) / 2
        brier = {}
        for k, g in b.groupby("offset"):
            for part, gg in (("is", g[g["close_ts"] < split_ts]), ("oos", g[g["close_ts"] >= split_ts])):
                brier[f"{k}m_{part}"] = {"n": int(len(gg)), "model": float(((gg["p_model"] - gg["y"]) ** 2).mean()),
                                         "mid": float(((gg["mid"] - gg["y"]) ** 2).mean())}
        tr = []
        for e in EDGES:
            t = taker_trades(d, e)
            t["min_edge"] = e
            tr.append(t)
        tr = pd.concat(tr, ignore_index=True)
        pick = pick_cell(tr, ["offset", "min_edge"], pd.Timestamp(split, tz=NY), min_n=50)
        res[name] = {"split": split, "sigma_by_offset": sig, "brier": brier, "pick": pick}
        lines.append(f"\n== {name} (split {split} ET) ==")
        lines.append("sigma (log) by offset, in sample: " + ", ".join(f"{k}m {v*1e4:.1f} bp" for k, v in sig.items()))
        for k in OFFSETS:
            bi, bo = brier.get(f"{k}m_is"), brier.get(f"{k}m_oos")
            if bi and bo:
                lines.append(f"  Brier {k:>2}m (spread<=5c): IS n={bi['n']} model {bi['model']:.4f} mid {bi['mid']:.4f} | "
                             f"OOS n={bo['n']} model {bo['model']:.4f} mid {bo['mid']:.4f}")
        if "pick" in pick:
            lines.append(f"  pick {pick['pick']} from {pick['cells']} cells")
            for part in ("is", "oos"):
                r = pick[part]
                lines.append(f"  {part.upper():>3}: n={r['n']} mean {100*r['mean']:+.2f}c/contract "
                             f"CI [{100*r.get('lo', math.nan):+.2f}, {100*r.get('hi', math.nan):+.2f}] "
                             f"p={r.get('p', math.nan):.3f} hit {r['hit']:.2f} days={r.get('clusters')}")
        else:
            lines.append(f"  {pick['note']}")
        g = pd.DataFrame(pick["grid_oos"])
        if not g.empty:
            lines.append("  OOS grid (all cells, for reference): " + "; ".join(
                f"{int(r.offset)}m/{int(100*r.min_edge)}c n={int(r['count'])} {100*r['mean']:+.1f}c" for _, r in g.iterrows()))
    return res


def main():
    m = pd.read_pickle(DATA / "markets_KXINXU.pkl")
    c = pd.read_csv(DATA / "minute_KXINXU.csv").dropna(subset=["end_period_ts"])
    c["end_period_ts"] = c["end_period_ts"].astype("int64")
    c = c.sort_values(["ticker", "end_period_ts"])
    bars5 = pd.read_pickle(DATA / "yh_GSPC_5m.pkl")
    ref5 = ref_series(bars5[bars5["interval"] == "5m"], 5)
    bars1 = pd.read_pickle(DATA / "yh_GSPC_1m.pkl")
    ref1 = ref_series(bars1[bars1["interval"] == "1m"], 1)
    m = m[m["close_time_ts"] >= int(ref5.index.min()) + 3600]

    ev = m.drop_duplicates("event_ticker")
    miss = (ev["expiration_value"] - ref_at(ref5, ev["close_time_ts"].to_numpy())).abs()
    out = {"events": int(m["event_ticker"].nunique()), "markets": int(len(m)),
           "days": int(pd.to_datetime(m["close_time_ts"], unit="s").dt.date.nunique()),
           "settle_vs_yahoo_abs_diff_median": float(miss.median()),
           "event_volume_median": float(m.groupby("event_ticker")["volume"].sum().median())}
    lines = [f"KXINXU {out['events']} events, {out['markets']} markets, {out['days']} days; "
             f"median |settle - Yahoo bar close at T| {out['settle_vs_yahoo_abs_diff_median']:.2f}; "
             f"median event volume {out['event_volume_median']:.0f} contracts"]
    res = evaluate(m, c, ref5, SPLIT, {"5-min bars, lag 1 min (ref 1-6 min old)": 60,
                                        "placebo: 5-min bars, ref 30 min stale": 60 + 1800}, lines)
    m1 = m[m["close_time_ts"] >= int(ref1.index.min()) + 3600]
    lines.append(f"\n1-minute bars cover {pd.to_datetime(m1['close_time_ts'], unit='s').dt.date.nunique()} days "
                 f"({m1['event_ticker'].nunique()} events)")
    res |= evaluate(m1, c, ref1, SPLIT_1M, {"1-min bars, lag 1 min (ref 1-2 min old)": 60}, lines)
    out["results"] = res
    txt = "\n".join(lines)
    print(txt)
    (HERE / "results").mkdir(exist_ok=True)
    (HERE / "results" / "summary.json").write_text(json.dumps(out, indent=1, default=str))


if __name__ == "__main__":
    main()
