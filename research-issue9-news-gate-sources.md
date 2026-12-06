# Issue #9: news-gate coverage gaps — source evaluation + EDGAR integration

Date: Dec 6, 2026. Work: `edgar_filings.py` + `--supp-edgar` gate wiring
in `backtest_walkforward_news.py`, tests in `tests/test_edgar_filings.py`.

## The two gaps (verified, not assumed)

- **No history before ~Apr 2026.** The Alpaca news cache
  (`news_cache_2024_2026.json`, 649 articles) has its earliest article
  2026-04-29. The full-window gated backtest therefore vetoed everything
  before ~May 2026 for lack of feed, not lack of catalyst.
- **Analyst actions missing.** The cache holds exactly one SNAP article
  (2026-08-03 earnings). The Dec 1, 2026 Wells Fargo SNAP note — the
  actual catalyst for the bot's first trade — is not in the feed.

## Sources evaluated

| Source | Analyst actions? | Pre-Apr-2026 news? | Verdict |
|---|---|---|---|
| SEC EDGAR 8-K filings | No (not a filing) | Yes — 8-Ks back to 2008 | **Wired in** (this PR) |
| yfinance (Yahoo) | Yes, in principle (`upgrades_downgrades`) | Recent news only | **No-go — tested, fails here** |
| FMP Stock Grades / Historical Stock Grades | Yes (firm, date, from/to grade) | Grades history, not news | Best keyed option — needs a free key |
| Finnhub free tier | No — Recommendation Trends only (monthly counts, no dates); upgrade/downgrade is $75/mo Estimate-1 | No | No-go |
| Alpha Vantage NEWS_SENTIMENT | No | Back to ~2022, but premium only ($49.99/mo) | No-go on free tier |
| Tiingo News (free Starter) | No | No — 3 months queryable history on self-serve plans | No-go for the gap |
| Polygon / Massive free Basic | No | Partial — 2 years (Dec 2024+), misses Jan–Nov 2024 | Second-best keyed option for news |

Sources: vendor pricing/docs pages as of Dec 2026 — FMP pricing
(`site.financialmodelingprep.com/developer/docs/pricing`: Stock Grades
and Historical Stock Grades on Basic, symbol-limited to ~87 names,
10 responses/call cap on historical, 250 calls/day); Finnhub/Alpha
Vantage plan comparisons (sentisense.ai, adanos.com); Tiingo plan
notes (3-month news window on self-serve); Massive pricing (free
Basic: 5 calls/min, 2 years of news history).

### yfinance — tested live from this VM, fails

`yfinance` 1.8.0, `Ticker('SNAP').upgrades_downgrades`: the cookie/crumb
fetch timed out, then the data request timed out after 30s with 0 bytes
received. A source that hangs per ticker cannot be an unattended hourly
dependency, and it is an unofficial scrape of Yahoo's internal API
(fragile, ToS-grey). No-go even if it worked intermittently.

### FMP — the analyst-action source to wire next (needs a key)

FMP's free Basic plan ($0, 250 calls/day) includes the Stock Grades and
Historical Stock Grades endpoints — per-action records with firm, date,
previous/new grade. Limits that matter: symbol coverage on Basic is
"limited to AAPL, TSLA, AMZN and 84 more" (~87 names, presumably the
largest), and Historical Stock Grades is capped at 10 responses per
call, so a full history needs paging. Integration sketch (not built —
no key exists yet): a `fmp_grades.py` module mirroring
`edgar_filings.py` (one grades fetch per symbol, cached to
`fmp_grades_cache.json`, gate passes on a fresh upgrade/downgrade/
initiation in the 48h window), behind its own flag. **Needs Ben to
create a free FMP key**; the key must never be committed (same handling
as the Alpaca keys in `~/TOOLS.md`). Open question for the helper: does
the 87-symbol Basic limit cover the traded basket (SNAP, MARA, DKNG,
…)? If not, FMP only helps large-caps and the analyst-action gap stays
open for small names.

## What was wired in: EDGAR 8-K filings

`edgar_filings.py` (stdlib only, no key, no credentials) fetches 8-K
filings per symbol from `data.sec.gov` (CIK resolved via
`company_tickers.json`, one call per symbol, cached to the gitignored
`edgar_filings_cache.json`). An 8-K is a company-disclosed material
event — earnings release, guidance, M&A, executive change — a
legitimate fresh-catalyst signal. The gate (`--supp-edgar`, off by
default) passes a candidate on a fresh 8-K filed in the 48h window
(date granularity: filings carry no time) OR on fresh news, and reports
the two sources separately. No live rule changes: this touches only the
backtest gate; `trade.py` is untouched.

Coverage of the cache built during the diagnostic run: 279 symbols
fetched, 274 with ≥1 8-K, 31,139 8-Ks (2008–2026), 10,108 inside the
sim window. No 8-Ks for: BTC/USD, ETH/USD (crypto), SOXL, TQQQ
(ETFs), NIO (foreign issuer — files 6-K, not 8-K). Resolver gaps found
and fixed in this PR: Brown-Forman is `BF-B` (hyphen) in the SEC map,
not `BF/B`; WBD (CIK 1437107) and PSKY (CIK 2041610) are absent from
`company_tickers.json` entirely and are covered by a verified
`CIK_OVERRIDES` map (verified via `efts.sec.gov`, Dec 6, 2026).

What EDGAR does **not** cover: analyst actions (the Wells Fargo SNAP
note is not a filing and stays missing), general press, and foreign
issuers.

## Diagnostic: full-window gated sim, news-only vs news + EDGAR

Command: `python3 backtest_walkforward_news.py --supp-edgar`
(worktree, same bars/news caches as the Dec 5 run). A control re-run
without the flag reproduced the committed Dec 5 numbers exactly
(613 gate days, 3064 checks), so every delta below is the EDGAR
source, not cache drift.

| Run A (Jan 2024–Dec 2026) | News only | News + EDGAR |
|---|---:|---:|
| Final value | $1,969.31 | $2,641.50 |
| Return | −1.53% | +32.08% |
| Max drawdown | −11.65% | −23.10% |
| Buys / closed | 38 / 32 | 48 / 42 |
| Win rate (closed) | 21.9% | 40.5% |
| Profit factor | 0.22 | 0.32 |
| Realized P&L | −$278.80 | −$251.29 |
| Buys by year (2024 / 2025 / 2026) | 0 / 0 / 38 | 22 / 11 / 15 |

Gate stats: 71 gate days, 355 checks, 101 passed — **65 passed on a
fresh 8-K but not on news** — 254 vetoed, 71.5% veto rate (was 96.7%).
279 symbols in the EDGAR cache (274 with ≥1 8-K); the re-run after the
resolver fix needed only 3 new SEC fetches.

| Run B (Jun–Dec 2026, coverage window) | News only | News + EDGAR |
|---|---:|---:|
| Final value | $1,840.73 | $1,870.00 |
| Return | −7.96% | −6.50% |
| Buys / closed | 35 / 29 | 35 / 29 |
| Win rate (closed) | 20.7% | 13.8% |
| Realized P&L | −$282.11 | −$276.69 |

## Read this before celebrating the +32%

The Run A headline (+32.08%) is **mostly unrealized open positions**,
the same trap the first walk-forward report flagged (realized trading
negative while the headline was positive from unrealized positions).
Realized P&L is still negative (−$251.29 vs −$278.80), the rescued
2024 trades realized −$127.55 and 2025 −$72.27, and max drawdown got
worse (−23.10% vs −11.65%). EDGAR fixes the **coverage** problem — the
full-window gated backtest is now a measurement of real catalysts
instead of a measurement of feed absence — but it does not fix the
**edge** problem: the rescued trades lost money, because the score has
no edge in this window. In the coverage window, where news already
exists, EDGAR changes almost nothing (+1.46pp return, win rate down),
which is exactly what a supplementary source should do.

## Reproduce

```sh
python3 backtest_walkforward_news.py --supp-edgar
```

Re-fetches EDGAR filings once per symbol (~280 SEC calls, cached);
re-running with the cache present makes no SEC calls. Without the flag
the run is byte-identical to the Dec 5 baseline (verified by the
control re-run). Tests: `python3 tests/test_edgar_filings.py`
(15 tests, offline — SEC calls stubbed; 3 gate-wiring tests fail on
the pre-change code with `TypeError: gate_check() got an unexpected
keyword argument 'edgar_cache'`).
