"""MarketFeed: live order books and settlement indexes over Kalshi's
authenticated websocket (docs.kalshi.com/websockets).

orderbook_delta: a full snapshot per market on subscribe, then signed quantity
changes. Every message carries a `seq` that rises by exactly 1 across the whole
subscription, so a jump means a book is silently wrong (root cause of the
2026-09-06 stale-book fill) and every market is re-subscribed.

cfbenchmarks_value: ticks of the CF Benchmarks indexes Kalshi settles on.

With the native module, a Rust thread receives, decodes and applies all of it;
this class only manages the connection and subscriptions.
"""

import asyncio
import json
import logging
import os
import socket
import time

import live_engine

from .books import BookSnapshot, PythonBooks

logger = logging.getLogger("live_engine.feed")

_BACKOFF_INITIAL = 1.0
_BACKOFF_MAX = 30.0
# A connection that lasted this long was good: the next wait starts over.
_GOOD_CONNECTION_SECONDS = 30.0
# Minimum spacing between seq-gap resyncs. A connection that keeps gapping would
# otherwise pull every snapshot again every few seconds.
_RESYNC_COOLDOWN_SECONDS = 20.0
_PING_INTERVAL = 20.0
_PING_TIMEOUT = 20.0


class MarketFeed:
    """Run `run()` as a long-lived task; read from the same event loop. Tell it
    which books to keep with set_desired_tickers().
    """

    def __init__(self, index_ids=(), history_seconds: float = 120.0):
        self._index_ids = sorted(set(index_ids))
        self._native = live_engine.native is not None
        # Books and index history. Same methods either way.
        self.data = (live_engine.native.Feed if self._native else PythonBooks)(history_seconds, self._index_ids)
        self._desired_tickers: set[str] = set()
        self._subscribed_tickers: set[str] = set()
        self._orderbook_sid: int | None = None
        self._orderbook_subscribe_sent = False
        self._resync_requested = False
        self._last_resync_at = float("-inf")
        self._connected = False
        self._next_cmd_id = 1
        self._send_text = None
        self._seen_updates = 0
        self._update_event = asyncio.Event()  # an update landed while someone waited
        self._control_event = asyncio.Event()  # the native thread has a message or disconnected
        self._waker_task: asyncio.Task | None = None
        if not self._native:
            self.data.on_signal = self._update_event.set

    # -- reading ----------------------------------------------------------

    def connected(self) -> bool:
        return self._connected

    def book(self, ticker: str) -> BookSnapshot | None:
        """The book as of now. Later updates don't change it."""
        sides = self.data.book(ticker)
        return None if sides is None else BookSnapshot(yes_dollars=sides[0], no_dollars=sides[1])

    async def wait_for_update(self, timeout: float) -> bool:
        """Waits up to `timeout` seconds for a book or index update applied
        since the last call that returned True. Updates that land while the
        caller is busy aren't lost: the next call returns at once.
        """
        self._start_waker()
        deadline = time.monotonic() + timeout
        while True:
            self._update_event.clear()
            updates = self.data.arm(self._seen_updates)
            if updates != self._seen_updates:
                self._seen_updates = updates
                return True
            try:
                await asyncio.wait_for(self._update_event.wait(), max(0.0, deadline - time.monotonic()))
            except asyncio.TimeoutError:
                return False

    def set_desired_tickers(self, tickers: set[str]) -> None:
        """The markets whose books to keep. Applied within a few seconds."""
        self._desired_tickers = set(tickers)

    # -- connection ---------------------------------------------------------

    def _connection_params(self) -> tuple[str, dict]:
        """(url, headers) for a fresh connection."""
        from live_datastream import WS_URL, _auth_headers, _load_private_key
        key = _load_private_key(os.environ["KALSHI_PRIVATE_KEY_PATH"])
        return WS_URL, _auth_headers(os.environ["KALSHI_API_KEY_ID"], key)

    async def run(self) -> None:
        backoff = _BACKOFF_INITIAL
        while True:
            try:
                url, headers = self._connection_params()
            except KeyError:
                logger.warning(
                    "KALSHI_API_KEY_ID/KALSHI_PRIVATE_KEY_PATH not set -- websocket feed disabled, "
                    "falling back to REST polling for everything"
                )
                return
            except Exception:
                logger.exception("failed to load Kalshi credentials, websocket feed disabled")
                return
            error = None
            self._connected_at = None
            try:
                await self._connect_and_listen(url, headers)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                error = exc
            finally:
                self._connected = False
                self._send_text = None
                self.data.clear_books()
                self._subscribed_tickers.clear()
                self._orderbook_sid = None
                self._resync_requested = False
            if self._connected_at is not None and time.monotonic() - self._connected_at >= _GOOD_CONNECTION_SECONDS:
                backoff = _BACKOFF_INITIAL
            logger.error("websocket feed disconnected, reconnecting in %.0fs", backoff, exc_info=error)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, _BACKOFF_MAX)

    async def _connect_and_listen(self, url: str, headers: dict) -> None:
        listen = self._listen_native if self._native else self._listen_python
        await listen(url, headers)

    async def _listen_native(self, url: str, headers: dict) -> None:
        self._start_waker()
        self.data.connect(url, list(headers.items()), _PING_INTERVAL, _PING_TIMEOUT)
        sync_task = None
        try:
            while True:
                self._control_event.clear()
                is_open, closed = self.data.status()
                if is_open and sync_task is None:
                    self._send_text = self.data.send
                    sync_task = self._on_connected()
                for raw in self.data.take_messages():
                    self._handle_control(json.loads(raw))
                if closed is not None:
                    raise ConnectionError(closed)
                await self._control_event.wait()
        finally:
            self.data.close()
            if sync_task is not None:
                sync_task.cancel()

    async def _listen_python(self, url: str, headers: dict) -> None:
        import websockets
        # compression=None: inflating every small frame costs more CPU than the
        # bandwidth is worth.
        async with websockets.connect(
            url, additional_headers=headers, compression=None, ping_interval=_PING_INTERVAL, ping_timeout=_PING_TIMEOUT
        ) as ws:
            loop = asyncio.get_running_loop()
            sends = set()

            def send(text):
                task = loop.create_task(ws.send(text))
                sends.add(task)
                task.add_done_callback(sends.discard)
            self._send_text = send
            sync_task = self._on_connected()
            try:
                async for raw in ws:
                    if not self.data.apply(raw):
                        self._handle_control(json.loads(raw))
            finally:
                sync_task.cancel()

    def _on_connected(self) -> asyncio.Task:
        self._connected = True
        self._connected_at = time.monotonic()
        logger.info("websocket connected (%s)", "native" if self._native else "python")
        self._orderbook_subscribe_sent = False
        if self._index_ids:
            self._send("subscribe", {"channels": ["cfbenchmarks_value"], "index_ids": self._index_ids})
        return asyncio.create_task(self._subscription_sync_loop())

    def _start_waker(self) -> None:
        """The native thread wakes this loop by writing to a socket, which
        needs no GIL."""
        if not self._native or (self._waker_task is not None and not self._waker_task.done()):
            return
        ours, theirs = socket.socketpair()
        ours.setblocking(False)
        theirs.setblocking(False)
        self.data.set_waker(theirs.detach())

        async def listen():
            loop = asyncio.get_running_loop()
            with ours:
                while await loop.sock_recv(ours, 4096):
                    self._update_event.set()
                    self._control_event.set()
        self._waker_task = asyncio.get_running_loop().create_task(listen())

    # -- subscriptions --------------------------------------------------------

    def _send(self, cmd: str, params: dict) -> None:
        self._send_text(json.dumps({"id": self._next_cmd_id, "cmd": cmd, "params": params}))
        self._next_cmd_id += 1

    def _update_markets(self, action: str, tickers: set[str]) -> None:
        self._send("update_subscription", {
            "sid": self._orderbook_sid, "action": action, "market_tickers": sorted(tickers),
        })

    async def _subscription_sync_loop(self) -> None:
        """Keeps the orderbook_delta subscription equal to the desired tickers.
        The first subscribe waits for one: Kalshi rejects an empty list.
        """
        while True:
            if self._orderbook_sid is None:
                if self._desired_tickers and not self._orderbook_subscribe_sent:
                    self._send("subscribe", {
                        "channels": ["orderbook_delta"], "market_tickers": sorted(self._desired_tickers),
                    })
                    self._orderbook_subscribe_sent = True
                await asyncio.sleep(2.0)
                continue
            self._subscribed_tickers.update(self.data.take_snapshot_tickers())
            self._check_seq()
            if self._resync_requested:
                self._resync_requested = False
                self._resync()
            to_add = self._desired_tickers - self._subscribed_tickers
            to_delete = self._subscribed_tickers - self._desired_tickers
            if to_add:
                self._update_markets("add_markets", to_add)
                self._subscribed_tickers |= to_add
            if to_delete:
                self._update_markets("delete_markets", to_delete)
                self._subscribed_tickers -= to_delete
                self.data.drop_books(list(to_delete))
            await asyncio.sleep(5.0)

    def _check_seq(self) -> None:
        gap = self.data.take_seq_gap()
        if gap is not None:
            logger.warning(
                "orderbook_delta seq gap: expected %d, got %d (%d message(s) lost) -- requesting resync",
                gap[0], gap[1], gap[1] - gap[0],
            )
            self._resync_requested = True

    def _resync(self) -> None:
        elapsed = time.monotonic() - self._last_resync_at
        if elapsed < _RESYNC_COOLDOWN_SECONDS:
            logger.warning(
                "orderbook resync suppressed (previous was %.0fs ago, < %.0fs cooldown) -- "
                "if seq gaps persist the reconnect path will clear it", elapsed, _RESYNC_COOLDOWN_SECONDS,
            )
        elif self._subscribed_tickers:
            logger.warning(
                "orderbook resync: re-subscribing %d ticker(s) for fresh snapshots after a seq gap",
                len(self._subscribed_tickers),
            )
            self._update_markets("delete_markets", self._subscribed_tickers)
            self._subscribed_tickers.clear()  # the caller's add_markets brings them all back
            self.data.clear_books()
            self._last_resync_at = time.monotonic()

    def _handle_control(self, message: dict) -> None:
        kind, msg = message.get("type"), message.get("msg")
        if kind == "subscribed":
            if msg.get("channel") == "orderbook_delta":
                self._orderbook_sid = msg.get("sid")
            logger.info("subscribed: channel=%s sid=%s", msg.get("channel"), msg.get("sid"))
        elif kind == "error":
            logger.warning("websocket error message: %s", msg)
