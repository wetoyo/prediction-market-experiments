"""Whole-life hourly candles for settled Kalshi markets, cached per series (no key, no orders).

``kalshi_settled.quotes_at`` gives one quote per market. The 2026-12-14 studies
(tnote_stale_quote, dutch_book) need every hourly quote of every market in an
event, so this module pulls each market's candles from ``open_time`` to
``close_time`` once and keeps them in ``<cache>/candles_<SERIES>.csv``.

Data comes through the ``kalshi_history`` vendor in wetoyo/vendors (public REST,
live and historical tiers). Set ``VENDORS_PATH`` if the vendors repo isn't
installed.
"""

from __future__ import annotations

import math
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd

from kalshi_settled import _RateLimiter, _vendor

COLS = ["ticker", "end_period_ts", "yes_bid_close", "yes_ask_close", "price_close", "volume"]


def lifetime_candles(markets: pd.DataFrame, cache: Path, series: str, period_interval: int = 60,
                     workers: int = 6, per_sec: float = 9.0, max_days: float = 40.0) -> pd.DataFrame:
    """Hourly candles over each market's life. ``markets`` needs ticker, open_time, close_time, tier.

    Markets that lived longer than ``max_days`` are cut to their last ``max_days``
    (Kalshi caps candles per request). Resumable: tickers already in the cache are skipped,
    and tickers that returned nothing are recorded with an empty row so they aren't re-asked.
    A failed request is not recorded, so the next run retries it.
    """
    cache.mkdir(parents=True, exist_ok=True)
    f = cache / f"candles_{series}.csv"
    done = set()
    if f.exists():
        done = set(pd.read_csv(f, usecols=["ticker"])["ticker"])
    todo = markets[~markets["ticker"].isin(done)]
    if len(todo):
        v = _vendor()
        rl = _RateLimiter(per_sec)
        lock = threading.Lock()
        header = [not f.exists()]

        def one(row):
            close = pd.Timestamp(row["close_time"])
            open_ = max(pd.Timestamp(row["open_time"]), close - pd.Timedelta(days=max_days))
            rl.wait()
            try:
                hist = True if row.get("tier") == "historical" else None
                c = v.fetch("candlesticks", ticker=row["ticker"], start=open_, end=close,
                            period_interval=period_interval, series_ticker=series, historical=hist)
            except Exception as exc:  # noqa: BLE001 - one bad market shouldn't sink the run
                print(f"  {row['ticker']}: {exc} (not cached, retried next run)", flush=True)
                return pd.DataFrame(columns=COLS)
            if c.empty:
                return pd.DataFrame([{**{k: math.nan for k in COLS}, "ticker": row["ticker"]}])
            return c[COLS]

        def write(parts):
            if parts:
                out = pd.concat(parts, ignore_index=True)
                if len(out):
                    out.to_csv(f, mode="a", header=header[0], index=False)
                    header[0] = False

        buf = []
        with ThreadPoolExecutor(workers) as ex:
            for i, part in enumerate(ex.map(one, [r for _, r in todo.iterrows()])):
                with lock:
                    buf.append(part)
                    if len(buf) >= 100:
                        write(buf)
                        buf = []
                if i and i % 500 == 0:
                    print(f"  {series} candles: {i}/{len(todo)}", flush=True)
        write(buf)
    if not f.exists():
        raise RuntimeError(f"no candles fetched for {series}")
    c = pd.read_csv(f).dropna(subset=["end_period_ts"])
    c["end_period_ts"] = c["end_period_ts"].astype("int64")
    return c.drop_duplicates(["ticker", "end_period_ts"], keep="last")


def interval_of(row) -> tuple[float, float]:
    """Settlement-value interval [lo, hi) of a numeric bracket market, from its strikes.

    Kalshi rules: ``between`` covers floor..cap inclusive (values quoted to ``step``),
    ``greater`` is strictly above floor, ``less`` strictly below cap. Returns half-open
    bounds on the continuous scale, assuming the settlement value is rounded to
    ``row['step']`` (e.g. 0.01 for yields, 1 for whole degrees).
    """
    step = row["step"]
    h = step / 2
    st = row["strike_type"]
    if st == "between":
        return row["floor_strike"] - h, row["cap_strike"] + h
    if st == "greater":
        return row["floor_strike"] + h, math.inf
    if st == "less":
        return -math.inf, row["cap_strike"] - h
    if st == "greater_or_equal":
        return row["floor_strike"] - h, math.inf
    if st == "less_or_equal":
        return -math.inf, row["cap_strike"] + h
    raise ValueError(f"unknown strike_type {st!r}")
