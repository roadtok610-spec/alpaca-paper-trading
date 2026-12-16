# Issue #92 — expanded-universe walk-forward comparison

Baseline: 521-name universe (S&P 500 + extras), bars_cache_2024_2026_adj.json at sha256 `5a6aa1451576…` (pristine, manifest-checked).
Expanded: baseline + the 200-name small/mid-cap slice (universe_smallcap.txt), 722 symbols, 556,695 bars.
Window: 2024-01-01 → 2026-12-04, $2,000 flat, live V-A rules (Chandelier removed). Score-only entries — the V2 news-gated variant is not run: the news cache has no coverage for the new names and unknown (date, symbol) counts as a veto.

## Verdict: HOLD

slice-name trades net $+345.72 (>= $0) and expanded D1 pf_net 1.08 is within 0.05 of baseline 1.05.

## D1 (skip over-cap buys — the release-gate variant)

| Run | End value | Realized (gross) | Cost | Realized (net) | PF (net) | Win rate | Buys | Closed | Max DD |
|---|---|---|---|---|---|---|---|---|---|
| Baseline, crypto model (1.5bp crypto / 5bp eq) | $2,613.04 | $+613.91 | $251.18 | $+362.72 | 1.05 | 48.1% | 1078 | 1068 | -27.9% |
| Expanded, crypto model (slice at 5bp — universe effect only) | $3,250.83 | $+1,237.28 | $271.18 | $+966.10 | 1.11 | 50.9% | 1169 | 1157 | -23.7% |
| Expanded, small-cap model (slice at 15bp — honest costs) | $3,250.83 | $+1,237.28 | $536.85 | $+700.43 | 1.08 | 50.9% | 1169 | 1157 | -23.7% |

## V1 (live rules — shrink over-cap buys)

| Run | End value | Realized (gross) | Cost | Realized (net) | PF (net) | Win rate | Buys | Closed | Max DD |
|---|---|---|---|---|---|---|---|---|---|
| Baseline, crypto model | $1,832.05 | $-167.73 | $178.88 | $-346.61 | 0.93 | 43.8% | 720 | 715 | -31.8% |
| Expanded, crypto model | $2,282.06 | $+280.26 | $220.94 | $+59.32 | 1.01 | 46.4% | 918 | 910 | -29.5% |
| Expanded, small-cap model | $2,282.06 | $+280.26 | $401.09 | $-120.83 | 0.98 | 46.4% | 918 | 910 | -29.5% |

## Decomposition — expanded D1, small-cap model

Closed positions split by slice membership (net = gross realized − round-trip cost):

| Trades | n | Gross | Cost | Net | Wins | Gap-loss $ | Gap exits | TP5 exits |
|---|---|---|---|---|---|---|---|---|
| slice | 623 | $+757.52 | $411.80 | $+345.72 | 327 | $-1,113.97 | 71 | 315 |
| old | 534 | $+479.76 | $125.05 | $+354.71 | 262 | $-1,101.06 | 61 | 258 |

Same split on the gross (cost-free) run, for reference: slice gross $+757.52 on 623 trades, old gross $+479.76 on 534 trades.

## Slice character

The slice is the 200 most liquid S&P MidCap 400 / S&P SmallCap 600 names: kept dollar-ADV range $558.6M down to $109.3M/day. That is the liquid end of mid-caps, not the thin tail — the $5M floor barely binds: 23 of the 977 floor-tested candidates failed it; 983 candidates in total, 6 had no usable bars and were excluded before the floor test, 954 passed. The 15bp small-cap half-spread is therefore conservative for these names: their true spreads are likely tighter. A later slice reaching down the ladder (the $5–50M ADV band) would test the niche-news thesis more directly, but it needs wider spreads and a gap-risk read first — filed as follow-up issue #101, not decided here.

## Method notes

- Selection: fetch_smallcap_slice.py (Wikipedia S&P 400/600 lists, dedupe, $5.00 / $5M floor, top 200 by dollar ADV). Selection is deterministic: the --select-only run and the full run picked the same 200.
- Survivorship bias: both universes are today's constituent lists backfilled over 2024-2026 — the baseline is today's S&P 500 and the slice was selected from the Dec 2026 Wikipedia S&P MidCap 400 / S&P SmallCap 600 lists, ranked by current dollar ADV. Names that were delisted, acquired, or dropped from the indices since 2024 are missing, which flatters the absolute results; the liquidity ranking adds a further look-ahead favouring the slice. The direction of the expanded-vs-baseline comparison stands, but its magnitude is flattered by an unquantified amount: the liquidity ranking is differential bias favouring the slice, and small/mid-cap delisting and index-drop rates need not match large-cap, so the delta should not be read as clean, and neither level as achievable in real time.
- Bars: split-adjusted Alpaca, 2023-11-01 → 2026-12-04, merged into both caches; 4 ratio-near gaps found in the already-adjusted bars (BILL 2025-02-07, CORT 2024-01-02, GME 2024-05-13, HIMS 2026-03-09) — real moves, left untouched. Slice bars min/median/max: 373/776/776.
- Costs are a diagnostic overlay: they change no fill, no cash balance and no gross realized P&L, so the gross runs reproduce their controls exactly.
- Screen runtime on the expanded universe: 8.5s for the full 721-symbol screen (Dec 10, 2026, pre-market; 706 screened, 11 no-data, 2 stale, 0 below the liquidity floor, 2 banned excluded) — the 200 extra names cost nothing measurable; the fetch is batched and the scoring is per-symbol. All 200 slice names returned fresh bars and passed the floor live.
