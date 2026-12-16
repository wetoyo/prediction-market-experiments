"""Settled Kalshi markets and the price each one showed at a chosen moment.

Data comes from the ``kalshi_history`` vendor in wetoyo/vendors (public API,
no key): install it with ``pip install -e path/to/vendors`` or put the vendors
checkout on ``PYTHONPATH`` / ``VENDORS_PATH``. Results are cached as CSV under
the calling experiment's ``data/`` folder (gitignored), so a rerun is offline.

The backtests here are calibration studies: for every settled market, read the
quote at one entry time and record what it settled to. Used by
``binned/weather_longshot``, ``binned/sports_favorite`` and
``binned/politics_longshot``.
"""

from __future__ import annotations

import math
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable

import numpy as np
import pandas as pd


def _vendor():
    try:
        from vendors import get_vendor
    except ImportError:
        extra = os.environ.get("VENDORS_PATH")
        if not extra:
            raise ImportError("needs wetoyo/vendors: pip install -e <vendors> or set VENDORS_PATH")
        sys.path.insert(0, extra)
        from vendors import get_vendor
    return get_vendor("kalshi_history")


FEE_RATE = 0.07  # Kalshi taker fee: ceil(0.07 * C * P * (1 - P)) to the cent per order


def taker_fee(price: np.ndarray | float, contracts: int = 1) -> np.ndarray | float:
    """Kalshi taker fee per contract for an order of ``contracts`` at ``price``.

    Kalshi rounds the order's fee up to the next cent, so a 1-contract order
    pays a full cent even at 1c. Default sizing here is 100 contracts, where
    the rounding is under 0.01c per contract.
    """
    raw = FEE_RATE * contracts * np.asarray(price) * (1 - np.asarray(price))
    return np.ceil(np.round(raw * 100, 6)) / 100 / contracts


def settled_markets(series: list[str], cache: Path) -> pd.DataFrame:
    """Every settled market of each series (both data tiers), cached."""
    cache.mkdir(parents=True, exist_ok=True)
    frames = []
    v = None
    for s in series:
        f = cache / f"markets_{s}.csv"
        if not f.exists():
            v = v or _vendor()
            df = v.fetch("series_markets", series_ticker=s)
            keep = [c for c in ["ticker", "event_ticker", "result", "close_time", "open_time",
                                "occurrence_datetime", "expected_expiration_time", "volume_fp",
                                "floor_strike", "cap_strike", "strike_type", "yes_sub_title", "title", "tier",
                                "expiration_value"]
                    if c in df.columns]
            df = df[keep] if not df.empty else pd.DataFrame(columns=["ticker"])
            df["series"] = s
            df.to_csv(f, index=False)
        frames.append(pd.read_csv(f))
    out = pd.concat(frames, ignore_index=True)
    out = out[out["result"].isin(["yes", "no"])].copy()
    out["close_time"] = pd.to_datetime(out["close_time"], utc=True, format="ISO8601")
    return out.reset_index(drop=True)


class _RateLimiter:
    def __init__(self, per_sec: float):
        self.gap, self.lock, self.next = 1.0 / per_sec, threading.Lock(), 0.0

    def wait(self):
        with self.lock:
            now = time.monotonic()
            t = max(now, self.next)
            self.next = t + self.gap
        time.sleep(max(0.0, t - now))


def quotes_at(
    markets: pd.DataFrame,
    entry_time: Callable[[pd.Series], pd.Timestamp],
    cache_file: Path,
    period_interval: int = 60,
    lookback: pd.Timedelta = pd.Timedelta(hours=6),
    workers: int = 6,
    per_sec: float = 9.0,
) -> pd.DataFrame:
    """Yes bid/ask on the last candle ending at or before each market's entry time.

    Returns one row per ticker: ``entry_ts``, ``candle_ts``, ``yes_bid``,
    ``yes_ask``, ``last``, ``volume_before``. Already-cached tickers are skipped,
    and the cache is appended as results come in, so an interrupted run resumes.
    """
    done = set()
    if cache_file.exists():
        done = set(pd.read_csv(cache_file, usecols=["ticker"])["ticker"])
    todo = markets[~markets["ticker"].isin(done)]
    if len(todo):
        v = _vendor()
        rl = _RateLimiter(per_sec)
        lock = threading.Lock()
        header = not cache_file.exists()

        def one(row):
            et = entry_time(row)
            rec = {"ticker": row["ticker"], "entry_ts": et.isoformat(), "candle_ts": None,
                   "yes_bid": math.nan, "yes_ask": math.nan, "last": math.nan, "volume_before": math.nan}
            if et is not None and not pd.isna(et):
                rl.wait()
                try:
                    hist = True if row.get("tier") == "historical" else None
                    c = v.fetch("candlesticks", ticker=row["ticker"], start=et - lookback, end=et,
                                period_interval=period_interval, series_ticker=row["series"],
                                historical=hist)
                except Exception as e:  # noqa: BLE001 - record and move on
                    rec["candle_ts"] = f"error: {type(e).__name__}"
                    c = pd.DataFrame()
                if not c.empty:
                    c = c[c["end_period_ts"] <= int(et.timestamp())]
                if not c.empty:
                    last = c.iloc[-1]
                    rec.update(candle_ts=int(last["end_period_ts"]), yes_bid=last["yes_bid_close"],
                               yes_ask=last["yes_ask_close"], last=last["price_close"],
                               volume_before=c["volume"].sum())
            return rec

        buf = []

        def flush():
            nonlocal header, buf
            if buf:
                pd.DataFrame(buf).to_csv(cache_file, mode="a", header=header, index=False)
                header, buf = False, []

        with ThreadPoolExecutor(workers) as ex:
            for i, rec in enumerate(ex.map(one, [r for _, r in todo.iterrows()])):
                with lock:
                    buf.append(rec)
                    if len(buf) >= 200:
                        flush()
                if i and i % 1000 == 0:
                    print(f"  quotes: {i}/{len(todo)}", flush=True)
        flush()
    q = pd.read_csv(cache_file).drop_duplicates("ticker", keep="last")
    return markets.merge(q, on="ticker", how="left")


def cluster_bootstrap_mean(pnl: np.ndarray, clusters: np.ndarray, n: int = 5000, seed: int = 0) -> dict:
    """Mean P&L per trade with a cluster (e.g. per-day) bootstrap CI and one-sided p (mean <= 0)."""
    rng = np.random.default_rng(seed)
    df = pd.DataFrame({"p": pnl, "c": clusters})
    g = df.groupby("c")["p"].agg(["sum", "count"])
    s, c = g["sum"].to_numpy(), g["count"].to_numpy()
    k = len(g)
    if k < 2:
        return {"mean": float(np.mean(pnl)) if len(pnl) else math.nan, "lo": math.nan, "hi": math.nan,
                "p": math.nan, "clusters": k}
    idx = rng.integers(0, k, size=(n, k))
    boots = s[idx].sum(1) / c[idx].sum(1)
    mean = s.sum() / c.sum()
    # one-sided p for "mean <= 0": share of null-centred bootstrap means at or above the observed mean
    p = float(np.mean(boots - mean >= mean))
    return {"mean": float(mean), "lo": float(np.quantile(boots, 0.025)), "hi": float(np.quantile(boots, 0.975)),
            "p": p, "clusters": int(k)}


BANDS = [(0.01, 0.05), (0.05, 0.10), (0.10, 0.20), (0.20, 0.35), (0.35, 0.50),
         (0.50, 0.65), (0.65, 0.80), (0.80, 0.90), (0.90, 0.95), (0.95, 0.99)]
CONTRACTS = 100  # order size for the fee's cent rounding


def trade_table(q: pd.DataFrame, max_spread: float = 0.10) -> pd.DataFrame:
    """One row per market with a two-sided quote: mid, and taker P&L per contract for YES and for NO."""
    d = q.dropna(subset=["yes_bid", "yes_ask"]).copy()
    d = d[(d["yes_bid"] > 0) & (d["yes_ask"] < 1) & (d["yes_ask"] - d["yes_bid"] <= max_spread)]
    d["y"] = (d["result"] == "yes").astype(float)
    d["mid"] = (d["yes_bid"] + d["yes_ask"]) / 2
    d["pnl_yes"] = d["y"] - d["yes_ask"] - taker_fee(d["yes_ask"], CONTRACTS)
    no_px = 1 - d["yes_bid"]
    d["pnl_no"] = (1 - d["y"]) - no_px - taker_fee(no_px, CONTRACTS)
    return d


def band_table(d: pd.DataFrame, cluster: str) -> pd.DataFrame:
    """Calibration and taker P&L by YES-mid band."""
    rows = []
    for lo, hi in BANDS:
        b = d[(d["mid"] >= lo) & (d["mid"] < hi)]
        if b.empty:
            continue
        rows.append({"band": f"{lo:.2f}-{hi:.2f}", "n": len(b), "days": b[cluster].nunique(),
                     "mean_mid": b["mid"].mean(), "yes_rate": b["y"].mean(),
                     "pnl_yes": b["pnl_yes"].mean(), "pnl_no": b["pnl_no"].mean()})
    return pd.DataFrame(rows)


def pick_and_test(d: pd.DataFrame, split: pd.Timestamp, cluster: str, min_n: int = 100) -> dict:
    """Pick the best (band, side) on the in-sample part by mean P&L, then report it out of sample.

    Twenty candidates (10 bands x 2 sides) are searched, so the in-sample winner
    is biased up; only the out-of-sample row counts.
    """
    is_, oos = d[d["close_time"] < split], d[d["close_time"] >= split]
    best = None
    for lo, hi in BANDS:
        b = is_[(is_["mid"] >= lo) & (is_["mid"] < hi)]
        if len(b) < min_n:
            continue
        for side in ("yes", "no"):
            m = b[f"pnl_{side}"].mean()
            if best is None or m > best[0]:
                best = (m, lo, hi, side, len(b))
    if best is None:
        return {"note": "no band with enough in-sample trades"}
    _, lo, hi, side, n_is = best
    sel = lambda x: x[(x["mid"] >= lo) & (x["mid"] < hi)]
    bi, bo = sel(is_), sel(oos)
    res = {"band": f"{lo:.2f}-{hi:.2f}", "side": side, "candidates": 20,
           "is": cluster_bootstrap_mean(bi[f"pnl_{side}"].to_numpy(), bi[cluster].to_numpy()) | {"n": len(bi)},
           "oos": cluster_bootstrap_mean(bo[f"pnl_{side}"].to_numpy(), bo[cluster].to_numpy()) | {"n": len(bo)}}
    return res
