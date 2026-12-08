# Issue #47 Phase 1: Alpaca cache extended to Jan 2016

Alpaca free (default/IEX) history floor is 2016-01-04 (corrected Dec 8, 2026 — the Dec 7 finding of 2020-07-27 was wrong; SPY/AAPL/MSFT each return 1,258 bars for 2016-2020 starting 2016-01-04, 0 bars in 2015). The 3-year cache (Jan 2024-Dec 2026) covered a single regime cycle; this extends the window to ~11 years. Phase 2 (Tiingo pre-2016) is separate: see fetch_tiingo.py; overlap verification passes (AAPL/MSFT/SPY, 776 overlap days each, raw and adjusted closes agree to the cent).

## Cache

- Raw: `bars_cache_2016_2026.json` (Alpaca fetch 2016-01-01T00:00:00Z..2026-12-05T00:00:00Z, feed recorded in the file)
- Adjusted: `bars_cache_2016_2026_adj.json` (split-adjusted by `adjust_splits.py`, manifest `bars_cache_2016_2026_adj.manifest.json`)
- Symbols: 522; date range 2016-01-04..2026-12-05; 1379123 bars total
- The 2024-2026 slice reproduces the published D1 and V-A numbers exactly (asserted in this script before any full-window result is trusted): D1 end $2613.04, realized $613.91, 1078 buys; V-A end $3298.14, realized $1322.04, 1029 buys.

## Split adjustments

- 101 splits detected and adjusted (including GE 1:8 reverse split 2021-08-02 — the ratio list gained 8 and 1/8 for this cache; see `adjust_splits.py`).
- 96 overnight gap events left untouched (not within 3% of a clean split ratio).

Most extreme untouched gaps — review items, not necessarily errors (spinoffs and real crashes look the same as missed splits; the corporate-actions cross-check is issue #2):

| Symbol | Date | Open / prev close |
|---|---|---:|
| RIOT | 2016-03-31 | 7.7000 |
| MARA | 2019-04-08 | 3.5665 |
| EXE | 2020-04-15 | 147.9421 |
| EXE | 2020-06-09 | 0.2883 |
| EXE | 2021-02-10 | 3.6287 |
| DXCM | 2022-06-13 | 0.2410 |
| DD | 2026-06-24 | 3.1016 |
| CTVA | 2026-10-01 | 0.1860 |
| SNDK | 2026-11-20 | 0.1192 |

## Full-window results (2016-01-04..2026-12-04, score-only, no news gate)

Same rules as the D1/V-A runs on the 3-year window — the harness is unchanged; only the cache and the sim window differ. V-A is D1 with the Chandelier exit removed (adopted Dec 7, issue #30).

| System | End value | Realized P&L | Profit factor | Max DD | Buys | Win rate |
|---|---:|---:|---:|---:|---:|---:|
| D1 | $7390.53 | $+5395.50 | 1.17 | -23.48% | 4620 | 49.2% |
| V-A (no Chandelier) | $9637.97 | $+7653.42 | 1.22 | -21.60% | 4662 | 54.5% |

How to read this comparison: the full-window run starts in 2016 with $2,000, so its 2024-2026 trades are NOT the same trades as the 3-year run (path dependence — different cash and open positions by 2024). Do not expect the by-year 2024-2026 rows below to sum to the published 3-year realized P&L; the slice reproduction above is the validity check, not the by-year sums. What the full window does test is whether the V-A adoption (decided Dec 7 on the 3-year window, where V-A beat D1 by +$708 realized) still holds over eleven years and three more regimes. If the gap narrows or reverses here, the adoption is not confirmed by the longer window — it is a 3-year-window result.

### D1 by exit year

| Year | Closed | Realized P&L |
|---|---:|---:|
| 2016 | 257 | $+350.88 |
| 2017 | 293 | $+444.32 |
| 2018 | 348 | $-265.68 |
| 2019 | 384 | $+493.28 |
| 2020 | 466 | $+1453.72 |
| 2021 | 487 | $+588.29 |
| 2022 | 480 | $-585.53 |
| 2023 | 464 | $+1771.55 |
| 2024 | 472 | $-367.04 |
| 2025 | 488 | $+795.40 |
| 2026 | 467 | $+716.30 |

### V-A by exit year

| Year | Closed | Realized P&L |
|---|---:|---:|
| 2016 | 265 | $+835.66 |
| 2017 | 282 | $+958.41 |
| 2018 | 345 | $-329.19 |
| 2019 | 416 | $+1429.73 |
| 2020 | 479 | $+1637.18 |
| 2021 | 490 | $+648.07 |
| 2022 | 481 | $-579.26 |
| 2023 | 463 | $+1790.83 |
| 2024 | 470 | $-386.46 |
| 2025 | 489 | $+801.97 |
| 2026 | 467 | $+846.49 |

Trade logs: `backtest-issue47-d1-2016-2026-trades.csv`, `backtest-issue47-va-2016-2026-trades.csv`.

## Limitations (read before trusting the 11y numbers)

- Score-only: the news gate cannot be replayed before ~Apr 2026 (Alpaca News history), so this is an upper bound on trade frequency, as with the 3-year runs.
- Survivorship bias: the universe is the CURRENT S&P 500 (plus the basket extras) applied to the past; names that died since 2016 are missing, which flatters the result.
- The 2020-2022 stretch includes the COVID crash and recovery and the 2022 bear market — regimes the 3-year window never saw. A system that looks good on 2024-2026 and bad here has not earned a live-rule change.
- Early-window scores need 25 bars of history: no position can be entered before early Feb 2016 even though the window opens Jan 4.
- Ticker reuse: EXE stitches two different companies — ~$0.15 penny-stock bars (100M+ volume) before Apr 15, 2020, then ~$19 after a 147x overnight jump, plus zero-volume flat $11.85 bars Feb 1-9, 2021. No position was held across the jump in either run (checked in the trade logs), so realized P&L is unaffected — but any symbol-level analysis on EXE, or on other reused tickers, must treat the seam as a break, not a price move.
- SQLite: the 2016 cache has not been built into `bars.db` yet — that step runs after this branch rebases onto main (PR #56 layer): `python3 cache_to_sqlite.py --cache bars_cache_2016_2026_adj.json`. The JSON cache is the source of truth and is cheap to re-fetch from Alpaca.

