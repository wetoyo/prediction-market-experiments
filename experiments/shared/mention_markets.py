"""Kalshi "mention" markets (Mentions category: what will X say?) and a clean entry time.

Each event (an earnings call, a speech, a broadcast) lists one binary market per
word or phrase. A market settles YES as soon as the word is said, so its
``close_time`` comes early on YES and at the event's end on NO. Using a
market's own close time to place an entry would leak its outcome. Instead the
entry is placed per event:

    entry = max(first listing + 1h, last close in the event - 24h)

i.e. the day before the event for markets listed well ahead (earnings calls),
one hour after listing for markets listed the same day (speeches). Events in
which any market had already closed by the entry time are dropped; that is
observable at entry (some word was already said or the event already ran) and
drops whole events, not single outcomes. The event's last close is used only
as its scheduled end, which is usually known in advance (see the READMEs).

Data: ``kalshi_history`` vendor in wetoyo/vendors (public API, no key) through
``shared.kalshi_settled``. Pure functions here are tested in
``shared/tests/test_mention_markets.py``.
"""

from __future__ import annotations

import re
from pathlib import Path

import pandas as pd
import requests

LEAD = pd.Timedelta(hours=24)
AFTER_LISTING = pd.Timedelta(hours=1)


def mention_series(cache: Path) -> list[str]:
    """Tickers of every series in Kalshi's Mentions category, cached in ``series_list.csv``."""
    f = cache / "series_list.csv"
    if not f.exists():
        cache.mkdir(parents=True, exist_ok=True)
        r = requests.get("https://api.elections.kalshi.com/trade-api/v2/series",
                         params={"category": "Mentions"}, timeout=60)
        r.raise_for_status()
        pd.DataFrame({"ticker": sorted(s["ticker"] for s in r.json()["series"])}).to_csv(f, index=False)
    return pd.read_csv(f).iloc[:, 0].tolist()


def norm_word(s: str) -> str:
    """Normalise a market's word for matching across events: lower case, no
    punctuation, single spaces ("A.I. / AI" -> "a i ai")."""
    s = re.sub(r"[^a-z0-9]+", " ", str(s).lower())
    return re.sub(r"\s+", " ", s).strip()


def event_entry_times(m: pd.DataFrame, lead: pd.Timedelta = LEAD,
                      after_listing: pd.Timedelta = AFTER_LISTING) -> pd.DataFrame:
    """One row per event: ``first_open``, ``last_close``, ``first_close``, ``entry``
    (rounded up to the hour) and ``clean`` (no market closed by the entry)."""
    d = m.assign(open_time=pd.to_datetime(m["open_time"], utc=True, format="ISO8601"),
                 close_time=pd.to_datetime(m["close_time"], utc=True, format="ISO8601"))
    ev = d.groupby("event_ticker").agg(first_open=("open_time", "min"), last_close=("close_time", "max"),
                                       first_close=("close_time", "min"), n_markets=("ticker", "size"))
    entry = pd.concat([ev["first_open"] + after_listing, ev["last_close"] - lead], axis=1).max(axis=1)
    ev["entry"] = entry.dt.ceil("h")
    ev["clean"] = ev["first_close"] > ev["entry"]
    return ev


def prior_result(m: pd.DataFrame, key: list[str], time_col: str = "last_close") -> pd.Series:
    """For each market, the result (1/0) of the same ``key`` (e.g. series + word) in
    the most recent earlier event, NaN if none. ``m`` needs ``event_ticker``,
    ``y`` and ``time_col``; within an event the key must be unique."""
    d = m.sort_values(time_col)
    prev = d.groupby(key)["y"].shift(1)
    return prev.reindex(m.index)
