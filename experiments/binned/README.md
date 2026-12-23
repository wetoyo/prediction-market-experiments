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
| `polymarket_deadline/` | Polymarket "will X happen by <date>" markets overprice YES; buy NO 7/14/30 days before the end date by YES band (1.5c half-spread, no fee). | In-sample pick (YES at 0.10-0.20, 14d) −0.2c out of sample (p = 0.52); buying NO in every band made −2.1c/−0.4c/+0.7c at 7/14/30d out of sample. Deadline markets are about as calibrated as the control group. | 2026-12-13 |
| `gas_passthrough/` | Kalshi AAA gas-price markets (KXAAAGASW, KXAAAGASM): a 14-day move in wholesale gasoline (FRED DGASNYH) predicts where the AAA price settles versus the market's median 48h/96h before close. | No pass-through effect: across 64-67 events the slope is −0.011 (t −1.9, wrong sign) at 48h and 0.002 (t 0.1) at 96h; trading the model lost about 4c/contract out of sample (p 0.83-0.87). | 2026-12-13 |
| `kalshi_momentum/` | Price momentum or reversal: a 2-day move (mid at listing+72h minus listing+24h) in the top non-daily series of six categories predicts the outcome. | Slope of outcome-minus-price on the move 0.10 out of sample (CI −0.21 to 0.39); in-sample pick (momentum, moves ≥ 5c) −2.7c/contract out of sample (p 0.76). | 2026-12-13 |
| `dutch_book/` | Buy every YES (or every NO) in a complete Kalshi bracket set when the set costs less than it pays after fees (NYC high temperature, 10-year yield, Fed decision). | Locks exist in 0.9% of NYC-temperature hours, median 0.6c per set, 91% gone within the hour; 2 in 180 yield days, none in 17 Fed meetings. Size behind the quotes unknown. | 2026-12-14 |
| `inxu_stale_quote/` | Price Kalshi's hourly S&P 500 above/below strikes (KXINXU) off the index 1-6 minutes earlier and trade the disagreements. | The Kalshi mid beats the model on Brier at every offset; the in-sample pick made +0.6c out of sample with 5-minute bars (p 0.45) and −6.7c with 1-minute bars (p 0.97). | 2026-12-15 |
| `tenyear_hourly/` | Retest of tnote_stale_quote on the hourly 10-year yield markets (KX10YRRATEH, Pyth-settled), priced off 10-year note futures. | Median event trades zero contracts and spreads are 14c; the futures model lost in every cell (−4.2c OOS pick, opening-value placebo −12.2c). | 2026-12-15 |
| `inx15m_carryover/` | The previous 15 minutes of the S&P 500 predict Kalshi's next 15-minute up/down window (KXINX15M) beyond the opening price. | No carryover in sample (45.3% up after up and after down); out of sample −0.5c/contract, p 0.61. | 2026-12-15 |
| `mortgage_nowcast/` | Price Kalshi weekly 30-year mortgage rate markets (KXFRM, KX30YMORTW) with a 10-year Treasury nowcast fitted on 2000-2020 FRED data; trade Thursday morning. | The book beats the nowcast by far (Brier 0.065 vs 0.191 out of sample); the in-sample pick lost 5.0c/contract out of sample (p = 0.97). | 2026-12-16 |
| `pce_from_cpi/` | Price Kalshi core PCE markets (KXPCECORE) with a core-CPI bridge, entering the day after CPI or 2 hours before release. | Bridge Brier 0.25 vs market 0.08 out of sample; +2.2c/contract on 23 releases, p = 0.32, no better than placebo. | 2026-12-16 |
| `claims_naive/` | Price Kalshi weekly initial claims brackets (KXJOBLESS, KXJOBLESSCLAIMS) with a persistence forecast from the last four first prints. | Market Brier 0.096 vs 0.114 out of sample; in-sample pick -1.5c/contract out of sample (p = 0.67). | 2026-12-16 |
| `gdpnow_kalshi/` | Price Kalshi GDP advance-estimate strikes (GDP, KXGDP) with a normal around the Atlanta Fed's final GDPNow nowcast; trade an hour before the release. | The book beats GDPNow on Brier out of sample (0.076 vs 0.111); the in-sample pick lost 4.3c/contract over 10 releases (p 0.71), no better than shuffled nowcasts. | 2026-12-17 |
| `mention_longshot/` | Buy NO on overpriced YES in Kalshi "what will X say?" mention markets (ex earnings), the day before or an hour after listing. | Buying YES loses 1-14c in every band, but NO after spread and fee nets ~0: in-sample pick +0.7c out of sample (p 0.41), NO under 20c +0.2c. Lead: Trump speeches +4c on 104 trades. | 2026-12-17 |
| `mention_persistence/` | Earnings-call mention markets: last quarter's result for the same company and word predicts this call beyond the price. | Already priced: residual difference +0.8c (CI −2.4 to +3.9) out of sample; in-sample pick +1.1c (p 0.33), below a random-word placebo. | 2026-12-17 |

`weather_longshot`, `sports_favorite`, `politics_longshot`, `gas_passthrough`, `kalshi_momentum`,
`mortgage_nowcast`, `pce_from_cpi`, `claims_naive`, `gdpnow_kalshi` and the two `mention_*` studies share
`../shared/kalshi_settled.py` (`mortgage_nowcast`, `pce_from_cpi` and `claims_naive` also
`../shared/nowcast.py`) and need the
`kalshi_history` vendor from wetoyo/vendors (`pip install -e <vendors>` or `VENDORS_PATH=<vendors>`).
`polymarket_deadline` uses that file's bootstrap and bands and needs the `polymarket_history` vendor the
same way.

`inxu_stale_quote`, `tenyear_hourly` and `inx15m_carryover` share `../shared/kalshi_minute.py` (one-minute
quotes through the `kalshi_history` vendor's `batch_candlesticks` dataset).

Run a binned trade's backtest from its own folder, as before, e.g.
`cd fed_longshot && python backtest.py` or
`cd perp_martingale && python backtest_15m.py --sweep`. Cached data
(`data/`) is gitignored and refetched on first run.
