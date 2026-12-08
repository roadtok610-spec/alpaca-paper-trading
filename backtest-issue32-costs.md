# Issue #32 — Transaction costs and slippage: re-score D1 and V-A net of honest costs

Diagnostic re-score of D1 (shell + +5% + skip over-$300) and V-A (D1
with the Chandelier removed — the adopted live shell since issue #30),
full window Jan 1, 2024 – Dec 4, 2026, same walk-forward harness
(`backtest_walkforward_combined.py`). Pure simulation — no orders
placed. No live-rule change is made by this report.

## Failure / evidence

Every headline in the repo (D1 +30.65% / realized +$613.91; V-A
+64.91% / +$1,322.04) assumes fills at the next open with ZERO spread,
slippage, or commission. The Dec 4 quant report
(`~/workspace/research_notes/quant-trading-algorithms-paper-account-20261205-0236/report.md`,
section 4c) requires honest costs as step 4 of validation: "spread,
slippage, commission, AND gap slippage (cost modelling alone typically
halves a reported edge)". D1 made 1,078 buys / 1,068 closed positions,
so a per-trade cost compounds across more than a thousand round trips —
a cost that looks small per trade can dominate the $613.91 realized
total. Backtests that select parameters without costs also select the
most active configuration, which is exactly the one costs punish most.

Scale check (from the issue): D1's average win is ~$16 on roughly
$200–300 notionals. A 10bp round trip on a $250 position is $0.25/trade;
over 1,068 closed trades that is ~$267, or ~43% of D1's realized
+$613.91. At small-cap spreads the edge would be gone entirely. The
honest number needs computing, not estimating.

## Expert source

Standard retail cost model: per-side cost = half the typical spread +
a square-root market-impact term, impact = c × sigma × sqrt(Q / V)
with c typically 0.5–1.0, sigma the daily volatility, Q the order size,
V the average daily volume. Typical round trips: large-cap US equities
0.03–0.10%, liquid index ETFs 0.02–0.06%, small-cap equities 0.5–3%.
Viability test: round-trip cost / average winning trade above ~15% and
the strategy is probably not viable. Stress-test by doubling costs.
Sources: https://www.algogp.com/library/backtesting/transaction-cost-modeling ,
https://www.qtsurfer.com/learn/articles/slippage ,
https://trading-hijazi.netlify.app/lessons/sys08-costs-slippage-and-realistic-assumptions ,
Dec 4 report section 4c.

## Pre-registered cost model (written before any cost run)

- **Half-spread: 5bp per side** (10bp round trip before impact) —
  the large-cap end of the cited range, generous to the strategy.
- **Impact: c = 0.75 × sigma × sqrt(Q / V)**, sigma = the symbol's
  ATR(14) as a fraction of the fill price, Q = shares filled, V =
  the symbol's trailing-60-trading-day average daily volume (bars
  strictly before the fill date — no look-ahead).
- **Commission: $0 per side** (Alpaca paper trading charges no
  commission; the model carries the term so a live-broker cost can be
  plugged in later).
- **Multiplier 1.0 = base case; 2.0 = stress** (costs doubled).
- Gap slippage is NOT modelled here: the sim already fills gap days
  at the open, so gap cost is inside the gross numbers. The model
  covers spread + impact + commission only.

## Design (written before any cost run)

Costs are a **diagnostic overlay in the harness**, not a change to
trade selection: `simulate(..., costs=model)` records the buy-side and
sell-side cost of every fill (from fill-time ATR, ADV, notional and
shares) into the closed position record, and leaves cash, fills and
realized P&L untouched. That is deliberate — the issue asks to
*re-score* D1 and V-A, and re-scoring means the same trades, so the
break-even cost is exact and every delta is the cost model, not
selection drift. The driver asserts the cost runs reproduce the control
runs' gross numbers exactly. A follow-up issue can test the
cash-feedback variant (costs deducted from cash, changing later buys)
if the overlay result warrants it.

Per-position net realized = gross realized − (buy cost + sell cost).
Net profit factor, net win rate and net average win/loss are computed
from the per-position net values. Break-even: the cost multiplier k*
at which net realized P&L is zero, k* = gross realized / base-case
total cost, reported both as a multiple and as a round-trip cost in
dollars per trade and in basis points on the average notional.

## Pre-registered verdict rules (written before any cost run)

- **SURVIVES** if net realized P&L > 0 for both D1 and V-A at the
  base case AND at the 2x stress.
- **MARGINAL** if net realized P&L > 0 at the base case but ≤ 0 at
  the 2x stress for either variant.
- **DOES NOT SURVIVE** if net realized P&L ≤ 0 at the base case for
  either variant.
- The verdict is about the edge, not the ranking: V-A vs D1 is
  compared net of costs as well as gross.

## Validity checks (the run asserts all of these before trusting any result)

- The cost-free control runs reproduce the published numbers exactly:
  D1 end $2,613.04, realized +$613.91, 1,078 buys, 491 TP5 exits;
  V-A end $3,298.14, realized +$1,322.04, 1,029 buys, 0 CHAND exits.
- The base-cost runs reproduce the control runs' gross numbers
  exactly (same end value, realized, buys, exits) — costs are an
  overlay, so any difference would be harness drift.
- The 2x-stress runs record exactly 2× the base-case total cost.
- Every closed position carries a non-negative cost; the number of
  fills that fell back to entry-ATR or zero-impact (missing ATR/ADV)
  is reported.

## Results

<!-- appended by backtest_issue32_costs.py -->

## Verdict (against the pre-registered criteria)

**SURVIVES — with a thin-margin warning on D1.** Net realized P&L is
positive for both variants at the base case (D1 +$357.12, V-A
+$1,078.46) AND at the 2x stress (D1 +$100.34, V-A +$834.88), which
meets the pre-registered SURVIVES rule exactly. Honest costs do not
kill the edge: they take 41.8% of D1's gross and 18.4% of V-A's, and
the viability test (1.5%) is far below the ~15% danger line.

The warning: D1 survives on paper and barely survives under stress.
Its 2x net (+$100.34, profit factor 1.01) and its 26.3bp break-even
leave no room for a less-liquid universe or a live broker's
commission — and the Deflated Sharpe / PBO finding from issue #20
(no evidence beyond chance for D1's headline) stands separately from
this cost result. V-A is the variant with real headroom: 5.43x
break-even, +$834.88 net at 2x stress. The cost result reinforces
issue #30's adoption of V-A as the live shell and gives no reason to
revisit it.

No live-rule change is made by this report. If a follow-up ever needs
to cut costs rather than measure them, the levers are a separate
issue: fewer trades, larger notionals, or a higher buy bar — not a
change to the live rules from this diagnostic.

## How to reproduce

`python3 backtest_issue32_costs.py` in the repo root (reads only
`bars_cache_2024_2026_adj.json`; verifies the cache manifest, asserts
D1 and V-A reproduction and the cost-model checks before writing
anything). Cost-augmented trade logs: `backtest-issue32-d1-costs.csv`,
`backtest-issue32-va-costs.csv`. Unit tests:
`python3 -m unittest tests.test_issue32_costs -v`.
### Headline (D1 and V-A, full window Jan 2024 – Dec 2026)

Cost model (pre-registered): half-spread 5bp/side, impact c=0.75 × ATR(14)% × sqrt(Q/ADV60), commission $0. Base case multiplier 1.0; stress 2.0.

| Metric | D1 gross | D1 net of costs | V-A gross | V-A net of costs |
|---|---:|---:|---:|---:|
| end value | $2,613.04 | $2,354.95 | $3,298.14 | $3,052.93 |
| return | +30.65% | +17.75% | +64.91% | +52.65% |
| n_buys | 1078 | 1078 | 1029 | 1029 |
| n_closed | 1068 | 1068 | 1016 | 1016 |
| win rate (net) | — | 48.0% | — | 53.5% |
| profit factor (gross) | 1.08 | — | 1.17 | — |
| profit factor (net) | — | 1.05 | — | 1.14 |
| realized P&L | $+613.91 | $+357.12 | $+1,322.04 | $+1,078.46 |

### Cost detail

| Metric | D1 | V-A |
|---|---:|---:|
| Total cost (base case) | $256.78 | $243.58 |
| Cost as % of gross realized | 41.8% of gross realized | 18.4% of gross realized |
| Average notional / position | $218.19 | $217.26 |
| Average round-trip cost | $0.24 / round trip | $0.24 / round trip |
| Median round-trip cost | 10.5 bp / round trip (median) | 10.5 bp / round trip (median) |
| p90 round-trip cost | 10.9 bp / round trip (p90) | 10.9 bp / round trip (p90) |
| Viability test | 1.5% (round-trip cost / avg net win) | 1.5% (round-trip cost / avg net win) |
| Average net win | $+15.95 | $+16.39 |
| Average net loss | $-14.10 | $-16.60 |
| Break-even cost multiplier | 2.39x base costs | 5.43x base costs |
| Break-even round-trip cost ($) | $0.57 / round trip | $1.30 / round trip |
| Break-even round-trip cost (bp) | 26.3 bp / round trip | 59.9 bp / round trip |
| Net realized at 2x stress | $+100.34 | $+834.88 |
| Net profit factor at 2x stress | 1.01 | 1.11 |
| Cost fallbacks (missing ATR/ADV) | 0 | 0 |

### Reading the numbers

- The issue's back-of-envelope estimate (~$267 at a flat 10bp round
  trip) lands within $11 of the computed D1 total ($256.78): the
  model-implied cost is what the estimate said it would be, and it
  eats 41.8% of D1's gross realized P&L. V-A pays slightly less in
  total ($243.58) on fewer trades, which is only 18.4% of its much
  larger gross — V-A's edge is bigger AND cheaper per dollar earned.
- The cost is almost entirely the spread. Median round-trip cost is
  10.5bp and p90 is 10.9bp against a 10bp spread floor: at $100–300
  notionals our orders are too small vs ADV for market impact to
  matter (it adds ~0.5bp at the median). Average round-trip cost is
  $0.24 on a ~$218 notional; average net win is $15.95 (D1) /
  $16.39 (V-A), so the viability test comes in at 1.5% — an order of
  magnitude below the ~15% threshold where a strategy is probably
  not viable.
- The ranking does not change net of costs: V-A still dominates D1
  (+$1,078.46 vs +$357.12 net realized, +52.65% vs +17.75% net
  return). Costs widen the gap in relative terms (V-A was 2.15x D1
  gross, 3.02x net) but do not reorder anything.
- D1's survival is thin where it matters. At 2x stress D1 keeps
  only +$100.34 with profit factor 1.01 — one bad fill away from
  zero. Its break-even is 26.3bp per round trip, which sits well below
  the cited small-cap range (50–300bp): had this book traded
  less-liquid names at small-cap spreads, the D1 edge would not
  survive. V-A's break-even (59.9bp) clears the large-cap range
  (3–10bp) with room to spare and survives 2x stress comfortably
  (+$834.88, PF 1.11).
- What the model does NOT cover, and why the verdict is generous:
  the 5bp half-spread is the large-cap end of the cited range;
  commission is $0 (Alpaca paper — a live broker would charge);
  impact uses c=0.75, the middle of the 0.5–1.0 range; and there is
  no feedback from our own trading on later fills. Gap slippage is
  already inside the gross numbers (fills at the open on gap days).
  A live-money version of this book would pay more than the base
  case — the 2x stress is the closer proxy, and D1 barely survives
  even that.
- Zero cost fallbacks on both variants: every fill had an ATR and a
  trailing ADV, so no position was charged spread-only for lack of
  data. The cost-augmented trade logs
  (`backtest-issue32-d1-costs.csv`, `backtest-issue32-va-costs.csv`)
  carry the per-position gross, buy/sell cost and net so any row can
  be re-derived by hand.

### How to reproduce

`python3 backtest_issue32_costs.py` in the repo root (reads only `bars_cache_2024_2026_adj.json`; verifies the cache manifest, asserts D1 and V-A reproduction, the overlay checks and the 2x doubling before writing anything). Cost-augmented trade logs: `backtest-issue32-d1-costs.csv`, `backtest-issue32-va-costs.csv`.
