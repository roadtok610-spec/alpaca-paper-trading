# Event-level dedupe — design note

Status: **stage 1 built log-only as amended by Primary's ruling
(#pipeline ts 1798826861.854229, confirmed ts 1798830368.750919 /
1798833957.058659); stages 2-3 remain proposals.** The Dec 31
replay showed the rule as originally designed catches 0/4
double-accepted groups (1 same-cycle / 3 cross-cycle, max
cross-cycle Jaccard 0.25, no cross-cycle corroboration), so
Primary ruled to amend the logging, not the gate: three separately
tagged signal classes against prior-cycle accepts within 48 h
(comparison set `prior-cycle-accepts/v1`), persisted in
triage-report/v7 with matched tokens + source fields, per-class
counts including zero, and verdict null until Data's stage-2
verdicts. Classes: (1) headline Jaccard >= 0.6 + corroboration
(URL-slug numerics never corroborate -- headline-derived, tagged
`headline_extension` in class 2); (2) company/numeric-token match
including URL slug; (3) EDGAR filer-name-token match against a
prior-cycle accept (CIK from title/URL only, never the accession
prefix; verdicts split same-event vs same-filer-different-event).
Nothing is filtered, merged, re-ranked, or auto-rejected. The
original proposal below is kept as the design record; where it
differs from this paragraph (same-run scope, single rule), the
ruling governs. It exists because the QA decision-quality audit of
the Dec 31, 2026 Phase 4 cycles found 4 double-accepted event
groups — the same underlying event briefed twice from different
records — and recommended event-level dedupe.

## What exists today, and why it cannot catch this

Every dedupe layer in the pipeline is exact-identity:

- Cross-tick dedupe (`cross_tick_dedupe.py`, wired into the
  curation-bound tick by #411) keys on `(record_id, content_hash)`.
  Its own docstring names the gap: "Near-duplicates across outlets
  are a separate, later problem and are not handled here."
- The decision index stores only `[record_id, content_hash, kind]`
  triples per run — no title, no tickers, no event fields.
- `record_id` is family-level, so the same story arriving through
  two source families (or two outlets under one aggregator) is two
  records by construction, and both can be briefed.

An "event" is not an article. One earnings release can arrive as an
EDGAR 8-K exhibit, a wire story, and three outlet rewrites; two
genuinely different events (earnings beat in the morning, guidance
raise at noon) can share a ticker, a day, and half their headline
words. Code at ingest is structural only — no semantic judgement —
and headline-first puts ticker/catalyst extraction with Data, not a
parser. So event identity cannot be *proven* by deterministic code
from `normalized/v1` fields; it can only be *proposed* as candidates
for Data to confirm. Any design that silently drops the second
record of a guessed group risks dropping the new fact (updated
guidance, a second filing, a corrected figure) — the exact records
curation exists to catch.

## Proposal: log-only candidates first, suppression last (if ever)

Three stages, each separately ruled. Stage 1 is the only one this
note asks to build next; stages 2–3 are sketched so stage 1's shape
does not paint them into a corner.

### Stage 1 — deterministic candidate flags, log-only

Mirror the canonical-URL flags pattern (#414): derive flags in the
triage dispatch, persist them versioned, mirror on stdout, change
no ranking or reject behaviour. A flagged pair stays exactly where
Data put it; the flag only makes the possible double-accept visible
in the same cycle instead of in a later audit.

Candidate rule `event-candidate/v1` (deterministic, from fields the
dispatch already holds for ranked-pool + below-pool records):

- distinct `record_id`s (exact repeats are already handled upstream);
- headline similarity: token-set Jaccard over normalized titles
  (lowercase, punctuation stripped, outlet suffix removed) at or
  above a named threshold — proposed 0.6, to be calibrated, not
  asserted;
- a corroborating signal, at least one of: shared ticker in
  `tickers` (sparse today — only some families populate it), shared
  canonical-URL host, or one title containing the other's rare
  tokens (numbers/percentages, which rewrites usually preserve);
- published-at within a named window — proposed 48 h, using
  `published_at_raw` precision honestly (date-only precision widens,
  never narrows, the window).

Each flag carries both record_ids, buckets/ranks, the similarity
score, and which corroborating signals fired, so QA can measure
precision without re-reading records. Groups are connected
components of flagged pairs, named by a candidate-group id that is
a hash of the sorted member record_ids plus the rule version —
explicitly **not** a persistent event identity: the same event next
cycle gets a different group id, and nothing may key decisions off
it across runs.

Scope limit, stated plainly: stage 1 sees one run's pool +
below-pool. The Dec 31 double-accepts were within-day; whether they
were same-cycle or cross-cycle is a question for Data/QA (§Open
questions), and cross-cycle matching is stage 2 territory because
the decision index holds no titles to match against — it would need
either reads of prior normalized batches (Class B cost per cycle,
counted on the caps ledger) or new persisted fields at close.

### Stage 2 — Data confirms, code records

Data already extracts ticker/company/catalyst per brief. Stage 2
asks Data, when a candidate group contains 2+ pool items, to name
in the cycle report whether they are one event or distinct, and if
one event, which record is the primary source. Code persists that
verdict with the group (same footing/validation pattern as the
other triage-report fields). This is the calibration data: flag
precision, threshold choice, and the same-cycle vs cross-cycle
split all become measured instead of guessed. No behaviour change
yet — Data may still brief both, with the reason named (new fact,
better source, correction).

### Stage 3 — suppression only on measured precision

Only if stage 2 shows high precision over a named sample (proposed:
>= 30 confirmed groups, >= 90% precision — numbers for Primary to
rule) does code start *suggesting* the non-primary member as a
duplicate-event reject for Data to accept or override, never
auto-rejecting. Overrides stay first-class and counted; a rising
override rate retires the suggestion back to log-only. Ingest never
drops records at any stage: dedupe stays a curation-surface
concern, and the raw/normalized layers keep every observation for
replay.

## Failure shapes this design refuses

- **False merge**: two PT raises by different banks on the same
  ticker/day, or earnings preview vs results, flagged as one event.
  Log-only stage 1 makes this cheap; stage 3's precision gate and
  Data override keep it from becoming a silent drop.
- **Stale-primary**: the first-seen record is a teaser and the
  second carries figures. Primary-source choice is Data's (stage
  2), never first-seen-wins in code.
- **Threshold drift**: similarity threshold and window are versioned
  rule parameters (`event-candidate/v1`); changing either is a new
  version, so flag history stays comparable.
- **Cap surprise**: stage 1 reads nothing new (records already in
  the dispatch) and writes only inside the existing triage report.
  Any cross-cycle variant must state its Class A/B cost up front,
  like the dedupe block does.

## Open questions for Data / Primary

1. Were the 4 double-accepted groups same-cycle or cross-cycle?
   That decides whether stage 1 alone would have caught them.
2. Is headline Jaccard + corroboration the right candidate rule, or
   should snippet text join the similarity input (more signal, more
   boilerplate noise)?
3. Threshold/window starting values (0.6 / 48 h proposed) and the
   stage 3 precision gate numbers.
4. Where stage 2 verdicts persist: triage report bump (v7) vs a
   separate versioned object like scrape-results.
5. Does event grouping also apply to headline rejects (measuring
   how much pool space duplicates consume), or pool + below-pool
   only, as proposed?
