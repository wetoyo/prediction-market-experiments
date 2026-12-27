# live_engine

Market data in, orders out, for every live strategy. The hot path is Rust
(`native/`); each strategy keeps its own rules.

| Use | For |
|---|---|
| `MarketFeed` | Live books and CF Benchmarks indexes over the websocket. A Rust thread receives and applies updates, so books stay current while Python is busy. |
| `TradingClient` | Orders, balance, positions. Same methods as `live_execution.KalshiTradingClient`, on one kept-alive connection. |
| `get_json(url, params)` | Public GETs. `fetch_historical`'s functions use the same connection pool. |
| `feed.data` | Fast reads: `best_bid`, `best_ask`, `walk`, `age`, `take_changed`. |

All four strategies place orders through it already, via their `kalshi_gateway.py`. Only `resolution_alpha`
uses the feed so far.

It's a library, not a service: each strategy runs its own copy in its own process, so nothing is shared in an
order path (see `../../MULTI_RUNNER_HANDOFF.md`).

Making a strategy fast: [PERFORMANCE.md](PERFORMANCE.md).

## Using it

```python
feed = MarketFeed(index_ids=["BRTI"])       # needs KALSHI_API_KEY_ID / KALSHI_PRIVATE_KEY_PATH
client = TradingClient()
asyncio.create_task(feed.run())             # reconnects and re-subscribes by itself
feed.set_desired_tickers({"KXBTCD-..."})    # books to keep

while True:
    await feed.wait_for_update(timeout=2.0)
    for ticker in feed.data.take_changed():
        ask = feed.data.best_ask(ticker, "yes")            # (price, size) or None
        if ask and should_buy(ticker, ask):
            filled, average, levels = feed.data.walk(ticker, "yes", size)
            await asyncio.to_thread(client.place_order, ticker, "bid", f"{filled:.2f}",
                                    f"{levels[-1][0]:.4f}", "immediate_or_cancel")
```

- Order at `levels[-1][0]`, the worst price walked. Kalshi rejects an average price that isn't on a tick.
- `ConnectionError` from an order means *unknown*, not *failed*. Look it up by `client_order_id`; never resend blindly.
- A strategy with a ledger still sends orders through its own `order_manager.py`.

## Python fallback

Without the compiled module everything runs in Python with the same results. `LIVE_ENGINE_NATIVE=0` forces that,
which is also the quickest rollback. `python -c "import live_engine; print(live_engine.native)"` shows which is in use.

## Building

```
pip install maturin ziglang
python native/build.py pi windows
```

Install on the Pi: copy the aarch64 wheel over, then `.venv/bin/pip install --no-deps --force-reinstall <wheel>`.
A running strategy picks it up at its next restart.

## Tests

`pytest shared/tests/test_live_engine.py` checks native against Python, a real local websocket, and signed REST.
`resolution_alpha/tests/test_native_pass.py` checks its compiled gates against the Python ones.
