# mortgage_nowcast (binned 2026-12-16)

**Thesis:** Freddie Mac's weekly 30-year mortgage rate (PMMS, Thursday noon
ET) follows the 10-year Treasury yield over the survey week, and that yield
is public every evening. A regression on the week's yield change might price
Kalshi's weekly "30-year mortgage rate above X%" markets better than the book
on Thursday morning.

**Verdict: binned.** The book is far better than the nowcast (Brier 0.065 vs
0.191 out of sample). The in-sample pick lost 5.0c per contract out of sample
(p = 0.97), worse than a placebo fed random yield changes.

## Method

- Nowcast fitted on FRED 2000-2020 (before any Kalshi market):
  `dPMMS = -0.001 + 0.662 * dX + 0.065 * dX(-1)`, where X is the mean
  `DGS10` over the Thursday..Wednesday before release. Residual sigma
  0.055pp, R² 0.61. (Thu..Wed beat Mon..Wed and Wednesday-only on the fit
  period.) Last week's print from FRED `MORTGAGE30US` (never revised).
- YES if the two-decimal rate is above the strike, i.e. value >= strike + 0.005.
- Entry: Thursday 09:00 ET, or 30 minutes before the market's close if
  earlier (some 2021 markets closed Wednesday evening). A day's yield counts
  as known from 18:00 ET that day.
- Series: `KXFRM` (2021-07..2024-02) and `KX30YMORTW` (2026-08..2026-12).
  In-sample: events before 2023 (theta picked from 6 values with >= 10
  trades); out-of-sample: 2023 onward. Taker fee, crossing the spread,
  event-clustered bootstrap p.

## Results

| | in-sample (2021-22) | out-of-sample (2023-24, 2026) |
|---|---|---|
| events / markets with a two-sided quote | 60 / 119 | 34 / 139 |
| Brier, nowcast | 0.178 | 0.191 |
| Brier, market mid | **0.128** | **0.065** |
| trades at theta 0.12 | 48 | 85 |
| P&L per contract after fees | +11.8c (p 0.07) | **-5.0c (p 0.97)** |
| placebo (yield changes from a random other week) | | -3.5c, 74% of draws beat the real model |

Every theta lost 4-5c per contract out of sample. The nowcast's point error
on 140 weeks was 0.060pp MAE with a -0.018pp bias, much worse than its fit
period: Freddie Mac switched PMMS to lender application data in November
2022, and daily mortgage-rate surveys (e.g. Mortgage News Daily) give the
market a far closer read than the Treasury yield does (an inference, not
tested here).

## Revive if

A daily mortgage-rate index becomes available offline as an input; the
10-year yield alone is not enough.
