"""Download step for dutch_book: hourly candles of every market in settled bracket events.

Series: KXHIGHNY (NYC daily high, whole-degree brackets). The KXTNOTED and Fed-decision
candles are reused from ../../tnote_stale_quote/data and ../../fed_cross_venue/data (run their
fetch.py first). Cached under data/ (gitignored). Public endpoints, no key, no orders.
"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "shared"))

import pandas as pd  # noqa: E402
from kalshi_lifetime import lifetime_candles  # noqa: E402
from kalshi_settled import settled_markets  # noqa: E402

DATA = HERE / "data"
START = pd.Timestamp("2024-07-23", tz="UTC")
SERIES = ["KXHIGHNY"]


def main():
    for s in SERIES:
        m = settled_markets([s], DATA)
        m = m[m.close_time >= START]
        print(f"{s}: {len(m)} markets in {m.event_ticker.nunique()} events", flush=True)
        c = lifetime_candles(m, DATA, s, max_days=4)
        print(f"{s} candles: {len(c)} rows for {c.ticker.nunique()} markets", flush=True)


if __name__ == "__main__":
    main()
