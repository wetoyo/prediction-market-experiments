"""Download step for tnote_stale_quote: settled KXTNOTED markets and their whole-life hourly candles.

Cached under data/ (gitignored). Needs the wetoyo/vendors repo (VENDORS_PATH or installed).
"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "shared"))

import pandas as pd  # noqa: E402
from kalshi_lifetime import lifetime_candles  # noqa: E402
from kalshi_settled import settled_markets  # noqa: E402

DATA = HERE / "data"
START = pd.Timestamp("2024-07-23", tz="UTC")  # first day of Yahoo's 60-minute ^TNX history


def main():
    m = settled_markets(["KXTNOTED"], DATA)
    m = m[m.close_time >= START]
    print(f"KXTNOTED: {len(m)} markets in {m.event_ticker.nunique()} events since {START.date()}")
    c = lifetime_candles(m, DATA, "KXTNOTED")
    print(f"candles: {len(c)} rows for {c.ticker.nunique()} markets")


if __name__ == "__main__":
    main()
