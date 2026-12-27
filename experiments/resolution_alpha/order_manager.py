"""Places (or, by default, simulates) orders on the favored side of a
market. Defaults to dry-run: real order placement requires both
RESOLUTION_ALPHA_DRY_RUN=false *and* valid Kalshi trading credentials
(KALSHI_API_KEY_ID / KALSHI_PRIVATE_KEY_PATH) -- see live/README.md.

Endpoint verified against Kalshi's current V2 API docs on 2026-08-05
(docs.kalshi.com/api-reference/orders/*): KalshiTradingClient.place_order's
`/portfolio/events/orders` (POST/DELETE) and get_orders' `/portfolio/orders`
(GET) are both correct -- an earlier note here claiming a path mismatch was
wrong and has been removed.

The *host* was a real bug, found live 2026-08-27: `/portfolio/events/orders`
is only served from `external-api.kalshi.com`, and the read-only portfolio
endpoints' host (`api.elections.kalshi.com`) 404s on it. Fixed in
live_execution.py's BASE_URL -- see that module and docs/reference/
kalshi-client.md.

What *was* a real bug, also caught while verifying against the docs before
this endpoint check turned into a live test order: Kalshi's order `side`
field is always `"bid"` (buy YES) or `"ask"` (sell YES, i.e. economically
buy NO at `1 - price`) -- "For event markets, this refers to the YES leg
only." This module's `side` param is the model's favored side, `"yes"` or
`"no"`; that was previously being passed straight through as the API's
`side` field, which would have either been rejected outright (invalid enum)
or, worse, silently misinterpreted. `_to_api_order` below does the
translation.

Second real bug, found live 2026-08-06 once Kelly sizing started producing
multi-contract trades that routinely spanned more than one order-book price
level: Kalshi rejects any price that isn't tick-aligned with
`400 {"error":{"code":"invalid_price", ...}}`. `limit_price` here MUST be the
boundary (worst-acceptable) price of a walked fill -- i.e.
`fill.levels_used[-1][0]` from orderbook.walk_book -- not `fill.avg_price`.
avg_price is a blended average across however many levels got walked, which
lands off-tick as soon as a fill spans multiple levels; the boundary price is
always one of the book's own already-tick-aligned quoted levels, and Kalshi's
own matching engine walks the book itself from there, filling each contract
at its own (better-or-equal) price -- exactly the maker+taker split already
observed on this account's real multi-level fills.

The tick size is NOT always a whole cent. When first checked (2026-08-06) the
crypto interval series were `price_level_structure: "linear_cent"`
(`step: "0.0100"`); by late Aug 2026 KXBTC15M/KXETH15M report
`tapered_deci_cent` -- 0.001 steps in [0, 0.10] and [0.90, 1.00], 0.01 in
between -- and this strategy only ever trades the favored side at >= 0.90, so
it lives entirely in a deci-cent band. `_to_api_order` therefore rounds only
to 4 decimals (float-noise hygiene), never to the cent: `limit_price` is a
real book level and is already correctly tick-aligned for whatever structure
the market uses. Rounding it to the cent (the old behaviour) submitted a
marketable limit below the boundary it was meant to clear -> under-fill with
an unfillable remainder, or, above ~0.995, rounded to 1.0000/0.0000 ->
`invalid_price` -> the ticker blacklisted for the rest of the cycle.
"""

import json
import logging
import os
import sys
import time
import uuid
from pathlib import Path

import config
from config import DRY_RUN
from kalshi_gateway import KalshiTradingClient

# sim_bankroll.py is shared by all three experiments (../shared/).
_SHARED_DIR = str(Path(__file__).resolve().parents[1] / "shared")
if _SHARED_DIR not in sys.path:
    sys.path.append(_SHARED_DIR)
import allocation_guard  # noqa: E402
from profit_skim import ProfitSkimmer  # noqa: E402
from sim_bankroll import CheckResult, SimulatedBankroll  # noqa: E402

logger = logging.getLogger("resolution_alpha.order_manager")


def _to_api_order(side: str, limit_price: float) -> tuple[str, float]:
    """Translates a favored-side ("yes"/"no") + its quoted price into
    Kalshi's API terms: (api_side "bid"/"ask", price always in YES-dollar
    terms). Buying NO at price P == selling YES at (1 - P).

    Rounds to 4 decimals (0.0001) purely as a float-noise net -- NOT to the
    whole cent. `limit_price` is already a real order-book level
    (`fill.levels_used[-1][0]`, a boundary price the book itself quoted), so
    it is already tick-aligned for whatever `price_level_structure` the
    market uses. The crypto interval series this strategy trades migrated
    from `linear_cent` (0.01 tick) to `tapered_deci_cent` (0.001 tick in
    [0, 0.10] and [0.90, 1.00]) -- and this strategy only ever trades the
    favored side at >= 0.90 (config.MIN_MARKET_IMPLIED_PROBABILITY), i.e.
    squarely inside a deci-cent band. The old `round(_, 2)` here silently
    un-aligned every one of those prices (0.973 -> 0.97): a marketable limit
    submitted below the boundary it was meant to clear -> partial/under-fill
    with a GTC remainder resting unfillable, or, for the favored side above
    ~0.995, `round` -> 1.0000 (yes) / 0.0000 (no) -> Kalshi `invalid_price`
    -> the ticker gets blacklisted for the rest of the cycle (runner.py).
    Subtraction preserves tick alignment (1 - 0.973 = 0.027 is still
    deci-cent-aligned), so `round(_, 4)` is safe for both structures.
    """
    if side == "yes":
        price = round(limit_price, 4)
    elif side == "no":
        price = round(1.0 - limit_price, 4)
    else:
        raise ValueError(f"unknown side {side!r}, expected 'yes' or 'no'")
    if not (0.0 < price < 1.0):
        raise ValueError(
            f"{side} limit_price {limit_price!r} -> api price {price!r}, outside (0, 1); not a tradeable level"
        )
    return ("bid" if side == "yes" else "ask"), price


def _log_despite_lightweight_mode(level: int, msg: str, *args) -> None:
    """Same as runner._log_despite_lightweight_mode (not imported: runner
    imports this module) -- simulated-bankroll divergences must stay visible
    under LIGHTWEIGHT_MODE's process-wide logging.disable."""
    if not config.LIGHTWEIGHT_MODE:
        logger.log(level, msg, *args)
        return
    logging.disable(logging.NOTSET)
    try:
        logger.log(level, msg, *args)
    finally:
        logging.disable(logging.CRITICAL)


class OrderManager:
    # Class-level fallbacks so an instance built via OrderManager.__new__
    # (tests/test_order_manager.py's TestPlaceOrderWiring) has no ledger.
    _sim: SimulatedBankroll | None = None
    _skimmer: ProfitSkimmer | None = None
    _guard: "allocation_guard.AllocationGuard | None" = None
    _guard_refusal: str | None = None
    _guard_logged_at = 0.0
    _size_from_sim = False
    _shared_account = False
    order_tag = config.ORDER_TAG
    _balance_snapshot: tuple[float, int] | None = None
    _checks_since_status_log = 0
    _refusal_logged_at = 0.0
    _collision_logged_at = 0.0
    # The last get_shard_balances response, handed once to the get_balance_dollars
    # call that follows it. At every 15-minute cycle boundary runner.py made
    # those two calls back to back as two GET /portfolio/balance requests, and
    # the second got a 429 at every boundary (2026-11-07/08: 96 a day), halting
    # sizing until the next refresh ~15s later.
    _shard_balance_response: dict | None = None
    BALANCE_429_RETRY_SECONDS = 1.0

    def _balance(self) -> dict:
        """GET /portfolio/balance, retrying a 429 once."""
        try:
            response = self._client.get_balance()
        except Exception as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if status != 429:
                raise
            time.sleep(self.BALANCE_429_RETRY_SECONDS)
            response = self._client.get_balance()
        return response

    def __init__(
        self,
        dry_run: bool = DRY_RUN,
        allocation_dollars: float | None = config.SIM_BANKROLL_ALLOCATION_DOLLARS,
        allocation_fraction: float = config.SIM_BANKROLL_ALLOCATION_FRACTION,
        size_from_sim: bool = config.SIZE_FROM_SIM_BANKROLL,
        shared_account: bool = config.SIM_BANKROLL_SHARED_ACCOUNT,
        order_tag: str = config.ORDER_TAG,
    ):
        """`allocation_dollars` (when > 0) or else `allocation_fraction` of the
        real balance is this manager's slice of the account, tracked by its
        own simulated bankroll (sim_bankroll.py). With `size_from_sim` off
        (the default) that ledger is shadow only: get_balance_dollars returns
        the real account balance. With it on, get_balance_dollars returns the
        ledger's cash, capped at the real balance -- see sync_sim_bankroll.

        `order_tag` prefixes every order's client_order_id; `shared_account`
        switches to the several-runners-per-account mode (config.py,
        SIM_BANKROLL_SHARED_ACCOUNT)."""
        if not order_tag or "-" in order_tag:
            raise ValueError(f"ORDER_TAG {order_tag!r} must be non-empty with no '-' (it's split off at the first '-')")
        if shared_account and not (allocation_dollars and allocation_dollars > 0):
            # A fraction of the real balance at startup would include the
            # other runners' cash.
            raise ValueError("SIM_BANKROLL_SHARED_ACCOUNT needs a fixed SIM_BANKROLL_ALLOCATION_DOLLARS > 0")
        self.dry_run = dry_run
        self.order_tag = order_tag
        self._client = None
        if not dry_run:
            self._client = KalshiTradingClient()
            if config.SIM_BANKROLL_ENABLED:
                self._sim = SimulatedBankroll(
                    allocation_dollars, allocation_fraction, config.SIM_BANKROLL_TOLERANCE_DOLLARS,
                )
                self._size_from_sim = size_from_sim
                self._shared_account = shared_account
                if allocation_guard.enabled():
                    self._guard = allocation_guard.AllocationGuard(
                        order_tag, config.SIM_BANKROLL_STATUS_PATH, allocation_dollars, allocation_fraction,
                        shared_account, tolerance_dollars=config.SIM_BANKROLL_TOLERANCE_DOLLARS,
                    )
                    try:
                        warning = self._guard.register()
                        if warning:
                            _log_despite_lightweight_mode(logging.ERROR, "[allocation-guard] %s", warning)
                    except OSError:
                        _log_despite_lightweight_mode(
                            logging.ERROR, "[allocation-guard] could not register in %s -- other runners on the "
                            "account won't see this one's claim", self._guard.registry,
                        )
                if config.PROFIT_SKIM_ENABLED:
                    self._skimmer = ProfitSkimmer(
                        config.PROFIT_SKIM_RULES_PATH, config.PROFIT_SKIM_STATE_PATH, config.PROFIT_SKIM_LOG_PATH,
                        config.PROFIT_SKIM_INBOX_PATH, apply_withdrawals_immediately=shared_account,
                        log=_log_despite_lightweight_mode,
                    )
                    # The reserve a previous process set aside stays out of this
                    # one's allocation (a shared-mode resume reads it from the
                    # status file instead, consistent with the cash there).
                    self._sim.restore_reserve(self._skimmer.saved_reserve)
                    if not size_from_sim:
                        logger.warning("[profit-skim] SIZE_FROM_SIM_BANKROLL is off -- skims won't change sizing")
            elif size_from_sim:
                logger.warning(
                    "SIZE_FROM_SIM_BANKROLL is on but SIM_BANKROLL_ENABLED is off -- sizing off the real balance"
                )

    def get_balance_dollars(self, reuse_shard_fetch: bool = False) -> float:
        """Bankroll for Kelly sizing (runner.py's _kelly_contracts): the real
        account balance, or with SIZE_FROM_SIM_BANKROLL on, this manager's
        ledger cash capped at the real balance (SimulatedBankroll.sizing_cash).
        Only call when dry_run is False -- there's no client to query
        otherwise; runner.py uses config.DRY_RUN_SIMULATED_BALANCE_DOLLARS in
        that case instead.

        Also stashes the real balance (with the ledger's fill counter at that
        moment) for the next sync_sim_bankroll.

        runner.py still subtracts each fill's cost from the value returned
        here until the next refresh. That's not a double count: the ledger
        is read once per refresh, and the runner decrements its own copy.

        `reuse_shard_fetch`: use the response get_shard_balances just fetched
        instead of a second request (runner.py, right after a cycle boundary).
        It's used at most once, and an order placed in between voids it.
        """
        reused, self._shard_balance_response = self._shard_balance_response, None
        response = reused if (reuse_shard_fetch and reused is not None) else self._balance()
        balance = float(response["balance_dollars"])
        if self._sim is None:
            return balance
        self._balance_snapshot = (balance, self._sim.fill_seq)
        if self._guard_refusal is not None:
            return 0.0  # the allocation guard refused: taking it would over-commit the account
        if self._size_from_sim:
            if not self._sim.initialized and (self._shared_account or self._guard is not None):
                # Not resumed yet, or the allocation hasn't passed the guard
                # yet (the first sync, ~15s): the real balance may be other
                # runners' money too -- don't trade.
                return 0.0
            return self._sim.sizing_cash(balance)
        return balance

    def sync_sim_bankroll(self) -> None:
        """Bring the simulated bankroll up to date and check it against the
        real balance last fetched by get_balance_dollars. runner.py runs this
        in a background thread after every successful bankroll refresh, so
        its REST calls never sit in front of an order. Never raises.

        1st call: allocate + adopt positions already open on the account.
        After: fetch exact costs for fills booked from POST responses,
        apply settlements for held tickers, then check. A divergence
        confirmed on two consecutive checks is counted, logged, appended
        to SIM_BANKROLL_DIVERGENCE_LOG_PATH and resynced to the real
        balance. With several runners on one account this check has to
        become a sum over all ledgers -- see live/SIM_BANKROLL_PLAN.md.
        """
        if self._sim is None or self._balance_snapshot is None:
            return
        try:
            self._sync_sim_bankroll()
        except Exception:
            logger.exception("[sim-bankroll] sync failed (orders unaffected; the ledger catches up next sync)")

    def _sync_sim_bankroll(self) -> None:
        sim = self._sim
        real_balance, fill_seq_at_balance = self._balance_snapshot
        if not sim.initialized:
            self._initialize_sim(real_balance, fill_seq_at_balance)
            return

        for order_id in list(sim.pending_exact):
            try:
                order = self._client._request("GET", f"/portfolio/orders/{order_id}")["order"]
            except Exception:
                logger.warning("[sim-bankroll] could not fetch exact cost for order %s, retrying next sync", order_id)
                continue
            sim.apply_exact_cost(order_id, order)

        held = sim.open_tickers()
        if held:
            min_ts = int(min(held.values())) - 300
            cursor = None
            while True:
                params = {"limit": 200, "min_ts": min_ts}
                if cursor:
                    params["cursor"] = cursor
                page = self._client._request("GET", "/portfolio/settlements", params=params)
                for settlement in page.get("settlements", []):
                    if settlement.get("ticker") in held:
                        sim.apply_settlement(settlement)
                cursor = page.get("cursor")
                if not cursor:
                    break

        if self._shared_account:
            # Other runners move the real balance too; account_reconciler.py
            # checks the sum of every runner's ledger against it instead.
            result = CheckResult(
                "shared", sim_cash=sim.cash, real_balance=real_balance,
                reason="per-runner check off in shared-account mode; see account_reconciler.py",
            )
        else:
            result = sim.check(real_balance, fill_seq_at_balance)
        if result.status == "diverged":
            _log_despite_lightweight_mode(
                logging.WARNING,
                "[sim-bankroll] DIVERGED (#%d this run): sim $%.4f vs expected $%.4f (real $%.4f), gap %+.4f "
                "-- resynced to the real balance",
                sim.divergence_count, result.sim_cash, result.expected_cash, result.real_balance, result.gap,
            )
            self._append_divergence(sim.last_divergence)
        elif result.status == "withdrawal":
            _log_despite_lightweight_mode(
                logging.WARNING, "[sim-bankroll] real balance dropped $%.4f: %s", result.gap, result.reason,
            )
        elif result.status == "suspect":
            logger.info(
                "[sim-bankroll] gap %+.4f (sim $%.4f vs expected $%.4f) -- confirming on the next check",
                result.gap, result.sim_cash, result.expected_cash,
            )
        self._checks_since_status_log += 1
        if self._checks_since_status_log >= 60:  # ~15 min at the default 15s refresh
            self._checks_since_status_log = 0
            logger.info(
                "[sim-bankroll] %s: sim $%.4f, real $%.4f, %d checks (%d inconclusive), %d divergence(s) this run",
                result.status, sim.cash, real_balance, sim.checks, sim.inconclusive_checks, sim.divergence_count,
            )
        self._step_skimmer()
        self._write_sim_status(result)

    def _step_skimmer(self) -> None:
        if self._skimmer is None:
            return
        try:
            self._skimmer.step(self._sim)
        except Exception:
            logger.exception("[profit-skim] step failed (the ledger and orders are unaffected; retrying next sync)")

    def _initialize_sim(self, real_balance: float, fill_seq_at_balance: int) -> None:
        sim = self._sim
        mode = "SIZING off it" if self._size_from_sim else "shadow only"
        previous = None
        if not self._shared_account:
            previous, why_not = self._read_previous_status()
            fresh_reason = self._single_runner_fresh_reason(previous, why_not)
            if fresh_reason:
                if previous is not None:
                    logger.warning("[sim-bankroll] fresh allocation, not resuming the last ledger: %s", fresh_reason)
                previous = None
        else:
            previous, why_not = self._read_previous_status()
            if previous is not None and not previous.get("shared_account"):
                # Switching into shared mode: the single-runner ledger claimed
                # the whole account, so start this one fresh at its fixed
                # allocation instead of resuming that claim. Only while flat:
                # a fresh shared ledger adopts no positions. Until now this
                # runner was alone, so every account position is its own.
                open_now = sum(
                    1 for row in self._client.get_positions().get("market_positions", [])
                    if float(row.get("position_fp") or 0.0)
                )
                if open_now:
                    self._refuse_allocation(
                        f"switching into shared mode with {open_now} open position(s) on the account -- waiting "
                        "for them to settle"
                    )
                    return
                self._guard_refusal = None
                logger.warning("[sim-bankroll] switching into shared-account mode: fresh allocation "
                               "(the single-runner ledger's state is not resumed)")
                previous = None
            elif previous is None and not self._fresh_allocation_allowed(why_not):
                return  # stays uninitialized: get_balance_dollars sizes 0
        if previous is not None:
            # Fills booked in memory after the last status write died
            # with the old process; the account's order history has them.
            since = float(previous.get("updated_ts") or 0.0) - 120
            recovered = self._own_filled_orders(since)
            cash = sim.resume(
                previous, real_balance, fill_seq_at_balance, recovered or [],
                keep_offset=not self._shared_account,
            )
            if cash is None:
                return  # a fill raced the balance snapshot; retry on the next refresh
            _log_despite_lightweight_mode(
                logging.WARNING if sim.recovered_orders else logging.INFO,
                "[sim-bankroll] resumed (%s%s, tag %r) from instance %s: sim $%.4f, "
                "%d open position(s), %d fill(s) recovered from the order history, real account $%.4f",
                mode, ", shared account" if self._shared_account else "", self.order_tag, sim.resumed_from,
                cash, len(sim.positions), sim.recovered_orders, real_balance,
            )
            if self._guard is not None:
                # Its money is already its own: warn, don't refuse (that
                # would strand its open positions).
                ok, breakdown = self._guard.check(cash + sim.reserve, real_balance)
                if not ok:
                    _log_despite_lightweight_mode(
                        logging.ERROR, "[allocation-guard] account OVER-COMMITTED after resume: %s", breakdown,
                    )
            self._write_sim_status(None)
            return
        if self._guard is not None:
            ok, breakdown = self._guard.check(sim.fresh_claim(real_balance), real_balance)
            if not ok:
                self._refuse_allocation(f"taking this allocation would over-commit the account: {breakdown}")
                return
            if self._guard_refusal is not None:
                _log_despite_lightweight_mode(logging.WARNING, "[allocation-guard] allocation now fits: %s", breakdown)
            self._guard_refusal = None
        adopted = {}
        account_positions = 0
        for row in self._client.get_positions().get("market_positions", []):
            position = float(row.get("position_fp") or 0.0)
            if position:
                account_positions += 1
                adopted[row["ticker"]] = ("yes" if position > 0 else "no", abs(position))
        if self._shared_account and adopted:
            # The account's positions may be other runners'. A fresh ledger on
            # a shared account starts flat -- switch into shared mode while flat.
            logger.warning(
                "[sim-bankroll] fresh ledger on a shared account: NOT adopting %d open account position(s) "
                "(they may be another runner's)", len(adopted),
            )
            adopted = {}
        cash = sim.initialize(real_balance, fill_seq_at_balance, adopted)
        if cash is None:
            return  # a fill raced the balance snapshot; retry on the next refresh
        _log_despite_lightweight_mode(
            logging.INFO,
            "[sim-bankroll] initialized (%s%s): sim $%.4f of real $%.4f, adopted %d of %d open position(s)",
            mode, f", shared account, tag {self.order_tag!r}" if self._shared_account else "",
            cash, real_balance, len(adopted), account_positions,
        )
        self._write_sim_status(None)

    def _refuse_allocation(self, reason: str) -> None:
        """Stay uninitialized and size $0; the next sync tries again. Used
        by the allocation guard and the switch into shared mode."""
        self._guard_refusal = reason
        now = time.time()
        if now - self._guard_logged_at >= 900:
            self._guard_logged_at = now
            _log_despite_lightweight_mode(
                logging.ERROR,
                "[allocation-guard] NOT TRADING: %s. Lower an allocation (*_SIM_BANKROLL_ALLOCATION_DOLLARS), retire "
                "a runner (python ../shared/allocation_guard.py remove <tag>), or lower %s. Retrying every sync.",
                reason, allocation_guard.MIN_UNALLOCATED_ENV,
            )

    def _read_previous_status(self) -> tuple[dict | None, str]:
        """This runner's last status file if it's a ledger to resume from
        (initialized, written under the same order tag), else (None, why)."""
        try:
            with open(config.SIM_BANKROLL_STATUS_PATH) as fh:
                state = json.load(fh)
        except FileNotFoundError:
            return None, "is missing"
        except (OSError, ValueError) as exc:
            return None, f"is unreadable ({exc!r})"
        if state.get("order_tag") != self.order_tag:
            return None, f"belongs to tag {state.get('order_tag')!r}"
        if not state.get("initialized") or "sim_cash" not in state:
            return None, "holds no initialized ledger"
        return state, ""

    def _single_runner_fresh_reason(self, previous: dict | None, why_not: str) -> str:
        """Single-runner mode: why this start takes a fresh allocation
        instead of resuming `previous`, or "" to resume. With a fixed dollar
        allocation, a plain restart must resume -- re-allocating would top a
        losing ledger back up (or cut a winning one down) with account money
        that isn't its own. Only a new allocation (different dollars or
        ALLOCATION_ID, i.e. /kalshi/ra/allocate) starts over."""
        if previous is None:
            return f"status file {why_not}"
        if previous.get("shared_account"):
            return "switching out of shared-account mode (that ledger's offset counted other runners' money)"
        if self._sim.allocation_dollars is None:
            return "no fixed allocation (a fraction of the whole account is re-taken every start)"
        if config.SIM_BANKROLL_ALLOW_FRESH_ALLOCATION:
            return "SIM_BANKROLL_ALLOW_FRESH_ALLOCATION is set -- unset it after this restart"
        before = previous.get("allocation_dollars")
        if before is None or abs(float(before) - self._sim.allocation_dollars) > 1e-9:
            return f"allocation changed (${before} -> ${self._sim.allocation_dollars:.2f})"
        before_id = previous.get("allocation_id") or ""
        if before_id != config.SIM_BANKROLL_ALLOCATION_ID:
            return f"new allocation id ({before_id!r} -> {config.SIM_BANKROLL_ALLOCATION_ID!r})"
        return ""

    def _own_filled_orders(self, min_ts: float) -> list[tuple[dict, str]] | None:
        """This runner's filled orders since `min_ts`, from the account's
        order history: [(GET order record, outcome side)], recognised by
        client_order_id "<tag>-<y|n>-<hex>" (buy_favored_side). None if the
        order records carry no client_order_id at all (can't tell)."""
        orders, cursor = [], None
        for _ in range(10):
            params = {"limit": 200, "min_ts": int(min_ts)}
            if cursor:
                params["cursor"] = cursor
            page = self._client._request("GET", "/portfolio/orders", params=params)
            orders.extend(page.get("orders", []))
            cursor = page.get("cursor")
            if not cursor:
                break
        if orders and not any("client_order_id" in o for o in orders):
            logger.warning("[sim-bankroll] order records carry no client_order_id -- can't find this runner's fills")
            return None
        own = []
        for order in orders:
            parts = (order.get("client_order_id") or "").split("-", 2)
            if len(parts) == 3 and parts[0] == self.order_tag and parts[1] in ("y", "n"):
                if float(order.get("fill_count_fp") or 0.0) > 0:
                    own.append((order, "yes" if parts[1] == "y" else "no"))
        return own

    def _fresh_allocation_allowed(self, why_not: str) -> bool:
        """Shared account, nothing to resume from. A brand-new runner (no
        fills under its tag lately) starts at its allocation. One whose
        ledger state was lost must not: that would forget its P&L and every
        position it holds. Fail closed until the operator says otherwise."""
        if config.SIM_BANKROLL_ALLOW_FRESH_ALLOCATION:
            logger.warning(
                "[sim-bankroll] status file %s; starting a fresh allocation because "
                "SIM_BANKROLL_ALLOW_FRESH_ALLOCATION is set -- unset it after this restart", why_not,
            )
            return True
        own = self._own_filled_orders(time.time() - config.SIM_BANKROLL_FRESH_ALLOCATION_LOOKBACK_SECONDS)
        if own is None:
            logger.warning(
                "[sim-bankroll] status file %s and the order history can't show whether tag %r traded before "
                "-- starting a fresh allocation", why_not, self.order_tag,
            )
            return True
        if not own:
            return True
        now = time.time()
        if now - self._refusal_logged_at >= 900:
            self._refusal_logged_at = now
            _log_despite_lightweight_mode(
                logging.ERROR,
                "[sim-bankroll] NOT TRADING: status file %s (%s), but tag %r has %d filled order(s) in the last "
                "%d days -- its ledger state is lost. Restore the status file, or set "
                "RESOLUTION_ALPHA_SIM_BANKROLL_ALLOW_FRESH_ALLOCATION=true for one restart to start over.",
                why_not, config.SIM_BANKROLL_STATUS_PATH, self.order_tag, len(own),
                config.SIM_BANKROLL_FRESH_ALLOCATION_LOOKBACK_SECONDS // 86400,
            )
        return False

    def _status_file_taken(self) -> bool:
        """Shared account: another live runner is writing this status file
        (two runners on one LOG_DIR). Overwriting it would destroy that
        runner's resume state, so the caller doesn't."""
        try:
            with open(config.SIM_BANKROLL_STATUS_PATH) as fh:
                existing = json.load(fh)
        except (OSError, ValueError):
            return False
        owner = existing.get("instance_id")
        if owner in (None, self._sim.instance_id, self._sim.resumed_from):
            return False
        if time.time() - float(existing.get("updated_ts") or 0.0) > 60:
            return False  # a stale file from a stopped runner
        now = time.time()
        if now - self._collision_logged_at >= 900:
            self._collision_logged_at = now
            _log_despite_lightweight_mode(
                logging.ERROR,
                "[sim-bankroll] %s is being written by another runner (tag %r, instance %s) -- not overwriting it. "
                "Every runner needs its own RESOLUTION_ALPHA_LOG_DIR.",
                config.SIM_BANKROLL_STATUS_PATH, existing.get("order_tag"), owner,
            )
        return True

    def _write_sim_status(self, result) -> None:
        if self._shared_account and self._status_file_taken():
            return
        status = self._sim.snapshot()
        status["order_tag"] = self.order_tag
        status["shared_account"] = self._shared_account
        status["allocation_id"] = config.SIM_BANKROLL_ALLOCATION_ID
        status["updated_ts"] = time.time()
        if result is not None:
            status["last_check"] = {
                "status": result.status, "reason": result.reason, "real_balance": result.real_balance,
                "expected_cash": result.expected_cash, "gap": result.gap,
            }
        try:
            os.makedirs(os.path.dirname(config.SIM_BANKROLL_STATUS_PATH), exist_ok=True)
            tmp = config.SIM_BANKROLL_STATUS_PATH + ".tmp"
            with open(tmp, "w") as fh:
                json.dump(status, fh, indent=1)
            os.replace(tmp, config.SIM_BANKROLL_STATUS_PATH)
        except OSError:
            logger.warning("[sim-bankroll] could not write %s", config.SIM_BANKROLL_STATUS_PATH)

    def _append_divergence(self, event: dict | None) -> None:
        try:
            os.makedirs(os.path.dirname(config.SIM_BANKROLL_DIVERGENCE_LOG_PATH), exist_ok=True)
            with open(config.SIM_BANKROLL_DIVERGENCE_LOG_PATH, "a") as fh:
                fh.write(json.dumps({**(event or {}), "divergence_count_this_run": self._sim.divergence_count}) + "\n")
        except OSError:
            logger.warning("[sim-bankroll] could not append to %s", config.SIM_BANKROLL_DIVERGENCE_LOG_PATH)

    def prepare_order(self) -> None:
        """Signs the next order ahead of time (live_engine.TradingClient). Sends nothing."""
        if self._client is not None:
            self._client.prepare_order()

    def get_shard_balances(self) -> dict[int, float]:
        """Per-exchange-shard available balance, in dollars, keyed by
        `exchange_index` (Kalshi Exchange Sharding). Collateral is local to a
        shard: an order routed to a shard with $0 here is rejected outright
        (`404 user_not_found`). runner.py uses this to warn/skip before
        attempting an order on an unfunded shard rather than letting every
        such attempt 404 and blacklist the ticker. Only call when dry_run is
        False.
        """
        response = self._balance()
        self._shard_balance_response = response
        breakdown = response.get("balance_breakdown", [])
        return {int(row["exchange_index"]): float(row["balance"]) for row in breakdown}

    def buy_favored_side(
        self,
        ticker: str,
        side: str,
        contracts: float,
        limit_price: float,
        exchange_index: int | None = None,
        time_in_force: str = "immediate_or_cancel",
        reduce_only: bool | None = None,
    ) -> dict:
        """Places a marketable limit order on `side` ("yes"/"no") for
        `contracts` at `limit_price` (dollars, 0-1, quoted in that side's own
        terms -- see orderbook.walk_book). `limit_price` must be the boundary
        (worst-acceptable) price of the walked fill, i.e.
        `fill.levels_used[-1][0]`, NOT `fill.avg_price` -- see module
        docstring, an averaged multi-level price gets rejected by Kalshi as
        a non-tick-aligned price.

        `time_in_force` defaults to `immediate_or_cancel`: this strategy is
        pure taker (a marketable limit at the book's own boundary price) and
        never wants a remainder resting -- a partial fill from being beaten to
        the book used to leave a GTC order sitting at a now-unfillable price
        with nothing in the loop to cancel it. IOC fills what it can right now
        and Kalshi drops the rest.

        `exchange_index` routes the order to a specific Kalshi exchange shard
        (see live_execution.place_order / config note) -- pass the market's own
        index; None auto-routes by ticker. `reduce_only` forbids opening or
        growing a position (exit sells only).

        In dry-run mode, only logs the intended trade and returns a synthetic
        response.
        """
        api_side, api_price = _to_api_order(side, limit_price)
        price_str = f"{api_price:.4f}"
        count_str = f"{contracts:.2f}"

        if self.dry_run:
            logger.info(
                "[DRY RUN] would BUY %s %s %s @ %s (api side=%s price=%s tif=%s shard=%s)",
                count_str, side.upper(), ticker, f"{limit_price:.4f}", api_side, price_str,
                time_in_force, exchange_index,
            )
            return {"dry_run": True, "ticker": ticker, "side": side, "count": count_str, "price": price_str}

        logger.warning(
            "LIVE ORDER: BUY %s %s %s @ %s (api side=%s price=%s tif=%s shard=%s)",
            count_str, side.upper(), ticker, f"{limit_price:.4f}", api_side, price_str,
            time_in_force, exchange_index,
        )
        # A balance read before this order must never be paired with the
        # ledger's fill counter after it (get_balance_dollars' snapshot).
        self._shard_balance_response = None
        response = self._client.place_order(
            ticker=ticker, side=api_side, count=count_str, price=price_str,
            time_in_force=time_in_force, exchange_index=exchange_index, reduce_only=reduce_only,
            # "<tag>-<y|n>-<hex>": lets any process attribute this order (and
            # its fills) to this runner, and the runner recover a fill it lost
            # in a crash, from the account's order history alone.
            client_order_id=f"{self.order_tag}-{side[0]}-{uuid.uuid4().hex[:28]}",
        )
        if self._sim is not None:
            # Post-fill bookkeeping only -- the order is already done, and a
            # ledger bug must never turn a real fill into a raised exception.
            try:
                self._sim.record_fill(ticker, side, response)
            except Exception:
                # Sizing: the next sync's divergence check catches the
                # missed fill and resyncs the ledger (and sizing_cash never
                # exceeds the real balance meanwhile).
                logger.exception("[sim-bankroll] failed to book %s fill (the order itself is unaffected)", ticker)
        return response
