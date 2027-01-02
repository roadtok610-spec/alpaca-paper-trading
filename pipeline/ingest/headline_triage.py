"""Headline triage: Data decides, code generates the log.

Headline-first design record (Dec 23, 2026, Ben direction via
Primary; Drive "Headline-First News Operation — Design Record"):
Data scans a run's headlines and returns reject IDs and survivor
IDs as workflow_dispatch inputs. Code -- never Data -- generates
``rejects-headline.txt`` programmatically from the run's records
(template v3: no reason recorded, the rejection is the record),
verifies the IDs against the run manifest, and enforces the
completeness invariant every run:

    headline rejects + ranked pool + not-selected-below-pool
    + already_curated + stale_drop = items seen
    (maximize-passes ruling,
    Primary #curation ts 1798301316.074459: the pool is ranked
    by headline merit, order = rank; below-pool is NOT a
    reject -- it is never indexed, never in reject stats, and
    resurfaces next cycle through normal dedupe)

Unknown, duplicate, overlapping, or missing IDs fail loudly, never
silently -- a limbo article (in neither list) is impossible by
construction. Code also samples headline rejects deterministically
per run for Data's false-negative audit.

This module is pure: no network, no R2, no writes. The GitHub
Actions wiring that feeds it (dispatch inputs, reading the manifest
and normalized batches from R2, putting the log under
``curated/<date>/<run-id>/``) is a later PR in the headline-first
sequence and stays dry-run until Ben enables writes (Phase 3
gate). Dormant by construction, like the rest of ingest.
"""
import hashlib
import re
from datetime import date

# record_id is a hex digest today, but the triage contract only
# needs IDs that cannot break a log line or a curated key path.
# Anything else is refused, never sanitised into a different ID.
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SPLIT_RE = re.compile(r"[,\s]+")

# Maximize-passes starting hypothesis (Primary ruling
# #curation ts 1798301316.074459): pool 24 / target_fetchable
# 12, waves 10/7/7 inside one dispatch. Not evidence-sized;
# per-cycle yield reporting is what sizes them. Priors are
# tiebreak-only, default-keep, no code priors table in v1.
MAX_RANKED_POOL = 24
TARGET_FETCHABLE = 12
WAVE_TRANCHES = (10, 7, 7)
# Elapsed scrape budget inside the 5-minute workflow timeout;
# a starting hypothesis like the pool numbers, reported via
# the time_budget stop reason when it binds.
WAVE_TIME_BUDGET_SECONDS = 240


class TriageError(Exception):
    """Data's ID lists do not partition the run's items."""


def _check_id(value, label="article_id"):
    if not isinstance(value, str) or not _ID_RE.match(value) \
            or ".." in value:
        raise TriageError(
            "%s %r is not a well-formed ID; refusing rather than "
            "sanitising it into a different ID" % (label, value))
    return value


def parse_id_list(text):
    """Parse a workflow_dispatch ID list (comma/whitespace separated).

    Empty input is an empty list (a run where Data rejected or kept
    everything is legitimate). Duplicates and malformed IDs fail
    loudly.
    """
    if text is None:
        return []
    if not isinstance(text, str):
        raise TriageError("ID list must be text, got %r" % type(text))
    ids = [part for part in _SPLIT_RE.split(text.strip()) if part]
    seen = set()
    for article_id in ids:
        _check_id(article_id)
        if article_id in seen:
            raise TriageError(
                "duplicate article_id %r in submitted list"
                % article_id)
        seen.add(article_id)
    return ids


def manifest_record_ids(manifest):
    """The run's item IDs, from the manifest's per-source record_ids.

    Order is manifest order (source by source). A duplicate across
    sources or a source entry without record_ids fails loudly: the
    manifest is the authority Data's lists are checked against, so
    an ambiguous manifest must never be guessed around.
    """
    if not isinstance(manifest, dict) \
            or not isinstance(manifest.get("sources"), list):
        raise TriageError(
            "manifest has no sources list; cannot verify triage "
            "against it")
    ids = []
    seen = set()
    for source in manifest["sources"]:
        if not isinstance(source, dict) \
                or not isinstance(source.get("record_ids"), list):
            raise TriageError(
                "manifest source %r has no record_ids list"
                % (source.get("source") if isinstance(source, dict)
                   else source,))
        for article_id in source["record_ids"]:
            _check_id(article_id)
            if article_id in seen:
                raise TriageError(
                    "article_id %r appears twice in the manifest"
                    % article_id)
            seen.add(article_id)
            ids.append(article_id)
    return ids


def _check_list(ids, label):
    # A bare string would iterate characters and a dict would
    # iterate keys; both are caller bugs, refused like the other
    # ingest modules refuse bare-string lists (Data nit, #296).
    if isinstance(ids, (str, bytes, dict)) or ids is None:
        raise TriageError(
            "%s must be an iterable of article_ids, not %r"
            % (label, ids))
    try:
        ids = list(ids)
    except TypeError:
        raise TriageError(
            "%s must be an iterable of article_ids, not %r"
            % (label, ids))
    seen = set()
    for article_id in ids:
        _check_id(article_id)
        if article_id in seen:
            raise TriageError(
                "duplicate article_id %r in %s" % (article_id, label))
        seen.add(article_id)
    return ids


def validate_triage(manifest, *, reject_ids, survivor_ids=None,
                    ranked_pool_ids=None, below_pool_ids=(),
                    already_curated_ids=(), stale_drop_ids=()):
    """Enforce the four-bucket partition = items seen, ID-level.

    Buckets, in explicit classification precedence (Data/QA
    conditions, Primary ruling ts 1798301316.074459):

    1. ``already_curated`` -- code-filtered before headline
       triage (cross-tick dedupe exact pair already decided);
    2. ``headline_reject`` -- Data's headline decision;
    3. ``ranked_pool`` -- Data's ranked survivors, order =
       rank preserved verbatim (``survivor_ids`` is the legacy
       alias for this bucket);
    4. ``not_selected_below_pool`` -- neither rejected nor
       pooled: undecided, never indexed, never in reject
       stats, resurfaces next cycle;
    5. ``stale_drop`` -- code-derived EDGAR stale drops
       (edgar_triage.py; Ben Jan 1 always-pass rule): decided
       without a body read, indexed under its own kind at
       close, never a headline/body reject.

    Precedence is classification order for the operator, not
    silent reassignment: an ID submitted in two buckets is an
    overlap error naming the offender, never quietly moved to
    the higher-precedence bucket -- attribution is audit data.
    Unknown, duplicate, overlapping, or missing (limbo) IDs
    all raise TriageError. A pool over MAX_RANKED_POOL (24)
    refuses: max 24 scrapes/cycle is the ruled budget.
    """
    if ranked_pool_ids is not None and survivor_ids is not None:
        raise TriageError(
            "ranked_pool_ids and survivor_ids are the same "
            "bucket under two names; submit one")
    if ranked_pool_ids is None:
        ranked_pool_ids = survivor_ids if survivor_ids is not None \
            else ()
    items = manifest_record_ids(manifest)
    item_set = set(items)
    rejects = _check_list(reject_ids, "reject list")
    pool = _check_list(ranked_pool_ids, "ranked pool list")
    below = _check_list(
        below_pool_ids, "not_selected_below_pool list")
    already_curated = _check_list(
        already_curated_ids, "already_curated list")
    stale_drop = _check_list(stale_drop_ids, "stale_drop list")
    if len(pool) > MAX_RANKED_POOL:
        raise TriageError(
            "ranked pool has %d IDs, over the ruled pool cap "
            "%d (max %d scrapes/cycle); move the remainder to "
            "not_selected_below_pool, which resurfaces next "
            "cycle undecided"
            % (len(pool), MAX_RANKED_POOL, MAX_RANKED_POOL))
    submitted = rejects + pool + below + already_curated \
        + stale_drop
    unknown = [i for i in submitted if i not in item_set]
    if unknown:
        raise TriageError(
            "submitted IDs not in the run manifest: %s"
            % ", ".join(sorted(set(unknown))))
    seen = set()
    overlap = set()
    for article_id in submitted:
        if article_id in seen:
            overlap.add(article_id)
        seen.add(article_id)
    if overlap:
        raise TriageError(
            "article_ids in more than one of already_curated, "
            "headline_reject, ranked_pool, "
            "not_selected_below_pool, and stale_drop lists: %s"
            % ", ".join(sorted(overlap)))
    missing = [i for i in items if i not in seen]
    if missing:
        raise TriageError(
            "completeness broken: %d item(s) in no list "
            "(limbo): %s" % (len(missing), ", ".join(missing)))
    return {
        "items_seen": len(items),
        "headline_rejects": len(rejects),
        "ranked_pool": len(pool),
        "survivors": len(pool),
        "not_selected_below_pool": len(below),
        "already_curated": len(already_curated),
        "stale_drop": len(stale_drop),
        "complete": True,
    }


def _log_field(value):
    """One log field: pipes/newlines cannot forge extra lines."""
    text = "" if value is None else str(value)
    return " ".join(text.replace("|", "/").split())


def build_headline_reject_log(records, reject_ids,
                              stale_drop_ids=(),
                              failure_decided_ids=()):
    """Generate rejects-headline.txt (template v3) from records.

    One line per reject, in Data's submitted order:
    ``<article_id> | <headline> | <outlet> | <published> |
    REJECT-HEADLINE``. No reason is recorded. EDGAR stale
    drops (edgar_triage.py) ride the same log after the
    rejects with a ``STALE-DROP`` marker, and failure-decided
    EDGAR items (second transient / permanent read failure)
    with a ``FAILURE-DECIDED`` marker: the log is the pending
    folder's decision record before close indexes the
    stale_drop / failure_decided kinds, so an item counted
    here cannot resurrect between triage and close, and the
    markers keep both out of headline-reject stats. A
    reject/stale-drop/failure-decided ID with no matching
    normalized record, or duplicate records, fails loudly --
    the log must never invent a headline.
    """
    rejects = _check_list(reject_ids, "reject list")
    stale_drop = _check_list(stale_drop_ids, "stale_drop list")
    failure_decided = _check_list(
        failure_decided_ids, "failure_decided list")
    seen = {}
    for label, ids in (("reject", rejects),
                       ("stale_drop", stale_drop),
                       ("failure_decided", failure_decided)):
        for article_id in ids:
            if article_id in seen:
                raise TriageError(
                    "article_id %s in both %s and %s lists"
                    % (article_id, seen[article_id], label))
            seen[article_id] = label
    by_id = {}
    for record in records:
        article_id = record.get("record_id")
        _check_id(article_id)
        if article_id in by_id:
            raise TriageError(
                "duplicate record for article_id %r" % article_id)
        by_id[article_id] = record
    lines = []
    for article_id, marker in (
            [(i, "REJECT-HEADLINE") for i in rejects]
            + [(i, "STALE-DROP") for i in stale_drop]
            + [(i, "FAILURE-DECIDED")
               for i in failure_decided]):
        record = by_id.get(article_id)
        if record is None:
            raise TriageError(
                "reject article_id %r has no normalized record; "
                "refusing to invent a log line" % article_id)
        provenance = record.get("provenance") or {}
        lines.append("%s | %s | %s | %s | %s" % (
            article_id,
            _log_field(record.get("title")),
            _log_field(provenance.get("outlet_name")),
            _log_field(record.get("published_at_raw")),
            marker))
    return "".join(line + "\n" for line in lines)


def _check_curated_parts(date_str, run_id):
    if not isinstance(date_str, str) or not _DATE_RE.match(date_str):
        raise TriageError("date %r is not YYYY-MM-DD" % (date_str,))
    try:
        date.fromisoformat(date_str)
    except ValueError:
        raise TriageError("date %r is not a real date" % (date_str,))
    if not isinstance(run_id, str) or not _RUN_ID_RE.match(run_id) \
            or ".." in run_id:
        raise TriageError("run_id %r is not well-formed" % (run_id,))
    return date_str, run_id


def curated_rejects_key(date_str, run_id):
    """curated/<date>/<run-id>/rejected/rejects-headline.txt.

    Layout ruling Dec 25, 2026 (Ben via Primary, #pipeline
    ts 1798229914.044189): new writes file under accepted/ vs
    rejected/ so listing a folder says what passed. Readers
    still accept the legacy flat layout during transition
    (cross_tick_dedupe); writers never emit it again. Date and
    run_id are validated, never sanitised.
    """
    _check_curated_parts(date_str, run_id)
    return "curated/%s/%s/rejected/rejects-headline.txt" % (
        date_str, run_id)


def curated_accepted_key(date_str, run_id, article_id):
    """curated/<date>/<run-id>/accepted/<article_id>.txt (brief)."""
    _check_curated_parts(date_str, run_id)
    _check_id(article_id)
    return "curated/%s/%s/accepted/%s.txt" % (
        date_str, run_id, article_id)


def curated_rejected_key(date_str, run_id, article_id):
    """curated/<date>/<run-id>/rejected/<article_id>.reject.txt."""
    _check_curated_parts(date_str, run_id)
    _check_id(article_id)
    return "curated/%s/%s/rejected/%s.reject.txt" % (
        date_str, run_id, article_id)


def curated_rejected_correction_key(date_str, run_id, article_id,
                                    version):
    """Superseding correction record beside the preserved original.

    ``curated/<date>/<run-id>/rejected/<article_id>.reject.
    superseding-<n>.txt`` (n>=1; the original is version 0).
    Primary ruling Jan 1, 2027 (#pipeline ts 1798841157.678339):
    a defective reject record (cycle-40 CNBC stamped Body
    filepath none for a stored body) is repaired by a versioned
    correction the deletion parser accepts -- never a guarded
    delete+re-PUT of the original, which is the audit evidence
    of what went wrong. The correction carries the full template
    fields plus ``Supersedes: <previous record filename>`` and
    ``Correction reason: <one line>``; readers select the
    highest version only with the complete 0..n chain present
    (cross_tick_dedupe / deletion_actions).
    """
    _check_curated_parts(date_str, run_id)
    _check_id(article_id)
    if isinstance(version, bool) or not isinstance(version, int) \
            or version < 1:
        raise TriageError(
            "correction version %r is not a positive int"
            % (version,))
    return ("curated/%s/%s/rejected/%s.reject.superseding-%d.txt"
            % (date_str, run_id, article_id, version))


# Scrape statuses that stored a body under bodies/ (mirrors
# decision_index._SCRAPE_STORED_STATUSES; kept here so the
# record-write check has no import cycle with the index).
STORED_BODY_STATUSES = frozenset({
    "scraped", "body_materialized",
    "body_materialized_existing"})
UNSTORED_BODY_STATUSES = frozenset({
    "failed", "deferred_cap", "not_attempted_target_reached",
    "not_attempted_time_budget"})
_BODY_FILEPATH_RE = re.compile(
    r"^bodies/(\d{4}-\d{2}-\d{2})/([A-Za-z0-9][A-Za-z0-9._-]*)\.txt$")
BODY_FILEPATH_PREFIX = "r2://paper-alpaca-data/"
NO_BODY_FILEPATH = "none"


def _stored_body_key(entry):
    """Validated stored body key from a scrape result entry.

    Status and key are read together (QA prevention check,
    #pipeline ts 1798840611.259129): a stored status must carry
    the key in ``body_key`` (scrape-results shape) or ``key``
    (raw scraper shape -- cycle 40's writer keyed off the null
    ``body_key`` while the path sat in ``key``, and stamped
    filepath none for a stored body). An unstored status
    derives ``none``; a would-be ``key`` on a deferred result
    claims nothing and is ignored, but a non-null ``body_key``
    on an unstored status is an inconsistency, not a body.
    """
    if not isinstance(entry, dict):
        raise TriageError(
            "scrape result %r is not an object; refusing to "
            "derive a Body filepath from it" % (entry,))
    article_id = _check_id(entry.get("article_id"))
    status = entry.get("status")
    if status in STORED_BODY_STATUSES:
        key = entry.get("body_key") or entry.get("key")
        match = _BODY_FILEPATH_RE.match(key) \
            if isinstance(key, str) else None
        if not match or match.group(2) != article_id \
                or ".." in article_id:
            raise TriageError(
                "scrape result %s status %r is a stored-body "
                "status but carries no well-formed "
                "bodies/<date>/%s.txt key (body_key %r, key %r); "
                "refusing to stamp a Body filepath that strands "
                "the stored body at deletion time"
                % (article_id, status, article_id,
                   entry.get("body_key"), entry.get("key")))
        try:
            date.fromisoformat(match.group(1))
        except ValueError:
            raise TriageError(
                "scrape result %s stored body key %r carries "
                "an invalid date" % (article_id, key))
        return key
    if status in UNSTORED_BODY_STATUSES:
        if entry.get("body_key") is not None:
            raise TriageError(
                "scrape result %s status %r stored no body but "
                "carries body_key %r; refusing to stamp a Body "
                "filepath for a body that was never Put"
                % (article_id, status, entry.get("body_key")))
        return None
    raise TriageError(
        "scrape result %s status %r is not a known scrape "
        "status; refusing to guess whether a body was stored"
        % (article_id, status))


def derive_body_filepath(entry):
    """The Body filepath (R2) value a decision record must stamp.

    ``r2://paper-alpaca-data/bodies/<date>/<article_id>.txt``
    for a stored body, ``none`` when no body was stored.
    Record writers call this (or validate against it) before
    PUT, so a status/key/filepath inconsistency fails at write
    time, not at deletion dispatch (QA prevention check).
    """
    key = _stored_body_key(entry)
    if key is None:
        return NO_BODY_FILEPATH
    return BODY_FILEPATH_PREFIX + key


def validate_reject_record_body_fields(entry, body_filepath):
    """Fail before PUT if the stamped filepath disagrees.

    ``entry`` is the scrape result (status + body_key/key);
    ``body_filepath`` is the value about to be written into
    the record's ``Body filepath (R2):`` line. The cycle-40
    shape -- status scraped, stored key present, filepath
    ``none`` -- raises here instead of stranding the body.
    """
    derived = derive_body_filepath(entry)
    if body_filepath != derived:
        raise TriageError(
            "record Body filepath %r disagrees with scrape "
            "status %r + stored key %r (derived %r); refusing "
            "before PUT -- an inconsistent record strands the "
            "body at deletion time"
            % (body_filepath, entry.get("status"),
               entry.get("body_key") or entry.get("key"),
               derived))
    return derived


def audit_sample(reject_ids, sample_size, *, run_id):
    """Deterministic per-run sample of headline rejects for audit.

    Seeded by run_id + article_id hash, so the same run always
    samples the same rejects (reproducible audit) and different
    runs sample differently (no fixed favourites). Data full-reads
    the sample and reports how many should have survived.
    """
    ids = _check_list(reject_ids, "reject list")
    # sample_size hardening (Data nit, #296): a bool/float/str
    # size is a caller bug, and a negative size must not quietly
    # sample nothing -- both fail loudly. Zero is the explicit
    # "no audit sample this cycle".
    if not isinstance(sample_size, int) \
            or isinstance(sample_size, bool):
        raise TriageError(
            "sample_size must be an int, got %r" % (sample_size,))
    if sample_size < 0:
        raise TriageError(
            "sample_size must not be negative, got %r"
            % (sample_size,))
    if sample_size == 0:
        return []
    if sample_size >= len(ids):
        return list(ids)
    ranked = sorted(
        ids,
        key=lambda article_id: hashlib.sha256(
            ("%s:%s" % (run_id, article_id)).encode("utf-8")
        ).hexdigest())
    return ranked[:sample_size]
