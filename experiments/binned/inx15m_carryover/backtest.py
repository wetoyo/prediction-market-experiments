"""inx15m_carryover backtest: does the S&P 500's move in the previous 15 minutes predict the next
15-minute window beyond what Kalshi's KXINX15M up/down market prices at the window's open?

Run fetch.py first. Reads data/ only; no network, no orders.

Each KXINX15M market settles YES if the S&P 500 at the window's end is at least its value at the
window's start (the strike). The previous window's return comes from the previous market's own
strike and settlement value, so it is known before the next window opens.

Model (fitted in sample only): P(up) = in-sample up-rate after an up window / after a down window,
shrunk halfway toward the overall in-sample up-rate. The trade buys YES at the ask or NO at
1 - bid on the quote k minutes after the open (k in 1, 2, 3), pays Kalshi's taker fee and holds
to settlement. k and the minimum edge are picked in sample; only the out-of-sample row counts.
P-values resample whole trading days; a permutation test shuffles the previous-window sign.
"""
import json
import math
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent / "shared"))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from kalshi_minute import pick_cell, quote_at, taker_trades  # noqa: E402
from kalshi_settled import cluster_bootstrap_mean  # noqa: E402

DATA = HERE / "data"
SPLIT = "2026-11-24"          # in sample before (ET), out of sample from: about half the days
OFFSETS = [1, 2, 3]           # minutes after the window opens
EDGES = [0.0, 0.01, 0.02, 0.04]
NY = "America/New_York"


def prepare(m: pd.DataFrame) -> pd.DataFrame:
    m = m.sort_values("close_time_ts").copy()
    m["r"] = np.log(m["expiration_value"] / m["floor_strike"])
    m["y"] = (m["result"] == "yes").astype(int)
    m["day"] = pd.to_datetime(m["close_time_ts"], unit="s", utc=True).dt.tz_convert(NY).dt.date.astype(str)
    prev = m.groupby("day")[["r", "close_time_ts"]].shift(1)
    ok = prev["close_time_ts"] == m["open_time_ts"]           # previous window must end at this open
    m["prev_r"] = np.where(ok, prev["r"], np.nan)
    m["close_ts"] = m["close_time_ts"]
    return m.dropna(subset=["prev_r"])


def model_table(is_: pd.DataFrame, shrink: float = 0.5) -> dict:
    base = is_["y"].mean()
    up = is_.loc[is_["prev_r"] > 0, "y"].mean()
    dn = is_.loc[is_["prev_r"] <= 0, "y"].mean()
    return {"base": base, "after_up": base + (1 - shrink) * (up - base),
            "after_down": base + (1 - shrink) * (dn - base), "raw_after_up": up, "raw_after_down": dn}


def run(m, c, split_ts, prev_sign):
    is_ = m[m["close_ts"] < split_ts]
    mt = model_table(is_.assign(prev_r=prev_sign.loc[is_.index]))
    rows = []
    for k in OFFSETS:
        t = m["open_time_ts"] + 60 * k
        q = quote_at(c, pd.Series(t.to_numpy(), index=m["ticker"].to_numpy()))
        d = m.merge(q, on="ticker")
        d["offset"] = k
        ps = prev_sign.loc[m.index].to_numpy()
        d["p_model"] = np.where(pd.Series(ps, index=m["ticker"]).reindex(d["ticker"]).to_numpy() > 0,
                                mt["after_up"], mt["after_down"])
        rows.append(d)
    d = pd.concat(rows, ignore_index=True).dropna(subset=["yes_bid", "yes_ask"])
    tr = []
    for e in EDGES:
        t = taker_trades(d, e)
        t["min_edge"] = e
        tr.append(t)
    return mt, d, pd.concat(tr, ignore_index=True)


def main():
    m = prepare(pd.read_pickle(DATA / "markets_KXINX15M.pkl"))
    c = pd.read_csv(DATA / "minute_KXINX15M.csv").dropna(subset=["end_period_ts"])
    c["end_period_ts"] = c["end_period_ts"].astype("int64")
    c = c.sort_values(["ticker", "end_period_ts"])
    split = pd.Timestamp(SPLIT, tz=NY)
    split_ts = int(split.timestamp())
    is_, oos = m[m["close_ts"] < split_ts], m[m["close_ts"] >= split_ts]
    lines = [f"KXINX15M {len(m)} windows with a previous window on {m['day'].nunique()} days "
             f"(IS {len(is_)} / OOS {len(oos)}); split {SPLIT} ET; "
             f"median volume {m['volume'].median():.0f} contracts per window"]
    out = {"windows": int(len(m)), "days": int(m["day"].nunique())}

    # 1) does the underlying carry over at all? (no Kalshi prices)
    for name, g in (("IS", is_), ("OOS", oos)):
        rho = float(np.corrcoef(g["prev_r"], g["r"])[0, 1])
        lines.append(f"{name}: corr(prev 15m return, next) {rho:+.3f}; up-rate after up "
                     f"{g.loc[g.prev_r > 0, 'y'].mean():.3f} (n {int((g.prev_r > 0).sum())}), after down "
                     f"{g.loc[g.prev_r <= 0, 'y'].mean():.3f} (n {int((g.prev_r <= 0).sum())}), overall {g['y'].mean():.3f}")
        out[f"carry_{name}"] = {"corr": rho, "n": int(len(g))}

    sign = np.sign(m["prev_r"])
    mt, d, tr = run(m, c, split_ts, sign)
    lines.append("model (IS, shrunk 50%): " + ", ".join(f"{k} {v:.3f}" for k, v in mt.items()))
    # 2) how the market prices the open, and its calibration
    d1 = d[d["offset"] == 1].copy()
    d1["mid"] = (d1["yes_bid"] + d1["yes_ask"]) / 2
    for name, g in (("IS", d1[d1.close_ts < split_ts]), ("OOS", d1[d1.close_ts >= split_ts])):
        gu, gd = g[g.prev_r > 0], g[g.prev_r <= 0]
        lines.append(f"{name} quote 1 min in: spread median {100*(g.yes_ask - g.yes_bid).median():.1f}c; "
                     f"mid after up {gu.mid.mean():.3f} vs outcome {gu.y.mean():.3f}; "
                     f"mid after down {gd.mid.mean():.3f} vs outcome {gd.y.mean():.3f}; "
                     f"Brier mid {((g.mid - g.y) ** 2).mean():.4f} vs model {((g.p_model - g.y) ** 2).mean():.4f}")
    pick = pick_cell(tr, ["offset", "min_edge"], split, min_n=40)
    out["model"] = mt
    out["pick"] = pick
    if "pick" in pick:
        lines.append(f"pick {pick['pick']} from {pick['cells']} cells")
        for part in ("is", "oos"):
            r = pick[part]
            lines.append(f"  {part.upper():>3}: n={r['n']} mean {100*r['mean']:+.2f}c/contract "
                         f"CI [{100*r.get('lo', math.nan):+.2f}, {100*r.get('hi', math.nan):+.2f}] p={r.get('p', math.nan):.3f} "
                         f"hit {r['hit']:.2f} days={r.get('clusters')}")
        # permutation: shuffle the previous-window sign, refit, rerun the picked cell OOS
        rng = np.random.default_rng(0)
        k, e = pick["pick"]["offset"], pick["pick"]["min_edge"]
        obs = pick["oos"]["mean"]
        null = []
        for _ in range(200):
            s2 = pd.Series(rng.permutation(sign.to_numpy()), index=sign.index)
            _, _, t2 = run(m, c, split_ts, s2)
            t2 = t2[(t2.offset == k) & (t2.min_edge == e) & (t2.close_ts >= split_ts)]
            null.append(t2["pnl"].mean() if len(t2) else np.nan)
        null = np.array(null)
        p_perm = float(np.nanmean(null >= obs))
        lines.append(f"  permutation (shuffled previous sign, 200 runs): OOS mean {100*np.nanmean(null):+.2f}c, p {p_perm:.3f}")
        out["perm_p"] = p_perm
    else:
        lines.append(pick["note"])
    txt = "\n".join(lines)
    print(txt)
    (HERE / "results").mkdir(exist_ok=True)
    (HERE / "results" / "summary.json").write_text(json.dumps(out, indent=1, default=str))


if __name__ == "__main__":
    main()
