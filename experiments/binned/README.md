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

Run a binned trade's backtest from its own folder, as before, e.g.
`cd fed_longshot && python backtest.py` or
`cd perp_martingale && python backtest_15m.py --sweep`. Cached data
(`data/`) is gitignored and refetched on first run.
