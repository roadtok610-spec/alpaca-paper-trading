# Walk-forward simulation — quick-profit variants, Jun 1 to Dec 4, 2026

Ben's direction (Dec 4, 2026): "be less risk averse — sell when you can make a quick profit." The variant as implemented: replace the "+10% trim half" rule with a **full exit at +5%** (V1, V2) or **+3%** (V3). The **-5% stop-loss is unchanged**, so "less risk averse" here means only "takes profit sooner" — the downside rule is exactly as risk-averse as before. Everything else is the same model as the news-gated Run B (same window, $2,000 start from flat, $250 positions, chasing guard, SPY-direction check, loser bench, buys at next open, stops at open/low/close, no look-ahead, 48h news gate). No orders were placed.

## Headline — does faster profit-taking help?

| Metric | Score-only Run B | Gated Run B | V1 gated +5% cap 6 | V2 gated +5% no cap | V3 gated +3% cap 6 | S1 ungated +5% cap 6 | S2 ungated +5% no cap | S3 ungated +3% cap 6 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Final value | $1,785.31 | $1,840.73 | $2,143.00 | $2,146.57 | $2,124.49 | $2,017.03 | $2,078.06 | $2,061.52 |
| Return | -10.73% | -7.96% | +7.15% | +7.33% | +6.22% | +0.85% | +3.90% | +3.08% |
| Max drawdown | -12.72% | -8.96% | -5.08% | -5.07% | -4.48% | -9.09% | -10.88% | -8.63% |
| Buys | 42 | 35 | 62 | 64 | 64 | 120 | 145 | 137 |
| Closed positions | 36 | 29 | 57 | 59 | 60 | 114 | 139 | 132 |
| Profit exits (full) | 0 | 0 | 28 | 29 | 34 | 46 | 59 | 68 |
| Stops | 36 | 29 | 29 | 30 | 26 | 68 | 80 | 64 |
| Win rate (closed) | 11.10% | 20.70% | 49.12% | 49.15% | 56.67% | 40.35% | 42.45% | 51.52% |
| Profit factor | 0.07 | 0.13 | 1.37 | 1.36 | 1.38 | 1.00 | 1.06 | 1.08 |
| Realized P&L | $-386.38 | $-282.11 | $143.78 | $147.35 | $135.82 | $-3.40 | $57.64 | $69.47 |
| Avg win | $6.90 | $7.08 | $19.20 | $19.09 | $14.45 | $19.00 | $18.47 | $13.51 |
| Avg win (R) | ~+0.55R | +0.57R | +1.54R | +1.53R | +1.16R | +1.52R | +1.55R | +1.08R |
| Avg loss | $-12.94 | $-14.11 | $-13.58 | $-13.55 | $-13.67 | $-12.91 | $-12.90 | $-13.27 |
| Avg loss (R) | ~-1.04R | -1.13R | -1.09R | -1.08R | -1.09R | -1.03R | -1.06R | -1.06R |
| Open at end | 6 | 6 | 5 | 5 | 4 | 6 | 6 | 5 |
- SPY buy-and-hold, same window: -3.61% (max drawdown -11.46%).
- V2 peak simultaneous positions: 7 (cash-bound, not cap-bound); V1 peak: 6; S2 peak: 9.

## How to read it

The profit rule changes the payoff shape, not just the win rate. A profit exit triggers on the CLOSE, so a name that gaps from below +5% to well above it in one day banks the whole move: the average winning trade in the variants is +1.52R to +1.55R at the +5% target (V1's best was IT, +5.01R in four days on an earnings gap), while the average loss is only -1.03R to -1.09R (stops mostly cap at -1.00R; gaps through the stop are the exception). So the breakeven win rate at +5% is about 41%, not 50% — S1 sits almost exactly on it (40.4% win rate, profit factor 1.00). At +3% the average win is +1.08R to +1.16R against a -1.06R to -1.09R loss, so breakeven is about 50% — V3/S3 clear it (56.7% / 51.5%).

The direction is unambiguous on this window: all six variants beat both baselines. The clean comparison is the ungated one (S1/S2/S3 vs score-only Run B, -10.73%): the profit rule alone is worth roughly +11 to +15 points, turning a losing system roughly breakeven to mildly positive — still roughly in line with SPY (-3.61%), not ahead of it. The gated variants look better still (+6.2% to +7.3%), but that gap over the ungated runs CANNOT be attributed to the news gate: the gated runs were forced by cache gaps to trade a much smaller subset (62–64 buys vs 120–145 ungated), and a smaller, cache-determined subset can look better by luck of the draw. In Run B the fully-cached gate was worth about +2.8 points; the extra ~3 points here is as likely the cache subset as the gate.

The question this test answers is the DIRECTION (does taking profit sooner help at all on this window), not the optimal percentage — see the caveats.

## News-gate coverage — the gated variants are cache-limited

The gate was answered ONLY from the precomputed table built from news_cache_2024_2026.json. **No new news API calls were made.** The cache holds only 39 distinct query dates in Jun–Dec 2026, because the previous gated runs only evaluated the gate on days they had a free slot. The quick-profit variants free slots much faster (every winner exits at +5%), so they ask the gate on many days the cache never queried. A (date, symbol) the cache never queried is UNKNOWN and was treated as a veto.

| Variant | Gate days | Checks | Passed | Vetoed | Unknown (cache gap) |
|---|---:|---:|---:|---:|---:|
| V1 | 123 | 615 | 113 | 502 | 426 |
| V2 | 131 | 655 | 118 | 537 | 462 |
| V3 | 128 | 640 | 109 | 531 | 457 |

Consequence: the gated variant numbers are honest lower bounds on buying activity — the true gated system would have bought more often than these runs show, because some vetoes are cache gaps, not missing news. The ungated S1/S2/S3 runs are the clean read on the profit rule itself (they depend only on cached bars). If the gated and ungated variants agree on direction, the conclusion is robust; if they disagree, the gate coverage is the suspect, not the profit rule.

## Top 5 best V1 closed positions (by realized P&L)

- IT: 2026-07-31 -> 2026-08-04, $148.59 -> $185.79, $+62.59 (+5.01R), PROFIT, score 5/5
- JKHY: 2026-10-27 -> 2026-11-04, $160.31 -> $179.16, $+29.40 (+2.35R), PROFIT, score 5/5
- DELL: 2026-09-04 -> 2026-09-11, $513.78 -> $567.29, $+26.04 (+2.08R), PROFIT, score 5/5
- CTSH: 2026-10-16 -> 2026-10-22, $66.89 -> $73.72, $+25.53 (+2.04R), PROFIT, score 5/5
- Q: 2026-06-18 -> 2026-06-22, $160.45 -> $175.64, $+23.67 (+1.89R), PROFIT, score 5/5

## Top 5 worst V1 closed positions (by realized P&L)

- SWKS: 2026-10-30 -> 2026-11-04, $87.73 -> $73.28, $-41.18 (-3.29R), STOP-GAP, score 5/5
- MOH: 2026-11-18 -> 2026-11-19, $219.46 -> $206.87, $-14.34 (-1.15R), STOP-GAP, score 5/5
- RF: 2026-07-13 -> 2026-09-01, $31.22 -> $29.55, $-13.37 (-1.07R), STOP-GAP, score 5/5
- APD: 2026-07-02 -> 2026-07-16, $306.46 -> $291.14, $-12.50 (-1.00R), STOP, score 5/5
- GIS: 2026-11-23 -> 2026-12-03, $34.78 -> $33.04, $-12.50 (-1.00R), STOP, score 5/5

## What the old trim rule left on the table (baseline gated Run B, reconstructed from its trade log)

- Closed positions in the baseline: 29; trims at +10%: 10; still open at Dec 4: 6.
- Reached +5% on a close during holding: 12 of 29 closed positions; of those, 12 later stopped out — they had a profit and gave it back.
- Profit given back (would-be +5% exit minus actual realized, summed over the positions that reached +5% and then stopped): $+280.13. Total would-be profit at the first +5% close for those positions: $+212.37.
- Reached +3% on a close during holding: 13 closed positions; given back after reaching +3%: $+255.01.
- Still-open positions that reached +5% (would have been banked and the slot freed under V1): 4 of 6, worth $1,140.94 at Dec 4 closes; reached +3%: 4.
- Largest give-backs (symbol, entered, exited, would-be +5% profit, actual realized, given back):
  - PODD: 2026-06-29 -> 2026-08-05, would-be $+14.46, actual $-47.75, gave back $+62.21
  - ANET: 2026-08-06 -> 2026-09-03, would-be $+23.50, actual $-12.50, gave back $+36.00
  - DKNG: 2026-06-10 -> 2026-06-17, would-be $+17.84, actual $-12.50, gave back $+30.34
  - INCY: 2026-06-08 -> 2026-06-18, would-be $+14.01, actual $-12.50, gave back $+26.51
  - PNC: 2026-06-11 -> 2026-09-24, would-be $+13.60, actual $-12.50, gave back $+26.10

## Ending open positions, V1 (marked at last close)

- ALL: 0.9345 sh @ $267.52 entry, last $267.39, value $249.88, realized so far $+0.00
- GE: 0.7322 sh @ $341.44 entry, last $336.82, value $246.62, realized so far $+0.00
- HD: 0.6944 sh @ $360.00 entry, last $356.79, value $247.77, realized so far $+0.00
- LDOS: 1.7374 sh @ $143.89 entry, last $140.67, value $244.41, realized so far $+0.00
- PCG: 17.8827 sh @ $13.98 entry, last $14.57, value $260.55, realized so far $+0.00

## Caveats — read before trusting the number

- **Threshold selection on one 6-month window.** Testing +5% and +3% on a single Jun–Dec 2026 window answers the DIRECTION (does faster profit-taking help at all), not the optimal percentage. Picking the best of two thresholds on this window and treating it as the rule would be overfitting — the window is one sample, and it was a down window (SPY -3.61%).
- **The -5% stop was NOT changed.** "Less risk averse" here means only "takes profit sooner." The downside rule is exactly as before, and gap-downs through the stop (e.g. the FDX -21% gap in the gated baseline) still cost more than 1R.
- **Survivorship bias.** universe.txt is today's S&P 500 applied to the past; names delisted, acquired, or dropped from the index since 2026 are missing, which flatters every variant equally.
- **No look-ahead.** Every signal uses closes through the decision day only; execution is at the next open; news is filtered to created_at <= decision close 21:00 UTC, from cached articles only.
- **Gated variants are cache-limited** (see the coverage section): unknown gate checks were vetoed, so V1/V2/V3 bought less than the true gated system would. The ungated S-runs are the clean comparison for the profit rule.
- **No time stop, no other change.** The variants keep the no-time-stop behaviour of the baselines, so positions that never reach +5% or -5% still sit. V2 removes the position cap (as the live bot now does); its practical limit is cash (buys leaving < $150 virtual cash are refused).

