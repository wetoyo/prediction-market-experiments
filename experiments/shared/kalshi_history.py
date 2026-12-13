"""Backtest helpers for settled Kalshi markets (pure functions + a cached fetch).

Used by the economics backtests (fed_longshot, cpi_gas_nowcast, inx_vix_width).
Data comes from the ``kalshi`` vendor in wetoyo/vendors (``settled_markets`` and
``candlesticks`` datasets, public endpoints, no API key). Nothing here places orders.

Fee model: 0.07 * contracts * price * (1 - price), rounded up to $0.0001 per fill,
the same formula as ``btc_implied_prob/fees.py`` (validated against real fills).
Every simulated trade crosses the spread: YES is bought at the yes ask, NO at
1 - yes bid.
"""

from __future__ import annotations

import math
import pickle
from collections.abc import Callable, Sequence
from pathlib import Path

import numpy as np
import pandas as pd

FEE_RATE = 0.07


def fee(price: float, contracts: float = 1.0, rate: float = FEE_RATE) -> float:
    """Kalshi taker fee in dollars for one fill."""
    if contracts <= 0:
        return 0.0
    return math.ceil(rate * contracts * price * (1.0 - price) * 10000) / 10000.0


def to_unix(times) -> pd.Series:
    """ISO timestamps -> int unix seconds, whatever datetime unit pandas picks."""
    t = pd.to_datetime(pd.Series(times), utc=True, format="ISO8601")
    return ((t - pd.Timestamp("1970-01-01", tz="UTC")) // pd.Timedelta("1s")).astype("int64")


def norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def trade_pnl(side: str, yes_bid: float, yes_ask: float, result_yes: bool) -> tuple[float, float]:
    """(pnl, cost) in dollars for one contract bought at the touch and held to settlement."""
    if side == "yes":
        price = yes_ask
        payoff = 1.0 if result_yes else 0.0
    elif side == "no":
        price = 1.0 - yes_bid
        payoff = 0.0 if result_yes else 1.0
    else:
        raise ValueError(side)
    return payoff - price - fee(price), price + fee(price)


def tradable(yes_bid: float | None, yes_ask: float | None) -> bool:
    """A real two-sided quote: bid >= 1c, ask <= 99c, bid < ask."""
    if yes_bid is None or yes_ask is None or pd.isna(yes_bid) or pd.isna(yes_ask):
        return False
    return 0.01 <= yes_bid < yes_ask <= 0.99


def snapshot(candles: pd.DataFrame, at_ts: int) -> pd.Series | None:
    """Last candle that ended at or before ``at_ts`` and carries both a bid and an ask."""
    c = candles[(candles.end_period_ts <= at_ts)].dropna(subset=["yes_bid_close", "yes_ask_close"])
    if c.empty:
        return None
    return c.sort_values("end_period_ts").iloc[-1]


def cluster_bootstrap_p(pnl: pd.Series, clusters: pd.Series, n: int = 5000, seed: int = 0) -> float:
    """One-sided p-value that mean P&L per event-cluster sum is <= 0.

    Resamples whole events (markets in one event settle on the same number, so
    they are not independent) and counts how often the resampled total is <= 0.
    """
    by = pnl.groupby(clusters.values).sum()
    if len(by) < 2:
        return float("nan")
    rng = np.random.default_rng(seed)
    vals = by.to_numpy()
    sims = rng.choice(vals, size=(n, len(vals)), replace=True).sum(axis=1)
    return float((sims <= 0).mean())


def cached(path: Path, build: Callable[[], object]):
    """Pickle-cache ``build()`` at ``path`` (data/ is gitignored in each experiment)."""
    path = Path(path)
    if path.exists():
        with path.open("rb") as f:
            return pickle.load(f)
    obj = build()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as f:
        pickle.dump(obj, f)
    return obj


def fetch_candles(tickers: Sequence[str], start_ts: Sequence[int], end_ts: Sequence[int],
                  period_interval: int, series_ticker: str, workers: int = 2) -> pd.DataFrame:
    """Candles for many markets through the vendors ``kalshi`` vendor, a few in parallel."""
    from concurrent.futures import ThreadPoolExecutor

    from vendors import get_vendor

    k = get_vendor("kalshi")

    def one(args):
        t, s, e = args
        try:
            return k.fetch("candlesticks", tickers=t, start_ts=int(s), end_ts=int(e),
                           period_interval=period_interval, series_ticker=series_ticker)
        except Exception as exc:  # one bad market shouldn't sink the run
            print(f"  candles failed for {t}: {exc}")
            return pd.DataFrame()

    with ThreadPoolExecutor(workers) as ex:
        parts = list(ex.map(one, zip(tickers, start_ts, end_ts)))
    parts = [p for p in parts if not p.empty]
    return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()


def summarize(trades: pd.DataFrame, label: str) -> dict:
    """Headline numbers for a set of simulated trades (needs pnl, cost, event columns)."""
    if trades.empty:
        return {"label": label, "trades": 0, "events": 0}
    pnl = trades.pnl
    return {
        "label": label,
        "trades": int(len(trades)),
        "events": int(trades.event.nunique()),
        "total_pnl": round(float(pnl.sum()), 2),
        "pnl_per_contract_c": round(100 * float(pnl.mean()), 2),
        "roi_on_cost": round(float(pnl.sum() / trades.cost.sum()), 4),
        "hit_rate": round(float((pnl > 0).mean()), 3),
        "fees_paid": round(float(trades.fee_paid.sum()), 2) if "fee_paid" in trades else None,
        "p_value_event_bootstrap": round(cluster_bootstrap_p(pnl, trades.event), 4),
    }
