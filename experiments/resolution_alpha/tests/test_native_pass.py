"""The native pass (market_plan.py, live_engine/native/src/ra.rs) must make the
same decisions as runner.evaluate_and_maybe_trade: same orders, same skip counts,
same state. Random markets, books, settings and account state, run both ways.
"""

import asyncio
import copy
import json
import random
from datetime import datetime, timedelta, timezone

import pytest

import config
import kalshi_gateway
import probability
import runner
from discovery import ActiveMarket
from market_plan import MarketPlan
from ws_feed import KalshiWebsocketFeed

pytestmark = pytest.mark.skipif(kalshi_gateway.live_engine_native is None, reason="native module not installed")

NOW = datetime.now(timezone.utc)  # the feed trims index history by the real clock
SPOT = {"BTC": 88_000.0, "ETH": 3_000.0, "SOL": 150.0}


class _FrozenDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW


def _freeze(monkeypatch):
    monkeypatch.setattr(runner, "datetime", _FrozenDatetime)


class _Orders:
    dry_run = False

    def __init__(self, fill):
        self.fill = fill
        self.calls = []

    def buy_favored_side(self, *args):
        self.calls.append(args)
        if self.fill == "error":
            raise RuntimeError("rejected")
        return {"fill_count": args[2] if self.fill == "full" else 0}


def _markets(rng):
    out = []
    for u in SPOT:
        for close_in, minutes in ((rng.choice((5, 40, 60, 89)), 60), (rng.choice((-3, 0, 20, 88)), 15), (400, 60)):
            for i in range(rng.choice((1, 12, 40))):
                strike = SPOT[u] * (1 + rng.choice((1e-4, 1e-3, 3e-2)) * rng.uniform(-1, 1))
                close = NOW + timedelta(seconds=close_in)
                out.append(ActiveMarket(
                    ticker=f"{u}-{minutes}-{close_in}-{i}", event_ticker="E", series_ticker="S", underlying=u,
                    direction=rng.choice(("above", "above", "below")), strike=strike,
                    open_time=close - timedelta(hours=1), close_time=close, interval_minutes=minutes,
                    exchange_index=rng.choice((None, 0, 1)),
                ))
    return sorted(out, key=lambda m: -m.interval_minutes)


def _tick(feed, index, ts, value):
    feed._handle_message({"type": "cfbenchmarks_value", "msg": {
        "index_id": index, "data": json.dumps({"value": repr(value), "time": ts * 1000})}})


def _book(feed, kind, **msg):
    feed._handle_message({"type": f"orderbook_{kind}", "msg": msg})


def _feed(rng, markets):
    feed = KalshiWebsocketFeed()
    feed._connected = True
    for u, index in (("BTC", "BRTI"), ("ETH", "ETHUSD_RTI")):
        if rng.random() < 0.9:
            n = rng.choice((2, 90, 90, 90))
            for i in range(n):
                _tick(feed, index, NOW.timestamp() - (n - i), SPOT[u] * (1 + rng.gauss(0, 2e-5)))
    for m in markets:
        if rng.random() < 0.05:
            continue  # no book yet
        def side():
            if rng.random() < 0.6:
                return []
            top = rng.choice((0.02, 0.05, 0.09, 0.2, 0.93))
            return [[f"{max(top - 0.01 * k, 0.001):.4f}", rng.choice(("0.50", "4.00", "300.00"))] for k in range(4)]
        _book(feed, "snapshot", market_ticker=m.ticker, yes_dollars_fp=side(), no_dollars_fp=side())
        if rng.random() < 0.3:  # a delta that may fill or empty a side
            s = rng.choice(("yes", "no"))
            _book(feed, "delta", market_ticker=m.ticker, side=s, price_dollars="0.0700",
                  delta_fp=rng.choice(("50", "-9999")))
    return feed


def _run(monkeypatch, native, markets, feed, spot, state, positions, fill):
    monkeypatch.setattr(MarketPlan, "native_pass_enabled", lambda self, logger: native)
    runner._spot_vol_cache.clear()
    orders, stats = _Orders(fill), runner._new_stats()
    state, positions = copy.deepcopy(state), copy.deepcopy(positions)
    asyncio.run(runner._evaluation_pass(MarketPlan(markets), spot, feed, orders, state, stats, positions))
    return orders.calls, stats, state, positions


@pytest.mark.parametrize("seed", range(200))
def test_native_pass_decides_what_python_decides(monkeypatch, caplog, seed):
    rng = random.Random(seed)
    _freeze(monkeypatch)
    monkeypatch.setattr(kalshi_gateway, "fetch_orderbook", lambda t: {"yes_dollars": [], "no_dollars": [["0.05", "9"]]})
    monkeypatch.setattr(config, "TRADE_UNSAFE_MARKETS", rng.random() < 0.3)
    monkeypatch.setattr(config, "MIN_STRIKE_DISTANCE_FRAC", rng.choice((0.0, 0.0, 5e-4)))
    monkeypatch.setattr(config, "MAX_SIZE_MODE", rng.random() < 0.2)
    monkeypatch.setattr(config, "KELLY_USE_MARKET_PROB", rng.random() < 0.3)
    monkeypatch.setattr(config, "KELLY_FRACTION", rng.choice((0.5, 0.01)))
    monkeypatch.setattr(config, "MIN_EDGE_DOLLARS", rng.choice((0.02, 0.02, 0.06)))
    monkeypatch.setattr(config, "MIN_FAVORED_PROBABILITY", rng.choice((0.97, 0.6)))
    monkeypatch.setattr(config, "MAX_TRUSTED_EDGE_PROB", rng.choice((0.08, 0.2)))
    monkeypatch.setattr(config, "MAX_CYCLE_CONTRACTS", rng.choice((100, 1e9)))
    # Limits placed right beside the values the cases use.
    monkeypatch.setattr(config, "MIN_MARKET_IMPLIED_PROBABILITY", rng.choice((config.MIN_MARKET_IMPLIED_PROBABILITY, 0.94, 0.96)))
    monkeypatch.setattr(config, "MIN_ENTRY_SECONDS_LEFT", rng.choice((config.MIN_ENTRY_SECONDS_LEFT, 5.5, 20.5)))
    monkeypatch.setattr(config, "MAX_CONTRACTS_PER_MARKET", rng.choice((config.MAX_CONTRACTS_PER_MARKET, 5.5, 8)))
    floor = rng.choice((config.TAIL_SIGMA_DIFFUSION_FLOOR_FRAC, 3.0))
    for module in (config, probability):  # probability.py copies it at import
        monkeypatch.setattr(module, "TAIL_SIGMA_DIFFUSION_FLOOR_FRAC", floor)
    markets = _markets(rng)
    feed = _feed(rng, markets)
    spot = runner.SpotFeed()
    if rng.random() < 0.5:
        from collections import deque
        spot._history["SOL"] = deque(
            (NOW.timestamp() - 60 + i, SPOT["SOL"] * (1 + rng.gauss(0, 1e-4))) for i in range(60))
    tickers = [m.ticker for m in markets]
    state = {
        "bankroll_dollars": rng.choice((None, 20.0, 5000.0)),
        "contracts_committed": rng.choice((0.0, 0.0, 100.0)),
        "shard_balances": rng.choice((None, {0: 50.0, 1: 50.0}, {0: 50.0, 1: 0.0}, {0: 50.0})),
        "market_fills": {t: 5.0 for t in rng.sample(tickers, len(tickers) // 4)},
        "market_blacklist": set(rng.sample(tickers, 3)),
        "zero_fill_retry_at": {t: rng.choice((0.0, float("inf"))) for t in rng.sample(tickers, 3)},
    }
    if rng.random() < 0.4:
        keys = [runner._kelly_group_key(m) for m in rng.sample(markets, 3)]
        state["kelly_group_caps"] = {k: rng.choice((0.0, 30.0)) for k in keys}
        state["kelly_group_committed_dollars"] = {k: rng.choice((0.0, 29.5)) for k in keys[:2]}
    positions = {
        m.ticker: {"market": m, "side": rng.choice(("yes", "no")), "contracts": 5.0, "entry_z": 3.0,
                   "entry_spot": SPOT[m.underlying], "exit_attempted": False}
        for m in rng.sample(markets, 3)
    }
    args = (markets, feed, spot, state, positions, rng.choice(("full", "zero", "error")))
    caplog.set_level("INFO")
    full = _run(monkeypatch, False, *args)
    said = [r.getMessage() for r in caplog.records]
    caplog.clear()
    fast = _run(monkeypatch, True, *args)
    assert [r.getMessage() for r in caplog.records] == said
    # Retry deadlines are wall-clock; only which tickers have one matters.
    for result in (full, fast):
        result[2]["zero_fill_retry_at"] = set(result[2]["zero_fill_retry_at"])
        result[2].pop("rest_book_next", None)
        result[2]["divergence_logged"] = set(result[2].get("divergence_logged", ()))
        for key in ("market_blacklist", "market_fills", "kelly_group_caps", "kelly_group_committed_dollars"):
            result[2].setdefault(key, {})
    if full[0]:
        # A fill mid-pass changes the budget and bankroll that later markets are
        # skipped for; the native pass judged those skips at the pass's start.
        full, fast = [(calls, sum(v for k, v in stats.items() if k.startswith("skip_")), stats["traded"], *rest)
                      for calls, stats, *rest in (full, fast)]
    for key, count in (fast[1].items() if isinstance(fast[1], dict) else ()):
        _SEEN[key] = _SEEN.get(key, 0) + count
    _SEEN["orders"] = _SEEN.get("orders", 0) + len(full[0])
    assert fast == full


_SEEN: dict = {}
# traded is counted on the order path; sizing already rules the last two out bar
# rounding; the REST book fetch is stubbed to succeed.
_UNREACHED = {"traded", "skip_orderbook_failed", "skip_no_fillable_depth", "skip_low_edge"}


def test_the_random_cases_reached_every_gate():
    if len(_SEEN) < 5:
        pytest.skip("needs the whole file to run")
    never = {k for k, v in _SEEN.items() if v == 0}
    assert _SEEN["orders"] > 50 and never <= _UNREACHED, never


def test_near_close_tickers_follow_the_clock():
    rng = random.Random(0)
    plan = MarketPlan(_markets(rng))
    for offset in (0, 30, 100, 350, 500):
        now = NOW.timestamp() + offset
        want = {m.ticker for m in plan.markets
                if 0 < m.close_time.timestamp() - now <= config.ORDERBOOK_SUBSCRIBE_LOOKAHEAD_SECONDS
                and m.underlying in config.TRUSTED_SETTLEMENT_UNDERLYINGS}
        assert plan.near_close_tickers(now) == want
        assert plan.near_close_tickers(now) is plan.near_close_tickers(now)


def test_one_plan_stays_right_as_books_and_index_move_between_passes(monkeypatch):
    """The plan caches between passes; the test above only ever runs one."""
    _freeze(monkeypatch)
    monkeypatch.setattr(config, "TRADE_UNSAFE_MARKETS", False)
    rng = random.Random(11)
    markets = _markets(rng)
    feed = _feed(rng, markets)
    while any(len(feed.index_history(u)) < 60 for u in ("BTC", "ETH")):
        feed = _feed(rng, markets)
    plan, spot, orders = MarketPlan(markets), runner.SpotFeed(), 0
    for n in range(300):
        m = rng.choice(markets)
        _book(feed, "delta", market_ticker=m.ticker, side=rng.choice(("yes", "no")),
              price_dollars=rng.choice(("0.0400", "0.0700")), delta_fp=rng.choice(("50", "-9999", "-9999")))
        if n % 10 == 0:
            u, index = rng.choice((("BTC", "BRTI"), ("ETH", "ETHUSD_RTI")))
            _tick(feed, index, NOW.timestamp() + n / 1000, SPOT[u] * (1 + rng.gauss(0, 1e-3)))
        results = []
        for on in (False, True):
            monkeypatch.setattr(MarketPlan, "native_pass_enabled", lambda self, logger, on=on: on)
            om, stats = _Orders("full"), runner._new_stats()
            state = {"bankroll_dollars": 5000.0}
            monkeypatch.setattr(config, "MAX_CYCLE_CONTRACTS", 1e9)
            asyncio.run(runner._evaluation_pass(plan, spot, feed, om, state, stats, {}))
            results.append((om.calls, stats))
        assert results[0] == results[1], n
        orders += len(results[0][0])
    assert orders
