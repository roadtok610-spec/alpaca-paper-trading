# Issue #17 — trim-half at +5% vs +10% full exit (D1 variants), Dec 6 2026

Question: the +5% full exit truncates the right tail that pays for the losing trades (Dec 5 counterfactual: on V1's 282 TP5 exits it cost $344.50 net vs the shell alone, losing on the 119 positions that included the huge 2025 runners). Does selling half at +5% and letting the rest ride — or moving the full exit to +10% — keep more of the tail without giving the profits back?

Baseline is D1 (ATR risk shell + skip over-$300 buys + no position cap, full window Jan 1 2024 -> Dec 4 2026, score-only entries): +30.65%, realized +$613.91, profit factor 1.08. Crypto rules unchanged in all variants (fixed $100 notional, -5% stop, +5% exit). Pure simulation on historical bars — no orders were placed.

## Variants vs D1 — full window

| Metric | D1 (+5% full) | T1 (trim half at +5%) | T2 (+10% full) |
|---|---:|---:|---:|
| Final value | $2,613.04 | $2,910.20 | $2,424.38 |
| Return | +30.65% | +45.51% | +21.22% |
| Max drawdown | -27.93% | -30.87% | -31.54% |
| Buys | 1078 | 863 | 763 |
| Closed positions | 1068 | 850 | 754 |
| Win rate (closed) | 48.1% | 45.4% | 37.4% |
| Profit factor | 1.08 | 1.15 | 1.06 |
| Realized P&L | $+613.91 | $+865.59 | $+381.90 |
| Avg win | $16.16 (+0.88R) | $17.00 (+0.95R) | $22.70 (+1.31R) |
| Avg loss | $-13.88 (-0.76R) | $-12.28 (-0.71R) | $-12.75 (-0.72R) |
| Open at end | 10 | 13 | 9 |
| Peak simultaneous positions | 13 | 21 | 11 |
| Top-10 wins sum | $+476.79 | $+726.50 | $+602.37 |
| Top-10 share of realized P&L | 77.7% | 83.9% | 157.7% |
- SPY buy-and-hold, same window: +54.20% (max drawdown -19.00%).

### By year (entered / closed / realized P&L)

| Year | D1 | T1 | T2 |
|-----:|---:|---:|---:|
| 2024 | 340 / 332 / $+18.64 | 267 / 260 / $+20.96 | 246 / 240 / $-239.07 |
| 2025 | 341 / 341 / $+159.84 | 262 / 258 / $+215.18 | 225 / 224 / $+116.13 |
| 2026 | 397 / 395 / $+435.43 | 334 / 332 / $+629.44 | 292 / 290 / $+504.84 |

### Exits by reason

- TP5: D1 491, T1 34, T2 37
- TP10: D1 0, T1 0, T2 208
- STOP-ATR: D1 104, T1 69, T2 66
- STOP-ATR-GAP: D1 45, T1 34, T2 34
- CHAND: D1 222, T1 360, T2 209
- CHAND-GAP: D1 93, T1 122, T2 78
- TIME-10: D1 55, T1 54, T2 57
- TIME-21: D1 8, T1 121, T2 17
- STOP: D1 44, T1 50, T2 42
- STOP-GAP: D1 6, T1 6, T2 6
- T1 TRIM5 events (half sold at +5%): 353

### T1 — what happened to the trimmed positions

- Positions that trimmed: 349
- Their total realized P&L (trim + final exit): $+6,169.54
- Final exit reasons for trimmed positions: CHAND: 175, CHAND-GAP: 36, STOP-ATR-GAP: 4, TIME-10: 17, TIME-21: 117

## Top 5 best closed positions (by realized P&L)

### D1

- AAL: 2024-11-15 -> 2024-12-05, $14.22 -> $17.38, $+61.23 (+3.06R), TP5, score 5/5
- CRM: 2026-08-20 -> 2026-08-27, $205.22 -> $252.05, $+57.14 (+2.86R), TP5, score 5/5
- APP: 2024-02-05 -> 2024-02-15, $45.60 -> $58.50, $+56.37 (+2.82R), TP5, score 5/5
- SNDK: 2025-09-03 -> 2025-09-04, $51.92 -> $62.50, $+53.94 (+2.70R), TP5, score 4/5
- ORCL: 2026-05-29 -> 2026-06-01, $209.00 -> $248.15, $+46.07 (+2.30R), TP5, score 5/5

### T1

- SNDK: 2025-08-15 -> 2025-09-16, $43.06 -> $91.55, $+115.44 (+5.77R), TIME-21 (trimmed), score 5/5
- NIO: 2024-09-05 -> 2024-10-04, $4.41 -> $6.77, $+76.72 (+3.84R), TIME-21 (trimmed), score 4/5
- SNDK: 2025-12-26 -> 2026-01-28, $259.60 -> $527.63, $+70.41 (+3.52R), TIME-21 (trimmed), score 4/5
- DDOG: 2026-04-22 -> 2026-05-21, $129.59 -> $218.04, $+69.61 (+3.48R), TIME-21 (trimmed), score 4/5
- SMCI: 2024-01-23 -> 2024-02-16, $43.60 -> $84.03, $+69.01 (+3.45R), CHAND (trimmed), score 4/5

### T2

- LYFT: 2024-10-14 -> 2024-11-07, $13.46 -> $17.69, $+80.40 (+4.02R), TP10, score 4/5
- PAYC: 2026-07-31 -> 2026-08-06, $160.28 -> $215.97, $+67.75 (+3.39R), TP10, score 5/5
- TTD: 2024-02-13 -> 2024-02-16, $71.39 -> $88.93, $+62.78 (+3.14R), TP10, score 5/5
- PLTR: 2025-02-03 -> 2025-02-04, $80.12 -> $103.83, $+62.21 (+3.11R), TP10, score 5/5
- AAL: 2024-11-15 -> 2024-12-05, $14.22 -> $17.38, $+61.23 (+3.06R), TP10, score 5/5

## Caveats — read before trusting the number

- **One window is one sample.** The full window is a single 3-year sample (strong bull market plus the 2025-2026 drawdown). A good result here does NOT prove the variant — it only checks it against D1 on the same data. Do not tune thresholds on this window to make the number look better.
- **Survivorship bias.** universe.txt is today's S&P 500 (Dec 2025) applied to 2024-2026. Names that were delisted, acquired, or dropped from the index since 2024 are missing, which flatters the result.
- **Warm-up data.** Bars from Nov-Dec 2023 are used only to compute MA20/RSI/ATR for early Jan 2024 decisions. No trade is placed before Jan 2024 and no future data is used at any decision.
- **No look-ahead.** Every signal uses closes through the decision day only; execution is at the next open; the Chandelier ratchet uses the prior bar's value.
- **Daily-close decisions vs the hourly live bot.** The live bot checks positions hourly and can exit intraday on a stop touch; this sim checks once per day. The live bot also does real-world research (fresh catalyst) before buying; this sim buys every score-qualified name, so it is an upper bound on trade frequency.
- **No commissions/fees; no slippage** except the gap-aware stop (open below the stop fills at the open). Trims execute at the close with no slippage — the live bot would sell the trimmed half at the market, so real trim fills would be slightly worse.
- **T1 CSV `realized_pnl_usd` is leg P&L, not position P&L.** Summing all non-BUY rows in the T1 trade log gives $889.59, not the $865.59 headline, because it includes $24.09 of trim P&L on 4 still-open trimmed positions (AKAM 2026-11-20, CHTR 2026-11-18, GNRC 2026-11-19, TTWO 2026-11-27). On trimmed final-exit rows the R column is the position total while `realized_pnl_usd` is leg-only. The $865.59 headline is the closed-position total; do not re-derive it by summing the CSV.

## Verdict

**Adopt T1 (trim half at +5%), reject T2 (+10% full exit).**

T1 beats D1 on the pre-registered P&L metrics, but not on every metric: win rate (45.4% vs 48.1%) and top-10 concentration (83.9% vs 77.7%) are worse, as is max drawdown.

- Realized P&L $+865.59 vs D1 $+613.91 (+$251.68, +41%); profit factor 1.15 vs 1.08; return +45.51% vs +30.65%.
- It wins in all three years (2024 +$20.96 vs +$18.64; 2025 +$215.18 vs +$159.84; 2026 +$629.44 vs +$435.43), so it is not a single-year artifact.
- The mechanism is exactly what the issue hypothesized: the trimmed remainders rode the runners D1 capped. SNDK 2025-08-15 -> 2025-09-16 trimmed half at $45.52 (+5.7%) and the rest rode to $91.55 (+112%) for +$115.44 total (5.77R) — under D1 the same name capped at +$11.15. The 349 trimmed positions total +$6,169.54 realized; the untrimmed remainder of the book is what still loses money.
- Costs, all real: max drawdown -30.87% vs D1 -27.93% (~3 points worse — riding halves stay exposed longer); top-10 win concentration rises to 83.9% (from 77.7%), so the book depends even more on a few runners; positions are held longer (TIME-21 exits 121 vs D1's 8) and peak simultaneous positions reach 21, tying up cash (863 buys vs D1's 1,078).

T2 is a clear reject: realized +$381.90 and return +21.22% are both worse than D1, max drawdown is worse still (-31.54%), and 2024 goes deeply negative (-$239.07). Moving the full exit to +10% keeps the tail but gives too much back on the way there.

What "adopt" means here: T1 is the recommended live-rule candidate, not a live change. This PR is diagnostic only — STRATEGY.md is untouched. Two things stand between T1 and live trading: (1) trade.py currently sells full positions, so partial sells need implementing (a follow-up issue for the helper or a later run); (2) the drawdown and concentration costs above, and the one-window caveat — T1 was tested on the same single 3-year sample as D1, so it inherits the survivorship bias and the single-sample risk. Ben decides whether the +41% realized gain is worth ~3 points of drawdown and higher concentration.

