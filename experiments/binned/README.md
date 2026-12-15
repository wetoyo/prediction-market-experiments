# binned

Trades that were built and backtested, then shelved because the backtest
said no. Each folder keeps its code, its tests and a README with the
findings, so the idea doesn't get re-tried from scratch and can be revived
if something changes (a new signal, cheaper fees, more history).

| trade | idea | why it was binned | binned |
|---|---|---|---|
| `perp_martingale/` | Martingale with Kelly-sized cycles and profit skimmed after every win. Bet direction from indicators on KXBTCPERP (MACD/RSI and 10 others, plus each reversed). Traded as perp brackets and as KXBTC15M up/down contracts. | No signal beat costs out of sample on either venue. Kelly almost never bets. The classic martingale's result depends on when the rare bust lands, not on the signal. | 2026-10-23 |
| `fed_longshot/` | Fade cheap contracts in Kalshi Fed markets (KXFED + KXFEDDECISION) a day or more before FOMC: buy NO when yes ask <= p_max. | All 46 faded longshots lost, but at market mids that record has a 24% chance per half (in/out of sample); one upset costs ~16 wins. Too few meetings to tell luck from bias. | 2026-12-12 |
| `cpi_gas_nowcast/` | Price Kalshi monthly CPI (KXCPI) strikes with a gasoline + lagged-core nowcast fitted on 1991-2019 FRED data; trade the disagreements the evening before release. | The market's mid beats the nowcast on Brier (0.098 vs 0.134 out of sample); out-of-sample trading +1.3c/contract, p = 0.40. | 2026-12-12 |
| `inx_vix_width/` | Price Kalshi daily S&P 500 range brackets (INX/INXD/KXINX) with a VIX-scaled lognormal around the prior close; buy the cheap side overnight. | In sample +6.1c/contract (p 0.17), out of sample -6.6c (p 0.79). Model and market Brier about equal; overnight spreads eat any width mispricing. | 2026-12-12 |
| `weather_longshot/` | Taker trade by price band on Kalshi daily-high temperature brackets (NYC, CHI, MIA, AUS) at 10am local on the day. | Cheap brackets are slightly overpriced (about 1c), but buying NO after spread and fee makes +0.2-0.4c and the in-sample pick lost 0.3c out of sample (p = 0.60). | 2026-12-12 |
| `sports_favorite/` | Favourite-longshot bias in Kalshi NBA/NHL/NFL/MLB game markets, quote about 4h before close. | Pre-game prices are calibrated; no band clears the fee (favourites −3.1c, underdogs −1.3c); in-sample pick +1.0c OOS on 33 games, p = 0.43. | 2026-12-12 |
| `politics_longshot/` | Buy NO on cheap contracts in Kalshi's top-60 politics series, a day after listing. | +1.4c in sample (no longshot won), −1.7c out of sample on 200 markets (p = 0.91). | 2026-12-12 |
| `inxu_stale_quote/` | Price Kalshi's hourly S&P 500 above/below strikes (KXINXU) off the index 1-6 minutes earlier and trade the disagreements. | The Kalshi mid beats the model on Brier at every offset; the in-sample pick made +0.6c out of sample with 5-minute bars (p 0.45) and −6.7c with 1-minute bars (p 0.97). | 2026-12-15 |
| `tenyear_hourly/` | Retest of tnote_stale_quote on the hourly 10-year yield markets (KX10YRRATEH, Pyth-settled), priced off 10-year note futures. | Median event trades zero contracts and spreads are 14c; the futures model lost in every cell (−4.2c OOS pick, opening-value placebo −12.2c). | 2026-12-15 |
| `inx15m_carryover/` | The previous 15 minutes of the S&P 500 predict Kalshi's next 15-minute up/down window (KXINX15M) beyond the opening price. | No carryover in sample (45.3% up after up and after down); out of sample −0.5c/contract, p 0.61. | 2026-12-15 |

`weather_longshot`, `sports_favorite` and `politics_longshot` share `../shared/kalshi_settled.py` and need the
`kalshi_history` vendor from wetoyo/vendors (`pip install -e <vendors>` or `VENDORS_PATH=<vendors>`).

`inxu_stale_quote`, `tenyear_hourly` and `inx15m_carryover` share `../shared/kalshi_minute.py` (one-minute
quotes through the `kalshi_history` vendor's `batch_candlesticks` dataset).

Run a binned trade's backtest from its own folder, as before, e.g.
`cd fed_longshot && python backtest.py` or
`cd perp_martingale && python backtest_15m.py --sweep`. Cached data
(`data/`) is gitignored and refetched on first run.
