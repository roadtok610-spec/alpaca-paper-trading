# Issue #54 — Crypto positions at a crypto-specific spread

Diagnostic re-score of D1 and V-A, full window Jan 1, 2024 – Dec 4, 2026, same walk-forward harness (`backtest_walkforward_combined.py`), same issue #32 machinery — except crypto fills are charged the crypto half-spread instead of the equity half-spread. Pure simulation — no orders placed. No live-rule change is made by this report.

## Pre-registered crypto spread (recorded on issue #54 before any run)

- **Crypto half-spread: 1.5bp per side** (equity half-spread stays 5bp; impact c=0.75, commission $0).
- **Source:** Aleti & Mizrach (2021), "Bitcoin spot and futures market microstructure", Journal of Futures Markets — BTC/USD spot bid-ask spreads average 0.0298% (2.98bp full, ~1.5bp half) across Coinbase and three other settlement spot exchanges, averaged over a multi-year window including volatile periods. https://onlinelibrary.wiley.com/doi/abs/10.1002/fut.22163
- **Cross-checks:** Kaiko (Jun 17, 2024) reported BTC-USD bid-ask spreads had fallen to 0.3bp full on Coinbase and 0.1bp on Kraken (1.9bp on Bitstamp) following the spot-ETF approvals. https://www.kaiko.com/resources/bitcoins-dwindling-volatility-signals-maturity All three sit below the Aleti average (2.98bp full), so 1.5bp half is conservative, not a calm-day quote. (Earlier unverified sub-figures were removed per issue #79; the cross-check now rests only on the linked Kaiko reading.)
- **Scope:** BTC/USD and ETH/USD only — the only two crypto pairs in the book (80 D1 / 82 V-A closed crypto positions).
- **Caveat:** this is the quoted top-of-book spread. Alpaca routes crypto orders to market makers and publishes no spread figure, so a routed retail fill may pay more than top-of-book; spreads also widen to 5–10bp full in volatile periods. The 2x stress variant (3bp crypto half) partially covers that.

## Verdict (issue #32 rules, as stated in backtest-issue32-costs.md:82-86)

The rules were written in that report before any cost run; issue #32 itself never stated them (see issue #60). Applied here:

- **SURVIVES** if net realized P&L > 0 for both D1 and V-A at the base case AND at the 2x stress.
- **MARGINAL** if net realized P&L > 0 at the base case but ≤ 0 at the 2x stress for either variant.
- **DOES NOT SURVIVE** if net realized P&L ≤ 0 at the base case for either variant.

**SURVIVES.** Net realized P&L at the base case: D1 $+362.72, V-A $+1,084.21; at the 2x stress: D1 $+111.54, V-A $+846.39.

### Headline (D1 and V-A, full window Jan 2024 – Dec 2026)

Cost model: equity half-spread 5bp/side, crypto half-spread 1.5bp/side, impact c=0.75 × ATR(14)% × sqrt(Q/ADV60), commission $0. Base case multiplier 1.0; stress 2.0.

| Metric | D1 gross | D1 net of costs | V-A gross | V-A net of costs |
|---|---:|---:|---:|---:|
| end value | $2,613.04 | $2,360.55 | $3,298.14 | $3,058.69 |
| return | +30.65% | +18.03% | +64.91% | +52.93% |
| n_buys | 1078 | 1078 | 1029 | 1029 |
| n_closed | 1068 | 1068 | 1016 | 1016 |
| win rate (net) | — | 48.0% | — | 53.5% |
| profit factor (gross) | 1.08 | — | 1.17 | — |
| profit factor (net) | — | 1.05 | — | 1.14 |
| realized P&L | $+613.91 | $+362.72 | $+1,322.04 | $+1,084.21 |

### Cost detail

| Metric | D1 | V-A |
|---|---:|---:|
| Total cost (base case) | $251.18 | $237.82 |
| Cost as % of gross realized | 40.9% of gross realized | 18.0% of gross realized |
| Average notional / position | $218.19 | $217.26 |
| Average round-trip cost | $0.24 / round trip | $0.23 / round trip |
| Median round-trip cost | 10.5 bp / round trip (median) | 10.5 bp / round trip (median) |
| p90 round-trip cost | 10.8 bp / round trip (p90) | 10.8 bp / round trip (p90) |
| Viability test | 1.5% (round-trip cost / avg net win) | 1.4% (round-trip cost / avg net win) |
| Average net win | $+15.95 | $+16.39 |
| Average net loss | $-14.09 | $-16.60 |
| Break-even cost multiplier | 2.44x base costs | 5.56x base costs |
| Break-even round-trip cost ($) | $0.57 / round trip | $1.30 / round trip |
| Break-even round-trip cost (bp) | 26.3 bp / round trip | 59.9 bp / round trip |
| Net realized at 2x stress | $+111.54 | $+846.39 |
| Net profit factor at 2x stress | 1.01 | 1.11 |
| Cost fallbacks (missing ATR/ADV) | 0 | 0 |

### Crypto vs equity split, and vs issue #32

| Metric | D1 | V-A |
|---|---:|---:|
| Closed crypto positions | 80 | 82 |
| Closed equity positions | 988 | 934 |
| Crypto gross realized | $-1.20 | $+46.14 |
| Crypto cost (1.5bp half-spread) | $15.98 | $15.78 |
| Crypto cost under issue #32 (5bp half-spread) | $21.58 | $21.54 |
| Equity cost (unchanged from issue #32) | $235.20 | $222.04 |
| Crypto net realized | $-17.18 | $+30.36 |
| Net realized, issue #32 (base) | $+357.12 | $+1,078.46 |
| Net realized, this re-score (base) | $+362.72 | $+1,084.21 |
| Net realized, issue #32 (2x stress) | $+100.34 | $+834.88 |
| Net realized, this re-score (2x stress) | $+111.54 | $+846.39 |

### Reading the numbers

- The issue's premise is overturned in direction but small in
  magnitude. Crypto was OVER-costed at equity spreads, not
  under-costed — the sourced 1.5bp crypto half-spread is tighter
  than the 5bp equity half-spread — but the re-score moves net
  realized by only +$5.60 (D1) and +$5.75 (V-A) at the base case,
  +$11.20 / +$11.51 at 2x stress. The verdict stays SURVIVES with
  the same thin-margin warning on D1 (2x net +$111.54, PF 1.01).
- Why so small: the spread is a minority of crypto cost. Of D1's
  $15.98 crypto cost, only $2.40 is spread; $13.58 is the
  square-root impact term. Two drivers: BTC/ETH daily volatility
  (median ATR(14)/close 3.49% (BTC) / 4.91% (ETH), vs a
  median-of-per-symbol-medians of 2.40% for the equity universe;
  sim window 2024-01-01..2026-12-04, ATR as in
  `backtest_walkforward_combined._atr_map`, warmed up on pre-window
  cache bars — `_atr_map` over the full cache (bars from
  2023-11-01), then filtered to the window; truncating the bars to
  the window first shifts these medians by ≤0.02pt) and
  the ADV the model is fed — Alpaca-venue volume, median 1.8
  BTC/day and 25.7 ETH/day — so a $100 fill is ~0.1% of daily venue
  volume and the impact term runs ~8bp per side. For equities the
  spread is nearly the whole cost (median round-trip 10.5bp against
  a 10bp spread floor); for crypto it is the smaller part.
- Correction to the pre-run comment on the issue: it estimated
  crypto cost would fall to ~$7 per variant. That assumed spread
  dominates, as it does for equities. The run shows impact
  dominates instead, so the actual crypto cost is $15.98 (D1) /
  $15.78 (V-A). The same correction applies to the issue's
  sensitivity note: tripling the crypto SPREAD alone would move D1
  net by only ~$4.80, not ~$43 — the ~$43 figure assumed the whole
  crypto cost scales with the spread.
- Open question for a follow-up issue (not this one): whether the
  impact term should use Alpaca-venue ADV or consolidated market
  ADV for crypto. Alpaca routes crypto orders to external market
  makers, so consolidated volume (thousands of BTC/day) would make
  crypto impact ~$0 and the honest crypto cost ~$2.40 of spread
  only. The number above is the model as specified (venue ADV);
  a follow-up can test the consolidated-ADV variant.
- Crypto contributes ~nothing to the edge either way: D1 crypto
  gross −$1.20 (net −$17.18), V-A crypto gross +$46.14 (net
  +$30.36) on 80 / 82 closed positions. The ranking does not
  change net of costs: V-A still dominates D1 (+$1,084.21 vs
  +$362.72 net realized).

### How to reproduce

`python3 backtest_issue54_crypto_spread.py` in the repo root (reads only `bars_cache_2024_2026_adj.json`; verifies the cache manifest, asserts D1 and V-A reproduction, the overlay checks and the 2x doubling before writing anything). Cost-augmented trade logs: `backtest-issue54-d1-costs.csv`, `backtest-issue54-va-costs.csv`. Unit tests: `python3 -m unittest tests.test_issue32_costs -v`.
