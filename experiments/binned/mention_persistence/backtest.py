"""Kalshi earnings-call mention markets: does last quarter's answer predict this one?

Kalshi lists "will <company> say <word> on its earnings call?" every quarter,
mostly with the same words. A word said on the last call is likely to be said
again. The idea: the book may not lean on that enough, so last quarter's
result for the same company and word could predict the settlement beyond the
price the day before the call.

Data (keyless): every settled ``KXEARNINGSMENTION*`` market and hourly
candles via the ``kalshi_history`` vendor (wetoyo/vendors). Entry: the day
before the call (``shared.mention_markets.event_entry_times``), taker, crossing
the spread, Kalshi taker fee. Last quarter's result is the same series + word
(normalised) in the most recent earlier event, settled months before entry.

Tests:
  1. Calibration: settlement minus mid, by last quarter's result (said / not
     said / new word), in and out of sample.
  2. Trading: in sample (calls before ``SPLIT``) pick one rule from 8:
     side (YES when last quarter said it / NO when it didn't) x price band
     (all, <30c, 30-70c, >70c); report it out of sample with an
     event-clustered bootstrap.
  3. Placebo: last quarter's result taken from a random other word of the same
     company's previous call.

Run: ``VENDORS_PATH=<vendors checkout> python backtest.py``. Backtest only.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(next(p for p in HERE.parents if (p / "shared" / "mention_markets.py").exists())))
from shared.kalshi_settled import cluster_bootstrap_mean, quotes_at, settled_markets, trade_table  # noqa: E402
from shared.mention_markets import event_entry_times, norm_word, prior_result  # noqa: E402

DATA = HERE / "data"
SPLIT = pd.Timestamp("2026-06-01", tz="UTC")
BANDS = {"all": (0.0, 1.0), "<30c": (0.0, 0.30), "30-70c": (0.30, 0.70), ">70c": (0.70, 1.0)}
MAX_SPREAD = 0.10


def load() -> pd.DataFrame:
    series = [s for s in pd.read_csv(DATA / "series_list.csv").iloc[:, 0] if s.startswith("KXEARNINGSMENTION")]
    m = settled_markets(series, DATA)
    m["word"] = m["yes_sub_title"].map(norm_word)
    m["y"] = (m["result"] == "yes").astype(int)
    ev = event_entry_times(m)
    m = m.merge(ev[["last_close", "entry", "clean"]], left_on="event_ticker", right_index=True)
    # one market per word per event (duplicates are rare relistings)
    m = m.sort_values("close_time").drop_duplicates(["event_ticker", "word"], keep="last")
    m["prior"] = prior_result(m, ["series", "word"])
    m["prior_event"] = m.sort_values("last_close").groupby(["series", "word"])["event_ticker"].shift(1)
    return m


def summary(pnl: pd.Series, clusters: pd.Series) -> dict:
    if len(pnl) < 2:
        return {"n": int(len(pnl))}
    b = cluster_bootstrap_mean(pnl.to_numpy(), clusters.to_numpy())
    return {"n": int(len(pnl)), "events": int(clusters.nunique()), "pnl_c": round(100 * b["mean"], 2),
            "lo_c": round(100 * b["lo"], 2), "hi_c": round(100 * b["hi"], 2), "p": round(b["p"], 4)}


def rule_pnl(d: pd.DataFrame, side: str, band: str) -> pd.DataFrame:
    lo, hi = BANDS[band]
    want = 1 if side == "yes" else 0
    x = d[(d["prior"] == want) & (d["mid"] >= lo) & (d["mid"] < hi)]
    return x.assign(pnl=x[f"pnl_{side}"])


def calib(d: pd.DataFrame) -> pd.DataFrame:
    g = d.assign(grp=d["prior"].map({1.0: "said last call", 0.0: "not said last call"}).fillna("new word"))
    return g.groupby("grp").agg(n=("y", "size"), mean_mid=("mid", "mean"), yes_rate=("y", "mean"),
                                pnl_yes_c=("pnl_yes", "mean"), pnl_no_c=("pnl_no", "mean")).assign(
        resid_c=lambda t: 100 * (t["yes_rate"] - t["mean_mid"]),
        pnl_yes_c=lambda t: 100 * t["pnl_yes_c"], pnl_no_c=lambda t: 100 * t["pnl_no_c"]).round(3)


def main() -> None:
    m = load()
    clean = m[m["clean"]]
    print(f"earnings mention markets {len(m)} in {m['event_ticker'].nunique()} calls, "
          f"{m['series'].nunique()} companies; clean calls {clean['event_ticker'].nunique()}")
    q = quotes_at(clean.drop(columns=["entry"]).merge(clean[["ticker", "entry"]], on="ticker"),
                  lambda r: r["entry"], DATA / "quotes_earnings_day_before.csv",
                  period_interval=60, lookback=pd.Timedelta(hours=72), workers=6, per_sec=8.0)
    d = trade_table(q, max_spread=MAX_SPREAD)
    d["is"] = d["last_close"] < SPLIT
    print(f"quoted (spread <= {MAX_SPREAD:.2f}): {len(d)} markets; IS {d['is'].sum()} OOS {(~d['is']).sum()}; "
          f"with a prior {d['prior'].notna().sum()}")
    res = {"split": str(SPLIT.date()), "n_quoted": int(len(d))}
    for name, part in [("is", d[d["is"]]), ("oos", d[~d["is"]])]:
        c = calib(part)
        print(f"\ncalibration {name}:\n{c.to_string()}")
        res[f"calibration_{name}"] = c.reset_index().to_dict("records")
        # regression of settlement residual on the prior, among markets that have one
        x = part.dropna(subset=["prior"])
        r = x["y"] - x["mid"]
        diff = r[x["prior"] == 1].mean() - r[x["prior"] == 0].mean()
        # event-clustered bootstrap of the difference
        rng = np.random.default_rng(1)
        evs = x["event_ticker"].unique()
        grp = {e: g for e, g in x.assign(r=r).groupby("event_ticker")}
        boots = []
        for _ in range(2000):
            s = pd.concat([grp[e] for e in rng.choice(evs, len(evs))])
            boots.append(s.loc[s["prior"] == 1, "r"].mean() - s.loc[s["prior"] == 0, "r"].mean())
        boots = np.array(boots)
        res[f"resid_diff_{name}"] = {"diff_c": 100 * diff, "lo_c": 100 * np.nanquantile(boots, 0.025),
                                     "hi_c": 100 * np.nanquantile(boots, 0.975),
                                     "p_le_0": float(np.nanmean(boots - diff >= diff))}
        print(f"residual(said) - residual(not said): {100*diff:+.2f}c "
              f"[{100*np.nanquantile(boots,0.025):+.2f}, {100*np.nanquantile(boots,0.975):+.2f}]")

    grid = {}
    for side in ("yes", "no"):
        for band in BANDS:
            a, b = rule_pnl(d[d["is"]], side, band), rule_pnl(d[~d["is"]], side, band)
            grid[f"{side} {band}"] = {"is": summary(a["pnl"], a["event_ticker"]),
                                      "oos": summary(b["pnl"], b["event_ticker"])}
    ok = {k: v for k, v in grid.items() if v["is"].get("n", 0) >= 100}
    pick = max(ok, key=lambda k: ok[k]["is"]["pnl_c"])
    print("\nrule grid (P&L per contract after fees):")
    for k, v in grid.items():
        print(f"  {k:12s} IS {v['is']}\n  {'':12s} OOS {v['oos']}")
    print(f"picked in sample: {pick} -> OOS {grid[pick]['oos']}")

    # placebo: prior taken from a random other word of the same company's previous call
    side, band = pick.split(" ")
    prev_words = m.groupby("event_ticker")["y"].apply(lambda s: s.to_numpy()).to_dict()
    oos = d[~d["is"]].dropna(subset=["prior_event"])
    rng = np.random.default_rng(0)
    plc = []
    for _ in range(200):
        fake = oos["prior_event"].map(lambda e: rng.choice(prev_words[e])).astype(float)
        t = rule_pnl(oos.assign(prior=fake), side, band)
        plc.append(100 * t["pnl"].mean())
    real = grid[pick]["oos"].get("pnl_c", np.nan)
    print(f"placebo (random word from the previous call): mean {np.mean(plc):+.2f}c, "
          f"share >= real {np.mean(np.array(plc) >= real):.2f}")
    res.update(grid=grid, pick=pick, placebo_mean_c=float(np.mean(plc)),
               placebo_share_ge_real=float(np.mean(np.array(plc) >= real)))
    (HERE / "results").mkdir(exist_ok=True)
    (HERE / "results" / "summary.json").write_text(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    main()
