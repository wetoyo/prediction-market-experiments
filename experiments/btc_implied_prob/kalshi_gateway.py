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
from fetch_historical import BASE_URL, fetch_markets, fetch_orderbook, fetch_series, fetch_trades  # noqa: E402


def fetch_market(ticker: str) -> dict:
    """Single-market lookup (fetch_historical.py only has the plural,
    filtered/paginated fetch_markets). Public endpoint, no auth needed.
    """
    return get_json(f"{BASE_URL}/markets/{ticker}")["market"]


def fetch_margin_market(ticker: str) -> dict:
    """A perps (margin) market, e.g. KXBTCPERP: contract_size, tick_size and
    the live top-of-book `bid`/`ask`. Public endpoint, no auth needed. Uses
    `bid`/`ask` from here rather than /orderbook, whose levels came back
    best-last on 2026-10-21 despite the spec saying best-first.
    """
    return get_json(f"{BASE_URL}/margin/markets/{ticker}")["market"]


def fetch_margin_funding_estimate(ticker: str) -> dict:
    """The perp's in-progress funding period: `funding_rate` (fraction of
    notional, longs pay shorts when positive), `next_funding_time`. Public."""
    return get_json(f"{BASE_URL}/margin/funding_rates/estimate", params={"ticker": ticker})


__all__ = [
    "fetch_series", "fetch_markets", "fetch_orderbook", "fetch_market", "fetch_margin_market",
    "fetch_margin_funding_estimate", "fetch_trades",
    "KalshiTradingClient",
]
