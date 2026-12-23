# inx15m_carryover (2026-12-15, binned)

**Thesis:** in Kalshi's 15-minute S&P 500 up/down markets (`KXINX15M`, YES if the index ends the
window at or above where it started), the direction of the previous 15 minutes carries into the
next one (momentum or reversal), and the price at the window's open doesn't reflect it.

**Verdict: binned.** In sample there was no carryover at all: the up-rate after an up window and
after a down window were both 45.3% (corr −0.04, 298 windows). The model therefore collapsed to
the in-sample base rate, which only fades YES slightly. Trading it:

| | in sample (Nov 5 to Nov 21) | out of sample (Nov 24 to Dec 14) |
|---|---|---|
| pick: quote 1 min in, edge > 1c | 219 trades, +1.1c, p 0.35 | 267 trades, **−0.5c, p 0.61** |
| permutation (shuffled previous sign) | | mean −1.3c, p 0.27 |

Out of sample there *was* a reversal (up-rate 40% after up, 52% after down, 324 windows), but it
wasn't there in sample, so it's noise until more history says otherwise. The Kalshi mid one
minute into the window already beats a no-information 50/50 on Brier (0.228 vs 0.249), so the
book moves with the index from the first minute.

## Data and method

- `fetch.py`: all 649 settled `KXINX15M` markets (Nov 5 to Dec 14, 27 trading days, median 28k
  contracts per window) and their one-minute candles through the `kalshi_history` vendor's
  `batch_candlesticks`.
- The previous window's return is ln(settle / strike) of the previous market, which ends when
  the next opens, so it is public at the open. No outside data needed.
- Model: in-sample up-rate after up / after down, shrunk halfway to the overall rate. Quote k
  minutes in (k = 1, 2, 3), cross the spread, 0.07 taker fee, held to settlement. Offset and
  minimum edge picked in sample; p-values resample trading days.

## Caveats

27 days is short and all of it a falling market (overall up-rate 46%).

Files: `fetch.py`, `backtest.py`, `run_output.txt`, `results/summary.json`.
