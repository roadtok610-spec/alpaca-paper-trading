"""Biweekly body-expiry classification core (dormant, pure).

Implements slice 1 of docs/deletion-protocol-design.md (Ben
ruling Dec 27, 2026 via Primary #pipeline ts 1798400950.754819
/ ts 1798400997.739359; design PR #336): the pure decision
layer for deleting article bodies older than 14 days from
``bodies/`` and ``bodies-rejected/`` only, manifests/raw/
normalized retained. This module imports no store, client,
workflow, or credential code and deletes nothing; dispatch
wiring is a later slice and enablement stays Ben-gated
(design section 8). Merging this module schedules, writes,
and enables nothing.

Data's five #336 nits, binding before implementation, are
pinned here:

1. Dry-run credential gate is named, not credential-free:
   a dry run still snapshots and linkage-reads, so the
   report carries ``credential_gate="read_only_snapshot"``
   (write mode: ``"deletion_writes_enabled"``). Secrets
   reach a dispatch step only under the named gate, in the
   wiring slice.
2. Linkage is two-phase: pre-screen on key date +
   ``last_modified`` first, linkage lookup only for
   pre-screen candidates (the caller supplies lookup
   results for those keys). Bucket precedence is
   ``excluded_pre_layout_pending_ben`` >
   ``age_unestablished`` > ``candidate`` / ``kept_young``.
   Absent linkage is normal (section 8 ruling: lookup
   error aborts, absence does not) and ``record_id`` is
   then ``None``, never invented.
3. The pre-delete audit record carries intended candidates
   only, no outcomes; outcomes exist solely in the sibling
   completion record (section 8 ruling: sibling key, the
   pre-delete log is never rewritten).
4. Caps arithmetic: listing pages are
   ``max(1, ceil(N/1000))`` per prefix per listing, the
   kill-switch GET counts one Class B, and the Class A
   ceiling binds near ~48k bodies in a single prefix
   (2 * (48 + 1) + 2 = 102 > 100), not ~24k.
5. Age units are pinned to UTC calendar dates: every
   signal is reduced to its UTC date and a body is a
   candidate only when the youngest signal's date is at
   least 15 days before the run date (date-diff >= 15).
   Exactly 14 days is kept, matching the raw retention
   boundary. Instants never decide a boundary body.

Section 8 rulings also pinned: no ``raw/`` coupling (this
core reads no raw signal and neither protocol blocks the
other), and the candidate-count ceiling is set from the
first real dry-run, so ``candidate_ceiling=None`` refuses
write-readiness until that number exists. The pre-layout
CPB/NTAP exclusion list is an explicit reviewed input:
this core ships no invented keys, and a classification
run without a reviewed exclusion list is never
write-ready.

Data's #354 nits, binding before dry-run reliance or
wiring, are also pinned: per-prefix footing and caps
snapshot counts include unparseable and excluded keys
(prefix from the key string), linkage Class B charges
pre-screen consultations not final candidates, a
dispatch_id ending in ``.completion`` is rejected (its
pre-delete key would collide with a completion key), the
pre-delete audit carries snapshot bytes per prefix plus
the gate fields, and duplicate snapshot keys are
rejected.
"""

import math
from datetime import date, datetime, timezone

from .deletion import (
    BODIES_PREFIX,
    BODIES_REJECTED_PREFIX,
    parse_any_body_key,
)

BODY_EXPIRY_DAYS = 14
CANDIDATE_MIN_AGE_DAYS = BODY_EXPIRY_DAYS + 1
PAGE_SIZE = 1000

# Settled run caps (design section 6), imported from
# caps.py so the projection cannot drift from the ledger.
from .caps import (
    CLASS_A_PER_RUN as CLASS_A_CAP,
    CLASS_B_PER_RUN as CLASS_B_CAP,
    PUT_PER_RUN as PUT_CAP,
)

BUCKET_CANDIDATE = "candidate"
BUCKET_KEPT_YOUNG = "kept_young"
BUCKET_EXCLUDED = "excluded_pre_layout_pending_ben"
BUCKET_UNESTABLISHED = "age_unestablished"
BUCKETS = (
    BUCKET_CANDIDATE,
    BUCKET_KEPT_YOUNG,
    BUCKET_EXCLUDED,
    BUCKET_UNESTABLISHED,
)

AUDIT_PREFIX = "manifests/deletion/"


def _signal_date(value):
    """UTC calendar date for a date/datetime/ISO signal.

    Returns None when the signal is absent or unparseable;
    the caller decides whether absence is an anomaly for
    that signal. Naive datetimes are rejected (None): a
    listing timestamp without a zone cannot be reduced to
    a UTC date without guessing.
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return None
        return value.astimezone(timezone.utc).date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
        try:
            parsed = datetime.fromisoformat(
                value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return _signal_date(parsed)
    return None


def _check_run_date(run_date):
    resolved = _signal_date(run_date)
    if resolved is None:
        raise ValueError(
            "run_date must be a date or aware datetime, got %r"
            % (run_date,))
    return resolved


def listing_pages(count):
    """Class A attempts for one prefix listing of count keys.

    Minimum one page even when empty (nit 4): an empty
    listing is still a request.
    """
    if not isinstance(count, int) or isinstance(count, bool) \
            or count < 0:
        raise ValueError("count must be a non-negative int")
    return max(1, math.ceil(count / PAGE_SIZE))


def caps_projection(*, bodies_count, rejected_count,
                    linkage_lookups):
    """Cap projection for one expiry run (design section 6).

    Snapshot + verification re-listing, two audit Puts
    (pre-delete + sibling completion), one kill-switch GET
    (Class B, nit 4), and one linkage lookup per pre-screen
    candidate consulted in phase 2 (Class B) -- including
    consultations whose linkage then keeps the body young
    or errors, so the charge is the consulted count, never
    the final candidate count (Data #354 nit). Deletes are
    free in both classes.
    ``refuses`` is True when any projection exceeds its
    settled cap; a refusing run deletes nothing rather
    than sweeping up to the cap.
    """
    snapshot_pages = (listing_pages(bodies_count)
                      + listing_pages(rejected_count))
    class_a = 2 * snapshot_pages + 2  # + audit Puts
    class_b = 1 + linkage_lookups  # kill-switch GET + linkage
    return {
        "snapshot_pages": snapshot_pages,
        "verification_pages": snapshot_pages,
        "audit_puts": 2,
        "class_a_attempts": class_a,
        "class_a_cap": CLASS_A_CAP,
        "put_attempts": 2,
        "put_cap": PUT_CAP,
        "class_b_attempts": class_b,
        "class_b_cap": CLASS_B_CAP,
        "linkage_lookups": linkage_lookups,
        "kill_switch_gets": 1,
        "refuses": (class_a > CLASS_A_CAP
                    or 2 > PUT_CAP
                    or class_b > CLASS_B_CAP),
    }


def _key_prefix(key):
    """Body prefix a key sits under, parseable or not.

    Derived from the key string alone so unparseable and
    excluded pre-layout keys still foot per prefix and
    charge the caps snapshot counts (Data #354 nit 1).
    Rejected prefix first: it is not under ``bodies/``.
    """
    if isinstance(key, str):
        for prefix in (BODIES_REJECTED_PREFIX, BODIES_PREFIX):
            if key.startswith(prefix):
                return prefix
    return None


def _classify_one(obj, *, run_day, excluded_keys, linkage):
    key = obj.get("key")
    entry = {
        "key": key,
        "prefix": _key_prefix(key),
        "linkage_consulted": False,
        "article_id": None,
        "record_id": None,
        "size": obj.get("size"),
        "bucket": None,
        "reason": None,
        "signals": {
            "key_date": None,
            "last_modified_date": None,
            "linkage_date": None,
        },
        "youngest_signal_date": None,
        "youngest_age_days": None,
    }
    # Precedence (nit 2): exclusion first, even for a key
    # whose age cannot be established -- the pre-layout
    # bodies are identified, not anomalous (design s.3).
    if key in excluded_keys:
        parsed = parse_any_body_key(key)
        if parsed is not None:
            _, _, entry["article_id"] = parsed
        entry["bucket"] = BUCKET_EXCLUDED
        entry["reason"] = "excluded_until_ben_rules"
        return entry

    parsed = parse_any_body_key(key)
    if parsed is None:
        entry["bucket"] = BUCKET_UNESTABLISHED
        entry["reason"] = "unparseable_body_key"
        return entry
    prefix, key_day_text, article_id = parsed
    entry["prefix"] = prefix
    entry["article_id"] = article_id
    key_day = date.fromisoformat(key_day_text)
    entry["signals"]["key_date"] = key_day.isoformat()

    modified_day = _signal_date(obj.get("last_modified"))
    if modified_day is None:
        entry["bucket"] = BUCKET_UNESTABLISHED
        entry["reason"] = "missing_or_naive_last_modified"
        return entry
    entry["signals"]["last_modified_date"] = \
        modified_day.isoformat()

    # Phase 1 pre-screen (nit 2): linkage is consulted only
    # when key date and last_modified both clear the bar.
    prescreen_youngest = max(key_day, modified_day)
    if (run_day - prescreen_youngest).days \
            < CANDIDATE_MIN_AGE_DAYS:
        if prescreen_youngest > run_day:
            entry["bucket"] = BUCKET_UNESTABLISHED
            entry["reason"] = "future_dated_signal"
        else:
            entry["bucket"] = BUCKET_KEPT_YOUNG
            entry["reason"] = "youngest_signal_within_window"
        entry["youngest_signal_date"] = \
            prescreen_youngest.isoformat()
        entry["youngest_age_days"] = \
            (run_day - prescreen_youngest).days
        return entry

    # Phase 2: linkage for pre-screen candidates only.
    entry["linkage_consulted"] = True
    link = linkage.get(key)
    signal_days = [key_day, modified_day]
    if link is not None:
        if not isinstance(link, dict) or link.get("error"):
            entry["bucket"] = BUCKET_UNESTABLISHED
            entry["reason"] = "linkage_lookup_error"
            return entry
        entry["record_id"] = link.get("record_id")
        linkage_day = _signal_date(link.get("linkage_date"))
        if link.get("linkage_date") is not None \
                and linkage_day is None:
            entry["bucket"] = BUCKET_UNESTABLISHED
            entry["reason"] = "unparseable_linkage_date"
            return entry
        if linkage_day is not None:
            entry["signals"]["linkage_date"] = \
                linkage_day.isoformat()
            signal_days.append(linkage_day)
    # Absent linkage: normal, record_id stays None (nit 2).

    youngest = max(signal_days)
    entry["youngest_signal_date"] = youngest.isoformat()
    entry["youngest_age_days"] = (run_day - youngest).days
    if youngest > run_day:
        entry["bucket"] = BUCKET_UNESTABLISHED
        entry["reason"] = "future_dated_signal"
    elif entry["youngest_age_days"] >= CANDIDATE_MIN_AGE_DAYS:
        entry["bucket"] = BUCKET_CANDIDATE
        entry["reason"] = "all_signals_over_14_days"
    else:
        entry["bucket"] = BUCKET_KEPT_YOUNG
        entry["reason"] = "youngest_signal_within_window"
    return entry


def classify_snapshot(objects, *, run_date, linkage=None,
                      exclusion_keys=(),
                      exclusions_reviewed=False,
                      candidate_ceiling=None,
                      mode="dry-run"):
    """Classify a whole-prefix body snapshot. Pure; no I/O.

    ``objects`` is the snapshot listing (dicts with ``key``,
    optional ``size`` and aware ``last_modified``) covering
    both body prefixes whole -- never date folders (design
    section 2). ``linkage`` maps pre-screen candidate keys
    to ``{"record_id": ..., "linkage_date": ...}`` or
    ``{"error": ...}``; absence is normal. ``mode`` is
    ``"dry-run"`` (default) or ``"write"``; write mode only
    changes the named credential gate and write-readiness
    reporting here -- this core never deletes.

    The report buckets foot to the snapshot count in total
    and per prefix. ``deletes_nothing`` is True whenever
    any age is unestablished, caps refuse, or (write mode)
    the exclusion list is unreviewed or the candidate
    ceiling is unset/exceeded; ``write_ready`` is the
    converse for write mode and always False for dry-run.
    """
    if mode not in ("dry-run", "write"):
        raise ValueError("mode must be 'dry-run' or 'write'")
    run_day = _check_run_date(run_date)
    linkage = linkage or {}
    excluded_keys = frozenset(exclusion_keys)
    seen_keys = [obj.get("key") for obj in objects]
    if len(set(seen_keys)) != len(seen_keys):
        # A listing cannot contain a key twice; duplicates
        # would double-count buckets, bytes, and caps.
        raise ValueError("duplicate keys in snapshot")

    entries = [
        _classify_one(obj, run_day=run_day,
                      excluded_keys=excluded_keys,
                      linkage=linkage)
        for obj in objects
    ]

    buckets = {name: [] for name in BUCKETS}
    per_prefix = {
        BODIES_PREFIX: {name: 0 for name in BUCKETS},
        BODIES_REJECTED_PREFIX: {name: 0 for name in BUCKETS},
    }
    for entry in entries:
        buckets[entry["bucket"]].append(entry)
        if entry["prefix"] in per_prefix:
            per_prefix[entry["prefix"]][entry["bucket"]] += 1

    snapshot_count = len(entries)
    bucket_counts = {name: len(buckets[name]) for name in BUCKETS}
    assert sum(bucket_counts.values()) == snapshot_count
    # Per-prefix footing includes unparseable/excluded keys
    # (prefix derived from the key string); keys outside
    # both prefixes are counted, never silently dropped.
    outside_prefix_count = sum(
        1 for entry in entries if entry["prefix"] is None)
    assert sum(sum(counts.values())
               for counts in per_prefix.values()) \
        + outside_prefix_count == snapshot_count

    def _bytes(entry):
        size = entry["size"]
        return size if isinstance(size, int) \
            and not isinstance(size, bool) and size > 0 else 0

    per_prefix_snapshot = {
        prefix: {
            "count": sum(per_prefix[prefix].values()),
            "bytes": sum(_bytes(entry) for entry in entries
                         if entry["prefix"] == prefix),
        }
        for prefix in (BODIES_PREFIX, BODIES_REJECTED_PREFIX)
    }
    snapshot_bytes = sum(_bytes(entry) for entry in entries)
    linkage_consulted_count = sum(
        1 for entry in entries if entry["linkage_consulted"])

    candidate_bytes = sum(
        entry["size"] or 0 for entry in buckets[BUCKET_CANDIDATE])
    projection = caps_projection(
        bodies_count=per_prefix_snapshot[BODIES_PREFIX]["count"],
        rejected_count=per_prefix_snapshot[
            BODIES_REJECTED_PREFIX]["count"],
        linkage_lookups=linkage_consulted_count,
    )

    blockers = []
    if bucket_counts[BUCKET_UNESTABLISHED]:
        blockers.append("age_unestablished_present")
    if projection["refuses"]:
        blockers.append("caps_projection_exceeds_cap")
    if not exclusions_reviewed:
        blockers.append("exclusions_unreviewed")
    if candidate_ceiling is None:
        blockers.append("candidate_ceiling_unset")
    elif bucket_counts[BUCKET_CANDIDATE] > candidate_ceiling:
        blockers.append("candidate_ceiling_exceeded")

    write_ready = mode == "write" and not blockers
    return {
        "protocol": "biweekly-body-expiry",
        "mode": mode,
        "credential_gate": (
            "read_only_snapshot" if mode == "dry-run"
            else "deletion_writes_enabled"),
        "run_date": run_day.isoformat(),
        "age_basis": "utc_calendar_date_diff>=15",
        "snapshot_count": snapshot_count,
        "snapshot_bytes": snapshot_bytes,
        "outside_prefix_count": outside_prefix_count,
        "per_prefix_snapshot": per_prefix_snapshot,
        "linkage_consulted_count": linkage_consulted_count,
        "exclusions_reviewed": bool(exclusions_reviewed),
        "candidate_ceiling": candidate_ceiling,
        "bucket_counts": bucket_counts,
        "per_prefix_bucket_counts": per_prefix,
        "buckets": buckets,
        "candidate_count": bucket_counts[BUCKET_CANDIDATE],
        "candidate_bytes": candidate_bytes,
        "excluded_count": bucket_counts[BUCKET_EXCLUDED],
        "caps_projection": projection,
        "blockers": blockers,
        "write_ready": write_ready,
        "deletes_nothing": not write_ready,
        "deletes_attempted": 0,
    }


def audit_keys(run_date, dispatch_id):
    """(pre-delete, completion) audit keys, sibling shape.

    ``manifests/deletion/<run-date>/<dispatch-id>.json`` and
    ``.../<dispatch-id>.completion.json`` (design sections
    5 and 8: the pre-delete log is never rewritten).
    """
    run_day = _check_run_date(run_date)
    if not isinstance(dispatch_id, str) or not dispatch_id \
            or "/" in dispatch_id or ".." in dispatch_id \
            or dispatch_id.endswith(".completion"):
        # A dispatch_id ending in ".completion" would make
        # its pre-delete key collide with the completion
        # key of the shorter dispatch_id (Data #354 nit 2).
        raise ValueError("dispatch_id must be a plain token")
    base = "%s%s/%s" % (AUDIT_PREFIX, run_day.isoformat(),
                        dispatch_id)
    return base + ".json", base + ".completion.json"


def build_pre_delete_audit(report, *, dispatch_id,
                           kill_switch_state):
    """Intended-candidates audit record (nit 3: no outcomes).

    Written before the first delete in the wiring slice; a
    crash after it leaves a log claiming candidates that
    still exist, reconciled by the next run's snapshot.
    ``record_ids`` survive the body (design section 5);
    absent linkage records ``record_id: None``.
    """
    pre_key, completion_key = audit_keys(
        report["run_date"], dispatch_id)
    candidates = report["buckets"][BUCKET_CANDIDATE]
    return {
        "key": pre_key,
        "completion_key": completion_key,
        "protocol": "biweekly-body-expiry",
        "record_type": "pre_delete_intended_candidates",
        "dispatch_id": dispatch_id,
        "run_date": report["run_date"],
        "mode": report["mode"],
        "kill_switch_state": kill_switch_state,
        "credential_gate": report["credential_gate"],
        "exclusions_reviewed": report["exclusions_reviewed"],
        "candidate_ceiling": report["candidate_ceiling"],
        "write_ready": report["write_ready"],
        "blockers": report["blockers"],
        "snapshot_count": report["snapshot_count"],
        "snapshot_bytes": report["snapshot_bytes"],
        "outside_prefix_count": report["outside_prefix_count"],
        "per_prefix_snapshot": report["per_prefix_snapshot"],
        "linkage_consulted_count":
            report["linkage_consulted_count"],
        "bucket_counts": report["bucket_counts"],
        "per_prefix_bucket_counts":
            report["per_prefix_bucket_counts"],
        "caps_projection": report["caps_projection"],
        "excluded_keys": [
            entry["key"]
            for entry in report["buckets"][BUCKET_EXCLUDED]],
        "record_ids": [
            entry["record_id"] for entry in candidates],
        "candidates": [
            {
                "key": entry["key"],
                "prefix": entry["prefix"],
                "article_id": entry["article_id"],
                "record_id": entry["record_id"],
                "size": entry["size"],
                "signals": entry["signals"],
                "youngest_signal_date":
                    entry["youngest_signal_date"],
                "youngest_age_days":
                    entry["youngest_age_days"],
            }
            for entry in candidates
        ],
    }


def build_completion_audit(report, *, dispatch_id, outcomes,
                           verification):
    """Completion record: the only place outcomes live.

    ``outcomes`` maps candidate key to ``deleted_this_run``
    or ``already_absent`` (idempotent-absent semantics);
    every candidate must carry exactly one outcome and no
    non-candidate may appear. ``verification`` is the
    re-listing result dict from the wiring slice, carried
    verbatim.
    """
    _, completion_key = audit_keys(report["run_date"], dispatch_id)
    candidates = report["buckets"][BUCKET_CANDIDATE]
    candidate_keys = [entry["key"] for entry in candidates]
    if set(outcomes) != set(candidate_keys):
        raise ValueError(
            "outcomes must cover exactly the candidate keys")
    for key, outcome in outcomes.items():
        if outcome not in ("deleted_this_run", "already_absent"):
            raise ValueError(
                "unknown outcome %r for %s" % (outcome, key))
    return {
        "key": completion_key,
        "protocol": "biweekly-body-expiry",
        "record_type": "completion",
        "dispatch_id": dispatch_id,
        "run_date": report["run_date"],
        "record_ids": [
            entry["record_id"] for entry in candidates],
        "outcomes": [
            {
                "key": entry["key"],
                "record_id": entry["record_id"],
                "outcome": outcomes[entry["key"]],
            }
            for entry in candidates
        ],
        "deleted_this_run": sum(
            1 for outcome in outcomes.values()
            if outcome == "deleted_this_run"),
        "already_absent": sum(
            1 for outcome in outcomes.values()
            if outcome == "already_absent"),
        "verification": verification,
    }
