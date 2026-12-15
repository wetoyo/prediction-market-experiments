"""tenyear_hourly backtest: retest of tnote_stale_quote (2026-12-14) on Kalshi's hourly 10-year yield
markets (KX10YRRATEH), which replaced the daily KXTNOTED series.

Run fetch.py first. Reads data/ only; no network, no orders.

Each event asks "is Pyth's 10Y UST yield above X at the top of hour T?" with strikes 1 bp apart.
The market opens one hour before T, when the previous event settles; that settlement value
(Y_open) is public when the market opens.

Model at quote time t (k minutes before T):
  Y_ref = Y_open + b * (ZN(t - lag) - ZN(open)), ZN = close of the last ZN=F 5-minute bar that
          ended by then (lag 1 minute, so the futures read is 1 to 6 minutes older than the quote),
          b = in-sample regression of hourly yield changes on hourly ZN changes;
  Y_T ~ Normal(Y_ref, sigma_k), sigma_k = in-sample sd of Y_T - Y_ref at that offset.
Placebo: Y_ref = Y_open (no information from inside the hour).
Trades cross the spread, pay the taker fee and are held to settlement; offset and minimum edge
picked in sample, out-of-sample row reported, p-values resample whole days.
"""
import json
import math
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent / "shared"))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from kalshi_minute import asof, bar_close_by_end, norm_cdf, pick_cell, quote_at, taker_trades  # noqa: E402

DATA = HERE / "data"
OFFSETS = [45, 30, 15, 5]
EDGES = [0.0, 0.02, 0.05, 0.10]
SPLIT = "2026-11-25"     # in sample before (UTC), out of sample from: about half the events
LAG_S = 60


def main():
    m = pd.read_pickle(DATA / "markets_KX10YRRATEH.pkl")
    m["settle_ts"] = m["close_time_ts"] + 60
    ev = m.drop_duplicates("event_ticker").set_index("settle_ts")["expiration_value"]
    m["y_open"] = m["open_time_ts"].map(ev)
    c = pd.read_csv(DATA / "minute_KX10YRRATEH.csv").dropna(subset=["end_period_ts"])
    c["end_period_ts"] = c["end_period_ts"].astype("int64")
    c = c.sort_values(["ticker", "end_period_ts"])
    m = m[m["event_ticker"].isin(set(c["event_ticker"]))]
    zn = bar_close_by_end(pd.read_pickle(DATA / "yh_ZNF_5m.pkl"), 5)
    m["zn_open"] = asof(zn, m["open_time_ts"] - LAG_S)
    m["zn_T"] = asof(zn, m["settle_ts"] - LAG_S)
    m = m.dropna(subset=["y_open", "zn_open"]).copy()
    m["day"] = pd.to_datetime(m["settle_ts"], unit="s", utc=True).dt.date.astype(str)
    m["y"] = (m["result"] == "yes").astype(int)
    m["close_ts"] = m["settle_ts"]
    split = pd.Timestamp(SPLIT, tz="UTC")
    split_ts = int(split.timestamp())

    evs = m.drop_duplicates("event_ticker")
    vol = m.groupby("event_ticker")["volume"].sum()
    lines = [f"KX10YRRATEH: {len(evs)} events with a known opening value, {len(m)} markets, "
             f"{m['day'].nunique()} days {m['day'].min()}..{m['day'].max()}; split {SPLIT}",
             f"volume: total {vol.sum():.0f} contracts across all events; median per event {vol.median():.0f}; "
             f"events with any trade {100*(vol > 0).mean():.0f}%; markets with any trade {100*(m['volume'] > 0).mean():.1f}%"]
    out = {"events": int(len(evs)), "total_volume": float(vol.sum()), "median_event_volume": float(vol.median())}

    e_is = evs[evs["close_ts"] < split_ts].dropna(subset=["zn_T"])
    dy, dz = e_is["expiration_value"] - e_is["y_open"], e_is["zn_T"] - e_is["zn_open"]
    b = float((dy * dz).sum() / (dz * dz).sum())
    r2 = float(1 - ((dy - b * dz) ** 2).sum() / ((dy - dy.mean()) ** 2).sum())
    lines.append(f"in-sample hourly yield change on ZN change: b {b:.4f} %/point, R^2 {r2:.2f}, "
                 f"hourly sd {100*dy.std():.2f} bp")
    out["beta"], out["r2"] = b, r2

    rows = []
    for k in OFFSETS:
        t = m["settle_ts"] - 60 * k
        q = quote_at(c, pd.Series(t.to_numpy(), index=m["ticker"].to_numpy()))
        d = m.merge(q, on="ticker")
        d["offset"] = k
        d["zn_t"] = asof(zn, (d["settle_ts"] - 60 * k - LAG_S).to_numpy())
        rows.append(d)
    d = pd.concat(rows, ignore_index=True).dropna(subset=["yes_bid", "yes_ask", "zn_t"])
    d = d[d["quote_ts"] >= d["open_time_ts"]]   # a quote from inside this market's life

    res = {}
    for name, use_zn in (("main", True), ("placebo (opening value only)", False)):
        dd = d.copy()
        dd["y_ref"] = dd["y_open"] + (b * (dd["zn_t"] - dd["zn_open"]) if use_zn else 0.0)
        ev1 = dd[dd["close_ts"] < split_ts].drop_duplicates(["event_ticker", "offset"])
        sig = {k: float((g["expiration_value"] - g["y_ref"]).std()) for k, g in ev1.groupby("offset")}
        dd["p_model"] = 1 - norm_cdf((dd["floor_strike"] - dd["y_ref"]) / dd["offset"].map(sig))
        tr = []
        for e in EDGES:
            t = taker_trades(dd, e)
            t["min_edge"] = e
            tr.append(t)
        tr = pd.concat(tr, ignore_index=True)
        liq = dd[(dd.yes_bid >= 0.01) & (dd.yes_ask <= 0.99)]
        pick = pick_cell(tr, ["offset", "min_edge"], split, min_n=50)
        res[name] = {"sigma": sig, "pick": pick}
        lines.append(f"\n== {name} ==")
        lines.append("sigma by offset (bp): " + ", ".join(f"{k}m {100*v:.2f}" for k, v in sig.items()))
        lines.append(f"two-sided books (bid>=1c, ask<=99c): {len(liq)} of {len(dd)} market-offsets; "
                     f"median spread {100*(liq.yes_ask - liq.yes_bid).median():.0f}c")
        if "pick" in pick:
            lines.append(f"pick {pick['pick']} from {pick['cells']} cells")
            for part in ("is", "oos"):
                r = pick[part]
                lines.append(f"  {part.upper():>3}: n={r['n']} mean {100*r['mean']:+.2f}c/contract "
                             f"CI [{100*r.get('lo', math.nan):+.2f}, {100*r.get('hi', math.nan):+.2f}] "
                             f"p={r.get('p', math.nan):.3f} hit {r['hit']:.2f} days={r.get('clusters')}")
        else:
            lines.append(pick["note"])
        g = pd.DataFrame(pick["grid_oos"])
        if not g.empty:
            lines.append("  OOS grid: " + "; ".join(f"{int(r.offset)}m/{int(100*r.min_edge)}c n={int(r['count'])} "
                                                   f"{100*r['mean']:+.1f}c" for _, r in g.iterrows()))
    out["results"] = res
    txt = "\n".join(lines)
    print(txt)
    (HERE / "results").mkdir(exist_ok=True)
    (HERE / "results" / "summary.json").write_text(json.dumps(out, indent=1, default=str))


if __name__ == "__main__":
    main()
