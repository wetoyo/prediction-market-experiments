"""Gateway to Kalshi for this experiment: live orders and public GETs through
shared/live_engine (see its README.md), the rest from the client code in the
prediction_market_scraper submodule.
"""

import sys
from pathlib import Path

_SHARED_DIR = str(Path(__file__).resolve().parents[1] / "shared")
if _SHARED_DIR not in sys.path:
    sys.path.append(_SHARED_DIR)

# Puts the Kalshi client directory on sys.path, so import it first.
from live_engine import TradingClient as KalshiTradingClient, get_json  # noqa: E402
from fetch_historical import (  # noqa: E402
    BASE_URL,
    _get_with_retry,
    fetch_markets,
    fetch_orderbook,
    fetch_series,
    fetch_trades,
)


def fetch_market(ticker: str) -> dict:
    """Single-market lookup (fetch_historical.py only has the plural,
    filtered/paginated fetch_markets). Public endpoint, no auth needed.
    """
    return get_json(f"{BASE_URL}/markets/{ticker}")["market"]


__all__ = [
    "BASE_URL",
    "_get_with_retry",
    "fetch_series",
    "fetch_markets",
    "fetch_orderbook",
    "fetch_market",
    "fetch_trades",
    "KalshiTradingClient",
]
