# sports_favorite

**Idea:** sports betting markets often show a favourite-longshot bias (longshots overpriced, favourites
underpriced). Check whether Kalshi's game-winner markets (NBA, NHL, NFL, MLB) show one in the pre-game
quote, and whether a taker trade in any price band clears the spread and Kalshi's fee.

**Finding: no.** The pre-game quotes are well calibrated in every band with enough games, and no band
clears costs. Buying every favourite loses 3.1c per contract, every underdog 1.3c. The best in-sample
band (YES at 10-20c, +2.2c, p = 0.26, not significant even in sample) made +1.0c out of sample on 33
games (p = 0.43). Binned 2026-12-12.

## Data

- `kalshi_history` vendor (wetoyo/vendors, public API, no key): every settled market of KXNBAGAME,
  KXNHLGAME, KXNFLGAME and KXMLBGAME, 2025-04-16 to 2026-12-12. One market per game (the two team
  markets are near-complements): 9,231 games, 9,186 with a two-sided quote. MLB 4,664, NHL 2,089, NBA
  1,866, NFL 567.
- Quote: yes bid/ask on the last hourly candle ending 4 hours before the market closed. Games settle
  minutes after the end and run 2.5-3.5 hours, so this is shortly before the start. Median spread 1c.

## Method

- Taker P&L per $1 contract held to settlement: YES at the ask, or NO at 1 − bid, minus Kalshi's fee
  ceil(0.07·C·P·(1−P)) on a 100-contract order (`experiments/shared/kalshi_settled.py`).
- Markets with no bid, no ask, or a spread over 10c are dropped.
- 10 price bands × 2 sides = 20 candidates. The best by mean P&L on markets closed before 2026-06-01
  (min 100 trades) is picked and judged only on later markets. CIs and p-values bootstrap whole days.

## Results (in-sample, markets closed 2025-04 .. 2026-05)

| YES mid band | Games | Mean mid | YES won | P&L buy YES | P&L buy NO |
|---|---|---|---|---|---|
| 0.10-0.20 | 115 | 0.154 | 0.191 | +0.022 | −0.051 |
| 0.20-0.35 | 585 | 0.293 | 0.291 | −0.022 | −0.018 |
| 0.35-0.50 | 2359 | 0.435 | 0.464 | +0.006 | −0.051 |
| 0.50-0.65 | 2439 | 0.565 | 0.554 | −0.034 | −0.012 |
| 0.65-0.80 | 597 | 0.708 | 0.692 | −0.036 | −0.004 |
| 0.80-0.90 | 183 | 0.849 | 0.858 | −0.006 | −0.023 |

Out of sample (2026-06 .. 2026-12), the picked rule (buy YES at 10-20c): 33 games, +0.010 per contract,
95% CI −0.110 to +0.153, p = 0.43. The out-of-sample band table is in `run_output.txt`; every band with
more than 50 games is negative on both sides.

## Why

Kalshi's game markets track the sportsbooks closely, so the pre-game price is already the de-vigged
consensus. A taker pays about 0.5c of half-spread and 1.5-1.75c of fee near 50c, and there is no
mispricing that large to pay for it.

## What could revive it

Maker fills instead of taker (the half-spread earned instead of paid, and Kalshi's maker fee is
below its taker fee where it applies), or a model with information the book doesn't have (injury news timing, live-game
state). Neither is tested here.

Run: `VENDORS_PATH=<vendors checkout> python study.py` (cached data in `data/`, gitignored).
