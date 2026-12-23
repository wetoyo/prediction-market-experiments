# claims_naive (binned 2026-12-16)

**Thesis:** initial jobless claims are persistent, so a mechanical forecast
from the last four weekly prints might price Kalshi's weekly claims brackets
better than a book that may chase the consensus story.

**Verdict: binned.** The market beats the naive forecast on Brier in both
periods (0.096 vs 0.114 out of sample). The in-sample pick lost 1.5c per
contract out of sample (p = 0.67), no better than a placebo.

## Method

- Forecast fitted on FRED `ICSA` 1995-2019:
  `log claims_t = 0.6 * log claims_{t-1} + 0.4 * log mean(claims_{t-1..t-4})`,
  with the empirical residual distribution (sd 0.039 in logs, fat tails).
  The weight was the best of 8 on the fit period.
- Real-time inputs: the four prior weeks are the settlement values (first
  prints) of the preceding Kalshi events, so no revised data is used. Events
  without four consecutive prior events are skipped.
- `KXJOBLESS` (2021-07..2022-12, "greater than X", one strike per week) is in
  sample; `KXJOBLESSCLAIMS` (2025-06..2026-12, "at least X", ~10 strikes) is
  out of sample. Claims are reported to the nearest thousand, so thresholds
  are X + 500 and X - 500 respectively.
- Entry: 16:00 ET the day before the Thursday release. Taker fee, crossing
  the spread, theta from 6 values with >= 10 in-sample trades,
  event-clustered bootstrap.

## Results

| | in-sample (2021-22) | out-of-sample (2025-26) |
|---|---|---|
| events / markets quoted | 40 / 42 | 42 / 324 |
| forecast log error sd | 0.074 | 0.046 |
| Brier, naive forecast | 0.312 | 0.114 |
| Brier, market mid | **0.181** | **0.096** |
| trades at theta 0 | 37 | 253 |
| P&L per contract after fees | -10.8c (p 0.95) | -1.5c (p 0.67) |
| placebo (inputs from a random other week) | | -0.6c, 67% beat the real model |

Larger thetas lost more out of sample (-3c to -6c), so the model's strongest
disagreements with the book were its worst trades. 2021-22 was a period of
fast-falling claims, which a level forecast can't follow.

## Revive if

Never on its own: a level forecast adds nothing to the book. A state-level
or continuing-claims input that the consensus ignores would be a new idea.
