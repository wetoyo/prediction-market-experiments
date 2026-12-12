# politics_longshot

**Idea:** cheap contracts in political markets ("will X happen", "will Y say Z") are often called
overpriced because people like buying lottery tickets. Check, on Kalshi's busiest politics series,
whether buying NO on cheap contracts (or YES in any other band) a day after listing pays after the
spread and Kalshi's fee.

**Finding: no.** In sample, NO on 1-5c contracts looked perfect: none of 109 resolved YES, +1.4c per
contract after fees (bootstrap p < 0.001 by event). Out of sample it lost 1.7c per contract on 200
markets (7 resolved YES; p = 0.91). The in-sample result was 35 events with no surprise, not a bias.
Binned 2026-12-12.

## Data

- `kalshi_history` vendor (wetoyo/vendors, public API, no key). The 60 Politics series with the most
  volume as Kalshi listed them on 2026-12-12 (`data/series.csv`), every settled market in them, at
  most the 150 most recent per series: 1,985 markets, 1,358 with a two-sided quote, 261 events, 55
  series. Topics: approval ratings, Truth Social and mention markets, executive orders, cabinet
  departures, shutdowns, nominations.
- Quote: yes bid/ask on the last hourly candle ending 24 hours after the market opened. That time is
  known when the market lists. "N days before close" would leak, because many of these close early
  when the event happens.

## Method

- Same as `sports_favorite`: taker P&L per $1 contract held to settlement, YES at the ask or NO at
  1 − bid, minus Kalshi's fee on a 100-contract order; quotes with a spread over 10c dropped. 20
  candidates (10 bands × 2 sides) searched on markets closed before 2026-06-01, the best judged on later
  ones. Brackets of one event aren't independent, so the bootstrap resamples whole events.

## Results

| YES mid band | IS markets | IS YES won (vs price) | IS P&L buy NO | OOS markets | OOS YES won (vs price) | OOS P&L buy NO |
|---|---|---|---|---|---|---|
| 0.01-0.05 | 109 | 0.000 (0.030) | **+0.014** | 200 | 0.035 (0.027) | **−0.017** |
| 0.05-0.10 | 83 | 0.060 (0.072) | −0.014 | 141 | 0.085 (0.072) | −0.030 |
| 0.10-0.20 | 97 | 0.175 (0.140) | −0.065 | 158 | 0.108 (0.144) | +0.015 |
| 0.20-0.35 | 83 | 0.289 (0.257) | −0.066 | 121 | 0.240 (0.252) | −0.015 |

Picked rule out of sample: −0.017 per contract, 95% CI −0.044 to +0.005, p = 0.91. Mid-priced bands
swing by 10-20c between the two periods on 30-60 markets each, which is noise from a few events, not a
pattern; `run_output.txt` has both full tables.

## Why

Cheap politics contracts here were priced about right (3.5% won at a 2.7% average price out of sample),
and selling them earns at most a few tenths of a cent before a fee of about 0.2c and a half-spread of
0.5c. One surprise per few dozen contracts wipes that out.

## What could revive it

Resting maker orders on the NO side, which earn the spread instead of paying it, or restricting to
markets whose outcome is mechanically near-impossible by the deadline (like `weather_lock` does for
temperature). Neither is tested here.

Run: `VENDORS_PATH=<vendors checkout> python study.py` (cached data in `data/`, gitignored).
