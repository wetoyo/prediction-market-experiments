# cpi_gas_nowcast (binned 2026-12-12)

**Thesis:** headline CPI month-over-month swings with gasoline, and retail
gas prices (EIA weekly, FRED `GASREGW`) are public weeks before the CPI
release. A simple nowcast from gas plus the lagged core trend might price
Kalshi's monthly CPI markets (`KXCPI`: "will CPI rise more than X%?") better
than the book does the evening before the release.

**Verdict: binned.** The market's prices are clearly better forecasts than
the nowcast (Brier 0.098 vs 0.134 out of sample). Trading the disagreements
made a small, insignificant profit out of sample (+1.3c per contract,
p = 0.40) after losing in sample.

## Method

- Nowcast, fitted on FRED data for 1991-2019 only (before any Kalshi CPI
  market existed):
  `headline_mom = 0.096 + 0.501 * core_mom_avg(t-1..t-3) + 0.042 * gas_change_deseasonalized`,
  residual sigma 0.135pp, R² 0.72. Gas change is the monthly average of
  `GASREGW` vs the prior month, minus that calendar month's 1991-2019 average.
  This sigma is what makes the model too sure of itself (see below).
- Each market pays YES if the published one-decimal change is above the
  strike, i.e. if the unrounded change is >= strike + 0.05.
  P(YES) = 1 - Phi((strike + 0.05 - mu) / sigma).
- Book: the last hourly candle that ended at least 2 hours before the 8:30 ET
  release, through the `kalshi` vendor in wetoyo/vendors. Only two-sided
  quotes. 48 releases, 197 markets.
- Trade the side with the larger edge after fees if it beats `theta`,
  crossing the spread, 1 contract. `theta` chosen on releases before 2025
  (24 releases) from 6 values with at least 10 trades; 2025-2026 (23 releases)
  is out of sample. Event-clustered bootstrap p-value (all strikes of one
  release settle on one number).

## Results

| | in-sample (2021-24) | out-of-sample (2025-26) |
|---|---|---|
| releases / markets scored | 24 / 105 | 23 / 92 |
| Brier, nowcast | 0.137 | 0.134 |
| Brier, market mid | **0.095** | **0.098** |
| trades at theta = 0.08 | 51 | 51 |
| P&L per contract, after fees | -0.5c | +1.3c |
| bootstrap p (P&L <= 0) | 0.52 | 0.40 |

Out of sample, every theta from 0 to 0.16 made between +1.0c and +4.6c per
contract, none with p under 0.26. The nowcast's point error against the
first print was 0.094pp MAE over 47 releases. The market likely prices the
same public gas data plus richer nowcasts (an inference, not tested here).

## Caveats

- FRED's keyless CSV is the current vintage, so lagged core inputs include
  later seasonal-factor revisions. Outcomes come from Kalshi's own settlement.
- Older `CPI-` markets (2021-2022) mostly had no two-sided quote 2 hours
  before release and drop out.

## Revive if

A better public nowcast input becomes available offline (e.g. the Cleveland
Fed inflation nowcast history, which this session couldn't reach), and it
beats the market's Brier score in sample first.

Run: `python backtest.py` (first run fetches ~550 markets, about 5 minutes).
