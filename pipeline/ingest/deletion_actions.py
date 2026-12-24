"""Actions wiring for body deletion (design record section 6).

Two operations, one dispatch each, consuming the deletion
lifecycle core (deletion.py, QA slice):

- ``delete-on-reject``: Data dispatches ``run_id`` + ``date`` +
  the body-reject article IDs. Before any delete, code reads
  each article's body-reject record at
  ``curated/<date>/<run-id>/<article_id>.reject.txt`` (written by
  Data via the curated write API) and requires it to name that
  article, stamp ``Decision: REJECT-BODY``, and carry the
  ``Body filepath`` the template mandates. The body key's date
  comes from that filepath (the scrape fetch date), not the run
  date -- a scrape crossing midnight files the body under the
  next UTC date, and deleting by run date would miss it (and
  report a false verified_absent). A missing or non-reject
  record refuses the whole batch before any delete: an ID list
  alone is never provenance enough to delete a body, because a
  typo'd accept ID would otherwise delete a kept article.
  Reject records themselves are never deleted here; they are
  the audit evidence.
- ``weekend-purge``: snapshot ``bodies/``, delete exactly the
  snapshot, verify by re-listing (core semantics; keys appearing
  after the snapshot are reported, not deleted). The design
  record calls this a scheduled job; scheduling it is a later,
  Ben-gated step -- this workflow is dispatch-only like every
  other pipeline workflow, no schedule trigger.

The TTL failsafe sweep is deliberately not wired: its length is
unruled (design record section 10), and wiring it would smuggle
in a default.

Dormancy, same shape as triage_actions: there is no real R2
client in ingest and no repo secrets in the workflow, so a
workflow dispatch validates its inputs then fails closed with
``r2_store_unavailable_phase3``. Real deletes are possible only
against ``LocalDirectoryStore`` (fixtures/dev, explicit
``--store-dir`` plus write mode plus the writes-enabled switch)
or a future store marked ``is_real_r2_store`` landing with the
Phase 3 canary under Ben's go-ahead; any other store object is
refused for ``dry_run=False``. Dry-run is the default and
deletes nothing.

Caps: decision-record reads reserve one Class B attempt each,
listing pages one Class A attempt each (reserved by the core
against the same counter), deletes are free, and nothing is
ever Put here, so ``writes_attempted`` is always 0 and
``deletes_attempted`` is reported beside it, never folded in.
"""
import argparse
import json
import os
import re

from .caps import CapCounter, CapExceeded, CounterUnavailable
from .deletion import (
    DeletionError,
    DeletionVerificationError,
    delete_on_reject,
    parse_body_key,
    weekend_purge,
)
from .headline_triage import (
    TriageError,
    curated_rejects_key,
    parse_id_list,
)
from .triage_actions import LocalDirectoryStore, StoreObjectAbsent

OPERATIONS = ("delete-on-reject", "weekend-purge")

# Body-reject template v1 fields (design record appendix). The
# record is Data-authored prose around fixed labels; code reads
# exactly the three fields deletion safety depends on.
_ARTICLE_ID_RE = re.compile(r"^Article ID:\s*(\S+)\s*$", re.M)
_DECISION_RE = re.compile(r"^Decision:\s*(\S+)\s*$", re.M)
_BODY_FILEPATH_RE = re.compile(r"^Body filepath \(R2\):\s*(\S+)\s*$",
                               re.M)


class DeletionActionsError(Exception):
    """The dispatch cannot proceed; ``reason`` is machine-readable.

    ``deletes_attempted`` carries the actual count when a failure
    lands after deletes began (e.g. the post-delete verification
    listing hitting the Class A cap): a hardcoded 0 there would
    be a false report, the same defect class as the triage CLI's
    writes_attempted BLOCK on #300.
    """

    def __init__(self, reason, detail, deletes_attempted=0):
        super().__init__(detail)
        self.reason = reason
        self.detail = detail
        self.deletes_attempted = deletes_attempted


class _CountingStore:
    """Store proxy counting delete_object calls actually made."""

    def __init__(self, store):
        self._store = store
        self.deletes_attempted = 0
        self.is_real_r2_store = getattr(
            store, "is_real_r2_store", False)

    def get_object(self, key):
        return self._store.get_object(key)

    def list_page(self, prefix, continuation_token=None):
        return self._store.list_page(prefix, continuation_token)

    def delete_object(self, key):
        self.deletes_attempted += 1
        return self._store.delete_object(key)


def _validate_inputs(operation, run_id, date_str, reject_ids):
    """Refuse malformed/stray inputs before any store access."""
    if operation not in OPERATIONS:
        raise DeletionActionsError(
            "unknown_operation",
            "operation %r is not one of %s (the TTL sweep is not "
            "wired: its length is unruled, design record section "
            "10)" % (operation, OPERATIONS))
    if operation == "weekend-purge":
        if reject_ids or run_id or date_str:
            raise DeletionActionsError(
                "stray_inputs",
                "weekend-purge takes no run_id/date/reject_ids; "
                "refusing rather than guessing which operation "
                "was meant")
        return
    # delete-on-reject: date/run_id shape validated by the same
    # key builder triage uses (loud refusal, never sanitised).
    curated_rejects_key(date_str, run_id)
    if not reject_ids:
        raise DeletionActionsError(
            "empty_reject_list",
            "delete-on-reject with no article IDs; refusing an "
            "empty dispatch rather than reporting a vacuous "
            "success")


def _decision_from_record(store, caps, *, date_str, run_id,
                          article_id):
    """One validated decision record for the deletion core.

    Reads curated/<date>/<run-id>/<article_id>.reject.txt and
    requires Article ID match, Decision REJECT-BODY, and a Body
    filepath naming this article's body key. Any gap refuses
    before any delete is attempted.
    """
    key = "curated/%s/%s/%s.reject.txt" % (date_str, run_id,
                                           article_id)
    caps.reserve(class_b=1)
    try:
        raw = store.get_object(key)
    except StoreObjectAbsent:
        raise DeletionActionsError(
            "decision_record_absent",
            "no body-reject record at %r; an ID list alone is "
            "not provenance to delete a body (a typo'd accept "
            "must fail here), refusing the whole batch" % (key,))
    try:
        text = raw.decode("utf-8")
    except (UnicodeDecodeError, AttributeError) as exc:
        raise DeletionActionsError(
            "decision_record_unreadable",
            "body-reject record %r is not readable text: %s"
            % (key, exc))
    id_match = _ARTICLE_ID_RE.search(text)
    if not id_match or id_match.group(1) != article_id:
        raise DeletionActionsError(
            "decision_record_id_mismatch",
            "body-reject record %r does not name article_id %r"
            % (key, article_id))
    decision_match = _DECISION_RE.search(text)
    if not decision_match \
            or decision_match.group(1) != "REJECT-BODY":
        raise DeletionActionsError(
            "decision_record_not_reject",
            "body-reject record %r stamps Decision %r, not "
            "REJECT-BODY; refusing the whole batch"
            % (key, decision_match.group(1)
               if decision_match else None))
    path_match = _BODY_FILEPATH_RE.search(text)
    filepath = path_match.group(1) if path_match else ""
    # r2://<bucket>/bodies/<date>/<id>.txt -- the body key is
    # everything from bodies/ on; parse_body_key validates it.
    marker = filepath.find("bodies/")
    parsed = parse_body_key(filepath[marker:]) if marker >= 0 \
        else None
    if parsed is None or parsed[1] != article_id:
        raise DeletionActionsError(
            "decision_record_body_filepath_invalid",
            "body-reject record %r Body filepath %r does not "
            "name bodies/<date>/%s.txt; the body date is read "
            "from the record, never assumed to be the run date"
            % (key, filepath, article_id))
    body_date = parsed[0]
    return {"article_id": article_id, "date": body_date,
            "decision": "REJECT-BODY"}


def run_deletion_dispatch(store, *, operation, run_id="",
                          date_str="", reject_ids=(),
                          dry_run=True, caps=None):
    """One deletion dispatch; returns the counted report.

    Order is deliberate: input validation, then the real-delete
    store guard, then (delete-on-reject) every decision record
    read and validated, and only then the core's snapshot /
    delete / verify. A verification failure propagates as
    DeletionVerificationError carrying the core report.
    """
    if not isinstance(dry_run, bool):
        raise DeletionActionsError(
            "invalid_dry_run", "dry_run must be a bool, got %r"
            % (dry_run,))
    reject_ids = list(reject_ids)
    _validate_inputs(operation, run_id, date_str, reject_ids)
    if not dry_run and not isinstance(store, LocalDirectoryStore) \
            and not getattr(store, "is_real_r2_store", False):
        raise DeletionActionsError(
            "real_delete_store_unavailable",
            "dry_run=False against a store that is neither the "
            "local-directory store nor a real R2 store; enabling "
            "real R2 deletes is Ben's Phase 3 go-ahead")
    caps = caps if caps is not None else CapCounter()
    counting = _CountingStore(store)
    try:
        if operation == "weekend-purge":
            deletion = weekend_purge(counting, dry_run=dry_run,
                                     cap_counter=caps)
        else:
            decisions = [
                _decision_from_record(
                    counting, caps, date_str=date_str,
                    run_id=run_id, article_id=article_id)
                for article_id in reject_ids
            ]
            deletion = delete_on_reject(counting, decisions,
                                        dry_run=dry_run,
                                        cap_counter=caps)
    except DeletionVerificationError:
        raise
    except (CapExceeded, CounterUnavailable) as exc:
        raise DeletionActionsError(
            "cap_exceeded", str(exc),
            deletes_attempted=counting.deletes_attempted)
    except DeletionActionsError as exc:
        exc.deletes_attempted = counting.deletes_attempted
        raise
    return {
        "outcome": "success",
        "operation": operation,
        "dry_run": dry_run,
        "run_id": run_id or None,
        "date": date_str or None,
        "deletion": deletion,
        "cap_usage": caps.usage(),
        "deletes_attempted": counting.deletes_attempted,
        "writes_attempted": 0,
    }


def _writes_enabled_from_env():
    return os.environ.get("PIPELINE_WRITES_ENABLED", "").strip() \
        .lower() in ("1", "true", "yes")


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Body deletion dispatch (dry-run default).")
    parser.add_argument("--operation", required=True,
                        choices=OPERATIONS)
    parser.add_argument("--run-id", default="")
    parser.add_argument("--date", default="",
                        help="Run date YYYY-MM-DD (UTC); "
                             "delete-on-reject only.")
    parser.add_argument("--reject-ids", default="",
                        help="Body-reject article IDs "
                             "(comma/whitespace separated); "
                             "delete-on-reject only.")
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

    try:
        reject_ids = parse_id_list(args.reject_ids)
        _validate_inputs(args.operation, args.run_id, args.date,
                         reject_ids)
        if args.mode == "write" and not _writes_enabled_from_env():
            raise DeletionActionsError(
                "writes_not_enabled",
                "write mode but PIPELINE_WRITES_ENABLED is not "
                "set; both switches must be on before any real "
                "delete, and enabling them is Ben's Phase 3 "
                "go-ahead. Nothing was read or deleted.")
        if not args.store_dir:
            raise DeletionActionsError(
                "r2_store_unavailable_phase3",
                "no R2 store adapter exists yet and repo secrets "
                "are not wired into this workflow; enabling R2 "
                "reads/deletes is Ben's Phase 3 gate. Dispatch "
                "inputs were received and validated; nothing was "
                "read or deleted.")
        report = run_deletion_dispatch(
            LocalDirectoryStore(args.store_dir),
            operation=args.operation, run_id=args.run_id,
            date_str=args.date, reject_ids=reject_ids,
            dry_run=(args.mode == "dry-run"))
        return emit(report, 0)
    except DeletionVerificationError as exc:
        # Deletes were attempted and verification by listing
        # failed: the report is the alert, never a bare failure.
        return emit({
            "outcome": "failed",
            "reason": "deletion_verification_failed",
            "detail": str(exc),
            "operation": args.operation,
            "deletion": exc.report,
            "deletes_attempted": exc.report["deletes_attempted"],
            "writes_attempted": 0,
        }, 1)
    except (TriageError, DeletionError, DeletionActionsError,
            CapExceeded, CounterUnavailable) as exc:
        return emit({
            "outcome": "failed",
            "reason": getattr(exc, "reason", type(exc).__name__),
            "detail": str(exc),
            "operation": args.operation,
            "deletes_attempted": getattr(
                exc, "deletes_attempted", 0),
            "writes_attempted": 0,
        }, 1)


if __name__ == "__main__":
    raise SystemExit(main())
