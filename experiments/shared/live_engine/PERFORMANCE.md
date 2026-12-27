# Making a strategy fast

The Pi 3 runs Python roughly 10x slower than the dev PC, on one event loop per strategy. Anything slow on that
loop delays every decision behind it. The engine makes data and orders fast; this is how to keep your part fast.

## Where the time goes

Measured on the Pi, 27 Dec 2026, with `resolution_alpha`'s benchmark (about 490 markets on one close):

| Step | Before | Now |
|---|---|---|
| Check every market once | 84 ms | 0.5 ms |
| Apply one book update | 26 us, on the event loop | 7 us, on its own thread |
| Sign and send one order (CPU) | 15 ms | 10 ms; about 1.4 ms when signed ahead (calculated) |
| Book update to order call, 100 ms between passes | 79 ms | 49-58 ms |
| Book update to order call, 10 ms between passes (default) | 67 ms | 7-9 ms |

- With the engine this fast, the gap a strategy leaves between passes is most of its delay.
- Network time to Kalshi comes on top.

## Rules

1. **Never block the loop.** REST, disk and sleeps go in `asyncio.to_thread`. One blocking 100 ms call is 100 ms
   added to whatever trade is waiting.
2. **React, don't poll.** Wait on `feed.wait_for_update()`, not `sleep()`. A 2 s poll averages 1 s late.
3. **Look only at what moved.** `take_changed()` lists the books that changed. Re-check everything only when a
   shared input moved (index tick, clock-based window).
4. **Ask for the number you need.** `best_ask()` and `walk()` answer in the core. `feed.book()` copies every level
   into Python; don't call it for each market.
5. **Compute shared inputs once.** Volatility, settlement estimate and time left are the same for every strike on
   one close. Work them out per group, not per market.
6. **Cheapest check first,** when the order of the checks doesn't change the decision.
7. **Prepare before the moment.** Load, discover, subscribe and warm up before the entry window opens.
8. **Keep the order connection warm.** After about 55 s idle the next order pays for a new TLS handshake. A balance
   refresh every 15-45 s covers it.
9. **Sign ahead.** `client.prepare_order()` from a worker thread about once a second while a trade may come. The next
   order uses that signature if it's under 2.5 s old.
10. **After the decision, order first.** Logging, ledger writes and stats come after the request is sent.
11. **Do heavy background work outside the window.** Parsing a big response holds the GIL and stalls the loop, even
    from another thread.

## When to compile your gates

Only if the profile says so. Rules of thumb for the Pi:

- Fewer than ~20 markets per pass: stay in Python with `best_ask()` / `walk()`.
- Hundreds of markets on every update: port the gates to Rust.

`resolution_alpha` is the worked example: `native/src/ra.rs` with `resolution_alpha/market_plan.py`.

- The compiled pass runs every gate on every market and returns only the ones that aren't a plain skip.
- Python re-evaluates those and is the only thing that can place an order. A wrong port can miss a trade but can't
  make one Python wouldn't.
- A randomised test runs both and requires the same orders, skip counts and state. Write that test first.
- To match Python bit for bit use `num.rs`: `sum()` is compensated since 3.12, `round(x, 4)` is decimal-correct, and
  `erf`/`log` come from the C library.

## Measure it

```
cd resolution_alpha
python bench_engine.py              # everything
python bench_engine.py pass react   # one pass; book update -> order
LIVE_ENGINE_NATIVE=0 python bench_engine.py
```

Copy its shape for your own strategy: real market counts, realistic books, and time from *update sent* to *order
call*. Compare before and after on the same machine. PC times aren't Pi times; use `D:\Files\Code\Pi_Sim` or the Pi.
