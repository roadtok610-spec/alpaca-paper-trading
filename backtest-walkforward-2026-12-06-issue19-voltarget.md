# Issue #19 — volatility-targeting overlay on the D1 book (Barroso & Santa-Clara), Dec 6 2026

Question: D1 takes the same $20 risk per trade regardless of market volatility, so it is fully exposed exactly when momentum crashes cluster — after market declines, in high-volatility panic states (Daniel & Moskowitz 2016). Does scaling each day's new-entry risk by the inverse of trailing realized volatility improve the risk-adjusted result (Barroso & Santa-Clara 2015: scaling a momentum portfolio by the inverse of its trailing 6-month realized volatility to a 12% target nearly doubled Sharpe, 0.53 to 0.97, and cut max drawdown from -97% to -45%)?

Baseline is D1 (ATR risk shell + skip over-$300 buys + no position cap, full window Jan 1 2024 -> Dec 4 2026, score-only entries): +30.65%, realized +$613.91, max drawdown -27.93%, profit factor 1.08. Crypto rules unchanged in all variants (fixed $100 notional, -5% stop, +5% exit). Pure simulation on historical bars — no orders were placed.

## Pre-registered design and pass criteria

V1 (primary, Barroso & Santa-Clara form): scale each decision day's new stock-entry risk by min(1, 0.12 / annualized 126-day realized vol of D1's own daily returns). Two-pass: the scale series is derived from the D1 run's equity curve, then applied to a fresh run. Scale = 1.0 during the ~126-day warm-up.

V2 (Design-1 form, Dec 4 report section 1c / Design 1): scale = min(1, 0.20 / annualized SPY 21-day realized vol), computed from SPY closes in the bars cache.

In both variants the scale applies to new stock entries only (risk = $20 x scale); existing positions are not resized and crypto is untouched. No look-ahead: a day's scale uses returns through that day's close only.

Pass criteria, fixed before running: ADOPT a variant if Sharpe improves vs D1 AND max drawdown is shallower than D1 AND realized P&L is no more than 25% below D1; REJECT if Sharpe worsens OR max drawdown deepens OR realized P&L falls more than 25% below D1. Sharpe is annualized from daily equity-curve returns, mean / sample-std x sqrt(252), risk-free 0.

## Variants vs D1 — full window

| Metric | D1 | V1 (strategy vol, 126d / 12%) | V2 (SPY vol, 21d / 20%) |
|---|---:|---:|---:|
| Final value | $2,613.04 | $2,213.50 | $2,664.33 |
| Return | +30.65% | +10.68% | +33.22% |
| Sharpe (annualized, rf 0) | 0.50 | 0.30 | 0.52 |
| Max drawdown | -27.93% | -14.49% | -27.79% |
| Buys | 1078 | 1082 | 1067 |
| Closed positions | 1068 | 1070 | 1056 |
| Win rate (closed) | 48.1% | 42.8% | 47.6% |
| Profit factor | 1.08 | 1.04 | 1.09 |
| Realized P&L | $+613.91 | $+203.81 | $+668.48 |
| Avg win | $16.16 (+0.88R) | $11.29 (+1.08R) | $16.27 (+0.91R) |
| Avg loss | $-13.88 (-0.76R) | $-8.12 (-0.76R) | $-13.59 (-0.76R) |
| Open at end | 10 | 12 | 11 |
| Peak simultaneous positions | 13 | 15 | 13 |
| Top-10 wins sum | $+476.79 | $+346.78 | $+489.67 |
| Top-10 share of realized P&L | 77.7% | 170.1% | 73.3% |
- SPY buy-and-hold, same window: +54.20% (max drawdown -19.00%).

### By year (entered / closed / realized P&L)

| Year | D1 | V1 | V2 |
|-----:|---:|---:|---:|
| 2024 | 340 / 332 / $+18.64 | 345 / 335 / $+144.32 | 336 / 328 / $+37.19 |
| 2025 | 341 / 341 / $+159.84 | 356 / 356 / $-37.77 | 337 / 337 / $+138.58 |
| 2026 | 397 / 395 / $+435.43 | 381 / 379 / $+97.26 | 394 / 391 / $+492.71 |

### Exits by reason

- TP5: D1 491, V1 433, V2 484
- STOP-ATR: D1 104, V1 151, V2 102
- STOP-ATR-GAP: D1 45, V1 56, V2 48
- CHAND: D1 222, V1 234, V2 229
- CHAND-GAP: D1 93, V1 56, V2 83
- TIME-10: D1 55, V1 89, V2 54
- TIME-21: D1 8, V1 16, V2 9
- STOP: D1 44, V1 30, V2 40
- STOP-GAP: D1 6, V1 5, V2 7

### How much the overlay actually bound

- V1: scale < 1 on 609 of 735 decision days; minimum scale 0.40; mean scale over decision days 0.57; buys placed at scale < 1: 871 of 1026 stock buys (mean scale over stock buys 0.56).
  Lowest scales: 2025-08-13 (0.40), 2025-08-14 (0.40), 2025-09-08 (0.41), 2025-09-09 (0.41), 2025-09-11 (0.41).
- V2: scale < 1 on 77 of 735 decision days; minimum scale 0.38; mean scale over decision days 0.97; buys placed at scale < 1: 92 of 985 stock buys (mean scale over stock buys 0.98).
  Lowest scales: 2025-04-24 (0.38), 2025-04-25 (0.38), 2025-04-28 (0.38), 2025-05-02 (0.38), 2025-04-29 (0.38).

## Top 5 best closed positions (by realized P&L)

### D1

- AAL: 2024-11-15 -> 2024-12-05, $14.22 -> $17.38, $+61.23 (+3.06R), TP5, score 5/5
- CRM: 2026-08-20 -> 2026-08-27, $205.22 -> $252.05, $+57.14 (+2.86R), TP5, score 5/5
- APP: 2024-02-05 -> 2024-02-15, $45.60 -> $58.50, $+56.37 (+2.82R), TP5, score 5/5
- SNDK: 2025-09-03 -> 2025-09-04, $51.92 -> $62.50, $+53.94 (+2.70R), TP5, score 4/5
- ORCL: 2026-05-29 -> 2026-06-01, $209.00 -> $248.15, $+46.07 (+2.30R), TP5, score 5/5

### V1

- APP: 2024-02-05 -> 2024-02-15, $45.60 -> $58.50, $+56.37 (+2.82R), TP5, score 5/5
- HBAN: 2024-10-14 -> 2024-11-06, $15.40 -> $17.52, $+36.00 (+3.63R), TP5, score 5/5
- AVGO: 2024-12-12 -> 2024-12-13, $180.93 -> $224.80, $+35.58 (+3.55R), TP5, score 5/5
- SMCI: 2024-01-08 -> 2024-01-09, $29.49 -> $34.37, $+34.49 (+1.72R), TP5, score 4/5
- BIIB: 2026-11-24 -> 2026-12-03, $260.19 -> $308.25, $+32.35 (+3.19R), TP5, score 5/5

### V2

- AAL: 2024-11-15 -> 2024-12-05, $14.22 -> $17.38, $+61.23 (+3.06R), TP5, score 5/5
- CRM: 2026-08-20 -> 2026-08-27, $205.22 -> $252.05, $+57.14 (+2.86R), TP5, score 5/5
- APP: 2024-02-05 -> 2024-02-15, $45.60 -> $58.50, $+56.37 (+2.82R), TP5, score 5/5
- SNDK: 2025-09-03 -> 2025-09-04, $51.92 -> $62.50, $+53.94 (+2.70R), TP5, score 4/5
- ORCL: 2026-05-29 -> 2026-06-01, $209.00 -> $248.15, $+46.07 (+2.30R), TP5, score 5/5

## Caveats — read before trusting the number

- **One window is one sample.** The full window is a single 3-year sample (strong bull market plus the 2025-2026 drawdown). A good result here does NOT prove the variant — it only checks it against D1 on the same data. Do not tune thresholds on this window to make the number look better.
- **Survivorship bias.** universe.txt is today's S&P 500 (Dec 2025) applied to 2024-2026. Names that were delisted, acquired, or dropped from the index since 2024 are missing, which flatters the result.
- **Warm-up data.** Bars from Nov-Dec 2023 are used only to compute MA20/RSI/ATR for early Jan 2024 decisions. No trade is placed before Jan 2024 and no future data is used at any decision.
- **No look-ahead.** Every signal uses closes through the decision day only; execution is at the next open; the Chandelier ratchet uses the prior bar's value. V1's scale series is derived from the D1 run, which is itself computed from closes only — but it is a two-pass approximation: the scale uses D1's realized volatility, not the variant's own. A fully self-consistent version would iterate the vol estimate on the variant's own returns.
- **New entries only.** The overlay scales the risk of buys decided on high-vol days; positions already open keep their entry size, so the book de-risks only as old positions exit and new ones enter smaller. A same-day portfolio-wide resize would need partial sells, which trade.py does not implement.
- **Small-account warning (issue #19).** The independent Oct 2026 replication cited in the issue (donttrade.ca) found vol-scaled momentum improved Sharpe at portfolio scale (0.78 vs 0.37) but its 5-position small-account version failed all of its kill criteria. This test is at this account's scale (up to ~13 simultaneous positions, $20 risk), so the result here is the scale-relevant one — do not import the portfolio-level Sharpe doubling as an expectation.
- **Daily-close decisions vs the hourly live bot.** The live bot checks positions hourly and can exit intraday on a stop touch; this sim checks once per day. The live bot also does real-world research (fresh catalyst) before buying; this sim buys every score-qualified name, so it is an upper bound on trade frequency.
- **No commissions/fees; no slippage** except the gap-aware stop (open below the stop fills at the open).

## Verdict (from the pre-registered criteria)

**V1: REJECT.** Sharpe 0.30 vs D1 0.50 (worse or equal); max drawdown -14.49% vs D1 -27.93% (shallower); realized P&L $+203.81 vs D1 $+613.91 (more than 25% below).

**V2: ADOPT.** Sharpe 0.52 vs D1 0.50 (better); max drawdown -27.79% vs D1 -27.93% (shallower); realized P&L $+668.48 vs D1 $+613.91 (within 25%).

What "adopt" would mean here: the variant is the recommended live-rule candidate, not a live change. This PR is diagnostic only — STRATEGY.md is untouched. A live adoption would need the scale computed in trade.py from the live equity curve (V1) or SPY bars (V2) at each decision, plus Ben's call on whether the risk-adjusted gain is worth the realized give-back and the one-window caveat.

