# Issue #28 — Combined variant: no Chandelier + 3×ATR stop (V-A+V-B)

Diagnostic variant against D1 (shell + +5% + skip over-$300 + no count cap,
full window Jan 1, 2024 – Dec 4, 2026), same walk-forward harness
(`backtest_walkforward_combined.py`) and window as issue #8. Pure
simulation — no orders placed.

## Baseline (from issue #8, same harness and window)

- D1: end value $2,613.04 (+30.65%), realized P&L +$613.91, profit factor
  1.08, max drawdown −27.93%, 1,078 buys, 491 TP5 exits.
- V-A (no Chandelier): end value $3,298.14 (+64.91%), realized P&L
  +$1,322.04, profit factor 1.17, max drawdown −25.07%, 1,029 buys,
  536 TP5 exits. Verdict: ADOPT.
- V-B (stop 3×ATR, Chandelier kept): end value $2,641.58 (+32.08%),
  realized P&L +$634.25, profit factor 1.11, max drawdown −16.53%.
  STOP-ATR-GAP improved 58% ($−1,366.34 → $−575.94, 45 → 20 exits),
  but realized gain was only +$20.34 (+3%, within single-window noise)
  because the Chandelier became the binding exit (CHAND 222 → 344 exits,
  −$3,568.81 → −$4,503.39) and TP5 dollars fell $8,205.51 → $6,323.87.
  Verdict: TEST FURTHER.

## Mechanism (read off the #8 results before choosing the variant)

V-B's gap benefit was real but was eaten by the Chandelier: with the stop
moved down to 3×ATR, positions that would have ridden out a dip instead
hit the trailing Chandelier, which sits higher than the widened stop once
a position has run up. V-A showed the Chandelier adds nothing once TP5
caps winners — the 315 positions it exited mostly recovered or hit TP5
instead. The combined variant tests whether the gap-loss reduction V-B
showed survives once the Chandelier stops eating the positions the wider
stop was meant to save.

## Pre-registration (written before the variant was run)

One variant, two principled changes from D1, both already tested singly
in #8. No grid search, no tuning to the window.

- **V-AB "no-chand-stop-3x": Chandelier disabled AND ATR stop widened
  2×ATR(14) → 3×ATR(14), qty re-scaled to keep $20 risk per trade**
  (smaller positions). Everything else = D1 (skip over-$300, +5% exit,
  time stops, max 2 buys/day, loser bench).
  Hypothesis: the gap-loss reduction V-B showed (−58% on STOP-ATR-GAP
  dollars) survives once the Chandelier stops being the binding exit,
  and realized P&L beats V-A. Do not tune the 3× multiple to the window;
  if the pre-registered variant fails, report that.

Pass criteria (decided before running, same bar as #8, benchmark now V-A):

- **ADOPT** the combined variant if it beats V-A on realized P&L AND
  total return, with profit factor ≥ V-A's 1.17, max drawdown no worse
  than V-A's −25.07% by more than 3 points, AND STOP-ATR-GAP total
  improves ≥ 20% vs D1's −$1,366.34.
- **REJECT** if it is worse than V-A on realized P&L.
- **TEST FURTHER** if mixed (e.g. better realized P&L but worse
  drawdown, or targeted improvement < 20%).

Validity check: the run first re-runs D1 and V-A in the same process and
must reproduce the published numbers (D1: end $2,613.04, realized
+$613.91, 1,078 buys, 491 TP5 exits; V-A: end $3,298.14, realized
+$1,322.04, 1,029 buys) before any variant result is trusted. If either
does not reproduce, the variant comparison is invalid and the run stops.

## Results

<!-- appended by backtest_issue28.py -->
### Headline (all variants: D1 rules, full window Jan 2024 – Dec 2026)

| Metric | D1 baseline | V-A: no Chandelier | V-AB: no Chandelier + stop 3×ATR |
|---|---:|---:|---:|
| end_val | $2,613.04 | $3,298.14 | $2,680.62 |
| ret | +30.65% | +64.91% | +34.03% |
| max_dd | -27.93% | -25.07% | -21.39% |
| n_buys | 1078 | 1029 | 886 |
| n_closed | 1068 | 1016 | 875 |
| win_rate | 48.1% | 53.6% | 52.6% |
| pf | 1.08 | 1.17 | 1.13 |
| realized | $+613.91 | $+1,322.04 | $+688.21 |
| peak_pos | 13 | 15 | 15 |
| bench_events | 0 | 1 | 0 |
| n_skip_cap | 60501 | 65636 | 43876 |

### V-AB: no Chandelier + stop 3×ATR — exits by reason

| Exit reason | n | Total P&L | Avg |
|---|---:|---:|---:|
| TP5 | 442 | $+5,883.32 | $+13.31 |
| STOP-ATR | 125 | $-2,500.00 | $-20.00 |
| STOP-ATR-GAP | 35 | $-875.12 | $-25.00 |
| TIME-10 | 203 | $-1,588.89 | $-7.83 |
| TIME-21 | 40 | $-78.65 | $-1.97 |
| STOP | 27 | $-135.00 | $-5.00 |
| STOP-GAP | 3 | $-17.46 | $-5.82 |

### Targeted loss source vs D1 and V-A

- STOP-ATR-GAP total: D1 $-1,366.34 (45 exits, avg $-30.36) → V-A $-1,659.57 (60 exits) → V-AB $-875.12 (35 exits, avg $-25.00).
- V-AB realized P&L vs V-A: $-633.83; vs D1: $+74.30.

### Verdict (against the pre-registered criteria)

**V-AB (no Chandelier + stop 3×ATR): REJECT.** The pre-registered rule
is explicit — reject if worse than V-A on realized P&L — and V-AB is
$688.21 vs V-A's $1,322.04 (−$633.83, −48%), with total return +34.03%
vs +64.91%. It also fails the profit-factor leg (1.13 vs V-A's 1.17);
only the drawdown leg passes (−21.39% vs −25.07%).

The hypothesis was half right. The gap benefit V-B showed DID survive
without the Chandelier: STOP-ATR-GAP improved to −$875.12 (35 exits,
avg −$25.00) from D1's −$1,366.34 (45 exits, avg −$30.36), a 36%
improvement — past the ≥20% bar — and better than V-A's −$1,659.57
(60 exits). The wider stop with re-scaled qty does cut gap dollars,
as designed.

But the cost swamped the saving. Removing the Chandelier and widening
the stop together stretched holds (average 10.9 days vs V-A's 7.9,
median 10 vs 6) and TIME-10 became the modal exit (203 exits vs 109
in V-A). Fewer positions reached TP5 (442 vs 536) and each TP5 win was
worth less (avg +$13.31 vs +$16.81, the 2/3-size qty), so TP5 dollars
fell $9,011.51 → $5,883.32 (−$3,128) — four times the gap saving
(+$784 vs V-A). Longer holds also tied up the $2,000 cash, so buys
fell 1,029 → 886 in every year (2024: 312 → 255; 2025: 315 → 297;
2026: 402 → 334) despite the smaller notionals. Net vs D1 is still
positive (realized +$74.30, return +34.03% vs +30.65%), but V-A
dominates the combination on every headline metric except drawdown.

Recommendation: adopt V-A alone, as issue #8 already recommended —
drop the Chandelier, keep the 2×ATR stop. Do not widen the stop to
3×ATR. The gap-loss problem remains real (V-A's gap total is the worst
of the three), but the wider stop is the wrong fix for it: it trades
$1 of gap saving for ~$4 of lost TP5. A fix that targets gaps without
shrinking positions or stretching holds (e.g. an earnings-calendar
skip, which #8 noted cannot be tested offline) is the open direction.
No live-rule change is made by this report.

### How to reproduce

`python3 backtest_issue28.py` in the repo root (reads only `bars_cache_2024_2026_adj.json`; asserts D1 and V-A reproduction and the variant knobs before writing anything). Trade log: `backtest-issue28-vab-trades.csv`.
