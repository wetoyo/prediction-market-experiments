"""Order books and index history in pure Python: the fallback for
live_engine_native.Feed, with the same data methods and results.
"""

import json
import time
from collections import deque

try:
    from orjson import loads
except ModuleNotFoundError:
    from json import loads

_OTHER = {"yes": "no", "no": "yes"}


class BookSnapshot(dict):
    """{"yes_dollars": [(price, qty), ...], "no_dollars": [...]}, already
    floats in ascending price order, so walking it needs no parsing or sort.
    """


class PythonBooks:
    def __init__(self, history_seconds: float, index_ids):
        self._history_seconds = history_seconds
        self._books: dict[str, dict[str, dict[float, float]]] = {}
        self._updated_at: dict[str, float] = {}
        self._index: dict[str, deque] = {i: deque() for i in index_ids}
        self._changed: dict[str, None] = {}
        self._snapshot_tickers: list[str] = []
        self._last_seq: int | None = None
        self._seq_gap: tuple[int, int] | None = None
        self._updates = 0
        self._armed = False
        self.on_signal = lambda: None

    # -- applying frames --

    def apply(self, raw) -> bool:
        message = loads(raw)
        handler = {
            "orderbook_delta": self._delta, "orderbook_snapshot": self._snapshot, "cfbenchmarks_value": self._index_tick,
        }.get(message.get("type"))
        if handler is None:
            if message.get("type") == "subscribed" and message.get("msg", {}).get("channel") == "orderbook_delta":
                self._last_seq = None  # its seq starts over
            return False
        if handler != self._index_tick:
            self._track_seq(message.get("seq"))
        if handler(message.get("msg") or {}):
            self._updates += 1
            if self._armed:
                self._armed = False
                self.on_signal()
        return True

    def _track_seq(self, seq) -> None:
        if not isinstance(seq, int):
            return
        if self._last_seq is not None and seq > self._last_seq + 1 and self._seq_gap is None:
            self._seq_gap = (self._last_seq + 1, seq)
        if self._last_seq is None or seq > self._last_seq:
            self._last_seq = seq

    def _touch(self, ticker: str) -> bool:
        self._updated_at[ticker] = time.monotonic()
        self._changed[ticker] = None
        return True

    def _snapshot(self, msg: dict) -> bool:
        ticker = msg.get("market_ticker")
        if not ticker:
            return False
        self._books[ticker] = {
            side: {float(p): float(q) for p, q in msg.get(f"{side}_dollars_fp") or []} for side in ("yes", "no")
        }
        self._snapshot_tickers.append(ticker)
        return self._touch(ticker)

    def _delta(self, msg: dict) -> bool:
        ticker, side = msg.get("market_ticker"), msg.get("side")
        if not ticker or side not in _OTHER:
            return False
        try:
            price, delta = float(msg["price_dollars"]), float(msg["delta_fp"])
        except (KeyError, TypeError, ValueError):
            return False
        book = self._books.get(ticker)
        if book is None:
            book = self._books[ticker] = {"yes": {}, "no": {}}
        levels = book[side]
        qty = levels.get(price, 0.0) + delta
        if qty <= 1e-9:
            levels.pop(price, None)
        else:
            levels[price] = qty
        return self._touch(ticker)

    def _index_tick(self, msg: dict) -> bool:
        history = self._index.get(msg.get("index_id"))
        if history is None:
            return False
        try:
            data = loads(msg["data"])
            value = float(data["value"])
            ts = float(data.get("time", msg.get("received_at"))) / 1000.0
        except (KeyError, TypeError, ValueError, json.JSONDecodeError):
            return False
        history.append((ts, value))
        cutoff = time.time() - self._history_seconds
        while history and history[0][0] < cutoff:
            history.popleft()
        return True

    # -- reading (see live_engine_native.Feed for each) --

    def arm(self, seen: int) -> int:
        if self._updates == seen:
            self._armed = True
        return self._updates

    def book(self, ticker: str):
        book = self._books.get(ticker)
        return None if book is None else (sorted(book["yes"].items()), sorted(book["no"].items()))

    def best_bid(self, ticker: str, side: str):
        levels = self._books.get(ticker, {}).get(side)
        price = max((p for p, q in levels.items() if q > 0), default=None) if levels else None
        return None if price is None else (price, levels[price])

    def best_ask(self, ticker: str, side: str):
        bid = self.best_bid(ticker, _OTHER[side])
        return None if bid is None else (round(1.0 - bid[0], 4), bid[1])

    def walk(self, ticker: str, side: str, size: float):
        book = self._books.get(ticker)
        if book is None:
            return None
        remaining, cost, filled, levels = size, 0.0, 0.0, []
        for price, qty in sorted(book[_OTHER[side]].items(), reverse=True):
            if remaining <= 0:
                break
            if qty <= 0:
                continue
            ask, take = round(1.0 - price, 4), min(remaining, qty)
            cost += take * ask
            filled += take
            remaining -= take
            levels.append((ask, take))
        return filled, (cost / filled if filled > 0 else None), levels

    def age(self, ticker: str) -> float | None:
        at = self._updated_at.get(ticker)
        return None if at is None else time.monotonic() - at

    def take_changed(self) -> list[str]:
        changed, self._changed = list(self._changed), {}
        return changed

    def take_snapshot_tickers(self) -> list[str]:
        tickers, self._snapshot_tickers = self._snapshot_tickers, []
        return tickers

    def drop_books(self, tickers) -> None:
        for ticker in tickers:
            self._books.pop(ticker, None)
            self._updated_at.pop(ticker, None)
            self._changed.pop(ticker, None)

    def clear_books(self) -> None:
        self._books.clear()
        self._updated_at.clear()
        self._changed.clear()
        self._snapshot_tickers.clear()
        self._last_seq = self._seq_gap = None

    def take_seq_gap(self) -> tuple[int, int] | None:
        gap, self._seq_gap = self._seq_gap, None
        return gap

    def index_latest(self, index_id: str):
        history = self._index.get(index_id)
        return history[-1] if history else None

    def index_history(self, index_id: str) -> list[tuple[float, float]]:
        return list(self._index.get(index_id, ()))
