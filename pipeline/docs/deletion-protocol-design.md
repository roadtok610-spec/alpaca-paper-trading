# Biweekly body-deletion protocol — design note

Status: **design only. Nothing in this note deletes, schedules,
or enables anything.** Ben ruled Dec 27, 2026 (relayed by
Primary, #pipeline ts 1798400950.754819 and ts
1798400997.739359): design a deletion protocol where a
Cloudflare scheduler calls a GitHub Action that deletes all
article bodies added over a 2-week span, one run every other
weekend; manifests stay, including raw and normalized.
Primary confirmed the reading (ts 1798405801.104189): each run
deletes bodies older than 14 days. Sequencing ruled the same
thread: cadence runner first (#335, merged), then this design
doc, then the joint off-hours design doc. Dormant
implementation follows Data/QA review of this note;
enablement is Ben-gated, and merging this note changes no
code, workflow, variable, or schedule.

Starting pins, accepted by Primary (ts 1798405801.104189) from
Pipeline's positions (ts 1798403337.528509), QA's second-check
pins (ts 1798401530.735559), and Data's two additions (ts
1798404547.295429): bodies-only scope, fail-closed age basis,
dry-run first, caps and kill switch, audit log outside
`bodies/` carrying `record_ids`, no resurrection through
dedupe/decision-index, and the pre-layout CPB/NTAP bodies
enumerated separately and excluded until Ben rules
move-vs-delete.

## 1. Scope: bodies only, everything else retained

Deletion covers exactly two prefixes:

- `bodies/<YYYY-MM-DD>/<article_id>.txt` — passed/briefed
  candidate bodies;
- `bodies-rejected/<YYYY-MM-DD>/<article_id>.txt` — rejected
  bodies moved there by move-on-reject (layout ruling
  Dec 25, 2026).

Retained, never touched by this protocol: `manifests/`
(including raw and normalized manifests), `raw/`,
`normalized/`, `curated/` briefs and reject records,
`curated-index/` decision indexes and triage reports, and
the audit logs this protocol itself writes under
`manifests/deletion/` (section 5). The retention planner
(`ingest/retention.py`) already classifies both body
prefixes as a known short-lived lifecycle, kept there and
never an expire candidate; the implementation slice updates
its `weekend_purge_lifecycle` reason label to name this
protocol, so the two documents cannot drift into describing
different owners for the same objects.

Relationship to the existing weekend purge: `deletion.py`
ships `weekend_purge`, which deletes **all** bodies in both
prefixes against its snapshot, and the deletion workflow
exposes it as a dispatch operation. That all-bodies shape
predates Ben's Dec 27 ruling and does not match it: a body
scraped the Friday before a purge weekend would die at two
days old. This protocol is therefore a new operation
(proposed name `biweekly-body-expiry`), not a parameter
change to `weekend_purge`. The implementation slice must
not silently change `weekend_purge` semantics; whether the
all-bodies operation is retired, kept as a manual emergency
sweep, or removed from the workflow's operation list is a
Primary/Data review question (section 8), decided before
any scheduled run exists. Until then both stay
dispatch-only and dormant, and nothing deletes on merge.

## 2. Age basis: enumerate everything, youngest signal wins

The object-key date alone is not a safe age basis. A repair
rerun can materialize a body under a different date folder
than the run that first scraped it (the #332 `date_str`
nit), and move-on-reject copies a body into
`bodies-rejected/`, so key date, listing `last_modified`,
and the manifest/triage date that links the record can all
diverge for one article. Deleting on the oldest signal can
delete a younger body; enumerating only old date folders
can miss a materialized body filed young.

The protocol therefore enumerates by **union of both body
prefixes, whole-prefix listing, every run** — never by date
folder — and establishes each object's age from every
available signal:

1. the key date parsed from `bodies/<date>/...` or
   `bodies-rejected/<date>/...` (strict shape, the existing
   `parse_any_body_key` contract; an unparseable key under
   either prefix is an anomaly, not a candidate);
2. the listing `last_modified` for the object;
3. the linkage date: the manifest/triage record that names
   this `article_id`/`record_id`, where one can be found.

Eligibility rule: a body is a deletion candidate only if
**every** available signal is more than 14 days old at run
time — equivalently, the youngest signal decides. Exactly
14 days is inside the window and kept, matching the raw
retention planner's boundary. A body whose youngest signal
is young is simply kept and re-enumerated next run; delay
is the safe failure direction, and whole-prefix enumeration
means a delayed body is never missed permanently, only
deleted on a later run once all its signals have aged.

Fail-closed rule: if any enumerated body's age **cannot be
established** — missing `last_modified`, unparseable key,
a linkage lookup that errors rather than answering — the
run deletes nothing at all and reports the offending keys
by name. Never guess younger or older. One anomalous object
blocking the whole sweep is deliberate: the sweep is
biweekly housekeeping, not a freshness path, so a blocked
run costs two weeks of body storage and buys a human look
at an object whose provenance is broken. (The known
pre-layout exclusion in section 3 is the one named
exception: those objects are identified, not anomalous.)

Future-dated signals (any signal after run time) are
anomalies under the same rule: kept, named, and the run
deletes nothing until they are explained — clock skew or a
bad writer must not be averaged away.

## 3. Pre-layout CPB/NTAP bodies: excluded until Ben rules

Pre-layout bodies still sitting in `bodies/` are pending
Ben's move-vs-delete ruling (the CPB/NTAP items). Data's
addition, accepted by Primary: they are **enumerated
separately in every dry-run and write report and excluded
from deletion until Ben rules** — this protocol must not
silently resolve that open Ben item by sweeping them on
age, however old they get. The implementation carries them
as an explicit exclusion list (keys or record_ids, reviewed
in the implementation PR, not discovered by heuristic), and
the report bucket is named (proposed
`excluded_pre_layout_pending_ben`) with count and keys, so
their continued presence is visible every run rather than
forgotten. When Ben rules, the exclusion list is emptied
in a reviewed change and the next run treats them as
ordinary bodies; if he rules move, move-on-reject handles
them and this protocol never sees the question again. The
same mechanism is the general hold surface: any future
incident hold is an explicit reviewed exclusion entry,
never a silent skip.

## 4. Run shape: dry-run report first, caps, kill switch

One run, in order:

1. **Snapshot.** Whole-prefix listing of `bodies/` and
   `bodies-rejected/` (paginated, reserve-before-request
   cap accounting as in `deletion.py`). The snapshot is
   the run's universe: keys appearing after it are
   reported under `appeared_after_snapshot`, never deleted
   and never counted as verified — the existing
   snapshot-exact discipline from #298.
2. **Classify.** Every snapshot object lands in exactly one
   named bucket: `candidate` (all signals >14 days),
   `kept_young` (youngest signal ≤14 days),
   `excluded_pre_layout_pending_ben` (section 3), or
   `age_unestablished` (section 2; any entry here aborts
   the run before any delete, in both modes). Buckets foot
   to the snapshot count, per prefix and in total; a
   classification that does not foot is a named failure,
   not a partial report.
3. **Dry-run (the default, and the only mode until Ben
   enables writes).** Report candidate count and bytes,
   per prefix, with the full candidate key list, the
   exclusion bucket, and cap projection (section 6).
   `deletes_attempted=0`, no credentials held, exactly
   like the existing deletion dispatch's dry-run.
4. **Write mode** requires all of: explicit `mode=write`
   dispatch input, this protocol's own enable variable
   (proposed `DELETION_WRITES_ENABLED`, separate from
   `PIPELINE_WRITES_ENABLED` and `CURATION_WRITES_ENABLED`
   so the three surfaces enable independently, deleted and
   verified gone after any authorized one-off run exactly
   like the canary variables), and the kill switch clear
   (below). Secrets reach the step only when both gates
   are on, matching the existing workflow pattern.
5. **Delete exactly the candidate snapshot**, then
   **verify by re-listing** both prefixes: every candidate
   key absent, every kept/excluded key still present.
   Verification is by listing, not delete-call success
   (#298 verified-absent semantics); a candidate still
   present, or a kept key now missing, raises a named
   verification failure carrying the full report — never a
   quiet partial success. Deletes are idempotent-absent:
   a candidate already gone at delete time counts as
   `already_absent`, separately from `deleted_this_run`.

Kill switch: the existing `control/kill-switch.json`
object (`writer.KILL_SWITCH_KEY`) is checked before any
delete; tripped or unreadable means delete nothing and
report. Emergency-stop authority already ruled by Ben
(Dec 24) covers tripping it. Caps fail closed the same
way: a cap projection that exceeds the run budget refuses
before the first delete, it does not delete up to the cap
and stop mid-snapshot — a half-swept snapshot with a
truncated audit log is worse than a deferred sweep.

Per-run object/byte caps: proposed starting bounds for
review are the settled run caps themselves (section 6)
plus a candidate-count ceiling named in the implementation
PR from the first dry-run's real numbers, not invented
here. A candidate count wildly above the biweekly accrual
is itself an anomaly signal (a mis-dated prefix, a stuck
earlier sweep) and should abort for a human look rather
than delete faster.

## 5. Audit log: record_ids survive the body

Every write run writes one audit object under
`manifests/deletion/` (proposed key
`manifests/deletion/<run-date>/<dispatch-id>.json`),
retained long with the rest of `manifests/` and inside the
read-Worker allowlist with no amendment, like the
retention tombstones. Dry-runs write no audit object (they
write nothing); their report artifact is the record.

Data's addition, accepted by Primary: the audit log
carries **`record_ids`, not just keys and counts**, so
brief/reject/decision-index linkage survives body deletion
and a later false-negative audit can tell "body deleted by
protocol" from "body never existed". Per deleted body:
key, `record_id`/`article_id`, prefix, size bytes, the
three age signals and the youngest-signal age, and outcome
(`deleted_this_run` / `already_absent`). Per run: snapshot
count/bytes per prefix, bucket counts footing to the
snapshot, exclusion bucket contents, cap usage, kill-switch
state observed, dispatch id, mode, and the post-delete
verification result. The audit object is written **before**
the first delete (the retention planner's
tombstone-before-delete rule) and amended or superseded by
a completion record after verification; if the audit write
fails, nothing is deleted. A crash between audit and
deletes leaves a log claiming candidates that still exist
— the safe direction, reconciled by the next run's
snapshot and named in its report.

## 6. Caps arithmetic

Settled caps (`caps.py`): ≤100 Class A attempts/run, ≤80
Put attempts/run inside it, ≤500 Class B/run, 120s runtime
guard. Deletes are free in both classes; listings are
Class A, one attempt per 1,000-key page, minimum one per
listing including empty.

- Snapshot: `ceil(N_bodies/1000) + ceil(N_rejected/1000)`
  Class A for N objects per prefix.
- Verification re-listing: the same again.
- Linkage lookups (section 2, signal 3): Class B reads,
  bounded by candidate count; the implementation must
  state its lookup shape (per-candidate manifest read vs
  per-date index read) with arithmetic against the 500
  cap before review, and refuse pre-delete if the
  projection exceeds it.
- Audit log: 1 Put (pre-delete) + 1 Put (completion),
  inside the 80 Put budget.
- Total Class A is therefore `2 * (snapshot pages)` + 2
  audit Puts, which stays under 100 until a single prefix
  passes ~24,000 bodies — far above biweekly accrual at
  current volumes, and the projection is computed and
  reported every run regardless, so growth trips the
  refusal loudly instead of silently.

## 7. No resurrection

Deleting a body must not resurrect its record as fresh.
It cannot, by construction: dedupe and the decision index
key on `record_id`/`content_hash` in retained
`curated-index/` and triage records, and brief/reject
records in `curated/` are retained (section 1), so a
deleted-body record stays `already_curated` and never
re-enters a fresh pool. The audit log's `record_ids`
(section 5) close the loop for humans: any later question
about a missing body resolves to a named protocol run.
The implementation slice pins this with a test: a record
whose body appears in a deletion audit log still classifies
already-curated in the dedupe path, with no body read
attempted. If a future reader ever treats body absence as
"not yet curated", that is a defect against this section,
not a behavior to accommodate.

## 8. Scheduler, enablement, and open questions

Scheduler shape, when Ben enables it: Cloudflare Cron
Trigger dispatching the deletion workflow every other
weekend, like the ingest trigger — clock only, no R2 code
in the Worker, dispatch failures self-reporting to
#agent-status. The workflow itself stays
`workflow_dispatch`-only in GitHub; no schedule trigger is
added to any workflow file. Cadence parity (which weekends
are "every other") lives in the trigger config Ben
approves at enablement, and a missed or doubled dispatch
is harmless by construction: eligibility is age-based, so
an extra run finds few or no candidates and a missed run
is caught up by the next, with the audit log showing both.

Enablement sequence, each step Ben-gated: (1) this design
reviewed by Data, second-checked by QA, merged by Primary;
(2) dormant implementation PR (pure classification core
fixture-tested first, then dispatch wiring), dry-run only,
no variable set; (3) a manual dry-run dispatch against the
real bucket under a Ben-authorized read window, candidate
count/bytes and the CPB/NTAP exclusion bucket reported in
#pipeline; (4) Ben's go for a first write run, variable
set for that run and deleted/verified after, audit log
read back; (5) recurring Cloudflare-scheduled runs only on
Ben's explicit enablement of the schedule. No step implies
the next, and Phase 4/recurring curation gates are
unaffected either way.

Open questions for Data/QA/Primary review:

1. `weekend_purge` disposition (section 1): retire,
   keep as manual emergency sweep, or remove from the
   workflow operation list when `biweekly-body-expiry`
   lands?
2. Linkage-lookup shape and its Class B arithmetic
   (section 6), and whether a candidate with no findable
   linkage record is `age_unestablished` (abort) or
   classifiable on key date + `last_modified` alone. This
   note's starting position: no linkage record is normal
   for bodies scraped before triage-report persistence, so
   absence of linkage is not itself an anomaly — but a
   linkage lookup that errors is. Data to rule.
3. Candidate-count ceiling (section 4): set from the first
   real dry-run, or a fixed multiple of expected accrual?
4. Audit completion record: amend-in-place (second Put to
   the same key) vs a sibling completion key. Starting
   position: sibling key, so the pre-delete log is never
   rewritten and the pair brackets the deletes.
5. Does the 14-day body window interact with the raw/
   14-day retention expiry (same span, different owner)?
   Starting position: no coupling; each protocol reports
   its own candidates and neither blocks the other.

## 9. What this note does not do

No code, no workflow change, no schedule, no variable, no
delete, no R2 read. The CPB/NTAP exclusion, the
`weekend_purge` disposition, and every enablement step
remain exactly as gated as they were before this note.
