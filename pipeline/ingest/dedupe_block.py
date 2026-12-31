"""Dedupe-into-ingest: curation-bound tick dedupe block.

QA proposal #pipeline ts 1798734561.530319 (Ben main chat
09:28 MST Dec 31, 2026), accepted option B by Primary
ts 1798736834.173989 with Data's four triage-consumption
conditions binding (ts 1798735626.842979):

1. Binding: the block names the exact manifest ``run_id`` /
   ``manifest_key`` / ``window_key`` it ran against, taken
   from the ingest report that tick just wrote -- never
   hand-entered, never re-resolved as "latest" at triage
   time. Triage fails loud on any mismatch.
2. Index snapshot: the block names the decision-index
   generation it read per lookback date (present/absent,
   ``generated_at``, run count, and the index object's
   sha256), so triage can fail loud if a close landed
   between dedupe and triage and changed the index.
3. Completeness: ``enumeration_complete`` and the index
   gaps are named in the block. Incomplete enumeration
   fails triage loud; the manual ``pipeline-dedupe.yml``
   dispatch is the recovery path. Index gaps keep the
   Dec 30 tolerant semantics (loud, counted, survivors
   filter) -- they are named, never silent.
4. Curation-bound tick: defined here and in the ingest
   workflow, not by dispatch timing. Only the q15 tick
   whose ``window_key`` minute (UTC) equals
   ``CURATION_BOUND_TICK_MINUTE_UTC`` (workflow env,
   default 30 -- the tick Data's hourly cycle pins, e.g.
   run 20261231T163102Z for the 09:41 MST cycle) runs
   dedupe, and only after a successful write-mode ingest.
   Named fallback when that tick fails, is degraded, or
   lands no block: the cycle pins the prior tick manifest
   (or the bound tick's manifest when ingest succeeded)
   and Data runs the manual ``pipeline-dedupe.yml``
   dispatch against that pinned run, feeding triage the
   hand-carried ``already_curated_ids`` bucket exactly as
   before this slice. Triage with ``use_dedupe_block``
   fails loud naming the missing block and that recovery,
   never guessing an empty bucket.

Failure shape (QA proposal): ingest OK + dedupe fails =
manifest without a dedupe block, ingest outcome stays
success with a named degraded dedupe report (job log +
step summary + report artifact), triage fails loud naming
the missing block, manual dispatch recovers. This module's
CLI therefore exits 0 for skipped/degraded outcomes: the
ingest tick is never taken down by its dedupe tail, and a
failed ingest step keeps its own failure unmasked.

Persistence: one manifest-adjacent object,
``dedupe-blocks/<YYYY-MM-DD>/<run_id>.json``, Put through
the gated writer (same two gates as ingest writes: the
workflow maps the existing R2 secrets into this step only
when mode=write AND the ingest write-enable variable is
truthy) after a kill-switch guard read. Caps are per-run
and ingest + dedupe tail are now one run (Data BLOCK on
PR #411), so the tail's ledger is seeded from the ingest
report's ``cap_usage`` before enumeration: combined usage
is what the caps enforce, and the block/report name the
ingest seed, the dedupe-tail usage, and the combined
total separately for footing. A bound tick whose ingest
report carries no usable ``cap_usage`` degrades by name
rather than running unseeded. Enumeration itself still
runs on the list/get-only read interface and never
writes. No new secret, no variable change, no enablement
change: merging this enables nothing -- dedupe runs only
inside a write-mode ingest tick that was already
authorized.
"""
import argparse
import hashlib
import json
import os
from datetime import datetime, timezone

from .caps import CapCounter, CapExceeded
from .decision_index import index_key
from .duplicate_guard import validate_window_key
from .writer import StoreObjectAbsent

SCHEMA = "dedupe-block/v1"
BLOCK_PREFIX = "dedupe-blocks/"
DEFAULT_BOUND_MINUTE_UTC = 30
RECOVERY = (
    "recovery: run the manual pipeline-dedupe.yml dispatch "
    "against the pinned manifest run_id/date/window_key and "
    "feed triage its already_curated_ids bucket (named "
    "fallback), or pin the prior tick manifest and do the "
    "same; never re-resolve the latest manifest")


class DedupeBlockError(Exception):
    """Block missing/mismatched/incomplete; ``reason`` is
    machine-readable and triage fails loud with it."""

    def __init__(self, reason, detail):
        super().__init__(detail)
        self.reason = reason
        self.detail = detail


def dedupe_block_key(date_str, run_id):
    """``dedupe-blocks/<YYYY-MM-DD>/<run_id>.json``."""
    return "%s%s/%s.json" % (BLOCK_PREFIX, date_str, run_id)


def _bound_minute(value):
    if isinstance(value, bool) or not isinstance(value, int) \
            or value not in (0, 15, 30, 45):
        raise DedupeBlockError(
            "invalid_curation_bound_tick",
            "curation-bound tick minute %r is not a q15 slot "
            "minute (00/15/30/45 UTC); refusing to guess which "
            "tick is curation-bound" % (value,))
    return value


def is_curation_bound_tick(window_key, bound_minute):
    """True iff ``window_key`` is the curation-bound slot.

    The slot minute is the definition (Data condition 4):
    the hourly cycle pins the :30 UTC tick's manifest, so
    that tick -- and only that tick -- carries a dedupe
    block. An invalid window_key is never bound.
    """
    bound_minute = _bound_minute(bound_minute)
    try:
        validate_window_key(window_key)
    except Exception:
        return False
    return int(window_key[11:13]) == bound_minute


def skip_reason(ingest_report, bound_minute):
    """None when dedupe must run, else the named skip reason.

    Dedupe runs only on the curation-bound tick after a
    successful write-mode ingest that landed a manifest.
    Every other tick skips by name and constructs no store,
    so dry-run/shadow ticks never touch credentials here.
    """
    _bound_minute(bound_minute)
    if not isinstance(ingest_report, dict):
        return "ingest_report_unavailable"
    if ingest_report.get("outcome") != "success":
        return "ingest_not_successful"
    if ingest_report.get("mode") != "write" \
            or ingest_report.get("writes_enabled") is not True:
        return "ingest_not_write_mode"
    if not ingest_report.get("manifest_key") \
            or not ingest_report.get("run_id"):
        return "ingest_manifest_missing"
    if not is_curation_bound_tick(
            ingest_report.get("window_key"), bound_minute):
        return "not_curation_bound_tick"
    return None


def _fallback(bound_minute):
    return {
        "curation_bound_tick_minute_utc": bound_minute,
        "named_fallback": (
            "if the :%02d UTC tick fails, is degraded, or "
            "lands no dedupe block, the cycle pins the prior "
            "tick manifest (or this tick's manifest when "
            "ingest succeeded) and Data runs the manual "
            "pipeline-dedupe.yml dispatch against that pinned "
            "run, feeding triage the hand-carried "
            "already_curated_ids bucket" % bound_minute),
    }


CAP_FIELDS = ("class_a_attempts", "put_attempts",
              "class_b_attempts", "bytes_written")


def seed_caps_from_ingest(caps, ingest_report):
    """Seed the tail ledger with the ingest step's usage.

    Caps are per-run and the dedupe tail now runs inside
    the ingest run, so enforcement must see ingest +
    tail combined (Data BLOCK on PR #411: ingest at the
    Put cap + the block Put would breach combined <=80
    while two separate ledgers each passed). Returns the
    seed usage dict. A missing/malformed ``cap_usage``
    raises ``ingest_cap_usage_unavailable`` -- the tail
    degrades by name rather than running unseeded.
    """
    usage = ingest_report.get("cap_usage") \
        if isinstance(ingest_report, dict) else None
    if not isinstance(usage, dict) or any(
            isinstance(usage.get(field), bool)
            or not isinstance(usage.get(field), int)
            or usage.get(field) < 0
            for field in CAP_FIELDS):
        raise DedupeBlockError(
            "ingest_cap_usage_unavailable",
            "ingest report cap_usage %r is missing or "
            "malformed; the dedupe tail cannot seed the "
            "combined per-run caps ledger, so it refuses "
            "to enumerate or Put unseeded" % (usage,))
    seed = {field: usage[field] for field in CAP_FIELDS}
    caps.class_a_attempts += seed["class_a_attempts"]
    caps.put_attempts += seed["put_attempts"]
    caps.class_b_attempts += seed["class_b_attempts"]
    caps.bytes_written += seed["bytes_written"]
    return seed


def _cap_split(caps, seed):
    """Combined usage with seed/tail named for footing."""
    combined = caps.usage()
    return {
        "cap_usage": combined,
        "cap_usage_combined": combined,
        "cap_usage_ingest_seed": seed,
        "cap_usage_dedupe_tail": {
            field: combined[field] - (seed or {}).get(field, 0)
            for field in CAP_FIELDS},
    }


def build_block(dedupe_report, *, ingest_report, bound_minute,
                generated_at, cap_seed=None):
    """The manifest-adjacent block from a dedupe report.

    Binding is checked here, before anything is Put: the
    dedupe report must name the exact run_id/manifest_key/
    window_key of the ingest tick that produced it.
    """
    run_id = ingest_report["run_id"]
    manifest_key = ingest_report["manifest_key"]
    window_key = ingest_report["window_key"]
    date_str = dedupe_report.get("date")
    if dedupe_report.get("run_id") != run_id \
            or dedupe_report.get("manifest_key") != manifest_key \
            or dedupe_report.get("window_key") != window_key:
        raise DedupeBlockError(
            "dedupe_block_binding_mismatch",
            "dedupe report binds run_id=%r manifest_key=%r "
            "window_key=%r, not the ingest tick's run_id=%r "
            "manifest_key=%r window_key=%r; refusing to land "
            "a block bound to a different manifest"
            % (dedupe_report.get("run_id"),
               dedupe_report.get("manifest_key"),
               dedupe_report.get("window_key"),
               run_id, manifest_key, window_key))
    decision_index = dedupe_report.get("decision_index") or {}
    combined = dedupe_report.get("cap_usage") or {}
    return {
        "schema": SCHEMA,
        "run_id": run_id,
        "date": date_str,
        "window_key": window_key,
        "manifest_key": manifest_key,
        "generated_at": generated_at,
        "source": "ingest_workflow_curation_bound_tick",
        "curation_bound": _fallback(bound_minute),
        "enumeration_complete":
            dedupe_report.get("enumeration_complete") is True,
        "enumeration": dedupe_report.get("enumeration"),
        "lookback_dates": dedupe_report.get("lookback_dates"),
        "index_generation":
            dedupe_report.get("index_generation"),
        "index_gaps": decision_index.get("index_gaps", []),
        "index_gap_count":
            decision_index.get("index_gap_count", 0),
        "degraded_zero_filtration":
            dedupe_report.get("degraded_zero_filtration", False),
        "items_seen": dedupe_report.get("items_seen"),
        "new_ids": dedupe_report.get("new_ids", []),
        "already_curated_ids":
            dedupe_report.get("already_curated_ids", []),
        "resurfaced_ids":
            dedupe_report.get("resurfaced_ids", []),
        "new": dedupe_report.get("new"),
        "already_curated": dedupe_report.get("already_curated"),
        "already_curated_by_kind":
            dedupe_report.get("already_curated_by_kind"),
        "resurfaced": dedupe_report.get("resurfaced"),
        "decision_counts": dedupe_report.get("decision_counts"),
        # cap_usage is the combined ingest+tail ledger (the
        # tail counter was seeded from the ingest report
        # before enumeration); seed and tail named apart.
        "cap_usage": dedupe_report.get("cap_usage"),
        "cap_usage_combined": dedupe_report.get("cap_usage"),
        "cap_usage_ingest_seed": cap_seed,
        "cap_usage_dedupe_tail": {
            field: combined.get(field, 0)
            - (cap_seed or {}).get(field, 0)
            for field in CAP_FIELDS},
    }


def validate_block(payload, *, run_id, date_str, manifest_key,
                   window_key):
    """Validate a stored block against the pinned dispatch.

    Fail-loud reasons: ``dedupe_block_malformed``,
    ``dedupe_block_run_mismatch`` (Data condition 1: exact
    pinned run, never latest), and
    ``dedupe_enumeration_incomplete`` (condition 3).
    Returns the block dict.
    """
    if isinstance(payload, (bytes, bytearray)):
        try:
            payload = bytes(payload).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise DedupeBlockError(
                "dedupe_block_malformed",
                "dedupe block for run %r is not UTF-8: %s; %s"
                % (run_id, exc, RECOVERY))
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError as exc:
            raise DedupeBlockError(
                "dedupe_block_malformed",
                "dedupe block for run %r is not readable "
                "JSON: %s; %s" % (run_id, exc, RECOVERY))
    if not isinstance(payload, dict) \
            or payload.get("schema") != SCHEMA:
        raise DedupeBlockError(
            "dedupe_block_malformed",
            "dedupe block for run %r is not a %s object; %s"
            % (run_id, SCHEMA, RECOVERY))
    mismatches = [
        "%s block=%r pinned=%r" % (field, payload.get(field),
                                   expected)
        for field, expected in (
            ("run_id", run_id), ("date", date_str),
            ("manifest_key", manifest_key),
            ("window_key", window_key))
        if payload.get(field) != expected]
    if mismatches:
        raise DedupeBlockError(
            "dedupe_block_run_mismatch",
            "dedupe block does not bind the pinned manifest "
            "(%s); triage never re-resolves the latest "
            "manifest; %s" % ("; ".join(mismatches), RECOVERY))
    if payload.get("enumeration_complete") is not True:
        raise DedupeBlockError(
            "dedupe_enumeration_incomplete",
            "dedupe block for run %r names "
            "enumeration_complete=%r with index_gaps=%r; "
            "incomplete enumeration never degrades to an "
            "empty already_curated bucket; %s"
            % (run_id, payload.get("enumeration_complete"),
               payload.get("index_gaps"), RECOVERY))
    for field in ("new_ids", "already_curated_ids",
                  "resurfaced_ids", "index_generation"):
        if not isinstance(payload.get(field), list):
            raise DedupeBlockError(
                "dedupe_block_malformed",
                "dedupe block for run %r has no %s list; %s"
                % (run_id, field, RECOVERY))
    # Generation coverage (Data BLOCK on PR #411): the
    # entries must name exactly the 4-date lookback for the
    # pinned date, or a truncated list would pass triage
    # with the omitted date's close-check silently skipped.
    from .dedupe_actions import lookback_dates
    try:
        expected_dates = lookback_dates(date_str)
    except Exception as exc:
        raise DedupeBlockError(
            "dedupe_block_malformed",
            "pinned date %r names no lookback window (%s); %s"
            % (date_str, exc, RECOVERY))
    generation_dates = [
        entry.get("date") if isinstance(entry, dict) else None
        for entry in payload["index_generation"]]
    if generation_dates != expected_dates \
            or payload.get("lookback_dates") != expected_dates:
        raise DedupeBlockError(
            "dedupe_block_malformed",
            "dedupe block for run %r index_generation dates "
            "%r / lookback_dates %r do not cover exactly the "
            "4-date lookback %r for pinned date %r; an "
            "omitted date's close-check must never be "
            "skipped silently; %s"
            % (run_id, generation_dates,
               payload.get("lookback_dates"), expected_dates,
               date_str, RECOVERY))
    return payload


def load_block(store, caps, *, run_id, date_str, manifest_key,
               window_key):
    """Read + validate the block for the pinned run.

    One Class B attempt, reserved before the request. A
    missing block is ``dedupe_block_missing`` naming the
    manual recovery -- the degraded-ingest shape.
    """
    key = dedupe_block_key(date_str, run_id)
    caps.reserve(class_b=1)
    try:
        body = store.get_object(key)
    except StoreObjectAbsent:
        raise DedupeBlockError(
            "dedupe_block_missing",
            "no dedupe block at %r for pinned run %r: the "
            "curation-bound tick failed, was degraded, or "
            "predates dedupe-into-ingest; %s"
            % (key, run_id, RECOVERY))
    block = validate_block(
        body, run_id=run_id, date_str=date_str,
        manifest_key=manifest_key, window_key=window_key)
    block["_block_key"] = key
    return block


def verify_index_generation(store, caps, block):
    """Fail loud if a close changed any lookback index.

    Data condition 2: the block names each lookback date's
    index generation (present, generated_at, run_count,
    sha256). Re-reading each index object (one Class B
    attempt per date, reserved before the request) and
    comparing presence + sha256 proves the snapshot
    already_curated/resurfaced were computed against is
    still the standing one; any change -- a close landing
    between dedupe and triage above all -- is
    ``dedupe_index_generation_changed`` naming the date.
    A date whose folders listed empty at dedupe time
    recorded no index read (basis named in the block); an
    index present now is a generation change, not a
    silent upgrade.
    """
    for entry in block["index_generation"]:
        if not isinstance(entry, dict) \
                or not isinstance(entry.get("date"), str):
            raise DedupeBlockError(
                "dedupe_block_malformed",
                "dedupe block index_generation entry %r "
                "names no date; %s" % (entry, RECOVERY))
        partition = entry["date"]
        caps.reserve(class_b=1)
        try:
            body = store.get_object(index_key(partition))
        except StoreObjectAbsent:
            body = None
        present_now = body is not None
        sha_now = (hashlib.sha256(bytes(body)).hexdigest()
                   if present_now else None)
        if present_now != bool(entry.get("index_present")) \
                or sha_now != entry.get("index_sha256"):
            raise DedupeBlockError(
                "dedupe_index_generation_changed",
                "decision index for %s changed between "
                "dedupe and triage (block generation: "
                "present=%r generated_at=%r run_count=%r "
                "sha256=%r; now present=%r sha256=%r): a "
                "close landing in between invalidates the "
                "block's already_curated snapshot; %s"
                % (partition, entry.get("index_present"),
                   entry.get("generated_at"),
                   entry.get("run_count"),
                   entry.get("index_sha256"),
                   present_now, sha_now, RECOVERY))


def _base_report(ingest_report, bound_minute):
    report = {
        "curation_bound_tick": False,
        "curation_bound": _fallback(bound_minute),
        "dedupe_block_key": None,
        "enumeration_complete": None,
        "writes_attempted": 0,
    }
    if isinstance(ingest_report, dict):
        for field in ("run_id", "window_key", "manifest_key"):
            if ingest_report.get(field):
                report[field] = ingest_report[field]
        started = ingest_report.get("started_at")
        if isinstance(started, str) and len(started) >= 10:
            report["date"] = started[:10]
    return report


def degraded_report(ingest_report, bound_minute, reason, detail,
                    caps=None, cap_seed=None):
    """Success-with-degraded-flag shape: ingest stands, the
    dedupe tail is named degraded, no block landed."""
    report = _base_report(ingest_report, bound_minute)
    report.update({
        "outcome": "degraded",
        "degraded": True,
        "reason": reason,
        "detail": detail,
        "recovery": RECOVERY,
    })
    if caps is not None:
        report.update(_cap_split(caps, cap_seed))
    return report


def run_dedupe_into_ingest(ingest_report, *, read_store=None,
                           writer=None, kill_switch_guard=None,
                           bound_minute=DEFAULT_BOUND_MINUTE_UTC,
                           dispatch_id=None, now=None,
                           caps=None):
    """One curation-bound tick's dedupe tail; never raises
    for a dedupe-side failure.

    Returns the step report: ``skipped`` (named reason, no
    store touched), ``success`` (block Put landed), or
    ``degraded`` (ingest success preserved, no block,
    recovery named). ``read_store`` is the list/get-only
    enumeration surface; ``writer`` Puts exactly the block
    object after the kill-switch guard read. All three
    share ``caps`` when the caller wires one ledger.
    """
    from .dedupe_actions import run_dedupe_dispatch

    bound_minute = _bound_minute(bound_minute)
    reason = skip_reason(ingest_report, bound_minute)
    if reason is not None:
        report = _base_report(ingest_report, bound_minute)
        report.update({"outcome": "skipped", "reason": reason,
                       "degraded": False})
        return report
    if read_store is None or writer is None \
            or kill_switch_guard is None:
        return degraded_report(
            ingest_report, bound_minute,
            "read_surface_unavailable",
            "curation-bound write tick but the dedupe read "
            "surface / block writer was not constructed; "
            "ingest outcome stands, no block landed")
    run_id = ingest_report["run_id"]
    window_key = ingest_report["window_key"]
    date_str = str(ingest_report.get("started_at") or "")[:10]
    caps = caps if caps is not None else CapCounter()
    cap_seed = None
    try:
        # Seed before enumeration: caps are per-run and this
        # tail is part of the ingest run, so the combined
        # ledger is what enforcement sees (Data BLOCK #411).
        cap_seed = seed_caps_from_ingest(caps, ingest_report)
        dedupe_report = run_dedupe_dispatch(
            read_store, run_id=run_id, date_str=date_str,
            caps=caps, window_key=window_key,
            dispatch_id=dispatch_id, now=now)
        generated_at = (now or datetime.now(timezone.utc)) \
            .strftime("%Y-%m-%dT%H:%M:%SZ")
        block = build_block(
            dedupe_report, ingest_report=ingest_report,
            bound_minute=bound_minute,
            generated_at=generated_at, cap_seed=cap_seed)
        if kill_switch_guard.kill_switch_tripped():
            return degraded_report(
                ingest_report, bound_minute,
                "kill_switch_tripped",
                "kill-switch flag tripped or unreadable; "
                "dedupe computed but the block Put was "
                "refused, ingest outcome stands, no block "
                "landed", caps=caps, cap_seed=cap_seed)
        key = dedupe_block_key(date_str, run_id)
        body = json.dumps(block, indent=2,
                          sort_keys=True).encode("utf-8")
        writer.put(key, body, content_type="application/json")
    except Exception as exc:
        # The dedupe tail never takes the ingest tick down:
        # any enumeration/binding/guard/Put failure is the
        # named degraded shape, and triage fails loud on
        # the missing block with the manual recovery.
        reason = getattr(exc, "reason", None) or (
            "combined_caps_exceeded"
            if isinstance(exc, CapExceeded)
            else type(exc).__name__)
        return degraded_report(
            ingest_report, bound_minute, reason,
            "%s; ingest outcome stands, no dedupe block "
            "landed for pinned run %r"
            % (getattr(exc, "detail", None) or exc, run_id),
            caps=caps, cap_seed=cap_seed)
    report = _base_report(ingest_report, bound_minute)
    report.update({
        "outcome": "success",
        "degraded": False,
        "curation_bound_tick": True,
        "date": date_str,
        "dedupe_block_key": key,
        "enumeration_complete": block["enumeration_complete"],
        "index_gap_count": block["index_gap_count"],
        "degraded_zero_filtration":
            block["degraded_zero_filtration"],
        "decision_index": {
            "index_gaps": block["index_gaps"],
            "index_gap_count": block["index_gap_count"],
            "degraded_zero_filtration":
                block["degraded_zero_filtration"],
        },
        "items_seen": block["items_seen"],
        "new": block["new"],
        "already_curated": block["already_curated"],
        "already_curated_by_kind":
            block["already_curated_by_kind"],
        "resurfaced": block["resurfaced"],
        "writes_attempted": writer.writes_attempted,
    })
    report.update(_cap_split(caps, cap_seed))
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Curation-bound tick dedupe tail for the "
                    "ingest workflow (option B). Exits 0 for "
                    "skipped/degraded so the ingest tick is "
                    "never taken down by dedupe.")
    parser.add_argument("--ingest-report", required=True)
    parser.add_argument("--report", default=None)
    parser.add_argument(
        "--bound-minute", type=int, default=None,
        help="Curation-bound q15 slot minute (UTC), defined "
             "in the workflow env; default 30.")
    parser.add_argument("--dispatch-id", default=None,
                        help="Sampled-reconciliation seed; the "
                             "workflow passes the Actions "
                             "run id.")
    args = parser.parse_args(argv)
    if args.bound_minute is None:
        try:
            args.bound_minute = int(os.environ.get(
                "CURATION_BOUND_TICK_MINUTE_UTC",
                DEFAULT_BOUND_MINUTE_UTC))
        except ValueError:
            args.bound_minute = -1
    try:
        _bound_minute(args.bound_minute)
    except DedupeBlockError as exc:
        # A misconfigured bound tick must not take the ingest
        # tick down or silently pick a tick: degraded, named.
        text = json.dumps(degraded_report(
            None, DEFAULT_BOUND_MINUTE_UTC, exc.reason,
            exc.detail), indent=2, sort_keys=True)
        if args.report:
            with open(args.report, "w", encoding="utf-8") as fh:
                fh.write(text + "\n")
        print(text)
        return 0

    def emit(report):
        text = json.dumps(report, indent=2, sort_keys=True)
        if args.report:
            with open(args.report, "w", encoding="utf-8") as fh:
                fh.write(text + "\n")
        print(text)
        return 0

    try:
        with open(args.ingest_report, encoding="utf-8") as fh:
            ingest_report = json.load(fh)
    except (OSError, ValueError) as exc:
        # The ingest step already failed (or never wrote its
        # report); name it and do not mask that failure.
        return emit(degraded_report(
            None, args.bound_minute,
            "ingest_report_unavailable",
            "ingest report %r could not be read (%s); "
            "dedupe tail skipped, ingest step outcome "
            "stands" % (args.ingest_report, type(exc).__name__)))
    if skip_reason(ingest_report, args.bound_minute) is not None:
        return emit(run_dedupe_into_ingest(
            ingest_report, bound_minute=args.bound_minute,
            dispatch_id=args.dispatch_id))
    # Curation-bound write tick: construct the read surface,
    # gated writer, and guard on one caps ledger. The
    # workflow maps the existing R2 secrets into this step
    # only behind both ingest write gates, exactly like the
    # ingest step; missing config degrades by name.
    from .writer import (
        WritePathUnavailable,
        make_kill_switch_guard,
        make_r2_read_store,
        make_writer,
    )
    caps = CapCounter()
    try:
        read_store = make_r2_read_store()
        writer = make_writer("write", True, caps=caps)
        guard = make_kill_switch_guard("write", True, caps=caps)
    except WritePathUnavailable as exc:
        return emit(degraded_report(
            ingest_report, args.bound_minute,
            "read_surface_unavailable",
            "%s; ingest outcome stands, no block landed" % exc))
    return emit(run_dedupe_into_ingest(
        ingest_report, read_store=read_store, writer=writer,
        kill_switch_guard=guard, bound_minute=args.bound_minute,
        dispatch_id=args.dispatch_id, caps=caps))


if __name__ == "__main__":
    raise SystemExit(main())
