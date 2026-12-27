"""Pre-triage cross-tick dedupe dispatch (wiring for the core).

Primary ruling Dec 25, 2026 (#pipeline ts 1798186043.025209,
adopting QA's author input), sequenced after Data closed the
curation canary rerun window (cycle report #curation
ts 1798193568.351259, ``CURATION_WRITES_ENABLED`` deleted /
dormant verified):

- Lookback: enumerate ``curated/<date>/`` for the current UTC
  date partition + previous 3 UTC dates. Exact
  ``(record_id, content_hash)`` matches only (core:
  cross_tick_dedupe.py). Incomplete/truncated enumeration
  fails loud pre-triage -- never a silently shrunk
  already_curated set.
- Read surface: this pre-triage dispatch emits the named
  report Data consumes before headline triage -- new-ID list,
  already_curated IDs + count, enumeration page count, and
  the object-read breakdown below. The already_curated list
  threads through triage_actions validation (rejects +
  survivors + already_curated = items seen, disjoint), so
  completeness arithmetic stays checkable end to end.
- Credential shape: Ben's final call Dec 25, 2026 (Primary
  #pipeline ts 1798243610.958389, superseding the read-Worker /
  dedicated-credential shape and the same-day READ_TOKEN
  note): enumeration reuses the existing R2 key pair already
  on Actions (Object Read & Write on the bucket, so reads are
  included) -- no new secret, no READ_TOKEN in Actions. The
  containment is in code: reads run only through
  ``writer.R2ReadOnlyStore`` (``list_page`` / ``get_object``
  only, no put/delete method reachable, non-GET refused
  before the transport; tests pin it). The workflow maps the
  three existing secrets into the dedupe dispatch job only;
  neither write-enable variable is consulted, because dedupe
  never writes. Missing config fails closed
  ``read_surface_unavailable`` with zero reads/writes.
  ``--store-dir`` remains the local-fixture path.

Encoding (Data questions #pipeline ts 1798188373.577139, QA
author answer ts 1798188975.025279, folded in per Data's
#307 nit):

- All three decision kinds count as already_curated:
  headline rejects, briefs, and body-reject records. Headline
  reject IDs live in each run folder's rejects-headline.txt
  body, so enumeration reads one log per run folder that has
  one (R reads); excluding them would re-triage the bulk of
  every repeat window.
- content_hash joins from the decision run's own manifest
  (sources carry parallel record_ids + content_hashes) --
  lookup only, never a decision source; a decision absent
  from its run's manifest fails loud. One manifest read per
  decision run (D reads), plus one for the current run.
  Manifests are located by listing ``manifests/<YYYYMMDD>``
  (the run date's compact prefix) and matching the
  ``-<run-id>.json`` suffix exactly, so location cost is
  bounded per date instead of listing all of manifests/.
- Read-count arithmetic, reserved before each request on
  the caps ledger and carried in the report: Class A =
  P listing pages (curated enumeration pages + manifest
  location pages); Class B = R + D + 1 object reads.
  Unreadable log/manifest fails loud the same way truncated
  enumeration does.

Named cap finding (QA's warning, arithmetic stated rather
than the lookback or decision kinds silently narrowed): if
every q15 tick were curated, the 4-date window holds
4 x 96 = 384 run folders, so R + D + 1 = 769 Class B reads
against the 500/run cap -- the dispatch would fail loud on
the cap, pre-triage, with the counts in the report. Class A
fits (~39 curated pages for ~38,800 keys at 1000/page + 4
manifest-location pages = 43 of 100). Hourly curation
(24 runs/day) is 193 Class B reads and fits; the break-even
is ~62 curated runs/day. Closing the q15 gap needs a
Primary ruling (e.g. a per-date decision index object, 4
reads instead of R + D); it is not built or assumed here.

Projection + missing-log edge (Pipeline commitment
#pipeline ts 1798190687.945679, Data-endorsed
ts 1798191982.411089, Primary deferral ruling on #307):
after enumeration and before log/manifest reads, projected
Class B reads (R + D, D at every enumerated run folder) are
checked against the remaining cap and fail loud named
pre-triage if they do not fit; the report carries the
projection and the already_curated breakdown by kind. A
decision run folder with no rejects-headline.txt fails loud
unless its manifest positively declares zero headline
rejects (``headline_rejects: 0``) -- absence vs zero is never
conflated. Listing pages P reserve Class A and reads reserve
Class B, so the full request arithmetic is P + R + D + 1.

A decision folder for the current run itself, if one already
exists (re-dispatch after triage), counts like any other:
its decided records are already_curated, so a re-run triages
only what was never decided instead of double-curating.

Duplicate-dispatch guard (Primary ruling Dec 26, 2026,
#curation thread ts 1798319121.941199): dedupe runs the same
window_key derivation/validation as ingest/triage (the run's
q15 slot; an explicit window_key must match it exactly) and a
read-only claims check for its own namespace, recorded in the
report. It lands no claim: dedupe is read-only by Ben's final
call above, and a duplicate dedupe writes nothing -- its
report is deterministic for the same manifest/curated state
-- so there is no duplicate-write exposure to claim against.
The force input is accepted and recorded for shape parity;
it bypasses nothing here because nothing is blocked.
"""
import argparse
import json
from datetime import date, datetime, timedelta, timezone

from .caps import (
    CLASS_B_PER_RUN,
    CapCounter,
    CapExceeded,
    CounterUnavailable,
)
from .duplicate_guard import (
    DuplicateGuardError,
    check_claims_read_only,
    derive_window_key,
    validate_window_key,
    window_key_from_run_id,
)
from .cross_tick_dedupe import (
    DedupeError,
    filter_already_curated,
    classify_curated_key,
    parse_headline_reject_log,
    resolve_decision_keys,
)
from .headline_triage import TriageError, curated_rejects_key
from .writer import R2StoreError, StoreObjectAbsent

LOOKBACK_DATE_PARTITIONS = 4
CURATED_PREFIX = "curated/"
MANIFESTS_PREFIX = "manifests/"


class DedupeActionsError(Exception):
    """The dispatch cannot proceed; ``reason`` is machine-readable."""

    def __init__(self, reason, detail):
        super().__init__(detail)
        self.reason = reason
        self.detail = detail


def lookback_dates(date_str):
    """[current UTC date partition + previous 3], chronological.

    ``date_str`` is the current run's UTC date (the dispatch
    date), validated as a real YYYY-MM-DD date, never
    sanitised. The window is date partitions, not a rolling
    96 hours: a decision filed under a partition older than
    date-3 is outside the ruling even if it is <96h old.
    """
    # curated_rejects_key validates date + run_id shape; the
    # run_id here is a fixed well-formed probe, only the date
    # validation is wanted.
    try:
        curated_rejects_key(date_str, "lookback-probe")
    except TriageError as exc:
        raise DedupeActionsError("invalid_date", str(exc))
    current = date.fromisoformat(date_str)
    return [
        (current - timedelta(
            days=LOOKBACK_DATE_PARTITIONS - 1 - offset)
         ).isoformat()
        for offset in range(LOOKBACK_DATE_PARTITIONS)
    ]


def _list_all_counted(store, prefix, caps):
    """(keys, pages) for every key under prefix.

    One Class A attempt reserved per page, before the request.
    A malformed page, a key outside the prefix, a duplicate
    key across pages, or a repeating/non-string continuation
    token all fail loud: a listing that cannot prove
    completeness must never be presented as complete.
    """
    keys = []
    seen_keys = set()
    seen_tokens = set()
    token = None
    pages = 0
    while True:
        caps.reserve(class_a=1)
        page = store.list_page(prefix, token)
        pages += 1
        if not isinstance(page, dict) \
                or not isinstance(page.get("objects"), list):
            raise DedupeActionsError(
                "store_listing_malformed",
                "list_page(%r) returned a malformed page; "
                "enumeration completeness cannot be proven"
                % (prefix,))
        for obj in page["objects"]:
            if not isinstance(obj, dict) \
                    or not isinstance(obj.get("key"), str) \
                    or not obj["key"].startswith(prefix):
                raise DedupeActionsError(
                    "store_listing_malformed",
                    "listing for %r contains an object outside "
                    "the prefix: %r" % (prefix, obj))
            if obj["key"] in seen_keys:
                raise DedupeActionsError(
                    "store_listing_malformed",
                    "listing for %r returned key %r twice; "
                    "enumeration completeness cannot be proven"
                    % (prefix, obj["key"]))
            seen_keys.add(obj["key"])
            keys.append(obj["key"])
        token = page.get("continuation_token")
        if not token:
            return keys, pages
        if not isinstance(token, str) or token in seen_tokens:
            raise DedupeActionsError(
                "store_listing_malformed",
                "listing for %r returned a repeating or "
                "non-string continuation token %r; refusing "
                "to loop or guess completeness"
                % (prefix, token))
        seen_tokens.add(token)


def _get_bytes(store, key, caps):
    caps.reserve(class_b=1)
    try:
        body = store.get_object(key)
    except StoreObjectAbsent:
        raise DedupeActionsError(
            "store_object_absent",
            "required object %r is absent; refusing to guess "
            "around a missing log/manifest" % (key,))
    if not isinstance(body, (bytes, bytearray)):
        raise DedupeActionsError(
            "store_object_unreadable",
            "object %r read back as %r, not bytes"
            % (key, type(body).__name__))
    return bytes(body)


def _get_json(store, key, caps):
    body = _get_bytes(store, key, caps)
    try:
        return json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise DedupeActionsError(
            "store_object_unreadable",
            "object %r is not readable JSON: %s" % (key, exc))


def _get_text(store, key, caps):
    body = _get_bytes(store, key, caps)
    try:
        return body.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise DedupeActionsError(
            "store_object_unreadable",
            "object %r is not readable UTF-8 text: %s"
            % (key, exc))


class _ManifestLocator:
    """Locate + read run manifests, counting pages and reads.

    Location lists ``manifests/<YYYYMMDD>`` once per date
    (cached: the current run and decision runs on the same
    date share the listing) and matches ``-<run-id>.json``
    exactly -- zero or multiple matches fail loud, never a
    guessed pick. Each manifest read is one Class B attempt.
    """

    def __init__(self, store, caps):
        self.store = store
        self.caps = caps
        self._listings = {}
        self.listing_pages = 0
        self.reads = 0

    def _keys_for_date(self, date_str):
        prefix = MANIFESTS_PREFIX + date_str.replace("-", "")
        if prefix not in self._listings:
            keys, pages = _list_all_counted(
                self.store, prefix, self.caps)
            self._listings[prefix] = keys
            self.listing_pages += pages
        return self._listings[prefix]

    def load(self, date_str, run_id):
        """(manifest_key, [(record_id, content_hash), ...]).

        Validates the manifest is this run's, successful, filed
        under the expected date, and carries parallel
        record_ids/content_hashes per source -- a manifest
        without hashes cannot support exact matching and fails
        loud rather than degrading to ID-only filtering.
        """
        suffix = "-%s.json" % run_id
        candidates = [k for k in self._keys_for_date(date_str)
                      if k.endswith(suffix)]
        if not candidates:
            raise DedupeActionsError(
                "manifest_not_found",
                "no manifest under %s%s ends with %r; the "
                "run_id does not name a stored run"
                % (MANIFESTS_PREFIX,
                   date_str.replace("-", ""), suffix))
        if len(candidates) > 1:
            raise DedupeActionsError(
                "manifest_ambiguous",
                "%d manifests end with %r (%s); refusing to "
                "pick one" % (len(candidates), suffix,
                              ", ".join(sorted(candidates))))
        manifest_key = candidates[0]
        manifest = _get_json(self.store, manifest_key, self.caps)
        self.reads += 1
        if not isinstance(manifest, dict) \
                or manifest.get("run_id") != run_id:
            raise DedupeActionsError(
                "manifest_run_id_mismatch",
                "manifest %r does not carry run_id %r"
                % (manifest_key, run_id))
        if manifest.get("outcome") != "success":
            raise DedupeActionsError(
                "manifest_not_success",
                "manifest %r outcome is %r; dedupe runs "
                "against successful ingest runs only"
                % (manifest_key, manifest.get("outcome")))
        started = manifest.get("started_at")
        if not isinstance(started, str) \
                or started[:10] != date_str:
            raise DedupeActionsError(
                "date_run_mismatch",
                "run %r manifest started_at %r does not match "
                "date partition %r" % (run_id, started, date_str))
        sources = manifest.get("sources")
        if not isinstance(sources, list):
            raise DedupeActionsError(
                "manifest_hashes_missing",
                "manifest %r has no sources list; record "
                "hashes cannot be joined" % (manifest_key,))
        pairs = []
        seen = set()
        for source in sources:
            if not isinstance(source, dict) \
                    or not isinstance(source.get("record_ids"),
                                      list) \
                    or not isinstance(source.get("content_hashes"),
                                      list) \
                    or len(source["record_ids"]) \
                    != len(source["content_hashes"]):
                raise DedupeActionsError(
                    "manifest_hashes_missing",
                    "manifest %r source %r does not carry "
                    "parallel record_ids/content_hashes; exact "
                    "(record_id, content_hash) matching cannot "
                    "be proven from it"
                    % (manifest_key,
                       source.get("source")
                       if isinstance(source, dict) else source))
            for record_id, content_hash in zip(
                    source["record_ids"],
                    source["content_hashes"]):
                if record_id in seen:
                    raise DedupeActionsError(
                        "manifest_record_duplicate",
                        "manifest %r lists record_id %r twice; "
                        "refusing an ambiguous hash join"
                        % (manifest_key, record_id))
                seen.add(record_id)
                pairs.append((record_id, content_hash))
        return manifest_key, pairs, manifest


def run_dedupe_dispatch(store, *, run_id, date_str, caps=None,
                        window_key=None, force_window=False):
    """One pre-triage dedupe dispatch; returns the counted report.

    ``store`` is the read-only protocol: ``list_page`` +
    ``get_object`` only. This function never puts or deletes;
    ``writes_attempted`` is 0 by construction. Order: current
    manifest first (an invalid current run fails before any
    curated enumeration is spent), then the 4-date curated
    enumeration, reject-log reads, decision-manifest hash
    joins, and the core filter. Every listing page and object
    read reserves on ``caps`` before its request.
    """
    if not callable(getattr(store, "list_page", None)) \
            or not callable(getattr(store, "get_object", None)):
        raise DedupeActionsError(
            "invalid_read_store",
            "read store must provide list_page/get_object; "
            "enumeration runs on a read-only surface only")
    if window_key is not None:
        validate_window_key(window_key)
    if not isinstance(force_window, bool):
        raise DuplicateGuardError(
            "invalid_window_key",
            "force_window must be a bool, got %r"
            % (force_window,))
    # Validate date + run_id shape before touching the store.
    try:
        curated_rejects_key(date_str, run_id)
    except TriageError as exc:
        raise DedupeActionsError("invalid_dispatch", str(exc))
    dates = lookback_dates(date_str)
    caps = caps if caps is not None else CapCounter()
    locator = _ManifestLocator(store, caps)

    manifest_key, current_pairs, _current_manifest = \
        locator.load(date_str, run_id)
    current_reads = locator.reads
    # Duplicate-guard read-only check (see module docstring):
    # derive the run's q15 slot, refuse a mismatched explicit
    # key, list this workflow's claims for the slot (one
    # Class A page reserved before the request), record and
    # continue -- dedupe writes nothing either way.
    derived_window = window_key_from_run_id(run_id)
    if derived_window is None:
        started_dt = datetime.strptime(
            _current_manifest["started_at"],
            "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        derived_window = derive_window_key(started_dt)
    if window_key is not None and window_key != derived_window:
        raise DuplicateGuardError(
            "window_key_mismatch",
            "window_key %r does not match run %r's derived "
            "slot %r; refusing a differently-keyed dispatch "
            "for the same run" % (window_key, run_id,
                                  derived_window))
    window_key = derived_window
    duplicate_guard = check_claims_read_only(
        store, caps, workflow="dedupe", window_key=window_key)
    duplicate_guard["force"] = force_window
    current_records = [
        {"record_id": record_id, "content_hash": content_hash}
        for record_id, content_hash in current_pairs]

    decisions = []
    decision_counts = {"headline_reject": 0, "brief": 0,
                       "body_reject": 0}
    reject_logs = []  # (date, run_id, key)
    run_folders = set()  # (date, run_id) with any curated key
    log_folders = set()  # (date, run_id) with a reject log
    folder_layouts = {}  # (date, run_id) -> {"flat"|"split"}
    folder_record_ids = {}  # (date, run_id) -> {record_id: kind}
    curated_pages = 0
    curated_keys = 0
    for partition in dates:
        keys, pages = _list_all_counted(
            store, CURATED_PREFIX + partition + "/", caps)
        curated_pages += pages
        curated_keys += len(keys)
        for key in sorted(keys):
            entry = classify_curated_key(key)
            folder = (partition, entry["run_id"])
            run_folders.add(folder)
            layouts = folder_layouts.setdefault(folder, set())
            layouts.add(entry["layout"])
            if len(layouts) > 1:
                # Transition rule (layout ruling Dec 25, 2026):
                # a flat run and a split run on the same date
                # both enumerate, but one run folder holding
                # both layouts is ambiguous -- which partition
                # is authoritative cannot be guessed.
                raise DedupeActionsError(
                    "mixed_curated_layout",
                    "curated run folder %s/%s holds both flat "
                    "and accepted/rejected layout keys (e.g. "
                    "%r); refusing to merge two layouts "
                    "silently" % (folder[0], folder[1], key))
            if entry["kind"] == "headline_log":
                # rejects-headline.txt: IDs live in the body;
                # the log itself is never an article record.
                reject_logs.append((partition, entry["run_id"], key))
                log_folders.add(folder)
            else:
                seen_ids = folder_record_ids.setdefault(folder, {})
                if entry["record_id"] in seen_ids:
                    raise DedupeActionsError(
                        "duplicate_decision_record",
                        "article_id %r has both %s and %s "
                        "decision records in curated run folder "
                        "%s/%s; accepted/rejected partition is "
                        "not disjoint, refusing to guess which "
                        "decision stands"
                        % (entry["record_id"],
                           seen_ids[entry["record_id"]],
                           entry["kind"], folder[0], folder[1]))
                seen_ids[entry["record_id"]] = entry["kind"]
                decisions.append(entry)
                decision_counts[entry["kind"]] += 1

    # Projection after enumeration, before triage reads
    # (Pipeline commitment #pipeline ts 1798190687.945679,
    # Data-endorsed ts 1798191982.411089): R = reject-log
    # reads, D = decision-run manifest reads (projected at
    # every enumerated run folder, the worst case), +1
    # current manifest already read. If the projection does
    # not fit the remaining Class B cap, fail loud named
    # pre-triage -- before spending the reads -- rather than
    # narrowing the lookback or decision kinds. Listing pages
    # P reserve Class A, reads reserve Class B; the report
    # carries P + R + D + 1 in full.
    projected_remaining = len(reject_logs) + len(run_folders)
    if caps.class_b_attempts + projected_remaining \
            > CLASS_B_PER_RUN:
        raise DedupeActionsError(
            "dedupe_read_cap_exceeded",
            "projected dedupe reads do not fit the Class B "
            "cap: %d already reserved + R=%d reject-log reads "
            "+ D<=%d decision-manifest reads > %d/run; "
            "failing loud pre-triage as a named finding "
            "(per-date decision index is the likely fix), "
            "never silently narrowing the lookback or "
            "decision kinds"
            % (caps.class_b_attempts, len(reject_logs),
               len(run_folders), CLASS_B_PER_RUN))

    reject_log_reads = 0
    for _partition, log_run_id, key in sorted(reject_logs):
        text = _get_text(store, key, caps)
        reject_log_reads += 1
        entries = parse_headline_reject_log(
            text, run_id=log_run_id)
        seen_ids = folder_record_ids.setdefault(
            (_partition, log_run_id), {})
        for entry in entries:
            if entry["record_id"] in seen_ids:
                raise DedupeActionsError(
                    "duplicate_decision_record",
                    "article_id %r is headline-rejected and "
                    "also has a %s record in curated run "
                    "folder %s/%s; partition is not disjoint"
                    % (entry["record_id"],
                       seen_ids[entry["record_id"]],
                       _partition, log_run_id))
            seen_ids[entry["record_id"]] = "headline_reject"
            entry["date"] = _partition
        decisions.extend(entries)
        decision_counts["headline_reject"] += len(entries)

    decision_runs = sorted({
        (entry["date"], entry["run_id"]) for entry in decisions})
    run_dates = {}
    for run_date, decision_run_id in decision_runs:
        if decision_run_id in run_dates \
                and run_dates[decision_run_id] != run_date:
            raise DedupeActionsError(
                "decision_run_ambiguous",
                "run_id %r has curated decisions under both "
                "%s and %s; the hash join is keyed by run and "
                "refusing to merge two runs' hashes"
                % (decision_run_id, run_dates[decision_run_id],
                   run_date))
        run_dates[decision_run_id] = run_date
    hashes_by_run = {}
    manifests_by_run = {}
    for run_date, decision_run_id in decision_runs:
        _key, pairs, decision_manifest = locator.load(
            run_date, decision_run_id)
        hashes_by_run[decision_run_id] = dict(pairs)
        manifests_by_run[decision_run_id] = decision_manifest

    # Missing-log edge (Pipeline ts 1798190687.945679,
    # Data-endorsed ts 1798191982.411089): a decision run
    # folder with no rejects-headline.txt fails loud unless
    # its manifest positively declares zero headline rejects
    # (headline_rejects: 0). Absence vs zero must not be
    # conflated: a missing log silently treated as zero
    # rejects shrinks already_curated exactly like truncated
    # enumeration. Triage dispatches always put the log, even
    # empty, so a folder without one is incomplete/manual.
    for run_date, folder_run_id in sorted(run_folders):
        if (run_date, folder_run_id) in log_folders:
            continue
        declared = manifests_by_run.get(folder_run_id, {}).get(
            "headline_rejects")
        if declared != 0 or isinstance(declared, bool):
            raise DedupeActionsError(
                "missing_reject_log",
                "curated run folder %s/%s has decision records "
                "but no rejects-headline.txt, and its manifest "
                "does not positively declare zero headline "
                "rejects; refusing to treat a missing log as "
                "zero rejects" % (run_date, folder_run_id))
    decision_manifest_reads = locator.reads - current_reads

    prior_pairs = resolve_decision_keys(decisions, hashes_by_run)
    filtered = filter_already_curated(current_records, prior_pairs)

    # already_curated breakdown by kind (Data consumer
    # addition, ts 1798191982.411089): unique current
    # already_curated IDs per decision kind, so the
    # all-three-kinds check is arithmetic. An ID decided
    # under two kinds in different runs counts in both, so
    # the breakdown can sum above the already_curated total.
    current_pair_set = set(current_pairs)
    kind_ids = {"headline_reject": set(), "brief": set(),
                "body_reject": set()}
    for entry in decisions:
        pair = (entry["record_id"],
                hashes_by_run[entry["run_id"]][entry["record_id"]])
        if pair in current_pair_set:
            kind_ids[entry["kind"]].add(entry["record_id"])
    already_curated_by_kind = {
        kind: len(ids) for kind, ids in kind_ids.items()}

    pages_total = curated_pages + locator.listing_pages
    reads_total = reject_log_reads + decision_manifest_reads \
        + current_reads
    report = {
        "outcome": "success",
        "run_id": run_id,
        "date": date_str,
        "manifest_key": manifest_key,
        "lookback_dates": dates,
        "decision_runs": [
            {"date": run_date, "run_id": decision_run_id}
            for run_date, decision_run_id in decision_runs],
        "decision_counts": decision_counts,
        "already_curated_by_kind": already_curated_by_kind,
        "projection": {
            "listing_pages_p": curated_pages
            + locator.listing_pages,
            "reject_log_reads_r": reject_log_reads,
            "decision_manifest_reads_d":
                decision_manifest_reads,
            "current_manifest_reads": current_reads,
            "projected_class_b_reads": reads_total,
            "class_b_cap": CLASS_B_PER_RUN,
        },
        "enumeration": {
            "curated_pages": curated_pages,
            "curated_keys": curated_keys,
            "run_folders": len(run_folders),
            "manifest_listing_pages": locator.listing_pages,
            "pages_total": pages_total,
        },
        "object_reads": {
            "reject_logs": reject_log_reads,
            "decision_manifests": decision_manifest_reads,
            "current_manifest": current_reads,
            "total": reads_total,
        },
        "window_key": window_key,
        "duplicate_guard": duplicate_guard,
        "cap_usage": caps.usage(),
        "writes_attempted": 0,
    }
    report.update(filtered)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Pre-triage cross-tick dedupe dispatch "
                    "(read-only, dormant).")
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--date", required=True,
                        help="Current run date YYYY-MM-DD (UTC).")
    parser.add_argument("--store-dir", default=None,
                        help="Local store directory (fixtures/dev "
                             "only; the workflow never passes it).")
    parser.add_argument("--window-key", default=None,
                        help="Duplicate-guard q15 slot "
                             "YYYYMMDDTHHMMZ; must match the "
                             "run's derived slot.")
    parser.add_argument("--force-window", action="store_true",
                        help="Recorded for guard-shape parity; "
                             "dedupe is read-only and blocks "
                             "nothing.")
    parser.add_argument("--report", default=None)
    args = parser.parse_args(argv)

    def emit(report, code):
        text = json.dumps(report, indent=2, sort_keys=True)
        if args.report:
            with open(args.report, "w", encoding="utf-8") as fh:
                fh.write(text + "\n")
        print(text)
        return code

    try:
        if args.store_dir:
            # Local fixtures/dev only; the workflow never
            # passes --store-dir.
            from .triage_actions import (
                LocalDirectoryStore,
                TriageActionsError,
            )
            try:
                report = run_dedupe_dispatch(
                    LocalDirectoryStore(args.store_dir),
                    run_id=args.run_id, date_str=args.date,
                    window_key=args.window_key or None,
                    force_window=args.force_window)
            except TriageActionsError as exc:
                raise DedupeActionsError(exc.reason, exc.detail)
            return emit(report, 0)
        # Actions path (Ben's final call Dec 25, 2026, Primary
        # #pipeline ts 1798243610.958389): reuse the existing
        # R2 key pair through the list/get-only read store.
        # Imported here so importing this module never pulls
        # credential handling in; the factory reads config
        # from env and fails closed named when it is absent.
        from .writer import WritePathUnavailable, make_r2_read_store
        try:
            store = make_r2_read_store()
        except WritePathUnavailable as exc:
            raise DedupeActionsError(
                "read_surface_unavailable",
                "%s. Nothing was read or written; local "
                "fixtures use --store-dir." % exc)
        report = run_dedupe_dispatch(
            store, run_id=args.run_id, date_str=args.date,
            window_key=args.window_key or None,
            force_window=args.force_window)
        return emit(report, 0)
    except (DedupeError, TriageError, DedupeActionsError,
            DuplicateGuardError,
            R2StoreError, CapExceeded, CounterUnavailable) as exc:
        return emit({
            "outcome": "failed",
            "reason": getattr(exc, "reason", type(exc).__name__),
            "detail": str(exc),
            "run_id": args.run_id,
            "writes_attempted": 0,
        }, 1)


if __name__ == "__main__":
    raise SystemExit(main())
