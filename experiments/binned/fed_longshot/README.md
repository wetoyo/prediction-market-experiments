# fed_longshot (binned 2026-12-12)

**Thesis:** betting markets overprice longshots. In Kalshi's Fed markets
(`KXFED`: "upper bound above X% after meeting M?", and `KXFEDDECISION`:
"cut / hold / hike N bp at meeting M?"), buy the favourite side of every
cheap contract shortly before the FOMC decision and collect the premium.

**Verdict: binned.** Every longshot the rule faded lost (46 of 46), so the
backtest shows a profit in and out of sample. But at the market's own prices
you'd expect about 1.3 of the 20 out-of-sample longshots to hit, and seeing
none has a 24% chance even if the prices were fair. One upset costs about 16
winning trades. There aren't enough FOMC meetings to tell skill from luck.

## Data and method

- Every settled market in both series, live and `/historical` endpoints,
  through the `kalshi` vendor in wetoyo/vendors (`settled_markets`, then daily
  `candlesticks` with yes bid/ask). 74 meetings, 590 markets, 2021-07 to 2026-12.
- Snapshot: the last daily candle that ended at least `h` days before the
  market closed (no look-ahead). Only real two-sided quotes (bid >= 1c,
  ask <= 99c) count. Most rate-level markets are one-sided by the last week,
  which leaves 123 tradable markets at `h = 7`.
- Rules (1 contract per signal, crossing the spread, Kalshi taker fee
  `0.07 * p * (1 - p)` rounded up):
  - `fade_longshot`: yes ask <= `p_max` -> buy NO at 1 - yes bid;
  - `buy_longshot`: the control, buy YES at the ask.
- `(h, p_max)` chosen on meetings that closed before 2025 (41 meetings) from
  5 x 6 = 30 cells per rule, minimum 15 trades. 2025-2026 (32 meetings) is out
  of sample.
- Significance: an event-clustered bootstrap, plus a direct "fair odds"
  check: the chance of seeing this few YES outcomes if each market's mid were
  the true probability (exact Poisson-binomial). The bootstrap reads 0.0 when
  every trade won, which says nothing about tail risk, so the fair-odds check is
  the one to read.

## Results

| rule | period | trades (meetings) | P&L per contract | hit rate | expected YES at mid / seen | p (fair odds) |
|---|---|---|---|---|---|---|
| fade_longshot, h=1d, ask <= 30c | in-sample 2021-24 | 26 (24) | +4.2c | 100% | 1.36 / 0 | 0.24 |
| fade_longshot, h=1d, ask <= 30c | **out-of-sample 2025-26** | **20 (18)** | **+5.6c** | **100%** | **1.29 / 0** | **0.24** |
| buy_longshot (control), h=7d, ask <= 10c | in-sample | 22 (22) | +0.5c | 4.5% | 0.70 / 1 | 0.85 |
| buy_longshot (control) | out-of-sample | 23 (19) | -4.1c | 0% | 0.76 / 0 | 0.46 |

Calibration one week out (all meetings): contracts with a mid under 20c
resolved YES 1 time in 60 (mid average about 6c), and contracts with a mid
over 80c resolved YES 56 of 56. That leans the classic way, but the buckets
are small.

Out-of-sample fade P&L also double-counts some meetings: `KXFED-26JUL-T3.75`
and `KXFEDDECISION-26JUL-H25` are the same outcome, and together they are
$0.53 of the $1.12.

## Revive if

- another ~30 meetings pass and the fair-odds p-value for the out-of-sample
  record drops under 0.05, or
- a fee cut makes the 1-3c contracts worth fading (today the NO side at
  97-99c earns under 1c after fees).

Run: `python backtest.py` (pools both series; `python backtest.py KXFED` for
one). The first run fetches ~600 markets (about 8 minutes); `data/` is the cache.
