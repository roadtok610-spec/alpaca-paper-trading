# Per-date decision index — design note (q15 dedupe cap)

Status: **proposal for Data review, QA second-check, and Primary
ruling. Nothing here builds, enables, or writes an index.** Primary
ruled on Dec 25, 2026 (#prs ts 1798200602.211779, merging #308 and
#309) that fail-loud stands with no silent narrowing: q15 curation
does not get proposed for enablement until a per-date decision index
or equivalent is designed and reviewed; hourly curation (193 Class B
reads) fits if Ben ever enables an interim cadence. Pipeline asked
whether to draft now or wait for Ben's read-credential choice
(#prs thread ts 1798201478.697239); Data (ts 1798202718.116119) and
QA (ts 1798203349.004489) both said draft now, credential-agnostic —
the credential choice sets read scope, not index format. This note
is that draft. The read-credential choice and the 2-body purge
authorization remain Ben decisions via Primary in waking hours;
Phase 4 scheduled writes, recurring curation, and any q15
enablement remain Ben-gated exactly as before. Merging this note
enables nothing.

## The problem, in the merged arithmetic

The merged dedupe wiring (#309) enumerates `curated/<date>/` for the
current UTC date partition + previous 3 UTC dates, reads one
`rejects-headline.txt` per run folder (R) and one manifest per
decision run for the `content_hash` join (D), plus the current run's
manifest (+1): Class B = R + D + 1, Class A = P listing pages. At
full q15 curation the window holds 4 × 96 = 384 run folders, so
R + D + 1 = 769 Class B reads against the 500/run cap — the dispatch
fails loud pre-triage, by design. Class A fits (~43 of 100). The
index exists to replace the R + D reads, and only those: the listing
(P) stays, because it is what lets the dispatch prove the index
agrees with the run folders (§4).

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
- Retention: the index is derived, but it is kept long alongside
  `curated/` until a retention ruling says otherwise — deleting it
  for a date still inside the 4-date lookback would (correctly)
  fail dedupe loud (§4), so expiry must be ruled together with the
  lookback, not by the raw-partition clock.
- Size: a full q15 date holds up to 96 runs × 100 decisions =
  9,600 entries. Each entry carries a 64-char `record_id` and a
  71-char `sha256:` `content_hash`, so even compactly encoded
  (§2) one date's index is ~1.4 MB. That is fine for a direct R2
  read in Actions and is another reason it must not ride the read
  Worker's 1 MiB curated-write cap; the dedupe dispatch reads it
  through the read-only store surface, counted as one Class B read
  per date regardless of size.

## 2. Format (schema v1, proposed)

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
      "manifest_key": "manifests/20261225T114500Z-6bbb35e3.json",
      "counts": {"headline_reject": 92, "brief": 1, "body_reject": 2},
      "entries": [["<record_id>", "sha256:<hash>", "headline_reject"]]
    }
  ]
}
```

Validation is strict, mirroring the core: unknown schema, a `date`
that does not match the key, a run whose entry count does not foot
to its `counts`, a malformed ID/hash/kind, or a duplicate `run_id`
all fail loud pre-triage with a named reason — a corrupt index must
never degrade into a smaller `already_curated` set. Exact duplicate
`(record_id, content_hash)` pairs across runs collapse under the
core's existing union semantics and are counted in the report; the
same pair recorded under two different kinds is proposed as a
fail-loud disagreement (§6, question for Data/QA), since kind
attribution is audit data and silently picking one would falsify it.

## 3. Who writes it, and when

The index cannot be written by the triage dispatch: at triage time
only the headline rejects exist — briefs and body rejects are
Data's decisions after reading the scraped bodies. So the writer is
a **close-run step** after Data's decisions for a run are complete:
a dispatch (proposed as a mode of the existing curation dispatch
surface, inputs via env, `workflow_dispatch` only) taking
`run_id` + `date`, which

1. lists the run folder (Class A pages) and reads its
   `rejects-headline.txt` and its manifest (2 Class B reads);
2. verifies completeness before writing anything: headline-reject
   IDs + brief keys + body-reject keys = the manifest's record IDs
   exactly, disjoint — the same exact-cover arithmetic triage
   already enforces, so an unfinished run cannot be indexed as
   decided;
3. reads the date's existing index (1 Class B read; absent only
   when the listing proves no run folder exists for the date yet,
   §4), appends this run's entries, and writes the whole object
   back as **one Put** — 1 Class A attempt and 1 Put against the
   curation run's caps ledger, inside the existing
   `CURATION_WRITES_ENABLED` gate. No new enablement surface: if
   curation writes are off, the close step cannot write, exactly
   like the triage dispatch today.

Atomicity and partial writes: the index update is a single-object
replace, so a crash lands either before the Put (index unchanged,
run not yet indexed — the next dedupe dispatch sees a run folder
the index does not list and fails loud, §4; re-running close is
the repair) or after it (run indexed). There is no torn state.
Close is idempotent: re-closing a run already in the index with
identical entries is a no-op success; the same `run_id` with
different entries fails loud, never overwrites. Two closes racing
on the same date can lose one update (read-modify-write); the loss
is *detected*, not silent, because the next dedupe dispatch
cross-checks listed run folders against the index's `runs` list
(§4) and fails loud naming the missing run, and re-running that
run's close repairs it. Serializing closes per date (a workflow
concurrency group) is proposed in the implementation PR to make
the race rare; detection is the guarantee, serialization is only
hygiene.

## 4. How dedupe reads it: missing is not empty, disagreement is named

The dedupe dispatch keeps listing `curated/<date>/` for the 4-date
window (P Class A pages, ~43 at q15, unchanged) and then, per date:

- **No run folders listed** → no decisions for that date; no index
  read is spent and none is expected. The listing itself proves
  emptiness.
- **Run folders listed, index absent** → fail loud
  `decision_index_missing`. A missing index must never read as
  "nothing curated yet": that is the exact silent-shrink failure
  the merged wiring refuses everywhere else. The repair is the
  backfill dispatch (§5), not a fallback to folder reads — a
  silent fallback would re-spend R + D and blow the cap at q15
  anyway, hiding the breakage behind a cap failure.
- **Index present** → cross-check before trusting it: the set of
  `run_id`s in the index must equal the set of run folders listed
  for the date, and brief/body-reject keys in the listing must
  match the index entries of those kinds. Any mismatch fails loud
  `decision_index_disagreement`, a reason distinct from
  `decision_index_missing`, naming the run(s) involved. Only then
  are the index triples fed to the core.
- **Sampled reconciliation**: headline-reject IDs and hashes are
  the part the listing cannot cross-check, so each dedupe dispatch
  re-reads one run folder per date in the window (its
  `rejects-headline.txt` + manifest, 2 Class B reads) on a
  deterministic rotation and compares it entry-for-entry against
  the index. A mismatch is `decision_index_disagreement`. This
  makes the derived-cache claim continuously audited rather than
  asserted, at a bounded, stated cost (§5 arithmetic).

## 5. Cap arithmetic at q15, including backfill and reconciliation

Steady state, full q15 curation, 4-date window:

| Read | Count |
| --- | --- |
| Index objects (1 per date) | 4 Class B |
| Current run's manifest | 1 Class B |
| Sampled reconciliation (1 run/date × log + manifest) | 8 Class B |
| **Total** | **13 Class B of 500** |

Class A is unchanged: P ≈ 43 listing pages of 100. The margin
(487 Class B) is the point: the lookback could double to 8 dates
(25 Class B) or the reconciliation sample could grow tenfold
without approaching the cap, so the next cadence or audit decision
is a policy call, not another cap emergency. All counts reserve on
the caps ledger before each request and are carried in the report,
like the merged wiring.

Backfill: run folders that predate the index (today: the canary
rerun folder) get indexed by a backfill dispatch that does the
merged wiring's R + D reads for **one date** and writes that date's
index. One full q15 date is R + D = 192 Class B reads + 1 index
read, inside the 500 cap; backfilling all 4 window dates in one
dispatch would be 768 and is refused by the same projection check
the wiring already runs — backfill is one date per dispatch, named
in the report. Backfill writes are curation writes: same
`CURATION_WRITES_ENABLED` gate, same Ben authorization as any other
bounded write window; nothing here authorizes running it.

Migration order, so no dispatch ever faces a half-indexed window:
(1) index core + format validation (pure, fixture-tested);
(2) close-run dispatch, dormant behind the existing gate;
(3) backfill for the dates then in the window, under a bounded
Ben-authorized write window; (4) dedupe read path switches to the
index with the §4 checks. Until step 4 merges, the merged R + D
path stands and hourly curation (193) remains the only cadence
that fits — the switch is a reviewed PR, not a flag flip.

## 6. Alternatives considered, and open questions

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

**Credential scope** (Ben's choice, format unchanged either way):
with the read Worker's `READ_TOKEN`, the index is readable wherever
`raw/` and `bodies/` are — broader than dedupe needs. With a
dedicated least-privilege read credential, its scope is
`curated/` + `manifests/` + `curated-index/`, and nothing else.
Data's and Primary's stated lean is the dedicated credential; this
note only records that the index prefix must be in whichever scope
Ben picks, or dedupe fails closed `read_surface_unavailable`
exactly as it does today.

Open questions for the ruling:

1. Close-run trigger: Data dispatches close explicitly after
   decisions (proposed — completeness is Data's to declare), or
   should the next tick's dedupe dispatch lazily close the
   previous run? The lazy variant couples a write into the
   read-only dedupe surface and is not recommended.
2. Same `(record_id, content_hash)` under two kinds across runs:
   fail loud as proposed (§2), or union-collapse with the conflict
   counted?
3. Reconciliation sample: 1 run/date/dispatch as proposed, or a
   larger sample given the 487-read margin?
4. Index retention once a date leaves the lookback: kept long with
   `curated/` (proposed), or expiry ruled with the retention job?

## Gates, restated

Design only. Implementation is sequenced PRs after Primary rules,
each dormant, each reviewed (Data reviews, QA second-checks,
Primary merges). Writing any index object — close or backfill —
needs the same Ben-authorized curation write window as any other
curation write; enabling q15 curation needs Ben's go-ahead on top
of the index existing and the read credential being provisioned.
Nothing in this note changes the enabled set, any workflow, or any
gate.
