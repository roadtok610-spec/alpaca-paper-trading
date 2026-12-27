"""Duplicate-dispatch guard: window_key + claim stub.

Primary ruling Dec 26, 2026 (#curation thread under the cycle-5
close-out, ts 1798319121.941199), adopting Data's window_key
design and QA's claim-stub hole, with all six Data/QA pins
binding. The incident: two Primary seats dispatched the cycle-5
ingest write inside the same window (manifests b39a6640 +
dbfa29ff). Every pipeline workflow already carries a GitHub
concurrency group with cancel-in-progress: false, but that only
*serializes* the duplicate -- the second job then runs to
completion. What was missing is a fail-loud preflight before
any fetch/write, and the existing serialization is what makes
the check-then-claim below race-free for same-workflow runs.

Shape, as ruled:

- Duplicate = same ``window_key``, never
  manifest-in-last-N-minutes (a time window is an unruled knob
  and would block legitimate q15 ticks / retries). The
  canonical window_key is the q15 tick slot in UTC,
  ``YYYYMMDDTHHMMZ`` with MM in {00, 15, 30, 45} -- exactly
  what scheduled ticks derive from the clock, so a manual
  dispatch cannot bypass the guard with a differently-spelled
  key for the same slot (QA pin). It is validated, never
  sanitised into a different key: it becomes an R2 key segment.
- In write mode a claim/stub object carrying window_key +
  run_id lands before the first fetch/write, so a crashed or
  partial first run (claim, no manifest) is caught, not just a
  completed one. Claim keys are namespaced by workflow +
  window_key + run_id (``claims/<workflow>/<window>/<run>.json``)
  so ingest/triage/dedupe sharing a cycle slot do not collide
  with each other, while a second seat in the same
  workflow/window does.
- Claim-exists = fail loud, zero further writes; retry only
  via the explicit force input. Force never overwrites the
  superseded claim in place: each claim keeps its own key, and
  the forcing claim's body + the report/step summary name the
  superseded claim keys, auditable in R2 after the retry
  (Data pin). Force with the *same* run_id still fails: a
  retry must take a new run_id, so deterministic object keys
  from the crashed run are never silently overwritten by a
  different record set (QA pin -- per-workflow handling of
  pre-existing objects is stated at each call site).
- Dry-run stays write-free: no claim is put. A dry-run that
  can read the store reports an existing claim loudly in its
  report/step summary and continues read-only (shadow and
  diagnostic dry-runs stay usable); production ingest dry-run
  holds no R2 credentials, so its guard status says the check
  was not run rather than claiming a clean window.
- An incomplete claims listing (malformed page, key outside
  the prefix, duplicate key, repeating/non-string continuation
  token, store error) is outcome unknown: fail loud, zero
  writes. Listing pages reserve one Class A attempt each
  before the request; the claim Put reserves Class A + Put +
  bytes through the writer before its request (QA pin), on
  the caller's one caps ledger.
- Race-freedom relies on the workflows' existing concurrency
  groups serializing same-workflow runs (Data pin, stated
  here and in the PR): the writer's Put is not conditional
  (no create-only/If-None-Match mechanism exists in the write
  path today, and none is invented here), so removing or
  splitting a workflow's concurrency group would silently
  reopen the duplicate window. The claim key being
  run_id-scoped means a racing second claim would at least
  land as a second visible claim object, never an overwrite.

Dedupe is the deliberate exception to claiming: it is
read-only by Ben's final call (writer.R2ReadOnlyStore, no
put/delete reachable), so it cannot land a claim without
breaking that containment. It runs the same window_key
derivation/validation and a read-only claims check, records
the result in its report, and continues -- a duplicate dedupe
writes nothing and its report is deterministic for the same
manifest/curated state, so there is no duplicate-write
exposure to guard. Triage claims like ingest (write mode);
its repair semantics are stated in triage_actions.
"""
import json
import re
from datetime import datetime, timezone

WINDOW_KEY_RE = re.compile(r"^\d{8}T\d{4}Z$")
WORKFLOWS = ("ingest", "triage", "dedupe")
CLAIMS_PREFIX = "claims/"


class DuplicateGuardError(Exception):
    """The guard refuses; ``reason`` is machine-readable."""

    def __init__(self, reason, detail):
        super().__init__(detail)
        self.reason = reason
        self.detail = detail


def validate_window_key(window_key):
    """Return the canonical window_key or raise, never sanitise.

    Canonical = q15 tick slot ``YYYYMMDDTHHMMZ``, MM in
    {00, 15, 30, 45}, a real UTC date/time. The same format
    scheduled ticks derive, so manual input cannot spell the
    same slot differently to bypass the guard.
    """
    if not isinstance(window_key, str) \
            or not WINDOW_KEY_RE.match(window_key):
        raise DuplicateGuardError(
            "invalid_window_key",
            "window_key %r is not the canonical q15 slot format "
            "YYYYMMDDTHHMMZ (MM in 00/15/30/45); refusing "
            "rather than sanitising it into a different window"
            % (window_key,))
    try:
        parsed = datetime.strptime(window_key, "%Y%m%dT%H%MZ")
    except ValueError:
        raise DuplicateGuardError(
            "invalid_window_key",
            "window_key %r is not a real UTC date/time"
            % (window_key,))
    if parsed.minute % 15 != 0:
        raise DuplicateGuardError(
            "invalid_window_key",
            "window_key %r is not a q15 tick slot (MM must be "
            "00/15/30/45)" % (window_key,))
    return window_key


def derive_window_key(moment):
    """Canonical window_key for the q15 slot containing moment."""
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise DuplicateGuardError(
            "invalid_window_key",
            "cannot derive a window_key from naive %r" % (moment,))
    # Convert to UTC before flooring: flooring the local
    # minute first is wrong for minute-offset zones
    # (+05:30, -03:30), where the UTC minute differs.
    utc = moment.astimezone(timezone.utc)
    slot = utc.replace(minute=(utc.minute // 15) * 15,
                       second=0, microsecond=0)
    return slot.strftime("%Y%m%dT%H%MZ")


def window_key_from_run_id(run_id):
    """Window slot of a timestamped run_id, or None.

    Ingest run_ids are ``YYYYMMDDTHHMMSSZ-<suffix>``; the slot
    is that timestamp floored to q15. A non-timestamped run_id
    (local fixtures) derives nothing -- callers fall back to
    the manifest start or an explicit window_key.
    """
    if not isinstance(run_id, str) or len(run_id) < 16:
        return None
    try:
        parsed = datetime.strptime(run_id[:16], "%Y%m%dT%H%M%SZ")
    except ValueError:
        return None
    return derive_window_key(
        parsed.replace(tzinfo=timezone.utc))


def _validate_workflow(workflow):
    if workflow not in WORKFLOWS:
        raise DuplicateGuardError(
            "invalid_window_key",
            "duplicate-guard workflow %r is not one of %s"
            % (workflow, "/".join(WORKFLOWS)))
    return workflow


def claim_prefix(workflow, window_key):
    return "%s%s/%s/" % (
        CLAIMS_PREFIX, _validate_workflow(workflow),
        validate_window_key(window_key))


def claim_key(workflow, window_key, run_id):
    if not isinstance(run_id, str) or not run_id \
            or "/" in run_id or "\\" in run_id \
            or any(ord(ch) < 32 or ord(ch) == 127
                   for ch in run_id):
        raise DuplicateGuardError(
            "invalid_window_key",
            "run_id %r cannot name a claim object" % (run_id,))
    return "%s%s.json" % (claim_prefix(workflow, window_key),
                          run_id)


def list_claim_keys(store, workflow, window_key, caps):
    """Every claim key for the window; Class A per page.

    Incomplete = outcome unknown, fail loud: a listing that
    cannot prove completeness must never read as "no claim".
    """
    prefix = claim_prefix(workflow, window_key)
    keys = []
    seen_keys = set()
    seen_tokens = set()
    token = None
    while True:
        # Reserve before the request (attempts-counting).
        caps.reserve(class_a=1)
        try:
            page = store.list_page(prefix, token)
        except DuplicateGuardError:
            raise
        except Exception as exc:
            raise DuplicateGuardError(
                "duplicate_guard_listing_incomplete",
                "claims listing for %r failed (%s: %s); "
                "outcome unknown, refusing with zero writes"
                % (prefix, type(exc).__name__, exc)) from exc
        if not isinstance(page, dict) \
                or not isinstance(page.get("objects"), list):
            raise DuplicateGuardError(
                "duplicate_guard_listing_incomplete",
                "claims listing for %r returned a malformed "
                "page; outcome unknown, refusing with zero "
                "writes" % (prefix,))
        for obj in page["objects"]:
            if not isinstance(obj, dict) \
                    or not isinstance(obj.get("key"), str) \
                    or not obj["key"].startswith(prefix) \
                    or obj["key"] in seen_keys:
                raise DuplicateGuardError(
                    "duplicate_guard_listing_incomplete",
                    "claims listing for %r contains an unusable "
                    "or duplicate object %r; outcome unknown, "
                    "refusing with zero writes" % (prefix, obj))
            seen_keys.add(obj["key"])
            keys.append(obj["key"])
        token = page.get("continuation_token")
        if not token:
            return sorted(keys)
        if not isinstance(token, str) or token in seen_tokens:
            raise DuplicateGuardError(
                "duplicate_guard_listing_incomplete",
                "claims listing for %r returned a repeating "
                "or non-string continuation token %r; outcome "
                "unknown, refusing with zero writes"
                % (prefix, token))
        seen_tokens.add(token)


def check_claims_read_only(store, caps, *, workflow, window_key):
    """Read-only guard check (dry-run / dedupe): report, continue.

    No claim is written; an existing claim is named in the
    returned guard record for the report/step summary.
    """
    existing = list_claim_keys(store, workflow, window_key, caps)
    return {
        "workflow": workflow,
        "window_key": window_key,
        "status": ("existing_claim_read_only" if existing
                   else "no_existing_claim"),
        "force": False,
        "claim_key": None,
        "existing_claim_keys": existing,
        "superseded_claim_keys": [],
    }


def check_and_claim(store, writer, caps, *, workflow, window_key,
                    run_id, force=False, dry_run=False,
                    claimed_at=None, existing_claim_keys=None,
                    claim_id=None):
    """Check the window, then claim it (write mode) or report.

    Returns the guard record for the report/manifest. Raises
    DuplicateGuardError on a duplicate window (zero puts), an
    incomplete listing (zero puts), or a bad window_key.
    ``writer.put`` reserves the claim's Class A/Put/bytes
    before its request on the shared ledger.
    """
    if not isinstance(force, bool) or not isinstance(dry_run, bool):
        raise DuplicateGuardError(
            "invalid_window_key",
            "force/dry_run must be bools, got force=%r "
            "dry_run=%r" % (force, dry_run))
    validate_window_key(window_key)
    # claim_id names the claim object; it defaults to run_id
    # (ingest run_ids are dispatch-unique). Triage retries
    # reuse the ingest run_id by construction, so triage
    # passes a dispatch-unique claim_id -- otherwise a force
    # retry would overwrite its own superseded claim in place
    # or be blocked as same-run_id.
    own_key = claim_key(workflow, window_key,
                        claim_id or run_id)
    existing = (list(existing_claim_keys)
                if existing_claim_keys is not None
                else list_claim_keys(store, workflow,
                                     window_key, caps))
    if dry_run:
        # Write-free: report an existing claim loudly (the
        # caller surfaces it) and continue read-only.
        return {
            "workflow": workflow,
            "window_key": window_key,
            "status": ("existing_claim_dry_run" if existing
                       else "no_existing_claim_dry_run"),
            "force": force,
            "claim_key": None,
            "existing_claim_keys": existing,
            "superseded_claim_keys": [],
        }
    if own_key in existing:
        raise DuplicateGuardError(
            "duplicate_window_same_run_id",
            "claim %r already exists for window %s; a retry "
            "must take a new run_id (force does not reuse a "
            "run_id, so deterministic objects from the first "
            "run are never silently overwritten)"
            % (own_key, window_key))
    if existing and not force:
        raise DuplicateGuardError(
            "duplicate_window",
            "window %s already claimed for %s by %s; refusing "
            "before any fetch/write with zero writes. If that "
            "run crashed or is the duplicate to supersede, "
            "re-dispatch with the explicit force input and a "
            "new run_id -- force is recorded, never silent."
            % (window_key, workflow, ", ".join(existing)))
    body = json.dumps({
        "claim_version": "duplicate-guard-claim/v1",
        "workflow": workflow,
        "window_key": window_key,
        "run_id": run_id,
        "claim_id": claim_id or run_id,
        "claimed_at": claimed_at,
        "force": force,
        "superseded_claim_keys": list(existing),
    }, sort_keys=True).encode("utf-8")
    # Reserve-before-request happens inside writer.put
    # (Class A + Put + bytes on the shared ledger).
    put_result = writer.put(
        own_key, body, content_type="application/json")
    return {
        "workflow": workflow,
        "window_key": window_key,
        "status": "forced" if existing else "claimed",
        "force": force,
        "claim_key": own_key,
        "claim_size": (put_result.get("size")
                       if isinstance(put_result, dict)
                       else len(body)),
        "existing_claim_keys": existing,
        "superseded_claim_keys": list(existing),
    }
