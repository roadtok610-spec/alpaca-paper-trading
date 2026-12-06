# Walk-forward simulation WITH news gate — Jan 1 2024 to Dec 4 2026

Same model as backtest-walkforward-2024-2026.md (same window, $2,000 start, $250 positions, max 6, -5% stop, +10% trim once, chasing guard, SPY-direction check, loser bench, buys at next open, stops at open/low/close, no look-ahead) with ONE change: the news gate. On a day a buy is considered, the top 5 candidates are checked against the Alpaca News API; a candidate passes only if at least one article for that symbol was created within 48 hours before the decision close (21:00 UTC). Only passing candidates can be bought (max 2 per day, as in the first run). No orders were placed.

## The coverage finding — read this first

The News API holds **no articles before ~April 2026**. Verified Dec 5, 2026: AAPL returns 0 articles for every month Jan 2024 through Mar 2026 (and 0 for MSFT Jan 2024 and multi-symbol Jan 2024 windows), while May–Dec 2026 returns dense coverage (AAPL Dec 1–4, 2026 alone: 10 articles). The Dec 1, 2026 Wells Fargo SNAP price-target note is also absent from the feed — it is a press-wire feed that misses analyst actions. Consequences:

- In the full-window gated run, the gate vetoes everything before ~May 2026 **because the feed has no history there**, not because the candidates lacked catalysts. Run A therefore measures the feed's absence as much as the gate.
- The meaningful head-to-head is **Run B**: both variants restarted Jun 1, 2026 from $2,000 flat with no positions, over the window where news actually exists.
- The 48-hour window is a proxy for the live "fresh catalyst" judgment, and the feed misses analyst actions, so the gated result is a **lower bound** on how often a real catalyst exists — the live bot's web search would pass more candidates.

## Run A — full window (Jan 1, 2024 to Dec 4, 2026)

| Metric | Score-only | News-gated |
|---|---:|---:|
| Final value | $2,387.92 | $1,969.31 |
| Return | +19.40% | -1.53% |
| Max drawdown | -5.11% | -11.65% |
| Buys | 26 | 38 |
| Closed positions | 20 | 32 |
| Win rate (closed) | 25.0% | 21.9% |
| Profit factor | 0.19 | 0.22 |
| Realized P&L | $-145.12 | $-278.80 |
| Avg win | $7.01 | $11.29 |
| Avg loss | $-12.01 | $-14.31 |
| Open at end | 6 | 6 |
- SPY buy-and-hold, same window: +54.20% (max drawdown -19.00%)

### Run A by year (entered / closed / realized P&L)

| Year | Score-only | News-gated |
|-----:|---:|---:|
| 2024 | 12 / 6 / $-40.78 | 0 / 0 / $+0.00 |
| 2025 | 0 / 0 / $+0.00 | 0 / 0 / $+0.00 |
| 2026 | 14 / 14 / $-104.34 | 38 / 32 / $-278.80 |

## Run B — coverage window (Jun 1 to Dec 4, 2026; both restarted from $2,000 flat)

| Metric | Score-only | News-gated |
|---|---:|---:|
| Final value | $1,785.31 | $1,840.73 |
| Return | -10.73% | -7.96% |
| Max drawdown | -12.72% | -8.96% |
| Buys | 42 | 35 |
| Closed positions | 36 | 29 |
| Win rate (closed) | 11.1% | 20.7% |
| Profit factor | 0.07 | 0.13 |
| Realized P&L | $-386.38 | $-282.11 |
| Avg win | $6.90 | $7.08 |
| Avg loss | $-12.94 | $-14.11 |
| Open at end | 6 | 6 |
- SPY buy-and-hold, same window: -3.61% (max drawdown -11.46%)

## How often the news gate bound (full-window gated run)

- Decision days the gate was evaluated: 613
- Candidate evaluations: 3064 (102 passed, 2962 vetoed)
- Veto rate: 96.7% of checked candidates had no fresh article
- News API calls made: 0 (the rest were served from news_cache_2024_2026.json); no 429s encountered
- Coverage-window gated run: 31 gate days, 155 checks, 95 passed, 60 vetoed, 0 API calls

## Top 5 best gated closed positions (full window, by realized P&L)

- NOW: 2026-05-20 -> 2026-06-17, $100.75 -> $95.71, $+23.06 (+1.84R), STOP, score 5/5
- WDAY: 2026-05-21 -> 2026-06-22, $121.51 -> $115.05, $+18.74 (+1.50R), STOP-GAP, score 5/5
- QCOM: 2026-09-10 -> 2026-10-30, $172.13 -> $163.52, $+9.80 (+0.78R), STOP, score 5/5
- DASH: 2026-06-23 -> 2026-10-26, $173.20 -> $164.54, $+7.33 (+0.59R), STOP, score 5/5
- AKAM: 2026-05-08 -> 2026-05-20, $145.45 -> $138.18, $+7.23 (+0.58R), STOP, score 5/5

## Top 5 worst gated closed positions (full window, by realized P&L)

- FDX: 2026-05-28 -> 2026-06-01, $410.00 -> $325.01, $-51.82 (-4.15R), STOP-GAP, score 5/5
- XOM: 2026-05-18 -> 2026-05-27, $157.31 -> $147.22, $-16.03 (-1.28R), STOP-GAP, score 5/5
- MOH: 2026-11-18 -> 2026-11-19, $219.46 -> $206.87, $-14.34 (-1.15R), STOP-GAP, score 5/5
- TRGP: 2026-05-01 -> 2026-05-07, $258.09 -> $244.55, $-13.12 (-1.05R), STOP-GAP, score 5/5
- CRWD: 2026-06-04 -> 2026-06-09, $168.52 -> $160.09, $-12.50 (-1.00R), STOP, score 4/5

## Ending open positions, gated run (full window, marked at last close)

- BDX: 0.7534 sh @ $165.91 entry, last $217.58, value $163.93, realized so far $+13.31
- HD: 0.6944 sh @ $360.00 entry, last $356.79, value $247.77, realized so far $+0.00
- IT: 0.8412 sh @ $148.59 entry, last $189.74, value $159.62, realized so far $+31.29
- JKHY: 0.7797 sh @ $160.31 entry, last $174.54, value $136.10, realized so far $+14.70
- LYFT: 7.8889 sh @ $15.85 entry, last $16.83, value $132.77, realized so far $+12.50
- MPC: 0.5258 sh @ $237.73 entry, last $376.21, value $197.81, realized so far $+13.30

## Interpretation notes (not in the first-run report)

- The gate was evaluated exactly as specified: top 5 candidates by score on days with a free slot and a score-qualified candidate; one news call per such day; fresh = article created within 48h before the 21:00 UTC decision close. Max 2 buys/day was kept from the first run so the gate is the only variable that differs (the task's "buy only the best-scoring candidate that passes" is applied per buy slot, in rank order).
- The gate cannot create an edge the score lacks: it only removes buys. Whether it helps depends on whether fresh-news buys beat stale/no-news buys — see Run B.
- Same caveats as the first run: today's S&P 500 universe applied to the past (survivorship bias); warm-up bars from Nov-Dec 2023 only for early Jan 2024 indicators; no look-ahead (signals from closes through the decision day, execution at the next open, news filtered to created_at <= decision close).

