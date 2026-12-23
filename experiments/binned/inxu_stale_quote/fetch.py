"""Download step for inxu_stale_quote: settled KXINXU markets, their minute candles over the last
75 minutes before close, and Yahoo's 5-minute (60 days) and 1-minute (about 28 days) S&P 500
(^GSPC) bars.

Cached under data/ (gitignored). Needs wetoyo/vendors (VENDORS_PATH or installed) with the
kalshi_history vendor's batch_candlesticks dataset and the yahoo vendor's chart dataset.
Yahoo keeps 1-minute bars for about 30 days, so run this within a month of the period studied.
"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent / "shared"))

import pandas as pd  # noqa: E402
from kalshi_minute import event_minute_candles, settled_series  # noqa: E402
from kalshi_settled import _vendor  # noqa: E402  (makes VENDORS_PATH importable)

DATA = HERE / "data"


def yahoo_1m(symbol: str, days: int = 28) -> pd.DataFrame:
    """Yahoo 1-minute bars in 7-day requests (Yahoo's cap), newest first, cached."""
    f = DATA / f"yh_{symbol.strip('^').replace('=', '')}_1m.pkl"
    if f.exists():
        return pd.read_pickle(f)
    _vendor()
    from vendors import get_vendor
    v = get_vendor("yahoo")
    end = pd.Timestamp.now(tz="UTC").normalize() + pd.Timedelta(days=1)
    frames = []
    for k in range(days // 7):
        e = end - pd.Timedelta(days=7 * k)
        frames.append(v.fetch("chart", tickers=symbol, interval="1m",
                              start=str((e - pd.Timedelta(days=7)).date()), end=str(e.date())))
    df = pd.concat(frames, ignore_index=True)
    DATA.mkdir(exist_ok=True)
    df.to_pickle(f)
    return df


def main():
    m = settled_series("KXINXU", DATA)
    print(f"KXINXU: {len(m)} markets in {m.event_ticker.nunique()} events")
    c = event_minute_candles(m, DATA, "KXINXU", per_sec=4, window_s=75 * 60)
    print(f"candles: {len(c)} rows")
    f5 = DATA / "yh_GSPC_5m.pkl"
    if not f5.exists():
        from vendors import get_vendor
        get_vendor("yahoo").fetch("chart", tickers="^GSPC", interval="5m", range="60d").to_pickle(f5)
    g = yahoo_1m("^GSPC")
    print(f"^GSPC 1m: {len(g)} bars {g.time.min()} .. {g.time.max()}")


if __name__ == "__main__":
    main()
