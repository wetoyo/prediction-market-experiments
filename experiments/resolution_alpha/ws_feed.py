"""resolution_alpha's market-data feed: shared/live_engine's MarketFeed plus the
settlement index of each underlying that has one. Until a book or index has data
the runner falls back to REST (fetch_orderbook, spot_feed.py's Coinbase poll).

INDEX_ID_BY_UNDERLYING only ever holds ids confirmed against Kalshi's own
contract rules text (README.md, "Index/oracle mechanics"), never guesses. Every
other underlying relies on the Coinbase proxy and its basis risk.
"""

import json

from config import SPOT_HISTORY_SECONDS
from kalshi_gateway import MarketFeed

INDEX_ID_BY_UNDERLYING = {
    "BTC": "BRTI",
    "ETH": "ETHUSD_RTI",
}


class KalshiWebsocketFeed(MarketFeed):
    """Accessors match spot_feed.SpotFeed's, so runner.py can use either."""

    def __init__(self):
        super().__init__(INDEX_ID_BY_UNDERLYING.values(), SPOT_HISTORY_SECONDS)

    def get_orderbook_fp(self, ticker: str) -> dict | None:
        """The book in fetch_orderbook's shape, or None."""
        return self.book(ticker)

    def get_orderbook_age(self, ticker: str) -> float | None:
        """Seconds since this book last changed; see config.MAX_ORDERBOOK_AGE_SECONDS."""
        return self.data.age(ticker)

    def index_id_for(self, underlying: str) -> str | None:
        return INDEX_ID_BY_UNDERLYING.get(underlying)

    def latest_index_value(self, underlying: str) -> tuple[float, float] | None:
        index_id = self.index_id_for(underlying)
        return None if index_id is None else self.data.index_latest(index_id)

    def index_history(self, underlying: str) -> list[tuple[float, float]]:
        index_id = self.index_id_for(underlying)
        return [] if index_id is None else self.data.index_history(index_id)

    def _handle_message(self, message: dict) -> None:
        """Applies one decoded message (tests)."""
        if not self.data.apply(json.dumps(message).encode()):
            self._handle_control(message)
