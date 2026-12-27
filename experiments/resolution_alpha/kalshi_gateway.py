"""Gateway to Kalshi for this experiment: the live feed and orders through
shared/live_engine (see its README.md), the rest from the client code in the
prediction_market_scraper submodule.
"""

import sys
from pathlib import Path

_SHARED_DIR = str(Path(__file__).resolve().parents[1] / "shared")
if _SHARED_DIR not in sys.path:
    sys.path.append(_SHARED_DIR)

# Puts the Kalshi client directory on sys.path, so import it first.
from live_engine import (  # noqa: E402
    BookSnapshot,
    MarketFeed,
    TradingClient as KalshiTradingClient,
    get_json,
    native as live_engine_native,
)
from fetch_historical import BASE_URL, fetch_markets, fetch_orderbook, fetch_series  # noqa: E402


def fetch_market(ticker: str) -> dict:
    """Single-market lookup, for check_resolutions.py. Public, no auth."""
    return get_json(f"{BASE_URL}/markets/{ticker}")["market"]


__all__ = [
    "BookSnapshot", "KalshiTradingClient", "MarketFeed", "fetch_market", "fetch_markets", "fetch_orderbook",
    "fetch_series", "live_engine_native",
]
