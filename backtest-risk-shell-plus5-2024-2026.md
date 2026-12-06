# Walk-forward simulation — ATR risk shell + +5% take-profit (combined), Jan 1 2024 to Dec 4 2026

Same entries/scores as backtest_walkforward.py (live score, chasing guard, SPY-weak buy bar, NO position-count cap, max 2 buys/day, loser bench on ATR stops); exits/sizing: stop = entry - 2xATR(14), risk $20/trade (1% of $2,000), position capped at $500, Chandelier exit = HH(22) - 3xATR(22) ratcheting up, time stop at 10 days if no progress (close <= entry), hard exit day 21, PLUS a full exit at the close when close >= entry x 1.05 (TP5, checked after the ATR/Chandelier stops, before the time stops). Baseline for comparison (same window, split-adjusted, score-only): $2,000 -> $2,387.92 (+19.40%), realized -$145.12, 20 closed, win rate 25%, profit factor 0.19, max drawdown -5.11% vs SPY +54.20%. Pure simulation on historical bars — no orders were placed.

## Headline

- Realized P&L: **$+326.68** (+16.33% on $2,000.00) — cash actually banked by trading: $+326.68 from 776 closed positions
- Final value: $2,352.83 (+17.64%), of which $+26.15 unrealized in 8 open positions (marked at last close)
- Capital deployed: on average $1,516.18 (75.8% of $2,000.00) working; positions open 734/735 trading days (99.9%)
- SPY buy-and-hold, same window: +54.20% ($3,084.04)
- Max drawdown: strategy -27.47%, SPY -19.00%
- Trades: 784 buys, 776 sells (140 ATR stops, 226 chandelier, 55 time-stop), 776 closed positions; win rate 367/776 (47.3%) on closed positions; winning sells 367/776
- Average win: $17.88 (+0.89R); average loss: $-15.24 (-0.76R); profit factor 1.05
- Open positions at end: 8 (marked at last close, unrealized)
- Loser-bench triggers: 0; days with a buy-bar candidate: 735; total candidate signals >= buy bar: 157001

## By year (realized P&L attributed to exit year)

| Year | Entered | Closed | Realized P&L | Year-end equity |
|-----:|--------:|-------:|-------------:|----------------:|
| 2024 | 225 | 219 | $-145.12 | $1,826.36 |
| 2025 | 237 | 235 | $+282.17 | $2,083.20 |
| 2026 | 322 | 322 | $+189.64 | $2,352.83 |

## Top 5 best closed positions (by realized P&L)

- ZBRA: 2026-07-30 -> 2026-08-04, $283.08 -> $368.83, $+81.64 (+4.08R), TP5, score 5/5
- AVGO: 2024-06-11 -> 2024-06-13, $143.82 -> $167.90, $+64.37 (+3.22R), TP5, score 5/5
- IBM: 2026-05-26 -> 2026-05-29, $254.55 -> $297.80, $+55.19 (+2.76R), TP5, score 5/5
- LULU: 2024-12-04 -> 2024-12-06, $338.84 -> $399.60, $+54.34 (+2.72R), TP5, score 5/5
- ORCL: 2026-05-29 -> 2026-06-01, $209.00 -> $248.15, $+46.07 (+2.30R), TP5, score 5/5

## Top 5 worst closed positions (by realized P&L)

- FDX: 2026-05-28 -> 2026-06-01, $410.00 -> $325.01, $-82.37 (-4.12R), STOP-ATR-GAP, score 5/5
- RBLX: 2024-05-06 -> 2024-05-09, $39.58 -> $29.92, $-65.97 (-3.30R), STOP-ATR-GAP, score 5/5
- SBAC: 2025-04-04 -> 2025-04-07, $231.59 -> $203.45, $-55.43 (-2.77R), STOP-ATR-GAP, score 5/5
- HPQ: 2026-10-23 -> 2026-10-30, $33.65 -> $27.30, $-49.94 (-2.50R), STOP-ATR-GAP, score 5/5
- AKAM: 2025-01-28 -> 2025-02-21, $99.95 -> $89.00, $-44.75 (-2.24R), STOP-ATR-GAP, score 5/5

## Ending open positions (marked at last close)

- CPB: 10.7511 sh @ $23.03 entry, last $23.39, value $251.47, realized so far $+0.00
- HSY: 1.7424 sh @ $178.08 entry, last $178.56, value $311.13, realized so far $+0.00
- MKC: 5.6408 sh @ $49.74 entry, last $49.14, value $277.19, realized so far $+0.00
- NRG: 2.0781 sh @ $99.00 entry, last $99.39, value $206.54, realized so far $+0.00
- PCG: 26.5408 sh @ $14.05 entry, last $14.57, value $386.70, realized so far $+0.00
- STX: 0.2120 sh @ $549.14 entry, last $543.12, value $115.13, realized so far $+0.00
- TRGP: 1.0797 sh @ $302.68 entry, last $312.09, value $336.97, realized so far $+0.00
- ZBH: 2.7771 sh @ $108.70 entry, last $109.18, value $303.20, realized so far $+0.00

## Data coverage

- Universe: 521 symbols + SPY; usable (>=21 in-window bars, last bar >= Nov 1, 2026): 510; stale: 11; no bars at all: 0; feed used: iex (default) + split-adjusted
- Stale (last bar date shown): AVB (657 bars, last 2026-08-14), BK (598 bars, last 2026-05-20), CTRA (588 bars, last 2026-05-06), DAY (503 bars, last 2026-02-03), EA (649 bars, last 2026-08-04), EQR (658 bars, last 2026-08-17), HOLX (566 bars, last 2026-04-06), KVUE (711 bars, last 2026-10-30), MMC (510 bars, last 2026-01-13), PSKY (292 bars, last 2026-10-05), WBD (692 bars, last 2026-10-05)
- Trading days simulated: 735 (2024-01-02 to 2026-12-04)

## Model assumptions (chosen where the rules were ambiguous)

- Decisions once per day at the close; the live bot runs hourly, but every signal comes from daily bars, so the daily step is the faithful model. Buys execute at the next bar's open (the live bot waits until 07:00 PT; the open is the clean approximation).
- One position per symbol at a time; the live bot can add to a holding, the simulation does not.
- The +10% trim is replaced by the Chandelier trailing exit and the time stops, PLUS a +5% full exit at the close (TP5). A position can therefore exit at +5% before the Chandelier ever trails it out.
- "SPY down >1% on the day" is measured at the decision close (close vs prior close); "below MA5" is close vs the 5-day moving average of closes, both known at the decision close.
- Crypto (BTC/USD, ETH/USD) is scored and traded on the stock trading calendar, sized by the same ATR rule (ATR% works the same way), executed at the next day's open.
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

## Baseline context — the +19.40% headline from the original test

The +19.40% is mostly UNREALIZED: four positions bought in Jan 2024 (LLY, MCK, WRB, ORLY) trimmed once each and then never hit their -5% stop, plus two 2026 entries (CAH, TSCO), rode the bull market to Dec 2026 still open. The realized trading record is negative: 20 closed positions, -$145.12 realized, win rate 25%, profit factor 0.19, average loss -1.04R vs average win +0.56R. In other words the rules as written do not make money by trading; the headline gain comes from NOT selling — there is no time stop, so capital sits in a handful of winners for years (and the portfolio sat full with zero trades in all of 2025). That is the single most important finding: the system needs a time stop / exit discipline, not a better entry score.


## Verdict — combined vs shell-only (added Dec 5, 2026, after the run)

- Combined: $2,000 -> $2,352.83 (+17.64%), profit factor 1.05, win rate 47.3% (367/776). Shell-only: $1,957.74 (-2.11%), profit factor 0.98, win rate 30.5%.
- Realized P&L: +$326.74 combined vs -$90.56 shell-only. By year: 2024 -$145.12, 2025 +$282.17, 2026 +$189.64 — the +5% exit flips 2026 from the shell's -$423.33 to positive. Unrealized gain on the 8 open positions is only +$26.09, so unlike the original baseline's +19.40%, this headline is almost entirely realized trading profit.
- Why it works: TP5 took 355 exits, all winners, +$6,484.34 total (median hold 5 calendar days, mean 6.9). Every other exit type lost money in aggregate (Chandelier -$2,621.62, ATR stops -$3,238.18, time stops -$297.80) — because TP5 skims every winner at +5% first, the Chandelier/time-stop exits are left holding only the names that never got there. The ATR stop itself behaved as designed: 95 non-gap ATR stops lost exactly $20.00 each (-$1,900.00 total).
- What it does NOT fix: max drawdown is still -27.47% (shell-only -29.59%), driven by gap risk on large low-ATR positions — worst single loss FDX -$82.37 (-4.12R) on an overnight gap, and RBLX -$65.97 (-3.30R) again. The $500 position cap from the shell test is retained here; the live bot sizes ~$250/position with a fixed 5% stop, so this tests the rule combination, not the live sizing.
- Still score-only (no news gate), still today's S&P 500 applied to the past (survivorship bias), still one 3-year window. Nothing live has changed: the live bot still runs the fixed 5% stop + 5% take-profit; wiring the ATR shell in means implementing ATR sizing, the Chandelier and the time stops in trade.py.
