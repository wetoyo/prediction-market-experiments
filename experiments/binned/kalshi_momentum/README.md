# kalshi_momentum (binned 2026-12-13)

**Idea.** Prediction-market traders may under-react to news, so a recent price
move keeps going (momentum), or over-react, so it snaps back (reversal). Test:
does a market's 2-day price move predict its outcome beyond the current price?

**Verdict: binned.** The move carries no reliable information. The slope of
(outcome − price) on the move is 0.48 in sample (95% CI −0.05 to 1.10) and 0.10
out of sample (CI −0.21 to 0.39). The in-sample pick, momentum on moves of 5c or
more, lost 2.7c per contract out of sample after spread and fee (p 0.76).

## Data

- Settled markets and hourly yes bid/ask candles from the `kalshi_history` vendor
  in wetoyo/vendors (public API, no key), through `shared/kalshi_settled.py`.
- The 12 most-traded non-daily series in each of six categories (Politics,
  Economics, Entertainment, Companies, World, Science and Technology), up to 60
  most recent settled markets per series.
- 1,116 markets with a two-sided quote at both snapshots (spread ≤ 10c): 361 in
  sample (closing before 2026-04-01), 755 out of sample, on 143 events and 59 series.

## Method

- Snapshots are timed from the listing: mid at open+24h and open+72h,
  `move = mid(open+72h) − mid(open+24h)`. The trade enters at open+72h (YES at the
  ask, NO at 1 − bid, Kalshi taker fee) and holds to settlement.
- Timing from the listing, not the close, matters: almost every market here can
  close early when its event happens. A first version timed from the close (and
  kept only the 38 markets that can't close early) is not used; entries timed
  from a close that depends on the outcome would sit just before the news.
- Grid fixed before the run: |move| ≥ 5c or 10c, trade with the move (momentum) or
  against it (reversal). The best of the four in sample is judged out of sample.
  None reached the intended minimum of 100 in-sample trades (5c: 91 trades on 26
  events), so the pick fell back to the best of all four, which `results.json`
  flags.
- Significance: event-clustered bootstrap (markets of one event aren't independent).

## Results (P&L per $1 contract after spread and fee)

| rule | in sample | out of sample | OOS 95% CI | OOS p |
|---|---|---|---|---|
| **momentum, ≥ 5c (pick)** | +6.3c (n 91, p 0.14) | **−2.7c (n 276)** | −9.9c to +4.8c | 0.76 |
| reversal, ≥ 5c | −12.4c | −1.8c | −9.1c to +5.5c | 0.69 |
| momentum, ≥ 10c | +5.3c | +1.0c (n 183) | −9.3c to +10.2c | 0.42 |
| reversal, ≥ 10c | −11.8c | −5.7c | −14.9c to +4.6c | 0.88 |

Out of sample by category, the pick made money only on Economics (+15c on 74
trades, a handful of events) and lost on the rest.

## Caveats

- The sample is small in events (143), so the confidence intervals are wide: a
  momentum effect of a few cents can't be ruled out, but nothing here supports it.
- Series were chosen by today's all-time volume, which slightly favours series
  that were active recently.

Run: `VENDORS_PATH=<vendors checkout with kalshi_history> python study.py`
(output in `run_output.txt`, numbers in `results.json`; data cached in `data/`).
