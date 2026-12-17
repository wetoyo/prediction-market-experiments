# mention_longshot (binned 2026-12-17)

**Thesis:** Kalshi's "what will X say?" markets are a retail favourite, and
buyers like cheap YES tickets on a word. If cheap YES contracts are
overpriced, buying NO on them should pay after the taker fee.

**Verdict: binned.** YES is overpriced: buying YES loses 1-14c a contract
in every price band, in and out of sample. But the NO side's ask,
plus the fee, takes nearly all of that. The in-sample pick (NO at a 50-65c
mid) made +0.7c a contract out of sample (218 trades, p = 0.41), and the
stated rule (NO under 20c) made +0.2c (p = 0.46).

## Method

- Markets: every settled market in Kalshi's Mentions category except
  earnings calls (those are in `../mention_persistence`): 80,551 markets in
  3,849 events, 2025-01 to 2026-12, from 300+ series (Trump speeches, press
  briefings, sports broadcasts, TV shows, politicians).
- Entry, per event (`shared/mention_markets.py`): the day before the event's
  last close for markets listed early, one hour after listing for markets
  listed the same day. A market settles YES the moment the word is said, so
  its own close time leaks the outcome and is never used. Events where any
  market had already closed by the entry are dropped (3,709 of 3,849 left).
- Sample: 450 of those events at random (seed 0), 8,890 markets. 4,153 had a
  two-sided quote with a spread of 10c or less at the entry; same-day
  speech markets are often wide (median spread 7c).
- Trades: taker, crossing the spread, Kalshi fee ceil(0.07 × P × (1 − P)) on
  100-lot orders. Split: events ending before 2026-06-01 in sample.
- Test: the repo's `pick_and_test` searches 10 mid bands × {YES, NO} in
  sample and reports the winner out of sample, with an event-clustered
  bootstrap. The hypothesis as first stated (NO on every mid under 20c) is
  also reported, fixed in advance, by series family.

## Results (P&L per contract after spread and fee)

| | in sample (to 2026-05) | out of sample (2026-06 to 12) |
|---|---|---|
| events / markets quoted | 224 / 2,466 | 131 / 1,687 |
| buy YES, all bands | −3c to −10c in every band | −1c to −14c in every band |
| NO on 50-65c mid (picked in sample) | +2.8c, 425 trades (p 0.17) | **+0.7c, 218 trades (p 0.41)** |
| NO on mid < 20c (stated rule) | −0.1c, 419 trades | +0.2c, 394 trades (p 0.46) |
| same, Trump speeches only | +2.8c, 57 trades (p 0.22) | +4.0c, 104 trades (CI −0.0 to +6.7c) |

- The YES rate sits 1-10 points below the mid in all but one band (65-80c),
  so the bias is real. It is about as big as what a taker pays to cross the spread and the
  fee, so neither side clears costs reliably.
- The one cell that looks good is NO on cheap Trump-speech words (+2.8c in
  sample, +4.0c out of sample). It is one of three families checked after
  the fact, on 57 and 104 trades from a sample of events, so it is a lead
  for a retest on every Trump event, not a result.

Run: `VENDORS_PATH=<vendors checkout> python backtest.py` (needs the
`kalshi_history` vendor, vendors PR 1; the first run downloads about 9,000
candle series, roughly 45 minutes). Output: `run_output.txt`,
`results/summary.json`.

## Caveats

- Using the event's last close as its scheduled end assumes the schedule was
  known at entry. That is true for broadcasts and calls; for speeches the end
  can run late, which moves the entry, not the outcome.
- Hourly candles: the quote is the last hourly close before entry, not the
  live book. Spreads on thin same-day markets can be wider than the candle shows.

## Revive if

Testing resting NO bids (maker, no fee, no spread) needs order-book or trade
data that the public candles don't give. That, or the Trump-speech subset on
the full set of events, is the next step.
