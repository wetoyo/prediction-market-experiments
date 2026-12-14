# fed_cross_venue (2026-12-14, research only)

**Thesis:** Kalshi (`KXFEDDECISION`) and Polymarket ("Fed decision in <month>") price the
same FOMC outcomes. When they disagree, either a pair of trades locks a profit, or one
venue is late and the other tells you where it is going.

**Verdict: weak, worth a paper watch, not live.** Polymarket leads Kalshi on Fed odds:
when the two differ by 1c or more, Kalshi closes 0.8c of the gap by the next day while
Polymarket drifts 0.2c the other way, and Polymarket's price is closer to the outcome
(in-sample p 0.008, out-of-sample p 0.14). Buying on Kalshi toward Polymarket's price made
+7.8c per contract out of sample (47 trades, 8 meetings), but a control that bought every
Kalshi favourite on the same days made +5.4c, so most of that is the favourites winning
in 2025-26, and 8 meetings is far too few to tell. Locked two-venue pairs exist on paper
(median 0.5c, at most 3.3c per pair) but hinge on Polymarket fills I can't observe.

## Data and method

- 22 meetings with markets on both venues, May 2024 to Dec 2026 (`fetch.py`).
  - Kalshi: settled `KXFEDDECISION` / `FEDDECISION` markets and hourly candles (yes bid/ask)
    for the 30 days before each decision, via the `kalshi_history` vendor in wetoyo/vendors.
  - Polymarket: the per-meeting events from Gamma (tags `fed-rates`, `fomc`) and daily YES
    prices from data-api v2 (`polymarket_history` vendor). Hourly history only exists for
    the newest markets, so every meeting uses daily points.
- Outcomes matched by name: no change = `H0`, 25 bp cut = `C25`, 50+ bp cut = `C26`,
  25 bp hike = `H25`, 50+ bp hike = `H26`. Polymarket's older "25+ bps increase" (both hikes)
  and meetings that also list "75+ bps decrease" (where "50 bps" isn't "50+") are left out.
  Both venues resolved every matched outcome the same way.
- Timing: Polymarket's point stamped 00:00 UTC against Kalshi's quote at 01:00 UTC, so
  the Kalshi quote is never older than the Polymarket price. 1,981 market-day snapshots.
- Costs: Kalshi trades cross the spread (median 1.0c wide) and pay the taker fee
  `0.07 * p * (1 - p)`. Polymarket has no bid/ask history, so a taker is assumed to pay
  0.5c over its price, with no fee.
- Rules, each held to settlement:
  - `locked`: Kalshi YES + Polymarket NO (or the reverse) when the pair costs under
    $1 - `g` after fees.
  - `kalshi_follow`: on Kalshi only, buy YES at the ask when Polymarket is more than
    `g` above it after fees, or NO at 1 - bid when Polymarket is more than `g` below.
  - `poly_follow`: the mirror image on Polymarket, toward Kalshi's mid.
- `g` from {0, 1, 2, 4, 6}c, picked on the 11 meetings before 2025-09-01; the 11 later
  meetings are out of sample. P-values resample whole meetings.

## Results

| rule | in-sample (11 meetings) | out-of-sample (11 meetings) |
|---|---|---|
| `kalshi_follow`, g = 1c | 92 trades, +8.2c, hit 63%, p 0.04 | 47 trades (8 meetings), +7.8c, hit 96%, p < 0.001 |
| control: every Kalshi favourite at the ask | 295, -0.05c, p 0.47 | 311, +5.4c, p 0.03 |
| `poly_follow`, g = 0 | 496, -3.3c, p 0.98 | 580, -2.3c, p 0.85 |
| `locked`, g = 1c | 49 pairs, +1.7c each | 12 pairs, +1.6c each |

- Gap between venues: median 0.65c, 90th percentile 2.0c, 99th 4.0c.
- Brier score on each outcome's last snapshot: Kalshi mid 0.0085, Polymarket 0.0077.
- Where they differ by >= 1c, Brier(Kalshi) - Brier(Polymarket) = +0.0035 in sample
  (p 0.008) and +0.0013 out of sample (p 0.14).

## Why it isn't a trade yet

- The out-of-sample bootstrap p is tiny only because 45 of 47 trades won; one Fed surprise
  against a 95c favourite costs ~19 wins. With 8 meetings the honest p is far larger.
- The control shows that buying Kalshi favourites in general paid in 2025-26; the
  Polymarket signal adds about 2c on top of that out of sample.
- The locked pairs and the 01:00 UTC Kalshi quotes say nothing about size. Overnight
  Kalshi books are thin.

## What would change the verdict

A forward paper log of both books (depth on both sides) at several times of day through
the next 6-8 meetings. If Kalshi still lags Polymarket by 1c+ with size behind it, the
`kalshi_follow` rule is the one to try.

Files: `fetch.py` (download), `backtest.py` (analysis), `run_output.txt`, `results/summary.json`.
