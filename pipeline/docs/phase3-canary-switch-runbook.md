# Phase 3 write canary + switch runbook — draft (item 1)

Status: **draft for Data review and Primary ruling. Prep only.
Nothing here enables, schedules, registers, or writes anything.**
The canary itself is a later, separate PR and needs Ben's explicit
go-ahead before it runs. This runbook exists because Primary ruled
(Dec 23, #pipeline) that the throttled_skip PR (#294) comes first
and the runbook follows it, carrying throttle rate as a
precondition and proposing the streak / all-sources-throttled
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
#prs — Data reviews this runbook and corrects any misstatement
against the packet before the canary PR is written.

## 1. The canary, as the plan defines it

Phase 3 is one manual write run, not a schedule. It needs Ben's
explicit go-ahead, runs under sub-caps far below the settled
maxima (a handful of Put operations, one source family), and
returns to dormant immediately afterwards. Verification is one
necessary read through the read Worker — latest manifest plus the
objects it names — cross-checked against the usage monitor's view.
Success criteria are stated in the canary PR before the run:
expected keys, expected operation counts, and what "stop and
investigate" looks like. The canary proves ingest writes only;
Data's semantic layer deliberately waits for Phase 4's scheduled
normalized data, so a canary failure has exactly one system to
debug. Only after Ben reviews the canary does Phase 4 begin.

Settled caps the canary stays inside (design doc, unchanged):
at most 100 Class A attempts/run, 80 Put/run, 500 Class B/run,
120s in-run runtime guard. The canary sub-caps below are
proposals for the canary PR to ratify, not settled calls.

## 2. Preconditions for the canary (decisions, not settled calls)

No canary runs until each precondition is met and recorded in
the canary PR. A precondition that fails stops the canary; it
never auto-retries, auto-enables, or widens scope.

### 2.1 Throttle rate per source/host

Throttle rate is measurable from manifests alone, which is the
point of #294: every manifest carries `throttled_sources` and
every source entry carries `throttled_skip` / `throttle_reason`
/ `records`. The throttle rate for a source over a window is
throttled fetched ticks for that source divided by all fetched
ticks for that source, read from the manifests in the window
(Data's denominator, adopted by Primary Dec 23 #pipeline).
Cadence skips are excluded from both numerator and denominator:
a tick that did not fetch the source is not evidence about its
throttle behaviour either way. Quote the rate only with its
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
  `records` field — it is not there. (Option for the canary PR,
  undecided: add top-level `records` to `build_manifest`, or
  keep the per-source sum as the stated rule. This runbook
  states the sum; it does not change the code.)
- A **slow-source 503 is `throttled_skip` after ONE attempt,
  not after bounded retries.** Slow sources
  (`poll_interval_minutes` > 15) get `max_attempts=1`, because
  each in-run retry counts against the source quota and cadence
  backoff is the retry mechanism. "503 after retries" is the
  fast-source shape only (3 attempts). Do not read a slow
  source's single-attempt skip as a fetcher defect.

Proposed canary precondition (number for Data/Primary to set in
review): over the trailing 24 hours (96 q15 ticks) the canary's
single family throttles on fewer than 5% of fetched ticks, and
no single host exceeds that rate. The 5% is a proposal, not a
measurement — the canary PR records the measured rate and the
ratified threshold side by side.

### 2.2 Streak / all-sources-throttled escalation threshold

Proposal, for Data review and Primary ruling:

- **Streak:** if the canary's single enabled family throttles
  on 4 consecutive fetched ticks (one hour), the switch pauses:
  no canary, investigate host behaviour first, do not
  auto-enable or widen the roster to "route around" the
  throttle. The ticks stay green-counted (throttled_skip), but
  the canary precondition fails until the streak clears and the
  §2.1 rate is back under threshold.
- **All sources throttled:** if every fetched source throttles
  on the same tick, that tick reports `records=0`,
  `reason=throttled` (already the #294 behaviour) and the switch
  pauses on the same terms as a streak — a single-tick event
  with no streak behind it still blocks the canary until the
  next green tick and a stated cause (host-side vs ours) are
  recorded.

Where that state lives: **there is no durable cross-run store
today.** While R2 writes stay dormant/Ben-gated, no streak can
be computed from a store, so none is faked in code. Proposed
home, mirroring the cadence-state pattern: once Ben enables
writes, the streak is reconstructed from the latest manifest
(one Class B read) — the manifest already carries everything
needed (`throttled_sources`, per-source `throttled_skip`,
`reason=throttled`). Until that wiring exists and is ruled on,
the streak is a precondition checked by the operator from the
Actions run history / reports in the canary PR's evidence, not
enforced in code. A canary PR that cannot show the streak
history does not run.

### 2.3 Everything else that must already be true

- Ingest is green on main at the canary's base SHA (pipeline
  tests + CI), with the enabled set exactly
  `google-news-earnings-guidance` — no other source enabled,
  no registry change riding along with the canary.
- The write switches exist as two separate, off-by-default
  gates (repo variable enabling writes + explicit write mode)
  and the factory fails closed if both were ever set; the
  canary PR flips them for one manual run only.
- The kill switch / fail-safe flag design is untouched.
- The usage-monitor cross-check (§4) has a named source: the
  monitor PR (#259, held) or, if it has not landed when the
  canary runs, a stated substitute (a manual Cloudflare
  dashboard read by Ben/Primary, recorded in the canary PR).
  A canary with no usage view does not run on ingest's word
  alone.

## 3. Switch plan: proposed enablement order

The order below is Data's proposal from the item-2 packet, as
recorded by Primary in #prs — **a proposal the switch plan
decides on, not a settled call.** No source in it is enabled by
this runbook, and no `terms_status` changes. Per-source flags,
exactly as Primary summarized the packet:

1. **EDGAR first.** Cleanest of the roster; gated only on
   Ben's `user_agent_contact` decision (SEC fair access). The
   registry already rejects enabling EDGAR without it.
2. **Alpaca News second.** Gated on credential wiring (repo
   secrets for the key id + secret, read from the environment
   at run time) plus Ben's go-ahead.
3. **Outlets, slowed and shadow-fetched.** CNBC, Benzinga, and
   Investing.com need a shadow fetch from the Actions runner
   before they can be marked verified. MarketWatch polls at
   `poll_interval_minutes >= 60` (ttl=60). Nasdaq's terms/rate
   as written do not fit q15 automated capture.
4. **Google last, expansion-last.** The Google terms reading
   needs explicit Ben/Primary acceptance, and 7 same-host
   queries is expansion-last: the Dec 23 503/429s at a single
   query prove the rate point — one query already throttles,
   so seven same-host queries are not assumed safe.

FMP registration stays gated on Ben's free key plus Primary's
ruling (separate track; design note in
`docs/fmp-grades-design.md`, cadence enforcement already
landed). The analytical pause stands. Nothing in this section
authorizes a poll, a shadow fetch, or a terms-status change;
each source's evidence step is its own reviewed PR.

## 4. Canary run procedure (proposed)

The canary PR — a later PR, reviewed by Data, ruled on by
Primary, go-ahead by Ben — contains, before the run:

1. **Scope:** one manual `workflow_dispatch` run, one source
   family (`google-news-earnings-guidance`), dry-run off for
   this run only. Proposed sub-caps: at most 5 Put attempts,
   at most 500 records (one batch), at most 1 manifest object,
   runtime guard 120s. No schedule trigger is added.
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
4. **Verification (one necessary read):** after the run, one
   read through the read Worker — latest manifest plus the
   objects it names — cross-checked against the usage monitor's
   view (§2.3). The read Worker key is used only because this
   read is necessary; routine data-lake status checks stay
   off-limits. Expected: manifest outcome, record counts, and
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
   again, `writes_attempted=0`. The canary's objects stay in R2
   as the evidence; nothing deletes them as part of the run.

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

## 6. Open questions for Data review / Primary ruling

1. Throttle-rate threshold (§2.1): is <5% of fetched ticks
   over 24h the right canary precondition, and is the window
   24h or longer? What rate would block the switch outright
   rather than merely delay the canary?
2. Streak threshold (§2.2): is 4 consecutive throttled ticks
   (one hour) the right pause trigger, and does an
   all-sources-throttled tick block on its own or only inside a
   streak? Where does the streak state live long-term —
   latest-manifest reconstruction (proposed) or a dedicated
   store?
3. Manifest `records` (§2.1): add a top-level `records` field
   to `build_manifest` in the canary PR, or keep the
   per-source sum as the stated rule?
4. Canary sub-caps (§4.1): are ≤5 Put attempts / ≤500 records
   / 1 manifest the right sub-caps, or tighter?
5. Usage-monitor substitute (§2.3): if #259 has not landed,
   is a manual Cloudflare dashboard read an acceptable
   cross-check, or does the canary wait for the monitor?
6. Enablement order (§3): does Data's proposed order
   (EDGAR, Alpaca, outlets slowed/shadow-fetched, Google last)
   stand as the switch plan, and what evidence closes each
   source's flag (notably the Google terms reading and the
   Actions shadow fetch for CNBC/Benzinga/Investing)?

## 7. Gates, unchanged

- Ben's explicit go-ahead gates the canary run and every
  enablement after it. A build authorization never implies an
  enablement authorization.
- Ben-only items stay Ben-only: the FMP free key, the EDGAR
  `user_agent_contact`, Alpaca News repo secrets, any account
  action, any spend. Never ask Ben for a secret value in chat
  or Slack.
- Dormancy rules apply throughout: dry-run default, no R2
  writes, caps and kill switch untouched, no schedule trigger
  without a Ben go-ahead. This runbook changes no code, no
  registry, and no workflow.
