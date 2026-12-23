# dutch_book (binned 2026-12-14)

**Thesis:** in a Kalshi event whose markets cover every outcome exactly once (temperature
brackets, yield brackets, the five Fed-decision outcomes), buying YES on all of them pays
exactly $1 and buying NO on all pays $(n - 1). If the asks sum to less than $1, or the bids
to more than $1, after fees, the set locks a profit with no view on the outcome.

**Verdict: binned.** It happens, but rarely, for pennies, and it is gone within the hour.
NYC temperature sets showed a locked profit in 0.9% of complete hours (141 of 849 days),
median 0.6c per set, and only 9% of openings were still there an hour later. Taking the
first opening every day would have made $1.34 per one-contract set over 2.4 years, on
about $5 of capital per set, before knowing whether any size sat at those prices. 10-year
yield sets: 2 openings in 180 days. Fed decisions: none in 17 meetings.

## Data and method

- Settled events and the whole-life hourly candles (yes bid/ask close) of every market in
  them, through the `kalshi_history` vendor in wetoyo/vendors:
  - `KXHIGHNY` (NYC daily high, whole-degree brackets), Jul 2024 to Dec 2026, `fetch.py` here;
  - `KXTNOTED` (10-year yield brackets), Jul 2024 to Jul 2026, from `../../tnote_stale_quote`;
  - Fed decisions (`KXFEDDECISION`), last 30 days before 22 meetings, from `../../fed_cross_venue`.
- A set counts only at hours where the quoted markets provably partition the outcome
  space: brackets contiguous from -inf to +inf (from Kalshi's strikes), or all five Fed
  outcomes present.
- Each candle close is the book at the end of the hour, so every leg is read at the same
  instant. A missing ask counts as $1 and a missing bid as $0.
- `all_yes` locks `1 - sum(ask) - fees`; `all_no` locks `sum(bid) - 1 - fees`. Fee is
  Kalshi's taker fee, `0.07 * p * (1 - p)` per contract, rounded up per 100-contract order.
- No parameters, so no in/out-of-sample split: a lock is riskless if filled, and the
  question is only how often and how large.

## Results

| series | events | complete hours | median sum asks / bids | hours with a lock | median / p90 lock | still open 1h later |
|---|---|---|---|---|---|---|
| KXHIGHNY | 849 | 23,004 | 1.09 / 0.98 | 205 (0.89%), 141 events, 198 of them `all_no` | 0.58c / 2.44c | 8.8% |
| KXTNOTED | 180 | 1,306 | 1.58 / 0.71 | 2 (0.15%) | 0.8c | 0% |
| Fed decision | 17 | 6,713 | 1.04 / 0.99 | 0 | - | - |

The normal state is the opposite of a dutch book: asks sum to 4-58c over $1 and bids to
1-29c under it, which is the market makers' margin.

## Why binned

- The `all_no` lock means hitting every YES bid at once. Hourly candles show the best
  price but not the size behind it, and one leg filling without the others is a naked bet.
- 91% of openings vanish within the hour, so catching them needs a live book watcher,
  not a backtest rule, for well under a cent per contract.

Files: `fetch.py`, `backtest.py`, `run_output.txt`, `results/summary.json`.
