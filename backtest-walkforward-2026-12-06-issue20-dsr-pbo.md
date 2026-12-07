# Issue #20 — Deflated Sharpe and PBO for D1, Dec 6 2026

Question: D1 (+30.65%, realized +$613.91, Jan 2024-Dec 2026) was selected as the best of many variants tried on the same window, and the trial count was never logged. The expected best Sharpe under zero true edge rises with the number of trials tried. Does D1's edge survive deflation for the search effort, and does the in-sample winner hold up out-of-sample? Sources: Bailey & Lopez de Prado (2014), "The Deflated Sharpe Ratio"; Bailey et al. (2016), "The Probability of Backtest Overfitting". Pure simulation on historical bars — no orders were placed.

## Trial ledger (reconstructed from the repo's backtest reports)

Primary N = 14 distinct strategy variants evaluated on the full window Jan 1 2024 - Dec 4 2026. Every variant was re-run in this process and had to reproduce its published numbers (end value, buys, closed positions, realized P&L) before its returns entered the PBO; all did.

| # | Variant | Report |
|---:|---|---|
| 1 | Baseline score-only | backtest-walkforward-2024-2026.md |
| 2 | News-gated Run A | backtest-walkforward-2024-2026-news.md |
| 3 | Shell-only | backtest-risk-shell-2024-2026.md |
| 4 | Shell + TP5, $500 cap | backtest-risk-shell-plus5-2024-2026.md |
| 5 | V1 shell + TP5, shrink $300 | backtest-walkforward-2026-12-05-combined.md |
| 6 | D1 shell + TP5, skip over $300 | backtest-walkforward-2026-12-05-combined.md |
| 7 | D2 shell + TP5, shrink, max 6 | backtest-walkforward-2026-12-05-combined.md |
| 8 | V-A no-Chandelier | backtest-issue8-chandelier-gap.md |
| 9 | V-B stop 3xATR | backtest-issue8-chandelier-gap.md |
| 10 | T1 trim-half at +5% | backtest-walkforward-2026-12-06-issue17-trim-vs-tp10.md |
| 11 | T2 +10% full exit | backtest-walkforward-2026-12-06-issue17-trim-vs-tp10.md |
| 12 | D1 + ATR-extension veto | backtest-atr-extension-veto-2026-12-06.md |
| 13 | Vol-target V1 (strategy vol 126d/12%) | backtest-walkforward-2026-12-06-issue19-voltarget.md |
| 14 | Vol-target V2 (SPY vol 21d/20%) | backtest-walkforward-2026-12-06-issue19-voltarget.md |

Sensitivity N = 25 adds the 11 adjacent-window variants that fed the selection history (different windows, so they enter the DSR sensitivity only, never the PBO):

- Sep-Dec 2026 basket v1 (Sep-Dec 2026) — backtest-2026-12-02.md
- Sep-Dec 2026 basket v2 (Sep-Dec 2026) — backtest-2026-12-04.md
- News Run B score-only (Jun-Dec 2026) — backtest-walkforward-2024-2026-news.md
- News Run B gated (Jun-Dec 2026) — backtest-walkforward-2024-2026-news.md
- QP V1 gated +5% cap 6 (Jun-Dec 2026) — backtest-walkforward-2026-06-01-quickprofit.md
- QP V2 gated +5% no cap (Jun-Dec 2026) — backtest-walkforward-2026-06-01-quickprofit.md
- QP V3 gated +3% cap 6 (Jun-Dec 2026) — backtest-walkforward-2026-06-01-quickprofit.md
- QP S1 ungated +5% cap 6 (Jun-Dec 2026) — backtest-walkforward-2026-06-01-quickprofit.md
- QP S2 ungated +5% no cap (Jun-Dec 2026) — backtest-walkforward-2026-06-01-quickprofit.md
- QP S3 ungated +3% cap 6 (Jun-Dec 2026) — backtest-walkforward-2026-06-01-quickprofit.md
- Combined V2 shell + TP5 gated (Jun-Dec 2026) — backtest-walkforward-2026-12-05-combined.md

Not counted, with reasons: the shell+TP5 first run on unadjusted bars (same variant as trial 4, data bug, counted once); the TP5 counterfactual (a decomposition of V1, not a candidate); the realized rescore (a re-presentation of the baseline); the verdict harness, cache-freshness check, crypto entry-date guard and completed-bars fix (code fixes / tooling, not strategy trials). The ledger counts documented variants only — any undocumented sweep would raise N and lower the DSR further.

## D1 daily returns

From the re-run D1 equity curve (trade log identical to the Dec 5 log, byte for byte). T = 734 daily returns, 2024-01-03 to 2026-12-04.

| Statistic | Value |
|---|---:|
| Daily mean return | 0.0484% |
| Daily std (sample) | 1.5477% |
| Skewness | 0.059 |
| Kurtosis (raw; Normal = 3) | 4.234 |
| Sharpe, annualized (rf 0) | 0.50 |
| PSR vs 0 (no trial correction) | 0.802 |

D1's Sharpe is 0.50 — the same value issue #19 computed from the same equity curve. For scale: the Dec 4 report section 4a notes that 10 configs on 1 year of data give an expected best Sharpe of ~1.57 by luck alone.

## Deflated Sharpe Ratio

DSR = Phi[(SR - SR0) / sigma_SR], where SR0 is the expected maximum Sharpe under zero true edge for N trials and sigma_SR comes from the return moments (see the script header for the formulas). DSR > 0.95 is strong evidence of genuine alpha; DSR < 0.50 is no evidence beyond chance given the search effort.

| | N = 14 (primary) | N = 25 (sensitivity) |
|---|---:|---:|
| Expected max Sharpe SR0 | 1.02 | 1.17 |
| sigma_SR (annualized) | 0.59 | 0.59 |
| **DSR** | **0.186** | **0.125** |

## Probability of Backtest Overfitting (CSCV)

S = 16 contiguous blocks over the 734 trading days; 12870 half/half splits. For each split the in-sample winner (best in-sample Sharpe) is ranked by its out-of-sample Sharpe among all 14 strategies. PBO is the fraction of splits where the winner ranks below the median out-of-sample. ~0 robust, < 0.2 reasonably robust, ~0.5 coin flip, > 0.5 anti-fit.

| Metric | Value |
|---|---:|
| **PBO** | **0.479** |
| Mean OOS rank of the IS winner | 0.502 |
| Fraction of splits with winner rank < 0.25 | 0.235 |

### How often each strategy wins in-sample, and how it does out-of-sample when it does

| Strategy | Full-window Sharpe | IS-win share | Mean OOS rank when IS winner |
|---|---:|---:|---:|
| Baseline score-only | 0.89 | 42.7% | 0.534 |
| V-A no-Chandelier | 0.83 | 29.3% | 0.706 |
| T1 trim-half at +5% | 0.64 | 8.4% | 0.333 |
| V-B stop 3xATR | 0.62 | 8.1% | 0.418 |
| Vol-target V2 (SPY vol 21d/20%) | 0.52 | 0.6% | 0.251 |
| D1 shell + TP5, skip over $300 | 0.50 | 0.0% | 0.231 |
| T2 +10% full exit | 0.38 | 0.7% | 0.097 |
| Shell + TP5, $500 cap | 0.37 | 2.1% | 0.128 |
| D1 + ATR-extension veto | 0.32 | 0.0% | 0.077 |
| Vol-target V1 (strategy vol 126d/12%) | 0.30 | 0.1% | 0.077 |
| D2 shell + TP5, shrink, max 6 | 0.08 | 0.2% | 0.010 |
| Shell-only | 0.07 | 1.8% | 0.002 |
| News-gated Run A | -0.04 | 5.9% | 0.007 |
| V1 shell + TP5, shrink $300 | -0.05 | 0.0% | 0.000 |

D1 wins in-sample on 1 of 12870 splits (0.0%); when it does, its mean out-of-sample rank is 0.231.
The highest full-window Sharpe belongs to the score-only baseline (0.89) — the variant that barely trades and lets six positions ride the bull market — not to D1 (0.50).

## Verdict (from the pre-registered criteria)

**NO EVIDENCE BEYOND CHANCE.** DSR(N=14) = 0.186 and PBO = 0.479: D1's edge does not survive deflation for the search effort.

What this does and does not mean: a DSR below 0.95 does not prove D1 has no edge — it says this 3-year window, after charging for the 14 variants tried, cannot establish one. The live paper account is the forward test that can. No live-rule change follows from this issue either way.

## Caveats — read before trusting the number

- **Trials are not independent.** All 14 variants share the same entries, scores and bars, so their Sharpes are highly correlated. DSR assumes independent trials; with correlated trials the effective N is lower than 14, which would raise the DSR — but the ledger may also miss undocumented sweeps, which would lower it. Treat N = 14 as the documented count, not a bound.
- **One window is one sample.** The full window is a single 3-year sample (strong bull market plus the 2025-2026 drawdown). CSCV re-splits that same window; it measures stability within the window, not generalization to a new one.
- **Survivorship bias.** universe.txt is today's S&P 500 (Dec 2025) applied to 2024-2026. Names that were delisted, acquired, or dropped from the index since 2024 are missing, which flatters every variant's Sharpe, including D1's.
- **Score-only entries.** These sims buy every score-qualified name; the live bot buys only after real-world research (fresh catalyst). The live gate could help or hurt the realized Sharpe — it is not in these numbers.
- **Daily-close decisions vs the hourly live bot.** The live bot checks positions hourly and can exit intraday on a stop touch; these sims check once per day.
- **No commissions/fees; no slippage** except the gap-aware stop (open below the stop fills at the open).
- **Cache manifest absent.** The adjusted bars cache carries its own provenance (feed "iex (default) + split-adjusted") but the manifest file issue #5 specified (bars_cache_2024_2026_adj.manifest.json) was never generated — `python3 adjust_splits.py` was not re-run after PR #12 merged. The D1 byte-identical reproduction check is the freshness evidence for this run instead; generating the manifest is a separate follow-up, not part of this issue.
- **Reproducibility.** Per-strategy daily returns are saved in backtest-walkforward-2026-12-06-issue20-daily-returns.csv next to this report; the DSR and PBO are recomputable from that file plus the trial ledger above.

