"""Download step for tenyear_hourly: settled KX10YRRATEH markets (hourly 10-year Treasury yield,
settled on Pyth's 10Y UST feed), their one-minute candles, and Yahoo 5-minute 10-year note futures
(ZN=F) bars. Cached under data/ (gitignored). Needs wetoyo/vendors (VENDORS_PATH or installed).
Yahoo keeps 5-minute bars for about 60 days.
"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent / "shared"))

import pandas as pd  # noqa: E402
from kalshi_minute import event_minute_candles, settled_series  # noqa: E402
from kalshi_settled import _vendor  # noqa: E402

DATA = HERE / "data"


def main():
    m = settled_series("KX10YRRATEH", DATA)
    print(f"KX10YRRATEH: {len(m)} markets in {m.event_ticker.nunique()} events")
    c = event_minute_candles(m, DATA, "KX10YRRATEH", per_sec=4)
    print(f"candles: {len(c)} rows")
    f = DATA / "yh_ZNF_5m.pkl"
    if not f.exists():
        _vendor()
        from vendors import get_vendor
        get_vendor("yahoo").fetch("chart", tickers="ZN=F", interval="5m", range="60d").to_pickle(f)
    print(f"ZN=F 5m: {len(pd.read_pickle(f))} bars")


if __name__ == "__main__":
    main()
