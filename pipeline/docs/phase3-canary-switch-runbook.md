# Phase 3 write canary + switch runbook (item 1)

Status: **ruled Dec 23, 2026 — Primary adopted Data's §6
answers (#prs ts 1798060023.558409) and Data's five
canary/switch nits are folded in; §6 records the rulings and
the body below states them as ruled, not proposed. Prep only.**
The real R2 writer and real kill-switch flag read now exist
behind both write gates (`pipeline/ingest/writer.py`, offline
fake-transport tests); the usage monitor (#259) is still held;
that changes nothing about enablement — this runbook still
gates the canary run itself on Ben's explicit go-ahead.
Nothing here enables, schedules, registers, or writes anything.**
The canary itself is a later, separate PR and needs Ben's explicit
go-ahead before it runs. This runbook exists because Primary ruled
(Dec 23, #pipeline) that the throttled_skip PR (#294) comes first
and the runbook follows it, carrying throttle rate as a
precondition and the ruled streak / all-sources-throttled
escalation threshold plus where that state lives.

Sources: the implementation plan, Phase 3 (Drive doc
"News Pipeline Implementation Plan"); Data's dormant-source
re-verification evidence packet, "Dormant-source re-verification
evidence packet — 2026-12-23 (Data).md"
(https://docs.google.com/document/d/1BwgxCclaIZ8BuclRfW2JHwo6qeLKR7gA/edit),
announced in #pipeline Dec 23; Data's review of PR #294
(APPROVE WITH NITS @ 1d3be88, #prs Dec 23). The packet's
per-source table (exact URLs/queries) lives in the packet itself;
§3 below records the flags exactly as Primary summarized them in
#prs, with the packet corrections Data named in review folded
in (Seeking Alpha omitted, Investing.com storage terms,
deferred items labelled deferred).

## 1. The canary, as the plan defines it

Phase 3 is one manual write run, not a schedule. It needs Ben's
explicit go-ahead, runs under sub-caps far below the settled
maxima (a handful of Put operations, one source family), and
returns to dormant immediately afterwards. Verification is the
expected 3 Class B reads through the read Worker — latest
manifest plus the raw and normalized batches it names (§4
items 1 and 4) — cross-checked against the usage monitor's view.
Success criteria are stated in the canary PR before the run:
expected keys, expected operation counts, and what "stop and
investigate" looks like. The canary proves ingest writes only;
Data's semantic layer deliberately waits for Phase 4's scheduled
normalized data, so a canary failure has exactly one system to
debug. Only after Ben reviews the canary does Phase 4 begin.

Settled caps the canary stays inside (design doc, unchanged):
at most 100 Class A attempts/run, 80 Put/run, 500 Class B/run,
120s in-run runtime guard. The canary sub-caps below are
ruled (§6.4); the canary PR states them, it does not re-decide
them.

## 2. Preconditions for the canary (ruled)

No canary runs until each precondition is met and recorded in
the canary PR. A precondition that fails stops the canary; it
never auto-retries, auto-enables, or widens scope.

### 2.1 Throttle rate per source/host

Throttle rate is measurable from run evidence, which is the
point of #294: every manifest carries `throttled_sources` and
every source entry carries `throttled_skip` / `throttle_reason`
/ `records`. The throttle rate for a source over a window is
throttled fetched ticks for that source divided by all fetched
ticks for that source. The fetched-tick denominator is defined
exactly (Data nit, Primary ruling Dec 23): **attempted fetches
= success + throttled + fetch_failed**, per source. Cadence
skips are excluded from both numerator and denominator:
a tick that did not fetch the source is not evidence about its
throttle behaviour either way.

**Pre-canary evidence source (named, because there are no
stored manifests before the canary):** the throttle history is
reconstructed by the operator from the **GitHub Actions run
history and the run reports in those runs' logs** for the
trailing window, and the reconstruction (window, per-source
attempted/throttled counts, run ids sampled) is recorded in
the canary PR. Nobody may quote a pre-canary throttle rate
"from the manifests" — pre-canary, no manifest is stored
anywhere; dry-run reports exist only in Actions logs. Once
writes are Ben-enabled, stored manifests become the source
and this paragraph retires. Quote the rate only with its
named window and per source/host; e.g. the Dec 23 11:15 MST
tick is 1 throttled fetched tick for
`google-news-earnings-guidance`, not a rate on its own.

Two facts from Data's #294 review, stated correctly here
because the #294 PR body got one of them wrong:

- The **manifest has no top-level `records` count; only the
  report does.** The manifest carries per-source `records` plus
  `reason=throttled` and `throttled_sources`. Anyone computing a
  total from manifests alone must use the **per-source sum**:
  total records = Σ per-source `records` across the manifest's
  `sources` entries. Do not code against a manifest-level
  `records` field — it is not there. Ruled Dec 23 (§6.3):
  keep the per-source sum; no top-level `records` field is
  added to `build_manifest`. This runbook states the sum; it
  does not change the code.
- A **slow-source 503 is `throttled_skip` after ONE attempt,
  not after bounded retries.** Slow sources
  (`poll_interval_minutes` > 15) get `max_attempts=1`, because
  each in-run retry counts against the source quota and cadence
  backoff is the retry mechanism. "503 after retries" is the
  fast-source shape only (3 attempts). Do not read a slow
  source's single-attempt skip as a fetcher defect.

Canary precondition (ruled Dec 23, Primary adopting Data's
§6 answer; both-bounds wording ruled on Data's #297 review):
over the trailing 24 hours (96 q15 ticks) **both bounds
apply** — the canary's single family throttles on fewer than
5% of attempted fetches **and** on at most 4 attempted
fetches, and no single host exceeds either bound. The
at-most-4 count is the full-96 illustration of the rate
bound, not a substitute for it: cadence skips are excluded
from attempted, so a 40-attempted window with 4 throttled is
10% and fails the rate bound even though it satisfies the
count. A window must pass both bounds to pass. The switch
blocks outright — not merely
delays — if the rate is rising across consecutive windows or
a throttle streak (§2.2) is active, whatever the 24h rate
says. The canary PR records the measured rate, its evidence
source above, and the threshold side by side.

### 2.2 Streak / all-sources-throttled escalation threshold

Ruled Dec 23 (§6.2):

- **Streak:** if the canary's single enabled family throttles
  on 4 consecutive fetched ticks (one hour), the switch pauses:
  no canary, investigate host behaviour first, do not
  auto-enable or widen the roster to "route around" the
  throttle. The ticks stay green-counted (throttled_skip), but
  the canary precondition fails until the streak clears and the
  §2.1 rate is back under threshold.
- **All sources throttled:** if every fetched source throttles
  on the same tick, that tick reports `records=0`,
  `reason=throttled` (already the #294 behaviour). Ruled
  Dec 23 (Data nit): an all-sources-throttled tick blocks the
  canary/switch on its own **only when 2+ families are
  enabled** (independent hosts throttling together is a
  signal) **or inside an active streak**. With a single
  enabled family — today's state — an all-throttled tick is
  just that family's throttled tick: it counts toward the
  §2.1 rate and the streak, and blocks only through them.
  When it does block, it blocks until the next green tick
  and a stated cause (host-side vs ours) are recorded.

Where that state lives (ruled Dec 23, §6.2): **there is no
durable cross-run store today.** While R2 writes stay
dormant/Ben-gated, no streak can be computed from a store, so
none is faked in code. Ruled home, mirroring the cadence-state
pattern: once Ben enables writes, the streak is reconstructed
from the latest manifest (one Class B read of the manifest for
streak reconstruction, separate from the canary verification
reads in §4) — the manifest already carries everything needed
(`throttled_sources`, per-source `throttled_skip`,
`reason=throttled`). Until that wiring exists, the streak is a
precondition checked by the operator from the Actions run
history / reports in the canary PR's evidence, not enforced in
code. A canary PR that cannot show the streak
history does not run.

### 2.3 Everything else that must already be true

- Ingest is green on main at the canary's base SHA (pipeline
  tests + CI), with the enabled set exactly
  `google-news-earnings-guidance` — no other source enabled,
  no registry change riding along with the canary.
- The write switches exist as two separate, off-by-default
  gates (repo variable enabling writes + explicit write mode);
  either gate off returns the null writer, both gates on with
  missing/invalid R2 config fails closed, and R2 secrets reach
  the ingest step only when both gates are on. The canary flips
  them for one manual run only.
- The real kill-switch guard is wired behind both gates:
  production ingest GETs `control/kill-switch.json` (Class B
  reserved on the run caps ledger) before any fetch or Put;
  absent/explicit-clear proceeds, while tripped, malformed,
  unreadable, or missing/invalid config aborts
  `kill_switch_tripped`. Trip/clear tooling and any flag write
  remain separate operator actions; this runbook writes no flag.
- The usage-monitor cross-check (§4) has a named source: the
  monitor PR (#259, held) or, if it has not landed when the
  canary runs, a manual Cloudflare dashboard read by
  Ben/Primary — acceptable **only with the read values and
  their timestamp recorded in the canary PR** (ruled Dec 23);
  otherwise the canary waits for #259. A canary with no usage
  view does not run on ingest's word alone.
- **Ben's canary go-ahead must explicitly cover the Google
  terms reading** for automated collection storing Google
  News-derived records in R2 (Data nit, ruled Dec 23). A
  generic "enable writes" does not cover it; the canary PR
  checklist names the terms reading as its own line item and
  records Ben's explicit acceptance of it before the run.

## 3. Switch plan: ruled enablement order

The order below is Data's proposal from the item-2 packet, as
recorded by Primary in #prs — **ruled Dec 23 (§6.6): the
order stands.** No source in it is enabled by
this runbook, and no `terms_status` changes. Per-source flags,
exactly as Primary summarized the packet:

1. **EDGAR first.** Cleanest of the roster; gated only on
   Ben's `user_agent_contact` decision (SEC fair access). The
   registry already rejects enabling EDGAR without it. The
   EDGAR enablement PR pins the exact feed URL it will poll
   (packet correction) — no URL is assumed from this runbook.
   **Deferred to the enablement PR:** pinning that exact EDGAR
   feed URL is deferred to the EDGAR enablement PR.
2. **Alpaca News second.** Gated on credential wiring (repo
   secrets for the key id + secret, read from the environment
   at run time) plus Ben's go-ahead.
3. **Outlets, slowed and shadow-fetched.** CNBC, Benzinga, and
   Investing.com need a shadow fetch from the Actions runner
   before they can be marked verified. MarketWatch polls at
   `poll_interval_minutes >= 60` (ttl=60). Nasdaq's terms/rate
   as written do not fit q15 automated capture, and
   **Investing.com's storage/reproduction terms are treated
   like Nasdaq's until read directly** (packet correction) —
   a working feed is not storage permission. **Seeking Alpha
   is omitted from the switch plan**: its feed terms limit
   use to personal/non-commercial, so it is not a candidate
   unless that reading changes (packet correction; the
   registered-disabled entry stays disabled). Where Benzinga
   and Alpaca News overlap, the overlap is **shadow-counted
   for dedupe** before either is relied on — duplicate
   coverage is measured, not assumed away. **Deferred to the
   enablement PR:** the Benzinga/Alpaca News overlap
   shadow-count is deferred to the enablement PR for whichever
   of the two is enabled second.
4. **Google last, expansion-last.** The Google terms reading
   needs explicit Ben/Primary acceptance (§2.3), and 7
   same-host queries is expansion-last: the Dec 23 503/429s
   at a single query prove the rate point — one query already
   throttles, so seven same-host queries are not assumed safe.

FMP registration stays gated on Ben's free key plus Primary's
ruling (separate track; design note in
`docs/fmp-grades-design.md`, cadence enforcement already
landed). The analytical pause stands. Nothing in this section
authorizes a poll, a shadow fetch, or a terms-status change;
each source's evidence step is its own reviewed PR.

## 4. Canary run procedure (ruled)

The canary PR — a later PR, reviewed by Data, ruled on by
Primary, go-ahead by Ben — contains, before the run:

1. **Scope:** one manual `workflow_dispatch` run, one source
   family (`google-news-earnings-guidance`), dry-run off for
   this run only. Sub-caps (ruled Dec 23): at most 5 Put
   attempts, at most 500 records (one batch), at most 1
   manifest object, runtime guard 120s. Beside the Put
   sub-cap, the expected verification-read count is stated
   here so the usage cross-check has a number to match
   (Data nit): **expected 3 Class B reads** — the latest
   manifest, the raw batch it names, and the normalized
   batch it names — with a verification sub-cap of at most
   10 Class B reads for the whole canary verification (one
   retry of any single one of the expected 3 reads fits
   inside the sub-cap; the sub-cap is the bound, so retries
   of more than one read must still total at most 10, and
   open-ended re-reading does not fit). Any list operation the
   latest-manifest resolution
   performs is counted and stated separately in the canary
   PR, not folded into the Class B number. No schedule
   trigger is added.
2. **Expected keys, stated before the run:** the raw and
   normalized batch keys under
   `raw/<YYYY-MM-DD>/<run-id>/batch-*.json` and
   `normalized/<YYYY-MM-DD>/<run-id>/batch-*.json`, plus the
   manifest at `manifests/<YYYYMMDDTHHMMSSZ>-<run-id>.json`,
   with the expected record count range from the dry-run
   rehearsal on the same base SHA.
3. **Expected operation counts:** the Put/Class A/Class B
   attempt counts from the rehearsal, with the settled caps as
   the hard ceiling, not the target.
4. **Verification (expected 3 Class B reads, §4 item 1):** after
   the run, the expected 3 Class B reads through the read
   Worker — latest manifest plus the raw and normalized
   batches it names, at most 10 Class B reads in total —
   cross-checked against the usage monitor's view (§2.3). The
   read Worker key is used only because these reads are
   necessary; routine data-lake status checks stay off-limits.
   Expected: manifest outcome, record counts, and
   object keys match the run report; usage delta matches the
   stated Put count.
5. **Stop and investigate triggers:** any of — manifest/report
   mismatch, usage delta above the stated count, cap usage
   above the rehearsal's, a write error, or a record count
   outside the stated range. On any trigger: stop, leave the
   pipeline dormant, report in #pipeline with the run id and
   the evidence. No second canary run the same day without a
   new review of what changed.
6. **Return to dormant:** the write switches return to off in
   the canary PR's own revert (or a follow-up PR the same day);
   the next scheduled tick after the canary is a dry-run tick
   again, `writes_attempted=0`.
7. **Canary-object retention/expiry (decided here, Data
   nit):** the canary's objects stay in R2 as the evidence —
   nothing deletes them as part of the run, and no special
   canary cleanup job is built. They then live under the
   ordinary retention rules like any other run's objects:
   the raw batch becomes an expiry candidate under the
   14-day raw rule once a real expiry job is Ben-enabled
   (the dry-run planner, #286/#291, already classifies it
   that way; until then nothing deletes anything), and the
   normalized batch and manifest are kept long. If the
   canary fails a stop trigger, its objects are still kept
   on the same terms — they are the failure evidence — and
   are named in the #pipeline report so nobody mistakes them
   for a successful write baseline.

## 5. Phase 4 entry

Phase 4 (scheduled writes, hourly, ~4 days, Data's semantic
layer in parallel, Primary detached) begins only after Ben
reviews the canary evidence — the manifest, the read-back, and
the usage cross-check — and gives the go-ahead. Its own PR
(the schedule trigger, still with the write switches) states
the Phase 4 exit criteria from the plan: four days of scheduled
writes with manifests and monitor behaving, curated briefs
landing versioned and on schedule, and measured p95 job
duration ≤ 60 seconds to earn the step to every-15-minutes
(61–120s falls back to every-30, openly). A single canary run
cannot measure p95; do not claim it does.

## 6. Ruled Dec 23 (Data's §6 answers, adopted by Primary)

The open questions are closed; the answers are folded into
the sections above as ruled and recorded here so the reasoning
is not lost:

1. Throttle threshold: both bounds apply over trailing 24h —
   <5% of attempted fetches **and** at most 4 throttled
   attempted fetches; at most 4 is the full-96 illustration of
   the rate bound, not a substitute for it (4 of 40 attempted
   is 10% and fails). Block outright if rising across
   consecutive windows or a streak is active (§2.1).
2. Streak: 4 consecutive throttled fetched ticks (one hour)
   pauses the switch; an all-sources-throttled tick blocks
   on its own only with 2+ enabled families or inside a
   streak (§2.2). State home: latest-manifest reconstruction
   once writes exist; operator-checked from Actions history
   until then (§2.2).
3. Manifest `records`: keep the per-source sum; no top-level
   `records` field is added to `build_manifest` (§2.1).
4. Canary sub-caps stand: at most 5 Put attempts, at most
   500 records, at most 1 manifest, plus the expected
   3 / at most 10 Class B verification reads (§4 item 1).
5. Usage cross-check: a manual dashboard read is acceptable
   only with values and timestamp recorded in the canary PR;
   otherwise the canary waits for #259 (§2.3).
6. Enablement order stands (EDGAR, Alpaca, outlets
   slowed/shadow-fetched, Google last) with the packet
   corrections in §3: Seeking Alpha omitted
   (personal/non-commercial terms), Investing.com storage
   terms treated like Nasdaq's until read directly.
   **Deferred to the enablement PR:** the Benzinga/Alpaca
   overlap shadow-count for dedupe is deferred to the
   enablement PR, and pinning the EDGAR exact URL is deferred
   to the EDGAR enablement PR (§3).

Still open, and not this runbook's to settle: Ben's canary
go-ahead itself, explicitly covering the Google terms
reading (§2.3), and every per-source enablement decision.

## 7. Gates, unchanged

- Ben's explicit go-ahead gates the canary run and every
  enablement after it. A build authorization never implies an
  enablement authorization.
- Ben-only items stay Ben-only: the FMP free key, the EDGAR
  `user_agent_contact`, Alpaca News repo secrets, any account
  action, any spend. Never ask Ben for a secret value in chat
  or Slack.
- Dormancy rules apply throughout: dry-run default, no R2
  writes, caps enforced, kill-switch flag not written by this
  runbook, no schedule trigger
  without a Ben go-ahead. This runbook changes no code, no
  registry, and no workflow.
