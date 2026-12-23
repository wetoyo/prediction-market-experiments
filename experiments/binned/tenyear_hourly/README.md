# tenyear_hourly (2026-12-15, binned)

**Thesis:** retest of `tnote_stale_quote` (2026-12-14, open PR), which found +4.7c/contract
out of sample pricing Kalshi's daily 10-year yield brackets off the live 10-year yield, on the
series that replaced them: `KX10YRRATEH`, "10Y yield above X at the top of the hour?", settled
on Pyth's 10Y UST feed, strikes 1 bp apart.

**Verdict: binned, and not tradeable anyway.**
- Almost nobody trades it: 545 hourly events since 2026-10-09 carried 230k contracts in all,
  the median event traded **zero** contracts, and only 9.7% of strikes ever traded. Two-sided
  books (bid ≥ 1c, ask ≤ 99c) existed for 21% of strike-minutes, with a median spread of 14c.
- The quotes beat our model. Pricing off 10-year note futures (ZN=F, 5-minute bars, 1 to 6
  minutes stale) loses money in every cell, in and out of sample:

| | in sample (Oct 9 to Nov 24) | out of sample (Nov 25 to Dec 14) |
|---|---|---|
| pick: 45 min before, edge > 10c | 172 trades, −13.3c, p 1.00 | 92 trades, −4.2c, p 0.71 |
| placebo: opening value only | 226 trades, −13.2c | 119 trades, −12.2c |

The market makers quote off the Pyth feed itself, which futures explain only partly (hourly
yield change on ZN change: R² 0.76). The settlement source (hermes / benchmarks.pyth.network)
is refused by this environment's network, so a test with the feed itself wasn't possible.

## Data and method

- `fetch.py`: every settled `KX10YRRATEH` market (live tier) and its one-minute candles through
  the `kalshi_history` vendor's `batch_candlesticks`; Yahoo ZN=F 5-minute bars (60 days).
- Each market opens one hour before its settle time, when the previous event settles, so the
  opening value Y_open is public. Model at k = 45/30/15/5 minutes before the hour:
  Y_ref = Y_open + b·(ZN now − ZN at open), b fitted in sample (−0.132 %/point);
  Y_T ~ Normal(Y_ref, sigma_k), sigma_k from in-sample misses (0.9 to 1.6 bp).
- Same taker rules, fee, in-sample pick and day-clustered p-values as the other studies.

## If revisited

Only with the Pyth feed itself (minute history) and only if volume shows up; the 15-minute
sibling `KX10YRRATE15M` likely has the same problem.

Files: `fetch.py`, `backtest.py`, `run_output.txt`, `results/summary.json`.
