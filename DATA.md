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

## Expanded universe (issue #92)

`universe_smallcap.txt` holds the 200-name small/mid-cap slice added
Dec 10, 2026 (S&P MidCap 400 + S&P SmallCap 600, Wikipedia lists,
$5.00 / $5M liquidity floor, top 200 by trailing-60-bar dollar ADV —
see `fetch_smallcap_slice.py` for the full rule). The slice file is
committed; the bars for its names live in the caches, which are not.

- Extended cache: **722 symbols, 556,695 rows** (adjusted JSON 30.7 MB,
  SQLite 35.3 MB), bars 2023-11-01 → 2026-12-04. Slice bars
  min/median/max: 373/776/776.
- The slice bars were fetched with `adjustment=split`, so the raw and
  adjusted caches carry IDENTICAL bars for these 200 names — the raw
  copy is already adjusted, and `adjust_splits.py`'s ratio detector
  must find nothing to change in them. Four ratio-near gaps exist in
  the fetched bars (BILL 2025-02-07, CORT 2024-01-02, GME 2024-05-13,
  HIMS 2026-03-09): real moves in already-adjusted data, left
  untouched. If `adjust_splits.py` is ever re-run over the merged raw
  cache, cross-check any newly detected "split" in a slice name
  against a corporate-actions source before trusting it — the
  detector cannot tell a real -50% crash from a 2:1 split.
- Provenance: both caches carry a `universe_slice_added` top-level
  key (issue, fetched_at, source, symbol list); the manifest was
  refreshed and still records `splits_adjusted: 31`.
- The live checkout's caches are NOT extended by this PR — the live
  screen fetches bars live and needs only the names in
  `universe_smallcap.txt`. The cache extension is reproducible with
  `python3 fetch_smallcap_slice.py` (re-running it re-fetches and
  re-merges the same 200 names).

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
-- meta keys: feed, fetched_at, source_sha256 (sha256 of the exact source
--   JSON bytes parsed, stamped at build time for the load_cache staleness
--   guard, issues #158/#202; byte-exact, so a manual reformat of the JSON
--   refuses and demands a rebuild — no routine writer reformats it),
--   source, splits_adjusted (JSON), generated_at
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
measures ~0.9 s from JSON vs ~1.1–2.0 s from SQLite on this cache, so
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

## Survivorship bound (issue #256)

The 2016-2026 universe is current membership backfilled. 11y V-A
realised $+7,653.35 unstressed; delisting-stressed analytic
centre $+7,354.06 at p=2%/yr, h=55% (issue #264: analytic centre
preferred over the seed-256 Monte Carlo mean $+7,354.93; true
first-bar cohort and late-entrant sub-bound in the report), and
p5 $+6,524.75 at the p=4%/yr, h=55% stress corner (seed 256). The universe-selection channel (delisted/shrunk-out names
never candidates; pre-inclusion trading of current members) is
unmeasured without point-in-time constituents — see
`survivorship-issue256.md`, generated by
`backtest_issue256_survivorship.py`.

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
- Crypto (issue #97, verified live Dec 12, 2026): the API accepts the
  slash form (`BTC/USD`) without error and a mixed equity+crypto query
  returns the same equity articles as equity-only (META 7d: 22 either
  way), but the feed has no crypto coverage — `BTC/USD`, `ETH/USD`,
  `BTCUSD` and `ETHUSD` each returned 0 articles over 180 days (META:
  476), and bare `BTC`/`ETH` in the feed are unrelated equities
  (Bluesky Digital Assets / Eurotech), so `BTC/USD` must never be
  mapped to `BTC`. Crypto holdings always show "no fresh items" in
  the digest, which now carries an explicit no-crypto-coverage note
  whenever a crypto symbol is in the slice.

## News processing (issue #91)

`news_catalyst.py` scores freshness and `fmp_grades.py` wires the
second analyst-action source; `news_ingest.py` renders both into the
digest (ranked "Freshest catalysts" section first, per-symbol sections
in the same order, analyst items tagged **[analyst]**).

- Stale-catalyst veto: default threshold 6h (news_catalyst.
  STALE_CATALYST_HOURS), top of the Dec 4 report's 4-6h band.
  Calibration: the META ruling was ~3.5h old at the Dec 9 07:04 PT
  run (published 11:32:03Z, read 15:04 UTC) and counts as fresh; the
  SNAP catalyst was ~26h old at the Dec 2 buy (Dec 4 report §0) and
  counts as stale. Any threshold in (3.5h, 26h) separates them.
  Date-only items (8-Ks, FMP grades) use the calendar rule instead:
  same-day is fresh (intraday age unknowable), any earlier date is
  stale — a Dec 1 grade read Dec 2 is stale, which is exactly the
  SNAP case. `news_catalyst.py SYMBOL` prints the journal line
  (always carrying news_age_hours) and exits 0 fresh / 1 stale-or-
  none; STRATEGY.md makes the veto a procedure rule.
- Walk-forward check (threshold is NOT a fitted edge): joining the
  2024-2026 news-gate log to the news-sim trades (44 exits; gate row
  = latest screen day before entry) gives avg realized P&L per exit
  of -$7.10 (freshest 0-6h, n=23), -$2.85 (6-12h, n=15), +$31.29
  (12-24h, n=1), -$3.75 (24-48h, n=5). The freshest bucket did
  worst — the veto is a process control (a day-old headline is
  already in the price), not evidence 6h is optimal. Re-test after
  n>=5 vetoed trades accumulate (Dec 4 report §3c).
- Analyst-action source: FMP Stock Grades (free Basic, $0, 250
  calls/day), wired in `fmp_grades.py` and the ingest (one call per
  equity symbol, date-filtered in code, degrades gracefully without
  a key or on fetch failure). Live verification status, Dec 9-10,
  2026: NOT verified against the live endpoint — the FMP demo key
  returns 401 (retired) and a real key needs a free FMP account (no
  card). To enable: create a free key and add `FMP API Key: <key>`
  to ~/TOOLS.md. Two alternatives were checked live and ruled out:
  Tiingo News returns 403 on the free Starter plan; the Alpaca feed
  itself returns 0 SNAP articles over Nov 29-Dec 3. Open question:
  free Basic covers only ~87 symbols (the largest names) and
  Historical Stock Grades is capped at 10 responses/call — whether
  the Wells Fargo note is captured can only be answered with a live
  key, and SNAP may be outside the 87. Until then the gap is
  documented, not closed.
- Live nuance (Dec 10, 2026): the Alpaca feed DOES carry some
  analyst actions after all — "Guggenheim Maintains Hold Rating on
  Snap Inc." (Dec 9, fiscal.ai) is in the feed. The first version
  of the classifier missed it (no 'maintain' pattern, no Guggenheim
  in the firm list); the live check caught that and the classifier
  was fixed (red/green: the new test fails on the old classifier).
  The digest now tags it **[analyst]**. Lesson recorded: the feed's
  analyst coverage is partial, not zero — FMP remains the second
  source, and the classifier's firm/pattern lists grow from live
  misses, not from guessing.
- Live verification (Dec 10, 2026, temp store/digest, no live-state
  writes): ingest for META/SNAP/BIIB fetched 14 fresh items + 1
  8-K in 1 news API call; the ranked section ordered SNAP (12.1h)
  first, all three STALE at 07:10 UTC (nothing fresh in 6h);
  `news_catalyst.py` CLI exits 1 with the VETO line for SNAP/META
  and prints the ranked table with --rank; the no-key FMP path
  logs a plain note and the digest states analyst coverage is off.
