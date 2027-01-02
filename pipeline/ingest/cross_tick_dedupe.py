"""Cross-tick dedupe: code filters repeats, Data never tracks seen IDs.

Ben ruling Dec 24, 2026 (via Primary, #pipeline ts 1798150390.912049,
reassigned to QA ts 1798150424.422599): the same latest-100 window
re-fetches every q15 tick, so already-curated records are filtered
by code before headline triage. Data is not responsible for tracking
seen IDs or filtering repeats. This is a gate on the full pipeline
step 3 running.

The filter is a deterministic set difference keyed by
``(record_id, content_hash)``: an exact pair seen in a prior curated
decision is already curated; the same ``record_id`` with a changed
``content_hash`` is an edited article and resurfaces as a new version
instead of being filtered. Near-duplicates across outlets are a
separate, later problem and are not handled here.

Prior-decision source of truth (Pipeline constraint, #pipeline ts
1798151155.556639): curated decisions only -- headline-reject log
lines, briefs, and body-reject records. Prior manifests alone never
mark a record curated: a tick Data skipped was fetched, not triaged,
and its records must resurface. Manifests/normalized records are used
only to look up the ``content_hash`` a decision was made against,
keyed by the decision's own run, so an edit between the decision run
and a later tick cannot be mistaken for the curated version.

Completeness is extended, never loosened: survivors + headline
rejects + already_curated = manifest IDs, disjoint
(``headline_triage.validate_triage`` with ``already_curated_ids``).
The already_curated bucket is explicit and recorded, so a repeat
tick partitions exactly instead of failing completeness or silently
dropping repeats.

This module is pure: no network, no R2, no writes, no workflow
wiring. The read surface that feeds Data the new-ID list before
headline triage (and the triage dispatch's already_curated input as
backstop) is a separate wiring PR, kept independent of the
curation R2 store adapter (PR #304) so the two do not collide.
Two wiring decisions are pinned here for that PR, not left implicit:

- Lookback: the adapter must state its window explicitly (which
  prior curated runs it enumerates). This core takes the decision
  set it is given; it does not guess a window.
- Incomplete enumeration fails loud. A listing that cannot prove
  completeness must never be presented as "nothing curated yet":
  treating unknown as all-new is safe-but-noisy, treating it as
  all-curated would silently drop articles, and guessing either way
  hides a broken read. The adapter raises; curation stops loudly.
  Listing pages/reads are counted on the caps ledger by the adapter
  (Class A per page, Class B per read), like the other dispatches.

Unknown or malformed input fails loudly throughout: a current record
without a well-formed id/hash, a duplicate current record_id, a
decision naming a run or record the hash lookup cannot resolve, or
a curated key of an unrecognised shape. Exact duplicate prior
decision pairs collapse (union semantics across decision sources);
that is the one deliberate non-error, and it is counted in the
report.
"""
import re

from .headline_triage import TriageError, _check_id

# content_hash is "sha256:<hex>" today (canonical.content_hash;
# decision_index pins the same shape). The contract only needs a
# token that cannot be confused with a missing hash, so accept the
# optional sha256: prefix plus a bare token -- any other colon, or
# anything else malformed, is refused, never sanitised. Live dedupe
# run 51893899191 failed on the prefixed real shape when this
# pattern forbade the colon.
_HASH_RE = re.compile(r"^(?:sha256:)?[A-Za-z0-9][A-Za-z0-9._-]*$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

CURATED_PREFIX = "curated/"
HEADLINE_REJECT_LOG_NAME = "rejects-headline.txt"
# Superseding headline log (Dec 27, 2026 two-pass folder):
# ``rejects-headline.superseding-<n>.txt`` beside the
# preserved base log, paired by version with the
# superseding triage report of the same n. Selection is
# highest version with the full 0..n chain present.
_SUPERSEDING_LOG_RE = re.compile(
    r"^rejects-headline\.superseding-([1-9][0-9]*)\.txt$")
# Superseding correction record (Primary ruling Jan 1, 2027,
# #pipeline ts 1798841157.678339): beside the preserved
# original ``<article_id>.reject.txt`` (version 0), a repair
# lands as ``<article_id>.reject.superseding-<n>.txt``. It is
# NOT a second decision -- kind body_reject_correction, never
# counted in the partition -- and the deletion parser reads
# the standing version. Selection requires the complete
# 0..n chain, same discipline as the headline log.
_CORRECTION_RE = re.compile(
    r"^([A-Za-z0-9][A-Za-z0-9._-]*)\.reject\.superseding-"
    r"([1-9][0-9]*)\.txt$")


def superseding_headline_log_name(version):
    if isinstance(version, bool) or not isinstance(version, int) \
            or version < 1:
        raise DedupeError(
            "superseding version %r is not a positive int"
            % (version,))
    return "rejects-headline.superseding-%d.txt" % version


def select_headline_log(entries):
    """Standing headline-log entry from classify entries.

    ``entries`` are headline_log entries for ONE run folder.
    Returns None when empty; otherwise the highest version,
    requiring the complete 0..max chain (a superseding log
    without its preserved original is refused loud).
    """
    versions = {}
    for entry in entries:
        version = entry.get("version", 0)
        if version in versions:
            raise DedupeError(
                "run %s lists headline log version %d twice "
                "(%r, %r); refusing to pick one"
                % (entry["run_id"], version,
                   versions[version]["key"], entry["key"]))
        versions[version] = entry
    if not versions:
        return None
    top = max(versions)
    missing = [v for v in range(top + 1) if v not in versions]
    if missing:
        raise DedupeError(
            "run %s headline logs %s lack version(s) %s; a "
            "superseding log without its preserved original "
            "cannot be trusted to stand"
            % (entries[0]["run_id"],
               sorted(e["key"] for e in versions.values()),
               missing))
    return versions[top]


class DedupeError(TriageError):
    """Cross-tick dedupe input cannot be trusted; fail loudly."""


def _check_hash(value, label="content_hash"):
    if not isinstance(value, str) or not _HASH_RE.match(value) \
            or ".." in value:
        raise DedupeError(
            "%s %r is not a well-formed content hash; refusing "
            "rather than guessing whether the record is a repeat"
            % (label, value))
    return value


def _check_pair(pair, label="decision"):
    if not isinstance(pair, (tuple, list)) or len(pair) != 2:
        raise DedupeError(
            "%s %r is not a (record_id, content_hash) pair"
            % (label, pair))
    record_id, content_hash = pair
    try:
        _check_id(record_id)
    except TriageError as exc:
        raise DedupeError(str(exc))
    _check_hash(content_hash)
    return (record_id, content_hash)


def current_record_keys(records):
    """[(record_id, content_hash)] for a run's normalized records.

    Order is record order. A record that is not a dict, lacks a
    well-formed record_id/content_hash, or repeats a record_id
    fails loudly: dedupe against an ambiguous current set would
    silently drop or resurface the wrong article.
    """
    if isinstance(records, (str, bytes, dict)) or records is None:
        raise DedupeError(
            "records must be an iterable of normalized records, "
            "not %r" % (records,))
    keys = []
    seen = set()
    for record in records:
        if not isinstance(record, dict):
            raise DedupeError(
                "normalized record %r is not a dict" % (record,))
        pair = _check_pair(
            (record.get("record_id"), record.get("content_hash")),
            label="current record")
        if pair[0] in seen:
            raise DedupeError(
                "duplicate current record_id %r; refusing to "
                "dedupe an ambiguous run" % (pair[0],))
        seen.add(pair[0])
        keys.append(pair)
    return keys


def filter_already_curated(records, prior_decisions):
    """Partition a run's records into new vs already curated.

    ``records`` is the current run's normalized records;
    ``prior_decisions`` is an iterable of (record_id, content_hash)
    pairs from curated decisions (see resolve_decision_keys).
    Returns the report Data's triage is fed from:

    - ``new_ids``: records with no exact prior decision pair, in
      record order. Edited articles (known id, changed hash) are
      new and also named in ``resurfaced_ids``.
    - ``already_curated_ids``: exact repeats, in record order --
      the explicit third completeness bucket.
    - counts for both, plus ``prior_decision_pairs`` (union size)
      and ``duplicate_prior_pairs`` (exact repeats collapsed).

    Every current record lands in exactly one bucket, so
    new + already_curated = items seen by construction.
    """
    keys = current_record_keys(records)
    if isinstance(prior_decisions, (str, bytes, dict)) \
            or prior_decisions is None:
        raise DedupeError(
            "prior_decisions must be an iterable of "
            "(record_id, content_hash) pairs, not %r"
            % (prior_decisions,))
    prior_pairs = set()
    duplicate_prior = 0
    for pair in prior_decisions:
        checked = _check_pair(pair, label="prior decision")
        if checked in prior_pairs:
            duplicate_prior += 1
        prior_pairs.add(checked)
    prior_ids = {record_id for record_id, _ in prior_pairs}

    new_ids = []
    already_curated_ids = []
    resurfaced_ids = []
    for record_id, content_hash in keys:
        if (record_id, content_hash) in prior_pairs:
            already_curated_ids.append(record_id)
        else:
            new_ids.append(record_id)
            if record_id in prior_ids:
                resurfaced_ids.append(record_id)
    return {
        "items_seen": len(keys),
        "new_ids": new_ids,
        "already_curated_ids": already_curated_ids,
        "resurfaced_ids": resurfaced_ids,
        "new": len(new_ids),
        "already_curated": len(already_curated_ids),
        "resurfaced": len(resurfaced_ids),
        "prior_decision_pairs": len(prior_pairs),
        "duplicate_prior_pairs": duplicate_prior,
        "complete": len(new_ids) + len(already_curated_ids)
        == len(keys),
    }


def parse_headline_reject_log(text, *, run_id):
    """Decision entries from one rejects-headline.txt body.

    Template v3 lines are ``<article_id> | <headline> | <outlet> |
    <published> | REJECT-HEADLINE``; EDGAR stale drops ride the
    same log with a ``STALE-DROP`` marker (edgar_triage.py) and
    parse as kind ``stale_drop``, and failure-decided EDGAR
    items with a ``FAILURE-DECIDED`` marker parse as kind
    ``failure_decided`` -- never headline_reject either way,
    so a pending folder already counts both decisions in
    dedupe before close indexes them.
    Returns [{"record_id", "run_id", "kind"}]. A line
    that does not parse, or a repeated id in one log, fails loudly:
    a half-read reject log would resurface decided articles as new.
    """
    if not isinstance(run_id, str) or not _RUN_ID_RE.match(run_id) \
            or ".." in run_id:
        raise DedupeError("run_id %r is not well-formed" % (run_id,))
    if not isinstance(text, str):
        raise DedupeError(
            "reject log must be text, got %r" % type(text))
    decisions = []
    seen = set()
    for line in text.splitlines():
        if not line.strip():
            continue
        fields = [field.strip() for field in line.split("|")]
        if len(fields) != 5 or fields[4] not in (
                "REJECT-HEADLINE", "STALE-DROP",
                "FAILURE-DECIDED"):
            raise DedupeError(
                "headline reject log line %r does not match "
                "template v3; refusing to half-read it" % (line,))
        try:
            _check_id(fields[0])
        except TriageError as exc:
            raise DedupeError(str(exc))
        if fields[0] in seen:
            raise DedupeError(
                "article_id %r appears twice in one headline "
                "reject log" % (fields[0],))
        seen.add(fields[0])
        decisions.append({
            "record_id": fields[0],
            "run_id": run_id,
            "kind": {
                "REJECT-HEADLINE": "headline_reject",
                "STALE-DROP": "stale_drop",
                "FAILURE-DECIDED": "failure_decided",
            }[fields[4]],
        })
    return decisions


def classify_curated_key(key):
    """One curated/ key -> entry incl. the headline log.

    New layout (Ben ruling Dec 25, 2026, #pipeline
    ts 1798229914.044189): briefs
    ``curated/<date>/<run-id>/accepted/<article_id>.txt``,
    body/unextractable rejects
    ``.../rejected/<article_id>.reject.txt``, headline log
    ``.../rejected/rejects-headline.txt``. Legacy flat keys
    (``curated/<date>/<run-id>/<name>``) still classify, with
    ``layout="flat"``, so enumeration covers both while the
    4-date lookback can see flat runs; new writes use only
    ``layout="split"``. The log entry has kind
    ``"headline_log"`` and no record_id: it is never an article
    record. Any other shape -- stray suffix, unknown subfolder,
    extra nesting -- fails loudly rather than being ignored,
    since an unrecognised decision record ignored is an
    article resurfaced as new.
    """
    if not isinstance(key, str) or not key.startswith(CURATED_PREFIX):
        raise DedupeError(
            "curated key %r is outside %s" % (key, CURATED_PREFIX))
    parts = key[len(CURATED_PREFIX):].split("/")
    if len(parts) not in (3, 4) or not _DATE_RE.match(parts[0]) \
            or not _RUN_ID_RE.match(parts[1]) or ".." in parts[1]:
        raise DedupeError(
            "curated key %r is not curated/<YYYY-MM-DD>/<run-id>/"
            "[accepted/|rejected/]<name>" % (key,))
    date_str, run_id = parts[0], parts[1]
    if len(parts) == 3:
        layout, folder, name = "flat", None, parts[2]
    else:
        layout, folder, name = "split", parts[2], parts[3]
        if folder not in ("accepted", "rejected"):
            raise DedupeError(
                "curated key %r has unknown subfolder %r; only "
                "accepted/ and rejected/ exist in the split "
                "layout" % (key, folder))
    log_match = _SUPERSEDING_LOG_RE.match(name)
    if name.startswith("rejects-headline") \
            and name != HEADLINE_REJECT_LOG_NAME \
            and not log_match:
        # Malformed superseding log name (Data nit 2 on
        # #371): refused here by name, never reinterpreted
        # as a brief record with a nonsense article_id.
        raise DedupeError(
            "curated key %r carries a malformed headline-log "
            "name; only rejects-headline.txt or "
            "rejects-headline.superseding-<n>.txt (n>=1) "
            "stand" % (key,))
    if name == HEADLINE_REJECT_LOG_NAME or log_match:
        if folder == "accepted":
            raise DedupeError(
                "curated key %r files the headline reject log "
                "under accepted/; refusing" % (key,))
        return {"record_id": None, "run_id": run_id,
                "date": date_str, "kind": "headline_log",
                "layout": layout, "key": key,
                "version": int(log_match.group(1))
                if log_match else 0}
    correction_match = _CORRECTION_RE.match(name)
    if ".reject.superseding-" in name and not correction_match:
        # Malformed correction name: refused by name, never
        # reinterpreted as a brief with a nonsense article_id
        # (the pre-correction classifier read
        # <id>.reject.superseding-1.txt as a brief).
        raise DedupeError(
            "curated key %r carries a malformed correction "
            "name; only <article_id>.reject.superseding-<n>.txt "
            "(n>=1) stands" % (key,))
    if correction_match:
        if folder == "accepted":
            raise DedupeError(
                "curated key %r files a correction record under "
                "accepted/; folder and suffix disagree" % (key,))
        record_id = correction_match.group(1)
        try:
            _check_id(record_id)
        except TriageError as exc:
            raise DedupeError(str(exc))
        return {
            "record_id": record_id,
            "run_id": run_id,
            "date": date_str,
            "kind": "body_reject_correction",
            "layout": layout,
            "key": key,
            "version": int(correction_match.group(2)),
        }
    if name.endswith(".reject.txt"):
        record_id, kind = name[:-len(".reject.txt")], "body_reject"
        if folder == "accepted":
            raise DedupeError(
                "curated key %r files a .reject.txt record under "
                "accepted/; folder and suffix disagree" % (key,))
    elif name.endswith(".txt"):
        record_id, kind = name[:-len(".txt")], "brief"
        if folder == "rejected":
            raise DedupeError(
                "curated key %r files a brief under rejected/; "
                "folder and suffix disagree" % (key,))
    else:
        raise DedupeError(
            "curated key %r has an unrecognised decision shape; "
            "refusing to ignore it" % (key,))
    try:
        _check_id(record_id)
    except TriageError as exc:
        raise DedupeError(str(exc))
    return {
        "record_id": record_id,
        "run_id": run_id,
        "date": date_str,
        "kind": kind,
        "layout": layout,
        "key": key,
    }


def parse_curated_decision_key(key):
    """Decision entry for one curated/ key, or None for the log.

    Thin wrapper over classify_curated_key for existing
    callers: rejects-headline.txt returns None because its IDs
    live in the body (parse_headline_reject_log); returning an
    entry would pretend the log itself decided one article.
    """
    entry = classify_curated_key(key)
    if entry["kind"] in ("headline_log",
                         "body_reject_correction"):
        # Neither decided an article by itself: the log's IDs
        # live in its body, a correction repairs the original
        # record's fields without re-deciding.
        return None
    return entry


def select_standing_reject_record(entries):
    """Standing reject-record entry for ONE article in ONE run.

    ``entries`` are the classify entries for that article:
    the original body_reject (version 0) plus any
    body_reject_correction versions. Returns the highest
    version, requiring the complete 0..max chain -- a
    correction without its preserved original, or with a
    missing intermediate version, is refused loud rather
    than trusted to stand. Returns None when empty.
    """
    versions = {}
    for entry in entries:
        if entry["kind"] == "body_reject":
            version = 0
        elif entry["kind"] == "body_reject_correction":
            version = entry["version"]
        else:
            raise DedupeError(
                "entry %r is not a reject record or correction; "
                "refusing to select a standing record from it"
                % (entry.get("key"),))
        if version in versions:
            raise DedupeError(
                "article_id %r lists reject record version %d "
                "twice (%r, %r); refusing to pick one"
                % (entry["record_id"], version,
                   versions[version]["key"], entry["key"]))
        versions[version] = entry
    if not versions:
        return None
    top = max(versions)
    missing = [v for v in range(top + 1) if v not in versions]
    if missing:
        raise DedupeError(
            "article_id %r reject records %s lack version(s) "
            "%s; a correction without its preserved original "
            "chain cannot be trusted to stand"
            % (entries[0]["record_id"],
               sorted(e["key"] for e in versions.values()),
               missing))
    return versions[top]

def resolve_decision_keys(decisions, hashes_by_run):
    """Join decision entries to the hash each was decided against.

    ``hashes_by_run`` maps run_id -> {record_id: content_hash} from
    that run's manifest/normalized records -- lookup only, never a
    decision source by itself. A decision naming an unknown run or
    a record absent from that run fails loudly: guessing its hash
    could filter a version nobody curated. Returns a list of
    (record_id, content_hash) pairs for filter_already_curated;
    exact duplicates are preserved here and collapsed (counted)
    there.
    """
    if not isinstance(hashes_by_run, dict):
        raise DedupeError(
            "hashes_by_run must map run_id to a record hash map, "
            "not %r" % (hashes_by_run,))
    pairs = []
    for decision in decisions:
        if not isinstance(decision, dict):
            raise DedupeError(
                "decision %r is not a dict" % (decision,))
        record_id = decision.get("record_id")
        run_id = decision.get("run_id")
        try:
            _check_id(record_id)
        except TriageError as exc:
            raise DedupeError(str(exc))
        run_hashes = hashes_by_run.get(run_id)
        if not isinstance(run_hashes, dict):
            raise DedupeError(
                "decision for %r names run %r with no hash lookup; "
                "refusing to guess the curated version"
                % (record_id, run_id))
        if record_id not in run_hashes:
            raise DedupeError(
                "decision for %r is absent from run %r records; "
                "the decision cannot be joined to a content hash"
                % (record_id, run_id))
        pairs.append((record_id, _check_hash(run_hashes[record_id])))
    return pairs
