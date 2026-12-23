# polymarket_deadline

**Idea:** on Polymarket, "deadline" markets ("Will X happen by June 30?", "... before July?",
"... in 2025?") overprice YES because people pay up for action, and YES decays as the deadline
nears. Trade: buy NO at a fixed horizon (7, 14 or 30 days) before the market's scheduled end date
when YES sits in a price band.

**Finding: no.** The in-sample pick (best of 60 horizon × band × side cells) was not even the NO side:
buy YES at 0.10-0.20, 14 days out, +1.6c per contract in sample (p = 0.34). Out of sample it made
−0.2c on 233 markets (95% CI −4.6c to +4.6c, p = 0.52). The hypothesis as stated, buy NO in every
band, fixed in advance, made −2.1c (7 days, p = 0.995), −0.4c (14 days, p = 0.69) and +0.7c
(30 days, p = 0.22) out of sample. Deadline markets are about as well calibrated as the control
group. Binned 2026-12-13.

## Data

- `polymarket_history` vendor (wetoyo/vendors, public Gamma and data-api v2, no key). Gamma's
  closed markets with `endDate` 2024-01-01 .. 2026-12-10 and `volumeNum` >= $50k, fetched month by
  month, keeping Yes/No markets that resolved cleanly to 1/0: **64,294 markets**.
- Groups, by question text only (regexes in `study.py`, written before any price or outcome was
  looked at):
  - **deadline** (4,902; 1,218 in sample, 3,684 out): `by|before <month | year | Qn | weekday | m/d
    | end of ...>` or a question ending `in <month [year] | year>?`, minus scheduled or bracket
    markets (below) and minus thresholds.
  - **threshold** (2,586): deadline wording plus a number to touch (`$`, reach, hit, dip, above,
    all-time high...), mostly crypto, stock and commodity barriers. Reported separately.
  - **scheduled** (1,157, dropped): dated questions where the date is just when a known event
    happens (win, election, vote, settle, ranges like 300-319, tweets, inflation, temperature, rate
    cuts or hikes, meetings, %).
  - **control**: everything else. A fixed random sample of 5,000 (seed 0) of the 55,649 control
    markets listed at least 14 days before their end date.
  The regex is noisy at the edges ("Will Trump do better with Asians than in 2020?" counts as
  deadline), but a few percent of misfiled markets can't hide a bias of the size claimed.
- Price: the YES token's daily history (`bucketSeconds=86400`). Entry price = the last daily point
  at or before `endDate − horizon`, no older than 2 days, in a market not yet closed at that time.
  Daily points are 00:00 UTC snapshots (they match the 12-hour points at the same instant), and the
  API's `resolution_seconds == 0` point, which is today's price stamped at the query end and leaks
  the outcome, is dropped by the vendor.
- Markets with an entry price, in sample / out of sample: deadline 808/2,411 (7d), 759/2,199 (14d),
  631/1,919 (30d); control 717/2,794, 780/2,980, 676/1,919; threshold 357/1,616, 373/1,560,
  183/1,385. Bands then need 0.01 <= YES < 0.99.

## Method

- P&L per $1-payout contract held to resolution: YES at price + half-spread, NO at
  (1 − price) + half-spread. Half-spread 1.5c (Polymarket history is mid or last trade, not the
  touch); 0.5c and 3c as sensitivity. No fee: almost none of these markets charged one in sample
  (0.1% of deadline markets show `feesEnabled` today), but 18% of out-of-sample deadline markets and
  about half of the out-of-sample control and threshold markets do, so 0 fee flatters the later
  period.
- In sample: `endDate` before 2025-07-01. On it, pick the best (horizon, band from
  `kalshi_settled.BANDS`, side) by mean P&L among cells with at least 100 markets (60 candidates);
  report that one rule out of sample. Markets of one event (negRisk siblings and so on) are not
  independent, so `cluster_bootstrap_mean` resamples whole events (`event_slug`).
- Also reported: the hypothesis itself with no search (deadline, buy NO, all bands 0.01-0.99, each
  horizon) and calibration by band at 14 days for deadline, threshold and control.

## Results

Picked rule: buy YES at 14 days, YES 0.10-0.20 (deadline). In sample +1.6c (n 106, p 0.34); out of
sample **−0.2c** (n 233, 198 events, CI −4.6c to +4.6c, p 0.52). With a 0.5c half-spread +0.8c out
of sample, with 3c −1.7c.

Buy NO on every deadline market (the stated hypothesis, no search):

| horizon | IS n | IS P&L (p) | OOS n | OOS YES price | OOS YES won | OOS P&L, 95% CI (p) |
|---|---|---|---|---|---|---|
| 7d | 604 | −0.1c (0.58) | 1,589 | 0.179 | 0.184 | **−2.1c**, −3.6 to −0.5 (0.995) |
| 14d | 653 | +0.2c (0.45) | 1,674 | 0.194 | 0.183 | **−0.4c**, −2.1 to +1.1 (0.69) |
| 30d | 603 | +3.5c (0.007) | 1,819 | 0.212 | 0.190 | **+0.7c**, −1.1 to +2.4 (0.22) |

Calibration at 14 days, all years (YES won vs average YES price):

| YES band | deadline n | deadline won (price) | control n | control won (price) |
|---|---|---|---|---|
| 0.01-0.05 | 995 | 0.020 (0.024) | 490 | 0.012 (0.027) |
| 0.05-0.10 | 379 | 0.047 (0.070) | 325 | 0.089 (0.069) |
| 0.10-0.20 | 339 | 0.156 (0.138) | 286 | 0.154 (0.142) |
| 0.20-0.35 | 203 | 0.261 (0.268) | 304 | 0.283 (0.268) |
| 0.35-0.50 | 133 | 0.346 (0.419) | 760 | 0.420 (0.448) |
| 0.50-0.65 | 84 | 0.536 (0.571) | 252 | 0.599 (0.553) |
| 0.65-0.80 | 69 | 0.652 (0.724) | 168 | 0.708 (0.719) |
| 0.80-0.90 | 57 | 0.754 (0.852) | 92 | 0.804 (0.856) |

Cheap deadline contracts (where most of the volume of this trade would be) are priced right to
within about two cents, which the half-spread eats. The control and threshold picks
(both NO at 0.01-0.05) also failed out of sample: −1.3c (p 0.92) and −2.7c (p 0.98).

Post hoc, not a verdict: mid-priced deadline markets (YES 0.35-0.90) resolved YES 5-10 points
less often than their price, and buying NO there made +13c (14d) and +10c (30d) in sample on
59 and 102 markets. Out of sample +3.6c (14d, n 284, p 0.12) and +1.4c (30d, n 366, p 0.34),
−2.1c at 7d. That band was chosen after seeing the table, so it would need fresh data.

## Caveats

- `endDate` is the scheduled deadline as Gamma shows it today; if Polymarket moved it after the
  fact, the horizon is off for that market.
- Gamma returns very few markets ending 2026-03-05 .. 03-25 (e.g. 69 on 03-10 against about 700 a
  day around it), with or without the volume filter. It's an API gap, all in the out-of-sample
  period.
- Prices are mid or last trade. A real NO buyer at the touch pays more on thin markets than the
  1.5c assumed.

## What could revive it

Resting maker NO orders on mid-priced deadline markets 2-4 weeks out (earning the spread instead of
paying it), tested on markets that end after 2026-12-10. Order-book history isn't available here.

Run: `VENDORS_PATH=<vendors checkout> python study.py` (first run fetches about 12k requests at
<= 5/s, roughly an hour; cached in `data/`, gitignored; reruns are offline).
