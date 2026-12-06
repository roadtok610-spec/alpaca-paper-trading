# Walk-forward simulation — current algorithm, Jan 1 2024 to Dec 4 2026

Simulation of the STRATEGY.md rules as of Dec 4, 2026, pretending to start with $2,000 on Jan 1, 2024 with no knowledge of the future. Decisions once per trading day at the close, executed at the next day's open. Pure simulation on historical bars — no orders were placed.

## Headline

- Realized P&L: **$-72.87** (-3.64% on $2,000.00) — cash actually banked by trading: $-145.12 from 20 closed positions; $+72.25 banked from trims on still-open positions
- Final value: $2,387.92 (+19.40%), of which $+460.79 unrealized in 6 open positions (marked at last close)
- Capital deployed: on average $818.03 (40.9% of $2,000.00) working; positions open 734/735 trading days (99.9%)
- SPY buy-and-hold, same window: +54.20% ($3,084.04)
- Max drawdown: strategy -5.11%, SPY -19.00%
- Trades: 26 buys, 30 sells (20 stops, 10 trims), 20 closed positions; win rate 5/20 (25.0%) on closed positions; winning sells 10/30
- Average win: $7.01 (+0.56R); average loss: $-12.01 (-1.04R); profit factor 0.19
- Open positions at end: 6 (marked at last close, unrealized)
- Loser-bench triggers: 0; days with a buy-bar candidate: 735; total candidate signals >= buy bar: 157001

## By year (realized P&L attributed to exit year)

| Year | Entered | Closed | Realized P&L (closed positions) | Year-end equity |
|-----:|--------:|-------:|------------------------------:|----------------:|
| 2024 | 12 | 6 | $-40.78 | $2,155.47 |
| 2025 | 0 | 0 | $+0.00 | $2,343.71 |
| 2026 | 14 | 14 | $-104.34 | $2,387.92 |

Per-year Realized P&L counts closed positions only; trims banked on still-open positions are in the headline realized P&L above but attributed to no year.

## Top 5 best closed positions (by realized P&L)

- MCD: 2024-08-05 -> 2026-08-27, $274.04 -> $260.34, $+7.26 (+0.58R), STOP, score 5/5
- DOW: 2026-03-10 -> 2026-06-09, $34.62 -> $32.89, $+7.07 (+0.57R), STOP, score 5/5
- MOS: 2026-01-09 -> 2026-03-09, $26.72 -> $25.38, $+7.04 (+0.56R), STOP, score 5/5
- VZ: 2024-01-05 -> 2026-01-08, $39.47 -> $37.50, $+6.99 (+0.56R), STOP, score 5/5
- LRCX: 2024-01-23 -> 2024-08-02, $82.96 -> $78.81, $+6.72 (+0.54R), STOP, score 5/5

## Top 5 worst closed positions (by realized P&L)

- CHRW: 2026-09-11 -> 2026-10-05, $152.42 -> $140.51, $-19.53 (-1.56R), STOP-GAP, score 5/5
- EXPE: 2026-11-05 -> 2026-11-06, $287.31 -> $272.19, $-13.16 (-1.05R), STOP-GAP, score 5/5
- SJM: 2026-08-28 -> 2026-09-08, $131.94 -> $125.34, $-12.50 (-1.00R), STOP, score 5/5
- SMCI: 2026-10-08 -> 2026-10-09, $44.03 -> $41.83, $-12.50 (-1.00R), STOP, score 5/5
- DGX: 2024-01-08 -> 2024-01-12, $141.92 -> $134.82, $-12.50 (-1.00R), STOP, score 5/5

## Ending open positions (marked at last close)

- CAH: 0.5841 sh @ $214.00 entry, last $270.11, value $157.77, realized so far $+13.97
- LLY: 0.1999 sh @ $625.26 entry, last $1424.07, value $284.70, realized so far $+16.18
- MCK: 0.2624 sh @ $476.39 entry, last $1073.80, value $281.75, realized so far $+12.99
- ORLY: 1.8918 sh @ $66.08 entry, last $91.07, value $172.28, realized so far $+12.84
- TSCO: 6.5155 sh @ $38.37 entry, last $37.39, value $243.61, realized so far $+0.00
- WRB: 2.5448 sh @ $49.12 entry, last $76.89, value $195.67, realized so far $+16.27

## Data coverage

- Universe: 521 symbols + SPY; usable (>=21 in-window bars, last bar >= Nov 1, 2026): 510; stale: 11; no bars at all: 0; feed used: iex (default) + split-adjusted
- Stale (last bar date shown): AVB (657 bars, last 2026-08-14), BK (598 bars, last 2026-05-20), CTRA (588 bars, last 2026-05-06), DAY (503 bars, last 2026-02-03), EA (649 bars, last 2026-08-04), EQR (658 bars, last 2026-08-17), HOLX (566 bars, last 2026-04-06), KVUE (711 bars, last 2026-10-30), MMC (510 bars, last 2026-01-13), PSKY (292 bars, last 2026-10-05), WBD (692 bars, last 2026-10-05)
- Trading days simulated: 735 (2024-01-02 to 2026-12-04)

## Model assumptions (chosen where the rules were ambiguous)

- Decisions once per day at the close; the live bot runs hourly, but every signal comes from daily bars, so the daily step is the faithful model. Buys execute at the next bar's open (the live bot waits until 07:00 PT; the open is the clean approximation).
- One position per symbol at a time; the live bot can add to a holding, the simulation does not.
- A position trims at most once (+10% at the close); the remaining half then runs to its stop or the end.
- "SPY down >1% on the day" is measured at the decision close (close vs prior close); "below MA5" is close vs the 5-day moving average of closes, both known at the decision close.
- Crypto (BTC/USD, ETH/USD) is scored and traded on the stock trading calendar at $100 notional, same stop/trim rules, executed at the next day's open.
- No commissions/fees; no slippage except the gap-aware stop (open below the stop fills at the open).

## Caveats — read before trusting the number

- **Score-only: no news catalyst.** The live system buys only after real-world research (fresh catalyst required); that gate cannot be replicated historically. This simulation buys every score-qualified name, so it is an UPPER BOUND on trade frequency — the live bot would trade less, and (if the catalyst gate works) better.
- **Survivorship bias.** universe.txt is today's S&P 500 (Dec 2025) applied to 2024-2026. Names that were delisted, acquired, or dropped from the index since 2024 are missing, which flatters the result.
- **Warm-up data.** Bars from Nov-Dec 2023 are used only to compute MA20/RSI for early Jan 2024 decisions. No trade is placed before Jan 2024 and no future data is used at any decision.
- **No look-ahead.** Every signal uses closes through the decision day only; execution is at the next open.
- The 2024-2026 window includes a strong bull market and the 2025-2026 drawdown; a single 3-year window is one sample, not a verdict. Do not tune thresholds on this window to make the number look better.

## First run (unadjusted data) — the split artifact, fixed

The first run of this simulation used Alpaca bars as returned, which are NOT adjusted for splits. It reported +3.22% ($2,064.32), 42 buys, 36 closed positions, win rate 25%, profit factor 0.16 — but two of its worst trades were fake: ORLY showed a -$100.81 (-8.06R) "STOP-GAP" loss (entered $991.14, exited $90.00) and WRB a -$19.46 (-1.56R) loss, both on the morning of a stock split (ORLY 15:1 on 2025-06-10, WRB 3:2 on 2024-07-11). The "gap" was the split, not a market move.

`adjust_splits.py` detects splits mechanically (overnight open/prev-close within 3% of a standard split ratio) and adjusts all earlier bars. It found and fixed 31 splits in the window (including CMG 50:1, NVDA 10:1, AVGO 10:1, SMCI 10:1, WMT 3:1, BKNG 25:1). The numbers above are the re-run on split-adjusted bars. 35 other overnight gaps were left untouched because they are not near a clean split ratio — genuine earnings gaps and crashes (e.g. SNAP -31% on 2024-02-07, SMCI -29% on 2024-10-30), plus a few spinoffs (DD) that cannot be adjusted from price data alone; no simulated position was held across any of those, so they do not affect the result. The live bot reads the same unadjusted bars, so it has the same exposure: a split in a held name looks like a -90% gap to the live stop check.

## How to read the verdict (realized-first)

The old headline — +19.40% final value — was mostly UNREALIZED: four positions bought in Jan 2024 (LLY, MCK, WRB, ORLY) trimmed once each and then never hit their -5% stop, plus two 2026 entries (CAH, TSCO), rode the bull market to Dec 2026 still open. The realized trading record is negative: 20 closed positions, -$145.12 realized, win rate 25%, profit factor 0.19, average loss -1.04R vs average win +0.56R. In other words the rules as written do not make money by trading; that +19.40% gain comes from NOT selling — there is no time stop, so capital sits in a handful of winners for years (and the portfolio sat full with zero trades in all of 2025). That is the single most important finding: the system needs a time stop / exit discipline, not a better entry score.

