# mention_persistence (binned 2026-12-17)

**Thesis:** Kalshi lists "will <company> say <word> on its earnings call?"
every quarter, mostly with the same words. A word said on the last call is
likely to be said again. If the book doesn't lean on that enough, last
quarter's result for the same company and word should predict the settlement
beyond the price the day before the call.

**Verdict: binned.** Last quarter's result is already in the price. Out of
sample, words said last time settle 0.8c better against their price than
words that weren't (95% CI −2.4c to +3.9c). The in-sample pick (NO at 30-70c
on words not said last time) made +1.1c a contract out of sample (319
trades, p = 0.33), below a placebo that takes last quarter's result from a
random other word (+1.4c).

## Method

- Markets: every settled `KXEARNINGSMENTION*` market, 7,991 markets in 575
  calls of 175 companies (2025-2026). Words are matched across calls after
  lower-casing and stripping punctuation.
- Entry: the day before the call (24h before the event's last close; see
  `shared/mention_markets.py`). 568 calls had no market closed by then;
  6,742 markets had a two-sided quote with a spread of 10c or less.
- Signal: the same company's and word's result in the most recent earlier
  call (settled months before entry). 3,788 quoted markets have one.
- Trades: taker, crossing the spread, Kalshi fee on 100-lot orders. Split:
  calls ending before 2026-06-01 in sample (2,789 markets), after it out of
  sample (3,953).
- Tests: settlement minus mid by last quarter's result, with an
  event-clustered bootstrap of the difference; 8 trading rules (YES when said
  last time / NO when not, × 4 price bands) picked in sample; a placebo with
  last quarter's result taken from a random other word of the same company's
  previous call.

## Results

| | in sample | out of sample |
|---|---|---|
| settlement − mid, said last call | −3.7c (751) | −2.8c (1,392) |
| settlement − mid, not said last call | −5.6c (468) | −3.5c (1,177) |
| settlement − mid, new word | −3.5c (1,570) | −0.2c (1,384) |
| difference said − not said | +1.9c (CI −3.5 to +7.1) | **+0.8c (CI −2.4 to +3.9)** |
| NO at 30-70c when not said (picked) | +3.8c, 230 trades (p 0.11) | **+1.1c, 319 trades (p 0.33)** |
| buy YES when said last call | −6.5c | −5.5c |
| placebo for the picked rule | | +1.4c; 60% of draws beat the real rule |

- As in the other mention markets, YES runs a few cents rich on every kind
  of word, but crossing the spread for NO plus the fee leaves at most 1-2c,
  and none of it is significant.

Run: `VENDORS_PATH=<vendors checkout> python backtest.py` (needs the
`kalshi_history` vendor, vendors PR 1; the first run downloads about 7,900
candle series, roughly 40 minutes). Output: `run_output.txt`,
`results/summary.json`.

## Caveats

- Only about four quarters of calls, so most words have one or two earlier
  results; a longer history might separate habitual words better.
- Word matching is literal; a word listed with a different spelling counts
  as new.

## Revive if

A transcript source (the previous call's text, not just Kalshi's own list)
gives a richer prior, such as how often the word was said or whether it was
in the prepared remarks.
