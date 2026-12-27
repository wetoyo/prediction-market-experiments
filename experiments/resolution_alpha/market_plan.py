"""One discovery result, prepared so a pass over it is cheap.

With the native module, every market in its entry window goes through every gate
in compiled code (live_engine/native/src/ra.rs), and only the ones that need more
than a skip count come back to runner.evaluate_and_maybe_trade.
"""

import logging
import time

import config
from discovery import ActiveMarket
from kalshi_gateway import live_engine_native


class MarketPlan:
    def __init__(self, markets: list[ActiveMarket]):
        self.markets = markets  # longest interval first
        self.underlyings = {m.underlying for m in markets}
        self._closes = {(m.underlying, m.close_time.timestamp()) for m in markets}
        self._near_key: list | None = None
        self._near: set[str] = set()
        self._sources: dict[str, object] = {}
        self._native = None
        if live_engine_native is not None:
            self._native = live_engine_native.ResolutionAlphaPass([
                (m.ticker, m.underlying, m.direction == "above", m.strike, m.close_time.timestamp(), m.exchange_index)
                for m in markets
            ])

    def _closing_within(self, now_ts: float, seconds: float) -> list[tuple[str, float]]:
        return [key for key in self._closes if 0 < key[1] - now_ts <= seconds]

    def any_in_entry_window(self, now_ts: float) -> bool:
        return bool(self._closing_within(now_ts, config.ENTRY_WINDOW_SECONDS))

    def near_close_tickers(self, now_ts: float) -> set[str]:
        """Tickers that may trade and close within
        ORDERBOOK_SUBSCRIBE_LOOKAHEAD_SECONDS. The same set object until it changes.
        """
        key = [
            k for k in self._closing_within(now_ts, config.ORDERBOOK_SUBSCRIBE_LOOKAHEAD_SECONDS)
            if config.TRADE_UNSAFE_MARKETS or k[0] in config.TRUSTED_SETTLEMENT_UNDERLYINGS
        ]
        if key != self._near_key:
            wanted = set(key)
            self._near = {m.ticker for m in self.markets if (m.underlying, m.close_time.timestamp()) in wanted}
            self._near_key = key
        return self._near

    def native_pass_enabled(self, logger: logging.Logger) -> bool:
        """False when every market needs the Python evaluation: it writes a
        sample row or debug line per market, or the stale-book check is on.
        """
        return self._native is not None and not (
            config.SAMPLING_ENABLED
            or logger.isEnabledFor(logging.DEBUG)
            or config.MAX_ORDERBOOK_AGE_SECONDS != float("inf")
        )

    def native_pass(self, now_ts: float, spot_and_vol, ws_feed, dry_run: bool, cycle_state: dict, stats: dict,
                    open_positions: dict) -> list[ActiveMarket]:
        """Runs every gate on every market in the window, adds the skips to
        `stats` and returns the markets evaluate_and_maybe_trade must handle.
        """
        for underlying in {k[0] for k in self._closing_within(now_ts, config.ENTRY_WINDOW_SECONDS)}:
            index_id = ws_feed.index_id_for(underlying) if ws_feed.connected() else None
            if index_id is not None and ws_feed.data.index_latest(index_id) is not None:
                self._native.use_index(ws_feed.data, underlying, index_id)
                self._sources.pop(underlying, None)
                continue
            source = spot_and_vol(underlying)
            if underlying not in self._sources or self._sources[underlying] is not source:
                self._native.set_source(underlying, source)
                self._sources[underlying] = source
        caps = cycle_state.get("kelly_group_caps", {})
        committed = cycle_state.get("kelly_group_committed_dollars", {})
        fills = cycle_state.get("market_fills", {})
        blacklist = cycle_state.get("market_blacklist", ())
        retry_at = cycle_state.get("zero_fill_retry_at", {})
        now_mono = time.monotonic()
        touched = {
            t: (open_positions[t]["side"] == "yes" if t in open_positions else None, fills.get(t, 0.0),
                t in blacklist, now_mono < retry_at.get(t, 0.0))
            for t in {*open_positions, *fills, *blacklist, *retry_at}
        }
        full, skips = self._native.run(
            ws_feed.data, config, now_ts, set(config.TRUSTED_SETTLEMENT_UNDERLYINGS),
            touched, cycle_state.get("contracts_committed", 0.0), cycle_state.get("bankroll_dollars"),
            None if dry_run else (cycle_state.get("shard_balances") or None),
            [((u, close.timestamp()), (caps.get((u, close)), committed.get((u, close), 0.0)))
             for u, close in {*caps, *committed}],
        )
        for key, count in zip(live_engine_native.SKIP_KEYS, skips):
            stats[key] += count
            stats["in_window"] += count
        return [self.markets[i] for i in full]
