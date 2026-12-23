# tnote_stale_quote (2026-12-14, research only)

**Thesis:** Kalshi's daily 10-year Treasury yield brackets (`KXTNOTED`, "10Y yield on
<date>", settled on Treasury's par yield = FRED `DGS10`) are quoted by a thin crowd and
lag the bond market during the day. Pricing each bracket off the live 10-year yield index
(^TNX) should find stale quotes.

**Verdict: promising, but the contract is gone.** Out of sample (Jul 2025 to Jul 2026), the
in-sample pick (2 pm ET quotes, any positive edge after fees) made **+4.7c per contract,
146 trades on 64 days, event-bootstrap p 0.012**, and 16 of the 24 hour/edge cells were
positive with p < 0.05. A placebo that knows only yesterday's close loses 17.7c per
contract on the same cell, so the edge is the intraday information, not a general bracket
bias. But in sample (Jul 2024 to Jun 2025) the same cell made only +1.2c (p 0.25), and
Kalshi stopped listing `KXTNOTED` after 2026-07-01. Its successor, the hourly
`KX10YRRATEH` series, is the thing to test next.

## Data and method

- `fetch.py`: every settled `KXTNOTED` market since 2024-07-23 (when Yahoo's 60-minute
  ^TNX history starts) and its whole-life hourly candles (yes bid/ask closes) through the
  `kalshi_history` vendor in wetoyo/vendors. 379 events; 200 days have both quotes and a
  clean ^TNX/DGS10 history for the day before (90 in sample, 110 out of sample).
- `backtest.py` also downloads Yahoo's 60-minute ^TNX bars and FRED `DGS10`.
- Bracket bounds from Kalshi's strikes: `between` covers floor..cap inclusive at 0.01,
  `greater` is above floor, `less` below cap. The winning bracket contained `DGS10` on
  every day (0 mismatches).
- Model at quote hour H (10:00 to 15:00 ET): settle ~ Normal(TNX + basis, sigma_H).
  - TNX is the close of the bar that ended at (H-1):20, 40 minutes *older* than the Kalshi
    quote (candles end on the hour), so the model is handicapped, never ahead.
  - basis = yesterday's DGS10 minus yesterday's last ^TNX close.
  - sigma_H = in-sample standard deviation of the miss: 3.4 bp at 10:00 falling to 1.5 bp at 15:00.
- Trades cross the spread (YES at the ask, NO at 1 - bid; only books with bid >= 1c and
  ask <= 99c), pay Kalshi's taker fee, and are held to settlement. Hour (6 choices) and
  minimum edge (0, 2, 5, 10c) picked in sample by total P&L with >= 50 trades.
- P-values resample whole days (brackets of one day settle on one number).

## Results

| | in sample (90 days) | out of sample (110 days) |
|---|---|---|
| pick: 14:00, edge > 0 | 291 trades, +1.2c, p 0.25 | **146 trades, +4.7c, hit 89%, p 0.012** |
| placebo: same rule, yesterday's close only | 240, -6.1c | 105, -17.7c |

- Out of sample, the pick was mostly NO on brackets the yield had moved away from
  (127 of 146 trades, entry price median 95c, +4.5c each); 19 YES trades made +5.8c.
- Brier score out of sample, books <= 10c wide: model 0.009 vs Kalshi mid 0.016 at 14:00,
  0.004 vs 0.009 at 15:00; about level at 10:00 to 13:00.

## Caveats

- In sample the edge was small or negative at most hours; all of the strength is in the
  last year. Kalshi books may simply have got staler as the series wound down.
- Hourly candle closes say nothing about size; these books were thin.
- Buying NO at 95c risks 95c to make 5c; one 4 bp jump in the last hour erases ~19 wins.
- The series no longer lists markets, so none of this can be traded as tested.

## Next step

Rerun the same model on `KX10YRRATEH` (hourly 10-year yield markets, listing now) once
its settlement source is checked against ^TNX, ideally with minute candles so the model
isn't 40 minutes behind.

Files: `fetch.py`, `backtest.py`, `run_output.txt`, `results/summary.json`.
