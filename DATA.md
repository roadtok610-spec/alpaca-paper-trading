# Data caches

How historical bars are stored, and which file is the authority for what.
Issue #46 added the SQLite cache; issue #47 fills it with a larger window.

## Files

| File | What it is | Committed? |
|---|---|---|
| `bars_cache_2024_2026.json` | Raw Alpaca bars (IEX feed), as fetched | No (gitignored) |
| `bars_cache_2024_2026_adj.json` | Split-adjusted bars — **the source of truth** | No (gitignored) |
| `bars_cache_2024_2026_adj.manifest.json` | sha256 provenance for the adjusted cache (issue #5) | No (gitignored) |
| `bars_cache_2016_2026.json` | Raw Alpaca bars, Jan 2016–Dec 2026 (issue #47) | No — on the `data/caches` branch |
| `bars_cache_2016_2026_adj.json` | Split-adjusted bars, Jan 2016–Dec 2026 (issue #47) | No — on the `data/caches` branch |
| `bars_cache_2016_2026_adj.manifest.json` | sha256 provenance for the 2016 adjusted cache | No — on the `data/caches` branch |
| `splits_detected_2016_2026.json` | Splits found in the 2016 fetch | No — on the `data/caches` branch |
| `bars.db` | SQLite copy of the adjusted bars (issue #46) | No (gitignored) |
| `splits_detected.json` | Splits found by `adjust_splits.py` | No (gitignored) |
| `news_cache_2024_2026.json` | Cached news for the news gate | No (gitignored) |
| `news_store.json` | Ingested news + 8-K items, keyed by article/filing id (issue #90) | No (gitignored) |
| `news_digest.md` | Hourly per-symbol digest the trading run reads (issue #90) | No (gitignored) |

The raw cache stays JSON: it is `adjust_splits.py`'s input. Only the
**split-adjusted** bars go into SQLite — that is what the backtests read.

## SQLite schema (issue #46, pre-registered)

```sql
CREATE TABLE symbols (
    id INTEGER PRIMARY KEY,
    symbol TEXT UNIQUE NOT NULL
);
CREATE TABLE bars (
    symbol_id INTEGER NOT NULL,
    date INTEGER NOT NULL,          -- YYYYMMDD, e.g. 20240715
    open REAL, high REAL, low REAL, close REAL,
    volume INTEGER,
    source TEXT NOT NULL DEFAULT 'alpaca',
    PRIMARY KEY (symbol_id, date)
) WITHOUT ROWID;
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
-- meta keys: feed, fetched_at, source, splits_adjusted (JSON), generated_at
```

Why this shape, and not the obvious one:

- **Normalized, not naive.** The naive schema (TEXT symbol + TEXT date
  + a date index) measured **43.5 MB** — bigger than the 22.4 MB JSON.
  Never use it.
- **WITHOUT ROWID with the `(symbol_id, date)` primary key.** A
  per-symbol read is a primary-key-prefix scan, so no second index is
  needed for the harness's read pattern.
- **No date index.** A one-day cross-section query costs ~25 ms without
  one (~2 ms with one, measured Dec 7). No current reader queries by
  day, so the ~5 MB index is not paid for. Add it if a cross-section
  reader ever needs it.
- **`source` from day one.** Issue #47's second source (Tiingo) lives in
  the same table; rows are told apart by `source`, not by separate DBs.

## Measured sizes and speeds

Live adjusted cache, Dec 2026: **522 symbols, 402,514 rows**,
Jan 2024–Dec 2026 (bars from Nov 2023).

| | Size |
|---|---|
| JSON adjusted cache | 22.4 MB |
| SQLite, normalized, no date index (Dec 7 estimate) | 23.5 MB |
| SQLite, as built by `cache_to_sqlite.py` (verified Dec 8) | 25.5 MB |

The as-built DB runs ~2 MB over the Dec 7 estimate. The per-row `source`
value (`'alpaca'`, ~7 bytes × 402,514 rows) accounts for ~3.1 MB of the
as-built size — rebuilding the same DB without the column gives 22.4 MB
against 25.5 MB as built — so the Dec 7 estimate must itself differ from
the as-built in some other way (different page fill, meta content, or
cache version): 23.5 + 3.1 = 26.6, not 25.5. The sizes are as measured;
only the reconciliation was off. 10-year estimate at the same density: ~78 MB without a date
index, ~94 MB with one. Repo storage for a committed DB is decided in
issue #47 — no DB file is committed by the #46 PR.

Query speeds on the as-built DB (Dec 8 verification):

| Query | Time |
|---|---|
| One symbol's closes (776 rows) | 1.1 ms |
| One day's cross-section (517 rows, no date index) | ~25 ms |
| Full `load_bars` (all 522 symbols) | 1.2 s |

A full load is slower from SQLite than from JSON here: `load_cache`
measures ~0.9 s from JSON vs ~1.5–2.0 s from SQLite on this cache, so
for the harness's load-everything pattern SQLite is currently the slower
path. The per-symbol fast path is real (one symbol's closes in ~1 ms)
but no current reader uses it — the harness loads all 522 symbols either
way. The SQLite value is queryability, and the home for issue #47's
larger dataset, not faster full loads.

## Building the DB

```sh
python3 cache_to_sqlite.py [--cache bars_cache_2024_2026_adj.json] [--db bars.db]
```

The converter (`sqlite_cache.build_db`) rebuilds the DB from scratch each
run, so re-running it is idempotent: same JSON in, same DB content out.
The DB defaults to `bars.db` next to the JSON cache.

## How the harness reads bars

`backtest_walkforward_combined.py` (and only it, for now) loads bars
through `sqlite_cache.load_cache()`:

- `bars.db` exists next to the `--cache` file → read SQLite.
- Otherwise → read the JSON cache, exactly as before.
- `--db PATH` overrides the DB location.

Both paths return the same dict shape (`{'feed', 'fetched_at',
'symbols': {SYM: [[date, o, h, l, c, v], ...]}, 'splits_adjusted'}`),
so `precompute()` — and therefore every simulation — behaves
identically. A unit test (`tests/test_issue46_sqlite.py`) asserts full
`precompute()` dict equality between the two paths on synthetic data
including a split-affected symbol; the round-trip was also verified exact
on all 522 real symbols, and `precompute()` equality was verified on the
full real cache too.

Two subtleties make "identical" actually hold, and both are covered by
tests — do not "simplify" them away:

- **OHLC are floats on both paths.** The JSON cache stores whole-number
  prices as ints (a 545 close) while a REAL column always returns
  floats, and Python's `sum()` adds ints exactly but floats with
  rounding — so the same five closes summed to values a ULP apart
  depending on the source (4 of 772 SPY MA5 values differed this way
  before the fix). `load_cache()` coerces every bar's OHLC to float on
  both paths. Volume stays int: the INTEGER column preserves it exactly.
- **Symbol order is preserved.** `precompute()` builds its per-date
  score lists by iterating the symbols dict, so iteration order is part
  of the precompute input. Symbol ids are assigned in the JSON cache's
  symbol order (not sorted), and `load_bars()` returns them in id order,
  so a load reproduces the cache's order exactly.

**Freshness:** the JSON cache stays the freshness authority. The harness
still runs `cache_freshness.verify_or_exit` on the JSON cache (manifest
check, issue #5) before loading bars from either source — a stale JSON
means a stale DB, since the DB is built from that JSON. Rebuild the DB
after regenerating the adjusted cache.

## Tiingo slice storage (issue #47 Phase 2, undecided)

The Tiingo pre-2016 slice is costly to re-fetch (500 unique
symbols/month), so its home must be settled before the fetch runs —
Git LFS or a GitHub Release asset. The choice is made in the Phase 2
PR, not here: no Tiingo data exists yet (issue #64 nit 6).

## News pipeline (issue #90)

`news_ingest.py` runs hourly, before the trading run (or invoked by it
— see STRATEGY.md): one Alpaca News call for holdings (from
state.json) + the screen's top candidates (`--symbols`), plus EDGAR
8-K filings for uncached symbols, stored in `news_store.json` and
rendered as `news_digest.md`. The digest is the trading run's first
research source — it replaces the ad-hoc searches that missed the Dec 9
META ruling in the 08:04 run (journal 2026-12-09).

- Window: last 48h, filtered in code as well as by the API's start/end.
  Each item carries its published timestamp (and age in hours) in the
  digest; filings carry a date only — no intraday time exists for them.
- Store: keyed by article id (`news:<id>`) / accession (`edgar:<acc>`),
  deduped across runs, pruned to the last 7 days. `--digest-only`
  regenerates the digest from the store without fetching.
- Budget (per hourly run): 1 Alpaca News call (1 page, limit 50;
  paginated, hard cap 500 articles) — the free paper account's data API
  allows 200 req/min, so one call an hour is noise. EDGAR: at most 1
  submissions call per uncached symbol (SEC: <= 10 req/s;
  edgar_filings sleeps 0.12s between calls); cached symbols cost 0.
  Crypto pairs are skipped for EDGAR (no 8-Ks exist for them).
- No orders, no live-rule change — the digest informs the existing
  research step.

Coverage check (verified live Dec 9, 2026, against the Alpaca feed):
- META: the Dec 9 EU General Court ruling (T-8/24) IS in the feed —
  "Meta Platforms Loses EU Court Challenge to Ban on Behavioral
  Advertising", 2026-12-09T11:32:03Z. 12 fresh items for META over
  Dec 8–10 from 1 news API call, plus a Dec 8 8-K (CTO officer
  designation).
- SNAP: the Dec 1 Wells Fargo note is NOT in the feed — the API returns
  0 articles for SNAP over Nov 29–Dec 3, and no 8-K was filed in the
  window either. Analyst actions are not filings and the feed misses
  them; that gap is owned by issue #91 (news processing /
  analyst-action coverage), not by this pipeline.
