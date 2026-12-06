# Issue #16 diagnostic — ATR-extension veto on the D1 walk-forward (Dec 6, 2026)

Pre-registered design (issue #16): veto a stock buy when the decision-day close is more than **2x its own 14-day ATR above the 20-day MA**, or more than **10% above the 20-day MA**. Thresholds fixed before running; not tuned to this window. Source: the Dec 4 quant report §2b, citing the distance-to-MA literature (IJECM 2017: stocks far above their 20/50-day MA underperform nearer-MA stocks over 1–2 weeks; https://ijecm.co.uk/wp-content/uploads/2017/12/5123.pdf). Motivation: the SNAP stop-out post-mortem (journal/2026-12-04.md) — SNAP was bought Dec 2, 2026 at +19.1% in 5 days, at 88% of its 5-day range, and the 0–5 score awarded 3 of its 5 points for exactly that run-up. The Dec 4 chasing guard (cap at 2/5 if up >10% in 5d and above 80% of range) catches the extreme case only; a name can be extended without tripping it.

Harness: `backtest_walkforward_combined.py` D1 (full window Jan 1, 2024 – Dec 4, 2026; skip buys whose ATR-sized notional exceeds $300 instead of shrinking; all other live rules as in STRATEGY.md). The veto is measured at the decision close from data known that day — no look-ahead. Crypto buys are unaffected (fixed $100 / -5% / +5% rules). Pure simulation on cached bars; no orders, no network calls.

## D1 vs D1 + veto (full window)

| Metric | D1 | D1 + veto | Delta |
|---|---:|---:|---:|
| Final value | $2,613.04 | $2,296.75 | $-316.29 |
| Return | +30.65% | +14.84% | -15.81pp |
| Max drawdown | -27.93% | -34.14% | -6.21pp |
| Buys | 1078 | 1015 | -63 |
| Closed positions | 1068 | 1006 | -62 |
| Win rate (closed) | 48.1% | 45.5% | -2.6pp |
| Profit factor | 1.08 | 1.04 | -0.04 |
| Realized P&L | $+613.91 | $+310.67 | $-303.24 |
| Avg win | $16.16 (+0.88R) | $16.23 (+0.89R) | |
| Avg loss | $-13.88 (-0.76R) | $-13.00 (-0.73R) | |
| Candidate-days vetoed as extended | — | 21863 | |
| Open at end | 10 | 9 | |

- "Candidate-days vetoed" counts every score-qualified candidate the veto rejected while the day's buy slots were still open — most would never have been bought anyway (max 2 buys/day). The veto actually blocked 383 extended entries D1 bought (plus 1 still open at the end); the variant replaced most of them with other names, which is why buys fall by only 63 while the book's composition changes a lot.
## What the veto would have blocked in D1

Closed D1 stock positions whose decision-day close was extended by the pre-registered definition (ext_atr > 2.0 or ext_pct > 10%) — i.e. the entries the veto blocks:

- Extended closed entries: 383 of 988 closed stock positions
- Their realized P&L: $-203.44 (avg -0.03R per position)
- Win rate on extended entries: 46.7% (179 wins / 204 losses)
- **-1R losses (R <= -0.9, full stop-outs) among extended entries: 87, totalling $-1,870.35**
- Extended positions still open at the end of D1: 1

Worst extended entries in D1 (full list in `backtest-atr-extension-veto-2026-12-06-extended-entries.csv`):

- FIS: 2026-11-02 -> 2026-11-04, $38.50 -> $30.58, $-60.86 (-3.04R), STOP-ATR-GAP, score 5/5, ext 2.12x ATR / 7.7% above MA20
- NOW: 2026-10-22 -> 2026-10-29, $154.25 -> $120.91, $-53.96 (-2.70R), STOP-ATR-GAP, score 4/5, ext 2.20x ATR / 9.7% above MA20
- DELL: 2024-11-25 -> 2024-11-27, $147.40 -> $124.92, $-44.56 (-2.23R), STOP-ATR-GAP, score 5/5, ext 2.18x ATR / 8.2% above MA20
- VST: 2025-01-24 -> 2025-01-27, $194.02 -> $154.09, $-34.99 (-1.75R), STOP-ATR-GAP, score 4/5, ext 2.69x ATR / 19.1% above MA20
- EME: 2025-10-27 -> 2025-10-30, $749.87 -> $665.00, $-32.09 (-1.60R), STOP-ATR-GAP, score 5/5, ext 2.66x ATR / 10.4% above MA20

Best extended entries in D1 (the winners the veto gives up):

- CRM: 2026-08-20 -> 2026-08-27, $+57.14 (+2.86R), TP5, score 5/5, ext 2.22x ATR / 9.7% above MA20
- SNDK: 2025-09-03 -> 2025-09-04, $+53.94 (+2.70R), TP5, score 4/5, ext 2.56x ATR / 10.9% above MA20
- TPR: 2024-11-08 -> 2024-11-14, $+40.02 (+2.00R), TP5, score 5/5, ext 2.52x ATR / 9.6% above MA20
- APP: 2025-08-01 -> 2025-08-07, $+36.59 (+1.83R), TP5, score 5/5, ext 2.04x ATR / 9.3% above MA20
- SNDK: 2026-01-06 -> 2026-01-07, $+36.08 (+1.80R), TP5, score 5/5, ext 2.21x ATR / 17.0% above MA20

## D1 + veto exits by reason

- TP5: 438
- STOP-ATR: 74
- STOP-ATR-GAP: 51
- CHAND: 224
- CHAND-GAP: 105
- TIME-10: 56
- STOP: 53
- STOP-GAP: 5

## Verdict

REJECT — the pre-registered threshold fails on this window: realized P&L is worse by $-303.24 and the win rate is worse by -2.6pp. Do not adopt it and do not re-tune the threshold on this window. Note the mechanism is real, not the veto: the extended entries the veto blocks were net losers in D1 ($-203.44, 87 -1R stop-outs), and the worst of them gapped through their stops at -2R to -3R — the SNAP pattern. But the veto as specified is far too broad: it fires on 21,863 candidate-days, so it reshapes the whole book, and the replacement buys did worse than the blocked entries by roughly $+506.68 relative to simply not buying them. It also gives up the extended names that run further (best blocked winners +1.8R to +2.9R). A narrower design — e.g. veto only when BOTH legs fire, or a higher ATR multiple — is a new pre-registered issue, not a tweak here.

## Caveats

- One window is one sample (single 3-year window, strong bull plus the 2025–2026 drawdown). A good result here does not prove the veto — it only checks the pre-registered threshold against D1 on the same data.
- Survivorship bias: universe.txt is today's S&P 500 (Dec 2025) applied to 2024–2026; delisted/acquired names are missing, which flatters both variants equally.
- The veto changes which names are bought, so freed cash can fund other buys; the headline delta is the net effect, not just the removed extended entries' P&L.
- The Dec 4 chasing guard already caps the most extreme runners (ret5 > 10% and range > 80%); the veto's marginal value is on names extended without tripping that guard.

