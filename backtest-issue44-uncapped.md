# Issue #44: remove the max-2-buys/day cap

## Pre-registration (written before the run)

Ben directed Dec 7, 2026 that the buy cap should go ("buy slots should
not be maxed at 2"; "let's remove the buy cap number entirely. If the
model runs optimally, I feel it would constrain the potential of the
model") and, as project lead, left the final decision to the evidence.
The cap was never varied in testing — it was inherited from the early
sim design — so there is no evidence 2 is the right number, and the
budget ($2,000), per-position cap ($300), $150 cash floor, score bar,
and fresh-catalyst gate still bound risk if it goes.

## Design

Harness `simulate()` takes an optional `max_buys_per_day` parameter
(default = `MAX_BUYS_PER_DAY` = 2, so existing drivers are unchanged);
uncapped = `None`. Six variants, same window (Jan 2024–Dec 2026), same
adjusted cache, everything else = the published systems: D1-capped
(reproduction), D1-cap4, D1-uncapped, V-A-capped (reproduction),
V-A-cap4, V-A-uncapped. V-A = `use_chand=False`, `skip_over_cap=True`.
The capped runs must reproduce the published numbers first (D1 end
$2,613.04 / realized +$613.91 / 1,078 buys / TP5 491; V-A end $3,298.14
/ realized +$1,322.04 / 1,029 buys / TP5 536) or nothing is trusted.

## Decision rule (written before the run)

ADOPT (remove the cap from `trade.py` + `STRATEGY.md`, live via the
daily release) iff V-A-uncapped is not materially worse than V-A-capped
— realized >= capped realized − $100, PF >= capped PF − 0.05, max
drawdown no worse than 3pts. D1-uncapped is reported for context.
REJECT (keep the cap) iff V-A-uncapped fails any of those bands.
Cap-4 variants are a dose-response, not decision-driving. The live
system is V-A, so the V-A comparison decides.
## Results

<!-- written by backtest_issue44_uncapped.py; re-running replaces this section -->
### Headline (full window Jan 2024 – Dec 2026; the only difference within each family is max buys/day)

| Variant | End | Realized | PF | Max DD | Buys | Win rate |
|---|---:|---:|---:|---:|---:|---:|
| D1-capped | $2613.04 | $+613.91 | 1.08 | -27.93% | 1078 | 48.1% |
| D1-cap4 | $2901.35 | $+902.91 | 1.10 | -31.49% | 1229 | 49.1% |
| D1-uncapped | $2578.98 | $+574.77 | 1.07 | -31.65% | 1156 | 47.8% |
| V-A-capped | $3298.14 | $+1322.04 | 1.17 | -25.07% | 1029 | 53.6% |
| V-A-cap4 | $2483.36 | $+494.92 | 1.07 | -41.69% | 948 | 51.6% |
| V-A-uncapped | $2838.18 | $+839.71 | 1.11 | -38.76% | 1017 | 52.6% |

### Verdict (pre-registered rule, issue #44)

V-A-uncapped vs V-A-capped: realized Δ $-482.32 (band −$100), PF Δ -0.06 (band −0.05), max-DD Δ +13.69pts (band +3pts).

**Verdict: REJECT — keep the cap.**

Trade logs: `backtest-issue44-d1-capped-trades.csv`, `backtest-issue44-d1-cap4-trades.csv`, `backtest-issue44-d1-uncapped-trades.csv`, `backtest-issue44-va-capped-trades.csv`, `backtest-issue44-va-cap4-trades.csv`, `backtest-issue44-va-uncapped-trades.csv`. Unit tests: `tests/test_issue44_uncapped.py`.

