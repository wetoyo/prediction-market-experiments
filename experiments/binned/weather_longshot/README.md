# weather_longshot

**Idea:** Kalshi's daily-high temperature brackets list six outcomes a day per city. At 10am local on
the day being measured, are some price bands mispriced enough for a taker trade to pay after the spread
and Kalshi's fee? Different from `weather_lock`, which trades only brackets the station's reports have
already decided; this one bets on the morning quote's calibration.

**Finding: a small longshot bias, too small to trade as a taker.** Cheap brackets win a bit less often
than their price says (1-5c: 1.6% won at a 2.7c average price in sample, 1.4% at 2.5c out of sample),
but after the half-spread and fee, buying NO on them makes only +0.2 to +0.4c per contract, and the
in-sample pick (NO at 5-10c, +0.4c, p = 0.34) lost 0.3c out of sample (p = 0.60). Binned 2026-12-12.

## Data

- `kalshi_history` vendor (wetoyo/vendors, public API, no key): every settled bracket of KXHIGHNY,
  KXHIGHCHI, KXHIGHMIA and KXHIGHAUS closing 2025-09-01 .. 2026-12-12: 11,230 brackets in 1,841
  events, 7,513 with a two-sided quote at entry (the rest had no bid or no ask then).
- Quote: yes bid/ask on the last hourly candle ending at 10:00 local time on the measured day.
- Open-Meteo (forecast history) is refused by this session's network, so no forecast model was added.

## Method

- Same harness as `sports_favorite` (`experiments/shared/kalshi_settled.py`): taker P&L per $1
  contract to settlement, YES at the ask or NO at 1 − bid, minus Kalshi's fee on a 100-contract order;
  spreads over 10c dropped. 20 candidates (10 bands × 2 sides) searched on brackets closed before
  2026-06-01, the best judged on later ones. The bootstrap resamples whole days.

## Results

| YES mid band | IS n | IS YES won (vs price) | IS P&L buy NO | OOS n | OOS YES won (vs price) | OOS P&L buy NO |
|---|---|---|---|---|---|---|
| 0.01-0.05 | 1036 | 0.016 (0.027) | +0.002 | 857 | 0.014 (0.025) | +0.004 |
| 0.05-0.10 | 632 | 0.051 (0.071) | **+0.004** | 356 | 0.062 (0.070) | **−0.003** |
| 0.10-0.20 | 657 | 0.129 (0.143) | −0.007 | 394 | 0.127 (0.144) | +0.001 |
| 0.20-0.35 | 720 | 0.253 (0.273) | −0.007 | 493 | 0.292 (0.269) | −0.046 |
| 0.35-0.50 | 713 | 0.415 (0.419) | −0.027 | 430 | 0.416 (0.420) | −0.023 |

Buying YES lost in every band with more than 100 brackets in both periods. Picked rule out of sample:
−0.003 per contract, 95% CI −0.030 to +0.022, p = 0.60.

## What could revive it

The bias on cheap brackets is real-looking and in the same direction in both periods (about 1c of
overpricing at 1-10c). A taker can't capture it, but a resting NO bid (maker) a cent inside the spread
might. That needs order-book and fill data this harness doesn't have.

Run: `VENDORS_PATH=<vendors checkout> python study.py` (cached data in `data/`, gitignored).
