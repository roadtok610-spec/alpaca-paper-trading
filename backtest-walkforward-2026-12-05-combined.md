# Walk-forward simulation — ATR risk shell + +5% full exit (the exact live rules), Dec 5 2026

The live bot was wired Dec 5, 2026 with the ATR risk shell AND the +5% full exit together. Each was tested separately; this combination was not. This test runs the exact live rules in STRATEGY.md (same formulas as the shell test, same 48h news gate as the gated runs) and asks whether the two components help or fight each other. Pure simulation on historical bars — no orders were placed.

## Exact rules simulated

- Entries: live score (analyze.score_bars, chasing guard), SPY-weak buy bar 4 else 3, max 2 buys/day, loser bench on ATR-stop exits only (two ATR stops in a calendar week -> benched until next week), no TSLA/NVDA, one position per symbol, buys at next open.
- Stocks sizing: risk $20/trade, stop distance 2xATR(14), qty = $20 / stop distance. Sized notional under $100: skip. Sized notional over $300: SHRINK qty to $300/entry (live rule — a deliberate deviation from the shell test, which SKIPPED over-cap names; D1 below measures the difference). Buys leaving < $150 cash refused. NO cap on the number of positions (live rule — a second deviation from the shell test's max 6; D2 below measures the difference).
- Stocks exits, first to fire (checked in this order each day): ATR stop at entry - 2xATR(14) fixed at entry (gap fills at the open, touch fills at the stop); Chandelier HH(22) - 3xATR(22) ratcheted up only from the prior bar's value, initial = min(chand level, stop); +5% full exit at the close; time stop day 10 if close <= entry; hard exit day 21.
- Crypto: fixed rules — $100 notional, -5% stop, +5% exit. No shell, no time stops, no bench on crypto stops.
- R = realized P&L / actual dollars at risk (qty x stop distance for stocks — under $20 for shrunk positions — $5.00 for crypto). The shell test used a flat $20 risk for every position because it skipped over-cap names instead of shrinking them; R figures here are therefore not directly comparable on shrunk positions.
- No look-ahead; signals from closes through the decision day only; buys at next open.

## Variant 1 — full window (Jan 1, 2024 to Dec 4, 2026), score-only entries

| Metric | Score-only baseline | Shell only | Shell + +5% (V1) |
|---|---:|---:|---:|
| Realized P&L | $-72.87 | $-90.57 | $-167.73 |
| Realized return | -3.64% | -4.53% | -8.39% |
| Final value | $2,387.92 | $1,957.74 | $1,832.05 |
| Total return | +19.40% | -2.11% | -8.40% |
| Unrealized P&L (open positions) | $+460.79 | $+48.31 | $-0.23 |
| Avg capital deployed | $818.03 (40.9%) | $1,507.42 (75.4%) | $1,385.86 (69.3%) |
| Days in market | 734/735 (99.9%) | 733/735 (99.7%) | 734/735 (99.9%) |
| Max drawdown | -5.11% | -29.59% | -31.84% |
| Buys | 26 | 395 | 720 |
| Closed positions | 20 | 390 | 715 |
| Win rate (closed) | 25.0% | 30.5% | 43.8% |
| Profit factor | 0.19 | 0.98 | 0.97 |
| Avg win | $7.01 (+0.56R) | $30.63 (+1.53R) | $16.09 (+0.99R) |
| Avg loss | $-12.01 (-1.04R) | $-13.78 (-0.69R) | $-12.94 (-0.80R) |
| Open at end | 6 | 5 | 5 |
| Peak simultaneous positions | 6 | 6 | 10 |
- Baseline realized P&L is the banked figure: closed positions -$145.12 plus $+72.25 of trims banked on the six still-open positions (see backtest-realized-rescore-2026-12-06.md).
- SPY buy-and-hold, same window: +54.20% (max drawdown -19.00%).

### V1 by year (entered / closed / realized P&L)

| Year | V1 | Shell only |
|-----:|---:|---:|
| 2024 | 226 / 220 / $-247.93 | 138 / 132 / $-74.85 |
| 2025 | 248 / 247 / $+34.47 | 124 / 124 / $+407.62 |
| 2026 | 246 / 248 / $+45.74 | 133 / 134 / $-423.33 |

### V1 exits by reason

- TP5: 304
- STOP-ATR: 99
- STOP-ATR-GAP: 39
- CHAND: 151
- CHAND-GAP: 43
- TIME-10: 43
- TIME-21: 4
- STOP: 28
- STOP-GAP: 4
- Buys shrunk to the $300 cap: 277 of 720 buys (sized notional before shrinking $117,697 in total; the other 443 buys were sized under $300). Verified from the trade log — an earlier draft of this report printed 93,057 here, which was a counter that fired per candidate evaluation, not per buy; corrected Dec 5.
- Candidate evaluations skipped (the buy loop scans the ranked candidate list each day, so these count evaluations, not distinct buy attempts): sized notional < $100: 93; cash (would leave < $150): 109,073 — the cash figure is dominated by cash-constrained days when the loop scans the whole list. Same correction as the shrink count above.
- Loser-bench triggers: 0; days with a buy-bar candidate: 735; total candidate signals >= buy bar: 157002

## Variant 2 — coverage window (Jun 1 to Dec 4, 2026), news-gated entries

| Metric | Gated +5% only (V1, quick-profit) | Shell + +5% gated (V2) |
|---|---:|---:|
| Realized P&L | $+143.78 | $+3.14 |
| Realized return | +7.19% | +0.16% |
| Final value | $2,143.00 | $2,002.36 |
| Total return | +7.15% | +0.12% |
| Unrealized P&L (open positions) | $-0.78 | $-0.79 |
| Avg capital deployed | $658.40 (32.9%) | $648.77 (32.4%) |
| Days in market | 121/131 (92.4%) | 104/131 (79.4%) |
| Max drawdown | -5.08% | -8.41% |
| Buys | 62 | 63 |
| Closed positions | 57 | 59 |
| Win rate (closed) | 49.1% | 44.1% |
| Profit factor | 1.37 | 1.01 |
| Avg win | $19.20 (+1.54R) | $18.52 (+1.08R) |
| Avg loss | $-13.58 (-1.09R) | $-14.49 (-0.79R) |
| Open at end | 5 | 4 |
| Peak simultaneous positions | 6 | 7 |
- SPY buy-and-hold, same window: -3.61% (max drawdown -11.46%).

### V2 exits by reason

- TP5: 26
- STOP-ATR: 8
- STOP-ATR-GAP: 4
- CHAND: 17
- CHAND-GAP: 1
- TIME-10: 3
- Buys shrunk to the $300 cap: 36 of 63 buys (sized $13,857 before shrinking; verified from the trade log — the counter printed 784, which counted candidate evaluations). Candidate evaluations skipped: sized < $100: 2; cash: 1,002 (evaluations, not buy attempts — see the V1 note).

### V2 news-gate coverage (cached data only — no new API calls)

- Gate days: 127; checks: 635 (118 passed, 75 vetoed on known data, 442 UNKNOWN — cache never queried that (date, symbol) and counted as a veto)
- Unknown share of checks: 69.6%
- As in the quick-profit runs, the gated variant is a lower bound on buying activity: the true gated system would have bought more often, because some vetoes are cache gaps, not missing news. The ungated V1 is the clean read on the combination itself.
- Cache provenance (issue #84): news cache 634 day-keys, sha256 a33b4a3033db4b918d986f3cdc0a23fbef4c37352884d32acdf8ecd80329a5bc; adjusted bars cache sha256 5a6aa145157638cca111760a5b70ac4945727adebfd231ca3374399ad8683d41. V2 figures above reproduce only from this cache state — the data/caches branch carries no news_cache_2024_2026.json, so V2 cannot be regenerated from that branch alone.

## Diagnostics — isolating the two deviations from the shell test (full window, score-only)

| Metric | V1 (shrink, no cap) | D1 (skip over $300, no cap) | D2 (shrink, max 6) |
|---|---:|---:|---:|
| Realized P&L | $-167.73 | $+613.91 | $-33.88 |
| Realized return | -8.39% | +30.70% | -1.69% |
| Final value | $1,832.05 | $2,613.04 | $1,989.12 |
| Total return | -8.40% | +30.65% | -0.54% |
| Unrealized P&L (open positions) | $-0.23 | $-0.87 | $+22.99 |
| Avg capital deployed | $1,385.86 (69.3%) | $1,472.80 (73.6%) | $1,328.89 (66.4%) |
| Days in market | 734/735 (99.9%) | 734/735 (99.9%) | 734/735 (99.9%) |
| Max drawdown | -31.84% | -27.93% | -25.97% |
| Buys | 720 | 1078 | 610 |
| Closed | 715 | 1068 | 604 |
| Win rate | 43.8% | 48.1% | 42.9% |
| Profit factor | 0.97 | 1.08 | 0.99 |
| Peak simultaneous positions | 10 | 13 | 6 |
- D1 skipped 60,502 candidate evaluations whose sized notional exceeded $300 (V1 shrunk 277 actual buys instead). The V1-minus-D1 gap is the measured effect of shrink-vs-skip.
- D2 was blocked by the 6-position cap on 271 days; the V1-minus-D2 gap is the measured effect of the count cap. Peak positions confirm the cap bound: D2 peak 6 vs V1 peak 10.)

## Did +5% neuter the Chandelier, or save profits it would have given back?

Counterfactual: every stock position the combined rules exited at +5% was replayed from its TP5 exit date under shell-only exits (ATR stop, Chandelier, TIME-10, TIME-21 — no +5%), starting from the exact stop / Chandelier / hold-days it had at the TP5 exit. This is what the shell alone would have done with the same position.

### V1 (full window)

- +5% exits (stocks): 282
- Actual realized from those exits: $+4,803.87
- Shell-only counterfactual realized from the same positions: $+5,148.37
- Net effect of the +5% exit on those positions: $-344.50 — on these positions the +5% exit LEFT money on the table vs the shell alone (the shell would have made $344.50 more). But the split matters: it saved money on 162 of 282 positions and lost on 119 — and the 119 included the huge runners the Chandelier rode (in the shell-only run, MU +$156 and SNDK +$153 were TIME-21 / CHAND exits; +5% caps those at ~$15–25).
- Counterfactual better than +5%: 119 positions; worse: 162; same: 1
- Median per-position difference (counterfactual minus actual): $-4.49
- What the shell alone would have done with them: CHAND: 129, CHAND-GAP: 32, OPEN: 5, STOP-ATR-GAP: 3, TIME-10: 6, TIME-21: 107

### V2 (Jun–Dec 2026, gated)

- +5% exits (stocks): 26
- Actual realized from those exits: $+481.41
- Shell-only counterfactual realized from the same positions: $+337.50
- Net effect of the +5% exit on those positions: $+143.91 — on these positions the +5% exit SAVED money vs the shell alone (the shell would have made $143.91 less).
- Counterfactual better than +5%: 9 positions; worse: 17; same: 0
- Median per-position difference (counterfactual minus actual): $-10.08
- What the shell alone would have done with them: CHAND: 14, CHAND-GAP: 3, OPEN: 2, TIME-21: 7

## Top 5 best V1 closed positions (by realized P&L)

- DELL: 2024-02-26 -> 2024-03-01, $92.62 -> $124.59, $+103.55 (+5.48R), TP5, score 5/5
- AAL: 2024-11-15 -> 2024-12-05, $14.22 -> $17.38, $+61.23 (+3.06R), TP5, score 5/5
- IBM: 2026-05-26 -> 2026-05-29, $254.55 -> $297.80, $+50.97 (+2.76R), TP5, score 5/5
- AVGO: 2024-06-11 -> 2024-06-13, $143.82 -> $167.90, $+50.23 (+3.22R), TP5, score 5/5
- ABNB: 2025-02-13 -> 2025-02-14, $139.64 -> $161.42, $+46.79 (+2.63R), TP5, score 5/5

## Top 5 worst V1 closed positions (by realized P&L)

- RBLX: 2024-05-06 -> 2024-05-09, $39.58 -> $29.92, $-65.97 (-3.30R), STOP-ATR-GAP, score 5/5
- CHTR: 2026-04-24 -> 2026-04-27, $233.00 -> $178.91, $-57.75 (-2.89R), STOP-ATR-GAP, score 5/5
- HPQ: 2026-10-23 -> 2026-10-30, $33.65 -> $27.30, $-49.94 (-2.50R), STOP-ATR-GAP, score 5/5
- SWKS: 2024-04-30 -> 2024-05-01, $107.29 -> $91.07, $-45.35 (-2.87R), STOP-ATR-GAP, score 5/5
- LYFT: 2025-02-11 -> 2025-02-12, $15.27 -> $12.28, $-42.88 (-2.14R), STOP-ATR-GAP, score 5/5

## Top 5 best V2 closed positions (by realized P&L)

- IT: 2026-07-31 -> 2026-08-04, $148.59 -> $185.79, $+42.95 (+2.15R), TP5, score 5/5
- JKHY: 2026-10-27 -> 2026-11-04, $160.31 -> $179.16, $+35.28 (+2.17R), TP5, score 5/5
- LMT: 2026-10-19 -> 2026-10-22, $540.97 -> $589.91, $+27.14 (+2.28R), TP5, score 5/5
- CTSH: 2026-10-16 -> 2026-10-22, $66.89 -> $73.72, $+26.50 (+1.32R), TP5, score 5/5
- META: 2026-09-04 -> 2026-09-09, $612.35 -> $653.69, $+20.25 (+1.05R), TP5, score 5/5

## Top 5 worst V2 closed positions (by realized P&L)

- SWKS: 2026-10-30 -> 2026-11-04, $87.73 -> $73.28, $-49.41 (-2.57R), STOP-ATR-GAP, score 5/5
- CRM: 2026-10-16 -> 2026-10-29, $250.51 -> $230.16, $-24.13 (-1.21R), STOP-ATR-GAP, score 5/5
- WDAY: 2026-06-04 -> 2026-06-09, $152.68 -> $135.03, $-20.00 (-1.00R), STOP-ATR, score 4/5
- NXPI: 2026-11-02 -> 2026-11-06, $264.43 -> $242.16, $-20.00 (-1.00R), STOP-ATR, score 5/5
- EFX: 2026-06-03 -> 2026-06-11, $173.75 -> $160.39, $-20.00 (-1.00R), STOP-ATR, score 5/5

## Ending open positions (marked at last close)

### V1

- BRO: 3.8462 sh @ $78.00 entry, last $75.26, value $289.46, realized so far $+0.00
- HOLX: 3.9635 sh @ $75.69 entry, last $76.01, value $301.27, realized so far $+0.00
- MKC: 5.6408 sh @ $49.74 entry, last $49.14, value $277.19, realized so far $+0.00
- PCG: 21.3523 sh @ $14.05 entry, last $14.57, value $311.10, realized so far $+0.00
- ZBH: 2.7599 sh @ $108.70 entry, last $109.18, value $301.32, realized so far $+0.00

### V2

- GE: 0.8786 sh @ $341.44 entry, last $336.82, value $295.94, realized so far $+0.00
- HD: 0.8333 sh @ $360.00 entry, last $356.79, value $297.33, realized so far $+0.00
- LDOS: 2.0849 sh @ $143.89 entry, last $140.67, value $293.29, realized so far $+0.00
- PCG: 21.4592 sh @ $13.98 entry, last $14.57, value $312.66, realized so far $+0.00

## Data coverage

- Universe: 521 symbols + SPY; usable (>=21 in-window bars, last bar >= Nov 1, 2026): 510; stale: 11; no bars at all: 0; feed used: iex (default) + split-adjusted
- Stale (last bar date shown): AVB (657 bars, last 2026-08-14), BK (598 bars, last 2026-05-20), CTRA (588 bars, last 2026-05-06), DAY (503 bars, last 2026-02-03), EA (649 bars, last 2026-08-04), EQR (658 bars, last 2026-08-17), HOLX (566 bars, last 2026-04-06), KVUE (711 bars, last 2026-10-30), MMC (510 bars, last 2026-01-13), PSKY (292 bars, last 2026-10-05), WBD (692 bars, last 2026-10-05)
- Trading days simulated (V1): 735 (2024-01-02 to 2026-12-04); (V2): 131 (2026-06-01 to 2026-12-04)

## Model assumptions (chosen where the rules were ambiguous)

- Decisions once per day at the close; the live bot runs hourly, but every signal comes from daily bars, so the daily step is the faithful model. Buys execute at the next bar's open (the live bot waits until 07:00 PT; the open is the clean approximation).
- One position per symbol at a time; the live bot can add to a holding, the simulation does not.
- Exit check order within a day: gap (open below stop / Chandelier) -> intraday touch of stop / Chandelier -> +5% at the close -> TIME-21 -> TIME-10. A day where the low touches the stop but the close is up 5% exits at the stop, not the profit target.
- "SPY down >1% on the day" is measured at the decision close (close vs prior close); "below MA5" is close vs the 5-day moving average of closes, both known at the decision close.
- Crypto (BTC/USD, ETH/USD) is scored and traded on the stock trading calendar at $100 notional, -5% stop, +5% exit, executed at the next day's open. Crypto stops do not bench (the bench counts ATR-stop exits only).
- The news gate in V2 is evaluated when a buy is affordable (cash beyond the $150 reserve covers at least the $100 minimum notional); with no position-count cap there is no slot test. Gate lookups are cache-only; unknown (date, symbol) counts as a veto.
- No commissions/fees; no slippage except the gap-aware stop (open below the stop fills at the open).

## Caveats — read before trusting the number

- **One window is one sample.** The full window is a single 3-year sample (strong bull market plus the 2025-2026 drawdown); the gated window is a single 6-month down window. A good result here does NOT prove the combination — it only checks it against the two components tested separately on the same data. Do not tune thresholds on this window to make the number look better.
- **Survivorship bias.** universe.txt is today's S&P 500 (Dec 2025) applied to 2024-2026. Names that were delisted, acquired, or dropped from the index since 2024 are missing, which flatters the result.
- **Warm-up data.** Bars from Nov-Dec 2023 are used only to compute MA20/RSI/ATR for early Jan 2024 decisions. No trade is placed before Jan 2024 and no future data is used at any decision.
- **No look-ahead.** Every signal uses closes through the decision day only; execution is at the next open; the Chandelier ratchet uses the prior bar's value; the news gate filters articles to created_at <= decision close.
- **Daily-close decisions vs the hourly live bot.** The live bot checks positions hourly and can exit intraday on a stop touch; this sim checks once per day. The live bot also does real-world research (fresh catalyst) before buying; V1 buys every score-qualified name, so it is an upper bound on trade frequency.
- **V2 gate coverage.** The news cache holds only 40 query dates in Jun–Dec 2026; most gate checks in V2 are unknown and counted as vetoes. V2 is a lower bound on gated buying activity, not a clean read on the gate.

## Verdict

**The combination as written in STRATEGY.md is worse than both components separately — do not trade it live on Monday without changing the shrink rule.**

- Full window: V1 −8.40% (realized −$167.73, PF 0.97) vs shell-only −2.11% (realized −$90.57, PF 0.98). On realized trading the combination loses to the shell alone.
- Gated window: V2 +0.12% (realized +$3.14, PF 1.01) vs +5%-only +7.15% (realized +$143.78, PF 1.37). Adding the shell to +5% hurt on this window.
- The dominant cause is the **shrink rule**, isolated cleanly by D1: skipping over-cap names instead of shrinking them is worth ~39 points (D1 +30.65% vs V1 −8.40%, same rules otherwise). Mechanism: shrinking a quiet name into a $300 position leaves it with a tight stop (2×ATR is a small % of price for quiet names) that normal noise hits constantly, while tying up $300 of cash for only a few dollars of risk. D1 avoids quiet names entirely — it only trades names whose 2×ATR stop is ≥6.7% of price — and deploys less cash per trade, holding up to 13 positions. D1's gain is realized (+$613.91, spread across all three years, biggest in 2026) and not a single-trade artifact (514 wins, avg win $16.16).
- The **no-count-cap rule** is the second cause, isolated by D2: max 6 is worth ~8 points (D2 −0.54% vs V1 −8.40%).
- The **+5%-vs-Chandelier interaction is mixed and window-dependent**, not the main story: on V1's 282 TP5 exits the +5% exit cost $344.50 net vs shell-only (it saved money on 162 positions, median −$4.49 each, but lost on the 119 that included the huge 2025 runners); on V2's 26 TP5 exits it saved $143.91. So +5% neuters the Chandelier on big runners in bull markets and saves profits in down windows.
- Note the asymmetry that matters for the fix: D1 (shell + TP5 + skip + no cap) at +30.65% is far better than shell-only (−2.11%). The combination CAN work — but only with the skip rule, not the shrink rule. The one-line fix is to change STRATEGY.md's "shrink to $300" to "skip" (as the shell test did). The no-cap rule also costs ~8 points, but Ben removed the cap deliberately ("it inhibits you from making good plays") — that one is his call; the shrink fix is the urgent one.
- STRATEGY.md currently says "if the test shows the combination is worse than the shell alone, the +5% exit goes." That prescribed fix does NOT match the evidence: the +5% exit is not the main cause (mixed, window-dependent); the shrink rule is (~39 points). Dropping +5% while keeping shrink would keep the losing rule. The evidence says drop **shrink**, keep +5% and the shell, and re-test before Monday.

