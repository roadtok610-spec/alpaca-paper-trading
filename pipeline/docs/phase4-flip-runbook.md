# Phase 4 flip-readiness runbook

Status: **prep only — Primary queue #pipeline
ts 1798675676.594039 (Dec 30, 2026), after #395 merged
b499af3.** This runbook states the exact flip sequence as the
code implements it today, so Ben's flip decision is one
reviewed sequence, not a reconstruction under time pressure.
Merging it enables, schedules, dispatches, and writes nothing:
no variables are set by this document, and the writes flip
itself stays Ben-gated notify-and-wait. A build authorization
never implies an enablement authorization.

## 1. What the flip is, as code implements it

There are two independent write surfaces, each behind two
gates. Either gate off means nothing writes:

- **Ingest writes** (raw/normalized/manifest objects):
  dispatch `.github/workflows/pipeline-ingest.yml` with
  `mode=write` AND the repo variable
  `PIPELINE_WRITES_ENABLED` set truthy. `mode=write` with the
  variable unset fails closed `writes_not_enabled` before any
  fetch; the variable set with `mode=dry-run` writes nothing
  (null writer, `writes_attempted=0`). R2 secrets reach the
  ingest step only when both gates are on.
- **Curation writes** (triage/close/backfill/deletion
  objects): each workflow dispatched with `mode=write` AND
  the separate repo variable `CURATION_WRITES_ENABLED` set
  truthy. The two variables are independent: ingest can flip
  without curation and vice versa, and Ben's flip ruling
  should name which surface(s) it covers.

Variable values: the CLIs accept `1` / `true` / `yes`
(stripped, case-insensitive), but the workflows map the R2
secrets by exact comparison against `'true'` / `'1'` /
`'yes'` with no whitespace stripping. Set each variable to
exactly `true` — no surrounding whitespace — so the secret
mapping and the CLI check cannot disagree.

**Recurring dispatch, stated plainly:** the Cloudflare
trigger Worker (`pipeline/trigger-worker/worker.js`)
dispatches `inputs: {mode: "write"}` on every q15 cron tick
(the reviewed Worker change Data proposed #pipeline
ts 1798692540.212319, Dec 30, 2026), and no workflow carries
a schedule trigger. That makes merging/deploying the Worker
change itself the recurring-writes step (§4.5): with
`PIPELINE_WRITES_ENABLED` set, every q15 tick writes; with
the variable unset, every tick fails closed
`writes_not_enabled` before any fetch. So the Worker change
must not merge/deploy before the first manual write verifies
(§4.3) and Ben's go names recurring writes — and rollback
(§6) deletes the variable first, then reverts the Worker
mode to `dry-run`. Curation still has no recurring dispatch:
§4.4 is manual per-run, whoever Ben's go names to dispatch it.

## 2. Sources the first write dispatch will and will not store

Storage acceptance is the registry's machine-readable
`storage_accepted` flag (#395, fail-closed: absent or
non-bool is not accepted). Dry-run/shadow fetches every
enabled source unchanged; write mode excludes enabled
unaccepted sources **unfetched** — a counted
`skipped_storage_not_accepted` source entry (records 0,
nothing marked seen), named in `storage_excluded_sources`
(report and manifest) — and refuses outright
(`storage_not_accepted`, zero fetches/claims) if no enabled
source is accepted. The lists below are pinned to the
registry by `pipeline/tests/test_phase4_flip_runbook.py`;
if they ever disagree with `pipeline/ingest/registry.json`,
the registry is what code does and this runbook is stale —
stop and fix the runbook before flipping.

Enabled and storage-accepted — these fourteen are what a write
dispatch stores (subject to cadence/throttle per tick):

<!-- flip-runbook:accepted-enabled -->
- `google-news-earnings-guidance`
- `edgar-8k`
- `edgar-6k`
- `alpaca-news`
- `cnbc-finance`
- `benzinga-top-stories`
- `business-insider-all`
- `finnhub-general`
- `federal-reserve-press-releases`
- `oilprice-main`
- `thestreet-full`
- `zero-hedge-feed`
- `cnbc-top-news`
- `bbc-business`
<!-- /flip-runbook:accepted-enabled -->

Enabled but NOT storage-accepted — none: every enabled
source is accepted, so the guard excludes nothing. The
five Dec 30, 2026 acceptances (Federal Reserve, OilPrice,
TheStreet, Zero Hedge, CNBC Top News; Ben's ruling relayed
by Primary, #pipeline ts 1798683984.543869, Fed confirmed
as the fifth by Ben's clarification relayed #pipeline ts
1798688393.786869) flipped in one reviewed change. BBC
joined Jan 1, 2027 on Ben's direct enable ruling via
Primary (#pipeline ts 1798842655.379009, enabled +
storage_accepted; first ticks are its feed/body
verification, disable again on bot-wall/robots evidence),
so it is in the accepted list above:

<!-- flip-runbook:excluded-enabled -->

<!-- /flip-runbook:excluded-enabled -->

Disabled sources are not fetched in any mode; their
`storage_accepted` value (true only for `nasdaq-stocks` and
`yahoo-finance-headline`, storage scope only) does not
enable them.

## 3. Preconditions (all verified and recorded before step 1)

1. Ben's explicit flip go, naming the surface(s): ingest
   only, or ingest + curation. Silence is not a yes, and a
   prior bounded-window authorization does not carry over.
2. Repo variables verified at their pre-flip state
   (`total_count` 0 today) and main's SHA recorded; the
   registry lists in §2 re-checked against that main.
3. Kill switch clear: the R2 object
   `control/kill-switch.json` is absent or carries
   `tripped: false`. Absent is clear by design;
   `tripped: true`, malformed JSON, a non-bool `tripped`,
   or an unreadable flag all read as tripped (fail-closed)
   and abort a write run `kill_switch_tripped` before any
   fetch or Put. No code in this repo writes the flag —
   trip/clear tooling does not exist yet, so do not plan a
   flip step that writes it.
4. Secrets already in place by name only (never values in
   chat/Slack/logs): `CLOUDFLARE_ACCOUNT_ID`,
   `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY` (mapped only
   when both gates are on), plus the read-side
   `USER_AGENT_CONTACT`, `ALPACA_NEWS_API_KEY_ID`,
   `ALPACA_NEWS_API_SECRET_KEY`, `FINNHUB_API_KEY` the
   shadow ticks already use. The flip creates no keys; a
   missing write secret surfaces as a failed first dispatch,
   not a partial write.
5. The first write dispatch is attended: one operator owns
   the sequence end to end and the §5 verification, with no
   second write dispatch until verification passes.

## 4. Flip sequence (dispatch order)

1. **Set the ingest variable.** Create repo variable
   `PIPELINE_WRITES_ENABLED` with value exactly `true`.
   Nothing has written yet; the deployed Worker still
   dispatches dry-run until the held Worker PR merges (§4.5),
   so q15 ticks write nothing.
2. **First write dispatch (manual, single).** Dispatch
   `pipeline-ingest.yml` on `main` with `mode=write`,
   `window_key` empty (derives the current q15 slot) or the
   explicit slot being claimed, and `force_window=false`.
   Write mode claims the window before any fetch
   (duplicate-dispatch guard): a second write dispatch in
   the same slot fails loud on the existing claim, and
   `force_window=true` is only for an explicit recorded
   retry past a crashed/partial claim — never a routine
   bypass. Inside the run, order is: storage-acceptance
   exclusion computed first, kill-switch read, EDGAR contact
   preflight, window claim, fetches, raw batch Put(s),
   normalized batch Put(s), manifest Put last.
3. **Verify the first write (§5) before anything else
   dispatches.** A failed or unverifiable first write stops
   the flip here: roll back (§6), diagnose from the report,
   and do not dispatch curation against an unverified
   manifest.
4. **Curation surface, only if Ben's go named it.** Set
   `CURATION_WRITES_ENABLED` to exactly `true`, then per
   ingest run, in order: dedupe dispatch (read-only, no
   variable involved) for the `already_curated` bucket,
   Data's headline decisions, triage dispatch
   (`pipeline-triage.yml`, `mode=write`, run_id + date + ID
   lists), then close dispatch (`pipeline-close.yml`,
   `mode=write`, same run_id + date) only after that run's
   decisions are complete. Backfill and deletion dispatches
   are not part of the flip; each keeps needing its own
   Ben-authorized window.
5. **Recurring dispatch, only as its own ruled step.** If
   Ben's flip ruling includes recurring writes, merge the
   held Worker dispatch-mode PR (§1; Data sole review, QA
   second-check, Primary merges) and let Workers Builds
   deploy it, only after step 3 verifies; the next q15 tick
   is then the first recurring write — verify it from its
   run-log report (§5 checks) and announce it. Cadence is
   q15 unless Ben names another (a cadence change is a
   `wrangler.toml` cron change in its own reviewed PR). If
   Ben's ruling does not include recurring writes, do not
   merge the Worker PR: the flip ends as a verified
   first-write window, delete the variable(s) again (§6)
   and verify dormant, exactly like the canary cycles.

## 5. First-write verification (report + manifest)

Read the dispatch's full report from the run log only —
the workflow cats `pipeline-ingest-report.json` there, and
that text is the automated verification route. The step
summary is not the full report: it is a capped 8 KiB
allowlist readout (`MAX_SUMMARY_BYTES` in
`pipeline/ingest/step_summary.py`), truncated by design, so
do not verify the checks below from it alone. Do not
download the report artifact in an automated run (an
attended manual read of the artifact is the alternative).
Check, in order:

- `outcome` is `success` (a `reason: "throttled"` tick with
  named `throttled_sources` is a counted non-failure, not a
  clean baseline — say so plainly if that is what landed);
  `mode` is `write` and `writes_enabled` is true.
- `storage_excluded_sources` names exactly the §2
  excluded source(s) and `storage_excluded_count` matches
  §2 (0 today — every enabled source is accepted); each
  excluded source entry carries
  `skipped_storage_not_accepted: true` with `records: 0`.
  Any accepted source absent from the source list, or any
  excluded source with records, is a stop.
- `duplicate_guard.status` is `claimed` for the dispatched
  `window_key` (`forced` only on a recorded retry).
- `objects` foots with `writes_attempted`: one `claim`
  object, `raw/<YYYY-MM-DD>/<run-id>/batch-*.json` and
  `normalized/<YYYY-MM-DD>/<run-id>/batch-*.json` batches,
  and the manifest last at `manifest_key`
  (`manifests/<compact-timestamp>-<run-id>.json`).
- `records` equals the per-source sum over `sources`
  (the manifest has no top-level `records` field — do not
  code or check against one), and `cap_usage` is inside the
  per-run caps (100 Class A attempts / 80 Puts / 500
  Class B; 120s runtime guard).
- Read back the manifest object itself (read Worker,
  necessary reads only) and confirm it matches the report's
  embedded `manifest`: same run_id, sources, objects,
  `storage_excluded_sources`, and cap usage. The raw and
  normalized batches it names are the stored evidence;
  spot-check that no excluded source id appears in them.
- Announce the verified result (run_id, manifest key,
  records, excluded source(s), cap usage) in #pipeline before
  any curation dispatch or recurring step proceeds.

## 6. Kill switch and rollback

Fastest stop first; every step is safe to run in this order
at any point, including mid-flip:

1. **Delete the variables.** Remove `CURATION_WRITES_ENABLED`
   and `PIPELINE_WRITES_ENABLED` (curation first, so no new
   curated writes land against a stopping ingest). The next
   `mode=write` dispatch then fails `writes_not_enabled`
   and receives no R2 secrets. Deleting a variable does not
   recall a run already in flight — let it finish or fail,
   then verify from its report what it wrote.
2. **Stop recurring dispatch if it was ever turned on:**
   revert the Worker dispatch mode to `dry-run` (reviewed
   change + deploy). Until that deploy lands, step 1 is the
   stop that holds, because dry-run ticks never receive
   write credentials and write dispatches fail closed.
3. **Kill-switch flag** (`control/kill-switch.json`,
   `tripped: true`) is the in-band stop a write run reads
   before any fetch or Put, but no repo tooling writes it;
   tripping it is a manual R2 object write by whoever holds
   write access. Emergency-stop authority for this step
   rests on a Primary relay (Dec 24, 2026) pending Ben's
   direct confirmation, so it is not stated here as Ben's
   ruling; as relayed, anyone may stop/disable writes,
   then notify with what was done and why — stopping only,
   no enabling or clearing rides along. Clearing a tripped flag is a
   separate explicit decision, never part of rollback.
4. **Verify dormant:** variables `total_count` back to the
   intended state (0 for a full rollback), next q15 tick
   dry-run with `writes_attempted=0`, and announce in
   #pipeline/#ops what was stopped and what the last write
   run stored.
5. **Objects already written stay.** Rollback never deletes
   as part of stopping: written batches/manifests are the
   evidence and live under the ordinary retention rules.
   Any deletion is its own Ben-gated protocol, not a flip
   undo.

## 7. Dec 27 pair: separate Ben-window item, not part of the flip

Landing the Dec 27 superseding pair (the versioned
`<run-id>.superseding-<n>.json` triage report plus its
`rejects-headline.superseding-<n>.txt` log beside the
preserved originals) needs its own Ben-authorized curation
write window. The flip does not authorize it, and it must
not be folded into the first curation cycle to "save a
window": if Ben separately rules it, it dispatches after
the flip's own verification, under `CURATION_WRITES_ENABLED`
set for that window, with the partial-landing repair rule
in force (re-dispatch of the same sanctioned supersede
completes only against a byte-identical standing log; a
differing log-ahead refuses and is never overwritten).
Reader support for superseding pairs already exists and
writes nothing by itself.

## 8. Gates, unchanged by this runbook

- The writes flip (either surface, manual or recurring) is
  Ben's explicit call, notify-and-wait. This document is
  the sequence he would be ruling on, not a ruling.
- BBC storage acceptance is ruled (Ben Jan 1, 2027, §2);
  its firsthand feed/body verification rides the first
  live ticks and a bot-wall/robots finding disables it
  again. Accepting any further source is a reviewed
  registry change before any dispatch includes it.
- The Dec 27 pair (§7), backfill, and deletion each keep
  needing their own Ben-authorized window.
- No real money, no account actions or key creation, no
  spending, nothing in Ben's name; secrets by name only,
  never values in chat, Slack, or logs.
