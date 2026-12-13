# gas_passthrough (binned 2026-12-13)

**Idea.** Pump prices follow wholesale gasoline with a lag of one to three
weeks. If Kalshi's AAA national-average gas markets (weekly `KXAAAGASW`,
monthly `KXAAAGASM`) anchor on today's pump price, a recent wholesale move
should predict where the AAA price settles relative to the market's own median.

**Verdict: binned.** Across all 64-67 usable events the wholesale signal does
not predict the settlement's distance from the market median (48h entry: slope
-0.011 $/$, t -1.9, the wrong sign; 96h: slope 0.002, t 0.1). Trading a model
built on it loses 4c per contract out of sample after fees (p 0.83-0.87).

## Data

- Settled markets and hourly yes bid/ask candles from the `kalshi_history`
  vendor in wetoyo/vendors (public API, no key), through `shared/kalshi_settled.py`.
- NY Harbor conventional gasoline spot, FRED `DGASNYH` (keyless CSV).
- 184 events from 2023-10 to 2026-12. Only events with 4 or more strikes are used
  (older events listed 1-3 strikes, too few to read a median): 64 events usable
  at the 48h entry and 67 at 96h, most of them from 2026.

## Method

For each event:

- **Settlement price**: the strikes are "strictly greater than" levels, so the AAA
  price lies between the highest YES strike and the lowest NO strike; the midpoint
  is used (strike spacing is 0.2-2c near the money in 2026).
- **Market median**: the strike where the YES mid (monotone-cleaned) crosses 50c,
  linearly interpolated, from the last hourly candle ending 48h or 96h before close.
- **Signal**: 14-day change in `DGASNYH`, using observations dated at least 3 days
  before entry (FRED posts EIA spot prices with a few days' delay).
- **Model**: settle = median + b * signal + Normal(0, sigma), with b and sigma fit
  on in-sample events (closing before 2025-07-01). Buy every strike where the model
  beats the touch by 3c after the taker fee (YES at the ask, NO at 1 - bid), hold to
  settlement. A b = 0 version tests the model's width alone.
- Significance: event-clustered bootstrap of mean P&L per contract.

Grids fixed before the run: entry 48h or 96h before close, edge 3c, 14-day signal.

## Results

| entry | events IS / OOS | IS slope (t) | full-sample slope (t) | OOS trades | OOS P&L per contract | 95% CI | p |
|---|---|---|---|---|---|---|---|
| 48h | 7 / 57 | 0.051 (0.77) | -0.011 (-1.92) | 214 on 54 events | -4.1c | -12.2c to +4.8c | 0.83 |
| 96h | 10 / 57 | 0.047 (0.72) | 0.002 (0.13) | 231 on 55 events | -4.2c | -11.8c to +2.5c | 0.87 |
| 48h, b = 0 | | | | 179 | -1.7c | -6.3c to +3.2c | 0.75 |
| 96h, b = 0 | | | | 166 | -3.1c | -9.5c to +2.9c | 0.83 |

## Caveats

- The in-sample set is tiny (7-10 events), because rich strike ladders only started
  in mid 2025. That's why the full-sample slope is shown: it uses no fitted trading
  rule and still finds no pass-through effect.
- The settlement midpoint carries up to half a strike step of error.
- FRED's spot series is a stand-in for RBOB futures, which traders see live.

Run: `VENDORS_PATH=<vendors checkout with kalshi_history> python study.py`
(output in `run_output.txt`, numbers in `results.json`; data cached in `data/`).
