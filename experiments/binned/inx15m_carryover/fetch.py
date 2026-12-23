"""Download step for inx15m_carryover: settled KXINX15M markets (S&P 500 15-minute up/down) and
their one-minute candles. Cached under data/ (gitignored). Needs wetoyo/vendors with the
kalshi_history vendor's batch_candlesticks dataset (VENDORS_PATH or installed).
"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent / "shared"))

from kalshi_minute import event_minute_candles, settled_series  # noqa: E402

DATA = HERE / "data"


def main():
    m = settled_series("KXINX15M", DATA)
    print(f"KXINX15M: {len(m)} markets, {m.close_time.min()} .. {m.close_time.max()}")
    c = event_minute_candles(m, DATA, "KXINX15M", per_sec=4)
    print(f"candles: {len(c)} rows")


if __name__ == "__main__":
    main()
