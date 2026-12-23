# pce_from_cpi (binned 2026-12-16)

**Thesis:** core CPI for a month comes out about two weeks before core PCE
for the same month, and the two indexes share most of their prices. A simple
CPI-to-PCE bridge might price Kalshi's monthly core PCE markets
(`KXPCECORE`, "core PCE MoM above X%") better than the book.

**Verdict: binned.** The bridge is much worse than the market (Brier 0.25 vs
0.08 out of sample) and the sample is tiny (23 releases with quotes). The
in-sample theta pick made +2.2c per contract out of sample with p = 0.32,
no better than the placebo.

## Method

- Bridge fitted on FRED 1995-2019: `core_pce_mom = 0.046 + 0.549 * core_cpi_mom`,
  residual sigma 0.084pp, R² 0.22 (adding last month's PCE didn't help).
- YES if the one-decimal change is above the strike, i.e. value >= strike + 0.05.
- Two entry times fixed in advance: `after_cpi` (10:00 ET the day after that
  month's core CPI release, from Kalshi's `KXCPICORE` event close times) and
  `pre_release` (2 hours before the PCE release).
- In-sample: events closing before 2025-07-01; theta picked from 6 values
  with >= 8 trades. Taker fee, crossing the spread, event-clustered bootstrap.

## Results

| | after_cpi IS | after_cpi OOS | pre_release IS | pre_release OOS |
|---|---|---|---|---|
| events / markets quoted | 4 / 10 | 12 / 29 | 7 / 13 | 16 / 36 |
| Brier, bridge | 0.131 | 0.258 | 0.174 | 0.247 |
| Brier, market mid | **0.089** | **0.080** | **0.106** | **0.080** |
| pick | none (< 8 IS trades) | | theta 0 | |
| P&L per contract after fees | | | -6.9c (p 0.71) | +2.2c (p 0.32) |
| placebo (CPI from a random other month) | | | | +0.9c, 34% beat it |

The bridge under-predicted core PCE by 0.07pp on average across 26 recent
months: the CPI-PCE wedge has been wider since 2022 than in the fit period.
Kalshi only listed core PCE markets for a handful of 2022-2024 months, so
most of the in-sample period is empty.

## Caveats

- FRED's keyless CSV is the current vintage, so the CPI input includes later
  seasonal revisions. Outcomes are Kalshi's first-print settlements.

## Revive if

A component-level bridge (CPI plus PPI airfares, medical and portfolio
management, as sell-side nowcasters do) is built, and at least 3 years of
markets exist.
