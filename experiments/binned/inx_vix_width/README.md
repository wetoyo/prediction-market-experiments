# inx_vix_width (binned 2026-12-12)

**Thesis:** Kalshi's daily S&P 500 range markets (`INX`, `INXD`, `KXINX`,
25-point brackets on the official 4pm close) might spread their probability
too wide or too narrow compared with what VIX implies. Price each bracket
with a lognormal of width `k * VIX / sqrt(252)` centred on the prior close,
and buy whichever side is cheap after spread and fees.

**Verdict: binned.** In sample the best setting made +6.1c per contract (not
significant, p = 0.17). Out of sample the same setting lost 6.6c per contract
(p = 0.79). The model's Brier score is about the same as the market mid's,
and the overnight spreads are too wide for that small an edge.

## Method

- Settled markets and hourly yes bid/ask candles from the `kalshi` vendor in
  wetoyo/vendors. Prior close `SP500` and `VIXCLS` from FRED (keyless).
- Decision time: the last hourly candle that ended by
  `max(market open + 2h, 05:30 UTC)` on the trading day, always before the
  9:30 ET open. The prior close and VIX close are known by then and overnight
  futures have moved little; the model uses no overnight information.
- Sampling: every 5th trading day, and only "between" brackets whose middle is
  within 1.25 sigma of the prior close, to keep the download to ~1,200
  markets. Only real two-sided quotes count, which leaves 126 days and
  514 brackets (2023-2026; the 2022 markets were mostly one-sided at that hour).
- 1 contract per signal on the side with the larger edge after fees, crossing
  the spread. `(k, theta)` chosen on days before 2025 (68 days) from a
  7 x 6 grid with at least 30 trades; 2025-2026 (58 days) is out of sample.
  Bootstrap over whole days (all brackets of a day settle on one close).

## Results

| | in-sample (2023-24) | out-of-sample (2025-26) |
|---|---|---|
| days / brackets scored | 68 / 207 | 58 / 307 |
| Brier, model (k = 0.9) | 0.1765 | 0.1059 |
| Brier, market mid | 0.1769 | 0.1086 |
| trades at k = 0.9, theta = 4c | 43 (30 days) | 21 (11 days) |
| P&L per contract after fees | +6.1c | **-6.6c** |
| bootstrap p (P&L <= 0) | 0.17 | 0.79 |

Out-of-sample calibration by bracket distance from the prior close (sigma units):

| distance | brackets | market mid | model | realised YES |
|---|---|---|---|---|
| 0-0.25 | 74 | 0.161 | 0.129 | 0.176 |
| 0.25-0.5 | 79 | 0.152 | 0.123 | 0.127 |
| 0.5-0.75 | 66 | 0.130 | 0.104 | 0.106 |
| 0.75-1.0 | 53 | 0.117 | 0.081 | 0.094 |
| 1.0-1.5 | 35 | 0.105 | 0.060 | 0.057 |

Mids sit above the realised rate away from the centre, but that's mostly the
overnight spread: at 1am ET a bracket often quotes several cents wide, so the
mid of a cheap bracket is biased up, and selling it at the bid gives that back.
The in-sample grid is noisy (neighbouring cells flip sign), which is what an
edge smaller than the spread looks like.

## Revive if

- the test can be run at a liquid hour (late morning) with intraday S&P
  futures or index data to centre the model, which this session didn't have, or
- spreads at the open tighten to 1-2c across the near-the-money brackets.

Run: `python backtest.py`. The first run fetches ~1,200 markets' candles
(about 25 minutes with Kalshi's rate limit); `data/` is the cache.
