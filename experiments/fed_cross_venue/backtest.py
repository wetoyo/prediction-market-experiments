"""fed_cross_venue: do Kalshi and Polymarket disagree on Fed decisions, and does the gap pay?

Run ``fetch.py`` first. For each FOMC meeting with a market on both venues (May 2024 to
Dec 2026), each day of the last 30 before the decision is one snapshot:

* Polymarket: the daily YES price stamped 00:00 UTC (data-api v2; equals the hourly point
  stamped at the same time). No bid/ask history exists, so a taker is assumed to pay
  half a cent over that price (Fed markets trade 0.1-1c wide) and no fee.
* Kalshi: yes bid/ask at the close of the hourly candle ending 01:00 UTC, so the Kalshi
  quote is never older than the Polymarket price it is compared with. Taker fee
  0.07 * p * (1 - p) per contract, rounded up per 100-contract order.

Three trades, each held to settlement:

1. ``locked``: buy YES on one venue and NO on the other when the pair costs under $1
   after fees. Riskless if both resolve the same way and both fills happen.
2. ``kalshi_follow``: trade only on Kalshi, toward Polymarket's price, when the gap is
   above ``g`` (YES at the ask if Polymarket is higher, NO at 1 - bid if lower).
3. ``poly_follow``: the mirror image on Polymarket, toward Kalshi's mid.

``g`` is picked on meetings before 2025-09-01 (in-sample) and tested on later ones.
P-values resample whole meetings (all outcomes of a meeting settle together).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "shared"))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from kalshi_settled import settled_markets, taker_fee  # noqa: E402

DATA = HERE / "data"
SPLIT = pd.Timestamp("2025-09-01", tz="UTC")
POLY_HALF_SPREAD = 0.005
GAPS = [0.0, 0.01, 0.02, 0.04, 0.06]
DIRECT = ["H0", "C25", "C26", "H25", "H26"]  # outcomes that exist as one market on both venues


def boot_p(pnl: pd.Series, cluster: pd.Series, n: int = 5000, seed: int = 0) -> float:
    by = pnl.groupby(cluster.values).sum()
    if len(by) < 2:
        return float("nan")
    rng = np.random.default_rng(seed)
    sims = rng.choice(by.to_numpy(), size=(n, len(by)), replace=True).sum(axis=1)
    return float((sims <= 0).mean())


def load() -> pd.DataFrame:
    km = settled_markets(["KXFEDDECISION", "FEDDECISION"], DATA)
    km["code"] = km.ticker.str.split("-").str[-1]
    pm = pd.read_csv(DATA / "poly_matched.csv", dtype={"yes_token": str})
    # Where Polymarket also lists "75+ bps decrease", its 50 bps market is not "cut > 25".
    has75 = set(pm[pm.title.str.contains("75", na=False)].slug)
    pm = pm[~((pm.code == "C26") & pm.slug.isin(has75))]
    pm = pm[pm.code.isin(DIRECT)]
    pairs = pm.merge(km[["ticker", "event_ticker", "code", "result", "close_time"]],
                     on=["event_ticker", "code"])
    ph = pd.read_csv(DATA / "poly_daily.csv", dtype={"token_id": str}).dropna(subset=["timestamp"])
    ph["timestamp"] = ph["timestamp"].astype("int64")
    kc = pd.read_csv(DATA / "candles_FED.csv").dropna(subset=["end_period_ts", "yes_bid_close", "yes_ask_close"])
    kc["end_period_ts"] = kc["end_period_ts"].astype("int64")

    rows = []
    for _, p in pairs.iterrows():
        close = int(p.close_time.timestamp())
        h = ph[(ph.token_id == p.yes_token) & (ph.timestamp >= close - 30 * 86400) & (ph.timestamp + 3600 < close)]
        c = kc[kc.ticker == p.ticker].sort_values("end_period_ts")
        if h.empty or c.empty:
            continue
        snap = pd.merge_asof(h.assign(k_ts=h.timestamp + 3600).sort_values("k_ts"), c,
                             left_on="k_ts", right_on="end_period_ts", direction="backward",
                             tolerance=6 * 3600)
        for _, s in snap.dropna(subset=["yes_bid_close"]).iterrows():
            rows.append({"meeting": p.event_ticker, "close": p.close_time, "code": p.code,
                         "ts": s.timestamp, "poly": s.price, "k_bid": s.yes_bid_close,
                         "k_ask": s.yes_ask_close, "k_yes": p.result == "yes",
                         "poly_yes": bool(p.resolved_yes)})
    return pd.DataFrame(rows)


def trades(d: pd.DataFrame, kind: str, g: float) -> pd.DataFrame:
    out = []
    y = d.k_yes.astype(float)
    if kind == "locked":
        # Kalshi YES + Polymarket NO
        c1 = d.k_ask + taker_fee(d.k_ask, 100) + (1 - d.poly + POLY_HALF_SPREAD)
        pay1 = y + (1 - d.poly_yes.astype(float))
        # Kalshi NO + Polymarket YES
        c2 = (1 - d.k_bid) + taker_fee(1 - d.k_bid, 100) + (d.poly + POLY_HALF_SPREAD)
        pay2 = (1 - y) + d.poly_yes.astype(float)
        for cost, pay in [(c1, pay1), (c2, pay2)]:
            m = cost < 1 - g
            out.append(pd.DataFrame({"meeting": d.meeting[m], "close": d.close[m], "cost": cost[m],
                                     "pnl": (pay - cost)[m], "edge": (1 - cost)[m]}))
    elif kind == "kalshi_follow":
        buy_yes = d.poly - d.k_ask - taker_fee(d.k_ask, 100) > g
        buy_no = d.k_bid - d.poly - taker_fee(1 - d.k_bid, 100) > g
        for m, cost, pay in [(buy_yes, d.k_ask + taker_fee(d.k_ask, 100), y),
                             (buy_no & ~buy_yes, 1 - d.k_bid + taker_fee(1 - d.k_bid, 100), 1 - y)]:
            out.append(pd.DataFrame({"meeting": d.meeting[m], "close": d.close[m], "cost": cost[m],
                                     "pnl": (pay - cost)[m]}))
    elif kind == "poly_follow":
        kmid = (d.k_bid + d.k_ask) / 2
        py = d.poly_yes.astype(float)
        buy_yes = kmid - (d.poly + POLY_HALF_SPREAD) > g
        buy_no = (d.poly - POLY_HALF_SPREAD) - kmid > g
        for m, cost, pay in [(buy_yes, d.poly + POLY_HALF_SPREAD, py),
                             (buy_no & ~buy_yes, 1 - d.poly + POLY_HALF_SPREAD, 1 - py)]:
            out.append(pd.DataFrame({"meeting": d.meeting[m], "close": d.close[m], "cost": cost[m],
                                     "pnl": (pay - cost)[m]}))
    return pd.concat(out, ignore_index=True)


def summary(t: pd.DataFrame) -> dict:
    if t.empty:
        return {"n": 0, "meetings": 0}
    return {"n": int(len(t)), "meetings": int(t.meeting.nunique()),
            "pnl_c": round(100 * t.pnl.mean(), 2), "total": round(float(t.pnl.sum()), 2),
            "hit": round(float((t.pnl > 0).mean()), 3), "p": round(boot_p(t.pnl, t.meeting), 3)}


def main():
    d = load()
    d["gap"] = d.poly - (d.k_bid + d.k_ask) / 2
    d["k_spread"] = d.k_ask - d.k_bid
    out = {"snapshots": int(len(d)), "meetings": int(d.meeting.nunique()),
           "resolution_mismatch_markets": int((d.groupby(["meeting", "code"]).apply(
               lambda x: (x.k_yes != x.poly_yes).any(), include_groups=False)).sum())}
    print(f"{len(d)} market-day snapshots across {d.meeting.nunique()} meetings "
          f"({d.close.min().date()} .. {d.close.max().date()})")
    print(f"resolution mismatches (outcome-level): {out['resolution_mismatch_markets']}")
    q = d.gap.abs().quantile([0.5, 0.9, 0.99])
    print(f"|Polymarket - Kalshi mid|: median {100*q[0.5]:.2f}c, p90 {100*q[0.9]:.2f}c, p99 {100*q[0.99]:.2f}c; "
          f"Kalshi spread median {100*d.k_spread.median():.1f}c")
    out["abs_gap_c"] = {k: round(100 * v, 2) for k, v in zip(["p50", "p90", "p99"], q)}
    out["kalshi_spread_median_c"] = round(100 * d.k_spread.median(), 2)

    # Calibration of each venue's last pre-announcement price (Brier).
    last = d.sort_values("ts").groupby(["meeting", "code"]).tail(1)
    kmid = (last.k_bid + last.k_ask) / 2
    out["brier_last"] = {"kalshi_mid": round(float(((kmid - last.k_yes) ** 2).mean()), 4),
                         "polymarket": round(float(((last.poly - last.poly_yes) ** 2).mean()), 4)}
    print(f"Brier on the last snapshot: Kalshi mid {out['brier_last']['kalshi_mid']}, "
          f"Polymarket {out['brier_last']['polymarket']}")

    is_, oos = d[d.close < SPLIT], d[d.close >= SPLIT]
    out["is_meetings"], out["oos_meetings"] = int(is_.meeting.nunique()), int(oos.meeting.nunique())
    res = {}
    for kind in ["locked", "kalshi_follow", "poly_follow"]:
        res[kind] = {}
        print(f"\n{kind}:  gap  | in-sample n, c/contract, p | out-of-sample n, c/contract, p")
        for g in GAPS:
            a, b = summary(trades(is_, kind, g)), summary(trades(oos, kind, g))
            res[kind][str(g)] = {"is": a, "oos": b}
            print(f"  {g:.2f} | {a['n']:5d} {a.get('pnl_c', float('nan')):6.2f} {a.get('p', float('nan')):5.2f} "
                  f"| {b['n']:5d} {b.get('pnl_c', float('nan')):6.2f} {b.get('p', float('nan')):5.2f}")
        # In-sample pick: best mean with at least 30 trades.
        cands = [(v["is"].get("pnl_c", -1e9), g) for g, v in res[kind].items() if v["is"]["n"] >= 30]
        if cands:
            pick = max(cands)[1]
            res[kind]["pick"] = {"gap": float(pick), **res[kind][pick]}
            print(f"  in-sample pick g={pick}: OOS {res[kind][pick]['oos']}")
    out["results"] = res

    # Which venue is closer to the outcome when they disagree by >= 1c? (paired Brier, by meeting)
    dis = d[d.gap.abs() >= 0.01].copy()
    kmid = (dis.k_bid + dis.k_ask) / 2
    dis["brier_diff"] = (kmid - dis.k_yes) ** 2 - (dis.poly - dis.poly_yes) ** 2  # > 0: Polymarket closer
    out["disagreement_brier"] = {}
    for name, sub in [("is", dis[dis.close < SPLIT]), ("oos", dis[dis.close >= SPLIT])]:
        out["disagreement_brier"][name] = {"n": int(len(sub)), "meetings": int(sub.meeting.nunique()),
                                           "kalshi_minus_poly": round(float(sub.brier_diff.mean()), 4),
                                           "p_poly_not_better": round(boot_p(sub.brier_diff, sub.meeting), 3)}
    print(f"\nBrier(Kalshi mid) - Brier(Polymarket) where they differ by >= 1c: {out['disagreement_brier']}")

    # Who moves to close the gap by the next day's snapshot?
    d2 = d.sort_values("ts").copy()
    d2["kmid"] = (d2.k_bid + d2.k_ask) / 2
    g = d2.groupby(["meeting", "code"])
    d2["dk"], d2["dp"] = g.kmid.shift(-1) - d2.kmid, g.poly.shift(-1) - d2.poly
    big = d2[(d2.gap.abs() >= 0.01) & d2.dk.notna()]
    sgn = np.sign(big.gap)
    out["next_day_closure_c"] = {"kalshi_toward_poly": round(100 * float((sgn * big.dk).mean()), 2),
                                 "poly_toward_kalshi": round(100 * float((-sgn * big.dp).mean()), 2),
                                 "n": int(len(big))}
    print(f"next-day move toward the other venue (c, gaps >= 1c): {out['next_day_closure_c']}")

    # Control for kalshi_follow: same snapshots, every Kalshi favourite bought at the ask.
    ctrl = {}
    for name, sub in [("is", is_), ("oos", oos)]:
        fav = sub[(sub.k_bid + sub.k_ask) / 2 >= 0.5]
        pnl = fav.k_yes.astype(float) - fav.k_ask - taker_fee(fav.k_ask, 100)
        ctrl[name] = {"n": int(len(fav)), "pnl_c": round(100 * float(pnl.mean()), 2),
                      "p": round(boot_p(pnl, fav.meeting), 3)}
    out["control_buy_every_kalshi_favourite"] = ctrl
    print(f"control, buy every Kalshi favourite at the ask: {ctrl}")
    lk = trades(d, "locked", 0.0)
    out["locked_any"] = {"snapshots": int(len(lk)), "meetings": int(lk.meeting.nunique()) if len(lk) else 0,
                         "median_edge_c": round(100 * float(lk.edge.median()), 2) if len(lk) else None,
                         "max_edge_c": round(100 * float(lk.edge.max()), 2) if len(lk) else None}
    print(f"\nlocked pairs under $1 at any gap: {out['locked_any']}")
    (HERE / "results").mkdir(exist_ok=True)
    (HERE / "results" / "summary.json").write_text(json.dumps(out, indent=2, default=str))


if __name__ == "__main__":
    main()
