"""Retention/decay dry-run planner (dormant prep, plan Phase 8).

Settled retention (design Draft v1.2): raw/ expires after 14 days
with visible holds for curated-linked or incident items;
normalized/ and curated/ are kept long under tiered decay,
manifests/ are long/permanent, and curated-index/ (the per-date
decision index + triage reports) is kept long alongside curated/
(decision-index design note section 1/6, Primary ruling
#pipeline ts 1798214721.744649 item 1: retention cover lands in
slice 1, before the first gated write under the prefix in 2a, so
no index object ever flags unknown-prefix). The plan ships the decay job
dormant and dry-run-only, like everything else: a tombstone is
written before any delete, and a dry-run report comes before the
first real deletion or any policy change.

This module is that dry-run report and nothing more. It is a pure
planner over an object listing (key/size, optional sha256): it
classifies each object keep vs expire_candidate, proposes the
tombstone key/record for candidates, and reports
deletes_attempted=0. There is deliberately no delete path here —
wiring one up is a later, separately gated change (Ben's call),
and it must consume a reviewed plan like this one, never scan and
delete in one step.

Fail-closed rules:
- Only raw/ can ever be an expire candidate, and only when its
  UTC date partition (raw/<YYYY-MM-DD>/..., pinned in PR 1) is
  more than RAW_RETENTION_DAYS before the plan date. Exactly 14
  days old is still inside the window.
- An unparseable raw partition, an unknown prefix, or a held key
  is kept and flagged with its reason — never expired on a guess.
- normalized/, manifests/, curated/, curated-index/ are
  kept_long here; tiered
  decay of the stub layer is a separate policy, not this planner.
- Naive `now` is rejected (UTC partition pin, PR #277 nit):
  age is computed on UTC dates only.

Tombstone key layout (Primary ruling on PR #286, adopting Data's
review nit): manifests/tombstones/<original key>.json, so a
tombstone is findable from the key it replaces and vice versa,
sits inside the read-Worker allowlist with no amendment, and is
kept_long here rather than self-flagging as an unknown prefix.
"""
import re
from datetime import date, timezone

RAW_RETENTION_DAYS = 14
KEPT_LONG_PREFIXES = (
    "normalized/", "manifests/", "curated/", "curated-index/")
_RAW_PARTITION_RE = re.compile(r"^raw/(\d{4}-\d{2}-\d{2})/")


def _require_aware(moment, label):
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError(
            "%s must be timezone-aware, got naive %r" % (label, moment))
    return moment


def _iso_z(moment):
    _require_aware(moment, "timestamp")
    return moment.astimezone(timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def _require_key(obj):
    if not isinstance(obj, dict):
        raise ValueError(
            "each object must be a dict, got %r" % (obj,))
    key = obj.get("key")
    if not isinstance(key, str) or not key:
        raise ValueError(
            "each object needs a non-empty string 'key', got %r"
            % (obj,))
    return key


def _require_size(obj):
    """Size is optional, but when present it must be a real byte
    count: reclaimable_bytes sums candidate sizes, so a negative,
    string, float, or bool size must fail closed, not distort or
    crash the total (Data nit 4 on PR #286)."""
    size = obj.get("size")
    if size is None:
        return None
    if isinstance(size, bool) or not isinstance(size, int) or size < 0:
        raise ValueError(
            "object 'size' must be a non-negative int, got %r for "
            "key %r" % (size, obj.get("key")))
    return size


def tombstone_key(key):
    """Tombstone key for an expiring object key."""
    if not isinstance(key, str) or not key:
        raise ValueError(
            "tombstone key needs a non-empty string key, got %r"
            % (key,))
    return "manifests/tombstones/%s.json" % key


def build_tombstone(obj, *, planned_at):
    """The tombstone record that would be written before a delete.

    Records what expired (key, size, sha256 when the listing
    carries it), under which rule, and when the plan was made.
    dry_run is stamped on the record itself so a tombstone from a
    rehearsal can never be mistaken for one from a real expiry.
    Bad input raises ValueError, like the rest of the planner
    (Data nit 3 on PR #286: this used to leak a bare KeyError).
    """
    key = _require_key(obj)
    return {
        "tombstone_key": tombstone_key(key),
        "key": key,
        "size": _require_size(obj),
        "sha256": obj.get("sha256"),
        "reason": "raw_retention_expired",
        "raw_retention_days": RAW_RETENTION_DAYS,
        "planned_at": _iso_z(planned_at),
        "dry_run": True,
    }


def _require_holds(holds):
    # A bare string would iterate characters, and a one-character
    # hold prefix-matches nearly every key (Data nit 2 on PR
    # #286). Holds are an iterable of exact keys / prefixes.
    if isinstance(holds, (str, bytes)):
        raise ValueError(
            "holds must be an iterable of keys/prefixes, not a "
            "bare string %r" % (holds,))
    checked = tuple(holds)
    for hold in checked:
        if not isinstance(hold, str) or not hold:
            raise ValueError(
                "each hold must be a non-empty string, got %r"
                % (hold,))
    return checked


def _is_held(key, holds):
    # Exact key, or a prefix that ends on a path-segment boundary:
    # a hold on ".../run-a" covers ".../run-a/batch.json" but must
    # not bleed onto the sibling ".../run-abc/..." (Data nit 2).
    for hold in holds:
        if key == hold:
            return True
        if key.startswith(hold) and (
                hold.endswith("/") or key[len(hold)] == "/"):
            return True
    return False


def _classify(obj, *, plan_date, holds):
    key = obj["key"]
    action = {
        "key": key,
        "size": obj.get("size"),
        "action": "keep",
        "reason": None,
        "age_days": None,
        "tombstone_key": None,
    }
    if _is_held(key, holds):
        action["reason"] = "held"
        return action
    if key.startswith(KEPT_LONG_PREFIXES):
        action["reason"] = "kept_long"
        return action
    if key.startswith(("bodies/", "bodies-rejected/")):
        # Scraped bodies (passed in bodies/, rejected in
        # bodies-rejected/, layout ruling Dec 25, 2026) are
        # short-lived under the biweekly body-expiry protocol
        # (docs/deletion-protocol-design.md, pure core in
        # ingest/body_expiry.py), not this planner: known
        # prefix, kept here, never an expire candidate and
        # never unknown-prefix noise. No raw/ coupling: each
        # protocol reports its own candidates.
        action["reason"] = "biweekly_body_expiry_lifecycle"
        return action
    if not key.startswith("raw/"):
        action["reason"] = "unknown_prefix"
        return action
    match = _RAW_PARTITION_RE.match(key)
    partition = None
    if match:
        try:
            partition = date.fromisoformat(match.group(1))
        except ValueError:
            partition = None
    if partition is None:
        action["reason"] = "unparseable_partition"
        return action
    age_days = (plan_date - partition).days
    action["age_days"] = age_days
    if age_days < 0:
        # A partition dated after the plan date is an anomaly
        # (clock skew or a bad writer), not "within retention":
        # keep it and flag it distinctly (Data nit 4 on PR #286).
        action["reason"] = "future_dated_partition"
    elif age_days > RAW_RETENTION_DAYS:
        action["action"] = "expire_candidate"
        action["reason"] = "raw_retention_expired"
        action["tombstone_key"] = tombstone_key(key)
    else:
        action["reason"] = "within_raw_retention"
    return action


def plan_retention(objects, *, now, holds=()):
    """Dry-run retention plan over an object listing.

    `objects` is an iterable of {"key": ..., "size": ...} dicts
    (sha256 optional). `holds` is an iterable of exact keys or
    key prefixes under a visible hold (curated-linked or incident
    items); a prefix hold only covers keys below it on a path-
    segment boundary. Returns the plan report; deletes nothing,
    ever.
    """
    _require_aware(now, "now")
    plan_date = now.astimezone(timezone.utc).date()
    holds = _require_holds(holds)
    actions = []
    seen = set()
    for obj in objects:
        _require_key(obj)
        _require_size(obj)
        if obj["key"] in seen:
            raise ValueError(
                "duplicate object key %r in listing" % obj["key"])
        seen.add(obj["key"])
        actions.append(_classify(obj, plan_date=plan_date, holds=holds))
    candidates = [a for a in actions
                  if a["action"] == "expire_candidate"]
    return {
        "dry_run": True,
        "deletes_attempted": 0,
        "planned_at": _iso_z(now),
        "raw_retention_days": RAW_RETENTION_DAYS,
        "actions": actions,
        "summary": {
            "objects_seen": len(actions),
            "expire_candidates": len(candidates),
            "kept": len(actions) - len(candidates),
            "held": sum(1 for a in actions if a["reason"] == "held"),
            "reclaimable_bytes": sum(a["size"] or 0
                                     for a in candidates),
        },
    }
