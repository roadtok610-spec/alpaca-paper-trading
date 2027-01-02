"""Pre-triage cross-tick dedupe dispatch (decision-index slice 4).

Primary slicing ruling #pipeline ts 1798214721.744649; design
note ``pipeline/docs/decision-index-design.md`` section 4.
This dispatch is the dedupe read-path switch: instead of the
merged R + D folder reads (one reject log + one manifest per
decision run -- 769 Class B reads at full q15 against the
500/run cap), it reads the per-date decision index
(``curated-index/<date>.json``, written by the close/backfill
dispatches inside the existing curation gate) and cross-checks
it against the ``curated/<date>/`` listing before trusting it.

Per date in the 4-date lookback window (current UTC date
partition + previous 3, exact ``(record_id, content_hash)``
matches only, core: cross_tick_dedupe.py):

- No run folders listed: no decisions for that date, no index
  read spent; the listing itself proves emptiness.
- Otherwise one index read attempt (counted even when absent),
  strict core parse, and ``classify_index_date`` partitions the
  listed folders into indexed vs pending. Every indexed run
  must still be listed and its brief/body-reject listing keys
  must match the index, else ``decision_index_disagreement``.
- Pending folders (listed, not yet indexed) within the 2h age
  bound -- age from the R2-adapter listing's earliest
  ``last_modified``, the slice-1 provenance pin; missing/naive/
  future age fails the whole tick named, never default-young --
  are the named state ``decision_index_pending`` and their
  decisions count toward dedupe: reject log + manifest read
  per pending run (2 Class B), plus the triage-report read
  when the log is absent and the section-3 zero rule needs
  the report to prove zero headline rejects (absent log with
  no report, or a report declaring rejects, is
  ``missing_reject_log`` -- absence is never zero). An absent
  index with only young pending folders is this same state,
  not missing. Pending past the bound fails loud
  ``decision_index_pending_expired`` (index present) or
  ``decision_index_missing`` (index absent -- a missing index
  never reads as "nothing curated yet"; the repair is the
  backfill dispatch, never a fallback to unbounded folder
  reads).
- Sampled reconciliation: 4 indexed runs per date (all if
  fewer) by deterministic probabilistic sampling (seed from
  date + dispatch id, recorded in the report with the sampled
  run_ids; not guaranteed rotation). Each sampled run's
  reject log (absent only under the zero rule, +1 report
  read) and its manifest via the stored ``manifest_key`` are
  re-read and compared entry-for-entry against the index:
  headline entries against the log, brief/body-reject entries
  against the listing keys joined to manifest hashes, counts
  by kind, and entries + already_curated_count +
  below_pool_count + pool_undecided_count against the
  manifest record count. Any mismatch is
  ``decision_index_disagreement``. Pending runs are not
  sampled; they are already read in full.

Cap arithmetic (design section 5): steady state 37 Class B of
500 at q15 (4 index + 1 current manifest + 4 sampled runs/date
x 4 dates x log+manifest); one pending run worst case 40
(incl. its triage-report read); sampled worst case 53;
combined worst case 56 (one absent-log pending run
coinciding with the sampled worst case; pending scales at
2-3 reads per folder, so n absent-log pending runs project
to 53 + 3n against the sampled worst case). The
projection (index reads already spent + pending/sampled worst
case, report reads explicit) is checked against the remaining
cap before any pending/sampled read and fails loud named
``dedupe_read_cap_exceeded`` pre-triage. Class A is the
curated listing pages (~43 at q15) plus manifest-location
listing pages: the locator lists ``manifests/<YYYYMMDD>``
once per date and caches it (the current run and pending
runs on the same date share it), so the 4-date window
spends at most 4 such listings, expected 1 page each at
q15 (96 ingest manifests per date against the 1,000-key
list page) -- ~47 Class A of 100 expected in total.
Every listing page and object read reserves on this dispatch's own caps ledger before its
request and is carried in the report.

Credential shape is unchanged (Ben's final call Dec 25, 2026,
Primary #pipeline ts 1798243610.958389): enumeration reuses
the existing R2 key pair already on Actions through
``writer.R2ReadOnlyStore`` (list/get only, no put/delete
reachable, non-GET refused before the transport); no new
secret, neither write-enable variable consulted, dedupe never
writes (``writes_attempted`` 0 by construction). Missing
config fails closed ``read_surface_unavailable`` with zero
reads/writes. ``--store-dir`` remains the local-fixture path;
the local store presents the same adapter listing shape
(``last_modified`` from file mtime).

Duplicate-dispatch guard (Primary ruling Dec 26, 2026,
#curation thread ts 1798319121.941199) is unchanged: same
window_key derivation/validation as ingest/triage and a
read-only claims check recorded in the report; dedupe lands
no claim because it writes nothing.

Merging this slice enables nothing by itself: no schedule, no
writes, no variable change.

Missing-index tolerance (Ben Dec 30, 2026): curation is
agent-based, so missing/malformed indexes will recur; dedupe
adapts instead of failing closed. Per date, a malformed
index object gaps the whole date, and per run a missing /
expired / disagreeing / age-unprovable index entry gaps that
run -- in both cases the entry drops from filtration, the
gap is loud and counted in the report
(``decision_index.index_gaps`` / ``index_gap_count``, each
``{date, run_id, reason, detail}``; run_id null for a whole
date), surviving indexes still filter, and already_curated
is computed from survivors, never zeroed by a gap. If every
index gaps, the tick proceeds with zero filtration and the
counted gaps -- re-curating is recoverable, a blocked
curation night is not; that state is named
``degraded_zero_filtration`` (top level and under
``decision_index``) so the overnight watcher can alarm on
it, and it is true only when gaps leave zero surviving
decision triples -- an empty first run with no gaps is not
degraded. Sampled-reconciliation disagreement
gaps that run the same way (its triples are dropped).
Repair stays close/backfill inside a Ben-authorized write
window; tolerance never falls back to unbounded folder
reads. What still fails loud: the current run's own
manifest, cap projection, listing malformation, and a
pending/sampled folder whose own log/manifest cannot be
read -- those are this tick's inputs, not index entries.

Dedupe-into-ingest (option B, Primary #pipeline
ts 1798736834.173989): the report also carries
``enumeration_complete`` (True only when every listing
proved completeness; incomplete enumeration raises before
any report exists) and ``index_generation`` -- per lookback
date the decision-index generation this dispatch read
(present/absent, generated_at, run_count, object sha256,
and the basis when no index read was spent) -- so the
manifest-adjacent dedupe block (dedupe_block.py) can name
the snapshot and triage can fail loud if a close lands
between dedupe and triage.
"""
import argparse
import hashlib
import json
from datetime import date, datetime, timedelta, timezone

from .caps import (
    CLASS_B_PER_RUN,
    CapCounter,
    CapExceeded,
    CounterUnavailable,
)
from .close_actions import CloseActionsError, _load_manifest
from .cross_tick_dedupe import (
    DedupeError,
    classify_curated_key,
    filter_already_curated,
    parse_headline_reject_log,
    resolve_decision_keys,
    select_headline_log,
    select_standing_reject_record,
)
from .decision_index import (
    TRIAGE_REPORT_PREFIX,
    DecisionIndexError,
    classify_index_date,
    combine_decision_triples,
    index_key,
    parse_index,
    parse_triage_report,
    probabilistic_sample_runs,
    select_triage_report_key,
)
from .duplicate_guard import (
    DuplicateGuardError,
    check_claims_read_only,
    derive_window_key,
    validate_window_key,
    window_key_from_run_id,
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


def _list_all_objects_counted(store, prefix, caps):
    """(objects, pages) for every object under prefix.

    One Class A attempt reserved per page, before the request.
    Objects (not just keys) because pending age provenance
    needs each folder's earliest ``last_modified``. A malformed
    page, a key outside the prefix, a duplicate key across
    pages, or a repeating/non-string continuation token all
    fail loud: a listing that cannot prove completeness must
    never be presented as complete.
    """
    objects = []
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
            objects.append(obj)
        token = page.get("continuation_token")
        if not token:
            return objects, pages
        if not isinstance(token, str) or token in seen_tokens:
            raise DedupeActionsError(
                "store_listing_malformed",
                "listing for %r returned a repeating or "
                "non-string continuation token %r; refusing "
                "to loop or guess completeness"
                % (prefix, token))
        seen_tokens.add(token)


def _list_all_counted(store, prefix, caps):
    """(keys, pages); see _list_all_objects_counted."""
    objects, pages = _list_all_objects_counted(store, prefix, caps)
    return [obj["key"] for obj in objects], pages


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


def _get_bytes_optional(store, key, caps):
    """Object bytes or None when absent; Class B either way."""
    caps.reserve(class_b=1)
    try:
        body = store.get_object(key)
    except StoreObjectAbsent:
        return None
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
    (cached: the current run and pending runs on the same date
    share the listing) and matches ``-<run-id>.json`` exactly
    -- zero or multiple matches fail loud, never a guessed
    pick. Sampled runs skip location: the index stores their
    ``manifest_key``, read directly (design section 4). Each
    manifest read is one Class B attempt.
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
        """(manifest_key, [(record_id, content_hash)], manifest).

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
        return self.load_by_key(date_str, run_id, candidates[0])

    def load_by_key(self, date_str, run_id, manifest_key):
        """Same validation as load(), key already known.

        The hash-join validation is close's
        ``_load_manifest``, imported so the index
        writers and this reader cannot drift on what a usable
        manifest is; its named reasons are preserved.
        """
        try:
            pairs, manifest = _load_manifest(
                self.store, manifest_key, self.caps,
                run_id=run_id, date_str=date_str)
        except CloseActionsError as exc:
            raise DedupeActionsError(exc.reason, exc.detail)
        self.reads += 1
        return manifest_key, pairs, manifest


def _enumerate_date_folders(objects, partition):
    """Run folders for one date from its curated/ listing.

    Returns {run_id: folder} where folder carries the listing
    objects (age provenance), brief/body-reject IDs from the
    keys, and the reject-log key or None. Layout mixing and
    duplicate brief/body-reject records fail loud exactly as
    the merged wiring did: an ambiguous folder is never
    merged silently.
    """
    folders = {}
    for obj in sorted(objects, key=lambda o: o["key"]):
        key = obj["key"]
        entry = classify_curated_key(key)
        if entry["date"] != partition:
            raise DedupeActionsError(
                "store_listing_malformed",
                "listing for curated/%s/ contains key %r filed "
                "under %s" % (partition, key, entry["date"]))
        folder = folders.setdefault(entry["run_id"], {
            "run_id": entry["run_id"],
            "objects": [],
            "brief_ids": [],
            "body_reject_ids": [],
            "log_key": None,
            "log_entries": [],
            "layouts": set(),
            "record_kinds": {},
            "record_entries": {},
            "correction_entries": {},
        })
        folder["objects"].append(obj)
        folder["layouts"].add(entry["layout"])
        if len(folder["layouts"]) > 1:
            # Transition rule (layout ruling Dec 25, 2026): a
            # flat run and a split run on the same date both
            # enumerate, but one run folder holding both
            # layouts is ambiguous.
            raise DedupeActionsError(
                "mixed_curated_layout",
                "curated run folder %s/%s holds both flat and "
                "accepted/rejected layout keys (e.g. %r); "
                "refusing to merge two layouts silently"
                % (partition, entry["run_id"], key))
        if entry["kind"] == "headline_log":
            folder["log_entries"].append(entry)
        elif entry["kind"] == "body_reject_correction":
            # Not a decision: never counted in the partition,
            # chain-validated below against the preserved
            # original (deletion-correction ruling Jan 1).
            folder["correction_entries"].setdefault(
                entry["record_id"], []).append(entry)
        else:
            if entry["record_id"] in folder["record_kinds"]:
                raise DedupeActionsError(
                    "duplicate_decision_record",
                    "article_id %r has both %s and %s decision "
                    "records in curated run folder %s/%s; "
                    "accepted/rejected partition is not "
                    "disjoint, refusing to guess which decision "
                    "stands"
                    % (entry["record_id"],
                       folder["record_kinds"][entry["record_id"]],
                       entry["kind"], partition, entry["run_id"]))
            folder["record_kinds"][entry["record_id"]] = \
                entry["kind"]
            folder["record_entries"][entry["record_id"]] = entry
            folder[entry["kind"] + "_ids"].append(
                entry["record_id"])
    for folder in folders.values():
        # Correction chains must be complete with the original
        # preserved; a correction standing alone is refused,
        # never silently ignored or double-counted.
        for article_id, entries in \
                folder["correction_entries"].items():
            original = folder["record_entries"].get(article_id)
            if original is None \
                    or original["kind"] != "body_reject":
                raise DedupeActionsError(
                    "correction_without_original",
                    "correction record(s) %s for article_id %r "
                    "have no preserved original body-reject "
                    "record in curated run folder %s/%s; "
                    "refusing to guess which decision stands"
                    % (sorted(e["key"] for e in entries),
                       article_id, partition, folder["run_id"]))
            try:
                select_standing_reject_record(
                    [original] + entries)
            except DedupeError as exc:
                raise DedupeActionsError(
                    "correction_chain_incomplete", str(exc)) \
                    from exc
        # Standing log = highest superseding version, full
        # chain required (same selection as close/backfill).
        try:
            selected = select_headline_log(folder["log_entries"])
        except DedupeError as exc:
            raise DedupeActionsError(
                "duplicate_decision_record", str(exc)) from exc
        folder["log_key"] = selected["key"] if selected else None
        folder["log_version"] = (selected.get("version", 0)
                                 if selected else None)
    return folders


def _standing_triage_report(store, caps, partition, run_id,
                            cache, counts):
    """(key, version) of the standing report for one run.

    The date's report prefix is listed once per dispatch
    (``cache`` maps partition -> keys; one Class A page per
    listing page, counted in ``counts``), then selection is
    the shared highest-version/full-chain rule. Returns
    (None, None) when the run has no report.
    """
    if cache is None:
        cache = {}
    if partition not in cache:
        keys, pages = _list_all_counted(
            store, TRIAGE_REPORT_PREFIX + partition + "/", caps)
        cache[partition] = keys
        counts["triage_report_listing_pages"] = \
            counts.get("triage_report_listing_pages", 0) + pages
    try:
        return select_triage_report_key(
            cache[partition], date_str=partition, run_id=run_id)
    except DecisionIndexError as exc:
        raise DedupeActionsError(exc.reason, exc.detail) from exc


def _headline_reject_ids(store, caps, partition, folder, counts,
                         report_listing_cache=None):
    """Headline-reject IDs for one folder, zero rule enforced.

    Present log: read + parse it (1 Class B), after proving
    the standing log version pairs with the standing triage
    report version (Data nit 1 on #371 -- report v1 + log v0
    or log v1 + report v0 refuses
    ``decision_index_disagreement``, like backfill/close; a
    legacy log v0 with no report at all still stands).
    Absent log: the
    triage report must positively declare zero rejects
    (empty ``reject_ids``) -- the +1 report read of design
    section 4 nit (a); no report, or a report declaring
    rejects whose log is missing, is ``missing_reject_log``.
    ``counts`` is the report's object-read breakdown, updated
    in place.
    """
    run_id = folder["run_id"]
    # The log read is attempted even when the listing showed
    # no log (design section 5 counts it: 2 reads, +1 report
    # read when absent): the listing is a snapshot, and a log
    # that landed after it must count, not be papered over by
    # the zero rule. Absence is proven by the read attempt,
    # then the report proves zero.
    log_key = folder["log_key"]
    if log_key is None:
        if "split" in folder["layouts"]:
            log_key = "curated/%s/%s/rejected/" \
                "rejects-headline.txt" % (partition, run_id)
        else:
            log_key = "curated/%s/%s/rejects-headline.txt" \
                % (partition, run_id)
    body = _get_bytes_optional(store, log_key, caps)
    counts["reject_logs"] += 1
    if body is not None:
        log_version = folder.get("log_version")
        if log_version is None:
            log_version = 0
        _report_key, report_version = _standing_triage_report(
            store, caps, partition, run_id,
            report_listing_cache, counts)
        if report_version is None:
            if log_version != 0:
                raise DedupeActionsError(
                    "decision_index_disagreement",
                    "curated run folder %s/%s stands on headline "
                    "log version %d with no triage report; "
                    "superseding report/log must land as a pair"
                    % (partition, run_id, log_version))
        elif report_version != log_version:
            raise DedupeActionsError(
                "decision_index_disagreement",
                "curated run folder %s/%s headline log version "
                "%d does not pair with standing triage report "
                "version %d; superseding report/log must land "
                "as a pair, refusing to stand dedupe on one "
                "side" % (partition, run_id, log_version,
                          report_version))
        try:
            text = body.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise DedupeActionsError(
                "store_object_unreadable",
                "object %r is not readable UTF-8 text: %s"
                % (log_key, exc))
        entries = parse_headline_reject_log(text, run_id=run_id)
        return entries
    # Zero proof reads the STANDING report (highest
    # superseding version), never the base key alone: a
    # superseding partition declaring rejects with no log
    # is missing_reject_log, and one declaring zero proves
    # zero even if pass 1 declared rejects. The report
    # listing is Class A, like the curated listing.
    selected_key, _version = _standing_triage_report(
        store, caps, partition, run_id,
        report_listing_cache, counts)
    if selected_key is None:
        selected_key = "%s%s/%s.json" % (
            TRIAGE_REPORT_PREFIX, partition, run_id)
    report_body = _get_bytes_optional(store, selected_key, caps)
    counts["triage_reports"] += 1
    if report_body is None:
        raise DedupeActionsError(
            "missing_reject_log",
            "curated run folder %s/%s has no "
            "rejects-headline.txt and no triage report proving "
            "zero headline rejects; refusing to treat a "
            "missing log as zero rejects" % (partition, run_id))
    report = parse_triage_report(
        report_body, expected_date=partition,
        expected_run_id=run_id)
    if report["reject_ids"] or report["stale_drop_ids"] \
            or report["failure_decided_ids"]:
        raise DedupeActionsError(
            "missing_reject_log",
            "curated run folder %s/%s has no "
            "rejects-headline.txt but its triage report "
            "declares %d headline rejects, %d stale drops "
            "and %d failure-decided; the log is missing, "
            "not empty"
            % (partition, run_id, len(report["reject_ids"]),
               len(report["stale_drop_ids"]),
               len(report["failure_decided_ids"])))
    return []


def _folder_triples(store, caps, locator, partition, folder,
                    counts, manifest_key=None,
                    report_listing_cache=None):
    """Decision triples for one folder read in full.

    Headline rejects (log / zero rule) + brief/body-reject
    listing keys, hash-joined from the run's own manifest
    (lookup only; a decision absent from its manifest fails
    loud). Used for pending runs (decisions count) and for
    sampled reconciliation (compared against the index).
    Returns (triples, manifest_pairs).
    """
    run_id = folder["run_id"]
    log_entries = _headline_reject_ids(
        store, caps, partition, folder, counts,
        report_listing_cache=report_listing_cache)
    for record_id in [e["record_id"] for e in log_entries]:
        if record_id in folder["record_kinds"]:
            raise DedupeActionsError(
                "duplicate_decision_record",
                "article_id %r is headline-rejected and also "
                "has a %s record in curated run folder %s/%s; "
                "partition is not disjoint"
                % (record_id, folder["record_kinds"][record_id],
                   partition, run_id))
    if manifest_key is None:
        _key, pairs, _manifest = locator.load(partition, run_id)
    else:
        _key, pairs, _manifest = locator.load_by_key(
            partition, run_id, manifest_key)
    counts["decision_manifests"] += 1
    decisions = (
        [{"record_id": e["record_id"], "run_id": run_id,
          "kind": e["kind"]} for e in log_entries]
        + [{"record_id": rid, "run_id": run_id, "kind": "brief"}
           for rid in folder["brief_ids"]]
        + [{"record_id": rid, "run_id": run_id,
            "kind": "body_reject"}
           for rid in folder["body_reject_ids"]])
    hashes = {run_id: dict(pairs)}
    resolved = resolve_decision_keys(decisions, hashes)
    triples = [[record_id, content_hash, decision["kind"]]
               for decision, (record_id, content_hash)
               in zip(decisions, resolved)]
    return triples, pairs


def run_dedupe_dispatch(store, *, run_id, date_str, caps=None,
                        window_key=None, force_window=False,
                        now=None, dispatch_id=None):
    """One pre-triage dedupe dispatch; returns the counted report.

    ``store`` is the read-only protocol: ``list_page`` +
    ``get_object`` only, presenting the R2-adapter listing
    shape (``last_modified`` aware datetime per object). This
    function never puts or deletes; ``writes_attempted`` is 0
    by construction. Order: current manifest first (an invalid
    current run fails before any curated enumeration is
    spent), duplicate-guard read-only check, then per date the
    curated listing, index read + classification, sampled-run
    selection, the cap projection, and only then pending /
    sampled folder reads. ``now`` is the pending-age clock
    (default: wall clock UTC); ``dispatch_id`` seeds sampled
    reconciliation (default: the run_id; the workflow passes
    the Actions run id so consecutive dispatches sample
    probabilistically, not identically).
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
    if now is None:
        now = datetime.now(timezone.utc)
    if not isinstance(now, datetime) or now.tzinfo is None \
            or now.utcoffset() is None:
        raise DedupeActionsError(
            "invalid_now",
            "pending-age clock must be an aware datetime, "
            "got %r" % (now,))
    if dispatch_id is None:
        dispatch_id = run_id
    # Validate date + run_id shape before touching the store.
    try:
        curated_rejects_key(date_str, run_id)
    except TriageError as exc:
        raise DedupeActionsError("invalid_dispatch", str(exc))
    dates = lookback_dates(date_str)
    caps = caps if caps is not None else CapCounter()
    locator = _ManifestLocator(store, caps)

    manifest_key, current_pairs, current_manifest = \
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
            current_manifest["started_at"],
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

    counts = {"index_objects": 0, "reject_logs": 0,
              "decision_manifests": 0, "triage_reports": 0,
              "triage_report_listing_pages": 0,
              "current_manifest": current_reads}
    report_listing_cache = {}
    curated_pages = 0
    curated_keys = 0
    run_folders = 0
    date_states = []
    pending_work = []   # (partition, folder)
    sampled_work = []   # (partition, folder, index run)
    # (partition, run_id, entry): per-run so a sampled
    # disagreement can drop exactly that run's triples.
    triples = []
    index_gaps = []
    index_generation = []
    decision_runs = []
    for partition in dates:
        objects, pages = _list_all_objects_counted(
            store, CURATED_PREFIX + partition + "/", caps)
        curated_pages += pages
        curated_keys += len(objects)
        folders = _enumerate_date_folders(objects, partition)
        run_folders += len(folders)
        if not folders:
            # Design section 4: no folders listed, no decisions
            # for the date, no index read spent.
            index_generation.append({
                "date": partition, "index_present": False,
                "generated_at": None, "run_count": 0,
                "index_sha256": None,
                "basis": "no_curated_folders_listed_"
                         "no_index_read"})
            date_states.append({
                "date": partition, "state": "empty",
                "index_present": False, "indexed_run_ids": [],
                "pending_runs": [], "sampled_run_ids": [],
                "sample_seed": None, "gap_runs": []})
            continue
        index_body = _get_bytes_optional(
            store, index_key(partition), caps)
        counts["index_objects"] += 1
        index = None
        if index_body is not None:
            try:
                index = parse_index(index_body,
                                    expected_date=partition)
            except DecisionIndexError as exc:
                # Malformed index: gap the whole date loud+
                # counted, filter from surviving dates only.
                index_generation.append({
                    "date": partition, "index_present": True,
                    "generated_at": None, "run_count": None,
                    "index_sha256": hashlib.sha256(
                        bytes(index_body)).hexdigest(),
                    "basis": "index_malformed_gap"})
                index_gaps.append({
                    "date": partition, "run_id": None,
                    "reason": exc.reason,
                    "detail": exc.detail})
                date_states.append({
                    "date": partition,
                    "state": "decision_index_gap",
                    "index_present": True,
                    "indexed_run_ids": [],
                    "pending_runs": [], "sampled_run_ids": [],
                    "sample_seed": None,
                    "gap_runs": [{
                        "run_id": None, "reason": exc.reason,
                        "detail": exc.detail}]})
                continue
        if index is None:
            index_generation.append({
                "date": partition, "index_present": False,
                "generated_at": None, "run_count": 0,
                "index_sha256": None,
                "basis": "index_absent_pending_folders"})
        else:
            index_generation.append({
                "date": partition, "index_present": True,
                "generated_at": index["generated_at"],
                "run_count": len(index["runs"]),
                "index_sha256": hashlib.sha256(
                    bytes(index_body)).hexdigest(),
                "basis": "index_read"})
        classification = classify_index_date(
            date_str=partition, index=index,
            listed_runs=[{
                "run_id": folder["run_id"],
                "objects": folder["objects"],
                "brief_ids": folder["brief_ids"],
                "body_reject_ids": folder["body_reject_ids"],
            } for folder in folders.values()],
            now=now, tolerant=True)
        for gap in classification["gap_runs"]:
            index_gaps.append({"date": partition, **gap})
        indexed_runs = {}
        if index is not None:
            surviving = set(classification["indexed_run_ids"])
            indexed_runs = {run["run_id"]: run
                            for run in index["runs"]
                            if run["run_id"] in surviving}
            for run in index["runs"]:
                if run["run_id"] not in surviving:
                    continue
                triples.extend(
                    (partition, run["run_id"], entry)
                    for entry in run["entries"])
                decision_runs.append(
                    {"date": partition, "run_id": run["run_id"],
                     "state": "indexed"})
        sample = probabilistic_sample_runs(
            date_str=partition, dispatch_id=dispatch_id,
            run_ids=classification["indexed_run_ids"])
        for sampled_id in sample["sampled_run_ids"]:
            sampled_work.append(
                (partition, folders[sampled_id],
                 indexed_runs[sampled_id]))
        for pending in classification["pending_runs"]:
            pending_work.append(
                (partition, folders[pending["run_id"]]))
            decision_runs.append(
                {"date": partition, "run_id": pending["run_id"],
                 "state": "pending"})
        date_states.append({
            "date": partition,
            "state": classification["state"],
            "index_present": classification["index_present"],
            "indexed_run_ids":
                classification["indexed_run_ids"],
            "pending_runs": classification["pending_runs"],
            "sampled_run_ids": sample["sampled_run_ids"],
            "sample_seed": sample["seed"],
            "gap_runs": classification["gap_runs"],
            "age_bound_seconds":
                classification["age_bound_seconds"],
            "age_provenance": classification["age_provenance"],
        })

    # Cap projection before pending/sampled reads (design
    # section 5): each such run costs log + manifest (2 Class
    # B), plus the triage-report read when the listing showed
    # no log (the zero rule's +1; exact from the listing, not
    # padded). Index reads and the current manifest are
    # already spent and counted. Fail loud named pre-triage
    # rather than narrowing the lookback, the sample, or the
    # pending set.
    def _work_reads(work):
        return sum(2 + (1 if folder["log_key"] is None else 0)
                   for _partition, folder, *_rest in work)
    pending_reads = _work_reads(pending_work)
    sampled_reads = _work_reads(sampled_work)
    projected_total = caps.class_b_attempts + pending_reads \
        + sampled_reads
    if projected_total > CLASS_B_PER_RUN:
        raise DedupeActionsError(
            "dedupe_read_cap_exceeded",
            "projected dedupe reads do not fit the Class B "
            "cap: %d already reserved (current manifest + "
            "index objects) + %d pending-run reads + %d "
            "sampled-reconciliation reads > %d/run; failing "
            "loud pre-triage, never silently narrowing the "
            "lookback, sample, or pending set"
            % (caps.class_b_attempts, pending_reads,
               sampled_reads, CLASS_B_PER_RUN))

    for partition, folder in sorted(
            pending_work,
            key=lambda work: (work[0], work[1]["run_id"])):
        folder_triples, _pairs = _folder_triples(
            store, caps, locator, partition, folder, counts,
            report_listing_cache=report_listing_cache)
        triples.extend((partition, folder["run_id"], entry)
                       for entry in folder_triples)

    for partition, folder, index_run in sorted(
            sampled_work,
            key=lambda work: (work[0], work[1]["run_id"])):
        actual_triples, pairs = _folder_triples(
            store, caps, locator, partition, folder, counts,
            manifest_key=index_run["manifest_key"],
            report_listing_cache=report_listing_cache)
        expected = sorted(
            [list(entry) for entry in index_run["entries"]])
        actual = sorted([list(entry)
                         for entry in actual_triples])
        footing = len(expected) \
            + index_run["already_curated_count"] \
            + index_run["below_pool_count"] \
            + index_run["pool_undecided_count"]
        if actual != expected or footing != len(pairs):
            # Tolerant: an index run that does not reconcile
            # drops from filtration loud+counted; survivors
            # still filter.
            index_gaps.append({
                "date": partition,
                "run_id": folder["run_id"],
                "reason": "decision_index_disagreement",
                "detail": "sampled run %s/%s does not "
                          "reconcile with the index: folder "
                          "entries %s vs index entries %s; "
                          "entries + already_curated_count + "
                          "below_pool_count + "
                          "pool_undecided_count = %d vs %d "
                          "manifest records; run dropped from "
                          "filtration"
                          % (partition, folder["run_id"],
                             actual, expected, footing,
                             len(pairs))})
            triples = [t for t in triples
                       if t[0] != partition
                       or t[1] != folder["run_id"]]
            decision_runs = [
                r for r in decision_runs
                if r["date"] != partition
                or r["run_id"] != folder["run_id"]
                or r["state"] != "indexed"]

    index_gaps.sort(key=lambda g: (g["date"],
                                   g["run_id"] or ""))
    # Primary 20:04 call: proceed degraded, but name it.
    # Gaps + zero surviving triples = degraded; no gaps
    # (empty first run) is ordinary zero filtration.
    degraded_zero_filtration = bool(index_gaps) and not triples
    combined = combine_decision_triples(
        None, [entry for _d, _r, entry in triples])
    filtered = filter_already_curated(
        current_records,
        [tuple(pair) for pair in combined["pairs"]])

    # already_curated breakdown by kind: unique current
    # already_curated IDs per decision kind, so the
    # all-kinds check is arithmetic. An ID decided
    # under two kinds in different runs cannot occur -- the
    # combined kind-conflict check above fails loud first.
    current_pair_set = set(current_pairs)
    kind_ids = {"headline_reject": set(), "brief": set(),
                "body_reject": set(), "stale_drop": set(),
                "failure_decided": set()}
    for record_id, content_hash, kind in combined["triples"]:
        if (record_id, content_hash) in current_pair_set:
            kind_ids[kind].add(record_id)
    already_curated_by_kind = {
        kind: len(ids) for kind, ids in kind_ids.items()}

    pages_total = curated_pages + locator.listing_pages \
        + counts["triage_report_listing_pages"]
    reads_total = counts["index_objects"] \
        + counts["reject_logs"] + counts["decision_manifests"] \
        + counts["triage_reports"] + counts["current_manifest"]
    decision_runs.sort(
        key=lambda run: (run["date"], run["run_id"]))
    report = {
        "outcome": "success",
        "run_id": run_id,
        "date": date_str,
        "dispatch_id": str(dispatch_id),
        "manifest_key": manifest_key,
        "lookback_dates": dates,
        "enumeration_complete": True,
        "index_generation": index_generation,
        "decision_runs": decision_runs,
        "decision_counts": combined["counts_by_kind"],
        "already_curated_by_kind": already_curated_by_kind,
        "degraded_zero_filtration": degraded_zero_filtration,
        "decision_index": {
            "dates": date_states,
            "pending_runs": [
                {"date": partition, "run_id": folder["run_id"]}
                for partition, folder in sorted(
                    pending_work,
                    key=lambda work: (work[0],
                                      work[1]["run_id"]))],
            "sampled_runs": [
                {"date": partition, "run_id": folder["run_id"]}
                for partition, folder, _run in sorted(
                    sampled_work,
                    key=lambda work: (work[0],
                                      work[1]["run_id"]))],
            "duplicate_pairs_collapsed":
                combined["duplicate_pairs_collapsed"],
            "index_gaps": index_gaps,
            "index_gap_count": len(index_gaps),
            "degraded_zero_filtration":
                degraded_zero_filtration,
            "surviving_decision_triples": len(triples),
        },
        "projection": {
            "listing_pages_p": pages_total,
            "index_reads": counts["index_objects"],
            "pending_reads": pending_reads,
            "sampled_reconciliation_reads": sampled_reads,
            "current_manifest_reads": current_reads,
            "projected_class_b_reads": projected_total,
            "class_b_cap": CLASS_B_PER_RUN,
        },
        "enumeration": {
            "curated_pages": curated_pages,
            "curated_keys": curated_keys,
            "run_folders": run_folders,
            "manifest_listing_pages": locator.listing_pages,
            "triage_report_listing_pages":
                counts["triage_report_listing_pages"],
            "pages_total": pages_total,
        },
        "object_reads": {
            "index_objects": counts["index_objects"],
            "reject_logs": counts["reject_logs"],
            "decision_manifests": counts["decision_manifests"],
            "triage_reports": counts["triage_reports"],
            "current_manifest": counts["current_manifest"],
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
                    "(read-only, decision-index slice 4).")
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
    parser.add_argument("--dispatch-id", default=None,
                        help="Sampled-reconciliation seed input; "
                             "the workflow passes the Actions "
                             "run id. Defaults to the run_id.")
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
                    force_window=args.force_window,
                    dispatch_id=args.dispatch_id or None)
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
            force_window=args.force_window,
            dispatch_id=args.dispatch_id or None)
        return emit(report, 0)
    except (DedupeError, TriageError, DedupeActionsError,
            DecisionIndexError, DuplicateGuardError,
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
