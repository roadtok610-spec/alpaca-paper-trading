"""Deletion lifecycle for scraped article bodies (dormant prep).

Headline-first design record (Dec 23, 2026, Ben direction via
Primary; Drive "Headline-First News Operation -- Design Record"),
section 6 retention and deletion:

- Rejected articles: body deleted immediately on Data's decision,
  deletion verified, not assumed.
- Accepted articles: body kept until the weekend purge.
- Weekend purge: a scheduled job deletes ALL bodies, verified by
  listing the body prefix after deletion and reporting the count.
- TTL failsafe for crashed runs is belt-and-suspenders only; the
  explicit accept/reject rule means no normal-path limbo. The TTL
  length is not yet ruled (design record section 10, Ben's call),
  so it is a required parameter here -- never a hardcoded default.

Bodies live at ``bodies/<YYYY-MM-DD>/<article_id>.txt`` (design
record section 5, brief/reject templates). This module is the pure
logic plus a narrow client protocol; the GitHub Actions wiring
(dispatch inputs, real R2 client, scheduling the purge) is a later
PR in the headline-first sequence. Nothing here talks to the
network, and every entrypoint defaults to dry-run: a real delete
requires the caller to pass ``dry_run=False`` explicitly, and
enabling R2 writes/deletes at all stays Ben-gated (Phase 3).

Caps arithmetic (settled caps, caps.py: <=100 Class A attempts/run;
Class A = writes/lists, deletes are free): deletes cost nothing in
either class, but every verification/snapshot listing is a Class A
attempt and is counted as such in each report, beside the delete
count -- never folded into it. Listings paginate at 1,000 keys per
page (R2 ListObjectsV2), so a listing of N keys costs
ceil(N / 1000) Class A attempts (minimum 1, including an empty
listing). Per entrypoint, worst case:

- delete_on_reject: one snapshot listing per distinct decision
  date, plus one verification listing per distinct date after the
  deletes -- 2 * (distinct dates) listings at one page each, more
  only if a single date partition exceeds 1,000 bodies.
- weekend_purge: snapshot listing of bodies/ plus post-delete
  listing -- 2 * ceil(N / 1000) Class A attempts for N bodies.
- ttl_sweep: snapshot listing plus post-delete verification
  listing -- same shape as the purge.

Callers may pass a caps.CapCounter; one Class A attempt is
reserved before each listing page is requested
(reserve-before-request, caps.py semantics), so a cap refusal
issues zero further requests. Deletes reserve nothing (free).

Fail-loud rules, never silent:

- Duplicate IDs, malformed IDs/dates, and non-reject decisions
  passed to delete_on_reject all raise before any delete is
  attempted. A delete batch is all-or-nothing at validation time.
  An ID with a reject decision record whose body is already absent
  at snapshot time is its own ``verified_absent`` state (Primary
  ruling, Dec 23): the decision record is the provenance that
  distinguishes an idempotent rerun from a typo, so the batch
  succeeds, no delete is attempted for that ID, and it is counted
  separately (``already_absent``), never as deleted-this-run. An
  ID with no decision record cannot enter this API at all --
  decisions are the input -- and a non-reject or malformed record
  still fails loudly with zero deletes.
- Verification is by listing, not by delete-call success. A body
  still present after its delete raises
  DeletionVerificationError carrying the full report, so the
  mismatch is a named alert with per-ID results, never a quiet
  partial success.
- The weekend purge deletes exactly its start-of-sweep snapshot.
  Keys appearing after the snapshot are reported, not deleted and
  not counted as verified; the verified count is measured against
  the snapshot (Data review checklist, Dec 23).
- TTL expiry of a body with no decision record is its own state,
  ``body_expired_undecided`` -- reported distinctly and never
  counted as a rejection. Bodies whose age cannot be established
  (no last-modified on the listing) are kept and flagged, never
  deleted on a guess.
"""
import re
from datetime import date, datetime, timedelta, timezone

BODIES_PREFIX = "bodies/"
BODIES_REJECTED_PREFIX = "bodies-rejected/"
BODY_PREFIXES = (BODIES_PREFIX, BODIES_REJECTED_PREFIX)
LIST_PAGE_KEYS = 1000

# Same ID contract as headline_triage: IDs that cannot break a key
# path. Anything else is refused, never sanitised into a different
# ID (which would delete a different article's body).
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_BODY_KEY_RE = re.compile(
    r"^bodies/(\d{4}-\d{2}-\d{2})/([A-Za-z0-9][A-Za-z0-9._-]*)\.txt$")
_REJECTED_BODY_KEY_RE = re.compile(
    r"^bodies-rejected/(\d{4}-\d{2}-\d{2})/"
    r"([A-Za-z0-9][A-Za-z0-9._-]*?)"
    r"(?:\.superseding-([1-9][0-9]*))?\.txt$")

# Decision spellings accepted from decision records: the body-reject
# template stamps "REJECT-BODY"; "reject" is the funnel's shorthand.
# Anything else (notably an accept) refuses the whole batch.
_REJECT_DECISIONS = ("REJECT-BODY", "reject")


class DeletionError(Exception):
    """The deletion request itself is invalid; nothing was deleted."""


class DeletionVerificationError(DeletionError):
    """Deletes were attempted but verification by listing failed.

    Carries the full report on ``.report`` so the caller can alert
    with per-ID/per-key results instead of a bare failure.
    """

    def __init__(self, message, report):
        super().__init__(message)
        self.report = report


def _check_id(value, label="article_id"):
    if not isinstance(value, str) or not _ID_RE.match(value) \
            or ".." in value:
        raise DeletionError(
            "%s %r is not a well-formed ID; refusing rather than "
            "sanitising it into a different ID" % (label, value))
    return value


def _check_date(value, label="date"):
    if isinstance(value, date) and not isinstance(value, datetime):
        return value.isoformat()
    if not isinstance(value, str):
        raise DeletionError(
            "%s %r is not an ISO date string" % (label, value))
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise DeletionError(
            "%s %r is not a valid YYYY-MM-DD date" % (label, value))
    if parsed.isoformat() != value:
        raise DeletionError(
            "%s %r is not in YYYY-MM-DD form" % (label, value))
    return value


def body_key(day, article_id):
    """R2 key for an article body: bodies/<date>/<article_id>.txt."""
    return "%s%s/%s.txt" % (
        BODIES_PREFIX, _check_date(day), _check_id(article_id))


def parse_body_key(key):
    """(date, article_id) for a well-formed body key, else None."""
    if not isinstance(key, str):
        return None
    match = _BODY_KEY_RE.match(key)
    if not match or ".." in match.group(2):
        return None
    try:
        date.fromisoformat(match.group(1))
    except ValueError:
        return None
    return match.group(1), match.group(2)


def rejected_body_key(day, article_id, version=0):
    """bodies-rejected/<date>/<article_id>.txt (layout ruling
    Dec 25, 2026): body rejects live here until weekend purge,
    so listing bodies/ shows passed/briefed candidates only.

    ``version`` >= 1 is the versioned destination for a
    resurfaced changed-content reject (cycle-47 Salty Donut,
    Data #pipeline ts 1798865434.519349 / QA
    ts 1798865902.639959): ``<article_id>.superseding-<n>.txt``
    beside the preserved prior copy, never overwriting it and
    never a manual delete of either copy.
    """
    if isinstance(version, bool) or not isinstance(version, int) \
            or version < 0:
        raise DeletionError(
            "rejected body version %r is not a non-negative int"
            % (version,))
    suffix = ".superseding-%d" % version if version else ""
    return "%s%s/%s%s.txt" % (
        BODIES_REJECTED_PREFIX, _check_date(day),
        _check_id(article_id), suffix)


def parse_rejected_body_key(key):
    """(date, article_id) for a bodies-rejected/ key, else None.

    Versioned superseding keys parse to the same article_id;
    use parse_any_body_key_versioned when the version matters.
    """
    parsed = _parse_rejected_body_key_versioned(key)
    if parsed is None:
        return None
    return parsed[0], parsed[1]


def _parse_rejected_body_key_versioned(key):
    if not isinstance(key, str):
        return None
    match = _REJECTED_BODY_KEY_RE.match(key)
    if not match or ".." in match.group(2):
        return None
    if match.group(3) is None \
            and ".superseding-" in match.group(2):
        # Malformed version (superseding-0 / superseding-x)
        # swallowed into the ID: refuse, never reinterpret.
        return None
    try:
        date.fromisoformat(match.group(1))
    except ValueError:
        return None
    return (match.group(1), match.group(2),
            int(match.group(3)) if match.group(3) else 0)


def parse_any_body_key(key):
    """(prefix, date, article_id) for either body prefix."""
    parsed = parse_any_body_key_versioned(key)
    if parsed is None:
        return None
    return parsed[:3]


def parse_any_body_key_versioned(key):
    """(prefix, date, article_id, version) for either prefix.

    Version is 0 except for versioned bodies-rejected/
    superseding copies (resurfaced changed-content rejects).
    """
    parsed = parse_body_key(key)
    if parsed is not None:
        return (BODIES_PREFIX,) + parsed + (0,)
    parsed = _parse_rejected_body_key_versioned(key)
    if parsed is not None:
        return (BODIES_REJECTED_PREFIX,) + parsed
    return None


class _Lister:
    """Paginated prefix listing over the client protocol.

    Client protocol (the Actions wiring supplies the real R2
    client; tests supply fakes and the mock adapter below):

    - ``list_page(prefix, continuation_token=None)`` ->
      {"objects": [{"key": str, "size": int (optional),
                    "last_modified": aware datetime (optional)}],
       "continuation_token": str | None}
    - ``delete_object(key)`` -> anything; success is never trusted
      without the verification listing. Contract (pinned Dec 23,
      Pipeline/Data review): delete is idempotent-success for an
      absent key, S3/R2-style -- a key that vanishes between
      snapshot and delete (concurrent purge/retry) must not raise
      merely for being absent; the verification listing then
      classifies it. The mock already behaves this way. Any other
      delete_object exception propagates as a failure: it is never
      reclassified ``verified_absent``, because absence is proven
      by listing, not inferred from an error.

    Every page requested is one Class A attempt: counted in
    ``class_a_list_attempts``, broken down per phase in
    ``class_a_list_pages_by_phase`` (snapshot / post_delete), and
    reserved against the optional cap counter before the request
    is issued.
    """

    def __init__(self, client, cap_counter=None):
        self.client = client
        self.cap_counter = cap_counter
        self.class_a_list_attempts = 0
        self.class_a_list_pages_by_phase = {
            "snapshot": 0, "post_delete": 0}

    def list_prefix(self, prefix, phase="snapshot"):
        objects = []
        token = None
        while True:
            if self.cap_counter is not None:
                self.cap_counter.reserve(class_a=1)
            self.class_a_list_attempts += 1
            self.class_a_list_pages_by_phase[phase] = \
                self.class_a_list_pages_by_phase.get(phase, 0) + 1
            page = self.client.list_page(prefix, token)
            if not isinstance(page, dict) \
                    or not isinstance(page.get("objects"), list):
                raise DeletionError(
                    "list_page(%r) returned a malformed page %r; "
                    "refusing to act on an unreadable listing"
                    % (prefix, page))
            for obj in page["objects"]:
                if not isinstance(obj, dict) \
                        or not isinstance(obj.get("key"), str) \
                        or not obj["key"].startswith(prefix):
                    raise DeletionError(
                        "listing for %r contains an object outside "
                        "the prefix or without a key: %r; refusing "
                        "to act on it" % (prefix, obj))
                objects.append(obj)
            token = page.get("continuation_token")
            if not token:
                return objects


class MockR2Adapter:
    """Adapt pipeline.mock_r2.MockR2 to the client protocol.

    The mock's list_objects caps at 1,000 keys with no continuation
    token and carries no last-modified, so this adapter is a single
    page and fails loudly if that page comes back full: at exactly
    1,000 keys it cannot prove the listing is complete, and acting
    on a possibly-truncated snapshot is how bodies survive a purge
    unreported. TTL sweeps over the mock therefore flag every body
    missing_last_modified (kept, never guessed) -- TTL behaviour is
    tested against a fake client that carries timestamps, which is
    what the real R2 listing provides.
    """

    def __init__(self, mock):
        self.mock = mock

    def list_page(self, prefix, continuation_token=None):
        if continuation_token:
            raise DeletionError(
                "mock R2 has no continuation tokens; a listing "
                "needing a second page cannot be served by the mock")
        objects = self.mock.list_objects(
            prefix=prefix, max_keys=LIST_PAGE_KEYS)
        if len(objects) >= LIST_PAGE_KEYS:
            raise DeletionError(
                "mock listing for %r returned a full %d-key page; "
                "completeness cannot be proven without pagination, "
                "refusing to act on a possibly-truncated snapshot"
                % (prefix, LIST_PAGE_KEYS))
        return {"objects": objects, "continuation_token": None}

    def delete_object(self, key):
        return self.mock.delete_object(key)


def _checked_decisions(decisions):
    """Validate decision records; return [(article_id, day, key)].

    A bare string would iterate characters; refuse it like the
    other ingest modules refuse bare-string lists.
    """
    if isinstance(decisions, (str, bytes)) or decisions is None:
        raise DeletionError(
            "decisions must be an iterable of decision records, "
            "not %r" % (decisions,))
    checked = []
    seen = set()
    for record in decisions:
        if not isinstance(record, dict):
            raise DeletionError(
                "each decision record must be a dict, got %r"
                % (record,))
        article_id = _check_id(record.get("article_id"))
        day = _check_date(record.get("date"))
        decision = record.get("decision")
        if decision not in _REJECT_DECISIONS:
            raise DeletionError(
                "decision for article_id %r is %r, not a body "
                "reject %s; refusing the whole batch -- "
                "delete-on-reject must never delete an accepted "
                "or undecided body"
                % (article_id, decision, _REJECT_DECISIONS))
        if article_id in seen:
            raise DeletionError(
                "duplicate article_id %r in decision records"
                % article_id)
        seen.add(article_id)
        checked.append((article_id, day, body_key(day, article_id)))
    return checked


def delete_on_reject(client, decisions, *, dry_run=True,
                     cap_counter=None):
    """Delete bodies for body-reject decisions, verified by listing.

    ``decisions`` is an iterable of records with article_id, date,
    and decision (see _checked_decisions). Records validate before
    any listing or delete: malformed/duplicate/non-reject records
    raise with zero deletes. Against the snapshot listing of each
    decision date's partition, a reject-record ID whose body is
    already absent is ``verified_absent`` (idempotent rerun;
    counted in ``already_absent``, never deleted-this-run), while
    present bodies are deleted. Dry-run (the default) reports what
    would be deleted and deletes nothing. A real run deletes, then
    re-lists each partition; any body still present raises
    DeletionVerificationError with the report attached.
    """
    checked = _checked_decisions(decisions)
    lister = _Lister(client, cap_counter)
    report = {
        "operation": "delete_on_reject",
        "dry_run": bool(dry_run),
        "requested": len(checked),
        "deletes_attempted": 0,
        "already_absent": 0,
        # Stable schema: present (0) in dry-run reports too, so
        # wiring never has to .get() around a missing key.
        "verified_absent": 0,
        "class_a_list_attempts": 0,
        "class_a_list_pages_by_phase": {
            "snapshot": 0, "post_delete": 0},
        "results": [],
    }
    days = sorted({day for _id, day, _key in checked})
    present = {}
    for day in days:
        for obj in lister.list_prefix(BODIES_PREFIX + day + "/"):
            present[obj["key"]] = obj
    report["class_a_list_attempts"] = lister.class_a_list_attempts
    report["class_a_list_pages_by_phase"] = dict(
        lister.class_a_list_pages_by_phase)
    for article_id, day, key in checked:
        if key not in present:
            # Reject decision record exists (validated above) but
            # the body is already gone: idempotent rerun state.
            report["already_absent"] += 1
            report["results"].append({
                "article_id": article_id,
                "date": day,
                "key": key,
                "state": "verified_absent",
                "verified_absent": True,
            })
            continue
        result = {
            "article_id": article_id,
            "date": day,
            "key": key,
            "state": "would_delete" if dry_run else "deleted",
            "verified_absent": None,
        }
        report["results"].append(result)
        if not dry_run:
            report["deletes_attempted"] += 1
            client.delete_object(key)
    if dry_run:
        return report
    if report["deletes_attempted"] == 0:
        # Every body was already absent at snapshot; that listing
        # is the verification, so no post-delete listing is spent.
        report["verified_absent"] = 0
        return report
    still_present = set()
    for day in days:
        for obj in lister.list_prefix(
                BODIES_PREFIX + day + "/", phase="post_delete"):
            still_present.add(obj["key"])
    report["class_a_list_attempts"] = lister.class_a_list_attempts
    report["class_a_list_pages_by_phase"] = dict(
        lister.class_a_list_pages_by_phase)
    failed = []
    for result in report["results"]:
        if result["state"] == "verified_absent":
            continue
        result["verified_absent"] = result["key"] not in still_present
        if not result["verified_absent"]:
            result["state"] = "still_present"
            failed.append(result["article_id"])
    report["verified_absent"] = (
        len(checked) - report["already_absent"] - len(failed))
    if failed:
        raise DeletionVerificationError(
            "delete-on-reject verification failed: bodies still "
            "present after delete for article_ids %s; see report"
            % ", ".join(sorted(failed)), report)
    return report


def _sha256_hex(body):
    import hashlib
    return hashlib.sha256(body).hexdigest()


def audit_bodies(client, *, dates=None, reject_decision_ids=None,
                 cap_counter=None):
    """bodies/ = passed-only invariant audit over body prefixes.

    Lists bodies/ and bodies-rejected/ (whole prefixes, or the
    given date partitions) and flags, with IDs, every
    ``bodies_invariant_violation``: the same article_id in both
    prefixes for a date (crash between copy and delete, or a
    failed delete -- bodies/ cannot be read as passed-only),
    and, when ``reject_decision_ids`` is supplied, a
    bodies-rejected/ occupant with no reject decision record
    (delete succeeded but the record is missing, or an
    undecided body was filed as rejected). Returns the counted
    report; deletes nothing. Listing pages are Class A,
    reserved before request like the other entrypoints.

    Wiring status: no production caller yet -- the
    maximize-passes cycle PR is the deferred caller that will
    supply reject decisions and surface this report, so the
    fixtures here are not live coverage until that lands.
    ``reject_decision_ids`` entries may be plain article_ids
    (match any date) or ``(date, article_id)`` pairs (match
    that date only); unparseable keys under either body prefix
    are flagged, never silently skipped.
    """
    lister = _Lister(client, cap_counter)
    if dates is None:
        prefixes = list(BODY_PREFIXES)
    else:
        prefixes = [
            prefix + _check_date(day) + "/"
            for prefix in BODY_PREFIXES for day in dates]
    present = {BODIES_PREFIX: {}, BODIES_REJECTED_PREFIX: {}}
    violations = []
    for prefix in prefixes:
        for obj in lister.list_prefix(prefix):
            parsed = parse_any_body_key(obj["key"])
            if parsed is None:
                violations.append({
                    "article_id": obj["key"], "date": None,
                    "reason": "unparseable_body_key",
                    "key": obj["key"],
                })
                continue
            owner, day, article_id = parsed
            # Versioned superseding copies group with the base
            # copy: one article, several preserved bodies.
            present[owner].setdefault(
                (day, article_id), []).append(obj["key"])
    for day, article_id in sorted(
            set(present[BODIES_PREFIX])
            & set(present[BODIES_REJECTED_PREFIX])):
        rejected_keys = sorted(
            present[BODIES_REJECTED_PREFIX][(day, article_id)])
        violations.append({
            "article_id": article_id, "date": day,
            "reason": "in_both_body_prefixes",
            "bodies_key":
                present[BODIES_PREFIX][(day, article_id)][0],
            "bodies_rejected_key": rejected_keys[0],
            "bodies_rejected_keys": rejected_keys,
        })
    if reject_decision_ids is not None:
        decided_ids = set()
        decided_pairs = set()
        for entry in reject_decision_ids:
            if isinstance(entry, (tuple, list)):
                day, article_id = entry
                decided_pairs.add((
                    _check_date(day),
                    _check_id(article_id,
                              "reject decision article_id")))
            else:
                decided_ids.add(_check_id(
                    entry, "reject decision article_id"))
        for (day, article_id), keys in sorted(
                present[BODIES_REJECTED_PREFIX].items()):
            if article_id not in decided_ids and \
                    (day, article_id) not in decided_pairs:
                violations.append({
                    "article_id": article_id, "date": day,
                    "reason": "rejected_body_without_decision_record",
                    "bodies_rejected_key": sorted(keys)[0],
                    "bodies_rejected_keys": sorted(keys),
                })
    return {
        "operation": "audit_bodies",
        "bodies_invariant_violation": len(violations),
        "bodies_invariant_violation_ids": sorted(
            {v["article_id"] for v in violations}),
        "violations": violations,
        "class_a_list_attempts": lister.class_a_list_attempts,
    }


def move_on_reject(client, decisions, *, dry_run=True,
                   cap_counter=None):
    """Move rejected bodies bodies/ -> bodies-rejected/, verified.

    Layout ruling Dec 25, 2026 (Ben via Primary, #pipeline
    ts 1798229850.534289) supersedes delete-on-reject-
    immediately: rejected bodies are retained in
    bodies-rejected/ until the weekend purge, so bodies/ lists
    passed/briefed candidates only. Per decision (validated
    exactly like delete_on_reject, before any request):

    - body only in bodies/: read it (Class B), Put the copy to
      bodies-rejected/ (Class A + Put, reserved before
      request), read the copy back (Class B) and require
      size+sha256 equality with the original, delete the
      original (free, counted), verify absent by listing
      (Class A). All four operations are cap-counted.
    - body only in bodies-rejected/ (base and/or versioned
      copies): already_moved (idempotent rerun; the reject
      record is the provenance).
    - body in both, a bodies-rejected/ copy byte-identical
      (crash between verified copy and delete, or a prior
      failed delete): bodies_invariant_violation named with
      the ID, delete resumed on size+sha256 equality only.
    - body in both, every bodies-rejected/ copy different
      (resurfaced changed-content reject, cycle-47 Salty
      Donut): the new copy moves to the next versioned
      bodies-rejected key ``<article_id>.superseding-<n>.txt``
      (Put + read-back verify, counted like a normal move),
      preserving every prior copy, then the bodies/ original
      is deleted. No copy is overwritten and no manual delete
      is needed; a completed versioned move clears the
      violation, a failed Put-verify/delete names it.
    - body in neither: verified_absent (already_absent count),
      as delete_on_reject pinned.

    A delete that fails or leaves the original present raises
    DeletionVerificationError carrying the report, whose
    ``bodies_invariant_violation`` count/IDs name the duplicate
    and whose per-ID ``move_completed`` is False -- nothing may
    claim the move completed. Dry-run lists both prefixes and
    reports would_move / would_move_versioned (the versioned
    destination it would use if content differs; an identical
    copy resumes the delete instead, decided on read in write
    mode), touching nothing.
    """
    checked = _checked_decisions(decisions)
    for method in ("get_object", "put_object", "delete_object"):
        if not callable(getattr(client, method, None)):
            raise DeletionError(
                "move client must provide get_object/put_object/"
                "delete_object/list_page; missing %s" % method)
    lister = _Lister(client, cap_counter)
    report = {
        "operation": "move_on_reject",
        "dry_run": bool(dry_run),
        "requested": len(checked),
        "moved": 0,
        "already_moved": 0,
        "already_absent": 0,
        "puts_attempted": 0,
        "deletes_attempted": 0,
        "bodies_invariant_violation": 0,
        "bodies_invariant_violation_ids": [],
        "class_a_list_attempts": 0,
        "class_a_list_pages_by_phase": {
            "snapshot": 0, "post_delete": 0},
        "results": [],
    }
    days = sorted({day for _id, day, _key in checked})
    present = {}
    for prefix in BODY_PREFIXES:
        for day in days:
            for obj in lister.list_prefix(prefix + day + "/"):
                present[obj["key"]] = obj

    def _reserve(**kwargs):
        if cap_counter is not None:
            cap_counter.reserve(**kwargs)

    def _read(key):
        _reserve(class_b=1)
        body = client.get_object(key)
        if isinstance(body, (bytearray, memoryview)):
            body = bytes(body)
        if not isinstance(body, bytes):
            raise DeletionError(
                "body %r read back as %r, not bytes; refusing "
                "to move an unreadable body"
                % (key, type(body).__name__))
        return body

    # Existing bodies-rejected/ copies per (date, article_id),
    # base (version 0) plus versioned superseding copies.
    rejected_copies = {}
    for present_key in present:
        parsed = _parse_rejected_body_key_versioned(present_key)
        if parsed is not None:
            copy_day, copy_id, copy_version = parsed
            rejected_copies.setdefault(
                (copy_day, copy_id), []).append(
                    (copy_version, present_key))
    for copies in rejected_copies.values():
        copies.sort()

    violations = []
    failed = []
    for article_id, day, key in checked:
        dest = rejected_body_key(day, article_id)
        copies = rejected_copies.get((day, article_id), [])
        in_bodies = key in present
        in_rejected = bool(copies)
        result = {
            "article_id": article_id, "date": day, "key": key,
            "bodies_rejected_key": dest,
            "state": None, "move_completed": False,
        }
        report["results"].append(result)
        if not in_bodies and not in_rejected:
            result["state"] = "verified_absent"
            result["move_completed"] = True
            report["already_absent"] += 1
            continue
        if in_rejected and not in_bodies:
            result["state"] = "already_moved"
            result["move_completed"] = True
            report["already_moved"] += 1
            continue
        if dry_run:
            if in_rejected:
                violations.append(article_id)
                next_version = copies[-1][0] + 1
                result["state"] = "would_move_versioned"
                result["bodies_rejected_key"] = \
                    rejected_body_key(day, article_id,
                                      version=next_version)
                result["superseding_version"] = next_version
            else:
                result["state"] = "would_move"
            continue
        original = _read(key)
        identical_key = None
        for _version, copy_key in copies:
            copy = _read(copy_key)
            if len(copy) == len(original) and \
                    _sha256_hex(copy) == _sha256_hex(original):
                identical_key = copy_key
                break
        if identical_key is not None:
            # Crash window / prior failed delete: resume only
            # on content equality, never on existence alone.
            violations.append(article_id)
            result["bodies_rejected_key"] = identical_key
            result["state"] = "resumed_delete"
        else:
            if copies:
                # Resurfaced changed-content reject: land the
                # new copy at the next versioned key, every
                # prior copy preserved (cycle-47 route).
                next_version = copies[-1][0] + 1
                dest = rejected_body_key(
                    day, article_id, version=next_version)
                result["bodies_rejected_key"] = dest
                result["superseding_version"] = next_version
                moved_state = "moved_versioned"
            else:
                moved_state = "moved"
            _reserve(class_a=1, put=1, bytes_=len(original))
            report["puts_attempted"] += 1
            client.put_object(dest, original)
            copy = _read(dest)
            if len(copy) != len(original) or \
                    _sha256_hex(copy) != _sha256_hex(original):
                result["state"] = "copy_verification_failed"
                failed.append(article_id)
                # The Put landed, so the same article_id now sits
                # in both prefixes: that is exactly the duplicate
                # bodies_invariant_violation exists to name.
                if article_id not in violations:
                    violations.append(article_id)
                continue
            result["state"] = moved_state
        try:
            report["deletes_attempted"] += 1
            client.delete_object(key)
        except Exception:
            result["state"] = "move_incomplete_delete_failed"
            failed.append(article_id)
            if article_id not in violations:
                violations.append(article_id)
    report["bodies_invariant_violation"] = len(set(violations))
    report["bodies_invariant_violation_ids"] = sorted(
        set(violations))
    if dry_run:
        report["class_a_list_attempts"] = \
            lister.class_a_list_attempts
        report["class_a_list_pages_by_phase"] = dict(
            lister.class_a_list_pages_by_phase)
        return report
    if report["deletes_attempted"]:
        still_present = set()
        for day in days:
            for obj in lister.list_prefix(
                    BODIES_PREFIX + day + "/",
                    phase="post_delete"):
                still_present.add(obj["key"])
        for result in report["results"]:
            if result["state"] in ("moved", "moved_versioned",
                                   "resumed_delete"):
                if result["key"] in still_present:
                    result["state"] = \
                        "move_incomplete_delete_failed"
                    failed.append(result["article_id"])
                    if result["article_id"] not in violations:
                        violations.append(result["article_id"])
                else:
                    result["move_completed"] = True
                    report["moved"] += 1
    report["bodies_invariant_violation"] = len(set(violations))
    report["bodies_invariant_violation_ids"] = sorted(
        set(violations))
    report["class_a_list_attempts"] = lister.class_a_list_attempts
    report["class_a_list_pages_by_phase"] = dict(
        lister.class_a_list_pages_by_phase)
    if failed:
        raise DeletionVerificationError(
            "move-on-reject incomplete for article_ids %s; "
            "bodies/ is not passed-only until resolved "
            "(bodies_invariant_violation in report)"
            % ", ".join(sorted(set(failed))), report)
    return report


def weekend_purge(client, *, dry_run=True, cap_counter=None):
    """Delete ALL bodies/ + bodies-rejected/ objects (layout
    ruling Dec 25, 2026: the purge covers both prefixes),
    verified against the snapshot.

    Scheduled-job-ready entrypoint (design record section 6): the
    wiring owns the schedule and the real client; this function
    owns the snapshot/delete/verify discipline. Dry-run (default)
    snapshots and reports the count, deleting nothing. A real run
    deletes exactly the snapshot keys, re-lists the prefix, and
    reports the verified count measured against the snapshot.
    Snapshot keys still present raise DeletionVerificationError;
    keys that appeared after the snapshot are reported under
    appeared_after_snapshot, left in place for the next sweep --
    deleting keys nobody snapshotted is how a purge eats a body
    written mid-run.
    """
    lister = _Lister(client, cap_counter)
    snapshot = []
    for prefix in BODY_PREFIXES:
        snapshot.extend(lister.list_prefix(prefix))
    snapshot_keys = sorted({obj["key"] for obj in snapshot})
    report = {
        "operation": "weekend_purge",
        "dry_run": bool(dry_run),
        "snapshot_count": len(snapshot_keys),
        "snapshot_count_by_prefix": {
            prefix: sum(1 for k in snapshot_keys
                        if k.startswith(prefix))
            for prefix in BODY_PREFIXES},
        "snapshot_keys": snapshot_keys,
        "deletes_attempted": 0,
        "verified_deleted_count": None,
        "still_present": [],
        "appeared_after_snapshot": [],
        "class_a_list_attempts": lister.class_a_list_attempts,
        "class_a_list_pages_by_phase": dict(
            lister.class_a_list_pages_by_phase),
    }
    if dry_run:
        return report
    for key in snapshot_keys:
        client.delete_object(key)
        report["deletes_attempted"] += 1
    after = set()
    for prefix in BODY_PREFIXES:
        after.update(obj["key"] for obj in lister.list_prefix(
            prefix, phase="post_delete"))
    report["class_a_list_attempts"] = lister.class_a_list_attempts
    report["class_a_list_pages_by_phase"] = dict(
        lister.class_a_list_pages_by_phase)
    report["still_present"] = sorted(set(snapshot_keys) & after)
    report["appeared_after_snapshot"] = sorted(
        after - set(snapshot_keys))
    report["verified_deleted_count"] = (
        len(snapshot_keys) - len(report["still_present"]))
    if report["still_present"]:
        raise DeletionVerificationError(
            "weekend purge verification failed: %d of %d snapshot "
            "bodies still present: %s; see report"
            % (len(report["still_present"]), len(snapshot_keys),
               ", ".join(report["still_present"])), report)
    return report


def _require_aware(moment, label):
    if not isinstance(moment, datetime) or moment.tzinfo is None \
            or moment.utcoffset() is None:
        raise DeletionError(
            "%s must be a timezone-aware datetime, got %r"
            % (label, moment))
    return moment


def ttl_sweep(client, *, max_age, now, decided_ids=(),
              dry_run=True, cap_counter=None):
    """Failsafe sweep for crashed-run leftover bodies.

    ``max_age`` is required and has no default: the TTL length is
    unruled (design record section 10) and this module does not
    hardcode a ruling. ``now`` must be timezone-aware. A body older
    than max_age (strictly; exactly max_age is still inside the
    window) with no decision record is expired undecided -- its own
    state, ``body_expired_undecided``, never a rejection. Bodies
    whose article_id is in ``decided_ids`` are skipped: their
    lifecycle is delete-on-reject / weekend purge, not the
    failsafe. Bodies with no usable last-modified, or a malformed
    key, are kept and flagged -- age is never guessed.
    """
    if not isinstance(max_age, timedelta) \
            or max_age <= timedelta(0):
        raise DeletionError(
            "max_age must be a positive timedelta (the TTL length "
            "is Ben's ruling to make; this sweep takes it as a "
            "parameter), got %r" % (max_age,))
    _require_aware(now, "now")
    if isinstance(decided_ids, (str, bytes)):
        raise DeletionError(
            "decided_ids must be an iterable of article_ids, not "
            "a bare string %r" % (decided_ids,))
    decided = {_check_id(article_id, "decided article_id")
               for article_id in decided_ids}
    lister = _Lister(client, cap_counter)
    snapshot = lister.list_prefix(BODIES_PREFIX)
    report = {
        "operation": "ttl_sweep",
        "dry_run": bool(dry_run),
        "max_age_seconds": max_age.total_seconds(),
        "snapshot_count": len(snapshot),
        "deletes_attempted": 0,
        "expired_undecided": [],
        "kept": [],
        "class_a_list_attempts": lister.class_a_list_attempts,
        "class_a_list_pages_by_phase": dict(
            lister.class_a_list_pages_by_phase),
    }
    expired_keys = []
    for obj in sorted(snapshot, key=lambda o: o["key"]):
        key = obj["key"]
        parsed = parse_body_key(key)
        if parsed is None:
            report["kept"].append(
                {"key": key, "reason": "malformed_key"})
            continue
        _day, article_id = parsed
        if article_id in decided:
            report["kept"].append(
                {"key": key, "article_id": article_id,
                 "reason": "has_decision_record"})
            continue
        last_modified = obj.get("last_modified")
        if not isinstance(last_modified, datetime) \
                or last_modified.tzinfo is None \
                or last_modified.utcoffset() is None:
            report["kept"].append(
                {"key": key, "article_id": article_id,
                 "reason": "missing_last_modified"})
            continue
        age = now.astimezone(timezone.utc) - \
            last_modified.astimezone(timezone.utc)
        if age > max_age:
            expired_keys.append(key)
            report["expired_undecided"].append({
                "key": key,
                "article_id": article_id,
                "state": "body_expired_undecided",
                "age_seconds": age.total_seconds(),
                "verified_absent": None,
            })
        else:
            report["kept"].append(
                {"key": key, "article_id": article_id,
                 "reason": "within_ttl",
                 "age_seconds": age.total_seconds()})
    if dry_run:
        return report
    for key in expired_keys:
        client.delete_object(key)
        report["deletes_attempted"] += 1
    after = {obj["key"] for obj in lister.list_prefix(
        BODIES_PREFIX, phase="post_delete")}
    report["class_a_list_attempts"] = lister.class_a_list_attempts
    report["class_a_list_pages_by_phase"] = dict(
        lister.class_a_list_pages_by_phase)
    failed = []
    for entry in report["expired_undecided"]:
        entry["verified_absent"] = entry["key"] not in after
        if not entry["verified_absent"]:
            failed.append(entry["key"])
    if failed:
        raise DeletionVerificationError(
            "TTL sweep verification failed: expired bodies still "
            "present after delete: %s; see report"
            % ", ".join(sorted(failed)), report)
    return report
