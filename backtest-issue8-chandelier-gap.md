# Issue #8 — D1's two biggest loss sources: Chandelier bleed and gap losses

Diagnostic variants against D1 (shell + +5% + skip over-$300 + no count cap,
full window Jan 1, 2024 – Dec 4, 2026), same walk-forward harness
(`backtest_walkforward_combined.py`) and window as the Dec 5 combined run.
Pure simulation — no orders placed.

## Baseline (D1, from the Dec 5 combined run and its trade log)

- End value $2,613.04 (+30.65%), realized P&L +$613.91, profit factor 1.08,
  max drawdown −27.93%, 1,078 buys, 1,068 closed, 48.1% win rate.
- Chandelier exits: CHAND 222 exits, −$2,831.03 (avg −$12.75, avg ≈ −1.00R);
  CHAND-GAP 93 exits, −$737.78. Combined 315 exits, −$3,568.81.
- Gap exits: STOP-ATR-GAP 45 exits, −$1,366.34 (avg −$30.36, avg −1.52R).
  The five worst D1 positions are all STOP-ATR-GAP (RBLX −$65.97, CHTR −$57.75,
  HPQ −$49.94, SWKS −$45.35, LYFT −$42.88).

## Mechanism (read off the D1 trade log before choosing variants)

- The Chandelier almost never exits a winner in D1: only 18 of 315
  CHAND/CHAND-GAP exits are profitable (median −$13.03). Its
  profit-protection role is pre-empted by the +5% exit — any position up 5%
  leaves at TP5 before the Chandelier can trail up. What remains is a second
  stop at ≈ −1R (worst CHAND exits cluster at −0.98R to −1.00R, i.e. the
  Chandelier level sitting at the fixed ATR stop). So in D1 the Chandelier
  is nearly pure cost: it fires at the stop level on positions the ATR stop
  would also have taken, and may cut off positions that would have recovered
  or hit TP5 / a time exit instead.
- Gap losses are earnings-type overnight gaps through the fixed 2×ATR stop
  (RBLX May 2024, SWKS Apr 2024, LYFT Feb 2025, CHTR Apr 2026, HPQ Oct 2026).
  The fill is the open, so the loss exceeds the $20 risk by the gap beyond
  the stop (avg −1.52R). No earnings calendar exists in the repo, so a
  "skip buys into earnings" filter cannot be tested offline; the testable
  lever is the stop width itself: a wider stop with qty re-scaled to the
  same $20 risk means a smaller position, so the same overnight gap costs
  fewer dollars, and the stop is touched less often by noise.

## Pre-registration (written before any variant was run)

Two variants, one principled change each from D1. No grid search, no
tuning to the window.

- **V-A "no-chand": Chandelier disabled.** Everything else = D1.
  Hypothesis: with TP5 capping winners, the Chandelier adds no profit
  protection and only exits positions at −1R that might otherwise recover
  or exit better; removing it should improve or match D1.
- **V-B "stop-3x": ATR stop widened 2×ATR(14) → 3×ATR(14), qty re-scaled
  to keep $20 risk per trade** (smaller positions). Chandelier unchanged
  (3×ATR(22), initial = min(chand level, stop) per the existing rule).
  Hypothesis: gap-through dollar losses shrink and noise stop-outs fall.

Pass criteria (decided before running):

- **Adopt** a variant if it beats D1 on realized P&L AND total return, with
  profit factor ≥ D1's 1.08, max drawdown no worse than D1's −27.93% by more
  than 3 points, AND the targeted loss source improves ≥ 20% (CHAND total
  for V-A; STOP-ATR-GAP total for V-B).
- **Reject** a variant if it is worse than D1 on realized P&L.
- **Test further** if mixed (e.g. better realized P&L but worse drawdown,
  or targeted improvement < 20%).

Validity check: the run first re-runs D1 in the same process and must
reproduce the published D1 numbers (end $2,613.04, realized +$613.91,
1,078 buys, 491 TP5 exits) before any variant result is trusted. If it
does not reproduce, the variant comparison is invalid and the run stops.

## Results

<!-- appended by backtest_issue8.py -->
### Headline (all variants: D1 rules, full window Jan 2024 – Dec 2026)

| Metric | D1 baseline | V-A: no Chandelier | V-B: stop 3×ATR |
|---|---:|---:|---:|
| end_val | $2,613.04 | $3,298.14 | $2,641.58 |
| ret | +30.65% | +64.91% | +32.08% |
| max_dd | -27.93% | -25.07% | -16.53% |
| n_buys | 1078 | 1029 | 1049 |
| n_closed | 1068 | 1016 | 1037 |
| win_rate | 48.1% | 53.6% | 45.4% |
| pf | 1.08 | 1.17 | 1.11 |
| realized | $+613.91 | $+1,322.04 | $+634.25 |
| peak_pos | 13 | 15 | 14 |
| bench_events | 0 | 1 | 0 |
| n_skip_cap | 60501 | 65636 | 37817 |

### V-A: no Chandelier — exits by reason

| Exit reason | n | Total P&L | Avg |
|---|---:|---:|---:|
| TP5 | 536 | $+9,011.51 | $+16.81 |
| STOP-ATR | 247 | $-4,940.00 | $-20.00 |
| STOP-ATR-GAP | 60 | $-1,659.57 | $-27.66 |
| TIME-10 | 109 | $-829.37 | $-7.61 |
| TIME-21 | 16 | $-16.25 | $-1.02 |
| STOP | 43 | $-215.00 | $-5.00 |
| STOP-GAP | 5 | $-29.29 | $-5.86 |

### V-B: stop 3×ATR — exits by reason

| Exit reason | n | Total P&L | Avg |
|---|---:|---:|---:|
| TP5 | 457 | $+6,323.87 | $+13.84 |
| STOP-ATR | 1 | $-20.00 | $-20.00 |
| STOP-ATR-GAP | 20 | $-575.94 | $-28.80 |
| CHAND | 344 | $-3,688.54 | $-10.72 |
| CHAND-GAP | 81 | $-814.85 | $-10.06 |
| TIME-10 | 93 | $-490.44 | $-5.27 |
| TIME-21 | 11 | $+52.40 | $+4.76 |
| STOP | 27 | $-135.00 | $-5.00 |
| STOP-GAP | 3 | $-17.24 | $-5.75 |

### Targeted loss sources vs D1

- Chandelier total (CHAND + CHAND-GAP): D1 $-3,568.77 → V-A $0.00 by construction (222 CHAND + 93 CHAND-GAP exits removed). V-A realized P&L vs D1: $+708.13.
- STOP-ATR-GAP total: D1 $-1,366.34 (45 exits, avg $-30.36) → V-B $-575.94 (20 exits, avg $-28.80).

### Verdict (against the pre-registered criteria)

**V-A (no Chandelier): ADOPT.** It passes every pre-registered criterion
with a wide margin: realized P&L $+1,322.04 vs D1 $+613.91 (+$708.13,
+115%), return +64.91% vs +30.65%, profit factor 1.17 vs 1.08, max
drawdown −25.07% vs −27.93% (better, not worse), and the targeted source
is gone entirely (CHAND −$3,568.81 → $0). Mechanism, from the exit
tables: the 315 positions D1 exited at the Chandelier mostly did not
need exiting — without it, 45 more reached TP5 (+$806.00 of TP5 P&L),
while the rest fell through to the ATR stop (247 STOP-ATR exits at
exactly −$20, vs 104 in D1) or a time exit. The Chandelier was cutting
off recoveries: it exited at −$12.75 on average, but the positions it
cut had a ~14% chance of reaching +5% and otherwise lost only ~$20 at
the stop or ~$7.61 at TIME-10. Cost of the change: STOP-ATR-GAP exits
rose 45 → 60 (−$1,366.34 → −$1,659.57), because positions held longer
have more nights to gap — more than paid for by the TP5 gain. One
loser-bench trigger fired (D1: 0); peak positions 15 vs 13.
Recommendation: drop the Chandelier from the live shell (keep the ATR
stop, +5%, and time stops). Caveat: this is one 3-year window, and the
gain depends on TP5 existing — if TP5 were ever removed, re-test before
assuming the Chandelier is still worthless.

**V-B (stop 3×ATR): TEST FURTHER.** It meets the letter of the adopt
criteria — realized +$634.25 vs +$613.91, return +32.08% vs +30.65%,
profit factor 1.11 vs 1.08, drawdown −16.53% vs −27.93%, targeted source
improved 58% (STOP-ATR-GAP −$1,366.34 → −$575.94, 45 → 20 exits) — but
the realized gain is +$20.34 (+3%), within single-window noise, and it
was bought by worsening the other loss source: with the stop moved down,
the Chandelier became the binding exit (CHAND 222 → 344 exits,
−$3,568.81 → −$4,503.39) and TP5 dollars fell $8,205.51 → $6,323.87
(smaller positions, fewer runners). The drawdown improvement is real but
comes mostly from smaller position sizes (lower gross exposure), not
from fixing gaps as such. Do not adopt the wider stop alone.
Follow-up (NOT run here — it was only suggested by these results, so
running it now would be tuning to the window): a fresh pre-registered
run of V-A+V-B combined (no Chandelier + 3×ATR stop), where the gap
benefit can be measured without the Chandelier as the binding exit.

No live-rule change is made by this report. Either change reaches
STRATEGY.md only after helper review of the PR and Ben's call.

### How to reproduce

`python3 backtest_issue8.py` in the repo root (reads only `bars_cache_2024_2026_adj.json`; asserts D1 reproduction and the variant knobs before writing anything). Trade logs: `backtest-issue8-va-trades.csv`, `backtest-issue8-vb-trades.csv`.
