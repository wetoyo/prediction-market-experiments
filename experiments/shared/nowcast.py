"""Score a public-data nowcast against Kalshi's book on "above X" economic markets.

Used by ``binned/mortgage_nowcast``, ``binned/pce_from_cpi`` and
``binned/claims_naive`` (2026-12-16). Each study builds one row per settled
market with the model's P(YES) and the yes bid/ask at its entry time (see
``kalshi_settled.quotes_at``); this module does the shared scoring:

* Brier score of the model vs the market mid,
* a taker rule: buy the side whose model edge after the fee beats ``theta``,
  ``theta`` picked on the in-sample events only,
* an event-clustered bootstrap p-value for the out-of-sample P&L (all strikes
  of one release settle on the same number, so they are one cluster).

Backtest only: nothing here places orders.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

try:
    from .kalshi_settled import CONTRACTS, cluster_bootstrap_mean, taker_fee
except ImportError:  # imported as a top-level module (shared/tests put shared/ on sys.path)
    from kalshi_settled import CONTRACTS, cluster_bootstrap_mean, taker_fee


def norm_cdf(x):
    x = np.asarray(x, dtype=float)
    return 0.5 * (1 + np.vectorize(math.erf)(x / math.sqrt(2)))


def prob_above(mu, sigma, threshold):
    """P(value >= threshold) for a normal forecast. ``threshold`` already includes any rounding shift."""
    return 1 - norm_cdf((np.asarray(threshold, float) - np.asarray(mu, float)) / np.asarray(sigma, float))


def add_trades(d: pd.DataFrame, max_spread: float = 0.15) -> pd.DataFrame:
    """Keep two-sided quotes and add mid, outcome, and per-side edges and P&L (after the taker fee)."""
    d = d.dropna(subset=["yes_bid", "yes_ask", "p_model"]).copy()
    d = d[(d["yes_bid"] > 0) & (d["yes_ask"] < 1) & (d["yes_ask"] - d["yes_bid"] <= max_spread)]
    d["y"] = (d["result"] == "yes").astype(float)
    d["mid"] = (d["yes_bid"] + d["yes_ask"]) / 2
    fee_yes = taker_fee(d["yes_ask"].to_numpy(), CONTRACTS)
    no_px = 1 - d["yes_bid"]
    fee_no = taker_fee(no_px.to_numpy(), CONTRACTS)
    d["edge_yes"] = d["p_model"] - d["yes_ask"] - fee_yes
    d["edge_no"] = (1 - d["p_model"]) - no_px - fee_no
    d["pnl_yes"] = d["y"] - d["yes_ask"] - fee_yes
    d["pnl_no"] = (1 - d["y"]) - no_px - fee_no
    return d


def trades_at(d: pd.DataFrame, theta: float) -> pd.DataFrame:
    """At most one side per market: the one with the larger edge, if it beats ``theta``."""
    best_yes = d["edge_yes"] >= d["edge_no"]
    edge = np.where(best_yes, d["edge_yes"], d["edge_no"])
    pnl = np.where(best_yes, d["pnl_yes"], d["pnl_no"])
    out = d.assign(side=np.where(best_yes, "yes", "no"), edge=edge, pnl=pnl)
    return out[out["edge"] > theta]


def brier(p, y) -> float:
    p, y = np.asarray(p, float), np.asarray(y, float)
    return float(np.mean((p - y) ** 2)) if len(p) else math.nan


def evaluate(d: pd.DataFrame, is_mask: pd.Series, thetas, event_col: str = "event_ticker",
             min_trades: int = 10) -> dict:
    """Brier scores, the in-sample theta pick, and in/out-of-sample taker P&L."""
    d_is, d_oos = d[is_mask], d[~is_mask]
    out = {}
    for name, part in (("is", d_is), ("oos", d_oos)):
        out[name] = {"events": int(part[event_col].nunique()), "markets": len(part),
                     "brier_model": brier(part["p_model"], part["y"]),
                     "brier_mid": brier(part["mid"], part["y"])}
    grid = []
    for th in thetas:
        t_is, t_oos = trades_at(d_is, th), trades_at(d_oos, th)
        grid.append({"theta": th, "n_is": len(t_is), "pnl_is": float(t_is["pnl"].mean()) if len(t_is) else math.nan,
                     "n_oos": len(t_oos), "pnl_oos": float(t_oos["pnl"].mean()) if len(t_oos) else math.nan})
    grid_df = pd.DataFrame(grid)
    ok = grid_df[grid_df["n_is"] >= min_trades]
    out["grid"] = grid
    if ok.empty:
        out["pick"] = None
        return out
    th = float(ok.loc[ok["pnl_is"].idxmax(), "theta"])
    out["pick"] = {"theta": th}
    for name, part in (("is", d_is), ("oos", d_oos)):
        t = trades_at(part, th)
        out["pick"][name] = cluster_bootstrap_mean(t["pnl"].to_numpy(), t[event_col].to_numpy()) | {
            "n": len(t), "hit": float((t["pnl"] > 0).mean()) if len(t) else math.nan}
    return out


def fmt_eval(name: str, r: dict) -> str:
    lines = [f"== {name}"]
    for part in ("is", "oos"):
        x = r[part]
        lines.append(f"  {part:3s}: {x['events']} events, {x['markets']} markets, "
                     f"Brier model {x['brier_model']:.4f} vs mid {x['brier_mid']:.4f}")
    lines.append("  theta grid (n / mean P&L per contract):")
    for g in r["grid"]:
        lines.append(f"    theta {g['theta']:.2f}: IS {g['n_is']:4d} {g['pnl_is']:+.4f} | OOS {g['n_oos']:4d} {g['pnl_oos']:+.4f}")
    p = r.get("pick")
    if p:
        lines.append(f"  pick theta {p['theta']:.2f}:")
        for part in ("is", "oos"):
            x = p[part]
            lines.append(f"    {part:3s}: n {x['n']}, mean {x['mean']:+.4f} (95% CI {x['lo']:+.4f}..{x['hi']:+.4f}), "
                         f"p {x['p']:.3f}, events {x['clusters']}, hit {x['hit']:.2f}")
    else:
        lines.append("  no theta with enough in-sample trades")
    return "\n".join(lines)
