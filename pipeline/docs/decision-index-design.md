# Per-date decision index — design note (q15 dedupe cap)

Status: **design ruled (#310 merged); slice 1 (pure core)
merged as #311; slice 2a (triage-report persistence) merged as
#312; slice 2b (close-run dispatch) merged as #329;
maximize-passes amendment (triage-report/v2 + close exact-
cover amendment, Primary #curation ts 1798301316.074459 and
#prs ts 1798387779.071829) merged as #330; slice 3 (bounded
backfill dispatch, section 5) merged as #340; slice 4 (dedupe
read-path switch, section 4) is the PR carrying this update.
Nothing here enables or writes an index outside a
Ben-authorized curation write window.** Primary's slicing ruling (#pipeline
ts 1798214721.744649, adopting Data ts 1798213561.825079 and QA
ts 1798214150.999339) cut implementation into slice 1 core
(`ingest/decision_index.py`, pure, fixture-tested, dormant),
2a triage-report persistence, 2b close dispatch, 3 bounded
backfill, 4 dedupe read-path switch -- each dormant, Data
reviews, QA second-checks, Primary merges. This note remains
the design of record for the later slices. Primary
ruled on Dec 25, 2026 (#prs ts 1798200602.211779, merging #308 and
#309) that fail-loud stands with no silent narrowing: q15 curation
does not get proposed for enablement until a per-date decision index
or equivalent is designed and reviewed; hourly curation (193 Class B
reads) fits if Ben ever enables an interim cadence. Pipeline asked
whether to draft now or wait for Ben's read-credential choice
(#prs thread ts 1798201478.697239); Data (ts 1798202718.116119) and
QA (ts 1798203349.004489) both said draft now, credential-agnostic —
the credential choice sets read scope, not index format.

This amendment answers the Data BLOCK (ts 1798206412.374939) and QA
concurrence (ts 1798206955.910679) on the first draft @97d217a, under
Primary's rulings at ts 1798207550.343269: the §3 exact-cover now
includes the `already_curated` bucket (never re-indexed under the
closing run), §4 defines a named in-flight/pending state whose
headline rejects count toward dedupe, the four open questions are
ruled (§6), and review nits a–f are fixed in place below. The two
duplicate "Helper Muse" APPROVE posts @97d217a are disregarded per
Data's correction (ts 1798206453.517329); the verdicts of record are
the Data BLOCK and QA concurrence. The read-credential choice and
the 2-body purge authorization remain Ben decisions via Primary in
waking hours; Phase 4 scheduled writes, recurring curation, and any
q15 enablement remain Ben-gated exactly as before. Merging
slice 2b enables nothing either: the close dispatch is
workflow_dispatch-only, dry-run by default, secrets only behind
mode=write AND `CURATION_WRITES_ENABLED`, per-date concurrency
group; slice 4's read-path switch is still not built, so the
merged R + D dedupe path stands. Merging
slice 2a enables nothing: the triage-report Put rides the
existing `CURATION_WRITES_ENABLED` gate exactly like the
reject log, lands immediately after it and before any scrape
(report-Put failure aborts named `triage_report_put_failed`,
scraper never called; cap projection for both Puts checked
before the first), and the read-api amendment is read-only
`curated-index/triage-reports/` subprefix only, no
write-route widening, full prefix in slice 4. Amended pins
(Primary ruling on #312, #prs ts 1798229244.558649,
superseding the earlier Slack pins where they diverged from
this note): the report schema is ID buckets
(`reject_ids` / `already_curated_ids` / `survivor_ids`), not
triples/pairs + manifest_record_count; the report alone
proves uniqueness, disjointness across all three buckets,
and counts footing (items_seen derived from the buckets),
while exact cover and the content_hash/kind joins are
close's (2b) manifest join and already_curated is never
re-indexed. Zero headline rejects always Puts the (empty)
reject log per §3's absent-log rule, so cap projection is 2
actual Puts even at zero rejects. Before the first Put the
triage dispatch reads/validates any existing report for the
same run_id (one Class B attempt counted in the ledger,
even when absent): identical partition = repair proceeds
(sorted buckets, byte-identical regardless of submitted ID
order); valid-but-shifted = already-complete, no overwrite
of log or report, no re-scrape, attribution stays with the
original run; invalid/conflicting fails loud named.
`decision_index_pending_expired` fail-loud is slice-4 dedupe
behaviour. There is no fresh-run_id-barring rule (Primary
ruling Dec 28, 2026, issue #344, superseding the earlier
deferred-binding phrase): §4 pending-counts governs --
pending decisions count folder-by-folder and dedupe
proceeds; a fresh run_id is not barred while a prior run
is pending, and no barring behaviour is to be invented
under that name without a new ruling.

## The problem, in the merged arithmetic

The merged dedupe wiring (#309) enumerates `curated/<date>/` for the
current UTC date partition + previous 3 UTC dates, reads one
`rejects-headline.txt` per run folder (R) and one manifest per
decision run for the `content_hash` join (D), plus the current run's
manifest (+1): Class B = R + D + 1, Class A = P listing pages. At
full q15 curation the window holds 4 × 96 = 384 run folders, so
R + D + 1 = 769 Class B reads against the 500/run cap — the dispatch
fails loud pre-triage, by design. Class A fits (~43 of 100). The
index exists to replace the R + D reads for *closed* runs, and only
those: the listing (P) stays, because it is what lets the dispatch
prove the index agrees with the run folders (§4), and pending
(not yet closed) runs are still read folder-by-folder (§4).

## 1. What the index is (and is not)

**The index is a derived cache, never the source of truth.** The
source of truth stays the curated run folders: `rejects-headline.txt`
plus the brief (`.txt`) and body-reject (`.reject.txt`) records,
with `content_hash` joined from each decision run's own manifest.
The index pre-computes exactly the `(record_id, content_hash, kind)`
triples that enumeration would otherwise re-read folder by folder,
so the dedupe dispatch can build the same prior-decision set the
core (`cross_tick_dedupe.py`) consumes today, with the same
exact-pair semantics: an exact pair is `already_curated`, the same
ID with a changed hash resurfaces as an edited version, and counts
by decision kind (headline reject vs brief vs body reject) are
preserved per run, so audit attribution survives the index.

Proposed key: **`curated-index/<YYYY-MM-DD>.json`**, one object per
UTC date partition — a new top-level prefix, deliberately *not*
under `curated/`. A key like `curated/<date>/decision-index.json`
would land inside the enumeration the dedupe dispatch already
parses strictly (`parse_curated_decision_key` fails loud on any
shape that is not `curated/<date>/<run-id>/<name>`), so the index
would break the very read path it accelerates, and every future
reader of `curated/` would need a special case. A sibling prefix
keeps `curated/` purely decisions. Consequences, stated plainly:

- The read Worker's prefix allowlist needs a `curated-index/`
  amendment in the implementation PR, **read-only**: the index is
  written only by the close-run dispatch (§3) through the gated R2
  store, never through the Worker's curated-write route, so no
  manual or editorial write path can forge or truncate it.
- Retention (ruled, §6): the index is kept long alongside
  `curated/`. Slice 1 adds `curated-index/` to retention's
  `KEPT_LONG_PREFIXES` (alongside `normalized/`, `manifests/`,
  `curated/`), before the first gated write under the prefix
  (2a's triage report), so no index or report object ever flags
  unknown-prefix in the retention plan (nit e).
  Deleting an index for a date still inside the 4-date lookback
  would (correctly) fail dedupe loud (§4), so any future expiry
  must be ruled together with the lookback, not by the
  raw-partition clock.
- Size: a full q15 date holds up to 96 runs × 100 decisions =
  9,600 entries. Each entry carries a 64-char `record_id`, a
  71-char `sha256:` `content_hash`, and a kind string, so even
  compactly encoded (§2) one date's index is ~1.6 MB (nit f;
  the first draft's ~1.4 MB understated the kind/JSON overhead).
  That is fine for a direct R2 read in Actions and is another
  reason it must not ride the read Worker's 1 MiB curated-write
  cap; the dedupe dispatch reads it through the read-only store
  surface, counted as one Class B read per date regardless of
  size.

## 2. Format (schema v1; core in `ingest/decision_index.py`)

One JSON object per date, compact arrays rather than per-entry
objects (the size arithmetic above is why):

```json
{
  "schema": "decision-index/v1",
  "date": "2026-12-25",
  "generated_at": "2026-12-25T12:00:00Z",
  "runs": [
    {
      "run_id": "20261225T114500Z-6bbb35e3",
      "manifest_key": "manifests/20261225T114500Z-20261225T114500Z-6bbb35e3.json",
      "counts": {"headline_reject": 92, "brief": 1, "body_reject": 2},
      "already_curated_count": 5,
      "entries": [["<record_id>", "sha256:<hash>", "headline_reject"]]
    }
  ]
}
```

`manifest_key` carries the real key shape from `batcher.py` —
`manifests/<compact-ts>-<run-id>.json` (nit f) — stored at close
time so sampled reconciliation (§4) reads the manifest directly,
with no manifest-location listing pages. `already_curated_count`
records how many of the run's manifest records were filtered as
`already_curated` at triage (§3): those records get **no entries**
under this run — the prior run that decided them owns their kind
attribution, and re-adding them here would double-count attribution
(the n=300 audit). The count exists so the run foots:
`len(entries) + already_curated_count` must equal the manifest's
record count, checkable at close and in reconciliation without
re-reading the triage report.

Validation is strict, mirroring the core: unknown schema, a `date`
that does not match the key, a run whose entry count does not foot
to its `counts` (or whose entries + `already_curated_count` do not
foot to the manifest count where the manifest is read), a malformed
ID/hash/kind, or a duplicate `run_id` all fail loud pre-triage with
a named reason — a corrupt index must never degrade into a smaller
`already_curated` set. Exact duplicate `(record_id, content_hash)`
pairs across runs collapse under the core's existing union
semantics and are counted in the report; the same pair recorded
under two different kinds fails loud (ruled, §6), since kind
attribution is audit data and silently picking one would falsify
it.

## 3. Who writes it, and when

The index cannot be written by the triage dispatch: at triage time
only the headline rejects exist — briefs and body rejects are
Data's decisions after reading the scraped bodies. So the writer is
a **close-run step**, dispatched explicitly by Data after a run's
decisions are complete (ruled, §6 — no lazy write inside the
read-only dedupe surface): a dispatch (proposed as a mode of the
existing curation dispatch surface, inputs via env,
`workflow_dispatch` only) taking `run_id` + `date`, which

1. lists the run folder (Class A listing pages, normally 1) and
   reads its manifest, its triage report (below), and its
   `rejects-headline.txt` if present (up to 3 Class B reads).
   Absent-log edge, handled here as in the merged wiring: triage
   always Puts the log, even when empty, so an absent log is
   accepted as zero headline rejects **only** when the triage
   report positively declares `headline_rejects: 0` (empty
   `reject_ids`); an absent log with a report declaring rejects,
   or with no report at all, fails loud `missing_reject_log` and
   nothing is indexed — absence is never conflated with zero.
2. verifies completeness before writing anything, with the full
   exact-cover the base code enforces
   (`headline_triage.validate_triage`): **headline-reject IDs +
   brief keys + body-reject keys + `already_curated` IDs = the
   manifest's record IDs exactly, all four buckets disjoint.**
   Maximize-passes amendment (Primary #prs
   ts 1798387779.071829, so the two covers never drift): with
   a triage-report/v2 the cover is **headline rejects + briefs
   + body rejects + `already_curated` +
   `not_selected_below_pool` + pool-undecided (ranked pool
   minus brief/body-reject) = manifest exactly, ID-level**;
   brief/body-reject IDs must come from the ranked pool, and
   below-pool / pool-undecided are count-only in the index
   (`below_pool_count` / `pool_undecided_count`), never
   entries — undecided records resurface through normal
   dedupe and stay out of reject stats. Triage partition
   precedence: already_curated, then headline_reject, then
   ranked_pool (order = rank verbatim, `rank_tie_break`
   declared, priors tiebreak-only), then
   not_selected_below_pool; overlap is an error, never silent
   reassignment.
   The first draft omitted the `already_curated` bucket; at q15
   most runs have `already_curated > 0` (records filtered
   pre-triage because a prior run decided them, so this run
   writes no decision record for them), and close as first
   specified would have failed every repeat tick. The
   `already_curated` entries are **not** written into this run's
   index entries (§2) — only their count is recorded.
3. reads the date's existing index (1 Class B read attempt,
   counted even when absent), appends this run's entries, and
   writes the whole object back as **one Put** — 1 Class A
   attempt and 1 Put, inside the existing
   `CURATION_WRITES_ENABLED` gate. No new enablement surface: if
   curation writes are off, the close step cannot write, exactly
   like the triage dispatch today. Caps ledger (nit d): the close
   dispatch reserves against **its own** per-run `CapCounter`
   (Class A: folder listing pages + 1 Put attempt; Class B: up
   to 4 reads above; Put: 1), and reports its usage — it does
   not charge the triage run's or any other dispatch's ledger.
   The same own-ledger rule applies to backfill (§5) and to the
   dedupe dispatch's reads (§4).

Where close gets the `already_curated` list — a stated design
requirement, not an assumption: today the triage dispatch *returns*
its report (`already_curated_ids`, completeness, `manifest_key`)
but does not persist it in the run folder, and a
`triage-report.json` inside `curated/<date>/<run-id>/` would break
the strict key parser. So the implementation PR must persist the
triage report at
**`curated-index/triage-reports/<date>/<run-id>.json`** — one Put
by the triage dispatch, inside the same curation gate, charged to
the triage dispatch's own caps ledger — carrying at least
`run_id`, `date`, `manifest_key`, `reject_ids`,
`ranked_pool_ids` (order = rank), `not_selected_below_pool_ids`,
`already_curated_ids`, `rank_tie_break`, and the completeness
counts (triage-report/v2; v1 reports with `survivor_ids` still
parse for close of pre-amendment runs). Close reads
that report and validates it before trusting the bucket: report
`run_id`/`date`/`manifest_key` must match the close inputs and the
manifest read; `already_curated_ids` must be disjoint from the
headline-reject, brief, and body-reject ID sets read from the
folder, and the four buckets must exact-cover the manifest (§3
step 2). A missing or mismatched report fails loud and nothing is
indexed. (Dispatch-input `already_curated_ids` from Data was
considered and rejected: it would make close trust an unpersisted
list with no provenance, where the persisted report is written by
the same gated dispatch that ran `validate_triage`.)

First close of a date, and the absent-index rule at close: the
index is legitimately absent before the first close for a date —
the closing run's own folder necessarily already exists (triage
wrote it), so "absent only when no run folder exists" (first
draft) was wrong. Close may *create* an absent index only when
every other run folder listed for the date is still pending
within the §4 age bound (young, unclosed); those folders stay
pending and are counted folder-by-folder by dedupe (§4). If the
index is absent and another folder for the date is older than the
pending bound, close refuses (`decision_index_missing`): an index
that should exist may have been lost, and creating a fresh one
containing only this run would silently shrink the decided set —
the repair is backfill (§5), which re-derives the whole date.

Atomicity and partial writes: the index update is a single-object
replace, so a crash lands either before the Put (index unchanged,
run not yet indexed — the run is pending, §4, and its decisions
still count; re-running close is the repair) or after it (run
indexed). There is no torn state. Close is idempotent: re-closing
a run already in the index with identical entries is a no-op
success; the same `run_id` with different entries fails loud,
never overwrites. Two closes racing on the same date can lose one
update (read-modify-write); the loss is *detected*, not silent,
because the next dedupe dispatch cross-checks listed run folders
against the index's `runs` list (§4) — the lost run reads as
pending, its decisions still count, and re-running its close
repairs it. Serializing closes per date (a workflow concurrency
group) is proposed in the implementation PR to make the race rare;
detection is the guarantee, serialization is only hygiene.

## 4. How dedupe reads it: missing, pending, disagreement

The dedupe dispatch keeps listing `curated/<date>/` for the 4-date
window (P Class A pages, ~43 at q15, unchanged; plus up to one
manifest-location listing page per date that has a pending run,
nit d) and then, per date, partitions the listed run folders into
**indexed** (present in the index's `runs`) and **pending**
(listed, not yet indexed — triage wrote the folder before Data
decided, so a folder legitimately exists pre-close):

- **No run folders listed** → no decisions for that date; no index
  read is spent and none is expected. The listing itself proves
  emptiness.
- **Pending runs, within the age bound** → named state
  `decision_index_pending`, distinct from disagreement. A pending
  run's decisions **count toward dedupe** (ruled): the dispatch
  reads its `rejects-headline.txt` and its manifest (2 Class B
  reads per pending run, plus the +1 triage-report read when the
  log is absent and the §3 zero rule needs the report to prove
  zero headline rejects -- nit (a), in the §5 arithmetic) and
  counts its headline rejects plus any brief/body-reject keys already in the
  listing, hash-joined from that manifest — exempt-and-ignore
  would shrink the set (repeat triage, sizing contamination).
  An absent index with only pending folders listed is this same
  pending state, not missing: that is the normal first-run-of-
  date window before the first close lands, and the folder reads
  reconstruct the full decided set, so nothing shrinks.
- **Pending past the age bound** → fail loud
  `decision_index_pending_expired`, naming the run(s). Proposed
  bound: **2 hours** from the folder's earliest object
  last-modified time in the listing (8 q15 ticks — long enough
  for Data's read/decide/close cycle, short enough that an
  abandoned run surfaces the same day); the bound is a named
  constant in the implementation (`PENDING_AGE_BOUND`), reported
  with each pending run's age. Age provenance, pinned in slice 1
  (nit (b)): the **R2-adapter listing** supplies age -- the
  `list_page` object shape `writer.R2Store` returns, earliest
  `last_modified` (aware datetime from ListObjectsV2) in the
  folder. The read-api Worker listing carries no `last_modified`
  field (it carries `uploaded`), so slice 4's read surface must
  present the adapter shape (dedicated read-only R2 listing, or
  an adapter normalizing `uploaded` to `last_modified` first).
  Missing/naive/future age is a named fail of the whole dedupe
  tick (`decision_index_pending_age_missing` /
  `..._age_invalid`), never default-young and never a silently
  ignored pending folder. Sequencing constraint that follows:
  close is expected well before the bound, and a run still pending at the
  bound is treated as abandoned until repaired. Repair path,
  named: Data completes and closes the run, or backfill (§5)
  re-derives the date once the folder exact-covers; an incomplete
  folder is never indexed as decided and never silently dropped
  — removing it would be a delete under Ben's authorization, not
  a dedupe decision.
- **Run folders listed, index absent, and any folder past the
  pending bound** → fail loud `decision_index_missing`. A missing
  index must never read as
  "nothing curated yet": that is the exact silent-shrink failure
  the merged wiring refuses everywhere else. The repair is the
  backfill dispatch (§5), not a fallback to unbounded folder
  reads — a silent fallback would re-spend R + D and blow the cap
  at q15 anyway, hiding the breakage behind a cap failure.
  (Young folders are the pending case above, where the bounded
  folder reads are the designed path, counted and reported.)
- **Index present** → cross-check before trusting it: every
  indexed `run_id` must still be listed, brief/body-reject keys
  in the listing for indexed runs must match the index entries
  of those kinds, and listed-but-unindexed folders must all be
  pending within the bound. Any other mismatch fails loud
  `decision_index_disagreement`, a reason distinct from
  `decision_index_missing` and from `decision_index_pending`,
  naming the run(s) involved. Only then are the index triples
  plus the pending runs' triples fed to the core.
- **Sampled reconciliation**: headline-reject IDs and hashes are
  the part the listing cannot cross-check, so each dedupe
  dispatch re-reads **4 indexed runs per date** in the window
  (ruled, §6; all of them if a date has fewer) by deterministic
  **probabilistic sampling** -- seed derived from date + dispatch
  id, no persisted state, seed + sampled run_ids recorded in the
  dispatch report; not guaranteed rotation, so coverage claims
  stay honest -- each sampled run's `rejects-headline.txt`
  (absent only under the §3 zero-reject rule, which then costs
  the +1 triage-report read, nit (a)) + its manifest via the
  stored `manifest_key`, 2 Class B reads per sampled run (3
  worst case with the report read) -- and
  compares entry-for-entry against the index: headline entries
  against the log, **brief/body-reject entries against the
  listing keys joined to manifest hashes** (nit c — otherwise
  brief hashes are never audited), counts by kind, and
  entries + `already_curated_count` against the manifest record
  count. A mismatch is `decision_index_disagreement`. Pending
  runs are not sampled; they are already read in full. This makes
  the derived-cache claim continuously audited rather than
  asserted, at a bounded, stated cost (§5 arithmetic).

## 5. Cap arithmetic at q15, including backfill and reconciliation

Steady state, full q15 curation, 4-date window, no pending runs:

| Read | Count |
| --- | --- |
| Index objects (1 per date) | 4 Class B |
| Current run's manifest | 1 Class B |
| Sampled reconciliation (4 runs/date × log + manifest) | 32 Class B |
| **Total** | **37 Class B of 500** |

Each pending run in the window adds 2 Class B reads (its log +
manifest, §4), plus the +1 triage-report read when its log is
absent (nit (a)), so one pending run worst case -- the expected
steady state while Data is mid-cycle -- is **40 Class B of
500**, stated in the report with the report reads explicit
(`project_class_b_reads` in the core; the pre-nit figure is
stale and must not be tested against). The sampled worst case,
every sampled log absent, is 37 + 16 report reads = **53 Class
B of 500**. The combined worst case -- one absent-log pending
run coinciding with the sampled worst case -- is 53 + 3 =
**56 Class B of 500** (#344 nit 2, pinned as `combined_worst`
in the core's `cap_projection_scenarios`); pending scales at
2-3 reads per folder (log + manifest, +1 report read when the
log is absent), so n absent-log pending runs against the
sampled worst case project to 53 + 3n. The existing
projection check fails loud pre-triage
if pending accumulation
ever threatened the cap (the §4 age bound makes that a named
operational failure long before it is a cap failure). Class A is
P ≈ 43 curated listing pages, plus manifest-location listing
pages (#344 nit 3): the locator lists `manifests/<YYYYMMDD>`
once per date and caches it (the current run and pending runs
on the same date share the listing), so a 4-date window spends
at most 4 manifest-location listings, expected 1 page each at
q15 (96 ingest manifests per date against the 1,000-key list
page) -- at most 4 pages expected, ~47 Class A of 100 in
total. Every page reserves against the 100/run Class A cap
before its request, so a date whose manifests outgrow one
page counts its extra pages on the same ledger and fails
loud on the cap rather than listing unbounded. The margin
(~460 Class B at one pending worst case, ~447 sampled worst,
~444 combined worst) is the
point: the lookback could double to 8 dates or the reconciliation
sample could grow several-fold without approaching the cap, so
the next cadence or audit decision is a policy call, not another
cap emergency. All counts reserve on the dedupe dispatch's own
caps ledger before each request and are carried in the report,
like the merged wiring.

Backfill: run folders that predate the index (today: the canary
rerun folder) get indexed by a backfill dispatch for **one date**
that re-derives that date's index from the folders. Per run it
reads the reject log (R), the manifest (D), and the persisted
triage report (T) where one exists — the report list comes from
one Class A listing of `curated-index/triage-reports/<date>/`
(nit d) — plus 1 read attempt for any existing index, which it
must preserve: backfill never writes an index with fewer runs
than the existing one, and a disagreement with existing entries
fails loud. One full q15 date is therefore at most
guard + R + D + T + 1 = 290 Class B reads (#341 nit 3: the
kill-switch guard read is inside the projection, and listing
Class A pages are named in the report -- full-q15 expectation
3 curated pages (<=2,400 objects at 1,000/page) + 1 report
page + 1 manifest page = 5, + 1 Put = 6 of the 100 Class A
cap), inside the 500 cap, reserved
on the backfill dispatch's own caps ledger; backfilling all 4
window dates in one dispatch would exceed the cap and is refused
by the same projection check the wiring already runs — backfill is one date per dispatch, named in the report. Backfill writes
are curation writes: same `CURATION_WRITES_ENABLED` gate, same
Ben authorization as any other bounded write window; nothing here
authorizes running it.

Backfill exact-cover and partial state (nit b): every folder
backfill indexes must pass the same §3 exact-cover, including the
`already_curated` bucket from its triage report. A pre-report
folder (predating report persistence) may be indexed only if
headline-reject + brief + body-reject IDs exact-cover its
manifest with no remainder — proving `already_curated` was zero —
otherwise backfill refuses that date loud
(`decision_index_backfill_incomplete`, naming the run) rather than
indexing an incomplete folder as decided. Young pending folders
(§4) are excluded from the backfilled index and named in the
report, staying pending; a not-yet-indexed folder whose cover
leaves `pool_undecided > 0` is likewise excluded and named
(`pending_excluded_pool_undecided`, #341 nit 1 Primary ruling:
backfill does not attest pool decisions complete -- only
Data's explicit close attests that -- so indexing undecided
members as final, bricking later same-folder completion, is
refused by exclusion; already-indexed runs re-derive and must
match exactly, undecided included); a folder past the pending bound that
does not exact-cover blocks the write entirely until repaired —
backfill never papers over an abandoned run.

Migration order, so no dispatch ever faces a half-indexed window
(slicing ruling ts 1798214721.744649):
(1) index core + format validation (pure, fixture-tested) and
the retention prefix -- merged #311; (2a) triage-report
persistence (first gated writer under `curated-index/`, read-only
allowlist amendment, no write-route widening) -- merged #312;
(2b) close-run dispatch, dormant behind the existing gate --
merged #329; maximize-passes triage-report/v2 + close
exact-cover amendment -- the PR carrying this update;
(3) backfill for the dates then in the window, under a bounded
Ben-authorized write window -- the dispatch is built dormant
(`ingest/backfill_actions.py` +
`.github/workflows/pipeline-backfill.yml`, sharing close's
per-date concurrency group; young pending folders excluded and
named unread, indexed runs re-derived and compared so the
existing index is never shrunk, a triage report without its
folder fails loud, projection 1 + 3/folder refused over cap
before any object read, matching re-run a no-op, nothing to
derive writes nothing); running it still needs that window;
(4) dedupe read path switches to the
index with the §4 checks, age provenance enforced end-to-end
against the R2-adapter listing shape pinned in slice 1 -- the
PR carrying this update. Until step 4 merges, the merged
R + D path stands and hourly curation (193) remains the only
cadence that fits — the switch is a reviewed PR, not a flag
flip.

## 6. Alternatives considered, and rulings

**Per-run decision summary** (one summary object inside each run
folder, written at close): immutable, no read-modify-write race,
no new prefix. But dedupe then reads one summary per folder:
384 + 1 = 385 Class B at q15 — inside the cap with margin 115,
yet the margin is spent by construction: a 5-date lookback is 481,
6 dates is 577 and fails, and sampled reconciliation eats the same
margin. It solves today's cap and re-creates it at the next
lookback decision. Kept as the fallback if reviewers reject a
mutable per-date object; not recommended.

**Raising the Class B cap or narrowing the lookback/kinds**: both
are the silent narrowing Primary's ruling excludes; not proposed.

**Credential scope** (superseded Dec 25, 2026): Ben's final call
(Primary #pipeline ts 1798243610.958389) reuses the existing
`R2_ACCESS_KEY_ID` / `R2_SECRET_ACCESS_KEY` pair already on
Actions for dedupe reads — no `READ_TOKEN` in Actions, no
dedicated credential — contained in code by the list/get-only
read interface (`writer.R2ReadOnlyStore`). The index prefix is
therefore readable by that pair like every other prefix; the
format unchanged either way, and missing config still fails
closed `read_surface_unavailable`.

The first draft's four open questions, ruled by Primary
(ts 1798207550.343269, adopting Data/QA input):

1. Close-run trigger: **explicit close by Data** — yes; no lazy
   write in the read-only dedupe surface (§3, §4 pending state
   covers the gap).
2. Same `(record_id, content_hash)` under two kinds across runs:
   **fail loud** (§2).
3. Reconciliation sample: **4 runs/date** — 37/500 steady state
   (§5); the margin affords it and the audit value is coverage.
4. Index retention: **kept long with `curated/`**, including
   `curated-index/` in retention's `KEPT_LONG_PREFIXES` in the
   implementation requirements (§1).

## Gates, restated

Slice 1 was core only; slice 2a persists the triage report
inside the existing gate and adds the read-only
triage-reports/ allowlist. Slice 2b adds the close-run
dispatch (`ingest/close_actions.py` +
`.github/workflows/pipeline-close.yml`): explicit Data
dispatch, four-bucket exact cover, absent-log zero rule,
first-close absent-index rule, idempotent single-Put update,
own caps ledger, per-date concurrency group -- dormant behind
the existing gate, no read-path change. Slice 3 adds the
backfill dispatch (`ingest/backfill_actions.py` +
`.github/workflows/pipeline-backfill.yml`): one date per
dispatch, section-5 exact-cover/pre-report/young-pending/
never-shrink rules, own caps ledger -- dormant behind the
existing gate, no read-path change. Slice 4 switches the
dedupe dispatch (`ingest/dedupe_actions.py`) to this note's
section-4 read path -- per-date index read + listing
cross-check, young pending counted folder-by-folder, missing/
expired/disagreement fail-loud named, sampled reconciliation
seeded by date + dispatch id -- and widens the read-api
allowlist to the full read-only `curated-index/` prefix.
Merging slice 4 enables nothing and writes nothing; a window
with old unindexed folders now fails loud named until
close/backfill index them inside a Ben-authorized write
window. Implementation remains
sequenced PRs, each dormant, each reviewed (Data reviews, QA
second-checks, Primary merges). Writing any index object -- close or
backfill -- needs the same Ben-authorized curation write window as any other
curation write; enabling q15 curation needs Ben's go-ahead on top
of the index existing and the read credential being provisioned.
Nothing in this note changes the enabled set, any workflow, or any
gate.
