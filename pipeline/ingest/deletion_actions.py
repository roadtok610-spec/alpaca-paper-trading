"""Actions wiring for body deletion (design record section 6).

Two operations, one dispatch each, consuming the deletion
lifecycle core (deletion.py, QA slice):

- ``move-on-reject`` (layout ruling Dec 25, 2026;
  ``delete-on-reject`` alias maps to the move): Data dispatches
  ``run_id`` + ``date`` + the body-reject article IDs. Before
  any move, code reads each article's body-reject record at
  ``curated/<date>/<run-id>/rejected/<article_id>.reject.txt``
  (legacy flat during transition; written by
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
  the audit evidence. Before any delete, the run's
  ``curated/<date>/<run-id>/*.reject.txt`` keys are also
  enumerated: IDs with a reject record that were not requested
  are reported (``unrequested_reject_ids``, from the listing
  keys -- their contents are not read), never acted on, so a
  dispatch that under-lists the run's rejects is visible in
  the report instead of silently partial. An enumeration that
  cannot prove completeness (malformed page, repeated
  continuation token, duplicate key, cap refusal) fails loud
  before any delete rather than presenting a partial list as
  complete. A defective record (cycle-40 CNBC: Body filepath
  ``none`` for a stored body) is repaired by a versioned
  superseding correction record
  ``rejected/<article_id>.reject.superseding-<n>.txt`` beside
  the preserved original (Primary ruling Jan 1, 2027,
  #pipeline ts 1798841157.678339 -- no delete+re-PUT of the
  original); enumeration chain-validates corrections
  (complete 0..n) and the parser reads the standing version,
  which must stamp ``Supersedes:`` + ``Correction reason:``.
  A resurfaced changed-content reject (cycle-47 Salty Donut)
  moves to a versioned bodies-rejected key instead of failing
  closed with the body stranded in bodies/ (deletion.py).
- ``weekend-purge``: snapshot ``bodies/`` + ``bodies-rejected/``,
  delete exactly the
  snapshot, verify by re-listing (core semantics; keys appearing
  after the snapshot are reported, not deleted). The design
  record calls this a scheduled job; scheduling it is a later,
  Ben-gated step -- this workflow is dispatch-only like every
  other pipeline workflow, no schedule trigger.

The TTL failsafe sweep is deliberately not wired: its length is
unruled (design record section 10), and wiring it would smuggle
in a default.

Dormancy, same shape as triage_actions: the real R2 store
adapter exists (writer.R2Store), gated per surface on
``CURATION_WRITES_ENABLED`` -- separate from ingest's
``PIPELINE_WRITES_ENABLED``, which stays deleted/absent so
ingest remains off while curation can enable independently
(Primary assignment Dec 24, 2026). The workflow wires R2
secrets only when mode=write AND the variable is truthy,
exactly like ingest; dry-run dispatches hold no credentials
and fail closed ``r2_store_unavailable_phase3`` (the decision
records cannot be read without them, and write-capable keys
are not handed to a dry-run), write with the variable off
fails ``writes_not_enabled``. With both gates on, store +
kill-switch guard share one caps ledger and the guard is read
before any listing/read/delete: tripped or unreadable aborts
``kill_switch_tripped``. Real deletes remain possible only
against ``LocalDirectoryStore`` (fixtures/dev, explicit
``--store-dir`` plus write mode plus the curation switch) or
a store marked ``is_real_r2_store``; any other store object
is refused for ``dry_run=False``. Nothing here sets the
enable variable; Ben gates enablement.

Failure reports carry ``unrequested_reject_ids`` (QA bound
observation from PR #301): the enumerated list on every
failure after enumeration completed (decision-record refusal,
cap refusal, verification failure, store failure mid-delete),
and ``null`` when enumeration never completed (validation,
gates, dry-run dormancy, weekend-purge) -- ``[]`` there would
falsely claim an enumeration found none. Success reports
keep the stable list (empty for weekend-purge).

Caps: decision-record reads reserve one Class B attempt each,
listing pages one Class A attempt each (the unrequested-record
enumeration here and the core's snapshot/verify listings, all
against the same counter), deletes are free, and nothing is
ever Put here, so ``writes_attempted`` is always 0 and
``deletes_attempted`` is reported beside it, never folded in.
"""
import argparse
import json
import os
import re

from .caps import CapCounter, CapExceeded, CounterUnavailable
from .cross_tick_dedupe import (
    DedupeError,
    classify_curated_key,
    select_standing_reject_record,
)
from .deletion import (
    DeletionError,
    DeletionVerificationError,
    move_on_reject,
    parse_any_body_key,
    weekend_purge,
)
from .headline_triage import (
    TriageError,
    curated_rejects_key,
    parse_id_list,
)
from .triage_actions import (
    LocalDirectoryStore,
    StoreObjectAbsent,
    TriageActionsError,
)
from .writer import (
    R2StoreError,
    WritePathUnavailable,
    make_kill_switch_guard,
    make_r2_store,
)

OPERATIONS = ("move-on-reject", "delete-on-reject",
              "weekend-purge")
# delete-on-reject is the pre-layout-ruling name; it now maps
# to the move disposition (bodies-rejected/), never an
# immediate delete, so an old dispatch cannot silently keep
# the superseded behaviour.
_MOVE_OPERATIONS = ("move-on-reject", "delete-on-reject")

# Body-reject template v1 fields (design record appendix). The
# record is Data-authored prose around fixed labels; code reads
# exactly the three fields deletion safety depends on.
_ARTICLE_ID_RE = re.compile(r"^Article ID:\s*(\S+)\s*$", re.M)
_DECISION_RE = re.compile(r"^Decision:\s*(\S+)\s*$", re.M)
_BODY_FILEPATH_RE = re.compile(r"^Body filepath \(R2\):\s*(\S+)\s*$",
                               re.M)
# Correction-record fields (Primary ruling Jan 1, 2027): a
# superseding record names the record it replaces and why, so
# the preserved original + correction chain reads as audit
# evidence, not two competing records.
_SUPERSEDES_RE = re.compile(r"^Supersedes:\s*(\S+)\s*$", re.M)
_CORRECTION_REASON_RE = re.compile(
    r"^Correction reason:\s*(\S.*)$", re.M)

# Same ID shape headline_triage enforces on dispatch lists: an ID
# that could break a curated key path is refused, never sanitised.
_ID_SHAPE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

# Template v1 Body filepath is exactly
# r2://paper-alpaca-data/bodies/<date>/<article_id>.txt -- the
# bucket prefix is part of the provenance, not decoration: any
# other prefix/bucket before bodies/ is refused.
_BODY_FILEPATH_PREFIX = "r2://paper-alpaca-data/"


class DeletionActionsError(Exception):
    """The dispatch cannot proceed; ``reason`` is machine-readable.

    ``deletes_attempted`` carries the actual count when a failure
    lands after deletes began (e.g. the post-delete verification
    listing hitting the Class A cap): a hardcoded 0 there would
    be a false report, the same defect class as the triage CLI's
    writes_attempted BLOCK on #300.
    """

    def __init__(self, reason, detail, deletes_attempted=0,
                 unrequested_reject_ids=None):
        super().__init__(detail)
        self.reason = reason
        self.detail = detail
        self.deletes_attempted = deletes_attempted
        # Enumerated unrequested IDs when enumeration
        # completed before the failure; None = never
        # enumerated (QA observation from PR #301).
        self.unrequested_reject_ids = unrequested_reject_ids


class _CountingStore:
    """Store proxy counting delete_object calls actually made."""

    def __init__(self, store):
        self._store = store
        self.deletes_attempted = 0
        self.writes_attempted = 0
        self.is_real_r2_store = getattr(
            store, "is_real_r2_store", False)

    def get_object(self, key):
        return self._store.get_object(key)

    def list_page(self, prefix, continuation_token=None):
        return self._store.list_page(prefix, continuation_token)

    def put_object(self, key, body):
        self.writes_attempted += 1
        return self._store.put_object(key, body)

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
    # Element/duplicate validation here, pre-store, not only in
    # the CLI's parse_id_list: a direct caller must not reach
    # get_object with a duplicate or traversal-shaped ID (Class B
    # spent, key built from an unvalidated ID). Duplicates fail
    # loud before any list call, in the ruling's strict form.
    seen = set()
    for article_id in reject_ids:
        if not isinstance(article_id, str) \
                or not _ID_SHAPE_RE.match(article_id) \
                or ".." in article_id:
            raise DeletionActionsError(
                "invalid_reject_id",
                "reject article_id %r is not a well-formed ID; "
                "refusing rather than sanitising it into a "
                "different ID" % (article_id,))
        if article_id in seen:
            raise DeletionActionsError(
                "duplicate_reject_id",
                "duplicate article_id %r in reject list; "
                "refusing before any store access"
                % (article_id,))
        seen.add(article_id)


def _decision_from_record(store, caps, *, date_str, run_id,
                          article_id, layout="split",
                          standing_entry=None):
    """One validated decision record for the move core.

    Reads the standing reject record: the original at the run
    folder's layout (rejected/<article_id>.reject.txt, or the
    legacy flat <article_id>.reject.txt during transition),
    or -- when enumeration found a complete correction chain
    -- the highest superseding correction beside the
    preserved original (Primary ruling Jan 1, 2027,
    #pipeline ts 1798841157.678339; the original is never
    overwritten or deleted here). Requires Article ID match,
    Decision REJECT-BODY, and a Body filepath naming this
    article's body key under bodies/ or bodies-rejected/;
    a correction additionally names ``Supersedes:`` (the
    previous version's filename) and a one-line
    ``Correction reason:``. Any gap refuses before any move.
    """
    version = 0
    if standing_entry is not None:
        key = standing_entry["key"]
        if standing_entry["kind"] == "body_reject_correction":
            version = standing_entry["version"]
    elif layout == "split":
        key = "curated/%s/%s/rejected/%s.reject.txt" % (
            date_str, run_id, article_id)
    else:
        key = "curated/%s/%s/%s.reject.txt" % (
            date_str, run_id, article_id)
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
    # Exact template form only:
    # r2://paper-alpaca-data/bodies/<date>/<id>.txt. Any other
    # prefix/bucket before bodies/ is refused -- the filepath is
    # provenance for a destructive path, so it is matched whole,
    # never searched for a bodies/ substring.
    parsed = parse_any_body_key(
        filepath[len(_BODY_FILEPATH_PREFIX):]) \
        if filepath.startswith(_BODY_FILEPATH_PREFIX) else None
    if parsed is None or parsed[2] != article_id:
        raise DeletionActionsError(
            "decision_record_body_filepath_invalid",
            "body-reject record %r Body filepath %r is not "
            "exactly r2://paper-alpaca-data/[bodies|"
            "bodies-rejected]/<date>/%s.txt; "
            "the body date is read from the record, never "
            "assumed to be the run date"
            % (key, filepath, article_id))
    if version >= 1:
        previous_name = (
            "%s.reject.txt" % article_id if version == 1 else
            "%s.reject.superseding-%d.txt"
            % (article_id, version - 1))
        supersedes_match = _SUPERSEDES_RE.search(text)
        supersedes = supersedes_match.group(1) \
            if supersedes_match else ""
        reason_match = _CORRECTION_REASON_RE.search(text)
        if not (supersedes == previous_name
                or supersedes.endswith("/" + previous_name)) \
                or not reason_match \
                or not reason_match.group(1).strip():
            raise DeletionActionsError(
                "correction_record_invalid",
                "correction record %r must stamp 'Supersedes: "
                "%s' and a one-line 'Correction reason:'; a "
                "correction that does not name what it replaces "
                "and why is not audit evidence, refusing the "
                "whole batch" % (key, previous_name))
    body_date = parsed[1]
    return {"article_id": article_id, "date": body_date,
            "decision": "REJECT-BODY", "record_version": version}


def _unrequested_reject_ids(store, caps, *, date_str, run_id,
                            requested_ids):
    """(unrequested reject IDs, layout, standing records).

    Enumerates the whole run folder by listing (one Class A
    attempt reserved per page) before any move, classifying
    every key: split layout (accepted/ + rejected/ incl.
    rejects-headline.txt under rejected/) or legacy flat.
    A mixed-layout folder, a stray/unknown suffix, an
    accepted+rejected duplicate article_id, a malformed page,
    a duplicate key, or a repeated continuation token all
    fail loud pre-move -- enumeration must never silently
    undercount. Unrequested reject records are reported,
    never read or acted on. Layout is None when the folder
    is empty (record reads then fail absent, named).

    Superseding correction records are not decisions and
    never enter the unrequested list; they are collected per
    article and chain-validated here (complete 0..n, original
    preserved) so the caller reads the standing version. A
    correction without its original, or with a missing
    intermediate version, fails loud pre-move.
    """
    prefix = "curated/%s/%s/" % (date_str, run_id)
    requested = set(requested_ids)
    found = []
    seen_keys = set()
    seen_tokens = set()
    layouts = set()
    record_ids = {}
    record_entries = {}
    corrections = {}
    token = None
    while True:
        caps.reserve(class_a=1)
        page = store.list_page(prefix, token)
        if not isinstance(page, dict) \
                or not isinstance(page.get("objects"), list):
            raise DeletionActionsError(
                "reject_record_listing_malformed",
                "list_page(%r) returned a malformed page; "
                "refusing to move on an enumeration that "
                "cannot prove completeness" % (prefix,))
        for obj in page["objects"]:
            if not isinstance(obj, dict) \
                    or not isinstance(obj.get("key"), str) \
                    or not obj["key"].startswith(prefix):
                raise DeletionActionsError(
                    "reject_record_listing_malformed",
                    "listing for %r contains an object outside "
                    "the prefix or without a key: %r; refusing "
                    "to act on it" % (prefix, obj))
            key = obj["key"]
            if key in seen_keys:
                raise DeletionActionsError(
                    "reject_record_listing_malformed",
                    "listing for %r returned key %r twice; "
                    "completeness cannot be proven, refusing "
                    "before any move" % (prefix, key))
            seen_keys.add(key)
            try:
                entry = classify_curated_key(key)
            except DedupeError as exc:
                raise DeletionActionsError(
                    "curated_layout_invalid", str(exc))
            if entry["date"] != date_str \
                    or entry["run_id"] != run_id:
                raise DeletionActionsError(
                    "curated_layout_invalid",
                    "key %r does not belong to run folder %s"
                    % (key, prefix))
            layouts.add(entry["layout"])
            if len(layouts) > 1:
                raise DeletionActionsError(
                    "mixed_curated_layout",
                    "curated run folder %s holds both flat and "
                    "accepted/rejected layout keys (e.g. %r); "
                    "refusing to guess which partition stands"
                    % (prefix, key))
            if entry["kind"] == "headline_log":
                continue
            if entry["kind"] == "body_reject_correction":
                corrections.setdefault(
                    entry["record_id"], []).append(entry)
                continue
            if entry["record_id"] in record_ids:
                raise DeletionActionsError(
                    "duplicate_decision_record",
                    "article_id %r has both %s and %s records "
                    "in %s; partition is not disjoint"
                    % (entry["record_id"],
                       record_ids[entry["record_id"]],
                       entry["kind"], prefix))
            record_ids[entry["record_id"]] = entry["kind"]
            record_entries[entry["record_id"]] = entry
            if entry["kind"] == "body_reject" \
                    and entry["record_id"] not in requested:
                found.append(entry["record_id"])
        token = page.get("continuation_token")
        if not token:
            layout = layouts.pop() if layouts else None
            standing = {}
            for article_id, entries in corrections.items():
                original = record_entries.get(article_id)
                if original is None \
                        or original["kind"] != "body_reject":
                    raise DeletionActionsError(
                        "correction_without_original",
                        "correction record(s) %s for article_id "
                        "%r have no preserved original "
                        "body-reject record in %s; a correction "
                        "cannot stand alone, refusing before "
                        "any move"
                        % (sorted(e["key"] for e in entries),
                           article_id, prefix))
                try:
                    standing[article_id] = \
                        select_standing_reject_record(
                            [original] + entries)
                except DedupeError as exc:
                    raise DeletionActionsError(
                        "correction_chain_incomplete", str(exc))
            return sorted(found), layout, standing
        if token in seen_tokens:
            raise DeletionActionsError(
                "reject_record_listing_malformed",
                "listing for %r repeated continuation token "
                "%r; completeness cannot be proven, refusing "
                "before any move" % (prefix, token))
        seen_tokens.add(token)

def run_deletion_dispatch(store, *, operation, run_id="",
                          date_str="", reject_ids=(),
                          dry_run=True, caps=None,
                          kill_switch_guard=None):
    """One deletion dispatch; returns the counted report.

    Order is deliberate: input validation, then the real-delete
    store guard, then (delete-on-reject) the unrequested-record
    enumeration and every requested decision record read and
    validated, and only then the core's snapshot / delete /
    verify. A verification failure propagates as
    DeletionVerificationError carrying the core report.
    """
    if not isinstance(dry_run, bool):
        raise DeletionActionsError(
            "invalid_dry_run", "dry_run must be a bool, got %r"
            % (dry_run,))
    if isinstance(reject_ids, (str, bytes)) \
            or reject_ids is None:
        raise DeletionActionsError(
            "invalid_reject_id",
            "reject_ids must be an iterable of article IDs, "
            "not %r" % (reject_ids,))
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
    if kill_switch_guard is not None \
            and kill_switch_guard.kill_switch_tripped():
        raise DeletionActionsError(
            "kill_switch_tripped",
            "kill-switch flag is tripped or unreadable; "
            "refusing before any listing, read, or delete")
    counting = _CountingStore(store)
    # None until enumeration completes (delete-on-reject);
    # weekend-purge success reports [] (stable schema), its
    # failures report None (nothing was enumerated).
    unrequested_reject_ids = None
    correction_versions_used = {}
    try:
        if operation == "weekend-purge":
            deletion = weekend_purge(counting, dry_run=dry_run,
                                     cap_counter=caps)
            unrequested_reject_ids = []
        else:
            # Enumerate first: an incomplete enumeration fails
            # loud before any record read or delete, and the
            # unrequested IDs are reported, never acted on.
            unrequested_reject_ids, layout, standing = \
                _unrequested_reject_ids(
                    counting, caps, date_str=date_str,
                    run_id=run_id, requested_ids=reject_ids)
            decisions = [
                _decision_from_record(
                    counting, caps, date_str=date_str,
                    run_id=run_id, article_id=article_id,
                    layout=layout or "split",
                    standing_entry=standing.get(article_id))
                for article_id in reject_ids
            ]
            correction_versions_used = {
                d["article_id"]: d["record_version"]
                for d in decisions if d.get("record_version")}
            deletion = move_on_reject(counting, decisions,
                                      dry_run=dry_run,
                                      cap_counter=caps)
    except DeletionVerificationError as exc:
        # Post-enumeration failure: the alert report carries
        # the enumerated unrequested IDs too (PR #301 QA).
        exc.unrequested_reject_ids = unrequested_reject_ids
        if isinstance(exc.report, dict):
            exc.report["unrequested_reject_ids"] = \
                unrequested_reject_ids
        raise
    except DeletionError as exc:
        # Core failure after enumeration (e.g. malformed
        # snapshot listing): attach the counted fields so the
        # CLI report carries them (PR #301 QA bound).
        exc.deletes_attempted = counting.deletes_attempted
        exc.writes_attempted = counting.writes_attempted
        exc.unrequested_reject_ids = unrequested_reject_ids
        raise
    except (CapExceeded, CounterUnavailable) as exc:
        raise DeletionActionsError(
            "cap_exceeded", str(exc),
            deletes_attempted=counting.deletes_attempted,
            unrequested_reject_ids=unrequested_reject_ids)
    except DeletionActionsError as exc:
        exc.deletes_attempted = counting.deletes_attempted
        exc.writes_attempted = counting.writes_attempted
        if exc.unrequested_reject_ids is None:
            exc.unrequested_reject_ids = unrequested_reject_ids
        raise
    except R2StoreError as exc:
        # Real-store failure (HTTP/transport/malformed): wrap
        # with the actual deletes_attempted and enumerated
        # unrequested IDs, so a failure after deletes began
        # still emits a counted report, never a traceback.
        raise DeletionActionsError(
            exc.reason, str(exc),
            deletes_attempted=counting.deletes_attempted,
            unrequested_reject_ids=unrequested_reject_ids)
    except TriageActionsError as exc:
        # Store-layer failure (e.g. LocalDirectoryStore symlink
        # escape on the realpath path): wrap it with the actual
        # deletes_attempted attached, so a failure after deletes
        # began still emits a counted report instead of a bare
        # traceback that leaves the count unreported.
        raise DeletionActionsError(
            exc.reason, exc.detail,
            deletes_attempted=counting.deletes_attempted,
            unrequested_reject_ids=unrequested_reject_ids)
    return {
        "outcome": "success",
        "operation": operation,
        "dry_run": dry_run,
        "run_id": run_id or None,
        "date": date_str or None,
        # Stable schema: present (empty) for weekend-purge too.
        # Delete-on-reject IDs with a reject record in the run
        # that were not requested: reported, never acted on.
        "unrequested_reject_ids": unrequested_reject_ids,
        # Standing correction version read per article, only
        # where a superseding record repaired the original
        # (empty otherwise; originals preserved untouched).
        "correction_versions_used": correction_versions_used,
        "deletion": deletion,
        "cap_usage": caps.usage(),
        "deletes_attempted": counting.deletes_attempted,
        "writes_attempted": counting.writes_attempted,
        # Cycle-report invariant (Data sharpening, layout
        # ruling): expected 0; IDs name any duplicate left
        # in bodies/ by a failed/crashed move.
        "bodies_invariant_violation": deletion.get(
            "bodies_invariant_violation", 0),
        "bodies_invariant_violation_ids": deletion.get(
            "bodies_invariant_violation_ids", []),
    }


def _curation_writes_enabled_from_env():
    # Curation's own enable variable, separate from ingest's
    # PIPELINE_WRITES_ENABLED (which stays deleted/absent):
    # the surfaces enable independently, Ben-gated each.
    return os.environ.get("CURATION_WRITES_ENABLED", "").strip() \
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
        curation_enabled = _curation_writes_enabled_from_env()
        if args.mode == "write" and not curation_enabled:
            raise DeletionActionsError(
                "writes_not_enabled",
                "write mode but CURATION_WRITES_ENABLED is not "
                "set; both switches must be on before any real "
                "delete, and enabling them is Ben's call. "
                "Nothing was read or deleted.")
        caps = CapCounter()
        if args.store_dir:
            # Local fixtures/dev only; the workflow never
            # passes --store-dir, and local runs hold no
            # credentials, so no kill-switch guard here.
            store = LocalDirectoryStore(args.store_dir)
            guard = None
        elif args.mode != "write":
            raise DeletionActionsError(
                "r2_store_unavailable_phase3",
                "dry-run dispatch holds no R2 credentials (the "
                "workflow wires secrets only for mode=write "
                "with CURATION_WRITES_ENABLED set), so decision "
                "records cannot be read; dispatch inputs were "
                "received and validated, nothing was read or "
                "deleted.")
        else:
            # Both gates on: real store + guard on one caps
            # ledger. Construction fails closed on
            # missing/invalid R2 config before any request.
            store = make_r2_store(args.mode, True, caps=caps)
            guard = make_kill_switch_guard(
                args.mode, True, caps=caps)
        report = run_deletion_dispatch(
            store,
            operation=args.operation, run_id=args.run_id,
            date_str=args.date, reject_ids=reject_ids,
            dry_run=(args.mode == "dry-run"), caps=caps,
            kill_switch_guard=guard)
        return emit(report, 0)
    except DeletionVerificationError as exc:
        # Deletes were attempted and verification by listing
        # failed: the report is the alert, never a bare failure.
        return emit({
            "outcome": "failed",
            "reason": "deletion_verification_failed",
            "detail": str(exc),
            "operation": args.operation,
            "unrequested_reject_ids": getattr(
                exc, "unrequested_reject_ids", None),
            "deletion": exc.report,
            "deletes_attempted": exc.report["deletes_attempted"],
            "writes_attempted": exc.report.get(
                "puts_attempted", 0),
            "bodies_invariant_violation": exc.report.get(
                "bodies_invariant_violation", 0),
            "bodies_invariant_violation_ids": exc.report.get(
                "bodies_invariant_violation_ids", []),
        }, 1)
    except (TriageError, TriageActionsError, DeletionError,
            DeletionActionsError, WritePathUnavailable,
            R2StoreError,
            CapExceeded, CounterUnavailable) as exc:
        return emit({
            "outcome": "failed",
            "reason": getattr(exc, "reason", type(exc).__name__),
            "detail": str(exc),
            "operation": args.operation,
            "unrequested_reject_ids": getattr(
                exc, "unrequested_reject_ids", None),
            "deletes_attempted": getattr(
                exc, "deletes_attempted", 0),
            "writes_attempted": getattr(
                exc, "writes_attempted", 0),
        }, 1)


if __name__ == "__main__":
    raise SystemExit(main())
