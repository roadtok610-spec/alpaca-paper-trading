"""Close-run dispatch: decision-index slice 2b.

Primary slicing ruling #pipeline ts 1798214721.744649, design
note ``pipeline/docs/decision-index-design.md`` section 3. Data
dispatches explicitly after a run's decisions are complete
(run_id + date, workflow_dispatch only, inputs via env); this
module verifies the exact cover (maximize-passes amendment,
Primary #prs ts 1798387779.071829: headline rejects + briefs +
body rejects + already_curated + not_selected_below_pool +
pool_undecided = the manifest exactly, ID-level; undecided
buckets count-only, never re-indexed, brief/body-reject only
from the ranked pool), then appends the
run to ``curated-index/<date>.json`` as one Put through the pure
core (``decision_index.merge_run``).

Dormancy, stated plainly: the Put rides the existing
``CURATION_WRITES_ENABLED`` gate exactly like triage -- the
workflow wires R2 secrets only when mode=write AND the variable
is truthy, so dry-run/disabled dispatches receive no credentials
and this CLI fails closed before any store read
(``r2_store_unavailable_phase3`` dry-run, ``writes_not_enabled``
write-with-variable-off). Nothing here sets the variable or
dispatches anything; writing an index object needs the same
Ben-authorized curation write window as any other curation
write. Slice 4 (dedupe read-path switch) is not built here: the
merged R + D dedupe path stands until it merges.

Index tolerance (Ben Dec 30, 2026): a missing index with an
older folder, or a malformed existing index, no longer kills
close -- it writes this run's index and reports ``index_gap``
loud and counted; dedupe gaps the unindexed folders until
backfill re-derives the date. The exact cover for this run
still fails loud: that is this run's own proof, not an index
entry (the Dec 29 outside-pool shape repairs via the
superseding partition, then close).

Rules enforced, all fail-loud named, nothing indexed on failure:

- The persisted triage report (slice 2a) is the only source of
  the already_curated bucket; missing/mismatched report fails
  loud (``triage_report_missing`` / core validation reasons).
- Absent headline log is zero rejects only when the report
  positively declares zero (empty reject_ids); otherwise
  ``missing_reject_log``. A present log must agree with the
  report's reject_ids exactly (``decision_index_disagreement``).
- First close of a date creating an absent index: young
  pending folders (within the 2h bound, age from the listing's
  last_modified) are named pending; an older folder is a
  counted ``index_gap`` (``decision_index_missing``), not a
  refusal -- repair is backfill (slice 3), and the gap is
  never silent.
- Re-closing an identical run is an idempotent no-op (no Put);
  the same run_id with different entries fails loud in the core,
  never overwrites. Two closes racing on one date can lose an
  update; the loss is detected by slice 4's listing cross-check
  and repaired by re-running close. The workflow's per-date
  concurrency group makes the race rare; detection is the
  guarantee, serialization is only hygiene.
- Own caps ledger (design nit d): listing pages Class A, reads
  Class B (report + scrape-results-if-named + manifest +
  log-if-present + index attempt, counted even when absent),
  one Put; cap projection for the Put is checked before it,
  and an idempotent no-op spends no Put at all.
- Move-since-publication inputs (Primary ruling #pipeline
  ts 1798761986.024289, option (a)): Data may submit
  decision-time labelled prices with the close dispatch; they
  persist as one move-since-publication/v1 object beside the
  index (price + source + as-of + publication timestamp,
  labelled outside research, computed move derived by code,
  missing recorded missing). Absent input is not_submitted and
  changes nothing. An identical resubmission is a no-op; a
  different-bytes resubmission fails loud
  (``move_inputs_conflict``) -- no overwrite, no backfill.
  First submission after the run is already indexed (absent
  at first close) fails loud ``move_inputs_late_submission``
  with zero Puts -- hindsight prices never land on a closed
  decision. Submitted timestamps after close now are refused.
- A v4 triage report names its scrape-results object
  (scrape-results/v2, legacy v1 still parses): missing
  (``scrape_results_missing``) or invalid fails loud, nothing
  indexed; legacy v1-v3 reports close with scrape-results
  state ``not_recorded_legacy_schema``.
- EDGAR failure-decided items (triage-report/v9, Data BLOCK
  on PR #429) exact-cover as a ranked-pool subset carved out
  of pool-undecided and index under their own
  ``failure_decided`` kind -- no brief/body-reject record
  required. A report still ``pending_scrape`` refuses
  (``edgar_outcomes_pending``); final outcomes are recomputed
  from the persisted scrape results + persisted prior IDs
  and must match, and the headline log's FAILURE-DECIDED
  lines must agree with the report bucket.
"""
import argparse
import json
import os
from datetime import datetime, timezone

from .caps import (
    BYTES_PER_RUN,
    CLASS_A_PER_RUN,
    PUT_PER_RUN,
    CapCounter,
    CapExceeded,
    CounterUnavailable,
)
from .cross_tick_dedupe import (
    DedupeError,
    classify_curated_key,
    parse_headline_reject_log,
    select_headline_log,
)
from .decision_index import (
    MOVE_INPUTS_SCHEMA,
    PENDING_AGE_BOUND_SECONDS,
    TRIAGE_REPORT_PREFIX,
    DecisionIndexError,
    build_closed_run,
    build_move_inputs,
    exact_cover_expected_vs_actual,
    index_key,
    move_inputs_key,
    merge_run,
    parse_index,
    parse_move_inputs,
    parse_scrape_results,
    parse_triage_report,
    parse_triage_report_key,
    pending_run_age_seconds,
    select_triage_report_key,
    serialize_index,
    serialize_move_inputs,
)
from .edgar_triage import edgar_scrape_outcomes
from .headline_triage import TriageError, curated_rejects_key
from .triage_actions import LocalDirectoryStore
from .writer import (
    NullWriter,
    R2StoreError,
    R2WriteError,
    StoreObjectAbsent,
    WritePathUnavailable,
    make_kill_switch_guard,
    make_r2_store,
    make_writer,
)

CURATED_PREFIX = "curated/"


class CloseActionsError(Exception):
    """The dispatch cannot proceed; ``reason`` is machine-readable."""

    def __init__(self, reason, detail):
        super().__init__(detail)
        self.reason = reason
        self.detail = detail


def _list_all_objects(store, prefix, caps):
    """Every listing object under prefix; Class A per page.

    Objects (not just keys) because first-close age provenance
    needs each folder's earliest last_modified. Malformed page,
    key outside the prefix, duplicate key, or repeating token
    all fail loud: a listing that cannot prove completeness must
    never be presented as complete.
    """
    objects = []
    seen_keys = set()
    seen_tokens = set()
    token = None
    while True:
        caps.reserve(class_a=1)
        page = store.list_page(prefix, token)
        if not isinstance(page, dict) \
                or not isinstance(page.get("objects"), list):
            raise CloseActionsError(
                "store_listing_malformed",
                "list_page(%r) returned a malformed page; "
                "enumeration completeness cannot be proven"
                % (prefix,))
        for obj in page["objects"]:
            if not isinstance(obj, dict) \
                    or not isinstance(obj.get("key"), str) \
                    or not obj["key"].startswith(prefix):
                raise CloseActionsError(
                    "store_listing_malformed",
                    "listing for %r contains an object outside "
                    "the prefix: %r" % (prefix, obj))
            if obj["key"] in seen_keys:
                raise CloseActionsError(
                    "store_listing_malformed",
                    "listing for %r returned key %r twice; "
                    "enumeration completeness cannot be proven"
                    % (prefix, obj["key"]))
            seen_keys.add(obj["key"])
            objects.append(obj)
        token = page.get("continuation_token")
        if not token:
            return objects
        if not isinstance(token, str) or token in seen_tokens:
            raise CloseActionsError(
                "store_listing_malformed",
                "listing for %r returned a repeating or "
                "non-string continuation token %r; refusing "
                "to loop or guess completeness" % (prefix, token))
        seen_tokens.add(token)


def _get_bytes(store, key, caps):
    """Object bytes, or None when absent; Class B either way."""
    caps.reserve(class_b=1)
    try:
        body = store.get_object(key)
    except StoreObjectAbsent:
        return None
    if not isinstance(body, (bytes, bytearray)):
        raise CloseActionsError(
            "store_object_unreadable",
            "object %r read back as %r, not bytes"
            % (key, type(body).__name__))
    return bytes(body)


def _load_manifest_pairs(store, manifest_key, caps, *,
                         run_id, date_str):
    """[(record_id, content_hash)] from the run's own manifest."""
    pairs, _manifest = _load_manifest(
        store, manifest_key, caps, run_id=run_id,
        date_str=date_str)
    return pairs


def _load_manifest(store, manifest_key, caps, *,
                   run_id, date_str):
    """([(record_id, content_hash)], manifest) for one run.

    The hash join is lookup only; a manifest without parallel
    record_ids/content_hashes per source cannot support exact
    matching and fails loud rather than degrading to ID-only.
    Slice 4's dedupe reader imports this so the index writers
    and the reader cannot drift on what a usable manifest is.
    """
    body = _get_bytes(store, manifest_key, caps)
    if body is None:
        raise CloseActionsError(
            "manifest_not_found",
            "triage report names manifest %r but it is absent; "
            "refusing to index against a guessed manifest"
            % (manifest_key,))
    try:
        manifest = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise CloseActionsError(
            "store_object_unreadable",
            "manifest %r is not readable JSON: %s"
            % (manifest_key, exc))
    if not isinstance(manifest, dict) \
            or manifest.get("run_id") != run_id:
        raise CloseActionsError(
            "manifest_run_id_mismatch",
            "manifest %r does not carry run_id %r"
            % (manifest_key, run_id))
    if manifest.get("outcome") != "success":
        raise CloseActionsError(
            "manifest_not_success",
            "manifest %r outcome is %r; close runs on a "
            "successful ingest run only"
            % (manifest_key, manifest.get("outcome")))
    started = manifest.get("started_at")
    if not isinstance(started, str) or started[:10] != date_str:
        raise CloseActionsError(
            "date_run_mismatch",
            "dispatch date %r does not match manifest "
            "started_at %r; curated keys file under the run date"
            % (date_str, started))
    sources = manifest.get("sources")
    if not isinstance(sources, list):
        raise CloseActionsError(
            "manifest_hashes_missing",
            "manifest %r has no sources list; record hashes "
            "cannot be joined" % (manifest_key,))
    pairs = []
    seen = set()
    for source in sources:
        if not isinstance(source, dict) \
                or not isinstance(source.get("record_ids"), list) \
                or not isinstance(
                    source.get("content_hashes"), list) \
                or len(source["record_ids"]) \
                != len(source["content_hashes"]):
            raise CloseActionsError(
                "manifest_hashes_missing",
                "manifest %r source %r does not carry parallel "
                "record_ids/content_hashes; exact (record_id, "
                "content_hash) matching cannot be proven from it"
                % (manifest_key,
                   source.get("source")
                   if isinstance(source, dict) else source))
        for record_id, content_hash in zip(
                source["record_ids"], source["content_hashes"]):
            if record_id in seen:
                raise CloseActionsError(
                    "manifest_record_duplicate",
                    "manifest %r lists record_id %r twice; "
                    "refusing an ambiguous hash join"
                    % (manifest_key, record_id))
            seen.add(record_id)
            pairs.append((record_id, content_hash))
    return pairs, manifest


def run_close_dispatch(store, *, run_id, date_str, writer=None,
                       dry_run=True, now=None,
                       kill_switch_guard=None, move_inputs=None):
    """One close-run dispatch; returns the counted report.

    Order is deliberate: dormancy + kill-switch checks before
    any store read, folder listing and exact-cover verification
    before any Put, first-close age rule before creating an
    index, cap projection before the single Put.
    """
    if not isinstance(dry_run, bool):
        raise WritePathUnavailable(
            "dry_run must be a bool, got %r" % (dry_run,))
    writer = writer if writer is not None else NullWriter()
    if dry_run and (not isinstance(writer, NullWriter)
                    or getattr(writer, "is_real_r2_writer", False)):
        raise WritePathUnavailable(
            "dry_run=True with a writing writer; refusing before "
            "any store read")
    if not dry_run and not getattr(writer, "is_real_r2_writer",
                                   False):
        raise WritePathUnavailable(
            "dry_run=False but no real R2 writer was supplied; "
            "enabling writes is Ben's curation go-ahead")
    if now is None:
        now = datetime.now(timezone.utc)
    if not isinstance(now, datetime) or now.tzinfo is None:
        raise CloseActionsError(
            "invalid_now",
            "now must be an aware datetime, got %r" % (now,))
    # Validate date + run_id shape before touching the store.
    try:
        curated_rejects_key(date_str, run_id)
    except TriageError as exc:
        raise CloseActionsError("invalid_dispatch", str(exc))
    if kill_switch_guard is not None \
            and kill_switch_guard.kill_switch_tripped():
        raise CloseActionsError(
            "kill_switch_tripped",
            "kill-switch flag is tripped or unreadable; "
            "refusing before any store read or Put")
    caps = writer.caps

    objects = _list_all_objects(
        store, CURATED_PREFIX + date_str + "/", caps)
    folders = {}
    for obj in objects:
        try:
            entry = classify_curated_key(obj["key"])
        except DedupeError as exc:
            raise CloseActionsError(
                "curated_key_unrecognised", str(exc)) from exc
        folders.setdefault(entry["run_id"], []).append(
            (entry, obj))
    if run_id not in folders:
        raise CloseActionsError(
            "run_folder_missing",
            "no curated/%s/%s/ folder is listed; the run was "
            "never triaged, so there is nothing to close"
            % (date_str, run_id))
    brief_ids, body_ids, log_entries = [], [], []
    for entry, _obj in folders[run_id]:
        if entry["kind"] == "brief":
            brief_ids.append(entry["record_id"])
        elif entry["kind"] == "body_reject":
            body_ids.append(entry["record_id"])
        elif entry["kind"] == "headline_log":
            log_entries.append(entry)
        elif entry["kind"] == "body_reject_correction":
            # Repairs the original record's fields; not a
            # decision, never counted in exact cover. Chain
            # validation lives in dedupe/deletion enumeration.
            pass
    try:
        log_entry = select_headline_log(log_entries)
    except DedupeError as exc:
        raise CloseActionsError(
            "decision_index_disagreement", str(exc)) from exc
    log_keys = [log_entry["key"]] if log_entry else []

    # Standing triage report: highest superseding version
    # present, full chain required -- same selection as
    # backfill/dedupe, never a direct base-key read that
    # would resurrect the pass-1 partition.
    report_objects = _list_all_objects(
        store, TRIAGE_REPORT_PREFIX + date_str + "/", caps)
    try:
        report_key, report_version = select_triage_report_key(
            [obj["key"] for obj in report_objects],
            date_str=date_str, run_id=run_id)
    except DecisionIndexError as exc:
        raise CloseActionsError(exc.reason, exc.detail) from exc
    if report_key is None:
        report_key = "%s%s/%s.json" % (
            TRIAGE_REPORT_PREFIX, date_str, run_id)
    if log_entry is not None and report_version is not None \
            and log_entry.get("version", 0) != report_version:
        raise CloseActionsError(
            "decision_index_disagreement",
            "run %s headline log %r is version %d but the "
            "standing triage report %r is version %d; "
            "superseding report/log must land as a pair"
            % (run_id, log_entry["key"],
               log_entry.get("version", 0), report_key,
               report_version))
    report_body = _get_bytes(store, report_key, caps)
    if report_body is None:
        raise CloseActionsError(
            "triage_report_missing",
            "no triage report at %r; the already_curated bucket "
            "exists only in that persisted report, so close "
            "cannot exact-cover and nothing is indexed"
            % (report_key,))
    try:
        report = parse_triage_report(
            report_body, expected_date=date_str,
            expected_run_id=run_id)
    except DecisionIndexError as exc:
        raise CloseActionsError(exc.reason, exc.detail) from exc
    # Scrape-results strictness (Data ruling option A): a
    # v4 report names the results object its triage dispatch
    # owed; missing/invalid fails loud and nothing is
    # indexed. Legacy v1-v3 reports proceed with the state
    # named not_recorded_legacy_schema, never upgraded.
    scrape_results_key = report["scrape_results_key"]
    scrape_results_status = report["scrape_results_status"]
    scrape_results_summary = None
    results_obj = None
    if scrape_results_key is not None:
        results_body = _get_bytes(
            store, scrape_results_key, caps)
        if results_body is None:
            raise CloseActionsError(
                "scrape_results_missing",
                "triage report %r names scrape results %r "
                "but no object stands there; the per-item "
                "scrape record is owed before close can "
                "index -- rerun the triage dispatch for "
                "run %r to repair, nothing is indexed"
                % (report_key, scrape_results_key, run_id))
        try:
            results_obj = parse_scrape_results(
                results_body, triage_report=report,
                expected_triage_report_key=report_key)
        except DecisionIndexError as exc:
            raise CloseActionsError(
                exc.reason,
                "scrape results %r are invalid (%s); "
                "refusing to index against an unvalidated "
                "scrape record"
                % (scrape_results_key, exc.detail)) from exc
        scrape_results_summary = results_obj["summary"]
    # EDGAR outcomes (Data BLOCK items 1-2): a v9 report
    # still pending_scrape means triage never finalized --
    # indexing would resurrect failure-decided items as
    # pool-undecided, so refuse by name. A final report's
    # outcomes are recomputed from the persisted scrape
    # results + persisted prior IDs and must match exactly;
    # QA verifies the same derivation from the artifacts.
    edgar_outcomes = report["edgar_outcomes"]
    if isinstance(edgar_outcomes, dict):
        if edgar_outcomes["status"] != "final":
            raise CloseActionsError(
                "edgar_outcomes_pending",
                "triage report %r carries edgar_outcomes "
                "status %r; the triage dispatch never "
                "finalized its EDGAR outcomes, so failure-"
                "decided items cannot be exact-covered -- "
                "rerun the triage dispatch for run %r to "
                "repair, nothing is indexed"
                % (report_key, edgar_outcomes["status"],
                   run_id))
        if results_obj is not None:
            recomputed = edgar_scrape_outcomes(
                report["edgar_selection"],
                results_obj["results"],
                prior_transport_failure_ids=edgar_outcomes[
                    "prior_transport_failure_ids"])
            if recomputed != edgar_outcomes:
                raise CloseActionsError(
                    "decision_index_disagreement",
                    "persisted edgar_outcomes %r do not "
                    "recompute from scrape results %r with "
                    "persisted prior IDs %s (recomputed "
                    "%r); refusing to index either"
                    % (edgar_outcomes, scrape_results_key,
                       edgar_outcomes[
                           "prior_transport_failure_ids"],
                       recomputed))
    manifest_key = report["manifest_key"]
    pairs = _load_manifest_pairs(
        store, manifest_key, caps, run_id=run_id,
        date_str=date_str)

    if log_keys:
        log_body = _get_bytes(store, log_keys[0], caps)
        if log_body is None:
            raise CloseActionsError(
                "missing_reject_log",
                "headline log %r was listed but reads absent; "
                "absence is never conflated with zero"
                % (log_keys[0],))
        try:
            log_text = log_body.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise CloseActionsError(
                "store_object_unreadable",
                "headline log %r is not readable UTF-8 text: %s"
                % (log_keys[0], exc))
        try:
            decisions = parse_headline_reject_log(
                log_text, run_id=run_id)
        except DedupeError as exc:
            raise CloseActionsError(
                "headline_log_unreadable", str(exc)) from exc
        log_ids = sorted(d["record_id"] for d in decisions
                         if d["kind"] == "headline_reject")
        log_stale = sorted(d["record_id"] for d in decisions
                           if d["kind"] == "stale_drop")
        log_failure = sorted(
            d["record_id"] for d in decisions
            if d["kind"] == "failure_decided")
        if log_ids != sorted(report["reject_ids"]) \
                or log_stale != sorted(report["stale_drop_ids"]) \
                or log_failure != sorted(
                    report["failure_decided_ids"]):
            raise CloseActionsError(
                "decision_index_disagreement",
                "headline log %r headline IDs %s / stale-drop "
                "IDs %s / failure-decided IDs %s disagree "
                "with triage report reject_ids %s / "
                "stale_drop_ids %s / failure_decided_ids "
                "%s; refusing to index either"
                % (log_keys[0], log_ids, log_stale,
                   log_failure,
                   sorted(report["reject_ids"]),
                   sorted(report["stale_drop_ids"]),
                   sorted(report["failure_decided_ids"])))
    elif report["reject_ids"] or report["stale_drop_ids"] \
            or report["failure_decided_ids"]:
        raise CloseActionsError(
            "missing_reject_log",
            "no headline log in run %s folder but the triage "
            "report declares %d headline rejects; absence is "
            "never conflated with zero"
            % (run_id, len(report["reject_ids"])))

    # Expected-vs-actual exact-cover logging (item (4),
    # Primary Dec 31, 2026): computed from the same buckets
    # build_closed_run verifies, carried in the close report
    # on success and named in the mismatch detail on failure,
    # so the arithmetic is in the run log either way.
    pool_undecided_ids = sorted(
        set(report["ranked_pool_ids"])
        - set(brief_ids) - set(body_ids)
        - set(report["failure_decided_ids"]))
    exact_cover = exact_cover_expected_vs_actual(
        [pair[0] for pair in pairs], {
            "headline_reject": report["reject_ids"],
            "brief": brief_ids,
            "body_reject": body_ids,
            "already_curated": report["already_curated_ids"],
            "not_selected_below_pool": report[
                "not_selected_below_pool_ids"],
            "pool_undecided": pool_undecided_ids,
            "stale_drop": report["stale_drop_ids"],
            "failure_decided": report["failure_decided_ids"],
        })
    try:
        run_entry = build_closed_run(
            run_id=run_id, manifest_key=manifest_key,
            manifest_records=pairs,
            headline_reject_ids=report["reject_ids"],
            brief_ids=brief_ids, body_reject_ids=body_ids,
            already_curated_ids=report["already_curated_ids"],
            # v2 report: pool + below-pool buckets amend the
            # cover. v1 report: ranked_pool_ids is the legacy
            # survivor bucket, below-pool empty; undecided
            # survivors count pool_undecided under the same
            # amended cover (explicit close dispatch is the
            # operator attestation decisions are complete).
            ranked_pool_ids=report["ranked_pool_ids"],
            below_pool_ids=report[
                "not_selected_below_pool_ids"],
            date_str=date_str,
            stale_drop_ids=report["stale_drop_ids"],
            failure_decided_ids=report["failure_decided_ids"])
    except DecisionIndexError as exc:
        raise CloseActionsError(exc.reason, exc.detail) from exc

    # Move-since-publication inputs (ruling above): built and
    # footed against the standing report's ranked pool before
    # any Put, so a non-pool or malformed entry indexes
    # nothing. The existing-object read is Class B, counted
    # even when absent, like the index attempt.
    move_key = None
    move_body = None
    move_status = "not_submitted"
    move_counts = None
    if move_inputs is not None:
        try:
            move_obj = build_move_inputs(
                run_id=run_id, date_str=date_str,
                manifest_key=manifest_key,
                triage_report_key=report_key,
                ranked_pool_ids=report["ranked_pool_ids"],
                entries=move_inputs, now=now)
        except DecisionIndexError as exc:
            raise CloseActionsError(
                "invalid_move_inputs", exc.detail) from exc
        move_key = move_inputs_key(date_str, run_id)
        move_body = serialize_move_inputs(move_obj)
        move_counts = move_obj["counts"]
        existing_move = _get_bytes(store, move_key, caps)
        if existing_move is None:
            move_status = "recorded"
        elif existing_move == move_body:
            move_status = "already_recorded"
            move_body = None
        else:
            # No overwrite, no backfill (Data condition): the
            # standing decision-time inputs are the record; a
            # later price would contaminate the calibration
            # set. Name both shapes, change nothing.
            try:
                standing = parse_move_inputs(
                    existing_move, expected_date=date_str,
                    expected_run_id=run_id)
                standing_detail = (
                    "standing %s counts %r"
                    % (MOVE_INPUTS_SCHEMA, standing["counts"]))
            except DecisionIndexError as exc:
                standing_detail = (
                    "standing object is unreadable (%s)"
                    % exc.detail)
            raise CloseActionsError(
                "move_inputs_conflict",
                "move inputs at %r already stand with "
                "different bytes (%s); submitted counts %r. "
                "Decision-time inputs are never overwritten "
                "or backfilled -- nothing was indexed"
                % (move_key, standing_detail, move_counts))

    idx_key = index_key(date_str)
    index_body = _get_bytes(store, idx_key, caps)
    pending_others = []
    index_gap = None
    if index_body is None:
        # First-close rule: create only when every other folder
        # is young pending; an older folder means an index that
        # should exist may have been lost (repair = backfill).
        for other_id in sorted(folders):
            if other_id == run_id:
                continue
            other_objects = [obj for _e, obj in folders[other_id]]
            try:
                age = pending_run_age_seconds(
                    other_objects, now=now, run_id=other_id)
            except DecisionIndexError as exc:
                raise CloseActionsError(
                    exc.reason, exc.detail) from exc
            if age > PENDING_AGE_BOUND_SECONDS:
                # Ben Dec 30, 2026 tolerant dedupe: close
                # proceeds and names the older folder as a
                # loud counted gap instead of dying; dedupe
                # gaps that folder until backfill re-derives
                # the date. Never a silent shrink.
                if index_gap is None:
                    index_gap = {
                        "reason": "decision_index_missing",
                        "run_ids": [],
                        "detail": "index %r is absent and run "
                                  "folder(s) past the %ds "
                                  "pending bound are not in "
                                  "the created index; repair "
                                  "is backfill (slice 3)"
                                  % (idx_key,
                                     PENDING_AGE_BOUND_SECONDS)}
                index_gap["run_ids"].append(other_id)
            pending_others.append(other_id)
        existing = None
    else:
        try:
            existing = parse_index(index_body,
                                   expected_date=date_str)
        except DecisionIndexError as exc:
            # Malformed existing index (agent-written):
            # replace it with this run's index and name the
            # gap loud+counted; the folders remain and
            # backfill re-derives the date. Dying here would
            # block curation overnight (Ben Dec 30, 2026).
            existing = None
            index_gap = {
                "reason": exc.reason,
                "run_ids": sorted(
                    other_id for other_id in folders
                    if other_id != run_id),
                "detail": "existing index %r is malformed "
                          "(%s); replaced with this run only, "
                          "other folders gapped until "
                          "backfill re-derives the date"
                          % (idx_key, exc.detail)}
        # Data #329 nit 1: pending_other_runs is populated in
        # both branches -- other listed folders not yet in
        # the index are pending regardless of whether this
        # close creates the index or appends to it.
        indexed_ids = {run["run_id"]
                       for run in existing["runs"]} \
            if existing is not None else set()
        pending_others = sorted(
            other_id for other_id in folders
            if other_id != run_id
            and other_id not in indexed_ids)

    # Late-submission guard (Data/QA #415 BLOCK): inputs
    # absent at first close must not land on a later re-close
    # once the run stands in the index -- that is the backfill
    # the freeze exists to prevent, with merely claimed as-ofs.
    # move_status "recorded" means inputs were submitted and
    # no move object stands; identical already_recorded and
    # the move-standing/index-absent recovery (index Put
    # failed after move Put) are untouched, as is
    # dry-run-absent -> write-with-inputs (a dry run indexes
    # nothing, so the run is not yet in the index).
    if move_status == "recorded" and existing is not None \
            and run_id in {run["run_id"]
                           for run in existing["runs"]}:
        raise CloseActionsError(
            "move_inputs_late_submission",
            "run %r already stands in index %r and no move "
            "inputs stand at %r; submitting decision-time "
            "prices now would backfill a closed decision -- "
            "refusing, nothing was Put"
            % (run_id, idx_key, move_key))

    generated_at = now.astimezone(timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")
    try:
        merged, merge_report = merge_run(
            existing, date_str=date_str,
            generated_at=generated_at, run=run_entry)
    except DecisionIndexError as exc:
        raise CloseActionsError(exc.reason, exc.detail) from exc

    # Cap projection covers every Put this dispatch owes
    # (move inputs + index) before the first one lands, so a
    # cap refusal never leaves a half-closed run. Move inputs
    # Put first: a failure after it re-closes idempotently
    # (already_recorded), never re-prices.
    pending_puts = []
    if move_body is not None:
        pending_puts.append((move_key, move_body))
    if merge_report["outcome"] != "idempotent_noop":
        pending_puts.append((idx_key, serialize_index(merged)))
    if pending_puts:
        total_bytes = sum(len(b) for _k, b in pending_puts)
        if caps.class_a_attempts + len(pending_puts) \
                > CLASS_A_PER_RUN \
                or caps.put_attempts + len(pending_puts) \
                > PUT_PER_RUN \
                or caps.bytes_written + total_bytes \
                > BYTES_PER_RUN:
            raise CapExceeded(
                "cap projection refuses before the close "
                "Puts: %d Class A / %d Put / %d bytes do not "
                "fit the remaining ledger %s"
                % (len(pending_puts), len(pending_puts),
                   total_bytes, caps.usage()))
        for put_key, put_body in pending_puts:
            writer.put(put_key, put_body,
                       content_type="application/json")

    return {
        "outcome": merge_report["outcome"],
        "dry_run": dry_run,
        "run_id": run_id,
        "date": date_str,
        "manifest_key": manifest_key,
        "index_key": idx_key,
        "counts": run_entry["counts"],
        "already_curated_count":
            run_entry["already_curated_count"],
        "below_pool_count": run_entry["below_pool_count"],
        "pool_undecided_count":
            run_entry["pool_undecided_count"],
        "false_negative_sampling": {
            "denominators": {
                "headline_rejects": len(report["reject_ids"]),
                "not_selected_below_pool": len(
                    report["not_selected_below_pool_ids"]),
            },
        },
        "yield": {
            "items_seen": len(pairs),
            "briefs": run_entry["counts"]["brief"],
            "briefs_per_100_headlines": (
                round(100.0 * run_entry["counts"]["brief"]
                      / len(pairs), 4) if pairs else None),
            "ranked_pool": len(report["ranked_pool_ids"]),
            "not_selected_below_pool":
                run_entry["below_pool_count"],
            "pool_undecided": run_entry["pool_undecided_count"],
        },
        "entries": len(run_entry["entries"]),
        "exact_cover": dict(exact_cover, complete=True),
        "scrape_results_key": scrape_results_key,
        "scrape_results_status": scrape_results_status,
        "scrape_results_summary": scrape_results_summary,
        "move_inputs_key": move_key,
        "move_inputs_status": move_status,
        "move_inputs_counts": move_counts,
        "runs_in_index": merge_report["runs"],
        "pending_other_runs": pending_others,
        "index_gap": index_gap,
        "cap_usage": caps.usage(),
        "would_be_objects": list(getattr(writer, "would_be", [])),
        "writes_attempted": writer.writes_attempted,
    }


def _curation_writes_enabled_from_env():
    # Curation's own enable variable, separate from ingest's
    # PIPELINE_WRITES_ENABLED (which stays deleted/absent): the
    # surfaces enable independently, Ben-gated each.
    return os.environ.get("CURATION_WRITES_ENABLED", "").strip() \
        .lower() in ("1", "true", "yes")


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Close-run dispatch (dry-run default).")
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--date", required=True,
                        help="Run date YYYY-MM-DD (UTC).")
    parser.add_argument("--mode", choices=("dry-run", "write"),
                        default="dry-run")
    parser.add_argument("--store-dir", default=None,
                        help="Local store directory (fixtures/dev "
                             "only; the workflow never passes it).")
    parser.add_argument(
        "--move-inputs-json", default="",
        help="Data-submitted move-since-publication entries "
             "as a JSON list (option (a) labelled decision-time "
             "prices; empty = not submitted).")
    parser.add_argument("--report", default=None)
    args = parser.parse_args(argv)

    def emit(report, code):
        text = json.dumps(report, indent=2, sort_keys=True)
        if args.report:
            with open(args.report, "w", encoding="utf-8") as fh:
                fh.write(text + "\n")
        print(text)
        return code

    writer = None
    try:
        curation_enabled = _curation_writes_enabled_from_env()
        caps = CapCounter()
        if args.store_dir:
            # Local fixtures/dev only; the workflow never
            # passes --store-dir. No kill-switch guard locally:
            # it reads real R2 and local runs hold no credentials.
            writer = make_writer(
                args.mode, curation_enabled, caps=caps)
            store = LocalDirectoryStore(args.store_dir)
            guard = None
        elif args.mode == "write" and not curation_enabled:
            raise CloseActionsError(
                "writes_not_enabled",
                "write mode but CURATION_WRITES_ENABLED is not "
                "set; both switches must be on before any real "
                "R2 read or Put, and enabling them is Ben's "
                "call. Nothing was read or written.")
        elif args.mode != "write":
            raise CloseActionsError(
                "r2_store_unavailable_phase3",
                "dry-run dispatch holds no R2 credentials (the "
                "workflow wires secrets only for mode=write "
                "with CURATION_WRITES_ENABLED set), so the run "
                "folder cannot be read; dispatch inputs were "
                "received, nothing was read or written.")
        else:
            # Both gates on: real store + writer + guard on
            # one caps ledger. Construction fails closed on
            # missing/invalid R2 config before any request.
            writer = make_writer(args.mode, True, caps=caps)
            store = make_r2_store(args.mode, True, caps=caps)
            guard = make_kill_switch_guard(
                args.mode, True, caps=caps)
        move_inputs = None
        if args.move_inputs_json.strip():
            try:
                move_inputs = json.loads(args.move_inputs_json)
            except ValueError as exc:
                raise CloseActionsError(
                    "invalid_move_inputs",
                    "move_inputs_json is not JSON: %s; nothing "
                    "was read or written" % exc)
            if not isinstance(move_inputs, list):
                raise CloseActionsError(
                    "invalid_move_inputs",
                    "move_inputs_json must be a JSON list of "
                    "entries, got %r; nothing was read or "
                    "written" % (move_inputs,))
        report = run_close_dispatch(
            store, run_id=args.run_id, date_str=args.date,
            writer=writer, dry_run=(args.mode == "dry-run"),
            now=datetime.now(timezone.utc),
            kill_switch_guard=guard, move_inputs=move_inputs)
        return emit(report, 0)
    except (CloseActionsError, DecisionIndexError,
            WritePathUnavailable, R2StoreError, R2WriteError,
            CapExceeded, CounterUnavailable) as exc:
        return emit({
            "outcome": "failed",
            "reason": getattr(exc, "reason", type(exc).__name__),
            "detail": str(exc),
            "run_id": args.run_id,
            # Actual attempts, not a hardcoded 0.
            "writes_attempted": (
                writer.writes_attempted if writer is not None
                else 0),
        }, 1)


if __name__ == "__main__":
    raise SystemExit(main())
