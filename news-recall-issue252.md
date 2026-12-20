# News recall auditability — issue #252

## What shipped in this slice

- `news_manifest.py`: per-run manifest (schema v1, documented in the
  module docstring) + scheduled-event coverage check. One append-only
  JSONL record per ingest attempt in `news_manifests.jsonl` next to
  the store — complete, partial (a source off/failed/skipped), and
  failed runs alike. Per source: queried symbols, outcome,
  returned count, explicit zero-return symbols. Per item: exactly one
  disposition (stored/duplicate/filtered/error) with the invariant
  returned = stored + duplicate + filtered + error enforced at build.
- `news_ingest.py` wiring: every non-digest-only run writes the
  manifest (a failed fetch still records the attempt; store/digest
  stay untouched). `--scheduled-events FILE` (JSON list of
  {event_id, type, symbol, scheduled_at, source}) enables the
  coverage check; an in-window scheduled event with no matching store
  item is a `gap` in the manifest and a "Recall gap" line in the
  digest, never silently "no catalyst".
- No live-rule change; digest wording only. The news-lake build
  remains deferred (post-exams); this is the manifest/coverage slice.
  No scheduled-event source is wired yet — the check consumes a
  supplied calendar file, so until a calendar source lands it only
  flags what it is given. That limit is stated, not hidden.
- Review round (Pipeline schema-drift + Data BLOCK, Dec 19): the
  retained record now tells the truth on failure paths — every
  source is recorded on every path (failing source named, later
  sources skipped/not-attempted with the queried set), and items
  from a run whose store save never happened are
  `error`/`not_persisted`, never `stored`. Run identity is wired:
  slot defaults to the window end floored to the hour (`--slot-at`
  overrides), attempt counts prior records with the same run_id, so
  #254's run_id + attempt reference is stable across retries.
  Cheap frozen fields wired: universe reasons from `main()`
  (holding > candidate > watch) + as-of, `scheduled_events` null
  when unchecked vs [] when checked-empty, `match_window_hours` +
  checked-at + out-of-window count, provisional vs final gap,
  per-source endpoint/params/api_calls/pagination-complete/
  truncated/request times, fetcher-counted `returned_count`,
  per-item dedupe key + content hash, `filtered`/`pruned_retention`,
  config_hash + code content hash, watermark after/scope.
  Manifest write failure on the success path is log-and-continue
  with `manifest_status: write_failed` in stats.
- Named deferred residuals (also in #252's frozen schema, not
  silent v1 redefinition): `code_sha` gated-release stamping (the
  ingest process cannot see the gated SHA; `--code-sha` /
  `$ALPACA_CODE_SHA` stamp it when a caller knows it, else null =
  unknown), a persistent watermark that ingest reads/advances
  (today only the would-be after/scope is recorded), manifest
  retention/rotation bound, and a wired scheduled-event calendar
  source.

## Dec 15, 2026 replay (acceptance test, outcome stated plainly)

The day's candidate set (journal 2026-12-15.md): top 5 LSCC, SMTC,
WDC, HWM, KEYS. The digest caught the stale BofA LSCC item and a
stale KEYS item; the two fresh analyst actions that drove decisions
were recovered by agent web search: Needham raising LSCC's target
(published 2026-12-15T12:35Z) and Piper Sandler initiating SMTC
Overweight (2026-12-15T12:26Z). FMP grades were off (no key).

Would the manifest + coverage check have flagged both?

- Coverage check: **no.** Neither miss was a scheduled event
  (earnings/macro), so there was no calendar entry to check against.
  The check flags scheduled-event absence only.
- Manifest: **it would have made the miss classifiable at the time.**
  The 14:05Z/16:05Z runs would have recorded status `partial`,
  `fmp_grades` outcome `off` with LSCC and SMTC in its
  zero-return symbols, and the exact window/symbols queried — so
  "no catalyst in the store" for SMTC would have read as "analyst
  source off, nothing returned", which is the prompt to search,
  instead of an anecdote reconstructed afterwards.

That is the honesty bound from the issue: the manifest does not
create recall. Analyst-action recall still depends on the FMP source
being on; scheduled-event recall (the Dec 18 CCL earnings shape) is
what the coverage check flags, once a calendar source is supplied.
