//! resolution_alpha's entry gates, run on every market in the entry window.
//!
//! A line-by-line port of runner.evaluate_and_maybe_trade up to the point where
//! something other than a skip happens. It never places an order: a market that
//! would trade, whose book must be fetched, or that needs a log line is handed
//! back to Python for the full evaluation. A gate changed there must change
//! here; resolution_alpha/tests/test_native_pass.py compares the two.

use crate::book::{Book, Side};
use crate::feed::Feed;
use crate::num::{c_erf, c_pow, py_sum, realized_vol};
use pyo3::prelude::*;
use rustc_hash::{FxHashMap, FxHashSet};

const FEE_RATE: f64 = 0.07;

/// runner.py's stat key for each skip, in enum order.
#[derive(Clone, Copy)]
enum Skip {
    Untrusted,
    NoSpot,
    NoVol,
    LowModelProb,
    NearStrike,
    Blacklisted,
    ZeroFillCooldown,
    Budget,
    NoLiquidity,
    LowMarketProb,
    DynamicWindow,
    MinSecondsLeft,
    NoBankroll,
    NoShardCollateral,
    CeilingLt1,
    NoEdgeSize,
    NoFillableDepth,
    LowEdge,
}
pub const SKIP_KEYS: [&str; 18] = [
    "skip_untrusted_underlying", "skip_no_spot", "skip_no_vol", "skip_low_model_prob", "skip_near_strike",
    "skip_blacklisted", "skip_zero_fill_cooldown", "skip_budget_exhausted", "skip_no_liquidity", "skip_low_market_prob", "skip_dynamic_window",
    "skip_min_seconds_left", "skip_no_bankroll", "skip_no_shard_collateral", "skip_ceiling_lt1",
    "skip_no_edge_size", "skip_no_fillable_depth", "skip_low_edge",
];

/// Read from config.py by name on every pass.
#[derive(FromPyObject)]
struct Config {
    #[pyo3(attribute("ENTRY_WINDOW_SECONDS"))]
    entry_window: f64,
    #[pyo3(attribute("ENTRY_WINDOW_PRICE_FLOOR"))]
    window_price_floor: f64,
    #[pyo3(attribute("ENTRY_WINDOW_EXPONENT"))]
    window_exponent: f64,
    #[pyo3(attribute("MIN_ENTRY_SECONDS_LEFT"))]
    min_seconds_left: f64,
    #[pyo3(attribute("MIN_STACK_ENTRY_SECONDS_LEFT"))]
    min_stack_seconds_left: f64,
    #[pyo3(attribute("MIN_FAVORED_PROBABILITY"))]
    min_favored: f64,
    #[pyo3(attribute("MIN_EDGE_DOLLARS"))]
    min_edge: f64,
    #[pyo3(attribute("SIGMA_SAFETY_FACTOR"))]
    sigma_safety: f64,
    #[pyo3(attribute("TAIL_SIGMA_DIFFUSION_FLOOR_FRAC"))]
    diffusion_floor: f64,
    #[pyo3(attribute("MIN_STRIKE_DISTANCE_FRAC"))]
    min_strike_distance: f64,
    #[pyo3(attribute("MODEL_PROB_CAP"))]
    prob_cap: f64,
    #[pyo3(attribute("SETTLEMENT_AVERAGE_SECONDS"))]
    settlement_seconds: f64,
    #[pyo3(attribute("MAX_CONTRACTS_PER_MARKET"))]
    max_per_market: f64,
    #[pyo3(attribute("MAX_CYCLE_CONTRACTS"))]
    max_cycle: f64,
    #[pyo3(attribute("KELLY_FRACTION"))]
    kelly_fraction: f64,
    #[pyo3(attribute("KELLY_USE_MARKET_PROB"))]
    kelly_use_market: bool,
    #[pyo3(attribute("MAX_SIZE_MODE"))]
    max_size_mode: bool,
    #[pyo3(attribute("MIN_MARKET_IMPLIED_PROBABILITY"))]
    min_market_prob: f64,
    #[pyo3(attribute("MAX_TRUSTED_EDGE_PROB"))]
    max_trusted_edge: f64,
    #[pyo3(attribute("TRADE_UNSAFE_MARKETS"))]
    trade_unsafe: bool,
    #[pyo3(attribute("LOG_NONTRADING_CANDIDATES"))]
    log_candidates: bool,
}

struct Market {
    ticker: Box<str>,
    /// Markets sharing one settlement: same underlying and close.
    group: usize,
    above: bool,
    strike: f64,
    shard: Option<i64>,
}

struct Group {
    underlying: String,
    close_ts: f64,
}

struct Source {
    sample_ts: f64,
    spot: f64,
    history: Vec<(f64, f64)>,
    sigma_log: Option<f64>,
}

/// What a group's strikes share during one pass.
struct GroupPass {
    seconds_left: f64,
    trusted: bool,
    /// spot, settlement estimate, sigma.
    model: Result<(f64, f64, f64), Skip>,
    kelly_cap: Option<f64>,
    kelly_committed: f64,
}

fn normal_cdf(z: f64) -> f64 {
    0.5 * (1.0 + c_erf(z / std::f64::consts::SQRT_2))
}

fn fee(price: f64, contracts: f64) -> f64 {
    if contracts <= 0.0 {
        return 0.0;
    }
    (FEE_RATE * contracts * price * (1.0 - price) * 10000.0).ceil() / 10000.0
}

/// probability.estimate_probability's strike-independent half.
fn settlement(s: &Source, sigma_log: f64, seconds_left: f64, c: &Config) -> (f64, f64) {
    let tau = seconds_left.max(0.0);
    let rate = s.spot * sigma_log;
    let (estimate, mut sigma);
    if tau > c.settlement_seconds {
        estimate = s.spot;
        sigma = rate * tau.sqrt();
    } else {
        let start = s.sample_ts - (c.settlement_seconds - tau);
        let realized = || s.history.iter().filter(|h| h.0 >= start).map(|h| h.1);
        let n = realized().count();
        let average = if n > 0 { py_sum(realized()) / n as f64 } else { s.spot };
        let elapsed = (1.0 - tau / c.settlement_seconds).clamp(0.0, 1.0);
        estimate = average * elapsed + s.spot * (1.0 - elapsed);
        sigma = (rate * rate * tau / 3.0).sqrt() * (tau / c.settlement_seconds);
        sigma = sigma.max(c.diffusion_floor * rate * tau.sqrt());
    }
    (estimate, (sigma * c.sigma_safety).max(1e-9))
}

fn kelly_contracts(prob: f64, price: f64, bankroll: f64, fraction: f64) -> f64 {
    if price <= 0.0 || price >= 1.0 || prob - price <= 0.0 {
        return 0.0;
    }
    fraction * ((prob - price) / (1.0 - price)) * bankroll / price
}

/// runner._size_for_edge.
fn size_for_edge(book: &Book, side: Side, edge_prob: f64, kelly_prob: f64, bankroll: f64, max: f64, c: &Config) -> f64 {
    let spendable = (bankroll - 0.01).max(0.0);
    let feasible = |size: f64, cost: f64, price: f64, extra: f64| {
        if extra <= 0.0 {
            return true;
        }
        let n = size + extra;
        let average = (cost + price * extra) / n;
        let fee = fee(average, n);
        ((edge_prob - average) * n - fee) / n >= c.min_edge
            && n <= kelly_contracts(kelly_prob, average, bankroll, c.kelly_fraction)
            && n * average + fee <= spendable
    };
    let (mut size, mut cost) = (0.0, 0.0);
    for (price, level) in book.walk(side, max).levels {
        let level = level.trunc();
        if !feasible(size, cost, price, level) {
            let (mut lo, mut hi) = (0i64, level as i64);
            while lo < hi {
                let mid = (lo + hi + 1) / 2;
                if feasible(size, cost, price, mid as f64) {
                    lo = mid;
                } else {
                    hi = mid - 1;
                }
            }
            return size + lo as f64;
        }
        size += level;
        cost += level * price;
    }
    size
}

enum Outcome {
    Skip(Skip),
    /// Python must run the full evaluation.
    Full,
}

/// What this cycle has already done with a market.
#[derive(Clone, Copy, Default)]
struct Touched {
    /// The held side is YES; None when nothing is held.
    held_yes: Option<bool>,
    filled: f64,
    blacklisted: bool,
    cooling_down: bool,
}

struct Account {
    committed: f64,
    bankroll: Option<f64>,
    /// None when collateral per shard is unknown or doesn't matter (dry run).
    shards: Option<FxHashMap<i64, f64>>,
}

fn evaluate(
    m: &Market, g: &GroupPass, book: Option<&Book>, touched: Touched, account: &Account, c: &Config,
) -> Outcome {
    use Outcome::Full;
    let skip = Outcome::Skip;
    if !g.trusted && !c.trade_unsafe {
        return skip(Skip::Untrusted);
    }
    let (spot, estimate, sigma) = match g.model {
        Ok(model) => model,
        Err(why) => return skip(why),
    };
    let above = normal_cdf((estimate - m.strike) / sigma);
    let yes = if m.above { above } else { 1.0 - above };
    let yes = yes.max(1.0 - c.prob_cap).min(c.prob_cap);
    let (side, favored) = if yes >= 0.5 { (Side::Yes, yes) } else { (Side::No, 1.0 - yes) };
    if favored < c.min_favored {
        return skip(Skip::LowModelProb);
    }
    if touched.held_yes.is_some_and(|yes| yes != (side == Side::Yes)) {
        return Full; // flags the position for the exit check
    }
    let distance = if spot != 0.0 { (spot - m.strike).abs() / spot } else { 0.0 };
    if distance < c.min_strike_distance {
        return skip(Skip::NearStrike);
    }
    if touched.blacklisted {
        return skip(Skip::Blacklisted);
    }
    if touched.cooling_down {
        return skip(Skip::ZeroFillCooldown);
    }
    let budget = c.max_cycle - account.committed;
    if budget <= 0.0 && !c.max_size_mode {
        return skip(Skip::Budget);
    }
    let Some(book) = book else { return Full };
    let Some(price) = book.walk(side, 1.0).avg_price else { return skip(Skip::NoLiquidity) };
    if price < c.min_market_prob {
        return skip(Skip::LowMarketProb);
    }
    let effective = favored.min(price + c.max_trusted_edge);
    if effective < favored - 1e-9 {
        return Full; // logs the capped divergence
    }
    let window = if g.trusted {
        c.entry_window
    } else if price <= c.window_price_floor {
        0.0
    } else {
        let confidence = ((price - c.window_price_floor) / (1.0 - c.window_price_floor)).min(1.0);
        c.entry_window * c_pow(confidence, c.window_exponent)
    };
    if g.seconds_left > window {
        return skip(Skip::DynamicWindow);
    }
    if g.seconds_left < c.min_seconds_left {
        return skip(Skip::MinSecondsLeft);
    }
    if touched.held_yes.is_some() && g.seconds_left < c.min_stack_seconds_left {
        return skip(Skip::MinSecondsLeft);
    }
    let Some(bankroll) = account.bankroll else { return skip(Skip::NoBankroll) };
    if let (Some(shard), Some(shards)) = (m.shard, &account.shards) {
        if shards.get(&shard).copied().unwrap_or(0.0) <= 0.0 {
            return skip(Skip::NoShardCollateral);
        }
    }
    if c.max_size_mode {
        return Full;
    }
    let kelly_prob = if c.kelly_use_market { (price + c.max_trusted_edge).min(1.0) } else { effective };
    let solo = kelly_contracts(kelly_prob, price, bankroll, c.kelly_fraction);
    let cap = g.kelly_cap.unwrap_or(solo * price);
    let filled = touched.filled;
    let kelly = if price <= 0.0 { filled } else { filled + (cap - g.kelly_committed).max(0.0) / price };
    let max = (c.max_per_market - filled).min(kelly - filled).min(budget);
    if max < 1.0 {
        return skip(Skip::CeilingLt1);
    }
    let target = size_for_edge(book, side, effective, kelly_prob, bankroll, max, c).floor();
    if target < 1.0 {
        return skip(Skip::NoEdgeSize);
    }
    let fill = book.walk(side, target);
    let Some(average) = fill.avg_price else { return skip(Skip::NoFillableDepth) };
    let edge = ((effective - average) * fill.filled - fee(average, fill.filled)) / fill.filled;
    if edge >= c.min_edge || c.log_candidates {
        return Full;
    }
    skip(Skip::LowEdge)
}

type MarketRow = (String, String, bool, f64, f64, Option<i64>);

#[pyclass]
pub struct ResolutionAlphaPass {
    markets: Vec<Market>,
    groups: Vec<Group>,
    sources: FxHashMap<String, Option<Source>>,
}

#[pymethods]
impl ResolutionAlphaPass {
    /// `markets`: (ticker, underlying, is "above", strike, close epoch, shard).
    #[new]
    fn new(markets: Vec<MarketRow>) -> Self {
        let mut groups: Vec<Group> = Vec::new();
        let mut ids: FxHashMap<(String, u64), usize> = FxHashMap::default();
        let markets = markets
            .into_iter()
            .map(|(ticker, underlying, above, strike, close_ts, shard)| {
                let group = *ids.entry((underlying.clone(), close_ts.to_bits())).or_insert_with(|| {
                    groups.push(Group { underlying, close_ts });
                    groups.len() - 1
                });
                Market { ticker: ticker.into(), group, above, strike, shard }
            })
            .collect();
        ResolutionAlphaPass { markets, groups, sources: FxHashMap::default() }
    }

    /// Takes an underlying's price, history and vol straight from the feed's
    /// index, recomputed only when a new sample has arrived.
    fn use_index(&mut self, feed: &Feed, underlying: String, index_id: &str) {
        let state = feed.state();
        let Some(history) = state.index.get(index_id) else { return };
        let Some(&(sample_ts, spot)) = history.back() else { return };
        if let Some(Some(s)) = self.sources.get(&underlying) {
            if (s.sample_ts, s.spot) == (sample_ts, spot) {
                return;
            }
        }
        let history: Vec<_> = history.iter().copied().collect();
        drop(state);
        let sigma_log = realized_vol(&history);
        self.sources.insert(underlying, Some(Source { sample_ts, spot, history, sigma_log }));
    }

    /// runner._spot_and_vol's result, for an underlying without a live index.
    fn set_source(&mut self, underlying: String, source: Option<(f64, f64, Vec<(f64, f64)>, Option<f64>)>) {
        let source = source.map(|(sample_ts, spot, history, sigma_log)| Source { sample_ts, spot, history, sigma_log });
        self.sources.insert(underlying, source);
    }

    /// Evaluates every market in the entry window. Returns the indices needing
    /// Python's full evaluation, in order, and the count for each SKIP_KEYS.
    /// `touched`: Touched's fields by ticker. `kelly_groups`: (underlying, close
    /// epoch) -> (frozen cap or None, committed dollars).
    #[allow(clippy::too_many_arguments)]
    fn run(
        &self, feed: &Feed, config: Config, now: f64, trusted: FxHashSet<String>,
        touched: FxHashMap<String, (Option<bool>, f64, bool, bool)>, committed: f64, bankroll: Option<f64>, shards: Option<FxHashMap<i64, f64>>,
        kelly_groups: Vec<((String, f64), (Option<f64>, f64))>,
    ) -> (Vec<usize>, [u32; SKIP_KEYS.len()]) {
        let c = config;
        let account = Account { committed, bankroll, shards };
        let passes: Vec<Option<GroupPass>> = self
            .groups
            .iter()
            .map(|g| {
                let seconds_left = g.close_ts - now;
                if seconds_left <= 0.0 || seconds_left > c.entry_window {
                    return None;
                }
                let model = match self.sources.get(&g.underlying) {
                    Some(Some(s)) => match s.sigma_log {
                        Some(sigma_log) => {
                            let (estimate, sigma) = settlement(s, sigma_log, seconds_left, &c);
                            Ok((s.spot, estimate, sigma))
                        }
                        None => Err(Skip::NoVol),
                    },
                    _ => Err(Skip::NoSpot),
                };
                let (kelly_cap, kelly_committed) = kelly_groups
                    .iter()
                    .find(|(k, _)| k.0 == g.underlying && k.1 == g.close_ts)
                    .map_or((None, 0.0), |(_, v)| *v);
                Some(GroupPass { seconds_left, trusted: trusted.contains(&g.underlying), model, kelly_cap, kelly_committed })
            })
            .collect();
        let mut full = Vec::new();
        let mut skips = [0; SKIP_KEYS.len()];
        let state = feed.state();
        for (i, m) in self.markets.iter().enumerate() {
            let Some(g) = &passes[m.group] else { continue };
            let ticker = m.ticker.as_ref();
            let touched = touched
                .get(ticker)
                .map(|&(held_yes, filled, blacklisted, cooling_down)| Touched { held_yes, filled, blacklisted, cooling_down })
                .unwrap_or_default();
            match evaluate(m, g, state.books.get(ticker), touched, &account, &c) {
                Outcome::Skip(why) => skips[why as usize] += 1,
                Outcome::Full => full.push(i),
            }
        }
        (full, skips)
    }
}
