"""Offline benchmark of the live loop: no credentials, network or orders.

Shape matches the busiest real moment, an hourly close (Kalshi API and Pi
journal, 2026-12-27): 188 BTC + 300 ETH strikes plus one 15-minute market each,
all closing together, nearly every strike one-sided.

  python bench_engine.py            all sections
  python bench_engine.py pass ws    just those

  pass  one evaluation pass over every in-window market
  idle  one pass with no market in its entry window
  msg   decode + apply one order-book delta
  ws    receive + decode + apply over a real local websocket
  order CPU to sign, send and read back one order (local server, throwaway key)
  react book update -> order call, through run_forever and a local websocket
"""

import asyncio
import json
import logging
import os
import random
import statistics
import sys
import time
from datetime import datetime, timedelta, timezone

for _k in [k for k in os.environ if k.startswith(("RESOLUTION_ALPHA_", "KALSHI_"))]:
    del os.environ[_k]
# The live box's settings that change which code runs.
os.environ.update({
    "RESOLUTION_ALPHA_DRY_RUN": "true", "RESOLUTION_ALPHA_KELLY_FRACTION": "0.75",
    "RESOLUTION_ALPHA_SIM_BANKROLL_ENABLED": "false",
})

import config  # noqa: E402
import runner  # noqa: E402
import ws_feed as ws_feed_module  # noqa: E402
from discovery import ActiveMarket  # noqa: E402

WS_MESSAGES = int(os.environ.get("BENCH_WS_MESSAGES", "20000"))
SPOT = {"BTC": 88_000.0, "ETH": 3_000.0}
INDEX = {"BTC": "BRTI", "ETH": "ETHUSD_RTI"}


def make_markets(close_time, far_days=1):
    rng = random.Random(1)
    out = []

    def add(ticker, u, strike, close, minutes):
        out.append(ActiveMarket(ticker=ticker, event_ticker="E", series_ticker="S", underlying=u,
                                direction="above", strike=strike, open_time=close - timedelta(hours=1),
                                close_time=close, interval_minutes=minutes, exchange_index=1))
    for u, n, step in (("BTC", 188, 100.0), ("ETH", 300, 20.0 / 3)):
        for i in range(n):
            add(f"KX{u}D-H-T{i}", u, SPOT[u] + (i - n / 2 + 0.37) * step, close_time, 60)
        for i in range(110):  # listed further out, never in the window
            add(f"KX{u}D-F-T{i}", u, SPOT[u] + i * step, close_time + timedelta(days=far_days), 60)
        add(f"KX{u}15M-Q", u, SPOT[u] * (1 + rng.uniform(-1, 1) * 1e-4), close_time, 15)
    return sorted(out, key=lambda m: -m.interval_minutes)


def snapshot(m, seq, rng):
    """In-the-money strikes hold only YES bids, out-of-the-money only NO bids."""
    dist = (SPOT[m.underlying] - m.strike) / SPOT[m.underlying]
    near = abs(dist) < 0.0015
    def side(n, top):
        return [[f"{max(top - 0.01 * i, 0.001):.4f}", f"{rng.randint(1, 900)}.00"] for i in range(n)]
    yes = side(60, 0.60 if near else 0.99) if near or dist > 0 else []
    no = side(12 if not near else 60, 0.38 if near else 0.99) if near or dist <= 0 else []
    return {"type": "orderbook_snapshot", "sid": 2, "seq": seq,
            "msg": {"market_ticker": m.ticker, "yes_dollars_fp": yes, "no_dollars_fp": no}}


def delta(ticker, side, price, qty, seq):
    return json.dumps({"type": "orderbook_delta", "sid": 2, "seq": seq, "msg": {
        "market_ticker": ticker, "market_id": "9b0f6b43-5b68-4f9f-9f02-9a2d1b8ac1a1", "price_dollars": price,
        "delta_fp": qty, "side": side, "ts": "2026-12-27T06:59:01.123456Z"}})


def index_tick(u, value, t):
    return json.dumps({"type": "cfbenchmarks_value", "sid": 1, "msg": {
        "index_id": INDEX[u], "data": json.dumps({"value": f"{value:.2f}", "time": int(t * 1000)})}})


def deltas(markets, n, seq=0):
    rng = random.Random(3)
    near = [m for m in markets if "-F-" not in m.ticker and "TRIG" not in m.ticker
            and abs(m.strike / SPOT[m.underlying] - 1) < 0.01]
    out = []
    for i in range(n):
        m = rng.choice(near)
        side = "yes" if m.strike < SPOT[m.underlying] else "no"
        out.append(delta(m.ticker, side, f"{rng.randint(5, 60) / 100:.4f}", f"{rng.choice((-20, 35))}.00", seq + i + 1))
    return out


def fill_feed(feed, markets, now):
    rng = random.Random(2)
    for i in range(119, -1, -1):
        for u in INDEX:
            feed._handle_message(json.loads(index_tick(u, SPOT[u] * (1 + rng.gauss(0, 2e-5)), now - i)))
    for i, m in enumerate(m for m in markets if "-F-" not in m.ticker):
        feed._handle_message(snapshot(m, i + 1, rng))
    feed._connected = True


def run_loop(coro):
    if runner.uvloop is not None:
        return runner.uvloop.run(coro)
    return asyncio.run(coro)


class NoOrders:
    dry_run = True

    def prepare_order(self):
        pass

    def buy_favored_side(self, *a, **k):
        return {}


async def _passes(seconds_left, budget=4.0):
    """Drives the real run_forever; a pass is timed between two _wait_for_next_pass calls."""
    close = datetime.now(timezone.utc) + timedelta(seconds=seconds_left)
    markets = make_markets(close)
    times = []
    mark = [None]
    feeds = []

    class Feed(ws_feed_module.KalshiWebsocketFeed):
        def __init__(self):
            super().__init__()
            feeds.append(self)
            fill_feed(self, markets, time.time())

        async def run(self):
            await asyncio.sleep(3600)

    msgs = [json.loads(x) for x in deltas(markets, 4000)]
    done = asyncio.Event()
    started = time.perf_counter()

    async def next_pass(feed, event_driven, ts, *_):
        t = time.perf_counter()
        if mark[0] is not None:
            times.append(t - mark[0])
        if t - started > budget:
            done.set()
            await asyncio.sleep(3600)
        i = len(times)
        for m in msgs[(i * 5) % 3900:(i * 5) % 3900 + 5]:  # books move between passes
            feed._handle_message(m)
        if i % 5 == 0:
            for u in INDEX:
                feed._handle_message(json.loads(index_tick(u, SPOT[u] * (1 + random.gauss(0, 2e-5)), time.time())))
        await asyncio.sleep(0)
        mark[0] = time.perf_counter()

    runner._wait_for_next_pass = next_pass
    runner.KalshiWebsocketFeed = Feed
    runner.OrderManager = NoOrders
    runner.find_active_markets = lambda *_: markets
    task = asyncio.create_task(runner.run_forever())
    await done.wait()
    task.cancel()
    return times[2:]


def report(name, xs, unit=1e3, suffix="ms"):
    xs = sorted(xs)
    print(f"{name:6s} n={len(xs):6d}  median={statistics.median(xs) * unit:9.3f}{suffix}  "
          f"p95={xs[int(len(xs) * .95)] * unit:9.3f}{suffix}", flush=True)


def bench_msg():
    feed = ws_feed_module.KalshiWebsocketFeed()
    markets = make_markets(datetime.now(timezone.utc) + timedelta(seconds=60))
    fill_feed(feed, markets, time.time())
    raw = [x.encode() for x in deltas(markets, 5000)]
    out = []
    data = getattr(feed, "data", None)
    apply = data.apply if data is not None else (lambda r: feed._handle_message(ws_feed_module._loads(r)))
    for _ in range(7):
        t = time.perf_counter()
        for r in raw:
            apply(r)
        out.append((time.perf_counter() - t) / len(raw))
    report("msg", out, 1e6, "us")


# -- local websocket server, in its own process --------------------------------

def server_main(mode):
    import websockets
    port_file = sys.argv[3]
    close = datetime.fromtimestamp(float(sys.argv[4]), timezone.utc)
    markets = make_markets(close)
    by_ticker = {m.ticker: m for m in markets}

    async def handler(ws):
        rng = random.Random(2)
        seq = 0
        wanted = []

        async def read():
            async for raw in ws:
                cmd = json.loads(raw)
                if cmd["params"].get("channels") == ["orderbook_delta"]:
                    await ws.send(json.dumps({"type": "subscribed", "msg": {"channel": "orderbook_delta", "sid": 2}}))
                    wanted.extend(cmd["params"]["market_tickers"])
        reader = asyncio.create_task(read())
        now = time.time()
        for i in range(119, -1, -1):
            for u in INDEX:
                await ws.send(index_tick(u, SPOT[u] * (1 + rng.gauss(0, 2e-5)), now - i))
        while not wanted:
            await asyncio.sleep(0.05)
        for t in wanted:
            seq += 1
            await ws.send(json.dumps(snapshot(by_ticker[t], seq, rng)))
        if mode == "ws":
            await asyncio.sleep(1.5)
            for d in deltas(markets, WS_MESSAGES, seq):
                await ws.send(d)
            await ws.send(index_tick("BTC", 1.0, time.time()))
            await asyncio.sleep(30)
            return
        stream = deltas(markets, 200000)
        # Triggers: strikes far in the money gain a cheap ask, one at a time.
        trig = [m for m in markets if m.ticker in wanted and SPOT[m.underlying] / m.strike - 1 > 0.02]
        rng.shuffle(trig)
        await asyncio.sleep(7.0)
        i = 0
        t0 = time.monotonic()
        next_trig = t0 + 0.5
        next_index = t0
        rate = float(os.environ.get("BENCH_DELTAS_PER_S", "100"))
        while trig:
            now = time.monotonic()
            while i < (now - t0) * rate:
                seq += 1
                d = json.loads(stream[i])
                d["seq"] = seq
                await ws.send(json.dumps(d))
                i += 1
            if now >= next_index:
                next_index += 1.0
                for u in INDEX:
                    await ws.send(index_tick(u, SPOT[u] * (1 + rng.gauss(0, 2e-5)), time.time()))
            if now >= next_trig:
                next_trig = now + rng.uniform(0.2, 0.4)
                seq += 1
                m = trig.pop()
                # The send time travels in the level's size: contracts are irrelevant to a dry run.
                print(f"TRIG {m.ticker} {time.monotonic()!r}", flush=True)
                await ws.send(delta(m.ticker, "no", "0.0700", "500.00", seq))
            await asyncio.sleep(0.004)
        reader.cancel()

    async def main():
        async with websockets.serve(handler, "127.0.0.1", 0, compression=None) as srv:
            with open(port_file + ".tmp", "w") as f:
                f.write(str(srv.sockets[0].getsockname()[1]))
            os.replace(port_file + ".tmp", port_file)
            await asyncio.sleep(120)
    asyncio.run(main())


async def _with_server(mode, seconds_left, body):
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        port_file = os.path.join(d, "port")
        close = time.time() + seconds_left
        proc = await asyncio.create_subprocess_exec(
            sys.executable, os.path.abspath(__file__), "--server", mode, port_file, repr(close),
            stdout=asyncio.subprocess.PIPE)
        try:
            while not os.path.exists(port_file):
                await asyncio.sleep(0.05)
            with open(port_file) as f:
                ws_feed_module.WS_URL = f"ws://127.0.0.1:{f.read()}"
            ws_feed_module._auth_headers = lambda *a: {}
            return await body(proc, make_markets(datetime.fromtimestamp(close, timezone.utc)))
        finally:
            proc.terminate()
            await proc.wait()


async def _listen(feed):
    """One connection to the local server, on this engine or the one before live_engine."""
    if hasattr(feed, "data"):
        await feed._connect_and_listen(ws_feed_module.WS_URL, {})
    else:
        await feed._connect_and_listen("k", None)


async def _ws():
    async def body(proc, markets):
        feed = ws_feed_module.KalshiWebsocketFeed()
        feed.set_desired_tickers({m.ticker for m in markets if "-F-" not in m.ticker})
        task = asyncio.create_task(_listen(feed))
        last = markets[-1].ticker
        while feed.get_orderbook_fp(last) is None:
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.7)
        cpu = time.process_time()
        while (feed.latest_index_value("BTC") or (0, 0))[1] != 1.0:
            await asyncio.sleep(0.02)
        cpu = time.process_time() - cpu
        task.cancel()
        return cpu / WS_MESSAGES
    return await _with_server("ws", 600, body)


async def _react(duration):
    async def body(proc, markets):
        ordered = {}
        sent = {}

        class Orders(NoOrders):
            def buy_favored_side(self, ticker, *a, **k):
                ordered.setdefault(ticker, time.monotonic())
                return {}

        async def read():
            async for line in proc.stdout:
                if line.startswith(b"TRIG "):  # the server also logs to stdout
                    _, ticker, t = line.decode().split()
                    sent[ticker] = float(t)

        class Feed(ws_feed_module.KalshiWebsocketFeed):
            async def run(self):
                await _listen(self)
        config.MAX_CYCLE_CONTRACTS = 1e9
        # Orders fill nothing, so no market is ever full and every trigger counts.
        config.ZERO_FILL_RETRY_SECONDS = 1e9
        runner._reconcile_fill = lambda *a: (0.0, 0.0, 0.0)
        runner.KalshiWebsocketFeed = Feed
        runner.OrderManager = Orders
        runner.find_active_markets = lambda *_: markets
        rd = asyncio.create_task(read())
        task = asyncio.create_task(runner.run_forever())
        await asyncio.sleep(10)
        c0, t0 = time.process_time(), time.monotonic()
        await asyncio.sleep(duration)
        cpu = (time.process_time() - c0) / (time.monotonic() - t0)
        task.cancel()
        rd.cancel()
        return [ordered[k] - sent[k] for k in sent if k in ordered], len(sent), cpu
    return await _with_server("react", 85, body)


def order_server_main():
    import http.server

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        wbufsize = -1  # one packet per reply, or delayed ACKs add 40 ms

        def do_POST(self):
            self.rfile.read(int(self.headers["content-length"]))
            body = b'{"order_id":"x","fill_count":"3.00","average_fill_price":"0.9300","average_fee_paid":"0.0046"}'
            self.send_response(201)
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass
    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    print(server.server_port, flush=True)
    server.serve_forever()


def bench_order(n=60):
    import subprocess
    import tempfile
    from cryptography.hazmat.primitives import serialization as ser
    from cryptography.hazmat.primitives.asymmetric import rsa
    import live_execution
    from kalshi_gateway import KalshiTradingClient
    proc = subprocess.Popen([sys.executable, os.path.abspath(__file__), "--order-server"], stdout=subprocess.PIPE)
    try:
        live_execution.BASE_URL = f"http://127.0.0.1:{int(proc.stdout.readline())}/trade-api/v2"
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "key.pem")
            with open(path, "wb") as f:
                f.write(rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
                    ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption()))
            client = KalshiTradingClient("k", path)
        out = []
        for _ in range(5):
            t = time.process_time()
            for _ in range(n):
                client.place_order("KXBTCD-H-T1", "bid", "3.00", "0.9300", "immediate_or_cancel", "ra-y-1", 1)
            out.append((time.process_time() - t) / n)
        report("order", out)
    finally:
        proc.terminate()


def main():
    logging.disable(logging.CRITICAL)
    import gc
    gc.set_threshold(50_000, 500, 1000)  # as runner.py's __main__ does
    want = sys.argv[1:] or ["pass", "idle", "msg", "ws", "order", "react"]
    if "msg" in want:
        bench_msg()
    if "ws" in want:
        report("ws", [run_loop(_ws()) for _ in range(3)], 1e6, "us")
    if "order" in want:
        bench_order()
    if "react" in want:
        lat, sent, cpu = run_loop(_react(20))
        report("react", lat)
        print(f"       {len(lat)}/{sent} triggers ordered, loop CPU {cpu * 100:.0f}%")
    if "pass" in want:
        report("pass", run_loop(_passes(60)))
    if "idle" in want:
        report("idle", run_loop(_passes(1500)))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--server"]:
        server_main(sys.argv[2])
    elif sys.argv[1:2] == ["--order-server"]:
        order_server_main()
    else:
        main()
