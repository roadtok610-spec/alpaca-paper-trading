"""Batcher + manifest.

Records are packed into batched objects (never per-article objects);
a per-run manifest lists record IDs, hashes, versions, and source
objects. Key layout pinned in PR 1 (plan Phase 1; review with Primary
and Data):

- raw/<YYYY-MM-DD>/<run-id>/batch-<nnnn>.json
- normalized/<YYYY-MM-DD>/<run-id>/batch-<nnnn>.json
- manifests/<YYYYMMDDTHHMMSSZ>-<run-id>.json (timestamp-prefixed, so
  the read API's latest-manifest lookup resolves lexicographically)
"""
import json

from .cadence import CADENCE_STATE_AUTHORITY
from .canonical import CANONICALIZER_VERSION
from .normalize import CODE_VERSION, SCHEMA_VERSION

MAX_RECORDS_PER_BATCH = 500
MAX_BATCH_BYTES = 1024 * 1024
MANIFEST_VERSION = "manifest/v1"


def batch_records(records, max_records=MAX_RECORDS_PER_BATCH,
                  max_bytes=MAX_BATCH_BYTES):
    """Split records into batches bounded by count and JSON bytes."""
    batches = []
    current = []
    current_bytes = 2  # surrounding [ ]
    for record in records:
        encoded = json.dumps(record, sort_keys=True).encode("utf-8")
        size = len(encoded) + (1 if current else 0)  # comma separator
        if current and (len(current) >= max_records
                        or current_bytes + size > max_bytes):
            batches.append(current)
            current = []
            current_bytes = 2
            size = len(encoded)
        current.append(record)
        current_bytes += size
    if current:
        batches.append(current)
    return batches


def batch_key(layer, date_str, run_id, index):
    return "%s/%s/%s/batch-%04d.json" % (layer, date_str, run_id, index)


def manifest_key(compact_timestamp, run_id):
    return "manifests/%s-%s.json" % (compact_timestamp, run_id)


def build_manifest(*, run_id, started_at, finished_at, outcome,
                   reason, sources, objects, cap_usage, writes_attempted,
                   near_duplicate_hints, failures, registry_version,
                   cadence_state=None,
                   throttled_sources=None, auth_failed_sources=None,
                   failed_sources=None, zero_record_sources=None,
                   window_key=None,
                   duplicate_guard=None,
                   storage_excluded_sources=None,
                   source_records=None,
                   degraded_sources=None,
                   prior_manifest=None):
    """One per-run manifest: what happened, in lookupable form."""
    return {
        "manifest_version": MANIFEST_VERSION,
        "run_id": run_id,
        "started_at": started_at,
        "finished_at": finished_at,
        "outcome": outcome,
        "reason": reason,
        "code_version": CODE_VERSION,
        "schema_version": SCHEMA_VERSION,
        "registry_version": registry_version,
        "canonicalizer_version": CANONICALIZER_VERSION,
        "sources": sources,
        "objects": objects,
        "cap_usage": cap_usage,
        "writes_attempted": writes_attempted,
        "near_duplicate_hints": near_duplicate_hints,
        "failures": failures,
        # Last-attempt cadence state after this run (cadence.py), so
        # a later run can reconstruct it from the latest manifest
        # once writes are Ben-enabled. None = no state was supplied
        # and slow sources failed closed this run. The authority
        # label is explicit: caller-held state is
        # non-authoritative-across-runs, never proof cadence held
        # across runs while no durable store is wired.
        "cadence_state": cadence_state,
        "cadence_state_authority": CADENCE_STATE_AUTHORITY,
        # Sources the host throttled this tick (throttled_skip in
        # their source entries): a counted non-failure, so throttle
        # rate per source/host stays measurable from manifests
        # alone (Phase 3 precondition input). Empty = none.
        "throttled_sources": list(throttled_sources or []),
        # Sources whose credentials the host rejected this tick
        # (auth_failed in their source entries, Dec 27, 2026):
        # contained per-source in dry-run, run outcome failed.
        # Empty = none.
        "auth_failed_sources": list(auth_failed_sources or []),
        # Sources isolated this tick for a fetch/parse failure
        # (source_failed in their source entries, Dec 30, 2026):
        # the tick continued with surviving sources, so a
        # partial-source manifest names its gaps here and in
        # failures[] -- never silent. Empty = none.
        "failed_sources": list(failed_sources or []),
        # Sources that fetched ok but saw no items and
        # contributed no records this tick (zero_records in
        # their source entries + a degraded_sources entry,
        # Jan 2, 2027): a silent zero is named here, never
        # read as coverage. Empty = none.
        "zero_record_sources": list(zero_record_sources or []),
        # Duplicate-dispatch guard (Dec 26, 2026 ruling): the
        # q15 window slot this run claimed, and the guard
        # record (claim key, force, superseded claims). A
        # manifest carrying a window_key another manifest also
        # carries is a forced retry or a guard breach -- never
        # silent either way.
        "window_key": window_key,
        "duplicate_guard": duplicate_guard,
        # Enabled sources write mode excluded because Ben has
        # not accepted storing their records (registry
        # storage_accepted, Dec 30, 2026): named here and in
        # their source entries, never a silent partial tick.
        # Empty in dry-run (shadow measures every enabled
        # source) and when every enabled source is accepted.
        "storage_excluded_sources": list(
            storage_excluded_sources or []),
        # Degraded-source delta (manifest_delta.py; Data ruling
        # Dec 31, 2026): per-source records_contributed for ALL
        # sources (clean ticks included, so the first degraded
        # tick after a clean run has a comparator), degraded
        # entries carrying delta_vs_last_successful with the
        # comparator carried forward through consecutive
        # throttles, and the prior-manifest read's own status.
        # Empty degraded_sources = no source degraded; a null
        # delta is explicit unknown, never 0.
        "source_records": list(source_records or []),
        "degraded_sources": list(degraded_sources or []),
        "prior_manifest": prior_manifest,
    }
