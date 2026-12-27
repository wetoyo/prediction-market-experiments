"""Shared live engine: market data in, orders out. Start with README.md; for
making a strategy fast on it, PERFORMANCE.md.

    from live_engine import MarketFeed, TradingClient, get_json

The work is done by the compiled module `live_engine_native` when it is
installed, and by pure Python otherwise, with the same results.
LIVE_ENGINE_NATIVE=0 forces pure Python.
"""

import os
import sys
from pathlib import Path

native = None
if os.environ.get("LIVE_ENGINE_NATIVE", "1") != "0":
    try:
        import live_engine_native as native
    except ImportError:
        pass

# The Kalshi client package uses bare same-directory imports.
_KALSHI_CLIENT_DIR = str(Path(__file__).resolve().parents[3] / "prediction_market_scraper" / "Clients" / "Kalshi")
if _KALSHI_CLIENT_DIR not in sys.path:
    sys.path.insert(0, _KALSHI_CLIENT_DIR)

from .books import BookSnapshot, PythonBooks  # noqa: E402
from .feed import MarketFeed  # noqa: E402
from .rest import TradingClient, get_json  # noqa: E402

__all__ = ["BookSnapshot", "MarketFeed", "PythonBooks", "TradingClient", "get_json", "native"]
