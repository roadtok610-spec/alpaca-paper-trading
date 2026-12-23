"""Retention/decay dry-run planner (dormant prep, plan Phase 8).

Settled retention (design Draft v1.2): raw/ expires after 14 days
with visible holds for curated-linked or incident items;
normalized/ and curated/ are kept long under tiered decay, and
manifests/ are long/permanent. The plan ships the decay job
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
- normalized/, manifests/, curated/ are kept_long here; tiered
  decay of the stub layer is a separate policy, not this planner.
- Naive `now` is rejected (UTC partition pin, PR #277 nit):
  age is computed on UTC dates only.

Tombstone key layout (proposed for Primary/Data review, like the
PR 1 key layout was): tombstones/<original key>.json, so a
tombstone is findable from the key it replaces and vice versa.
"""
import re
from datetime import date, timezone

RAW_RETENTION_DAYS = 14
KEPT_LONG_PREFIXES = ("normalized/", "manifests/", "curated/")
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


def tombstone_key(key):
    """Proposed tombstone key for an expiring object key."""
    return "tombstones/%s.json" % key


def build_tombstone(obj, *, planned_at):
    """The tombstone record that would be written before a delete.

    Records what expired (key, size, sha256 when the listing
    carries it), under which rule, and when the plan was made.
    dry_run is stamped on the record itself so a tombstone from a
    rehearsal can never be mistaken for one from a real expiry.
    """
    return {
        "tombstone_key": tombstone_key(obj["key"]),
        "key": obj["key"],
        "size": obj.get("size"),
        "sha256": obj.get("sha256"),
        "reason": "raw_retention_expired",
        "raw_retention_days": RAW_RETENTION_DAYS,
        "planned_at": _iso_z(planned_at),
        "dry_run": True,
    }


def _is_held(key, holds):
    return any(key == hold or key.startswith(hold)
               for hold in holds if hold)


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
    if age_days > RAW_RETENTION_DAYS:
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
    items). Returns the plan report; deletes nothing, ever.
    """
    _require_aware(now, "now")
    plan_date = now.astimezone(timezone.utc).date()
    holds = tuple(holds)
    actions = []
    seen = set()
    for obj in objects:
        if not isinstance(obj, dict) or not obj.get("key"):
            raise ValueError(
                "each object needs a non-empty 'key', got %r" % (obj,))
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
