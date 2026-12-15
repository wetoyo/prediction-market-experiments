# inxu_stale_quote (2026-12-15, binned)

**Thesis:** Kalshi's hourly S&P 500 above/below markets (`KXINXU`, "S&P 500 above X at 2pm?",
settled on the index value at the top of the hour) are quoted by people, not by the index feed.
Pricing every strike off the S&P 500 itself a minute or two earlier should find quotes that
haven't caught up.

**Verdict: binned.** The Kalshi mid beat the model's probability on Brier score at every
offset, in and out of sample, with either 5-minute or 1-minute index bars. Trading the
disagreements loses after spread and fee:

| | in sample | out of sample |
|---|---|---|
| 5-min bars (Oct 9 to Nov 19 / Nov 20 to Dec 14), pick: 60 min before, edge > 10c | 741 trades, −1.0c, p 0.63 | 460 trades, **+0.6c, p 0.45** |
| 1-min bars (Nov 18 to Dec 1 / Dec 2 to Dec 14), pick: 30 min before, edge > 5c | 300 trades, +1.7c, p 0.33 | 278 trades, **−6.7c, p 0.97** |
| placebo: 5-min bars, reference 30 min stale | 978 trades, +0.4c | 671 trades, −0.3c |

Out of sample, 9 of 16 cells lost money on the 5-minute grid; the best cell (+3.4c, 1-minute
bars, 5 min before the hour, edge > 10c) is one of 16 and would not survive a multiple-testing
correction. These markets are busy (median 168k contracts per hour) and their quotes track the
index closely.

## Data and method

- `fetch.py`: every settled `KXINXU` market since 2026-10-09 (319 hourly events, 24,734 strikes,
  46 trading days), one-minute candles for the last 75 minutes of each event through the
  `kalshi_history` vendor's new `batch_candlesticks` dataset (wetoyo/vendors), and Yahoo ^GSPC
  bars (5-minute for 60 days, 1-minute for about 28 days) through the `yahoo` vendor's `chart`
  dataset.
- Settlement check: Kalshi's settlement value equals the close of Yahoo's bar ending at the hour
  (median difference 0.00 points).
- At t = 60, 30, 15 and 5 minutes before the hour: Kalshi quote = last one-minute candle that
  ended by t; S&P reference = close of the last Yahoo bar that ended by t − 1 minute (so 1 to 6
  minutes older with 5-minute bars, 1 to 2 minutes with 1-minute bars). P(yes) from a lognormal
  with the in-sample spread of ln(S_T / S_ref) at that offset. Quotes before 9:35 ET skipped.
- Trades cross the spread (YES at the ask, NO at 1 − bid), pay the 0.07 taker fee (100-lot
  rounding) and are held to settlement. Offset and minimum edge picked in sample by total P&L
  (≥ 50 trades); p-values resample whole trading days.

## Caveats

- Only 46 days, all in a falling, volatile market (S&P 7,400 to 6,900); 1-minute bars cover
  only 18 days.
- Candle closes say nothing about size at the quote.
- Kalshi's API lists these series at fee multiplier 1; if S&P markets really pay a lower fee,
  every trade here gains about 0.9c, which does not change the verdict.

Files: `fetch.py`, `backtest.py`, `run_output.txt`, `results/summary.json`.
