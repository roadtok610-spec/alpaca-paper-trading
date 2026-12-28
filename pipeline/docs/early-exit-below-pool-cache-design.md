# Early exit + below-pool cache — design note

Status: **design only. Nothing in this note schedules,
curates, writes, or enables anything.** Provenance: Data's
token-scalability read (#pipeline ts 1798393582.446819) put a
full curation run at +30,015 to +36,462 context-estimate, so
naive q60 around the clock is roughly 0.72-0.88M/day;
Pipeline's reply (ts 1798396007.042969) named the two fixes
that bend that curve — a no-new-survivors early exit and
below-pool caching — and flagged that neither is free:
below-pool items are count-only at close by design, so
caching them is an index/schema decision, and the early-exit
gate needs a cheap pre-triage signal computed before the
process-doc/pool work starts. Primary sequenced this note
third, after the feed-body PR and the dormant cadence runner
(ts 1798398340.272559); both have merged (#331/#332, #335),
as have the deletion and off-hours design notes (#336,
#337). Ben's Dec 27, 2026 ruling (relayed by Primary, ts
1798400743.559619) set the curation goal at q60 — four q15
ingest runs accumulate per curation run — with early exit
still worth building for no-new-survivor hours; q30/q15
curation is not the target. Enablement is Ben-gated with
Phase 4, and merging this note changes no code, workflow,
variable, or schedule. The MarketWatch q60 shadow (#338) is
a separate source-expansion slice blocked on Ben's Dow
Jones section 9.4 ruling; nothing here depends on it.

## 1. The two costs this note attacks

- **Quiet-hour full runs.** At q60 the accumulated fresh set
  can be empty, entirely `already_curated`, or headline-
  triaged to zero survivors — yet today the run still pays
  the process-doc read, pool construction, and reporting
  shape of a full cycle. The measured baseline above is a
  per-run context estimate, not a billed meter, so the
  saving is stated as runs avoided, never as dollars.
- **Below-pool re-triage.** `not_selected_below_pool` items
  passed headline triage, ranked below the pool-24 cutoff,
  and are deliberately not-yet-decided: count-only in the
  decision index (`below_pool_count`, never entries), IDs
  in the triage report, resurfacing next cycle to be
  re-ranked from scratch. That protects the exact cover,
  but every resurface pays headline re-triage for an item
  whose rank, mechanism, and content hash were already
  established once.

Neither fix may weaken an accounting invariant to save
tokens: exact cover, already-curated-never-re-indexed, and
the false-negative audit denominators all stand as built.

## 2. Early exit: two gates, both named, neither silent

The gate is a pure decision over counts the run already
computes; it introduces no new fetch and no new read beyond
the dedupe classification the cycle already performs.

- **Gate A, pre-triage.** Before headline triage starts,
  classify the accumulated set against the decision index:
  new or changed records are those whose exact
  `(record_id, content_hash)` pair is not already decided.
  If that count is zero, the run exits with reason
  `early_exit_no_new` — no headline triage, no pool, no
  body fetch. The signal must be computed from the dedupe
  read, not inferred from ingest counts: a tick that fetched
  100 records of which all are already curated is a quiet
  hour, and a tick that fetched zero because every source
  throttled is not evidence of one.
- **Gate B, post-headline.** If headline triage runs and
  produces zero survivors (ranked pool and below-pool both
  empty), the run exits after the count partition with
  reason `early_exit_no_survivors` — the off-hours note's
  section 6 shape (docs/off-hours-protocol-design.md),
  no body fetch. Headline rejects still get their reject
  log and audit sample; gate B skips body work, not
  accounting.
- **Fail loud, never guess quiet.** If the dedupe/index read
  fails or is unavailable, the gate cannot prove the hour
  is quiet, so the run proceeds as a full cycle and names
  the gate failure in its report. An unreadable index read
  as zero-new would silently drop a real hour; that failure
  mode is banned, same as silent fresh-only in the
  off-hours protocol.
- **Carried work is never skipped.** Early exit applies to
  the fresh set only. A non-empty unexpired flag+hold
  priority pool (off-hours protocol sections 4-5), a
  carried-only final sweep, or unpartitioned backlog each
  force the run to proceed even when gate A sees zero new
  records; the exit report names which carried set kept
  the run alive. This pins the #337 review union's
  early-exit facets before implementation, not after.
- **The exit is recorded, not invisible.** An exited run
  still writes its count partition / cycle report inside
  whatever write window Ben has authorized (one Put, the
  same object shape as a full run's), carrying the exit
  reason, the gate inputs (accumulated, already-curated,
  new-or-changed, survivors), and zero body fetches. A
  no-new-records sweep that writes nothing would break the
  manifest-range window the next sweep starts from.
  Outside a write window the counts live in the cycle
  report only, as today.

## 3. Below-pool cache: schema decision, stated plainly

Today below-pool is count-only in the index by design
(#330 exact cover): the index proves how many, the triage
report proves which IDs, and neither stores rank or
mechanism for reuse. Caching therefore needs a schema
decision before any code, which is what this section
proposes for Data/Primary ruling.

- **Separate object, index untouched.** Proposed home:
  `curated-index/below-pool/<date>.json`, one object per
  date beside `curated-index/<date>.json`, written at close
  in the same dispatch (one extra Put) and read once at
  the next cycle's triage (one extra Class B read). The
  decision index keeps its count-only invariant and exact
  cover byte-for-byte; the cache is a ranking hint layer,
  never a decision record. The alternative — `below_pool`
  entries inside the index — is rejected in this proposal
  because it reopens the never-entries pin and the
  kind-conflict validation for a purely advisory datum.
  Primary/Data may rule otherwise; the ruling is recorded
  before implementation either way.
- **Entry shape.** Per item: `record_id`, `content_hash`,
  rank within its cycle, the pool context that cut it
  (pool size, cutoff rank, target_fetchable), mechanism /
  ticker as triaged, first-seen run-id and timestamp, and
  an expiry. No headline or body text is copied into the
  cache; it points at the normalized record like hold
  entries do in the off-hours partition.
- **Re-entry rules.** Same `(record_id, content_hash)`:
  the cached rank is eligible to fill pool space the fresh
  set leaves unused, without headline re-triage, counted
  in the run report as a cache pull with its origin cycle
  named — a run-report count, not a bucket rewrite, same
  shape as `overflow_pull`. Changed `content_hash`: the
  entry is invalidated and the record re-enters as fresh;
  a stale rank never rides on new content. Decided since
  (brief or body reject): evicted, and the cache can never
  resurrect a decided record — dedupe's already-curated
  classification wins over any cache entry. Expired:
  dropped from the cache and back to count-only history;
  expiry is not a reject and never enters reject stats.
- **Rank is a hint, Data still ranks.** The cache orders
  the pull candidates; it does not decide the pool. If
  fresh survivors fill the pool, cache entries simply age.
  If Data re-ranks a pulled item below fresh items, that
  is recorded as the cycle's ranking, and the entry's
  stored rank updates at close. Priors stay tiebreak-only,
  default-keep, as pinned in the maximize-passes design.
- **Bounds.** Cache size is capped (starting hypothesis:
  at most 2x pool size, 48 entries per date, oldest expiry
  evicted first, evictions counted in the close report),
  and expiry is short (starting hypothesis: end of the
  next market day), because a below-pool rank decays fast
  and a long-lived cache becomes a shadow backlog. Both
  numbers are measure-first hypotheses, not settled
  values: the resurface rate and cache-pull yield from
  real cycles set them.
- **Distinct from hold_overflow.** Off-hours
  `hold_overflow` (plausible catalyst cut by the hold cap)
  and market-hours below-pool (ranked below pool 24) are
  different buckets with different audit treatment; the
  cache does not merge them, and `overflow_pull` at first
  q60 keeps its own accounting against the 17 pool cap.

## 4. How the two fixes interact

- A quiet hour with only unexpired cache entries still
  early-exits at gate A: the cache alone never forces a
  full run, and entries carry to the next non-quiet cycle
  until expiry. Forcing a run to service the cache would
  recreate the quiet-hour cost gate A exists to remove.
- A non-quiet hour whose fresh survivors underfill the
  pool pulls from cache before declaring `pool_exhausted`,
  so the stop-reason vocabulary gains no new silent state:
  the report distinguishes fresh-filled, cache-filled, and
  genuinely exhausted pools.
- Gate B accounting is unchanged by the cache: zero fresh
  survivors with cache pulls available is not
  `early_exit_no_survivors` if Data elects to pull; the
  election and its count are named in the report either
  way, never implicit.

## 5. Caps, dormancy, enablement

R2 caps stay the settled ones — at most 100 Class A
attempts/run, 80 Put/run, 500 Class B/run, 120s runtime
guard, kill switch / fail-safe flag design kept. This
design's own footprint: gate A/B add no reads or Puts
beyond the cycle's existing dedupe read and count
partition; the cache adds one Put at close and one Class B
read at triage per cycle, stated against the caps rather
than assumed headroom. While writes are Phase-4-gated
there is no durable cache home, and this note says so
plainly: pre-Phase-4, cache and exit records exist only
inside Ben-authorized write windows or as cycle-report
counts; no local-only record is treated as durable.

Proposed implementation slices, each dormant and reviewed
before the next: (1) pure core — gate decision function
and cache schema/validate/merge with fixture tests, no
store imports; (2) wiring inside the existing curation
gate, dispatch-only, variables untouched; (3) measurement
report fields (early-exit hit rate, cache-pull yield,
resurface rate) before any cadence claim is made from
them. Enablement is Ben-gated with Phase 4: design review
(this note) -> dormant implementation -> measured cycles
under Ben-authorized windows -> recurring use only on
Ben's explicit go. Nothing in this note enables a
schedule, a gate, or a write, and merging it enables
nothing.

## 6. Open questions / measure-first list

1. Cache home ruling: separate
   `curated-index/below-pool/<date>.json` (proposed) vs
   index entries — Primary/Data ruling before slice 1.
2. Expiry and size cap: next-market-day / 48-entry
   hypotheses vs measured resurface rate and pull yield.
3. Whether a cache pull skips headline re-triage entirely
   (proposed) or gets a headline-only confirm pass, and
   what that does to the false-negative audit denominators
   for below-pool sampling.
4. Early-exit hit rate by hour shape (market, off-hours,
   weekend) against the +30,015..+36,462 baseline, stated
   as runs avoided with the run-count basis named.
5. Gate A signal source if decision-index slice 4
   (read path) lands first: reuse its classification
   verbatim rather than a second already-curated read.
