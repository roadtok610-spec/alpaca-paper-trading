# Issue #31 — Replace the 0-5 score with the 13612W momentum score (Keller & Keuning / VAA) as a diagnostic

Diagnostic variant against D1 (shell + +5% + skip over-$300 + no count cap,
full window Jan 1, 2024 – Dec 4, 2026), same walk-forward harness
(`backtest_walkforward_combined.py`) and window as issue #8. Pure
simulation — no orders placed. **No live-rule change: diagnostic only.
If the verdict favours 13612W, the live change is a separate issue.**

## Failure / evidence

The 0-5 score has no edge in the Jun–Dec 2026 down window
(walk-forward results), and it is structurally a chasing score: it
rewards the 5-day run-up that caused the SNAP stop-out (bought Dec 2,
2026 at +19.1% in 5 days, at 88% of its 5-day range; the score awarded
3 of its 5 points for exactly that run-up). The Dec 4 quant report
(`~/workspace/research_notes/quant-trading-algorithms-paper-account-20261205-0236/report.md`,
sections 1a and 2) ranks un-gated 5-day cross-sectional momentum on
single volatile names as the lowest-EV approach in the set: academic
momentum is 3–12 month, diversified, long/short — not 5-day
single-name. Evidence: `journal/2026-12-04.md` (SNAP post-mortem);
`backtest-walkforward-2026-06-01-quickprofit.md`.

## Expert source

Keller, W. and Keuning, J.W. (2017), "Breadth Momentum and Vigilant
Asset Allocation (VAA): Winning More by Losing Less", SSRN,
doi:10.2139/ssrn.3002624. The 13612W momentum score is a weighted
combination of four return lookbacks: mom = 12*r1m + 4*r3m + 2*r6m +
1*r12m, where r are simple returns over 21/63/126/252 trading days.
The one-month return gets the heaviest weight (12), the twelve-month
return the lightest (1). VAA-G4 backtest 1970–2016: ~17.7% annualised
with max drawdown ~16.1% (Keller and Keuning 2017, Table 2). The Dec 4
report (Design 2) proposes this exact score as the replacement entry
system, with a Jegadeesh–Titman skip of the most recent week in r1m.
Links: https://www.tradingview.com/script/AGViqeuJ-Vigilant-Asset-Allocation-VAA/ ,
https://finimize.com/content/how-stay-vigilant-and-keep-momentum-your-side

This is distinct from issue #7, which tests only the 200-day-MA regime
gate on the existing score.

## Design-level change to test

Replace the 0-5 score's buy ranking with the 13612W rank — rank
candidates by mom, take the top 1–2 only, require the candidate's close
above its own 200-day MA — and keep the risk shell and exits identical
(2×ATR stop, +5% exit, time stops, max 2 buys/day, loser bench).

## Pre-registration (written before the variant was run)

One variant, one principled change from D1: the entry ranking only.
No grid search, no tuning of the weights or the lookbacks to the
window; if the pre-registered variant fails, report that.

- **13612W "mom-rank": the 0-5 score is replaced by the 13612W
  momentum rank for buy selection.** mom = 12*r1m + 4*r3m + 2*r6m +
  1*r12m with r1m skipping the most recent week (r1m =
  C[t-5]/C[t-26] − 1, a 21-trading-day return ending 5 trading days
  ago, per Jegadeesh–Titman), r3m/r6m/r12m the simple returns over
  63/126/252 trading days. Buy bar (pre-registered): **mom > 0**,
  and the candidate's decision-day close must be above its own
  200-day MA. Rank by mom descending; take the top 2 per day at
  most (the existing max-2-buys/day cap). The SPY-weak buy bar (4 vs
  3) does not apply — it gates the 0-5 score, which is not used
  here. Everything else = D1 (skip over-$300, Chandelier kept as in
  the published D1, +5% exit, time stops, loser bench, same sizing,
  same crypto rules, same universe).
- The control is D1 exactly as published in issue #8 (end value
  $2,613.04, realized +$613.91, profit factor 1.08, max drawdown
  −27.93%, 1,078 buys, 491 TP5 exits). The run re-runs D1 in the
  same process and must reproduce those numbers before any variant
  result is trusted; if it does not, the variant comparison is
  invalid and the run stops.
- **Warm-up cost, stated up front:** mom needs 252 trading days of
  history and the cache starts Nov 2023, so the first mom signals
  appear ~Nov 2024. The treatment therefore trades a shorter
  effective window than D1. That cost is part of the design and the
  full-window comparison stands as the headline; the Jun–Dec 2026
  down-window split below gives the like-for-like read on a period
  both systems traded.

Pass criteria (decided before running, same bar as #8):

- **ADOPT** (as a live-rule candidate — the live change itself would
  be a separate issue) if the treatment beats D1 on realized P&L AND
  profit factor, with max drawdown no worse than D1's −27.93% by
  more than 3 points, AND the down-window win rate at least matches
  D1's.
- **REJECT** if it is worse than D1 on realized P&L.
- **TEST FURTHER** if mixed (e.g. better realized P&L but worse
  drawdown, or better on the full window but worse in the down
  window).

Validity check: the run first re-runs D1 and asserts the published
numbers (D1: end $2,613.04, realized +$613.91, 1,078 buys, 491 TP5
exits) before any variant result is trusted. If D1 does not
reproduce, the variant comparison is invalid and the run stops.
## Results

<!-- appended by backtest_issue31_13612w.py -->
### Headline (both: D1 rules, full window Jan 2024 – Dec 2026; the only difference is the entry ranking)

| Metric | D1 baseline (0-5 score) | 13612W treatment |
|---|---:|---:|
| end_val | $2,613.04 | $3,511.78 |
| ret | +30.65% | +75.59% |
| max_dd | -27.93% | -19.65% |
| n_buys | 1078 | 1018 |
| n_closed | 1068 | 1006 |
| win_rate | 48.1% | 52.3% |
| pf | 1.08 | 1.26 |
| realized | $+613.91 | $+1,510.60 |
| peak_pos | 13 | 15 |
| bench_events | 0 | 2 |
| n_skip_cap | 60501 | 6649 |

- First 13612W signal: 2024-07-10. The treatment could not trade before then (252 trading days of history required); D1 traded from Jan 2024. The headline gap therefore includes the warm-up cost. The first signals are crypto (BTC/ETH bars are daily, so they reach 253 closes in July 2024); the first stock buy is APP on 2024-11-04. Only 84 of the treatment's 1,018 buys happen in 2024.
- Treatment candidate days: 605 days with a 13612W signal (132,074 candidates passing mom > 0 and close > MA200, counted before the position/BANNED filter); D1: 735 days, 157,001 evaluations (same definition: days with any scored candidate; evaluations with score >= buy bar, before the position/BANNED filter). Corrected Dec 8, 2026 (issue #40): the original 530 days / 127,927 evaluations counted the treatment after the position/BANNED filter while D1 counted before it. The remaining day gap is the disclosed warm-up cost (first 13612W signal 2024-07-10), not a definition mismatch.

### 13612W — exits by reason

| Exit reason | n | Total P&L | Avg |
|---|---:|---:|---:|
| TP5 | 450 | $+6,939.15 | $+15.42 |
| STOP-ATR | 69 | $-1,380.00 | $-20.00 |
| STOP-ATR-GAP | 40 | $-1,018.09 | $-25.45 |
| CHAND | 201 | $-1,873.10 | $-9.32 |
| CHAND-GAP | 193 | $-784.72 | $-4.07 |
| TIME-10 | 37 | $-284.92 | $-7.70 |
| TIME-21 | 1 | $-6.30 | $-6.30 |
| STOP | 13 | $-65.00 | $-5.00 |
| STOP-GAP | 2 | $-16.41 | $-8.21 |

### Down-window split (trades entered Jun 1 – Dec 4, 2026; the window the 0-5 score had no edge in)

| Metric | D1 | 13612W |
|---|---:|---:|
| Trades entered | 226 | 250 |
| Realized P&L | $+147.58 | $-537.90 |
| Wins | 115 | 103 |
| Win rate | 50.9% | 41.2% |

### Realized P&L by year (closed positions, by exit year)

| Year | D1 realized | 13612W realized |
|---|---:|---:|
| 2024 | $+18.64 | $+479.31 |
| 2025 | $+159.84 | $+718.25 |
| 2026 | $+435.43 | $+313.04 |

### Top 5 best 13612W closed positions (by realized P&L)

- APP: 2024-11-04 -> 2024-11-07, $161.78 -> $246.53, $+139.52 (+6.98R), TP5, mom +14.693
- TER: 2025-10-22 -> 2025-10-29, $141.53 -> $173.94, $+55.04 (+2.75R), TP5, mom +6.720
- WBD: 2024-12-02 -> 2024-12-12, $10.48 -> $12.49, $+47.11 (+2.36R), TP5, mom +6.610
- APP: 2025-02-05 -> 2025-02-13, $377.37 -> $471.67, $+45.69 (+2.28R), TP5, mom +22.994
- COIN: 2025-06-16 -> 2025-06-18, $247.76 -> $295.29, $+43.35 (+2.17R), TP5, mom +4.241

### Top 5 worst 13612W closed positions (by realized P&L)

- UNH: 2025-04-16 -> 2025-04-17, $585.32 -> $481.95, $-49.86 (-2.49R), STOP-ATR-GAP, mom +2.394
- SMCI: 2025-07-29 -> 2025-08-06, $59.73 -> $47.33, $-48.35 (-2.42R), STOP-ATR-GAP, mom +5.937
- VST: 2025-01-22 -> 2025-01-27, $192.99 -> $154.09, $-37.52 (-1.88R), STOP-ATR-GAP, mom +10.124
- DOW: 2026-03-30 -> 2026-04-08, $41.62 -> $36.62, $-31.35 (-1.57R), STOP-ATR-GAP, mom +6.916
- AVGO: 2025-01-23 -> 2025-01-27, $238.41 -> $213.40, $-31.17 (-1.56R), STOP-ATR-GAP, mom +6.056

### Verdict (against the pre-registered criteria)

**TEST FURTHER — mixed.** The treatment beats D1 decisively on the
full window but fails the pre-registered down-window clause, so it is
neither adopted nor rejected.

- **ADOPT fails on one clause:** realized P&L +$1,510.60 vs D1's
  +$613.91 (+$896.69) and profit factor 1.26 vs 1.08 both clear the
  bar, and max drawdown −19.65% vs −27.93% is better, not worse —
  but the down-window win rate is 41.2% vs D1's 50.9%, below the
  "at least matches D1" clause.
- **REJECT fails:** realized P&L is far better than D1's, not worse.

**What the split says.** The full-window gain is a bull-market gain:
2024 +$479.31 (D1 +$18.64) and 2025 +$718.25 (D1 +$159.84), while
2026 trails D1 (+$313.04 vs +$435.43) and the Jun–Dec 2026 down
window loses −$537.90 where D1 makes +$147.58. Slow momentum adds
return in uptrends and gives it back when the regime turns — the
candidate-level MA200 filter did not protect it, because a name can
sit above its own 200-day MA while the market turns. That is the
momentum-crash pattern (Daniel & Moskowitz 2016): past winners keep
being bought into a turn and then fall together. The missing piece
is the market-level gate from Design 2 (SPY above its 200-day MA —
issue #7's regime gate, still open): the down-window failure is
exactly what that gate is for, and it is the first follow-up to run.

**Other readings off the numbers.**

- The warm-up cost is real but small in effect: the first signals
  are crypto (2024-07-10 — BTC/ETH bars are daily, so they reach
  253 closes in July 2024), the first stock buy is APP on
  2024-11-04, and only 84 buys happen in 2024 — yet 2024 still
  produces +$479.31 realized. The first stock buy is also the
  single biggest winner (APP +$139.52, +6.98R, a 3-day TP5 exit).
- Concentration is milder than D1's: the top 5 closed positions sum
  to +$330.71, 21.9% of realized P&L (D1's top 10 were 77.7%),
  but the tail is still fat — the single APP trade is 9.2% of
  realized.
- The Chandelier still bleeds, just less per exit: 394
  Chandelier-family exits totalling −$2,657.83 vs D1's 315 totalling
  −$3,568.81. The treatment triggers the Chandelier more often
  (slow-momentum names trend, then roll over into the trail) but
  loses less per exit. The live shell has since adopted V-A (no
  Chandelier, PR #37) — re-running 13612W on the V-A shell is the
  second follow-up, since the Chandelier is a large share of the
  treatment's loss dollars.
- The treatment wastes far fewer candidates on the cap rule: 6,649
  skip-cap evaluations vs D1's 60,501. Mom-ranked candidates are
  quieter names (smaller ATR%), so the $300 cap rarely binds — a
  structural difference, not noise.
- The treatment hit the loser bench twice (2 bench events vs D1's
  0): two ATR stops in a week happened, which D1 never triggered.

**Follow-ups (no live change — diagnostic only).** (1) 13612W +
the Design-2 market gate (SPY > 200-day MA), which directly targets
the down-window failure. (2) 13612W on the V-A shell (no
Chandelier), the shell that is actually live now. Neither is run
here; each is its own pre-registered variant.

### How to reproduce

`python3 backtest_issue31_13612w.py` in the repo root (reads only `bars_cache_2024_2026_adj.json` after verifying its freshness; asserts D1 reproduction and the variant knobs before writing anything). Trade log: `backtest-issue31-13612w-trades.csv`. Unit tests: `python3 -m unittest tests.test_issue31_13612w -v`.
