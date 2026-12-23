"""Kalshi short-term price momentum: does a 2-day price move predict the outcome beyond the current price?

Prediction-market traders may under-react to news (prices drift on: momentum) or
over-react (prices snap back: reversal). For settled markets in the most-traded
series of six categories, read the yes mid 24h and 72h after the market opened:

    move = mid(open+72h) - mid(open+24h)
    residual = outcome (1/0) - mid(open+72h)

and ask whether ``move`` predicts ``residual``. Trade: at open+72h, when |move| is
at least a threshold, buy the side the move points to (momentum) or the other side
(reversal), crossing the spread with Kalshi's taker fee, held to settlement.

Snapshots are timed from the listing, not from the close: almost every market
here can close early when its event happens, so timing from the (final) close
would put the entry just before the news, a look-ahead that flatters momentum.
A market counts only if it was still open at the entry time, which is known then.

Grid fixed before the run: threshold in {5c, 10c} x {momentum, reversal}; the
best of the four on markets closing before 2026-04-01 is judged on later ones.
Significance: event-clustered bootstrap (``kalshi_settled.cluster_bootstrap_mean``).

    VENDORS_PATH=<vendors checkout with kalshi_history> python study.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import requests

HERE = Path(__file__).resolve().parent
EXP = next(p for p in HERE.parents if p.name == "experiments")
sys.path.insert(0, str(EXP / "shared"))
import kalshi_settled as ks  # noqa: E402

CATEGORIES = ["Politics", "Economics", "Entertainment", "Companies", "World", "Science and Technology"]
N_SERIES = 12           # most-traded series per category
PER_SERIES_CAP = 60     # most recent settled markets per series
PREV_H, ENTRY_H = 24, 72
SPLIT = pd.Timestamp("2026-04-01", tz="UTC")
THRESHOLDS = [0.05, 0.10]
DATA = HERE / "data"
KEEP = ["ticker", "event_ticker", "result", "close_time", "open_time", "can_close_early", "volume_fp", "title", "tier"]


def top_series() -> pd.DataFrame:
    f = DATA / "series.csv"
    if not f.exists():
        DATA.mkdir(parents=True, exist_ok=True)
        rows = []
        for cat in CATEGORIES:
            r = requests.get("https://api.elections.kalshi.com/trade-api/v2/series",
                             params={"category": cat, "include_volume": "true"}, timeout=60)
            r.raise_for_status()
            s = pd.DataFrame(r.json()["series"])
            s["volume"] = pd.to_numeric(s.get("volume_fp", s.get("volume")), errors="coerce")
            s = s[s["frequency"] != "daily"]  # daily markets live < 2 days
            rows.append(s.sort_values("volume", ascending=False).head(N_SERIES)[["ticker", "category", "frequency", "volume"]])
        pd.concat(rows).to_csv(f, index=False)
    return pd.read_csv(f)


def markets(series: pd.DataFrame) -> pd.DataFrame:
    frames = []
    v = None
    for s, cat in zip(series["ticker"], series["category"]):
        f = DATA / f"markets_{s}.csv"
        if not f.exists():
            v = v or ks._vendor()
            try:
                df = v.fetch("series_markets", series_ticker=s)
            except Exception as e:  # noqa: BLE001
                print(f"  {s}: {type(e).__name__}")
                df = pd.DataFrame()
            df = df[[c for c in KEEP if c in df.columns]] if not df.empty else pd.DataFrame(columns=["ticker"])
            df.to_csv(f, index=False)
        df = pd.read_csv(f)
        if df.empty or "result" not in df:
            continue
        df["series"], df["category"] = s, cat
        frames.append(df)
    m = pd.concat(frames, ignore_index=True)
    m = m[m["result"].isin(["yes", "no"])]
    m["close_time"] = pd.to_datetime(m["close_time"], utc=True, format="ISO8601")
    m["open_time"] = pd.to_datetime(m["open_time"], utc=True, format="ISO8601")
    m = m[m["close_time"] > m["open_time"] + pd.Timedelta(hours=ENTRY_H + 1)]
    return m.sort_values("close_time").groupby("series").tail(PER_SERIES_CAP).reset_index(drop=True)


def load() -> pd.DataFrame:
    m = markets(top_series())
    a = ks.quotes_at(m, lambda r: r["open_time"] + pd.Timedelta(hours=ENTRY_H), DATA / f"quotes_open_plus_{ENTRY_H}h.csv")
    b = ks.quotes_at(m, lambda r: r["open_time"] + pd.Timedelta(hours=PREV_H), DATA / f"quotes_open_plus_{PREV_H}h.csv")
    d = ks.trade_table(a)  # touch at entry: mid, pnl_yes, pnl_no
    b = b.dropna(subset=["yes_bid", "yes_ask"])
    b = b[(b["yes_bid"] > 0) & (b["yes_ask"] < 1) & (b["yes_ask"] > b["yes_bid"])]
    prev = ((b["yes_bid"] + b["yes_ask"]) / 2).rename("mid_prev")
    d = d.merge(pd.concat([b["ticker"], prev], axis=1), on="ticker")
    d["move"] = d["mid"] - d["mid_prev"]
    d["resid"] = d["y"] - d["mid"]
    return d


def side_pnl(d: pd.DataFrame, thr: float, mode: str) -> pd.DataFrame:
    x = d[d["move"].abs() >= thr].copy()
    up = x["move"] > 0
    want_yes = up if mode == "momentum" else ~up
    x["pnl"] = np.where(want_yes, x["pnl_yes"], x["pnl_no"])
    return x


def stat(x: pd.DataFrame) -> dict:
    if len(x) < 2:
        return {"n": int(len(x))}
    r = ks.cluster_bootstrap_mean(x["pnl"].to_numpy(), x["event_ticker"].to_numpy())
    return {"n": int(len(x)), "events": int(x["event_ticker"].nunique()), "mean_c": round(100 * r["mean"], 2),
            "ci_c": [round(100 * r["lo"], 2), round(100 * r["hi"], 2)], "p": round(r["p"], 3)}


def slope(x: pd.DataFrame) -> dict:
    """OLS slope of residual on move, with an event-clustered bootstrap CI."""
    if len(x) < 10:
        return {}
    b0 = float(np.polyfit(x["move"], x["resid"], 1)[0])
    rng = np.random.default_rng(0)
    groups = [g for _, g in x.groupby("event_ticker")]
    boots = []
    for _ in range(1000):
        s = pd.concat([groups[i] for i in rng.integers(0, len(groups), len(groups))])
        if s["move"].std() > 0:
            boots.append(np.polyfit(s["move"], s["resid"], 1)[0])
    return {"slope": round(b0, 3), "ci": [round(float(np.quantile(boots, 0.025)), 3), round(float(np.quantile(boots, 0.975)), 3)],
            "n": int(len(x)), "moved_5c_share": round(float((x["move"].abs() >= 0.05).mean()), 3)}


def main():
    d = load()
    is_, oos = d[d["close_time"] < SPLIT], d[d["close_time"] >= SPLIT]
    print(f"markets with quotes at open+24h and open+72h: {len(d)} (IS {len(is_)}, OOS {len(oos)}), "
          f"events {d['event_ticker'].nunique()}, series {d['series'].nunique()}")
    print(d.groupby("category").size().to_string())
    print("\nresidual ~ move (slope > 0 = momentum, < 0 = reversal):")
    sl = {"is": slope(is_), "oos": slope(oos)}
    print(json.dumps(sl))
    grid = []
    for thr in THRESHOLDS:
        for mode in ("momentum", "reversal"):
            si = stat(side_pnl(is_, thr, mode))
            grid.append({"threshold": thr, "mode": mode, "is": si})
            print(f"IS  thr {thr:.2f} {mode:9s} {si}")
    ok = [g for g in grid if g["is"].get("n", 0) >= 100]
    note = "best in-sample mean among candidates with >= 100 trades"
    if not ok:  # rule written before the run: fall back to the best of all four, flagged
        ok = [g for g in grid if g["is"].get("n", 0) >= 2]
        note = "no candidate reached 100 in-sample trades; best in-sample mean of all four (small sample)"
        print(f"\nnote: {note}")
    best = max(ok, key=lambda g: g["is"]["mean_c"]) if ok else None
    res = {"split": str(SPLIT.date()), "n_markets": len(d), "slope": sl, "grid_is": grid, "pick_rule": note}
    if best:
        o = side_pnl(oos, best["threshold"], best["mode"])
        best["oos"] = stat(o)
        best["oos_by_category"] = o.groupby("category")["pnl"].agg(["count", "mean"]).round(4).to_dict("index")
        print(f"\nIS pick: thr {best['threshold']} {best['mode']} -> OOS {best['oos']}")
        print("OOS by category:", best["oos_by_category"])
        for g in grid:  # reference only, not a selection
            g["oos_reference"] = stat(side_pnl(oos, g["threshold"], g["mode"]))
        res["pick"] = best
    (HERE / "results.json").write_text(json.dumps(res, indent=2, default=float))


if __name__ == "__main__":
    main()
