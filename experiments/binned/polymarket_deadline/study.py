"""Polymarket "deadline" markets: is YES overpriced as the deadline nears?

Takes every resolved Yes/No Polymarket market that ended 2024-01-01 .. 2026-12-10
with at least $50k volume, splits them into deadline markets ("Will X happen by
<date>?", "... before <month>?", "... in <month/year>?") and a control group
(everything else), reads the YES token's daily price at a fixed horizon (7, 14,
30 days) before the market's scheduled ``endDate``, and scores buying YES at
price + half-spread or NO at (1 - price) + half-spread, held to resolution.
(Horizon, YES band, side) is picked on deadline markets that ended before
2025-07-01 and judged on later ones.

Data: ``polymarket_history`` vendor (wetoyo/vendors, public, no key). Put the
vendors checkout on ``VENDORS_PATH``. Everything is cached under ``data/``
(gitignored), so a rerun is offline.

    VENDORS_PATH=<vendors checkout> python study.py            # fetch (once) + analyse
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
EXP = next(p for p in HERE.parents if p.name == "experiments")
sys.path.insert(0, str(EXP / "shared"))
from kalshi_settled import BANDS, cluster_bootstrap_mean  # noqa: E402

DATA = HERE / "data"
END_MIN, END_MAX = pd.Timestamp("2024-01-01", tz="UTC"), pd.Timestamp("2026-12-10 23:59:59", tz="UTC")
MIN_VOLUME = 50_000
SPLIT = pd.Timestamp("2025-07-01", tz="UTC")
HORIZONS = [7, 14, 30]  # days before endDate, fixed before looking at prices
CAL_HORIZON = 14
HALF_SPREAD = 0.015  # Polymarket's history is mid/last trade, not the touch
SENSITIVITY = [0.005, 0.015, 0.03]
MAX_STALE = pd.Timedelta(days=2)  # entry snapshot must be this close to the entry time
MIN_N_IS = 100
CONTROL_SAMPLE = 5000
SEED = 0

# ---------------------------------------------------------------- deadline regex
# Written from question text only (no prices or outcomes looked at). A market is a
# deadline market if its question sets a deadline AND it is not a scheduled
# event / bracket market, where the date is just when a known event happens.
MON = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
       r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)")
DAY = r"(?:mon|tues|wednes|thurs|fri|satur|sun)day"
BY_DATE = re.compile(
    rf"\b(?:by|before)\s+(?:the\s+)?(?:end\s+of\s+)?(?:{MON}\b|20\d\d\b|q[1-4]\b|{DAY}\b|\d{{1,2}}/\d{{1,2}}\b|"
    rf"tomorrow\b|tonight\b|year[- ]end\b|eoy\b)", re.I)
IN_PERIOD = re.compile(rf"\bin\s+(?:{MON}(?:\s+20\d\d)?|20\d\d)\s*\??\s*$", re.I)
SCHEDULED = re.compile(
    r"\bwin\b|\bwins\b|settle|between|\d\s*[-–]\s*\d|\btweets?\b|\bposts?\b|inflation|temperature|\bcpi\b|"
    r"\bgdp\b|unemployment|jobs report|payrolls|interest rates?|rate cuts?|rate hikes?|\bbps\b|fomc|"
    r"\becb\b|\bboe\b|opening weekend|box office|election|\bvotes?\b|\bpolls?\b|%|most streamed|#1|\btop \d|"
    r"largest company|\bmeeting\b|\bon " + MON + r"\b", re.I)
# Numeric thresholds touched by the deadline (crypto/stock/commodity prices, view counts...):
# a different mechanism (barrier), reported separately.
THRESHOLD = re.compile(r"\$\s?\d|\b(?:reach|hit|dip|dips|above|below|all[- ]time high|ath|flip(?:ped|s)?|"
                       r"market cap)\b", re.I)


def classify(q: str) -> str:
    q = str(q)
    deadline = bool(BY_DATE.search(q) or IN_PERIOD.search(q))
    if not deadline:
        return "control"
    if SCHEDULED.search(q):
        return "scheduled"  # dated but not "will X happen by": left out of both groups
    return "threshold" if THRESHOLD.search(q) else "deadline"


# ------------------------------------------------------------------- fetching
def _vendor():
    try:
        from vendors import get_vendor
    except ImportError:
        extra = os.environ.get("VENDORS_PATH")
        if not extra:
            raise ImportError("needs wetoyo/vendors: pip install -e <vendors> or set VENDORS_PATH")
        sys.path.insert(0, extra)
        from vendors import get_vendor
    return get_vendor("polymarket_history")


def markets() -> pd.DataFrame:
    """Closed markets by month of endDate (Gamma), cached one CSV per month."""
    d = DATA / "markets"
    d.mkdir(parents=True, exist_ok=True)
    frames, v = [], None
    for start in pd.date_range(END_MIN, END_MAX, freq="MS"):
        end = min(start + pd.offsets.MonthBegin(1) - pd.Timedelta(seconds=1), END_MAX)
        f = d / f"{start:%Y-%m}.csv"
        if not f.exists():
            v = v or _vendor()
            df = v.fetch("closed_markets", end_date_min=start, end_date_max=end, volume_num_min=MIN_VOLUME,
                         max_pages=100_000)
            df.to_csv(f, index=False)
            print(f"  markets {start:%Y-%m}: {len(df)}", flush=True)
        frames.append(pd.read_csv(f, dtype={"id": str, "yes_token": str, "no_token": str}, low_memory=False))
    m = pd.concat(frames, ignore_index=True).drop_duplicates("id", keep="last")
    for c in ("end_date", "start_date"):
        m[c] = pd.to_datetime(m[c], utc=True, format="ISO8601", errors="coerce")
    m["closed_time"] = pd.to_datetime(m["closed_time"], utc=True, format="mixed", errors="coerce")
    m = m[m["is_yes_no"].astype(str).str.lower().eq("true") & m["resolved"].isin(["yes", "no"])
          & m["yes_token"].notna() & m["end_date"].between(END_MIN, END_MAX)]
    m["group"] = m["question"].map(classify)
    m["cluster"] = m["event_slug"].fillna("m-" + m["id"])
    return m.reset_index(drop=True)


def to_fetch(m: pd.DataFrame) -> pd.DataFrame:
    """Deadline + threshold markets listed at least 7 days before endDate, plus a fixed random
    sample of control markets listed at least 14 days before (start date is known up front)."""
    lead = m["end_date"] - m["start_date"]
    dl = m[m["group"].isin(["deadline", "threshold"]) & (lead >= pd.Timedelta(days=min(HORIZONS)))]
    ctl = m[(m["group"] == "control") & (lead >= pd.Timedelta(days=CAL_HORIZON))]
    ctl = ctl.sample(min(CONTROL_SAMPLE, len(ctl)), random_state=SEED)
    return pd.concat([dl, ctl], ignore_index=True)


def histories(m: pd.DataFrame, workers: int = 4) -> pd.DataFrame:
    """Daily YES-token history for each market, appended to one cache CSV (resumable)."""
    hist_f, done_f = DATA / "yes_history_daily.csv", DATA / "history_done.csv"
    done = set(pd.read_csv(done_f, dtype=str)["token_id"]) if done_f.exists() else set()
    todo = [t for t in m["yes_token"].unique() if t not in done]
    if todo:
        v, lock = _vendor(), threading.Lock()
        print(f"  fetching {len(todo)} YES histories", flush=True)

        def one(tok):
            try:
                h = v.fetch("price_history", token_id=tok, interval="max", bucket_seconds=86400)
                return tok, h[["token_id", "timestamp", "price"]], "ok"
            except Exception as e:  # noqa: BLE001 - record and move on
                return tok, None, f"error: {type(e).__name__}"

        with ThreadPoolExecutor(workers) as ex:
            for i, (tok, h, status) in enumerate(ex.map(one, todo)):
                with lock:
                    if h is not None and len(h):
                        h.to_csv(hist_f, mode="a", header=not hist_f.exists(), index=False)
                    pd.DataFrame([{"token_id": tok, "status": status, "n": 0 if h is None else len(h)}]).to_csv(
                        done_f, mode="a", header=not done_f.exists(), index=False)
                if i and i % 500 == 0:
                    print(f"  histories {i}/{len(todo)}", flush=True)
    return pd.read_csv(hist_f, dtype={"token_id": str})


# ------------------------------------------------------------------- analysis
def entries(m: pd.DataFrame, h: pd.DataFrame) -> pd.DataFrame:
    """One row per (market, horizon): last daily YES price at or before endDate - horizon."""
    h = h.drop_duplicates(["token_id", "timestamp"]).sort_values("timestamp")
    h["ts"] = pd.to_datetime(h["timestamp"], unit="s", utc=True).astype("datetime64[ns, UTC]")
    out = []
    for hz in HORIZONS:
        e = m[["id", "yes_token", "end_date", "closed_time"]].copy()
        e["entry_ts"] = (e["end_date"] - pd.Timedelta(days=hz)).astype("datetime64[ns, UTC]")
        e = e.sort_values("entry_ts")
        j = pd.merge_asof(e, h[["token_id", "ts", "price"]].rename(columns={"token_id": "yes_token"}),
                          left_on="entry_ts", right_on="ts", by="yes_token", direction="backward")
        j["horizon"] = hz
        out.append(j)
    e = pd.concat(out, ignore_index=True)
    e = e[e["price"].notna() & (e["entry_ts"] - e["ts"] <= MAX_STALE)]
    # Market must still be open at entry (known at the time: a closed market can't be traded).
    e = e[e["closed_time"].isna() | (e["closed_time"] > e["entry_ts"])]
    return e.merge(m.drop(columns=["yes_token", "end_date", "closed_time"]), on="id")


def score(e: pd.DataFrame, hs: float) -> pd.DataFrame:
    d = e.copy()
    d["y"] = (d["resolved"] == "yes").astype(float)
    d["mid"] = d["price"]
    d["pnl_yes"] = d["y"] - (d["price"] + hs)
    d["pnl_no"] = (1 - d["y"]) - (1 - d["price"] + hs)
    return d


def band_table(d: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for lo, hi in BANDS:
        b = d[(d["mid"] >= lo) & (d["mid"] < hi)]
        if b.empty:
            continue
        rows.append({"band": f"{lo:.2f}-{hi:.2f}", "n": len(b), "events": b["cluster"].nunique(),
                     "mean_price": b["mid"].mean(), "yes_rate": b["y"].mean(),
                     "pnl_yes": b["pnl_yes"].mean(), "pnl_no": b["pnl_no"].mean()})
    return pd.DataFrame(rows)


def pick(is_: pd.DataFrame) -> tuple | None:
    best = None
    for hz in HORIZONS:
        x = is_[is_["horizon"] == hz]
        for lo, hi in BANDS:
            b = x[(x["mid"] >= lo) & (x["mid"] < hi)]
            if len(b) < MIN_N_IS:
                continue
            for side in ("yes", "no"):
                mval = b[f"pnl_{side}"].mean()
                if best is None or mval > best[0]:
                    best = (mval, hz, lo, hi, side)
    return best


def test_rule(d: pd.DataFrame, hz: int, lo: float, hi: float, side: str) -> dict:
    s = d[(d["horizon"] == hz) & (d["mid"] >= lo) & (d["mid"] < hi)]
    r = cluster_bootstrap_mean(s[f"pnl_{side}"].to_numpy(), s["cluster"].to_numpy())
    return r | {"n": int(len(s)), "yes_rate": float(s["y"].mean()) if len(s) else None,
                "mean_price": float(s["mid"].mean()) if len(s) else None}


def fmt(t: pd.DataFrame) -> str:
    return t.to_string(index=False, float_format=lambda x: f"{x:.3f}")


def main():
    m = markets()
    print(f"resolved Yes/No markets, endDate {END_MIN:%Y-%m-%d}..{END_MAX:%Y-%m-%d}, volume >= {MIN_VOLUME:,}: "
          f"{len(m)}")
    print("by group:", m["group"].value_counts().to_dict())
    f = to_fetch(m)
    h = histories(f)
    e = entries(f, h)
    fees = f["fees_enabled"].astype(str).str.lower().eq("true").mean()
    print(f"fetched {f['yes_token'].nunique()} YES histories, {h['token_id'].nunique()} non-empty; "
          f"share of fetched markets with feesEnabled: {fees:.3f}")

    out: dict = {"config": {"horizons": HORIZONS, "half_spread": HALF_SPREAD, "split": str(SPLIT.date()),
                            "min_volume": MIN_VOLUME, "min_n_is": MIN_N_IS, "control_sample": CONTROL_SAMPLE,
                            "candidates": len(HORIZONS) * len(BANDS) * 2},
                 "counts": {}, "picked": {}, "sensitivity": {}, "calibration_14d": {}}
    for g in ("deadline", "threshold", "control"):
        x = e[e["group"] == g]
        for hz in HORIZONS:
            xi = x[x["horizon"] == hz]
            out["counts"][f"{g}_{hz}d"] = {"is": int((xi["end_date"] < SPLIT).sum()),
                                          "oos": int((xi["end_date"] >= SPLIT).sum()),
                                          "events": int(xi["cluster"].nunique())}
    print("\nmarkets with an entry price (IS / OOS):")
    for k, v in out["counts"].items():
        print(f"  {k:14s} {v['is']:5d} / {v['oos']:5d}   events {v['events']}")

    d_all = score(e, HALF_SPREAD)
    for g in ("deadline", "threshold", "control"):
        d = d_all[d_all["group"] == g]
        print(f"\n=== {g}: calibration at {CAL_HORIZON}d (all years; P&L after {HALF_SPREAD*100:.1f}c half-spread)")
        bt = band_table(d[d["horizon"] == CAL_HORIZON])
        print(fmt(bt))
        out["calibration_14d"][g] = bt.to_dict("records")

    for g in ("deadline", "threshold", "control"):
        d = d_all[d_all["group"] == g]
        is_, oos = d[d["end_date"] < SPLIT], d[d["end_date"] >= SPLIT]
        print(f"\n=== {g}: in-sample bands by horizon (endDate < {SPLIT:%Y-%m-%d})")
        for hz in HORIZONS:
            print(f"-- {hz}d")
            print(fmt(band_table(is_[is_["horizon"] == hz])))
        best = pick(is_)
        if best is None:
            out["picked"][g] = {"note": "no cell with enough in-sample markets"}
            continue
        _, hz, lo, hi, side = best
        res = {"horizon": hz, "band": f"{lo:.2f}-{hi:.2f}", "side": side,
               "is": test_rule(is_, hz, lo, hi, side), "oos": test_rule(oos, hz, lo, hi, side)}
        out["picked"][g] = res
        print(f"\n{g} pick (best of {out['config']['candidates']} on IS): buy {side.upper()} at {hz}d, "
              f"YES {lo:.2f}-{hi:.2f}")
        print(json.dumps(res, indent=2))
        print(f"-- OOS bands at {hz}d (reference)")
        print(fmt(band_table(oos[oos["horizon"] == hz])))
        sens = {}
        for hs in SENSITIVITY:
            dd = score(e[e["group"] == g], hs)
            sens[f"{hs:.3f}"] = {"is": test_rule(dd[dd["end_date"] < SPLIT], hz, lo, hi, side)["mean"],
                                 "oos": test_rule(dd[dd["end_date"] >= SPLIT], hz, lo, hi, side)["mean"]}
        out["sensitivity"][g] = sens
        print("half-spread sensitivity (mean P&L IS / OOS):",
              {k: (round(v["is"], 4), round(v["oos"], 4)) for k, v in sens.items()})

    # The hypothesis itself, fixed in advance: buy NO on deadline markets at every horizon and band.
    d = d_all[d_all["group"] == "deadline"]
    pre = {}
    for hz in HORIZONS:
        for part, x in (("is", d[d["end_date"] < SPLIT]), ("oos", d[d["end_date"] >= SPLIT])):
            xi = x[(x["horizon"] == hz) & (x["mid"] >= 0.01) & (x["mid"] < 0.99)]
            pre[f"{hz}d_{part}"] = cluster_bootstrap_mean(xi["pnl_no"].to_numpy(), xi["cluster"].to_numpy()) | {
                "n": int(len(xi)), "yes_rate": float(xi["y"].mean()), "mean_price": float(xi["mid"].mean())}
    out["deadline_buy_no_all_bands"] = pre
    print("\n=== deadline, buy NO in every band 0.01-0.99 (the hypothesis as stated, no search):")
    for k, v in pre.items():
        print(f"  {k:8s} n={v['n']:5d} price {v['mean_price']:.3f} yes_rate {v['yes_rate']:.3f} "
              f"pnl_no {v['mean']:+.4f} [{v['lo']:+.4f}, {v['hi']:+.4f}] p={v['p']:.3f}")

    # Post hoc (chosen after seeing the 14d calibration table, so NOT a verdict): mid-priced deadline
    # markets looked overpriced. Buy NO when YES is 0.35-0.90.
    post = {}
    for hz in HORIZONS:
        for part, x in (("is", d[d["end_date"] < SPLIT]), ("oos", d[d["end_date"] >= SPLIT])):
            xi = x[(x["horizon"] == hz) & (x["mid"] >= 0.35) & (x["mid"] < 0.90)]
            post[f"{hz}d_{part}"] = cluster_bootstrap_mean(xi["pnl_no"].to_numpy(), xi["cluster"].to_numpy()) | {
                "n": int(len(xi)), "yes_rate": float(xi["y"].mean()), "mean_price": float(xi["mid"].mean())}
    out["posthoc_deadline_no_mid_0.35_0.90"] = post
    print("\n=== POST HOC (picked after seeing the data; not a verdict): deadline, buy NO when YES 0.35-0.90:")
    for k, v in post.items():
        print(f"  {k:8s} n={v['n']:5d} price {v['mean_price']:.3f} yes_rate {v['yes_rate']:.3f} "
              f"pnl_no {v['mean']:+.4f} [{v['lo']:+.4f}, {v['hi']:+.4f}] p={v['p']:.3f}")
    print("\n=== deadline OOS bands by horizon (reference)")
    oos_d = d[d["end_date"] >= SPLIT]
    for hz in HORIZONS:
        print(f"-- {hz}d")
        print(fmt(band_table(oos_d[oos_d["horizon"] == hz])))
    fe = f.assign(oos=f["end_date"] >= SPLIT, fee=f["fees_enabled"].astype(str).str.lower().eq("true"))
    fee_tab = fe.groupby(["group", "oos"])["fee"].mean().round(3)
    print("\nshare of fetched markets with feesEnabled now (group, OOS):", fee_tab.to_dict())
    out["fees_enabled_share"] = {f"{g}_{'oos' if o else 'is'}": v for (g, o), v in fee_tab.items()}

    ex = e[(e["group"] == "deadline")].drop_duplicates("id")["question"].sample(15, random_state=SEED).tolist()
    out["deadline_examples"] = ex
    (HERE / "results.json").write_text(json.dumps(out, indent=2, default=float))


if __name__ == "__main__":
    main()
