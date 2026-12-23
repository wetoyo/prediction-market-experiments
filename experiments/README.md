# experiments

Live/paper Kalshi trading strategies. Each subdirectory is a standalone
experiment (own `config.py`, `strategy.py`/`runner.py`, `README.md`):

- `resolution_alpha/` -- crypto interval-market resolution-window strategy.
- `btc_implied_prob/` -- BTC/ETH interval markets priced off Deribit implied vol.
- `golf_field_alpha/` -- golf tournament outright-winner field de-vig.
- `weather_lock/` -- daily high/low temperature markets already decided by NWS station reports.

Shelved trades (backtested, not worth running) live in `binned/`, each with
its findings. See `binned/README.md`.

Research results that aren't live and aren't binned either (each README says what would
make it tradeable):

- `fed_cross_venue/` -- Kalshi vs Polymarket Fed-decision odds: Polymarket leads; paper-watch candidate.
- `tnote_stale_quote/` -- Kalshi 10-year yield brackets lagged the live yield; the series was delisted
  in July 2026, retest on its hourly successor.

`shared/kalshi_lifetime.py` fetches every hourly candle of settled markets for these.

`shared/kalshi_history.py` holds pure helpers for backtesting settled Kalshi
markets (taker fee, crossing-the-spread P&L, no-look-ahead quote snapshot,
event-clustered bootstrap, a cached candle fetch through the `kalshi` vendor
in wetoyo/vendors). The economics backtests in `binned/` use it.

The folder was called `expirments/` until 2026-10-23. To move a Pi checkout
across, see `resolution_alpha/live/systemd/README.md`.

All three authenticate against the **same Kalshi account**
(`KALSHI_API_KEY_ID` / `KALSHI_PRIVATE_KEY_PATH`). They share it through a
per-runner ledger: each runner's `OrderManager` keeps its own slice of the
balance (cash, positions, fills, settlements), tags its orders
(`client_order_id` = `<tag>-<y|n>-<hex>`: `ra`, `bip`, `gfa`), and an
account-level reconciler checks the slices sum to the real balance.

- `shared/sim_bankroll.py` -- the ledger itself (pure, no network), used by all three.
- `shared/kalshi_settled.py` -- settled-market quote harness (no network writes, no key) for the
  2026-12-12 calibration studies in `binned/`.
- `shared/kalshi_minute.py` -- one-minute quotes for hourly and 15-minute Kalshi series (no key, no orders)
  for the 2026-12-15 studies in `binned/`.
- `shared/mention_markets.py` -- outcome-safe entry times and word matching for Kalshi
  mention markets ("what will X say?"), used by `binned/mention_longshot` and `binned/mention_persistence`.
- `shared/tagged_ledger.py` -- its wiring for runners whose GTC orders can
  rest and fill later (btc_implied_prob, golf_field_alpha). resolution_alpha
  (IOC only) books fills from the POST response in its own `order_manager.py`.
- `resolution_alpha/account_reconciler.py` -- the account-level check, `--ledger` per runner.

Every runner still defaults to sizing off the **whole** balance with the
ledger in shadow, so don't run more than one live at once until each is set
up for a shared account. How: `resolution_alpha/live/SIM_BANKROLL_PLAN.md`,
"Running the other two experiments beside resolution_alpha"; current status and next steps:
`MULTI_RUNNER_HANDOFF.md`. Tests:
`python -m pytest shared/tests resolution_alpha/tests`, plus
`python test_ledger_wiring.py` in each of the other two.
