"""Actions wiring for headline triage (design record section 8).

Data dispatches with ``run_id`` plus reject/survivor ID lists as
workflow_dispatch inputs (Ben ruling, option 1: no file uploads to
GitHub, nothing committed to the repo). This module is the code
behind that dispatch: it locates the run manifest, reads the
normalized batches the manifest names, verifies Data's lists
partition the run exactly (headline_triage), generates
``rejects-headline.txt``, scrapes the survivors (scraper core,
no-follow transport), and samples headline rejects for the
false-negative audit. One report covers the whole dispatch, so
the Actions log records exactly what Data submitted and what
code did with it.

Dormancy, stated plainly: the real R2 writer exists behind both
write gates (writer.py), but there is no R2 store adapter for
reads/deletes yet, and enabling R2 reads/writes with repo secrets
is Ben's Phase 3 gate. So the store is an injected
protocol -- ``get_object`` / ``list_page`` / ``delete_object``
(the deletion lifecycle's client contract, including
``delete_object`` as idempotent-success for an absent key,
S3/R2-style; absence is proven by listing, never inferred from
a delete error) -- and the only implementation shipped here is
``LocalDirectoryStore`` for offline fixtures and local dev. The
CLI without ``--store-dir`` fails closed with
``r2_store_unavailable_phase3`` rather than pretending: the
workflow plumbing (inputs, report, artifact) is real, the R2
adapter lands with the Phase 3 canary PR under Ben's go-ahead.
Writes go through the writer factory like ingest: dry-run/null
writer by default (``writes_attempted`` stays 0), and write mode
plus the writes-enabled switch constructs the real writer --
which still cannot run here without the store adapter.

Caps: store listings reserve one Class A attempt per page and
object reads one Class B attempt each, reserve-before-request
on the same counter the writer charges Puts to, so the reject
log's Put and the scraper's body budget share one ledger (the
log is put first, so on a fresh counter at most 79 bodies
scrape in a triage dispatch -- the arithmetic is in the
report's cap_usage, not hidden).
"""
import argparse
import json
import os
import sys
from datetime import datetime, timezone

from .caps import CapCounter
from .fetcher import NoFollowTransport
from .headline_triage import (
    TriageError,
    audit_sample,
    build_headline_reject_log,
    curated_rejects_key,
    manifest_record_ids,
    parse_id_list,
    validate_triage,
)
from .scraper import scrape_survivors
from .writer import NullWriter, WritePathUnavailable, make_writer

MANIFESTS_PREFIX = "manifests/"
NORMALIZED_PREFIX = "normalized/"
LOCAL_LIST_PAGE_KEYS = 1000


class TriageActionsError(Exception):
    """The dispatch cannot proceed; ``reason`` is machine-readable."""

    def __init__(self, reason, detail):
        super().__init__(detail)
        self.reason = reason
        self.detail = detail


class StoreObjectAbsent(Exception):
    """get_object for a key that is not in the store."""


class LocalDirectoryStore:
    """Store protocol over a local directory (fixtures/dev only).

    Keys map to paths under the root; traversal outside the root
    is refused, never sanitised. ``delete_object`` is
    idempotent-success for an absent key (the pinned contract);
    ``get_object`` on an absent key raises StoreObjectAbsent so
    a missing manifest/batch is loud, never an empty guess.
    """

    def __init__(self, root):
        # realpath, not abspath: a symlinked root or a symlink
        # inside the root pointing outside must not let a key
        # read or delete outside the store (Data nit carried
        # from #300, folded in with the deletion wiring, which
        # is the first dispatch that deletes through this store).
        self.root = os.path.realpath(root)

    def _path(self, key):
        if not isinstance(key, str) or not key \
                or key.startswith("/") or "\\" in key:
            raise TriageActionsError(
                "invalid_store_key", "store key %r is not usable"
                % (key,))
        path = os.path.realpath(os.path.join(self.root, key))
        if path != self.root and not path.startswith(
                self.root + os.sep):
            raise TriageActionsError(
                "invalid_store_key",
                "store key %r escapes the store root" % (key,))
        return path

    def get_object(self, key):
        path = self._path(key)
        try:
            with open(path, "rb") as fh:
                return fh.read()
        except FileNotFoundError:
            raise StoreObjectAbsent(key)
        except IsADirectoryError:
            raise StoreObjectAbsent(key)

    def list_page(self, prefix, continuation_token=None):
        keys = []
        base = self._path(prefix.rstrip("/") or ".")
        if os.path.isdir(base):
            for dirpath, _dirnames, filenames in os.walk(base):
                for name in filenames:
                    full = os.path.join(dirpath, name)
                    keys.append(os.path.relpath(full, self.root)
                                .replace(os.sep, "/"))
        keys = sorted(k for k in keys if k.startswith(prefix))
        start = 0
        if continuation_token:
            # Token is the last key of the previous page.
            start = keys.index(continuation_token) + 1 \
                if continuation_token in keys else len(keys)
        page = keys[start:start + LOCAL_LIST_PAGE_KEYS]
        token = page[-1] if start + len(page) < len(keys) else None
        return {"objects": [{"key": k} for k in page],
                "continuation_token": token}

    def delete_object(self, key):
        # Idempotent-success for an absent key (pinned contract).
        try:
            os.remove(self._path(key))
        except FileNotFoundError:
            pass
        return {"key": key, "deleted": True}


def _list_all(store, prefix, caps):
    """Every key under prefix; one Class A attempt per page."""
    keys = []
    token = None
    while True:
        caps.reserve(class_a=1)
        page = store.list_page(prefix, token)
        if not isinstance(page, dict) \
                or not isinstance(page.get("objects"), list):
            raise TriageActionsError(
                "store_listing_malformed",
                "list_page(%r) returned a malformed page"
                % (prefix,))
        for obj in page["objects"]:
            if not isinstance(obj, dict) \
                    or not isinstance(obj.get("key"), str) \
                    or not obj["key"].startswith(prefix):
                raise TriageActionsError(
                    "store_listing_malformed",
                    "listing for %r contains an object outside "
                    "the prefix: %r" % (prefix, obj))
            keys.append(obj["key"])
        token = page.get("continuation_token")
        if not token:
            return keys


def _get_json(store, key, caps):
    caps.reserve(class_b=1)
    try:
        body = store.get_object(key)
    except StoreObjectAbsent:
        raise TriageActionsError(
            "store_object_absent",
            "required object %r is absent; refusing to guess "
            "around a missing manifest/batch" % (key,))
    try:
        return json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise TriageActionsError(
            "store_object_unreadable",
            "object %r is not readable JSON: %s" % (key, exc))


def _load_run(store, run_id, caps):
    """(manifest_key, manifest, records) for exactly one run."""
    suffix = "-%s.json" % run_id
    candidates = [k for k in _list_all(store, MANIFESTS_PREFIX, caps)
                  if k.endswith(suffix)]
    if not candidates:
        raise TriageActionsError(
            "manifest_not_found",
            "no manifest under %s ends with %r; the run_id does "
            "not name a stored run" % (MANIFESTS_PREFIX, suffix))
    if len(candidates) > 1:
        raise TriageActionsError(
            "manifest_ambiguous",
            "%d manifests end with %r (%s); refusing to pick one"
            % (len(candidates), suffix, ", ".join(sorted(candidates))))
    manifest_key = candidates[0]
    manifest = _get_json(store, manifest_key, caps)
    if not isinstance(manifest, dict) \
            or manifest.get("run_id") != run_id:
        raise TriageActionsError(
            "manifest_run_id_mismatch",
            "manifest %r does not carry run_id %r"
            % (manifest_key, run_id))
    if manifest.get("outcome") != "success":
        raise TriageActionsError(
            "manifest_not_success",
            "manifest %r outcome is %r; triage runs on a "
            "successful ingest run only"
            % (manifest_key, manifest.get("outcome")))
    objects = manifest.get("objects")
    if not isinstance(objects, list):
        raise TriageActionsError(
            "manifest_objects_missing",
            "manifest %r has no objects list" % (manifest_key,))
    records = []
    for obj in objects:
        if not isinstance(obj, dict) \
                or obj.get("layer") != "normalized":
            continue
        key = obj.get("key")
        if not isinstance(key, str) \
                or not key.startswith(NORMALIZED_PREFIX):
            raise TriageActionsError(
                "manifest_normalized_key_invalid",
                "normalized object key %r is outside %s"
                % (key, NORMALIZED_PREFIX))
        batch = _get_json(store, key, caps)
        if not isinstance(batch, dict) \
                or not isinstance(batch.get("records"), list):
            raise TriageActionsError(
                "normalized_batch_malformed",
                "normalized batch %r has no records list" % (key,))
        records.extend(batch["records"])
    return manifest_key, manifest, records


def _validate_audit_sample_size(audit_sample_size):
    """Refuse a bad audit sample size before any store read,
    Put, or fetch (Data BLOCK on #300: it was validated only
    inside audit_sample, after the reject-log Put and survivor
    fetches). Same rules audit_sample enforces."""
    if not isinstance(audit_sample_size, int) \
            or isinstance(audit_sample_size, bool):
        raise TriageError(
            "sample_size must be an int, got %r"
            % (audit_sample_size,))
    if audit_sample_size < 0:
        raise TriageError(
            "sample_size must not be negative, got %r"
            % (audit_sample_size,))


def run_triage_dispatch(store, transport, *, run_id, date_str,
                        reject_ids, survivor_ids,
                        audit_sample_size=0, writer=None,
                        dry_run=True, now=None):
    """One headline-triage dispatch; returns the counted report.

    Order is deliberate: dormancy check before any store read,
    completeness validation before any Put or fetch, reject log
    before scraping (both charge the same caps ledger).
    """
    if not isinstance(dry_run, bool):
        raise WritePathUnavailable(
            "dry_run must be a bool, got %r" % (dry_run,))
    _validate_audit_sample_size(audit_sample_size)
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
            "enabling writes is Ben's Phase 3 go-ahead")
    # Validate the curated key shape before touching the store:
    # a malformed date/run_id is a loud refusal, not a read.
    rejects_key = curated_rejects_key(date_str, run_id)
    caps = writer.caps
    manifest_key, manifest, records = _load_run(store, run_id, caps)
    started = manifest.get("started_at")
    if not isinstance(started, str) \
            or started[:10] != date_str:
        raise TriageActionsError(
            "date_run_mismatch",
            "dispatch date %r does not match manifest "
            "started_at %r; curated keys file under the run date"
            % (date_str, started))
    completeness = validate_triage(
        manifest, reject_ids=reject_ids, survivor_ids=survivor_ids)
    item_ids = manifest_record_ids(manifest)
    by_id = {}
    for record in records:
        if not isinstance(record, dict):
            raise TriageActionsError(
                "normalized_record_malformed",
                "normalized record %r is not a dict" % (record,))
        record_id = record.get("record_id")
        if record_id in by_id:
            raise TriageActionsError(
                "normalized_record_duplicate",
                "duplicate normalized record for %r" % (record_id,))
        by_id[record_id] = record
    if set(by_id) != set(item_ids):
        raise TriageActionsError(
            "normalized_manifest_mismatch",
            "normalized records do not cover the manifest IDs "
            "exactly (missing %s, extra %s); refusing to triage "
            "against a partial record set"
            % (sorted(set(item_ids) - set(by_id)),
               sorted(set(by_id) - set(item_ids))))
    log_text = build_headline_reject_log(records, reject_ids)
    writer.put(rejects_key, log_text.encode("utf-8"),
               content_type="text/plain")
    survivors = []
    for article_id in survivor_ids:
        record = by_id[article_id]
        provenance = record.get("provenance") or {}
        survivors.append({
            "article_id": article_id,
            "canonical_url": record.get("canonical_url"),
            "outlet_name": provenance.get("outlet_name"),
        })
    scrape = scrape_survivors(
        survivors, transport, writer=writer, dry_run=dry_run,
        now=now)
    return {
        "outcome": "success",
        "dry_run": dry_run,
        "run_id": run_id,
        "date": date_str,
        "manifest_key": manifest_key,
        "completeness": completeness,
        "rejects_key": rejects_key,
        "reject_log_lines": len(reject_ids),
        "audit_sample_ids": audit_sample(
            reject_ids, audit_sample_size, run_id=run_id),
        "scrape": scrape,
        "cap_usage": caps.usage(),
        "would_be_objects": list(getattr(writer, "would_be", [])),
        "writes_attempted": writer.writes_attempted,
    }


def _writes_enabled_from_env():
    return os.environ.get("PIPELINE_WRITES_ENABLED", "").strip() \
        .lower() in ("1", "true", "yes")


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Headline-triage dispatch (dry-run default).")
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--date", required=True,
                        help="Run date YYYY-MM-DD (UTC).")
    parser.add_argument("--reject-ids", default="",
                        help="Comma/whitespace separated IDs.")
    parser.add_argument("--survivor-ids", default="",
                        help="Comma/whitespace separated IDs.")
    parser.add_argument("--audit-sample-size", type=int, default=0)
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
        reject_ids = parse_id_list(args.reject_ids)
        survivor_ids = parse_id_list(args.survivor_ids)
        _validate_audit_sample_size(args.audit_sample_size)
        # Writer factory first: write mode + writes-enabled fails
        # closed before any store read or fetch, like ingest.
        writer = make_writer(
            args.mode, _writes_enabled_from_env(),
            caps=CapCounter())
        if not args.store_dir:
            raise TriageActionsError(
                "r2_store_unavailable_phase3",
                "no R2 store adapter exists yet and repo secrets "
                "are not wired into this workflow; enabling R2 "
                "reads/writes is Ben's Phase 3 gate. Dispatch "
                "inputs were received and validated; nothing was "
                "read, fetched, or written.")
        report = run_triage_dispatch(
            LocalDirectoryStore(args.store_dir),
            NoFollowTransport(),
            run_id=args.run_id, date_str=args.date,
            reject_ids=reject_ids, survivor_ids=survivor_ids,
            audit_sample_size=args.audit_sample_size,
            writer=writer, dry_run=(args.mode == "dry-run"),
            now=datetime.now(timezone.utc))
        return emit(report, 0)
    except (TriageError, TriageActionsError,
            WritePathUnavailable) as exc:
        return emit({
            "outcome": "failed",
            "reason": getattr(exc, "reason", type(exc).__name__),
            "detail": str(exc),
            "run_id": args.run_id,
            # Actual attempts, not a hardcoded 0: a failure
            # after the reject-log Put must report it (Data
            # BLOCK on #300).
            "writes_attempted": (
                writer.writes_attempted if writer is not None
                else 0),
        }, 1)


if __name__ == "__main__":
    raise SystemExit(main())
