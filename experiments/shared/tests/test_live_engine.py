"""shared/live_engine: the native and Python backends behave the same, the feed
survives a real websocket, and signed REST does what `requests` did.
"""

import asyncio
import base64
import http.server
import json
import random
import socket
import threading
import time

import pytest
import requests
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

import live_engine
from live_engine import MarketFeed, PythonBooks, rest

native = live_engine.native
needs_native = pytest.mark.skipif(native is None, reason="native module not installed")
BACKENDS = [pytest.param("native", marks=needs_native), "python"]


def _use(monkeypatch, backend):
    if backend == "python":
        monkeypatch.setattr(live_engine, "native", None)


def _frame(kind, seq=None, **msg):
    return json.dumps({"type": kind, "sid": 2, "seq": seq, "msg": msg}).encode()


# -- books --------------------------------------------------------------------

def _random_frame(rng, seq):
    t = rng.choice("ABCD")
    roll = rng.random()
    price = lambda: rng.choice(("0.0100", "0.0730", "0.5000", "0.9990", 0.25))  # noqa: E731
    if roll < 0.05:
        levels = lambda: [[price(), rng.choice(("0.00", "3.50", "900.00"))] for _ in range(rng.randrange(6))]  # noqa: E731
        return _frame("orderbook_snapshot", seq, market_ticker=t, yes_dollars_fp=levels(), no_dollars_fp=levels())
    if roll < 0.10:
        value = rng.choice(("101.25", 99.5, None))
        return _frame("cfbenchmarks_value", index_id=rng.choice(("I", "other")),
                      data=json.dumps({"value": value, "time": int(time.time() * 1000)}))
    if roll < 0.12:
        return rng.choice((_frame("orderbook_delta", seq, market_ticker=t, side="maybe", price_dollars="0.5", delta_fp="1"),
                           _frame("orderbook_delta", seq, market_ticker=t, side="yes", delta_fp="1"),
                           _frame("subscribed", channel="orderbook_delta", sid=1), _frame("error", code=3)))
    return _frame("orderbook_delta", seq, market_ticker=t, side=rng.choice(("yes", "no")), price_dollars=price(),
                  delta_fp=rng.choice(("4.10", "-6.00", "0.33", "-0.33")))


@needs_native
def test_native_books_match_python_books():
    rng = random.Random(1)
    a, b = native.Feed(120.0, ["I"]), PythonBooks(120.0, ["I"])
    seq = 0
    for n in range(20_000):
        seq += rng.choice((1,) * 200 + (0, 2, 5))
        raw = _random_frame(rng, seq)
        assert a.apply(raw) == b.apply(raw)
        if n % 7 == 0:
            t, side, size = rng.choice("ABCDE"), rng.choice(("yes", "no")), rng.choice((1.0, 7.5, 1e6))
            assert a.book(t) == b.book(t)
            assert a.best_bid(t, side) == b.best_bid(t, side)
            assert a.best_ask(t, side) == b.best_ask(t, side)
            assert a.walk(t, side, size) == b.walk(t, side, size)
            assert a.arm(-1 % 2**64) == b.arm(-1)
            assert (a.age(t) is None) == (b.age(t) is None)
        if n % 50 == 0:
            assert a.take_changed() == b.take_changed()
            assert a.take_seq_gap() == b.take_seq_gap()
            assert a.take_snapshot_tickers() == b.take_snapshot_tickers()
            assert a.index_latest("I") == b.index_latest("I") and a.index_history("I") == b.index_history("I")
        if n % 997 == 0:
            for x in (a, b):
                x.drop_books(["A"])
        if n % 4999 == 0:
            for x in (a, b):
                x.clear_books()


@pytest.mark.parametrize("seqs, gap", [
    ((42,), None), ((5, 6, 7), None), ((5, 8), (6, 8)), ((5, 4, 5), None), ((5, None), None), ((5, 8, 9), (6, 8)),
])
@pytest.mark.parametrize("backend", BACKENDS)
def test_seq_gaps(monkeypatch, backend, seqs, gap):
    _use(monkeypatch, backend)
    feed = MarketFeed()
    for i, seq in enumerate(seqs):  # snapshots and deltas share one sequence
        feed.data.apply(_frame("orderbook_snapshot" if i % 2 else "orderbook_delta", seq, market_ticker="T", side="yes",
                               price_dollars="0.5", delta_fp="3"))
    assert feed.data.take_seq_gap() == gap
    assert feed.data.take_seq_gap() is None


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_new_subscription_restarts_the_sequence(monkeypatch, backend):
    _use(monkeypatch, backend)
    feed = MarketFeed()
    delta = dict(market_ticker="T", side="yes", price_dollars="0.5", delta_fp="3")
    feed.data.apply(_frame("orderbook_delta", 3, **delta))
    assert feed.data.apply(_frame("subscribed", channel="orderbook_delta", sid=7)) is False
    feed.data.apply(_frame("orderbook_delta", 100, **delta))
    assert feed.data.take_seq_gap() is None


# -- the feed against a real websocket ------------------------------------------

class _Server:
    """Snapshots what's subscribed, then whatever the test sends."""

    def __init__(self):
        self.commands, self.ws, self.connections, self.seq = [], None, 0, 0

    async def handle(self, ws):
        self.ws, self.seq = ws, 0
        self.connections += 1
        self.headers = ws.request.headers
        async for raw in ws:
            cmd = json.loads(raw)
            self.commands.append(cmd)
            p = cmd["params"]
            if cmd["cmd"] == "subscribe":
                await ws.send(json.dumps({"type": "subscribed", "msg": {"channel": p["channels"][0], "sid": 9}}))
            if p.get("market_tickers") and p.get("action") != "delete_markets":
                for t in p["market_tickers"]:
                    await self.book("orderbook_snapshot", market_ticker=t, yes_dollars_fp=[["0.40", "10"]], no_dollars_fp=[])

    async def book(self, kind, skip=0, **msg):
        self.seq += 1 + skip
        await self.ws.send(_frame(kind, self.seq, **msg).decode())


async def _until(check, timeout=8.0):
    end = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < end, "timed out"
        await asyncio.sleep(0.01)


@pytest.mark.parametrize("backend", BACKENDS)
def test_feed_end_to_end(monkeypatch, backend):
    import websockets
    _use(monkeypatch, backend)
    monkeypatch.setattr("live_engine.feed._BACKOFF_INITIAL", 0.05)
    delta = dict(market_ticker="A", side="no", price_dollars="0.0700", delta_fp="5")

    async def go():
        server = _Server()
        async with websockets.serve(server.handle, "127.0.0.1", 0) as srv:
            feed = MarketFeed(index_ids=["BRTI"])
            url = f"ws://127.0.0.1:{srv.sockets[0].getsockname()[1]}"
            monkeypatch.setattr(feed, "_connection_params", lambda: (url, {"KALSHI-ACCESS-KEY": "k"}))
            feed.set_desired_tickers({"A", "B"})
            task = asyncio.create_task(feed.run())
            await _until(lambda: feed.book("A") and feed.book("B"))
            assert feed.connected() and server.headers["KALSHI-ACCESS-KEY"] == "k"
            assert [c["params"]["channels"] for c in server.commands] == [["cfbenchmarks_value"], ["orderbook_delta"]]

            while await feed.wait_for_update(0.05):
                pass
            asyncio.get_running_loop().call_later(0.1, lambda: asyncio.ensure_future(server.book("orderbook_delta", **delta)))
            started = time.monotonic()
            assert await feed.wait_for_update(5.0)
            assert time.monotonic() - started < 1.0
            assert feed.book("A") == {"yes_dollars": [(0.4, 10.0)], "no_dollars": [(0.07, 5.0)]}
            assert feed.data.best_ask("A", "yes") == (0.93, 5.0)

            # A lost message: every book is re-subscribed.
            await _until(lambda: feed._orderbook_sid == 9)
            server.commands.clear()
            await server.book("orderbook_delta", skip=2, **delta)
            await _until(lambda: len(server.commands) >= 2)
            assert [c["params"]["action"] for c in server.commands[:2]] == ["delete_markets", "add_markets"]
            await _until(lambda: feed.book("A") == {"yes_dollars": [(0.4, 10.0)], "no_dollars": []})

            # A dropped connection: books are discarded, then rebuilt.
            await server.ws.close()
            await _until(lambda: not feed.connected() and feed.book("A") is None)
            await _until(lambda: feed.connected() and feed.book("A"))
            assert server.connections == 2
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            assert not feed.connected()
    asyncio.run(go())


@needs_native
def test_native_feed_keeps_books_current_while_python_is_busy(monkeypatch):
    import websockets

    async def go():
        server = _Server()
        async with websockets.serve(server.handle, "127.0.0.1", 0) as srv:
            feed = MarketFeed()
            url = f"ws://127.0.0.1:{srv.sockets[0].getsockname()[1]}"
            monkeypatch.setattr(feed, "_connection_params", lambda: (url, {}))
            feed.set_desired_tickers({"A"})
            task = asyncio.create_task(feed.run())
            await _until(lambda: feed.book("A"))
            await server.book("orderbook_delta", market_ticker="A", side="no", price_dollars="0.07", delta_fp="5")
            time.sleep(0.3)  # the event loop is blocked; the feed isn't
            assert feed.data.best_ask("A", "yes") == (0.93, 5.0)
            task.cancel()
    asyncio.run(go())


@pytest.mark.parametrize("backend", BACKENDS)
def test_feed_without_credentials_stops(monkeypatch, backend):
    _use(monkeypatch, backend)
    monkeypatch.delenv("KALSHI_API_KEY_ID", raising=False)
    monkeypatch.delenv("KALSHI_PRIVATE_KEY_PATH", raising=False)
    asyncio.run(asyncio.wait_for(MarketFeed().run(), 2))


@pytest.mark.parametrize("lasted, waits", [(0.0, [1, 2, 4, 8]), (None, [1, 2, 4, 8]), (31.0, [1, 1, 1, 1])])
def test_reconnect_wait_starts_over_after_a_good_connection(monkeypatch, lasted, waits):
    feed, slept = MarketFeed(), []
    monkeypatch.setattr(feed, "_connection_params", lambda: ("", {}))

    async def connect(url, headers):
        if lasted is not None:  # None: never connected at all
            feed._connected_at = time.monotonic() - lasted
        raise ConnectionError("dropped")

    async def sleep(seconds):
        slept.append(seconds)
        if len(slept) == 4:
            raise asyncio.CancelledError
    monkeypatch.setattr(feed, "_connect_and_listen", connect)
    monkeypatch.setattr("live_engine.feed.asyncio.sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(feed.run())
    assert slept == waits


# -- REST -----------------------------------------------------------------------

class _Kalshi(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _reply(self):
        body = self.rfile.read(int(self.headers.get("content-length") or 0))
        self.server.seen.append((self.command, self.path, dict(self.headers), body, self.client_address))
        status, reply = self.server.replies.pop(0) if self.server.replies else (200, {"ok": True})
        if status is None:
            self.close_connection = True  # accepted the request, never answered
            return
        data = json.dumps(reply).encode()
        self.send_response(status)
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
        if self.server.hang_up:
            self.close_connection = True

    do_GET = do_POST = do_DELETE = _reply

    def log_message(self, *args):
        pass


@pytest.fixture
def kalshi(monkeypatch):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Kalshi)
    server.seen, server.replies, server.hang_up, server.daemon_threads = [], [], False, True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr("live_execution.BASE_URL", f"http://127.0.0.1:{server.server_port}/trade-api/v2")
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture(scope="module")
def key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(params=["pkcs8", "pkcs1"])
def key_path(request, key, tmp_path):
    fmt = serialization.PrivateFormat.PKCS8 if request.param == "pkcs8" else serialization.PrivateFormat.TraditionalOpenSSL
    path = tmp_path / "key.pem"
    path.write_bytes(key.private_bytes(serialization.Encoding.PEM, fmt, serialization.NoEncryption()))
    return str(path)


@pytest.mark.parametrize("backend", BACKENDS)
def test_orders_are_signed_and_sent_like_before(monkeypatch, backend, kalshi, key, key_path):
    _use(monkeypatch, backend)
    client = live_engine.TradingClient("key-id", key_path)
    assert (client._signer is None) == (backend == "python")
    assert client.place_order("T", "bid", "3.00", "0.9300", "immediate_or_cancel", "ra-y-1", 1, None) == {"ok": True}
    client.get_orders(status="resting", ticker="A B&C")
    client.cancel_order("abc")

    post, get, delete = kalshi.seen
    assert json.loads(post[3]) == {
        "ticker": "T", "side": "bid", "count": "3.00", "price": "0.9300", "time_in_force": "immediate_or_cancel",
        "self_trade_prevention_type": "taker_at_cross", "client_order_id": "ra-y-1", "exchange_index": 1,
    }
    assert (get[1], delete[0]) == ("/trade-api/v2/portfolio/orders?status=resting&ticker=A+B%26C", "DELETE")
    for method, path, headers, _, _ in kalshi.seen:
        h = {k.lower(): v for k, v in headers.items()}
        assert h["kalshi-access-key"] == "key-id"
        ts = h["kalshi-access-timestamp"]
        assert abs(int(ts) / 1000 - time.time()) < 5
        key.public_key().verify(  # raises if wrong; the query string isn't signed
            base64.b64decode(h["kalshi-access-signature"]), f"{ts}{method}{path.split('?')[0]}".encode(),
            padding.PSS(padding.MGF1(hashes.SHA256()), padding.PSS.DIGEST_LENGTH), hashes.SHA256(),
        )
    assert len({s[4] for s in kalshi.seen}) == 1  # one connection for all three


@needs_native
def test_a_prepared_order_signature_is_used_once_while_fresh(kalshi, key, key_path):
    client = live_engine.TradingClient("k", key_path)

    def send(call):
        call()
        headers = {k.lower(): v for k, v in kalshi.seen[-1][2].items()}
        ts, path = headers["kalshi-access-timestamp"], kalshi.seen[-1][1]
        key.public_key().verify(
            base64.b64decode(headers["kalshi-access-signature"]), f"{ts}{kalshi.seen[-1][0]}{path}".encode(),
            padding.PSS(padding.MGF1(hashes.SHA256()), padding.PSS.DIGEST_LENGTH), hashes.SHA256(),
        )
        return time.time() - int(ts) / 1000
    order = lambda: client.place_order("T", "bid", "1.00", "0.5000")  # noqa: E731
    client.prepare_order()
    time.sleep(0.5)
    assert send(client.get_balance) < 0.3  # another path leaves it alone
    assert 0.5 <= send(order) < 1.0
    assert send(order) < 0.3
    client.prepare_order()
    time.sleep(2.7)
    assert send(order) < 0.3  # too old to send


@pytest.mark.parametrize("backend", BACKENDS)
def test_http_errors_carry_kalshis_reason(monkeypatch, backend, kalshi, key_path):
    _use(monkeypatch, backend)
    client = live_engine.TradingClient("k", key_path)
    kalshi.replies.append((429, {"error": {"code": "too_many_requests"}}))
    with pytest.raises(requests.exceptions.HTTPError, match="429 Too Many Requests for GET /portfolio/balance.*too_many") as e:
        client.get_balance()
    assert e.value.response.status_code == 429 and e.value.response.json()["error"]["code"] == "too_many_requests"
    assert client.get_balance() == {"ok": True}


@pytest.mark.parametrize("backend", BACKENDS)
def test_an_unanswered_order_raises_and_is_never_resent(monkeypatch, backend, kalshi, key_path):
    _use(monkeypatch, backend)
    client = live_engine.TradingClient("k", key_path)
    client.get_balance()
    kalshi.replies.append((None, None))
    with pytest.raises(requests.exceptions.ConnectionError):
        client.place_order("T", "bid", "1.00", "0.5000")
    time.sleep(0.2)
    assert [s[0] for s in kalshi.seen] == ["GET", "POST"]


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_connection_the_server_dropped_while_idle_is_replaced(monkeypatch, backend, kalshi, key_path):
    _use(monkeypatch, backend)
    client = live_engine.TradingClient("k", key_path)
    kalshi.hang_up = True
    for _ in range(3):
        assert client.place_order("T", "bid", "1.00", "0.5000") == {"ok": True}
        time.sleep(0.1)
    assert len(kalshi.seen) == 3


def test_public_get(kalshi):
    url = f"http://127.0.0.1:{kalshi.server_port}/markets"
    assert live_engine.get_json(url, {"ticker": "A", "cursor": None}) == {"ok": True}
    assert kalshi.seen[0][1] == "/markets?ticker=A"
    kalshi.replies.append((404, {}))
    with pytest.raises(requests.exceptions.HTTPError) as e:
        live_engine.get_json(url)
    assert e.value.response.status_code == 404


def test_public_client_code_uses_the_engine(monkeypatch):
    import fetch_historical
    assert fetch_historical._SESSION is rest._public
    with socket.socket() as s:  # a port nothing listens on
        s.bind(("127.0.0.1", 0))
        with pytest.raises(requests.exceptions.ConnectionError):
            rest._public.get(f"http://127.0.0.1:{s.getsockname()[1]}/")
