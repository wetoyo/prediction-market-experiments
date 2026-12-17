# gdpnow_kalshi (binned 2026-12-17)

**Thesis:** the Atlanta Fed's GDPNow final nowcast is public before BEA's
advance GDP estimate. If Kalshi's GDP strikes ("real GDP growth greater than
X%") don't fully use it, a normal distribution centred on GDPNow should price
them better than the book an hour before the 8:30 ET release.

**Verdict: binned.** The book already beats GDPNow. Out of sample the market
mid has a Brier score of 0.076 against 0.111 for the best model, and the
in-sample pick lost 4.3c per contract (38 trades, 10 releases, p = 0.71),
no better than shuffling the nowcasts between releases.

## Method

- Markets: every settled Kalshi `GDP` (2021-2024) and `KXGDP` (2025-2026)
  strike, 22 releases and 192 markets. The advance print each one settled on
  is Kalshi's `expiration_value`; every result agrees with "value > strike".
- Nowcast: FRED `GDPNOW`, the final GDPNow value for each quarter.
- Model: P(advance > X) = Phi((GDPNow + b − X) / s), with two fits of b and s:
  - `fred_2011_2019`: GDPNow against current-vintage GDP (FRED
    `A191RL1Q225SBEA`), 2011Q3-2019Q4, before any Kalshi market. Bias +0.38,
    sd 1.52. Revisions inflate this sd.
  - `kalshi_is`: GDPNow against the advance prints of the 12 in-sample
    Kalshi releases. Bias −0.09, sd 0.93. Its in-sample P&L is flattered,
    because the errors it was fitted on are the ones it trades.
- Split: releases before 2024-07-01 in sample (12), the rest out of sample (10).
- Entry: the last hourly candle ending at least one hour before the market
  closes (a few minutes before the release). Buy the side whose model edge
  beats theta after the taker fee, crossing the spread; markets with a spread
  over 15c skipped. Theta picked in sample from 0-15c.
- Significance: bootstrap over releases. Placebo: 200 reshuffles of the
  nowcasts between out-of-sample releases.

## Results (P&L per contract after fees)

| | in sample (2021-2024H1) | out of sample (2024H2-2026) |
|---|---|---|
| releases / markets quoted | 12 / 77 | 10 / 94 |
| Brier, market mid | 0.067 | **0.076** |
| Brier, model (kalshi_is fit) | 0.060 | 0.111 |
| Brier, model (fred fit) | 0.087 | 0.131 |
| kalshi_is fit, theta 6c (picked) | +17.8c, 26 trades (p 0.02) | **−4.3c, 38 trades (p 0.71)** |
| fred fit, theta 3c (picked) | +3.9c, 45 trades (p 0.22) | −7.9c, 56 trades (p 0.91) |
| placebo (shuffled nowcasts), kalshi_is | | −2.1c; 64% of shuffles beat the real model |

- One release does most of the damage: Q4 2025, released late on
  2026-02-20, where GDPNow said 4.2% and the advance print was 1.4%. The
  picked rule lost 35c a contract on its 7 trades there.
- Without that release the picked rule makes +2.7c on 31 trades, and on the
  other 9 releases the model's Brier (0.059) is a little better than the
  book's (0.063). That is too thin and too hand-picked to trade: dropping
  one bad release after seeing it is exactly what an out-of-sample test is
  there to stop.
- Q1 2025 (GDPNow −2.7%, advance −0.3%) did not hurt: the model's edge
  there was small and the trades broke even.

Run: `VENDORS_PATH=<vendors checkout> python backtest.py` (needs the
`kalshi_history` vendor, vendors PR 1). Output: `run_output.txt`,
`results/summary.json`.

## Caveats

- 22 releases is a small sample; any p-value here has wide error bars.
- FRED's `GDPNOW` is the final nowcast. On a few releases GDPNow's last update
  came the day before, so the book had seen it for longer than an hour; that
  only makes the test fairer to the market.

## Revive if

A nowcast that differs from GDPNow (for example the New York Fed's or a
trade-adjusted GDPNow) is shown to beat it on advance prints; then retest
with that as the signal.
