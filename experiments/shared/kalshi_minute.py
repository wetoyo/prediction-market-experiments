"""Minute-level quotes for short-lived Kalshi markets (hourly and 15-minute series). No key, no orders.

The 2026-12-15 studies (tenyear_hourly, inxu_stale_quote, inx15m_carryover) need the
order book of every market at a given minute. Kalshi's batch endpoint
(``GET /markets/candlesticks``) returns one-minute candles for up to 100 markets
per request, through the ``kalshi_history`` vendor's ``batch_candlesticks``
dataset in wetoyo/vendors (set ``VENDORS_PATH`` if the repo isn't installed).

Kalshi only emits a candle for a minute in which something changed, so a quote
at minute t is the last candle that *ended* at or before t (``quote_at``). That
candle covers the minute before t, so the quote never looks ahead.
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pandas as pd

from kalshi_settled import _RateLimiter, _vendor

COLS = ["ticker", "end_period_ts", "yes_bid_close", "yes_ask_close", "volume"]


def settled_series(series: str, cache: Path) -> pd.DataFrame:
    """Every settled live-tier market of a series, with unix open/close and numeric strikes."""
    cache.mkdir(parents=True, exist_ok=True)
    f = cache / f"markets_{series}.pkl"
    if f.exists():
        return pd.read_pickle(f)
    m = _vendor().fetch("series_markets", series_ticker=series, tiers="live")
    m = m.copy()
    for c in ("open_time", "close_time"):
        t = pd.to_datetime(m[c], utc=True, format="ISO8601")
        m[c + "_ts"] = ((t - pd.Timestamp("1970-01-01", tz="UTC")) // pd.Timedelta("1s")).astype("int64")
    for c in ("floor_strike", "cap_strike", "expiration_value"):
        if c in m:
            m[c] = pd.to_numeric(m[c], errors="coerce")
    m["volume"] = pd.to_numeric(m.get("volume_fp", m.get("volume")), errors="coerce")
    m = m[m["result"].isin(["yes", "no"])].reset_index(drop=True)
    m.to_pickle(f)
    return m


def event_minute_candles(markets: pd.DataFrame, cache: Path, series: str, per_sec: float = 8.0,
                         lead_s: int = 120, window_s: int | None = None) -> pd.DataFrame:
    """One-minute candles for every market, fetched one event at a time and cached per series.

    Resumable: events already in the cache are skipped; an event that returned nothing is
    recorded with an empty row so it isn't asked again; a failed request is not recorded, so
    the next run retries it. ``window_s`` keeps only the last
    ``window_s`` seconds before close (plus ``lead_s``), for long-lived events.
    """
    cache.mkdir(parents=True, exist_ok=True)
    f = cache / f"minute_{series}.csv"
    done = set()
    if f.exists():
        done = set(pd.read_csv(f, usecols=["event_ticker"])["event_ticker"])
    v = _vendor()
    rl = _RateLimiter(per_sec)
    header = not f.exists()
    todo = [e for e in markets["event_ticker"].unique() if e not in done]
    for i, ev in enumerate(todo):
        g = markets[markets["event_ticker"] == ev]
        end = int(g["close_time_ts"].max())
        start = int(g["open_time_ts"].min()) - lead_s
        if window_s is not None:
            start = max(start, end - window_s - lead_s)
        rl.wait()
        try:
            c = v.fetch("batch_candlesticks", tickers=list(g["ticker"]), start=start, end=end, period_interval=1)
        except Exception as exc:  # noqa: BLE001 - one bad event shouldn't sink the run
            print(f"  {ev}: {exc} (not cached, retried next run)", flush=True)
            continue
        if c.empty:
            c = pd.DataFrame([{**{k: math.nan for k in COLS}, "ticker": ""}])
        c = c[COLS].copy()
        c["event_ticker"] = ev
        c.to_csv(f, mode="a", header=header, index=False)
        header = False
        if i and i % 100 == 0:
            print(f"  {series}: {i}/{len(todo)} events", flush=True)
    if not f.exists():
        raise RuntimeError(f"no candles fetched for {series}")
    c = pd.read_csv(f).dropna(subset=["end_period_ts"])
    c["end_period_ts"] = c["end_period_ts"].astype("int64")
    return c.drop_duplicates(["ticker", "end_period_ts"], keep="last").sort_values(["ticker", "end_period_ts"])


def quote_at(candles: pd.DataFrame, at_ts) -> pd.DataFrame:
    """Last candle per ticker that ended at or before ``at_ts`` (scalar, or a Series indexed by ticker).

    Returns ticker, yes_bid, yes_ask, quote_ts. Tickers with no candle by then are dropped.
    """
    c = candles
    if np.ndim(at_ts) == 0:
        c = c[c["end_period_ts"] <= int(at_ts)]
    else:
        lim = c["ticker"].map(at_ts)
        c = c[c["end_period_ts"] <= lim]
    last = c.groupby("ticker", sort=False).tail(1)
    return pd.DataFrame({"ticker": last["ticker"].values, "yes_bid": last["yes_bid_close"].values,
                         "yes_ask": last["yes_ask_close"].values, "quote_ts": last["end_period_ts"].values})


def taker_trades(d: pd.DataFrame, min_edge: float, max_spread: float = 1.0) -> pd.DataFrame:
    """Cross the spread where the model beats the book by more than ``min_edge`` after fees.

    ``d`` needs p_model, yes_bid, yes_ask, y (1 if YES settled). Buys YES at the ask or NO at
    1 - bid (whichever has the larger positive edge), held to settlement. Books with bid < 1c,
    ask > 99c or wider than ``max_spread`` are skipped. Returns the traded rows with side,
    price, fee, edge and pnl (dollars per contract).
    """
    from kalshi_settled import CONTRACTS, taker_fee

    d = d[(d["yes_bid"] >= 0.01) & (d["yes_ask"] <= 0.99) & (d["yes_ask"] - d["yes_bid"] <= max_spread)].copy()
    ask, bid, p = d["yes_ask"].values, d["yes_bid"].values, d["p_model"].values
    e_yes = p - ask - taker_fee(ask, CONTRACTS)
    e_no = (1 - p) - (1 - bid) - taker_fee(1 - bid, CONTRACTS)
    yes = e_yes >= e_no
    d["side"] = np.where(yes, "yes", "no")
    d["price"] = np.where(yes, ask, 1 - bid)
    d["fee"] = taker_fee(d["price"].values, CONTRACTS)
    d["edge"] = np.where(yes, e_yes, e_no)
    win = np.where(yes, d["y"].values == 1, d["y"].values == 0)
    d["pnl"] = win.astype(float) - d["price"].values - d["fee"].values
    return d[d["edge"] > min_edge]


def pick_cell(trades: pd.DataFrame, cells: list[str], split, cluster: str = "day",
              min_n: int = 30, time_col: str = "close_ts") -> dict:
    """Pick the grid cell with the largest in-sample total P&L, then report it out of sample.

    ``trades`` holds every candidate trade with its cell columns (e.g. offset, min_edge),
    ``pnl`` per contract, ``time_col`` (unix seconds) and ``cluster`` (e.g. trading day).
    Only the out-of-sample row of the picked cell counts; the in-sample winner is biased up.
    """
    from kalshi_settled import cluster_bootstrap_mean

    split_ts = int(pd.Timestamp(split).timestamp())
    is_, oos = trades[trades[time_col] < split_ts], trades[trades[time_col] >= split_ts]
    g = is_.groupby(cells)["pnl"].agg(["sum", "count", "mean"]).reset_index()
    g = g[g["count"] >= min_n]
    grid_oos = oos.groupby(cells)["pnl"].agg(["count", "mean"]).reset_index()
    if g.empty:
        return {"note": f"no cell with {min_n}+ in-sample trades", "grid_oos": grid_oos.to_dict("records")}
    best = g.sort_values("sum").iloc[-1]
    key = {c: best[c] for c in cells}
    sel = lambda x: x[np.logical_and.reduce([x[c] == v for c, v in key.items()])]
    bi, bo = sel(is_), sel(oos)
    out = {"pick": {k: (v.item() if hasattr(v, "item") else v) for k, v in key.items()}, "cells": len(g)}
    for name, b in (("is", bi), ("oos", bo)):
        r = cluster_bootstrap_mean(b["pnl"].to_numpy(), b[cluster].to_numpy()) if len(b) else {"mean": math.nan}
        out[name] = r | {"n": int(len(b)), "hit": float((b["pnl"] > 0).mean()) if len(b) else math.nan}
    out["grid_is"] = g.to_dict("records")
    out["grid_oos"] = grid_oos.to_dict("records")
    return out


def bar_close_by_end(bars: pd.DataFrame, minutes: int) -> pd.Series:
    """Yahoo bar closes indexed by the bar's END time in unix seconds (Yahoo stamps bars at their start)."""
    b = bars.drop_duplicates("time").sort_values("time")
    end = (pd.to_datetime(b["time"], utc=True) + pd.Timedelta(minutes=minutes) - pd.Timestamp("1970-01-01", tz="UTC")) \
        // pd.Timedelta("1s")
    return pd.Series(b["close"].to_numpy(), index=end.to_numpy())


def asof(series: pd.Series, ts) -> np.ndarray:
    """Last value of ``series`` (sorted unix-second index) at or before each ``ts``; NaN if none."""
    idx = series.index.to_numpy()
    i = np.searchsorted(idx, np.asarray(ts), side="right") - 1
    return np.where(i >= 0, series.to_numpy()[np.clip(i, 0, None)], np.nan)


def norm_cdf(x) -> np.ndarray:
    """Standard normal CDF, vectorised without scipy."""
    x = np.asarray(x, dtype=float)
    return 0.5 * (1 + np.vectorize(math.erf)(x / math.sqrt(2)))
