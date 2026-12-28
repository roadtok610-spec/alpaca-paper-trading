# Weekend / off-hours curation protocol — design note

Status: **design only. Nothing in this note schedules,
curates, writes, or enables anything.** Ben ruled Dec 27,
2026 (relayed by Primary): curation goal is q60 — four q15
ingest runs accumulate per curation run (#pipeline ts
1798400743.559619); a weekend/off-hours protocol is needed
where ingest stays q15 24/7, curation scales down off-hours,
briefs are not generally produced then, but Data still
analyzes ingest so there is no huge backlog at open, flagging
articles that may matter come market open (ts
1798401230.995379); flagged articles earn a special brief,
templated differently from the normal brief, and Primary
reviews them right before market open (ts
1798401320.475089). This note is the joint design doc
sequenced after the deletion design (#336, merged): it
reconciles Data's editorial draft (#curation ts
1798415266.153819), Pipeline's storage shape (ts
1798417595.301409), Data's three pins (ts 1798418766.185089),
Primary's rulings (ts 1798416426.822409, ts 1798419972.878619,
ts 1798423628.251929, ts 1798427198.956169), and QA's
second-check PASS (ts 1798425155.302989). Enablement is
Ben-gated with Phase 4, and merging this note changes no
code, workflow, variable, or schedule.

## 1. Shape: q15 ingest, q60 market curation, off-hours sweeps

- Ingest stays q15 24/7. It is cheap, and the off-hours
  protocol consumes its accumulated output; nothing here
  changes ingest cadence or sources.
- Market-hours curation is q60, the full process: headline
  triage over the accumulated fresh set, ranked pool, body
  reads, normal briefs. q60 is a target cadence, not a
  Phase 4 / scheduled-writes go-ahead; writes stay
  Ben-gated.
- Off-hours curation scales down to headline triage over
  the accumulated ingest, with body reads only for flag
  candidates. No normal briefs off-hours: the flagged brief
  (section 3) is the only off-hours brief vehicle, major
  filings included.
- Off-hours definition comes from the Alpaca clock
  (weekends, holidays, pre/post market). A clock read
  failure must fail to a named shape, never silently pick
  one. The ruled compromise: unknown clock plus
  weekday-in-window takes the market shape, unknown outside
  the window takes the off-hours shape, and either way the
  run alerts and names the unknown-clock state in its
  report.
- Proposed sweep cadence, a measure-first hypothesis and
  not a settled number: a triage sweep every 4 hours
  off-hours (q240) plus a final sweep completing 60-30
  minutes before open, so Primary's pre-open review has
  the flagged set in hand. Off-hours delay costs nothing
  if each sweep records its decisions (section 4); the
  first market q60 then faces only its fresh hour plus the
  priority pools. Hourly 04:00-09:30 ET sweeps are adopted
  only if measured pre-market volume demands it.

## 2. Three buckets partition the seen set

Every record a sweep sees lands in exactly one bucket, and
the bucket counts partition the seen set. This exact cover
is what makes the first market run's accounting foot
(section 5).

1. **Flag.** Mechanism plus materiality: guidance change,
   deal, regulatory action, earnings pre-announcement,
   major filing, halt, bankruptcy, abrupt C-suite change,
   major contract, material litigation. Primary source
   preferred; duplicates collapse to the freshest
   record-id, with the collapsed records pointing at the
   survivor. Soft cap 5 flagged briefs per pre-open set;
   overflow goes to hold, never to reject. A primary-source
   major filing may exceed the cap with the reason stated
   in the run report — that exceedance is the only way the
   priority pool passes its total cap (section 5). A recap
   of priced news never flags, and a price move alone never
   flags. If the body is unextractable, the flagged brief
   is headline-only and says so; no figures are invented.
2. **Hold-for-open.** Plausible catalyst below the flag
   bar. This is the load-bearing bucket: permanently
   rejecting these loses them at open, and leaving them
   unrecorded recreates the backlog the protocol exists to
   remove. Cap hypothesis 12, ranked by mechanism then
   freshness. Hold feeds the first market q60 below flagged
   and expires after that run.
3. **Clear reject.** Stale, recap, duplicate, out-of-scope,
   or no-mechanism only. The bar is conservative because
   off-hours triage is headline-only: borderline goes to
   hold or flag, never to reject. The false-negative audit
   samples this bucket (with `hold_overflow` stratified
   out, section 4).

Caps 5 flagged / 12 hold are starting hypotheses to measure
against a real accumulated weekend, not settled numbers and
not enablement.

## 3. The flagged brief

Storage: `curated/<date>/<run-id>/flagged/<record-id>.flagged.txt`,
alongside `accepted/` and `rejected/`, so a listing shows
what was flagged. A normal brief says "this is a catalyst
now"; a flagged brief says "this may matter at the open, and
here is what could change by then." Primary reviews all
flagged briefs right before market open; that pre-open
review is part of the protocol and feeds the first
market-hours run.

Template (Primary's draft, ts 1798401342.049839, pasted in
full ts 1798402218.181419; Data's accepted header additions
folded in):

- Header: ticker(s) and company; record-id, source,
  published timestamp plus age at flag time; flagged
  timestamp and off-hours run-id; next market open and
  hours after publication. Accepted additions: a scope line
  (US-listed / listed ADR / OTC-unpinned), a
  liquidity/spread flag-in-brief note decided at Primary,
  and source depth named (full text vs Alpaca
  summary-depth). The ticker comes from Data's full read,
  ticker-master validated.
- Why flagged: the specific mechanism, not just the topic.
- What the body actually says: verified facts from the
  body only, figures and dates as stated; if the body
  lacks figures or a date, say so explicitly — that weakens
  the flag. No browsing, no outside context.
- Direction if it holds: bullish / bearish / unclear, and
  what would flip the read.
- What could change before open: follow-up filings,
  company response, analyst reaction, macro prints, or a
  fresher version of the same story; Primary's re-check
  list.
- Staleness check: age at next open; likely already priced
  via premarket/after-hours vs genuinely unpriced because
  it broke while the market was closed; primary source vs
  recap of older news.

Primary's pre-open decision is **not** recorded in the
flagged brief. It goes in the separate decision folder
(Ben, Dec 27, 2026, ts 1798401681.010729): whenever Primary
accepts a brief and trades, or rejects it, a templated text
file explaining why is uploaded there, flagged-article
decisions included. The decision-folder templates are QA's
slice (uploaded to Drive, #curation ts 1798425154.522499)
and are a dependency of this protocol, not built by it.

## 4. Partition storage, re-evaluation, overflow

Hold storage is one partition object per sweep, not
per-record hold files: `curated/<date>/<run-id>/partition.jsonl`,
a header plus one line per seen record. Lines carry bucket
(flag / hold / reject, with `hold_overflow` as a distinct
counted reason), record_id, content_hash, source,
published_at, headline, mechanism/rank for flag and hold,
reject reason, collapsed-duplicate pointer to the freshest
survivor, and `supersedes_record_id` where a new or updated
record replaces an earlier one. Flagged briefs stay separate
per-record files as templated; hold entries are pointers
only — no body fetched yet, nothing copied. One Put per
sweep, and the exact-cover partition is auditable from that
single object: counts, false-negative sampling of the
reject bucket, and cap pressure all read off it. Partition
objects are manifests-class and retained; expiry below is
priority-pool expiry, not deletion (body deletion is the
separate protocol in `docs/deletion-protocol-design.md`).

Sweep window is by ingest manifest range, not wall clock:
the partition header carries the first/last manifest id
partitioned, the counts split newly-seen vs carried-forward
(below), and the `unpartitioned_backlog` range (empty when
none). The next sweep starts after the last partitioned
manifest, so a delayed or missed q240 sweep loses nothing —
it partitions a larger accumulated set.

Re-evaluation set: each sweep partitions newly-seen records
**plus** carried-forward unexpired flag/hold, headline-only
for the carried set. Counts split newly-seen vs
carried-forward so exact cover never double-counts across
sweeps. Upgrade hold -> flag is allowed; downgrade of an
unexpired flag/hold to reject on headline re-read is never
allowed. Carried-forward re-evaluation is headline-only, so
a hold whose body would now flag on full read stays hold
until first q60 — upgrade-only is not full re-triage. A new
or updated record about the same event is a separate path
and names the record_id it supersedes. Because the prior
partition is a required input to the next sweep, a missing
or unreadable prior partition is the same fail-loud case as
a missing final sweep (section 5), never silent fresh-only.

Overflow: ranked-below-cap-12 hold candidates land in
reject with the distinct reason `hold_overflow`, counted in
the partition, so the real-weekend measurement shows cap
pressure instead of borderline items silently vanishing
into clear-reject. The same treatment applies when flag
soft-cap overflow pushes hold over 12; re-ranking the
combined pool is by mechanism then freshness, never FIFO
eviction. `hold_overflow` is not clear-reject for audit or
resurrection purposes: these records passed the
plausible-catalyst bar and lost only on cap, so
false-negative sampling stratifies them out of the
clear-reject bucket (otherwise the sample measures cap
pressure, not triage error), and the first market q60 may
pull top-ranked overflow into remaining pool space
(section 5).

## 5. First market run, expiry, failure modes

Flagged plus hold form the first market q60 run's priority
pool. The pool is excluded from that run's fresh count and
never double-counted: the run loads the unexpired
partitions, dedupes flag+hold against fresh by exact
(record_id, content_hash), and fetches hold bodies then as
priority pool. Both pools expire at open plus the first
q60. The same record-id does not resurrect as fresh after
expiry; re-entry is via a new/updated record or an explicit
Primary carry recorded in the decision folder.

`overflow_pull`: the first q60 may pull top-ranked
`hold_overflow` records only to fill total priority-pool
capacity (flag 5 + hold 12 = 17 hypothesis;
flag+hold+overflow_pull <= 17, primary-source major-filing
exceedance excepted). Pulled records are counted as
`overflow_pull` in that q60 run report — a run-report
count, not a bucket rewrite — with their `hold_overflow`
origin named, so pool-capacity accounting foots. They
expire with that run; no resurrection after.

Final-sweep failure: if the pre-open partition is missing
or unreadable at first q60, the run proceeds fresh-only but
fails loud — alert in #ops, the run report names the
unpartitioned manifest range, and those records carry as
explicit unpartitioned backlog (not fresh, not rejected, no
expiry penalty) that the next sweep partitions first.
Silent fresh-only is banned: it would recreate exactly the
backlog this design removes and break the
excluded-from-fresh-count accounting. A second consecutive
missing/unreadable final partition escalates to
#ben-action-items, and the team stops claiming off-hours
coverage until it is fixed.

## 6. Early exit and token budget

Early exit: a sweep (or market q60) with no new records, or
no headline survivors, exits after the count partition —
no body fetch. This is the no-new-survivor-hour case the
q60 ruling called out; it is worth building even though
q30/q15 curation is not the target.

Token budget, measured baseline: a full curation run costs
+30,015 to +36,462 context-estimate, so naive q60 around
the clock is 24 x 30,015 = 720,360 to 24 x 36,462 =
875,088, roughly 0.72-0.88M/day. The off-hours budget is a
target to measure, not a claim: a headline sweep at
<=10k (<=1/3 of a full run). Illustrative arithmetic,
QA-verified: ~7 market runs x ~30k = ~210k, plus 4-6
sweeps x <=10k = 40-60k, total ~250-270k/day vs 720-876k
naive. Two measurement caveats stand: <=10k/sweep is a
target, and a flag-heavy sweep will exceed it — the binding
cap is the flagged count, stated in the run report; and the
~7 market-run count assumes a ~7h market window, so the
run-count basis is stated when measured.

## 7. Dormancy, caps, enablement

While writes are Phase-4-gated there is no durable flag,
hold, or partition home, and this design says so plainly:
no local-only record is treated as durable, and pre-Phase-4
off-hours runs are Ben-authorized tests only, writing
partition and flagged objects only inside a Ben-authorized
write window; otherwise counts live in the cycle report and
hold does not survive the run.

R2 caps stay the settled ones — at most 100 Class A
attempts/run, 80 Put/run, 500 Class B/run, 120s runtime
guard. The design's own footprint is small against them:
one partition Put per sweep plus at most the flagged-brief
Puts (soft cap 5, exceedance stated), hold bodies fetched
only at first q60 inside that run's existing caps. Any
implementation slice states its Class A/B arithmetic
against the caps rather than assuming headroom, and keeps
the kill switch / fail-safe flag design.

Enablement is Ben-gated with Phase 4: design review (this
note) -> dormant implementation -> measured weekend under
Ben-authorized test windows -> recurring off-hours sweeps
only on Ben's explicit go. Nothing in this note enables a
schedule, a sweep, or a write, and merging it enables
nothing.

## 8. Open questions / measure-first list

1. q240 + final sweep vs hourly pre-market: measure
   accumulated weekend/pre-market volume first; adopt
   hourly 04:00-09:30 ET only if the measurement demands
   it.
2. Caps 5 flagged / 12 hold: re-check against a real
   accumulated weekend, including `hold_overflow` pressure
   and `overflow_pull` frequency.
3. Sweep token cost vs the <=10k target, with the
   market-run count basis stated; flag-heavy sweeps
   reported against the flagged-count cap.
4. Decision-folder layout/linkage (QA templates) as the
   pre-open decision home: confirm the flagged brief's
   record-id linkage is sufficient for Primary's decision
   file, without appending the decision to the brief.
