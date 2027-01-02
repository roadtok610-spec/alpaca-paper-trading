"""Backfill dispatch: decision-index slice 3.

Primary slicing ruling #pipeline ts 1798214721.744649, design
note ``pipeline/docs/decision-index-design.md`` section 5.
Run folders that predate the index (or an index that was lost)
get indexed by a backfill dispatch for **one date** that
re-derives that date's index from the folders: per run the
reject log (R), the manifest (D), and the persisted triage
report (T) where one exists -- the report list comes from one
Class A listing of ``curated-index/triage-reports/<date>/`` --
plus one read attempt for any existing index and, in write
mode, the kill-switch guard's one Class B read. A full q15
date (96 folders) is at most guard + R + D + T + 1 = 290
Class B reads inside the 500 cap, reserved on this
dispatch's own caps ledger; the projection (guard + 1 + 3
per listed folder, worst case) is checked
before any object read and refused over cap, which is also
what makes backfilling several dates in one dispatch
impossible -- the dispatch takes exactly one date, named in
the report. Manifests for pre-report folders are located by
one Class A listing of ``manifests/<YYYYMMDD>`` (the dedupe
dispatch's location shape), matching ``-<run-id>.json``
exactly; zero or multiple matches fail loud, never a guessed
pick.

Dormancy, stated plainly: the single Put rides the existing
``CURATION_WRITES_ENABLED`` gate exactly like close/triage --
the workflow wires R2 secrets only when mode=write AND the
variable is truthy, so dry-run/disabled dispatches receive no
credentials and this CLI fails closed before any store read
(``r2_store_unavailable_phase3`` dry-run, ``writes_not_enabled``
write-with-variable-off). Nothing here sets the variable or
dispatches anything; running a backfill needs the same
Ben-authorized curation write window as any other curation
write. Slice 4 (dedupe read-path switch) is not built here:
the merged R + D dedupe path stands until it merges.

Rules enforced, all fail-loud named, nothing written on
failure:

- Every folder backfill indexes passes the section-3 exact
  cover, including the ``already_curated`` bucket from its
  triage report (maximize-passes amendment, as close). A
  pre-report folder may be indexed only if headline-reject +
  brief + body-reject IDs exact-cover its manifest with no
  remainder -- proving ``already_curated`` was zero --
  otherwise the date refuses loud
  (``decision_index_backfill_incomplete``, naming the run)
  rather than indexing an incomplete folder as decided. The
  same refusal covers a report folder past the pending bound
  that does not exact-cover: backfill never papers over an
  abandoned run, and the write is blocked entirely.
- Pool-undecided folders (#341 nit 1, Primary ruling Dec 28,
  2026: exclude-and-name, backfill does NOT attest): a folder
  not already in the existing index whose exact cover leaves
  ``pool_undecided > 0`` is excluded from the backfilled
  index and named in ``pending_excluded_pool_undecided``,
  staying pending for Data's close -- the explicit close
  dispatch is the operator attestation that decisions are
  complete, and backfill carries no such attestation, so
  indexing undecided pool members as final would brick a
  later same-folder completion (close/backfill repair would
  fail loud on disagreement with the premature entry). A run
  already in the existing index re-derives and must match
  exactly, pool-undecided included: close already attested
  it, so backfill neither re-attests nor excludes it.
- Young pending folders (unindexed, within the 2h
  ``PENDING_AGE_BOUND``, age from the R2-adapter listing's
  ``last_modified`` -- the slice-1 provenance pin) are
  excluded from the backfilled index and named in the report,
  staying pending: backfill carries no operator attestation
  that decisions are complete, so a young folder is Data's
  close to make, not backfill's to guess. Their
  report/manifest/log are not read. Missing/naive/future age
  fails the whole dispatch loud, never default-young.
- The existing index is preserved: backfill never writes an
  index with fewer runs than the existing one. Every indexed
  run is re-derived from its folder and must match its
  existing entry exactly; a disagreement, or an indexed run
  whose folder is no longer listed, fails loud
  (``decision_index_disagreement``) and nothing is written.
  Re-running a backfill whose derived index already matches
  is an idempotent no-op (no Put); a date with nothing to
  derive (no folders, or only young pending) writes nothing
  and reports ``nothing_to_backfill`` -- an empty index is
  never created to paper over absence.
- A triage report listed without its run folder fails loud
  (``decision_index_disagreement``): report and headline log
  are written together, so a missing folder is an anomaly,
  never silently ignored.
- Absent headline log is zero rejects only when the triage
  report positively declares zero (or, pre-report, when the
  exact cover proves it); otherwise ``missing_reject_log``.
  A present log must agree with the report's reject_ids
  exactly, as close.
- Own caps ledger (design nit d; #341 nit 3 accounting):
  three listing prefixes (curated folders, triage reports,
  manifests) Class A per page (1000 keys/page), reads Class
  B, one Put; cap projection for the Put is checked before
  it. The report names ``listing_class_a_pages`` actually
  spent and ``projected_class_b_reads`` including the
  kill-switch guard read. Full-q15 expectation: 96 folders,
  at most 25 curated objects per folder (ranked pool 24
  decided + headline log) = 2,400 objects = 3 curated pages,
  + 1 triage-report page (96 reports) + 1 manifest page
  (96 manifests) = 5 listing pages, + 1 Put = 6 Class A of
  the 100/run cap; listing pages are bounded by the cap
  reserve per page, failing loud mid-listing before any
  object read if a pathological date ever approached it.

The listing/read/manifest helpers are close's
(``close_actions``), imported so the two index writers cannot
drift on enumeration completeness or the manifest hash join.
"""
import argparse
import json
import os
from datetime import datetime, timezone

from .caps import (
    BYTES_PER_RUN,
    CLASS_A_PER_RUN,
    CLASS_B_PER_RUN,
    PUT_PER_RUN,
    CapCounter,
    CapExceeded,
    CounterUnavailable,
)
from .close_actions import (
    CURATED_PREFIX,
    CloseActionsError,
    _curation_writes_enabled_from_env,
    _get_bytes,
    _list_all_objects,
    _load_manifest_pairs,
)
from .cross_tick_dedupe import (
    DedupeError,
    classify_curated_key,
    parse_headline_reject_log,
    select_headline_log,
)
from .decision_index import (
    PENDING_AGE_BOUND_SECONDS,
    TRIAGE_REPORT_PREFIX,
    DecisionIndexError,
    build_closed_run,
    build_index,
    index_key,
    parse_index,
    parse_triage_report,
    parse_triage_report_key,
    pending_run_age_seconds,
    select_triage_report_key,
    serialize_index,
)
from .triage_actions import LocalDirectoryStore
from .writer import (
    NullWriter,
    R2StoreError,
    R2WriteError,
    WritePathUnavailable,
    make_kill_switch_guard,
    make_r2_store,
    make_writer,
)

MANIFESTS_PREFIX = "manifests/"


class BackfillActionsError(Exception):
    """The dispatch cannot proceed; ``reason`` is machine-readable."""

    def __init__(self, reason, detail):
        super().__init__(detail)
        self.reason = reason
        self.detail = detail


def _locate_manifest_key(manifest_keys, run_id, date_str):
    """The one manifest key for a pre-report run, or fail loud."""
    suffix = "-%s.json" % run_id
    candidates = [k for k in manifest_keys if k.endswith(suffix)]
    if not candidates:
        raise BackfillActionsError(
            "manifest_not_found",
            "no manifest under %s%s ends with %r; run %s cannot "
            "be exact-covered against a guessed manifest"
            % (MANIFESTS_PREFIX, date_str.replace("-", ""),
               suffix, run_id))
    if len(candidates) > 1:
        raise BackfillActionsError(
            "manifest_ambiguous",
            "%d manifests end with %r (%s); refusing to pick one "
            "for run %s"
            % (len(candidates), suffix,
               ", ".join(sorted(candidates)), run_id))
    return candidates[0]


def _derive_run(store, caps, *, run_id, date_str, entries,
                report_key, manifest_keys):
    """One folder -> validated run entry, exact-cover proven.

    ``report_key`` is the listed triage-report key or None for a
    pre-report folder. Returns ``(run_entry, pre_report)``.
    """
    brief_ids, body_ids, log_entries = [], [], []
    for entry in entries:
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
        raise BackfillActionsError(
            "decision_index_disagreement", str(exc)) from exc
    log_keys = [log_entry["key"]] if log_entry else []
    # Superseding pairing: report and log versions must
    # agree, else one reader stands on pass 1 while another
    # stands on the repair (Data pin, #pipeline
    # ts 1798598783.906209).
    report_version = None
    if report_key is not None:
        _r, report_version = parse_triage_report_key(
            report_key, date_str=date_str)
    if log_entry is not None and report_version is not None \
            and log_entry.get("version", 0) != report_version:
        raise BackfillActionsError(
            "decision_index_disagreement",
            "run %s headline log %r is version %d but the "
            "standing triage report %r is version %d; "
            "superseding report/log must land as a pair"
            % (run_id, log_entry["key"],
               log_entry.get("version", 0), report_key,
               report_version))

    report = None
    if report_key is not None:
        report_body = _get_bytes(store, report_key, caps)
        if report_body is None:
            raise BackfillActionsError(
                "triage_report_missing",
                "triage report %r was listed but reads absent; "
                "the already_curated bucket exists only in that "
                "persisted report, so run %s cannot exact-cover"
                % (report_key, run_id))
        try:
            report = parse_triage_report(
                report_body, expected_date=date_str,
                expected_run_id=run_id)
        except DecisionIndexError as exc:
            raise BackfillActionsError(
                exc.reason, exc.detail) from exc
        manifest_key = report["manifest_key"]
        if manifest_key not in manifest_keys:
            raise BackfillActionsError(
                "manifest_not_found",
                "triage report for run %s names manifest %r, "
                "which the %s%s listing does not contain; "
                "refusing to index against an unlisted manifest"
                % (run_id, manifest_key, MANIFESTS_PREFIX,
                   date_str.replace("-", "")))
    else:
        manifest_key = _locate_manifest_key(
            manifest_keys, run_id, date_str)
    pairs = _load_manifest_pairs(
        store, manifest_key, caps, run_id=run_id,
        date_str=date_str)

    if log_keys:
        log_body = _get_bytes(store, log_keys[0], caps)
        if log_body is None:
            raise BackfillActionsError(
                "missing_reject_log",
                "headline log %r was listed but reads absent; "
                "absence is never conflated with zero"
                % (log_keys[0],))
        try:
            log_text = log_body.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise BackfillActionsError(
                "store_object_unreadable",
                "headline log %r is not readable UTF-8 text: %s"
                % (log_keys[0], exc))
        try:
            decisions = parse_headline_reject_log(
                log_text, run_id=run_id)
        except DedupeError as exc:
            raise BackfillActionsError(
                "headline_log_unreadable", str(exc)) from exc
        log_ids = sorted(d["record_id"] for d in decisions
                         if d["kind"] == "headline_reject")
        log_stale = sorted(d["record_id"] for d in decisions
                           if d["kind"] == "stale_drop")
        log_failure = sorted(
            d["record_id"] for d in decisions
            if d["kind"] == "failure_decided")
        if report is not None and (
                log_ids != sorted(report["reject_ids"])
                or log_stale != sorted(
                    report["stale_drop_ids"])
                or log_failure != sorted(
                    report["failure_decided_ids"])):
            raise BackfillActionsError(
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
        headline_ids = log_ids
        stale_drop_ids = log_stale
        failure_decided_ids = log_failure
    elif report is not None and (
            report["reject_ids"] or report["stale_drop_ids"]
            or report["failure_decided_ids"]):
        raise BackfillActionsError(
            "missing_reject_log",
            "no headline log in run %s folder but the triage "
            "report declares %d headline rejects; absence is "
            "never conflated with zero"
            % (run_id, len(report["reject_ids"])))
    else:
        # Report declares zero, or pre-report: zero is claimed
        # here and proven (or refused) by the exact cover below.
        headline_ids = []
        stale_drop_ids = []
        failure_decided_ids = []

    if report is not None and isinstance(
            report["edgar_outcomes"], dict) and \
            report["edgar_outcomes"]["status"] != "final":
        raise BackfillActionsError(
            "edgar_outcomes_pending",
            "triage report for run %s carries edgar_outcomes "
            "status %r; triage never finalized, so backfill "
            "refuses the whole date rather than indexing "
            "failure-decided items as pool-undecided -- "
            "rerun the triage dispatch to repair"
            % (run_id, report["edgar_outcomes"]["status"]))
    try:
        if report is not None:
            run_entry = build_closed_run(
                run_id=run_id, manifest_key=manifest_key,
                manifest_records=pairs,
                headline_reject_ids=report["reject_ids"],
                brief_ids=brief_ids, body_reject_ids=body_ids,
                already_curated_ids=report["already_curated_ids"],
                # v2/v1 handling exactly as close: ranked pool
                # + below-pool buckets amend the cover;
                # undecided pool members count pool_undecided,
                # never entries.
                ranked_pool_ids=report["ranked_pool_ids"],
                below_pool_ids=report[
                    "not_selected_below_pool_ids"],
                date_str=date_str,
                stale_drop_ids=report["stale_drop_ids"],
                failure_decided_ids=report[
                    "failure_decided_ids"])
        else:
            # Pre-report: legacy cover with already_curated
            # empty -- it passes only when headline + brief +
            # body-reject partition the manifest exactly,
            # proving already_curated was zero (design nit b).
            run_entry = build_closed_run(
                run_id=run_id, manifest_key=manifest_key,
                manifest_records=pairs,
                headline_reject_ids=headline_ids,
                brief_ids=brief_ids, body_reject_ids=body_ids,
                already_curated_ids=[],
                date_str=date_str,
                stale_drop_ids=stale_drop_ids,
                failure_decided_ids=failure_decided_ids)
    except DecisionIndexError as exc:
        if exc.reason == \
                "decision_index_exact_cover_mismatch":
            raise BackfillActionsError(
                "decision_index_backfill_incomplete",
                "run %s does not exact-cover its manifest, so "
                "backfill refuses the whole date rather than "
                "indexing an incomplete folder as decided: %s"
                % (run_id, exc.detail)) from exc
        raise BackfillActionsError(exc.reason, exc.detail) \
            from exc
    return run_entry, report is None


def _run_backfill(store, *, date_str, writer, dry_run, now, caps,
                  guard_class_b_reads=0):
    listing_class_a_before = caps.class_a_attempts
    objects = _list_all_objects(
        store, CURATED_PREFIX + date_str + "/", caps)
    folders = {}
    for obj in objects:
        try:
            entry = classify_curated_key(obj["key"])
        except DedupeError as exc:
            raise BackfillActionsError(
                "curated_key_unrecognised", str(exc)) from exc
        folders.setdefault(entry["run_id"], []).append(
            (entry, obj))

    report_prefix = TRIAGE_REPORT_PREFIX + date_str + "/"
    report_objects = _list_all_objects(store, report_prefix, caps)
    listed_report_keys = [obj["key"] for obj in report_objects]
    report_runs = set()
    for key in listed_report_keys:
        try:
            key_run, _v = parse_triage_report_key(
                key, date_str=date_str)
        except DecisionIndexError as exc:
            raise BackfillActionsError(
                "triage_report_key_unrecognised",
                "object %r under %r is not <run-id>.json or "
                "<run-id>.superseding-<n>.json; refusing to "
                "guess which run it reports: %s"
                % (key, report_prefix, exc.detail)) from exc
        report_runs.add(key_run)
    report_keys = {}
    for key_run in sorted(report_runs):
        try:
            selected, _version = select_triage_report_key(
                listed_report_keys, date_str=date_str,
                run_id=key_run)
        except DecisionIndexError as exc:
            raise BackfillActionsError(
                exc.reason, exc.detail) from exc
        report_keys[key_run] = selected
    orphan_reports = sorted(
        run_id for run_id in report_keys if run_id not in folders)
    if orphan_reports:
        raise BackfillActionsError(
            "decision_index_disagreement",
            "triage report(s) for run(s) %s are listed under %r "
            "but no curated/%s/<run-id>/ folder is listed; the "
            "report and the headline log are written together, "
            "so a missing folder is an anomaly backfill refuses "
            "to ignore" % (orphan_reports, report_prefix,
                           date_str))

    manifest_objects = _list_all_objects(
        store,
        MANIFESTS_PREFIX + date_str.replace("-", ""), caps)
    manifest_keys = {obj["key"] for obj in manifest_objects}
    # #341 nit 3: listing pages are Class A outside the Class
    # B projection; name what they actually cost (one reserve
    # per page in _list_all_objects, so the delta is pages).
    listing_class_a_pages = (caps.class_a_attempts
                             - listing_class_a_before)

    # Projection before any object read (design section 5,
    # #341 nit 3): kill-switch guard read (already spent on
    # the ledger when this runs, so it is in caps and in the
    # reported projection but not double-counted in the
    # refusal check) + 1 existing-index attempt + R/D/T worst
    # case per listed folder. A full q15 date projects
    # 1 + 1 + 3*96 = 290 of 500; anything over cap is refused
    # here, not discovered mid-read.
    projected = guard_class_b_reads + 1 + 3 * len(folders)
    if caps.class_b_attempts + 1 + 3 * len(folders) \
            > CLASS_B_PER_RUN:
        raise BackfillActionsError(
            "decision_index_backfill_cap_projection",
            "backfill of %s lists %d run folders, projecting "
            "%d Class B reads (kill-switch guard + 1 index + "
            "R/D/T per folder) against the %d/run cap with %d "
            "already spent; backfill is one date per dispatch "
            "and this date does not fit -- refusing before any "
            "object read"
            % (date_str, len(folders), projected,
               CLASS_B_PER_RUN, caps.class_b_attempts))

    idx_key = index_key(date_str)
    index_body = _get_bytes(store, idx_key, caps)
    existing = None
    existing_runs = {}
    if index_body is not None:
        try:
            existing = parse_index(index_body,
                                   expected_date=date_str)
        except DecisionIndexError as exc:
            raise BackfillActionsError(
                exc.reason, exc.detail) from exc
        existing_runs = {run["run_id"]: run
                         for run in existing["runs"]}
        missing_folders = sorted(
            run_id for run_id in existing_runs
            if run_id not in folders)
        if missing_folders:
            raise BackfillActionsError(
                "decision_index_disagreement",
                "index %r lists run(s) %s whose folders are no "
                "longer listed under %s%s/; backfill never "
                "writes fewer runs than the existing index, so "
                "it refuses rather than shrinking the decided "
                "set" % (idx_key, missing_folders,
                         CURATED_PREFIX, date_str))

    derived = {}
    pre_report_runs = []
    pending_young = []
    pending_pool_undecided = []
    for run_id in sorted(folders):
        if run_id not in existing_runs:
            folder_objects = [obj for _e, obj in folders[run_id]]
            try:
                age = pending_run_age_seconds(
                    folder_objects, now=now, run_id=run_id)
            except DecisionIndexError as exc:
                raise BackfillActionsError(
                    exc.reason, exc.detail) from exc
            if age <= PENDING_AGE_BOUND_SECONDS:
                # Young pending: excluded and named, staying
                # pending for Data's close; not read at all.
                pending_young.append(run_id)
                continue
        entries = [entry for entry, _obj in folders[run_id]]
        run_entry, pre_report = _derive_run(
            store, caps, run_id=run_id, date_str=date_str,
            entries=entries,
            report_key=report_keys.get(run_id),
            manifest_keys=manifest_keys)
        if pre_report:
            pre_report_runs.append(run_id)
        if run_id in existing_runs \
                and existing_runs[run_id] != run_entry:
            raise BackfillActionsError(
                "decision_index_disagreement",
                "run %s re-derived from its folder disagrees "
                "with its existing index entry; refusing to "
                "overwrite indexed decisions" % run_id)
        if run_id not in existing_runs and \
                run_entry["pool_undecided_count"] > 0:
            # #341 nit 1: exclude-and-name. Backfill carries
            # no attestation that pool decisions are complete;
            # only Data's explicit close attests that. The
            # folder stays pending (dedupe counts it folder-
            # by-folder) and a later close indexes it without
            # disagreeing with a premature backfill entry.
            pending_pool_undecided.append(run_id)
            continue
        derived[run_id] = run_entry

    runs_backfilled = sorted(
        run_id for run_id in derived
        if run_id not in existing_runs)
    runs_already = sorted(
        run_id for run_id in derived if run_id in existing_runs)

    if not derived:
        outcome = "nothing_to_backfill"
    elif not runs_backfilled:
        outcome = "idempotent_noop"
    elif existing is None:
        outcome = "created"
    else:
        outcome = "backfilled"

    if outcome in ("created", "backfilled"):
        generated_at = now.astimezone(timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ")
        try:
            merged = build_index(
                date_str=date_str, generated_at=generated_at,
                runs=[derived[run_id]
                      for run_id in sorted(derived)])
        except DecisionIndexError as exc:
            raise BackfillActionsError(
                exc.reason, exc.detail) from exc
        body = serialize_index(merged)
        if caps.class_a_attempts + 1 > CLASS_A_PER_RUN \
                or caps.put_attempts + 1 > PUT_PER_RUN \
                or caps.bytes_written + len(body) > BYTES_PER_RUN:
            raise CapExceeded(
                "cap projection refuses before the index Put: "
                "1 Class A / 1 Put / %d bytes do not fit the "
                "remaining ledger %s"
                % (len(body), caps.usage()))
        writer.put(idx_key, body, content_type="application/json")

    return {
        "outcome": outcome,
        "dry_run": dry_run,
        "date": date_str,
        "index_key": idx_key,
        "runs_in_index": len(derived),
        "runs_backfilled": runs_backfilled,
        "runs_already_indexed": runs_already,
        "pre_report_runs": sorted(pre_report_runs),
        "pending_excluded_young": sorted(pending_young),
        "pending_excluded_pool_undecided":
            sorted(pending_pool_undecided),
        "listing_class_a_pages": listing_class_a_pages,
        "entries": sum(len(run["entries"])
                       for run in derived.values()),
        "projected_class_b_reads": projected,
        "cap_usage": caps.usage(),
        "would_be_objects": list(getattr(writer, "would_be", [])),
        "writes_attempted": writer.writes_attempted,
    }


def run_backfill_dispatch(store, *, date_str, writer=None,
                          dry_run=True, now=None,
                          kill_switch_guard=None):
    """One backfill dispatch for one date; counted report.

    Order is deliberate: dormancy + kill-switch checks before
    any store read, listings and cap projection before any
    object read, exact-cover verification of every derived
    folder before the single Put.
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
        raise BackfillActionsError(
            "invalid_now",
            "now must be an aware datetime, got %r" % (now,))
    # Validate date shape before touching the store.
    try:
        index_key(date_str)
    except DecisionIndexError as exc:
        raise BackfillActionsError(
            "invalid_dispatch", exc.detail) from exc
    if kill_switch_guard is not None \
            and kill_switch_guard.kill_switch_tripped():
        raise BackfillActionsError(
            "kill_switch_tripped",
            "kill-switch flag is tripped or unreadable; "
            "refusing before any store read or Put")
    try:
        return _run_backfill(
            store, date_str=date_str, writer=writer,
            dry_run=dry_run, now=now, caps=writer.caps,
            guard_class_b_reads=(
                1 if getattr(kill_switch_guard,
                             "is_real_r2_guard", False)
                else 0))
    except CloseActionsError as exc:
        # Close's listing/read/manifest helpers, same reasons,
        # this dispatch's error type.
        raise BackfillActionsError(exc.reason, exc.detail) \
            from exc


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Decision-index backfill dispatch "
                    "(one date, dry-run default).")
    parser.add_argument("--date", required=True,
                        help="Date partition YYYY-MM-DD (UTC); "
                             "one date per dispatch.")
    parser.add_argument("--mode", choices=("dry-run", "write"),
                        default="dry-run")
    parser.add_argument("--store-dir", default=None,
                        help="Local store directory (fixtures/dev "
                             "only; the workflow never passes it).")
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
            raise BackfillActionsError(
                "writes_not_enabled",
                "write mode but CURATION_WRITES_ENABLED is not "
                "set; both switches must be on before any real "
                "R2 read or Put, and enabling them is Ben's "
                "call. Nothing was read or written.")
        elif args.mode != "write":
            raise BackfillActionsError(
                "r2_store_unavailable_phase3",
                "dry-run dispatch holds no R2 credentials (the "
                "workflow wires secrets only for mode=write "
                "with CURATION_WRITES_ENABLED set), so the run "
                "folders cannot be read; dispatch inputs were "
                "received, nothing was read or written.")
        else:
            # Both gates on: real store + writer + guard on
            # one caps ledger. Construction fails closed on
            # missing/invalid R2 config before any request.
            writer = make_writer(args.mode, True, caps=caps)
            store = make_r2_store(args.mode, True, caps=caps)
            guard = make_kill_switch_guard(
                args.mode, True, caps=caps)
        report = run_backfill_dispatch(
            store, date_str=args.date,
            writer=writer, dry_run=(args.mode == "dry-run"),
            now=datetime.now(timezone.utc),
            kill_switch_guard=guard)
        return emit(report, 0)
    except (BackfillActionsError, DecisionIndexError,
            WritePathUnavailable, R2StoreError, R2WriteError,
            CapExceeded, CounterUnavailable) as exc:
        return emit({
            "outcome": "failed",
            "reason": getattr(exc, "reason", type(exc).__name__),
            "detail": str(exc),
            "date": args.date,
            # Actual attempts, not a hardcoded 0.
            "writes_attempted": (
                writer.writes_attempted if writer is not None
                else 0),
        }, 1)


if __name__ == "__main__":
    raise SystemExit(main())
