# Walk-forward simulation — ATR risk shell (Design 1), Jan 1 2024 to Dec 4 2026

Same entries/scores as backtest_walkforward.py (live score, chasing guard, SPY-weak buy bar, max 6 positions, max 2 buys/day, loser bench on ATR stops); only the exits and sizing change: stop = entry - 2xATR(14), risk $20/trade (1% of $2,000), position capped at $500, Chandelier exit = HH(22) - 3xATR(22) ratcheting up, time stop at 10 days if no progress (close <= entry), hard exit day 21. No +10% trim. Baseline for comparison (same window, split-adjusted, score-only): $2,000 -> $2,387.92 (+19.40%), realized -$145.12, 20 closed, win rate 25%, profit factor 0.19, max drawdown -5.11% vs SPY +54.20%. Pure simulation on historical bars — no orders were placed.

## Headline

- Realized P&L: **$-90.56** (-4.53% on $2,000.00) — cash actually banked by trading: $-90.56 from 390 closed positions
- Final value: $1,957.74 (-2.11%), of which $+48.30 unrealized in 5 open positions (marked at last close)
- Capital deployed: on average $1,507.42 (75.4% of $2,000.00) working; positions open 733/735 trading days (99.7%)
- SPY buy-and-hold, same window: +54.20% ($3,084.04)
- Max drawdown: strategy -29.59%, SPY -19.00%
- Trades: 395 buys, 390 sells (69 ATR stops, 224 chandelier, 97 time-stop), 390 closed positions; win rate 119/390 (30.5%) on closed positions; winning sells 119/390
- Average win: $30.63 (+1.53R); average loss: $-13.78 (-0.69R); profit factor 0.98
- Open positions at end: 5 (marked at last close, unrealized)
- Loser-bench triggers: 0; days with a buy-bar candidate: 735; total candidate signals >= buy bar: 157001

## By year (realized P&L attributed to exit year)

| Year | Entered | Closed | Realized P&L | Year-end equity |
|-----:|--------:|-------:|-------------:|----------------:|
| 2024 | 138 | 132 | $-74.85 | $1,932.66 |
| 2025 | 124 | 124 | $+407.62 | $2,360.65 |
| 2026 | 133 | 134 | $-423.33 | $1,957.74 |

## Top 5 best closed positions (by realized P&L)

- MU: 2025-09-05 -> 2025-10-06, $127.77 -> $190.96, $+156.39 (+7.82R), TIME-21, score 5/5
- SNDK: 2026-01-06 -> 2026-02-05, $288.75 -> $563.75, $+153.10 (+7.66R), CHAND-GAP, score 5/5
- HOOD: 2024-02-14 -> 2024-03-15, $13.65 -> $18.15, $+110.80 (+5.54R), TIME-21, score 5/5
- LRCX: 2025-09-11 -> 2025-10-07, $108.35 -> $140.66, $+107.25 (+5.36R), CHAND, score 5/5
- SMCI: 2024-01-29 -> 2024-02-16, $47.57 -> $84.03, $+99.31 (+4.97R), CHAND, score 3/5

## Top 5 worst closed positions (by realized P&L)

- RBLX: 2024-05-06 -> 2024-05-09, $39.58 -> $29.92, $-65.97 (-3.30R), STOP-ATR-GAP, score 5/5
- UNH: 2025-04-09 -> 2025-04-17, $560.14 -> $481.95, $-47.70 (-2.39R), STOP-ATR-GAP, score 4/5
- AKAM: 2025-01-28 -> 2025-02-21, $99.95 -> $89.00, $-44.75 (-2.24R), STOP-ATR-GAP, score 5/5
- LYFT: 2025-02-11 -> 2025-02-12, $15.27 -> $12.28, $-42.88 (-2.14R), STOP-ATR-GAP, score 5/5
- CHRW: 2026-07-20 -> 2026-07-24, $209.05 -> $191.81, $-32.04 (-1.60R), STOP-ATR-GAP, score 5/5

## Ending open positions (marked at last close)

- CLX: 2.6539 sh @ $104.89 entry, last $112.71, value $299.12, realized so far $+0.00
- CPB: 10.7511 sh @ $23.03 entry, last $23.39, value $251.47, realized so far $+0.00
- GNRC: 0.7677 sh @ $211.04 entry, last $227.56, value $174.69, realized so far $+0.00
- HSY: 1.7424 sh @ $178.08 entry, last $178.56, value $311.13, realized so far $+0.00
- TRGP: 1.0797 sh @ $302.68 entry, last $312.09, value $336.97, realized so far $+0.00

## Data coverage

- Universe: 521 symbols + SPY; usable (>=21 in-window bars, last bar >= Nov 1, 2026): 510; stale: 11; no bars at all: 0; feed used: iex (default) + split-adjusted
- Stale (last bar date shown): AVB (657 bars, last 2026-08-14), BK (598 bars, last 2026-05-20), CTRA (588 bars, last 2026-05-06), DAY (503 bars, last 2026-02-03), EA (649 bars, last 2026-08-04), EQR (658 bars, last 2026-08-17), HOLX (566 bars, last 2026-04-06), KVUE (711 bars, last 2026-10-30), MMC (510 bars, last 2026-01-13), PSKY (292 bars, last 2026-10-05), WBD (692 bars, last 2026-10-05)
- Trading days simulated: 735 (2024-01-02 to 2026-12-04)

## Model assumptions (chosen where the rules were ambiguous)

- Decisions once per day at the close; the live bot runs hourly, but every signal comes from daily bars, so the daily step is the faithful model. Buys execute at the next bar's open (the live bot waits until 07:00 PT; the open is the clean approximation).
- One position per symbol at a time; the live bot can add to a holding, the simulation does not.
- No trim: the +10% trim is replaced by the Chandelier trailing exit and the time stops.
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

## How to read the headline (-2.11%)

The headline is worse than the baseline's +19.40% — and the baseline's
number is the misleading one. The baseline made almost nothing by trading
(realized -$145.12, 20 closed positions, profit factor 0.19); its +19.40%
is unrealized buy-and-hold gains on six positions that sat untouched for
years, including zero trades in all of 2025 because the portfolio was full
and nothing ever exited. The ATR shell actually trades: 390 closed
positions, profit factor 0.98 (vs 0.19), win rate 30.5% (vs 25%), average
win +1.53R (vs +0.56R), average loss -0.69R (vs -1.04R). On realized
trading alone it is a large improvement — it is roughly breakeven as a
trading system instead of a clear loser.

Two things the shell fixes, as designed:

- The 2025 freeze is gone. 2025 had 124 entries and 124 exits (baseline:
  0 trades) and was the best year, +$407.67 realized. The time stop does
  the work: 97 time-stop exits in total (35 TIME-10, 62 TIME-21).
- The Chandelier does most of the exiting (224 of 390 exits), and the ATR
  stop fires only 69 times — the fixed -5% stop was inside daily noise
  for volatile names; 2xATR is not.

Two things it does NOT fix, and one new cost:

- It still loses in 2026 (-$423.33 realized) and still trails SPY by a
  wide margin (+54.20%). The entry score has no edge in this window; the
  shell makes a losing system breakeven-ish, it does not make it a winner.
  That matches the research page's own warning: vol targeting manages risk,
  it does not create return.
- Max drawdown is much worse: -29.59% vs baseline -5.11%. The baseline's
  tiny drawdown is an artifact of barely trading. The shell's drawdown
  comes from gap risk on large low-ATR positions: sizing $20 of risk at
  2xATR lets a quiet name take a position up to the $500 cap, and an
  overnight gap then costs far more than $20 — worst single loss -$65.97
  (-3.30R, RBLX gap, May 2024). 26 ATR stops gapped through the stop.
  If this shell goes live, the next fix is a gap guard: cap position
  notional by ATR% as well (e.g. no position larger than $250, or skip
  names whose ATR% is so small that 1% risk needs >$350), not just by
  the $500 cap.

Verdict: test passed as a risk fix, failed as a return fix. The shell is
worth wiring into the live bot (it is the exit discipline the last two
backtests both pointed at), but only with a position-size guard for gap
risk, and with the expectation set honestly: it should cut the bleeding,
not turn the bot profitable. The remaining work is the entry side —
Design 2 (regime gate) — which this test did not include.
