"""Actions wiring for headline triage (design record section 8).

Data dispatches with ``run_id`` plus reject/ranked-pool/
below-pool ID lists as workflow_dispatch inputs (Ben ruling,
option 1: no file uploads to GitHub, nothing committed to the
repo; ``survivor_ids`` is the legacy alias for the ranked
pool). This module is the code behind that dispatch: it
locates the run manifest, reads the normalized batches the
manifest names, verifies Data's lists partition the run
exactly (headline_triage), generates
``rejects-headline.txt``, scrapes the ranked pool in waves
10/7/7 inside this one dispatch stopping in-tranche at
target_fetchable=12 (maximize-passes ruling, Primary
#curation ts 1798301316.074459; scraper core, no-follow
transport), and samples headline rejects and below-pool
separately for the false-negative audit. The dispatch also
carries the cross-tick dedupe bucket
(``already_curated_ids``, from the dedupe_actions pre-triage
report; Primary ruling Dec 25, 2026): completeness is
already_curated + headline rejects + ranked pool +
not_selected_below_pool = items seen, ID-level disjoint,
precedence in that order. Below-pool and the unscraped pool
remainder are undecided: never indexed, never in reject
stats, resurface next cycle (resurface count reported when
the operator supplies the prior cycle's undecided IDs). One report covers the whole dispatch, so
the Actions log records exactly what Data submitted and what
code did with it.

Dormancy, stated plainly: the real R2 store adapter now
exists (writer.R2Store, same gated client as the writer), but
enabling it is Ben's call, per surface: curation dispatches
gate on ``CURATION_WRITES_ENABLED`` -- separate from ingest's
``PIPELINE_WRITES_ENABLED``, which stays deleted/absent so
ingest remains off while curation can enable independently
(Primary assignment Dec 24, 2026). The workflow wires R2
secrets into the step only when mode=write AND
``CURATION_WRITES_ENABLED`` is truthy, exactly like ingest;
every other dispatch (dry-run, or write with the variable off)
receives no credentials and this CLI fails closed before any
store read, fetch, or Put -- ``r2_store_unavailable_phase3``
for dry-run (a dry-run cannot read the manifest without
credentials, and the write-capable keys are not handed to a
dry-run), ``writes_not_enabled`` for write with the variable
off, matching ingest/deletion. With both gates on, the CLI
constructs store + writer + kill-switch guard on one caps
ledger and the guard is read before any store read: tripped
or unreadable aborts ``kill_switch_tripped``. Missing/invalid
R2 config with both gates on fails closed, never a silent
dry-run. The store is still an injected protocol --
``get_object`` / ``list_page`` / ``delete_object`` (the
deletion lifecycle's client contract, including
``delete_object`` as idempotent-success for an absent key,
S3/R2-style; absence is proven by listing, never inferred from
a delete error) -- with ``LocalDirectoryStore`` for offline
fixtures/dev (explicit ``--store-dir``, which the workflow
never passes; local dry-run needs no gates and reads no
credentials) and ``writer.R2Store`` for the gated real path.
Nothing in this module sets the enable variable or dispatches
anything; Ben gates enablement.

Caps: store listings reserve one Class A attempt per page and
object reads one Class B attempt each, reserve-before-request
on the same counter the writer charges Puts to, so the reject
log's Put, the triage report's Put, the scrape-results Put
and the scraper's body budget share one ledger (log + report
are put first and the results Put is reserved pre-scrape, so
on a fresh counter at most 77 bodies scrape in a triage
dispatch -- the arithmetic is in the report's cap_usage, not
hidden).

Decision-index slice 2a (Primary slicing ruling #pipeline
ts 1798214721.744649 item 5): after the reject log, the
dispatch Puts the persisted triage report at
``curated-index/triage-reports/<date>/<run-id>.json`` inside
the same curation gate, charged to this dispatch's ledger --
it is the only persisted home of the already_curated list
close (2b) exact-covers against. Ordering is pinned: cap
projection for both Puts is checked before the first Put, the
report Put lands immediately after the reject log and before
any scrape, and a report-Put failure aborts the dispatch
named ``triage_report_put_failed`` with the scraper/fetcher
never called -- no survivors are decided without a persisted
report. Zero headline rejects still Puts the (empty) reject
log (design section 3 absent-log rule), so cap projection is
2 actual Puts even at zero rejects. Repair is a same-run_id
rerun, but never a blind overwrite (#312 BLOCK, Primary
ruling #prs ts 1798229244.558649): before the first Put the
dispatch lists the date's triage reports and reads the
standing (highest-version) report for the run_id (listing
Class A per page; one Class B read attempt, counted even
when absent) and strictly validates it. Identical
partition = repair of the standing pair proceeds
(deterministic keys, sorted buckets, byte-identical
content); valid-but-shifted partition fails closed named
``shifted_partition_requires_supersede`` (Data pin 2,
Dec 27 two-pass folder) -- no overwrite, no re-scrape, no
success outcome under which pool decisions could land
against the standing partition. The sanctioned second
pass sets the explicit ``supersede_partition`` flag and
lands the next versioned superseding report + headline-log
pair beside the preserved originals from the start (the
standing pair must itself pair, else
``decision_index_disagreement``; the one exception is a
partial supersede landing -- log v(n+1) Put landed, report
v(n+1) Put failed -- where re-dispatching the same
sanctioned supersede completes the pair after verifying
the standing log is byte-identical to the submitted log,
never overwriting a log-ahead whose content differs).
Invalid/conflicting =
fail loud named. A
new run_id cannot name the same manifest, so decisions
cannot double-count under two runs.
``decision_index_pending_expired`` fail-loud is slice-4
dedupe behaviour. There is no fresh-run_id-barring rule
(Primary ruling Dec 28, 2026, issue #344): design section 4
pending-counts governs -- pending decisions count folder-
by-folder and dedupe proceeds; a fresh run_id is not barred
while a prior run is pending.

Duplicate-dispatch guard (Primary ruling Dec 26, 2026,
#curation thread ts 1798319121.941199): the triage window is
the ingest run's q15 slot (derived from the run_id timestamp,
else the manifest started_at; an explicit window_key must
match it exactly -- no differently-spelled bypass). After
completeness validation and the existing-report read (store
reads only) and before the first Put or scrape fetch, write
mode lists claims/triage/<window>/ and lands its claim stub.
Claim + no triage report = crashed/partial first dispatch:
fail loud, retry only via the explicit force input, which
records the superseded claim keys. Claim + identical existing
report is the slice-2a repair path above and proceeds without
a new claim (deterministic log/report keys, byte-identical
content; body keys are article_id-deterministic). A shifted
partition fails closed even under force -- force never
overwrites another run's headline decisions; only the
explicit supersede flag sanctions a second pass, and it
lands a new versioned pair, never an overwrite. Dry-run
lists claims read-only, reports an existing claim, and puts
no claim. Force-retry pre-existing objects (QA pin): log and
report keys overwrite identically for the same partition;
body objects are keyed by article_id, so a force re-scrape
overwrites the same body key -- the force input is the
operator attestation for that overwrite, recorded in the
claim and report.

Dedupe-into-ingest consumption (option B, Primary
#pipeline ts 1798736834.173989; Data conditions
ts 1798735626.842979): with ``use_dedupe_block`` the
already_curated bucket comes from the manifest-adjacent
dedupe block the curation-bound ingest tick landed
(dedupe_block.py) instead of a hand-carried ID list --
submitting both is ``ambiguous_dedupe_source``. The block
must bind the exact pinned run_id/date/manifest_key/
window_key (``dedupe_block_run_mismatch``, never a
re-resolved latest manifest), name
``enumeration_complete`` true
(``dedupe_enumeration_incomplete``), foot exactly against
the manifest IDs (``dedupe_block_footing_mismatch``), and
its named decision-index generation must still stand --
each lookback index is re-read and a changed object is
``dedupe_index_generation_changed``, so a close landing
between dedupe and triage fails loud. A missing block is
``dedupe_block_missing`` naming the manual
pipeline-dedupe.yml recovery (the named fallback: pin the
prior tick manifest, or this manifest when ingest
succeeded, dispatch dedupe manually, hand-carry the
bucket). Index gaps named in the block keep the Dec 30
tolerant semantics and surface in the report. Without the
flag the hand-carried bucket path is unchanged.

Unfetchable-domain flag (triage-report/v5, Primary
assignment #curation ts 1798747578.422909): the dispatch
derives proven-unfetchable-domain flags from the run records
(publisher domain, proven-unfetchable-domains/v1) for every
flagged item in the ranked pool (remainder included) or
below-pool, and persists them with pool rank and rank
before/after the tie-break prior. The before-rank comes from
the operator-submitted ``pre_tie_break_ranked_pool_ids``
(same pool set, pre-prior order); a flagged pool item
without it fails closed before any Put
(``rank_before_tie_break_required``, writes 0, redispatch
with the pre-prior order) -- the cycle-13 copper-Reuters
miss was exactly a carry trigger that lived in memory
instead of the artifact. No ranking semantics change: code
flags and logs, Data still ranks.

Event-dedupe stage 1 (triage-report/v7, Primary ruling
#pipeline ts 1798826861.854229): the dispatch derives log-only
event candidates (event_dedupe.py, three signal classes)
against prior-cycle accepts -- decision-index brief entries
from other runs on this date and the two prior dates, records
read from those runs' normalized batches on the same caps
ledger (Class B: 3 index reads + manifest/batches per run
carrying briefs). An absent/malformed index or an unreadable
prior run is a named gap in the persisted summary, never a
triage failure and never a silent smaller comparison set: the
instrument must not break curation, and calibration must see
exactly what it compared against. Cap refusals still fail
closed. No bucket/rank/reject change; never auto-rejecting.

Canonical-URL validation (triage-report/v6, Primary ruling
#pipeline ts 1798761986.024289): the dispatch derives
log-only canonical-URL flags from the run records
(canonical-url-validation/v1 deterministic shapes: missing /
malformed / aggregator token / generic landing / outlet
homepage / shared across records) for the ranked pool and
below-pool, persists them in the report, and mirrors them on
stdout. No reject-behaviour change and no ranking semantics
change: a flagged item stays exactly where Data put it; the
flag exists so a brief never copies a generic canonical URL
unchecked (QA audit ts 1798751424.123349).
"""
import argparse
import json
import os
import sys
import uuid
from datetime import date, datetime, timedelta, timezone

from .caps import (
    BYTES_PER_RUN,
    CLASS_A_PER_RUN,
    PUT_PER_RUN,
    CapCounter,
    CapExceeded,
    CounterUnavailable,
)
from .cross_tick_dedupe import (
    DedupeError,
    classify_curated_key,
    parse_headline_reject_log,
    select_headline_log,
    superseding_headline_log_name,
)
from .decision_index import (
    TRIAGE_REPORT_PREFIX,
    UNFETCHABLE_DOMAIN_LIST_VERSION,
    DecisionIndexError,
    build_scrape_results,
    build_triage_report,
    derive_canonical_url_flags,
    derive_unfetchable_domain_flags,
    index_key,
    parse_index,
    parse_scrape_results,
    parse_triage_report,
    select_triage_report_key,
    serialize_scrape_results,
    serialize_triage_report,
    superseding_triage_report_key,
    triage_report_key,
    validate_rank_tie_break_input,
)
from .dedupe_block import (
    DedupeBlockError,
    load_block,
    verify_index_generation,
)
from .duplicate_guard import (
    DuplicateGuardError,
    check_and_claim,
    derive_window_key,
    list_claim_keys,
    validate_window_key,
    window_key_from_run_id,
)
from .edgar_triage import (
    EdgarTriageError,
    edgar_scrape_outcomes,
    enforce_edgar_plan,
    pending_edgar_outcomes,
    plan_edgar_cycle,
)
from .event_dedupe import derive_event_candidates
from .fetcher import NoFollowTransport
from .headline_triage import (
    TARGET_FETCHABLE,
    WAVE_TIME_BUDGET_SECONDS,
    WAVE_TRANCHES,
    TriageError,
    build_headline_reject_log,
    curated_rejects_key,
    manifest_record_ids,
    parse_id_list,
    validate_triage,
)
from .scraper import FEED_BODY_DEPTHS, ScraperError, body_key, scrape_survivors
from .writer import (
    NullWriter,
    R2StoreError,
    R2WriteError,
    StoreObjectAbsent,
    WritePathUnavailable,
    make_kill_switch_guard,
    make_r2_store,
    make_writer,
)

MANIFESTS_PREFIX = "manifests/"
NORMALIZED_PREFIX = "normalized/"
LOCAL_LIST_PAGE_KEYS = 1000


class TriageActionsError(Exception):
    """The dispatch cannot proceed; ``reason`` is machine-readable."""

    def __init__(self, reason, detail):
        super().__init__(detail)
        self.reason = reason
        self.detail = detail


# StoreObjectAbsent is defined in writer.py (the real store's
# module) and imported above; re-exported here so existing
# callers/tests importing it from triage_actions keep working
# and local/real stores raise the one type cores catch.


class LocalDirectoryStore:
    """Store protocol over a local directory (fixtures/dev only).

    Keys map to paths under the root; traversal outside the root
    is refused, never sanitised. ``delete_object`` is
    idempotent-success for an absent key (the pinned contract);
    ``get_object`` on an absent key raises StoreObjectAbsent so
    a missing manifest/batch is loud, never an empty guess.
    """

    def __init__(self, root):
        # realpath, not abspath: a symlinked root or a symlink
        # inside the root pointing outside must not let a key
        # read or delete outside the store (Data nit carried
        # from #300, folded in with the deletion wiring, which
        # is the first dispatch that deletes through this store).
        self.root = os.path.realpath(root)

    def _path(self, key):
        if not isinstance(key, str) or not key \
                or key.startswith("/") or "\\" in key:
            raise TriageActionsError(
                "invalid_store_key", "store key %r is not usable"
                % (key,))
        path = os.path.realpath(os.path.join(self.root, key))
        if path != self.root and not path.startswith(
                self.root + os.sep):
            raise TriageActionsError(
                "invalid_store_key",
                "store key %r escapes the store root" % (key,))
        return path

    def get_object(self, key):
        path = self._path(key)
        try:
            with open(path, "rb") as fh:
                return fh.read()
        except FileNotFoundError:
            raise StoreObjectAbsent(key)
        except IsADirectoryError:
            raise StoreObjectAbsent(key)

    def list_page(self, prefix, continuation_token=None):
        keys = []
        base = self._path(prefix.rstrip("/") or ".")
        if not os.path.isdir(base):
            # R2 list prefixes are string prefixes, not
            # directories: manifests/20261225 must match
            # manifests/20261225T110000Z-<run>.json (the
            # dedupe manifest locator lists by compact date).
            # Walk the parent directory and let the
            # startswith filter below apply the prefix.
            base = os.path.dirname(base)
        if os.path.isdir(base):
            for dirpath, _dirnames, filenames in os.walk(base):
                for name in filenames:
                    full = os.path.join(dirpath, name)
                    keys.append(os.path.relpath(full, self.root)
                                .replace(os.sep, "/"))
        keys = sorted(k for k in keys if k.startswith(prefix))
        start = 0
        if continuation_token:
            # Token is the last key of the previous page.
            start = keys.index(continuation_token) + 1 \
                if continuation_token in keys else len(keys)
        page = keys[start:start + LOCAL_LIST_PAGE_KEYS]
        token = page[-1] if start + len(page) < len(keys) else None
        # R2-adapter listing shape (decision-index slice 4):
        # last_modified is an aware datetime, here the file
        # mtime, so pending-age provenance works identically
        # against local fixtures and the real listing.
        objects = []
        for k in page:
            try:
                # lstat, not _path: listing must not validate
                # (or follow) keys -- a symlinked body escaping
                # the root is the deletion dispatch's named
                # failure at delete time, not a listing error.
                modified = datetime.fromtimestamp(
                    os.lstat(os.path.join(self.root, k)).st_mtime,
                    tz=timezone.utc)
            except OSError:
                modified = None
            obj = {"key": k}
            if modified is not None:
                obj["last_modified"] = modified
            objects.append(obj)
        return {"objects": objects,
                "continuation_token": token}

    def put_object(self, key, body):
        # Move-on-reject copy target (layout ruling Dec 25,
        # 2026). Local fixtures only, like the rest of this
        # store; traversal refused via _path.
        if isinstance(body, str):
            body = body.encode("utf-8")
        path = self._path(key)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(body)
        return {"key": key, "size": len(body)}

    def delete_object(self, key):
        # Idempotent-success for an absent key (pinned contract).
        try:
            os.remove(self._path(key))
        except FileNotFoundError:
            pass
        return {"key": key, "deleted": True}


def _list_all(store, prefix, caps):
    """Every key under prefix; one Class A attempt per page."""
    keys = []
    token = None
    while True:
        caps.reserve(class_a=1)
        page = store.list_page(prefix, token)
        if not isinstance(page, dict) \
                or not isinstance(page.get("objects"), list):
            raise TriageActionsError(
                "store_listing_malformed",
                "list_page(%r) returned a malformed page"
                % (prefix,))
        for obj in page["objects"]:
            if not isinstance(obj, dict) \
                    or not isinstance(obj.get("key"), str) \
                    or not obj["key"].startswith(prefix):
                raise TriageActionsError(
                    "store_listing_malformed",
                    "listing for %r contains an object outside "
                    "the prefix: %r" % (prefix, obj))
            keys.append(obj["key"])
        token = page.get("continuation_token")
        if not token:
            return keys


def _get_json(store, key, caps):
    caps.reserve(class_b=1)
    try:
        body = store.get_object(key)
    except StoreObjectAbsent:
        raise TriageActionsError(
            "store_object_absent",
            "required object %r is absent; refusing to guess "
            "around a missing manifest/batch" % (key,))
    try:
        return json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise TriageActionsError(
            "store_object_unreadable",
            "object %r is not readable JSON: %s" % (key, exc))


def _load_run(store, run_id, caps):
    """(manifest_key, manifest, records) for exactly one run."""
    suffix = "-%s.json" % run_id
    candidates = [k for k in _list_all(store, MANIFESTS_PREFIX, caps)
                  if k.endswith(suffix)]
    if not candidates:
        raise TriageActionsError(
            "manifest_not_found",
            "no manifest under %s ends with %r; the run_id does "
            "not name a stored run" % (MANIFESTS_PREFIX, suffix))
    if len(candidates) > 1:
        raise TriageActionsError(
            "manifest_ambiguous",
            "%d manifests end with %r (%s); refusing to pick one"
            % (len(candidates), suffix, ", ".join(sorted(candidates))))
    manifest_key = candidates[0]
    manifest = _get_json(store, manifest_key, caps)
    if not isinstance(manifest, dict) \
            or manifest.get("run_id") != run_id:
        raise TriageActionsError(
            "manifest_run_id_mismatch",
            "manifest %r does not carry run_id %r"
            % (manifest_key, run_id))
    if manifest.get("outcome") != "success":
        raise TriageActionsError(
            "manifest_not_success",
            "manifest %r outcome is %r; triage runs on a "
            "successful ingest run only"
            % (manifest_key, manifest.get("outcome")))
    objects = manifest.get("objects")
    if not isinstance(objects, list):
        raise TriageActionsError(
            "manifest_objects_missing",
            "manifest %r has no objects list" % (manifest_key,))
    records = []
    for obj in objects:
        if not isinstance(obj, dict) \
                or obj.get("layer") != "normalized":
            continue
        key = obj.get("key")
        if not isinstance(key, str) \
                or not key.startswith(NORMALIZED_PREFIX):
            raise TriageActionsError(
                "manifest_normalized_key_invalid",
                "normalized object key %r is outside %s"
                % (key, NORMALIZED_PREFIX))
        batch = _get_json(store, key, caps)
        if not isinstance(batch, dict) \
                or not isinstance(batch.get("records"), list):
            raise TriageActionsError(
                "normalized_batch_malformed",
                "normalized batch %r has no records list" % (key,))
        records.extend(batch["records"])
    return manifest_key, manifest, records


AUDIT_SAMPLE_SPEC_SIZE = 5


def _load_prior_accepts(store, caps, *, date_str, run_id):
    """Prior-cycle accepts for event-dedupe stage 1.

    Comparison set v1: decision-index ``brief`` entries from
    runs other than the current run, on ``date_str`` and the
    two prior dates (the 48 h published window is applied in
    event_dedupe; three index dates cover it). Records come
    from each brief-carrying run's manifest-named normalized
    batches. Every read charges the caps ledger; a cap refusal
    propagates (fail closed). Absent/malformed index objects
    and unreadable prior runs degrade to named gaps in the
    returned per-date states -- log-only calibration must
    neither break triage nor silently compare against less.
    """
    accepts = []
    states = []
    base = date.fromisoformat(date_str)
    for offset in (0, 1, 2):
        partition = (base - timedelta(days=offset)).isoformat()
        state = {"date": partition, "status": "absent",
                 "briefs_loaded_count": 0, "run_gaps": []}
        states.append(state)
        caps.reserve(class_b=1)
        try:
            body = store.get_object(index_key(partition))
        except StoreObjectAbsent:
            continue
        except R2StoreError:
            # Transient store read failure on a prior date is
            # an unreadable comparison set, not a triage
            # failure: named gap, never a silent smaller set
            # (Data BLOCK @d9b9f88). Cap refusals above still
            # propagate fail-closed.
            state["status"] = "unreadable_gap"
            state["run_gaps"].append("index_unreadable")
            continue
        try:
            index = parse_index(body, expected_date=partition)
        except DecisionIndexError as exc:
            state["status"] = "malformed_gap"
            state["run_gaps"].append(
                "index_malformed:%s" % exc.reason)
            continue
        state["status"] = "read"
        for run in index["runs"]:
            if run["run_id"] == run_id:
                continue
            brief_ids = [entry[0] for entry in run["entries"]
                         if entry[2] == "brief"]
            if not brief_ids:
                continue
            try:
                manifest = _get_json(
                    store, run["manifest_key"], caps)
                if not isinstance(manifest, dict) or not \
                        isinstance(manifest.get("objects"),
                                   list):
                    raise TriageActionsError(
                        "manifest_malformed",
                        "prior manifest %r is not a dict with "
                        "an objects list"
                        % (run["manifest_key"],))
                records = []
                for obj in manifest["objects"]:
                    if not isinstance(obj, dict) \
                            or obj.get("layer") != "normalized":
                        continue
                    key = obj.get("key")
                    if not isinstance(key, str) or not \
                            key.startswith(NORMALIZED_PREFIX):
                        raise TriageActionsError(
                            "manifest_normalized_key_invalid",
                            "normalized object key %r is "
                            "outside %s" % (key,
                                            NORMALIZED_PREFIX))
                    batch = _get_json(store, key, caps)
                    if not isinstance(batch, dict) or not \
                            isinstance(batch.get("records"),
                                       list):
                        raise TriageActionsError(
                            "normalized_batch_malformed",
                            "normalized batch %r has no "
                            "records list" % (key,))
                    records.extend(batch["records"])
            except TriageActionsError as exc:
                state["run_gaps"].append(
                    "%s:%s" % (run["run_id"], exc.reason))
                continue
            except R2StoreError:
                state["run_gaps"].append(
                    "%s:store_unreadable" % run["run_id"])
                continue
            by_id = {r.get("record_id"): r for r in records
                     if isinstance(r, dict)}
            for brief_id in brief_ids:
                record = by_id.get(brief_id)
                if record is None:
                    state["run_gaps"].append(
                        "%s:brief_record_missing:%s"
                        % (run["run_id"], brief_id))
                    continue
                accepts.append({
                    "record": record,
                    "run_id": run["run_id"],
                    "date": partition,
                })
                state["briefs_loaded_count"] += 1
    return accepts, states


def audit_sample_size_warning(requested, *, strata_sizes,
                              sampled_counts):
    """Named below-spec audit warning, or None (Primary ruling
    #curation ts 1798787170.591359).

    The spec is 5 sampled per stratum. Warn -- never fail
    loud, so a deliberate test dispatch still runs -- when
    (a) the requested size is below spec with non-empty
    strata, or (b) a sampled count is below
    min(spec, stratum size), catching a code-side shortfall
    even at a spec-sized request. The warning carries the
    requested size, the spec, the strata sizes and the
    sampled counts so the thinning is visible in-cycle.
    """
    reasons = []
    if requested < AUDIT_SAMPLE_SPEC_SIZE \
            and any(size > 0 for size in strata_sizes.values()):
        reasons.append(
            "requested_below_spec_with_non_empty_strata")
    for stratum, size in strata_sizes.items():
        if sampled_counts[stratum] < min(
                AUDIT_SAMPLE_SPEC_SIZE, size):
            reasons.append(
                "sampled_below_min_spec_stratum_size:%s"
                % stratum)
    if not reasons:
        return None
    return {
        "warning": "audit_sample_size_below_spec",
        "requested_audit_sample_size": requested,
        "spec_audit_sample_size": AUDIT_SAMPLE_SPEC_SIZE,
        "strata_sizes": dict(strata_sizes),
        "sampled_counts": dict(sampled_counts),
        "reasons": reasons,
    }


def _validate_audit_sample_size(audit_sample_size):
    """Refuse a bad audit sample size before any store read,
    Put, or fetch (Data BLOCK on #300: it was validated only
    inside the sample derivation, after the reject-log Put and
    survivor fetches)."""
    if not isinstance(audit_sample_size, int) \
            or isinstance(audit_sample_size, bool):
        raise TriageError(
            "sample_size must be an int, got %r"
            % (audit_sample_size,))
    if audit_sample_size < 0:
        raise TriageError(
            "sample_size must not be negative, got %r"
            % (audit_sample_size,))


def _read_existing_triage_report(store, report_key, caps, *,
                                 date_str, run_id):
    """Validated existing report for this run_id, or None.

    One Class B attempt reserved before the read and counted
    even when the object is absent (#312 BLOCK fix). A present
    but invalid report fails loud named
    (``decision_index_corrupt``) -- never treated as absent,
    which would let a rerun overwrite it.
    """
    caps.reserve(class_b=1)
    try:
        body = store.get_object(report_key)
    except StoreObjectAbsent:
        return None
    try:
        return parse_triage_report(
            body, expected_date=date_str,
            expected_run_id=run_id)
    except DecisionIndexError as exc:
        raise TriageActionsError(
            exc.reason,
            "existing triage report %r is invalid (%s); "
            "refusing to overwrite it or proceed as if absent"
            % (report_key, exc.detail)) from exc


def _standing_triage_report(store, caps, *, date_str, run_id):
    """(report, version, key) of the standing partition.

    Lists the date's triage-report prefix (Class A per page)
    and selects the highest version with the full 0..n chain
    -- the same selection backfill/close/dedupe make -- then
    reads that report (one Class B, counted even when the
    listing showed none and the base key is probed, as
    before). ``(None, None, base_key)`` when no report
    stands.
    """
    base_key = triage_report_key(date_str, run_id)
    keys = _list_all(
        store, TRIAGE_REPORT_PREFIX + date_str + "/", caps)
    try:
        selected_key, version = select_triage_report_key(
            keys, date_str=date_str, run_id=run_id)
    except DecisionIndexError as exc:
        raise TriageActionsError(exc.reason, exc.detail) from exc
    key = selected_key if selected_key is not None else base_key
    report = _read_existing_triage_report(
        store, key, caps, date_str=date_str, run_id=run_id)
    if report is None:
        return None, None, base_key
    return report, (version if version is not None else 0), key


def _standing_headline_log(store, caps, *, date_str, run_id):
    """Standing headline-log entry for the run folder, or None.

    Lists ``curated/<date>/<run-id>/`` (Class A per page),
    classifies every key (malformed keys refuse, never
    ignored), and selects the highest log version with the
    full chain.
    """
    prefix = "curated/%s/%s/" % (date_str, run_id)
    entries = []
    for key in _list_all(store, prefix, caps):
        try:
            entry = classify_curated_key(key)
        except DedupeError as exc:
            raise TriageActionsError(
                "decision_index_disagreement", str(exc)) from exc
        if entry["kind"] == "headline_log":
            entries.append(entry)
    try:
        return select_headline_log(entries)
    except DedupeError as exc:
        raise TriageActionsError(
            "decision_index_disagreement", str(exc)) from exc


def _read_headline_log_body(store, caps, key):
    """Standing headline-log bytes, or None when absent.

    One Class B attempt reserved before the read, counted
    even when absent (same counting as the standing-report
    read). Used only to verify a log-ahead-by-one partial
    supersede landing is this dispatch's own log before
    completing the pair.
    """
    caps.reserve(class_b=1)
    try:
        return store.get_object(key)
    except StoreObjectAbsent:
        return None


def _existing_body_content_hash(store, caps, date_str,
                                article_id):
    """Stored bodies/ header content_hash, or None.

    One Class B attempt reserved before the read, counted even
    when absent. Absent / undecodable / headerless bodies
    return None: materialization re-Puts (overwrite) rather
    than trusting an unprovenanced object as current.
    """
    caps.reserve(class_b=1)
    try:
        body = store.get_object(body_key(date_str, article_id))
    except StoreObjectAbsent:
        return None
    try:
        header = body.decode("utf-8", errors="strict") \
            .split("\n---\n", 1)[0]
    except (UnicodeDecodeError, AttributeError):
        return None
    for line in header.splitlines():
        if line.startswith("content_hash: "):
            return line.split(": ", 1)[1].strip() or None
    return None


def _read_scrape_results(store, caps, key, *, report,
                         report_key):
    """Validated standing scrape-results object, or None.

    One Class B attempt reserved before the read, counted
    even when absent (same counting as the standing-report
    read). A present but invalid object fails loud named --
    never treated as absent, which would let a rerun
    overwrite it with a fresh scrape.
    """
    caps.reserve(class_b=1)
    try:
        body = store.get_object(key)
    except StoreObjectAbsent:
        return None
    try:
        return parse_scrape_results(
            body, triage_report=report,
            expected_triage_report_key=report_key)
    except DecisionIndexError as exc:
        raise TriageActionsError(
            exc.reason,
            "standing scrape results %r are invalid (%s); "
            "refusing to overwrite them or proceed as if "
            "absent" % (key, exc.detail)) from exc


def _verify_scrape_result_bodies(store, caps, results_obj):
    """Every claimed body key present by listing, or loud.

    Data condition on skip-if-valid repair: a valid results
    object pointing at a missing body fails loud at repair
    (force re-scrape is the remedy), never returns persisted
    results as if complete. QA edge: a post-deletion-move
    repair accepts the bodies-rejected/ equivalent for a
    claimed bodies/ key, so the legitimate move does not
    force a duplicate re-scrape. Listing pages are Class A
    per page on the dispatch ledger (reserve-before-request
    in _list_all), one listing per claimed body date per
    prefix.
    """
    claimed = [entry["body_key"] for entry in
               results_obj["results"] if entry["body_key"]]
    if not claimed:
        return
    present = set()
    for body_date in sorted({key.split("/")[1]
                             for key in claimed}):
        present.update(_list_all(
            store, "bodies/%s/" % body_date, caps))
        present.update(_list_all(
            store, "bodies-rejected/%s/" % body_date, caps))
    missing = []
    for key in claimed:
        rejected_equivalent = "bodies-rejected/" + \
            key[len("bodies/"):]
        if key not in present \
                and rejected_equivalent not in present:
            missing.append(key)
    if missing:
        raise TriageActionsError(
            "scrape_results_body_missing",
            "standing scrape results %r claim body key(s) %s "
            "absent from bodies/ and bodies-rejected/ "
            "listings; refusing to return persisted results "
            "as complete -- force re-scrape is the remedy"
            % (results_obj["scrape_results_key"], missing))


def _scrape_report_from_results(results_obj, caps, writer):
    """Scrape report reconstructed from persisted results.

    Skip-if-valid repair returns the persisted record, not a
    re-scrape: counts/tranches recompute from the entries.
    Decode/robots fetch counters were dispatch-local and are
    named not_recorded rather than fabricated.
    """
    entries = results_obj["results"]
    summary = results_obj["summary"]
    tranches = []
    tranche_numbers = sorted({e["tranche"] for e in entries})
    for number in tranche_numbers:
        rows = [e for e in entries if e["tranche"] == number]
        attempted = [e for e in rows if e["status"] in
                     ("scraped", "failed")
                     and e["reason"] != "feed_body_too_short"]
        by_reason = {}
        for row in rows:
            if row["status"] == "failed":
                by_reason[row["reason"]] = \
                    by_reason.get(row["reason"], 0) + 1
        scraped_rows = sum(
            1 for e in rows if e["status"] == "scraped")
        materialized_rows = sum(
            1 for e in rows
            if e["status"] == "body_materialized")
        existing_rows = sum(
            1 for e in rows
            if e["status"] == "body_materialized_existing")
        tranches.append({
            "tranche": number,
            "rank_from": rows[0]["rank"],
            "rank_to": rows[-1]["rank"],
            "pool": len(rows),
            "attempted": len(attempted),
            "stored": scraped_rows + materialized_rows,
            "failed": sum(
                1 for e in rows if e["status"] == "failed"),
            "failed_by_reason": by_reason,
            "deferred_cap": sum(
                1 for e in rows
                if e["status"] == "deferred_cap"),
            "not_attempted_target_reached": sum(
                1 for e in rows if e["status"]
                == "not_attempted_target_reached"),
            "not_attempted_time_budget": sum(
                1 for e in rows if e["status"]
                == "not_attempted_time_budget"),
            "scraped": scraped_rows,
            "body_materialized": materialized_rows,
            "body_materialized_existing": existing_rows,
            "body_in_record":
                materialized_rows + existing_rows,
            "fetchable": scraped_rows + materialized_rows
            + existing_rows,
            "fetch_rate": (
                round(scraped_rows / len(attempted), 4)
                if attempted else None),
        })
    failures_by_outlet = {}
    for entry in entries:
        if entry["status"] == "failed":
            failures_by_outlet[entry["outlet"]] = \
                failures_by_outlet.get(entry["outlet"], 0) + 1
    return {
        "dry_run": False,
        "reconstructed_from_scrape_results": True,
        "scrape_results_key":
            results_obj["scrape_results_key"],
        "survivors": len(entries),
        "scraped": summary["scraped"],
        "body_materialized": summary["body_materialized"],
        "body_materialized_existing":
            summary["body_materialized_existing"],
        "body_in_record": summary["body_materialized"]
        + summary["body_materialized_existing"],
        "bodies_stored": summary["bodies_stored"],
        "fetchable_bodies": summary["fetchable_bodies"],
        "failed": summary["failed"],
        "deferred_cap": summary["deferred_cap"],
        "attempted": summary["attempted"],
        "not_attempted_target_reached":
            summary["not_attempted_target_reached"],
        "not_attempted_time_budget":
            summary["not_attempted_time_budget"],
        "target_scraped": summary["target_scraped"],
        "stop_reason": summary["stop_reason"],
        "pool_exhausted": summary["pool_exhausted"],
        "target_reached": summary["target_reached"],
        "tranches": tranches,
        "complete": True,
        "robots_fetches": None,
        "article_fetches": None,
        "decode": {"status": "not_recorded_in_scrape_results"},
        "failures_by_outlet": failures_by_outlet,
        "failures_by_reason": summary["failed_by_reason"],
        "cap_usage": caps.usage(),
        "writes_attempted": writer.writes_attempted,
        "results": entries,
    }


def run_triage_dispatch(store, transport, *, run_id, date_str,
                        reject_ids, survivor_ids=None,
                        ranked_pool_ids=None, below_pool_ids=(),
                        already_curated_ids=(),
                        rank_tie_break=None,
                        pre_tie_break_ranked_pool_ids=None,
                        prior_undecided_ids=None,
                        edgar_prior_transport_failure_ids=(),
                        audit_sample_size=0, writer=None,
                        dry_run=True, now=None,
                        kill_switch_guard=None,
                        user_agent_contact=None, window_key=None,
                        force_window=False,
                        supersede_partition=False,
                        use_dedupe_block=False):
    """One headline-triage dispatch; returns the counted report.

    Order is deliberate: dormancy check before any store read,
    kill-switch guard (when supplied, i.e. the gated real R2
    path) before any store read, completeness validation
    before any Put or fetch, reject log before scraping (both
    charge the same caps ledger). A cap refusal from the guard
    read propagates (fail closed, zero store requests).
    """
    if not isinstance(dry_run, bool):
        raise WritePathUnavailable(
            "dry_run must be a bool, got %r" % (dry_run,))
    _validate_audit_sample_size(audit_sample_size)
    if ranked_pool_ids is not None and survivor_ids is not None:
        raise TriageError(
            "ranked_pool_ids and survivor_ids are the same "
            "bucket under two names; submit one")
    legacy_alias = ranked_pool_ids is None \
        and survivor_ids is not None
    if ranked_pool_ids is None:
        ranked_pool_ids = survivor_ids if survivor_ids is not None \
            else ()
    ranked_pool_ids = list(ranked_pool_ids)
    # Dispatch-path guard (item (4), Primary Dec 31, 2026):
    # cycles 8 and 16 burned their first dispatch on an
    # over-limit rank_tie_break found only after the manifest
    # load. Validate the declaration before any store read,
    # fetch, or Put; never truncate it silently.
    if rank_tie_break is not None:
        try:
            validate_rank_tie_break_input(rank_tie_break)
        except DecisionIndexError as exc:
            raise TriageActionsError(
                exc.reason, exc.detail) from exc
    elif ranked_pool_ids and not legacy_alias:
        raise TriageActionsError(
            "rank_tie_break_required",
            "rank_tie_break is required with a non-empty "
            "ranked pool (%d IDs); declare the tie-break used "
            "inside equal headline merit and redispatch -- "
            "nothing was read, fetched, or written"
            % len(ranked_pool_ids))
    if pre_tie_break_ranked_pool_ids is not None:
        pre_tie_break_ranked_pool_ids = list(
            pre_tie_break_ranked_pool_ids)
        if sorted(pre_tie_break_ranked_pool_ids) != \
                sorted(ranked_pool_ids) or len(
                    set(pre_tie_break_ranked_pool_ids)) != len(
                        pre_tie_break_ranked_pool_ids):
            raise TriageActionsError(
                "pre_tie_break_pool_mismatch",
                "pre_tie_break_ranked_pool_ids is not the "
                "ranked pool in a different order (%d IDs, "
                "%d unique, pool %d); rank before the "
                "tie-break prior must come from the same "
                "pool set"
                % (len(pre_tie_break_ranked_pool_ids),
                   len(set(pre_tie_break_ranked_pool_ids)),
                   len(ranked_pool_ids)))
    below_pool_ids = list(below_pool_ids)
    reject_ids = list(reject_ids)
    already_curated_ids = list(already_curated_ids)
    writer = writer if writer is not None else NullWriter()
    if dry_run and (not isinstance(writer, NullWriter)
                    or getattr(writer, "is_real_r2_writer", False)):
        raise WritePathUnavailable(
            "dry_run=True with a writing writer; refusing before "
            "any store read")
    if not dry_run and not getattr(writer, "is_real_r2_writer",
                                   False):
        raise WritePathUnavailable(
            "dry_run=False but no real R2 writer was supplied; "
            "enabling writes is Ben's Phase 3 go-ahead")
    # Validate the curated key shape before touching the store:
    # a malformed date/run_id is a loud refusal, not a read.
    rejects_key = curated_rejects_key(date_str, run_id)
    if window_key is not None:
        validate_window_key(window_key)
    if not isinstance(force_window, bool):
        raise DuplicateGuardError(
            "invalid_window_key",
            "force_window must be a bool, got %r"
            % (force_window,))
    if not isinstance(supersede_partition, bool):
        raise TriageActionsError(
            "invalid_supersede_partition",
            "supersede_partition must be a bool, got %r"
            % (supersede_partition,))
    if not isinstance(use_dedupe_block, bool):
        raise TriageActionsError(
            "invalid_use_dedupe_block",
            "use_dedupe_block must be a bool, got %r"
            % (use_dedupe_block,))
    if use_dedupe_block and already_curated_ids:
        raise TriageActionsError(
            "ambiguous_dedupe_source",
            "use_dedupe_block is set and already_curated_ids "
            "were also submitted; the dedupe bucket has "
            "exactly one source per dispatch -- submit the "
            "block or the hand-carried list, never both")
    if kill_switch_guard is not None \
            and kill_switch_guard.kill_switch_tripped():
        raise TriageActionsError(
            "kill_switch_tripped",
            "kill-switch flag is tripped or unreadable; "
            "refusing before any store read, fetch, or Put")
    caps = writer.caps
    manifest_key, manifest, records = _load_run(store, run_id, caps)
    started = manifest.get("started_at")
    if not isinstance(started, str) \
            or started[:10] != date_str:
        raise TriageActionsError(
            "date_run_mismatch",
            "dispatch date %r does not match manifest "
            "started_at %r; curated keys file under the run date"
            % (date_str, started))
    dedupe_block_summary = None
    if use_dedupe_block:
        block_window = window_key_from_run_id(run_id)
        if block_window is None:
            started_dt = datetime.strptime(
                started, "%Y-%m-%dT%H:%M:%SZ").replace(
                    tzinfo=timezone.utc)
            block_window = derive_window_key(started_dt)
        try:
            block = load_block(
                store, caps, run_id=run_id, date_str=date_str,
                manifest_key=manifest_key,
                window_key=block_window)
            verify_index_generation(store, caps, block)
        except DedupeBlockError as exc:
            raise TriageActionsError(
                exc.reason, exc.detail) from exc
        manifest_ids = manifest_record_ids(manifest)
        block_ids = block["new_ids"] \
            + block["already_curated_ids"]
        if sorted(block_ids) != sorted(manifest_ids) \
                or len(set(block_ids)) != len(block_ids) \
                or block.get("items_seen") != len(manifest_ids):
            raise TriageActionsError(
                "dedupe_block_footing_mismatch",
                "dedupe block for pinned run %r does not "
                "foot against the manifest: new_ids + "
                "already_curated_ids = %d IDs (items_seen "
                "%r) vs %d manifest records; refusing a "
                "bucket computed against a different record "
                "set" % (run_id, len(block_ids),
                         block.get("items_seen"),
                         len(manifest_ids)))
        already_curated_ids = list(block["already_curated_ids"])
        dedupe_block_summary = {
            "key": block["_block_key"],
            "schema": block["schema"],
            "enumeration_complete":
                block["enumeration_complete"],
            "index_gap_count": block.get("index_gap_count"),
            "index_gaps": block.get("index_gaps", []),
            "degraded_zero_filtration":
                block.get("degraded_zero_filtration", False),
            "index_generation": block["index_generation"],
            "already_curated_by_kind":
                block.get("already_curated_by_kind"),
            "resurfaced_ids": block["resurfaced_ids"],
        }
    # already_curated_ids is the cross-tick dedupe bucket
    # (dedupe_actions pre-triage report, Primary ruling
    # Dec 25, 2026): records code filtered before headline
    # triage. It extends the partition -- rejects + survivors
    # + already_curated = items seen, disjoint -- never
    # loosens it, so a repeat tick neither fails completeness
    # nor drops repeats silently.
    completeness = validate_triage(
        manifest, reject_ids=reject_ids,
        ranked_pool_ids=ranked_pool_ids,
        below_pool_ids=below_pool_ids,
        already_curated_ids=already_curated_ids)
    # Resurface count (Data condition): prior-cycle undecided
    # IDs (below-pool + unscraped pool remainder) that are
    # back in this run's items. Code cannot derive the prior
    # set from this dispatch alone -- the prior triage report
    # is a different run's object -- so the operator supplies
    # it from the previous cycle report; absent that, the
    # count is None (not supplied), never a fabricated zero.
    if prior_undecided_ids is None:
        resurface_ids = None
    else:
        item_set = set(manifest_record_ids(manifest))
        resurface_ids = sorted(
            set(prior_undecided_ids) & item_set)
    false_negative_sampling = {
        "denominators": {
            "headline_rejects": len(reject_ids),
            "not_selected_below_pool": len(below_pool_ids),
        },
        "sample_size_per_stratum": audit_sample_size,
    }
    item_ids = manifest_record_ids(manifest)
    by_id = {}
    for record in records:
        if not isinstance(record, dict):
            raise TriageActionsError(
                "normalized_record_malformed",
                "normalized record %r is not a dict" % (record,))
        record_id = record.get("record_id")
        if record_id in by_id:
            raise TriageActionsError(
                "normalized_record_duplicate",
                "duplicate normalized record for %r" % (record_id,))
        by_id[record_id] = record
    if set(by_id) != set(item_ids):
        raise TriageActionsError(
            "normalized_manifest_mismatch",
            "normalized records do not cover the manifest IDs "
            "exactly (missing %s, extra %s); refusing to triage "
            "against a partial record set"
            % (sorted(set(item_ids) - set(by_id)),
               sorted(set(by_id) - set(item_ids))))
    # EDGAR always-pass (Ben Jan 1, 2027; edgar_triage.py):
    # code derives the selection from the new (not
    # already_curated) records -- cap 5, EX-99.1 > oldest
    # carry > fresh, stale >3 trading days -- and enforces
    # the submitted buckets against it before any Put.
    # Stale drops are submitted below-pool and reclassified
    # here into their own bucket; overflow stays below-pool
    # carry. Carry identity is the prior-undecided input.
    new_ids = [i for i in item_ids
               if i not in set(already_curated_ids)]
    try:
        edgar_plan = plan_edgar_cycle(
            by_id, new_ids=new_ids,
            cycle_date=date.fromisoformat(date_str),
            carry_ids=(prior_undecided_ids
                       if prior_undecided_ids is not None
                       else None))
        enforce_edgar_plan(
            edgar_plan, reject_ids=reject_ids,
            ranked_pool_ids=ranked_pool_ids,
            below_pool_ids=below_pool_ids)
    except EdgarTriageError as exc:
        raise TriageActionsError(exc.reason, exc.detail) \
            from exc
    stale_drop_ids = list(edgar_plan["stale_drop_ids"])
    if stale_drop_ids:
        below_pool_ids = [i for i in below_pool_ids
                          if i not in set(stale_drop_ids)]
        completeness = validate_triage(
            manifest, reject_ids=reject_ids,
            ranked_pool_ids=ranked_pool_ids,
            below_pool_ids=below_pool_ids,
            already_curated_ids=already_curated_ids,
            stale_drop_ids=stale_drop_ids)
        false_negative_sampling["denominators"][
            "not_selected_below_pool"] = len(below_pool_ids)
    unfetchable_flags = derive_unfetchable_domain_flags(
        by_id, ranked_pool_ids, below_pool_ids,
        pre_tie_break_ranked_pool_ids)
    canonical_url_flags = derive_canonical_url_flags(
        by_id, ranked_pool_ids, below_pool_ids)
    prior_accepts, comparison_dates = _load_prior_accepts(
        store, caps, date_str=date_str, run_id=run_id)
    event_candidates, event_candidate_summary = \
        derive_event_candidates(
            by_id, ranked_pool_ids, below_pool_ids,
            prior_accepts)
    event_candidate_summary["comparison_dates"] = \
        comparison_dates
    flagged_pool = [f for f in unfetchable_flags
                    if f["bucket"] == "ranked_pool"]
    if flagged_pool and pre_tie_break_ranked_pool_ids is None:
        raise TriageActionsError(
            "rank_before_tie_break_required",
            "proven-unfetchable-domain item(s) %s in the "
            "ranked pool (%s) but no "
            "pre_tie_break_ranked_pool_ids submitted; rank "
            "before/after the tie-break prior must land in "
            "the triage report, not prose. Nothing written; "
            "redispatch with the pre-prior pool order."
            % (", ".join(
                "%s rank %d" % (f["record_id"], f["pool_rank"])
                for f in flagged_pool),
               UNFETCHABLE_DOMAIN_LIST_VERSION))
    log_text = build_headline_reject_log(
        records, reject_ids, stale_drop_ids=stale_drop_ids)
    log_body = log_text.encode("utf-8")
    # Slice 2a: build + serialize the persisted triage report
    # before any Put, and project BOTH Puts against the caps
    # ledger before the first one (QA addition, ruling item 5):
    # a dispatch that cannot afford log + report must refuse
    # before writing either, never strand a reject log whose
    # already_curated list exists nowhere persisted.
    report_key = triage_report_key(date_str, run_id)

    # Prior-cycle transport-failure IDs as submitted; a
    # same-partition repair may adopt the standing report's
    # persisted IDs instead (below), so a forgotten input
    # cannot reset the one-retry bound silently.
    submitted_prior_ids = sorted(
        set(edgar_prior_transport_failure_ids or ()))
    effective_prior_ids = list(submitted_prior_ids)
    prior_ids_source = (
        "submitted" if submitted_prior_ids else "none")

    def candidate_report(version, outcomes=None,
                         failure_ids=(), prior_ids=None):
        # v4 report names the scrape-results key for its
        # partition version, so the candidate is rebuilt at
        # the standing version for the repair comparison and
        # at standing+1 for a sanctioned supersede -- the
        # buckets/audit sample are identical either way.
        # Pre-scrape candidates carry pending_scrape outcomes
        # (prior IDs persisted before any fetch); the final
        # candidate after scrape carries the final outcomes
        # and the failure_decided pool-subset bucket.
        try:
            return build_triage_report(
                run_id=run_id, date_str=date_str,
                manifest_key=manifest_key,
                reject_ids=reject_ids,
                ranked_pool_ids=(None if legacy_alias
                                 else ranked_pool_ids),
                survivor_ids=(ranked_pool_ids if legacy_alias
                              else None),
                below_pool_ids=below_pool_ids,
                already_curated_ids=already_curated_ids,
                rank_tie_break=rank_tie_break,
                audit_sample_size=audit_sample_size,
                partition_version=version,
                unfetchable_domain_flags=unfetchable_flags,
                pre_tie_break_ranked_pool_ids=(
                    pre_tie_break_ranked_pool_ids),
                canonical_url_flags=canonical_url_flags,
                event_candidates=event_candidates,
                event_candidate_summary=(
                    event_candidate_summary),
                stale_drop_ids=stale_drop_ids,
                edgar_selection=edgar_plan,
                failure_decided_ids=list(failure_ids),
                edgar_outcomes=(
                    outcomes if outcomes is not None
                    else pending_edgar_outcomes(
                        edgar_plan,
                        prior_transport_failure_ids=(
                            submitted_prior_ids
                            if prior_ids is None
                            else prior_ids))))
        except DecisionIndexError as exc:
            raise TriageActionsError(
                exc.reason, exc.detail) from exc

    submitted_report = candidate_report(0)
    report_body = serialize_triage_report(submitted_report)
    # The persisted report is the single source for the audit
    # sample (Data acceptance ts 1798706771.405239): stdout
    # mirrors it, never a second derivation that could drift
    # (short-pool order included).
    false_negative_sampling.update({
        "selection_rule":
            submitted_report["audit_selection"]["rule"],
        "selection_version":
            submitted_report["audit_selection"]["version"],
        "headline_reject_status":
            submitted_report["audit_selection"]
            ["headline_reject_status"],
        "below_pool_status":
            submitted_report["audit_selection"]
            ["below_pool_status"],
        # Named below-spec warning (explicit null when the
        # sample meets spec), derived from the persisted
        # report's actual sampled lists so a code-side
        # shortfall warns too. Warning only, never fail-loud.
        "audit_sample_size_warning":
            audit_sample_size_warning(
                audit_sample_size,
                strata_sizes={
                    "headline_rejects": len(reject_ids),
                    "not_selected_below_pool":
                        len(below_pool_ids),
                },
                sampled_counts={
                    "headline_rejects": len(
                        submitted_report["audit_sample_ids"]),
                    "not_selected_below_pool": len(
                        submitted_report[
                            "audit_sample_below_pool_ids"]),
                }),
    })
    # Repair-overwrite / shifted-partition guard (#312 BLOCK
    # 1; Data pin 2 Dec 27): read/validate the STANDING
    # report (highest superseding version) before the first
    # Put. Identical partition proceeds as repair of the
    # standing pair below; a shifted partition fails closed
    # unless the explicit supersede flag sanctions landing
    # the next versioned pair. Invalid/conflicting fails
    # loud in the helper / here, before any Put or fetch.
    (existing_report, standing_version,
     standing_report_key) = _standing_triage_report(
        store, caps, date_str=date_str, run_id=run_id)
    partition_version = 0
    superseded_partition_version = None
    if supersede_partition and existing_report is None:
        raise TriageActionsError(
            "supersede_without_standing_partition",
            "supersede_partition is set but no triage report "
            "stands for run %r on %s; the flag sanctions a "
            "second pass over an already-triaged manifest "
            "only -- a first pass dispatches without it"
            % (run_id, date_str))
    # Duplicate-dispatch guard window: the ingest run's q15
    # slot. An explicit window_key must match the derived
    # slot exactly -- a differently-spelled or different-slot
    # key for the same run is the bypass QA pinned shut.
    derived_window = window_key_from_run_id(run_id)
    if derived_window is None:
        started_dt = datetime.strptime(
            started, "%Y-%m-%dT%H:%M:%SZ").replace(
                tzinfo=timezone.utc)
        derived_window = derive_window_key(started_dt)
    if window_key is not None and window_key != derived_window:
        raise DuplicateGuardError(
            "window_key_mismatch",
            "window_key %r does not match run %r's derived "
            "slot %r; refusing a differently-keyed dispatch "
            "for the same run" % (window_key, run_id,
                                  derived_window))
    window_key = derived_window
    existing_claims = list_claim_keys(
        store, "triage", window_key, caps)
    duplicate_guard = {
        "workflow": "triage",
        "window_key": window_key,
        "status": "unchecked",
        "force": force_window,
        "claim_key": None,
        "existing_claim_keys": existing_claims,
        "superseded_claim_keys": [],
    }
    if existing_report is not None:
        if existing_report["manifest_key"] != manifest_key:
            raise TriageActionsError(
                "triage_report_conflict",
                "existing triage report %r names manifest %r, "
                "not %r; refusing to overwrite it"
                % (standing_report_key,
                   existing_report["manifest_key"],
                   manifest_key))
        def same_partition(existing, candidate):
            # Partition identity is the buckets and their
            # footing fields. Event candidates are log-only
            # and depend on comparison-set store state at
            # dispatch time (an index landing later changes
            # comparison_dates), so they -- and the schema
            # version that carries them -- never make an
            # identical partition read as shifted; the repair
            # re-Puts the candidate with its fresher
            # candidates under the same keys.
            # EDGAR outcomes / failure_decided are derived
            # post-scrape from the standing scrape results,
            # not partition identity: a final standing report
            # and this dispatch's pending candidate are the
            # same partition. The prior-ID conflict check
            # below guards the one outcome input that is not
            # derivable from the store.
            strip = ("schema", "event_candidates",
                     "event_candidate_summary",
                     "edgar_outcomes", "failure_decided_ids")
            existing_cmp = {k: v for k, v in existing.items()
                            if k not in strip}
            candidate_cmp = {k: v for k, v in candidate.items()
                             if k not in strip}
            for cmp_ in (existing_cmp, candidate_cmp):
                cmp_["counts"] = {
                    k: v for k, v in cmp_["counts"].items()
                    if k != "failure_decided"}
            if existing.get("schema") not in (
                    "triage-report/v8", "triage-report/v9") \
                    and not candidate_cmp.get("stale_drop_ids"):
                # Pre-v8 standing report, no stale drops: the
                # EDGAR fields are new-schema bookkeeping, not
                # a shifted partition; repair re-Puts v9.
                candidate_cmp.pop("stale_drop_ids", None)
                candidate_cmp.pop("edgar_selection", None)
                candidate_cmp["counts"] = {
                    k: v for k, v in
                    candidate_cmp["counts"].items()
                    if k != "stale_drop"}
                existing_cmp["counts"] = {
                    k: v for k, v in
                    existing_cmp["counts"].items()
                    if k != "stale_drop"}
            return existing_cmp == candidate_cmp

        if same_partition(existing_report, candidate_report(
                standing_version)):
            # Repair of the standing pair: deterministic
            # keys/content at the standing version, never a
            # new version for the same partition.
            partition_version = standing_version
            report_key = standing_report_key
            submitted_report = candidate_report(
                standing_version)
            report_body = serialize_triage_report(
                submitted_report)
            # Pairing check (curated-folder listing, Class A
            # per page): a superseding report must pair with
            # its log, and a v0 report must not be silently
            # repaired under a log-ahead-by-one partial
            # supersede (log v1 standing) -- that pair is
            # completed only by re-dispatching the shifted
            # partition with the supersede flag. A v0 report
            # with no log (legacy) or a v0 log repairs as
            # before.
            log_entry = _standing_headline_log(
                store, caps, date_str=date_str, run_id=run_id)
            if standing_version > 0:
                if log_entry is None or \
                        log_entry["version"] != standing_version:
                    raise TriageActionsError(
                        "decision_index_disagreement",
                        "standing triage report version %d for "
                        "run %r has no paired headline log; "
                        "superseding report/log must land as a "
                        "pair" % (standing_version, run_id))
                rejects_key = log_entry["key"]
            elif log_entry is not None and \
                    log_entry["version"] != 0:
                raise TriageActionsError(
                    "decision_index_disagreement",
                    "standing triage report version 0 for run "
                    "%r stands under headline log version %d "
                    "(partial supersede landing); refusing an "
                    "identical-partition repair under the "
                    "unpaired log -- re-dispatch the shifted "
                    "partition with the supersede_partition "
                    "flag to complete the pair"
                    % (run_id, log_entry["version"]))
            # Retry-bound persistence (Data BLOCK item 2):
            # the standing report's prior transport-failure
            # IDs are the record. A repair that forgets the
            # input adopts them; a repair that submits a
            # different set refuses -- correcting the record
            # is a superseding partition, never a silent
            # reset of the one-retry bound.
            standing_outcomes = existing_report.get(
                "edgar_outcomes")
            standing_prior_ids = (
                standing_outcomes[
                    "prior_transport_failure_ids"]
                if isinstance(standing_outcomes, dict)
                else [])
            if submitted_prior_ids and \
                    submitted_prior_ids != standing_prior_ids:
                raise TriageActionsError(
                    "edgar_prior_transport_failure_conflict",
                    "submitted edgar_prior_transport_failure_"
                    "ids %s disagree with the standing triage "
                    "report's persisted %s for run %r; the "
                    "retry bound is recorded in the artifact "
                    "and a same-partition repair cannot reset "
                    "it -- re-dispatch with the persisted IDs, "
                    "omit the input to adopt them, or use "
                    "the supersede_partition flag to correct "
                    "the record. Nothing was written"
                    % (submitted_prior_ids,
                       standing_prior_ids, run_id))
            if standing_prior_ids and not submitted_prior_ids:
                effective_prior_ids = list(standing_prior_ids)
                prior_ids_source = "standing_report_adopted"
                submitted_report = candidate_report(
                    standing_version,
                    prior_ids=effective_prior_ids)
                report_body = serialize_triage_report(
                    submitted_report)
            # Preserve standing FAILURE-DECIDED log lines
            # through the repair's pre-scrape log re-Put: the
            # final log landed post-scrape, and overwriting
            # it with the pre-scrape shape would resurrect
            # failure-decided items in pending dedupe until
            # finalization re-lands. Standing IDs come from
            # the final report, or from the log itself when
            # finalization crashed between log and report.
            standing_failure_ids = list(
                existing_report.get("failure_decided_ids")
                or [])
            if not standing_failure_ids and log_entry \
                    is not None and edgar_plan["selected_ids"]:
                standing_log_body = _read_headline_log_body(
                    store, caps, log_entry["key"])
                if standing_log_body is not None:
                    try:
                        standing_decisions = \
                            parse_headline_reject_log(
                                standing_log_body.decode(
                                    "utf-8"),
                                run_id=run_id)
                    except (DedupeError,
                            UnicodeDecodeError) as exc:
                        raise TriageActionsError(
                            "headline_log_unreadable",
                            "standing headline log %r is "
                            "unreadable (%s); refusing to "
                            "repair over it"
                            % (log_entry["key"], exc)) from exc
                    standing_failure_ids = [
                        d["record_id"]
                        for d in standing_decisions
                        if d["kind"] == "failure_decided"]
            if standing_failure_ids:
                log_text = build_headline_reject_log(
                    records, reject_ids,
                    stale_drop_ids=stale_drop_ids,
                    failure_decided_ids=standing_failure_ids)
                log_body = log_text.encode("utf-8")
        elif not supersede_partition:
            # Data pin 2: fail closed. A success outcome here
            # is what let Dec 27 pool decisions land against
            # the pass-1 partition; the operator must either
            # stop or explicitly sanction a superseding pass.
            raise TriageActionsError(
                "shifted_partition_requires_supersede",
                "run %r already stands triaged at partition "
                "version %d (%r) and the submitted partition "
                "differs; refusing to overwrite, re-scrape, "
                "or report success under which decisions "
                "could land against the standing partition. "
                "Re-dispatch with the explicit "
                "supersede_partition flag to land version %d "
                "as a superseding pair, or stop."
                % (run_id, standing_version,
                   standing_report_key, standing_version + 1))
        else:
            # Curated-folder listing (Class A per page) to
            # select the standing log before landing the
            # next versioned pair.
            log_entry = _standing_headline_log(
                store, caps, date_str=date_str, run_id=run_id)
            if log_entry is not None and \
                    log_entry["version"] == standing_version + 1:
                # Partial supersede landing (Data nit on
                # #373, binding before the first supersede
                # dispatch): the log v(n+1) Put landed and
                # the report v(n+1) Put failed. Completing
                # is sanctioned only when the standing log
                # is byte-identical to the submitted log --
                # proof it is this dispatch's own landing,
                # not another partition's. The log is then
                # re-Put idempotently and the report lands
                # beside it; a differing log-ahead refuses
                # loud and is never overwritten to force a
                # pair.
                standing_log_body = _read_headline_log_body(
                    store, caps, log_entry["key"])
                if standing_log_body != log_body:
                    raise TriageActionsError(
                        "decision_index_disagreement",
                        "headline log version %d for run %r "
                        "stands ahead of triage report "
                        "version %d but its content is not "
                        "the submitted log; refusing to "
                        "overwrite it or complete a pair "
                        "against another partition's log"
                        % (log_entry["version"], run_id,
                           standing_version))
            elif log_entry is None or \
                    log_entry["version"] != standing_version:
                raise TriageActionsError(
                    "decision_index_disagreement",
                    "standing triage report version %d for run "
                    "%r has no paired headline log (standing "
                    "log %s); superseding report/log must land "
                    "as a pair before a further version can "
                    "supersede them"
                    % (standing_version, run_id,
                       "absent" if log_entry is None else
                       "version %d" % log_entry["version"]))
            superseded_partition_version = standing_version
            partition_version = standing_version + 1
            submitted_report = candidate_report(
                partition_version)
            report_body = serialize_triage_report(
                submitted_report)
            report_key = superseding_triage_report_key(
                date_str, run_id, partition_version)
            rejects_key = "%s/%s" % (
                log_entry["key"].rsplit("/", 1)[0],
                superseding_headline_log_name(
                    partition_version))
    # Scrape-results standing check (Data ruling option A):
    # read/validate the object this partition's v4 report
    # names before the first Put or fetch. Valid standing
    # results + every claimed body present by listing
    # (bodies-rejected/ equivalents accepted) = skip-if-valid
    # repair, no duplicate publisher fetches. Force is the
    # explicit re-scrape attestation. Absent = this dispatch
    # owes the results Put after scrape (attempted-0 too).
    results_key = submitted_report["scrape_results_key"]
    standing_results = _read_scrape_results(
        store, caps, results_key, report=submitted_report,
        report_key=report_key)
    skip_scrape = False
    if standing_results is not None and not force_window:
        _verify_scrape_result_bodies(
            store, caps, standing_results)
        skip_scrape = True
        scrape_results_status = "standing_valid_skip_rescrape"
    elif standing_results is not None:
        scrape_results_status = "force_rescrape_attested"
    else:
        scrape_results_status = "to_be_put_after_scrape"
    # Puts owed by this dispatch: log + report, plus the
    # results object unless a valid standing one is kept,
    # plus the EDGAR finalization re-Puts when items are
    # selected (final report always, final log when any
    # item failure-decides -- reserved worst-case before
    # the first Put so finalization can never strand on
    # caps after the scrape).
    finalization_puts = 2 if edgar_plan["selected_ids"] else 0
    owed_puts = (2 if skip_scrape else 3) + finalization_puts
    claimed_at = (now.astimezone(timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ") if now is not None else None)
    if dry_run:
        duplicate_guard = check_and_claim(
            store, writer, caps, workflow="triage",
            window_key=window_key, run_id=run_id,
            force=force_window, dry_run=True,
            claimed_at=claimed_at,
            existing_claim_keys=existing_claims)
    elif existing_report is not None and existing_claims:
        # Identical-partition repair or sanctioned
        # superseding pass over the same window/run: no new
        # claim (the window claim already stands and the
        # workflow concurrency group serializes dispatches);
        # the existing claim is named in the report and the
        # superseding pair is the audit trail.
        duplicate_guard = dict(
            duplicate_guard,
            status=("existing_claim_superseding_partition"
                    if superseded_partition_version is not None
                    else "existing_claim_repair"))
    else:
        # First dispatch, pre-guard repair (report, no claim),
        # or crashed/partial (claim, no report -- check_and_
        # claim fails loud unless force, superseded recorded).
        # Project claim + log + report + scrape-results
        # before the claim Put so a cap refusal strands no
        # claim (results Put reserved pre-scrape, body
        # budget drops by that 1 Put).
        if caps.class_a_attempts + 1 + owed_puts \
                > CLASS_A_PER_RUN \
                or caps.put_attempts + 1 + owed_puts \
                > PUT_PER_RUN:
            raise CapExceeded(
                "cap projection refuses before the claim Put: "
                "claim + reject log + triage report + "
                "scrape results (%d Class A / %d Put) do not "
                "fit the remaining ledger %s"
                % (1 + owed_puts, 1 + owed_puts, caps.usage()))
        duplicate_guard = check_and_claim(
            store, writer, caps, workflow="triage",
            window_key=window_key, run_id=run_id,
            force=force_window, dry_run=False,
            claimed_at=claimed_at,
            existing_claim_keys=existing_claims,
            # Dispatch-unique suffix: run_id is reused by
            # construction and claimed_at has second
            # resolution, so a same-second force retry would
            # otherwise collide with its own superseded
            # claim key and be blocked as same-run_id.
            claim_id="%s-%s-%s" % (
                run_id,
                (claimed_at or "unknown").replace("-", "")
                .replace(":", ""),
                uuid.uuid4().hex[:8]))
    # Results-object byte estimate for the projection: at
    # most 24 entries of whitelisted fields; 64 KiB is a
    # generous bound, checked before the first Put so the
    # post-scrape Put cannot strand on bytes either.
    results_bytes_estimate = 0 if skip_scrape else 65536
    if finalization_puts:
        # Final report/log are the standing shapes plus at
        # most 5 outcome rows / failure lines.
        results_bytes_estimate += len(log_body) \
            + len(report_body) + 65536
    if caps.class_a_attempts + owed_puts > CLASS_A_PER_RUN \
            or caps.put_attempts + owed_puts > PUT_PER_RUN \
            or caps.bytes_written + len(log_body) \
            + len(report_body) + results_bytes_estimate \
            > BYTES_PER_RUN:
        raise CapExceeded(
            "cap projection refuses before the first Put: "
            "reject log + triage report + scrape results "
            "(%d Class A / %d Put / %d bytes) do not fit "
            "the remaining ledger %s"
            % (owed_puts, owed_puts,
               len(log_body) + len(report_body)
               + results_bytes_estimate, caps.usage()))
    writer.put(rejects_key, log_body,
               content_type="text/plain")
    try:
        writer.put(report_key, report_body,
                   content_type="application/json")
    except Exception as exc:
        # Abort before scrape (ruling item 5): the reject log
        # Put already landed and writes_attempted counts it
        # honestly; survivors must not be fetched/decided
        # while the report -- the only persisted home of the
        # already_curated list -- failed to persist. Repair:
        # rerun the same run_id; the report key/content are
        # deterministic, so the repair Put is idempotent.
        raise TriageActionsError(
            "triage_report_put_failed",
            "triage report Put to %r failed after the reject "
            "log Put (%s: %s); aborting before scrape, no "
            "survivor fetched. Rerun the same run_id to repair "
            "(deterministic key, byte-identical report)."
            % (report_key, type(exc).__name__, exc)) from exc
    # Feed-body materialization (Ben ruling Dec 27, 2026):
    # Benzinga RSS full text + Alpaca include_content summary
    # are already in the record snippet, stamped in
    # provenance.body_source at ingest; triage materializes a
    # bodies/ entry from the record for ranked-pool items
    # only (one Put, zero publisher fetch -- Benzinga fetch is
    # bot-walled, Alpaca canonical URLs are wrong pages).
    # Source+stamp must agree: a stamped record from the
    # wrong source, summary-only, and pre-stamp records scrape
    # as before (next ingest tick stamps fresh Benzinga
    # records; old manifests are not retro-claimed full text).
    if skip_scrape:
        # Skip-if-valid repair: no publisher fetch, the
        # persisted results are the record (bodies verified
        # present by listing above).
        scrape = _scrape_report_from_results(
            standing_results, caps, writer)
        scrape["dry_run"] = dry_run
        scrape_results_obj = standing_results
    else:
        scrape_now = now or datetime.now(timezone.utc)
        survivors = []
        for article_id in ranked_pool_ids:
            record = by_id[article_id]
            provenance = record.get("provenance") or {}
            body_source = provenance.get("body_source")
            feed_body = (
                (record.get("source"), body_source) in (
                    ("benzinga", "benzinga-rss-full-text"),
                    ("zero-hedge", "zero-hedge-rss-full-text"),
                    ("thestreet", "thestreet-rss-full-text"),
                    ("business-insider",
                     "business-insider-atom-full-text"),
                    ("alpaca-news", "alpaca-include-content"))
                and body_source in FEED_BODY_DEPTHS
                and bool((record.get("snippet") or "").strip()))
            survivors.append({
                "article_id": article_id,
                # Title rides along for the scraper's wrong-content
                # guard (headline_body_mismatch); without it a
                # fetched wrong page stores under the wrong id.
                "title": record.get("title"),
                "canonical_url": record.get("canonical_url"),
                "outlet_name": provenance.get("outlet_name"),
                "feed_body_text": (record.get("snippet")
                                   if feed_body else None),
                "body_source": body_source,
                "content_hash": record.get("content_hash"),
            })
        scrape = scrape_survivors(
            survivors, transport, writer=writer, dry_run=dry_run,
            now=scrape_now, user_agent_contact=user_agent_contact,
            target_scraped=TARGET_FETCHABLE,
            tranche_sizes=WAVE_TRANCHES,
            time_budget_seconds=WAVE_TIME_BUDGET_SECONDS,
            # Results object + EDGAR finalization re-Puts
            # come out of the body budget up front.
            reserved_puts=1 + finalization_puts,
        existing_body_lookup=lambda article_id:
                _existing_body_content_hash(
                    store, caps,
                    scrape_now.astimezone(timezone.utc)
                    .strftime("%Y-%m-%d"), article_id))
        # Persist per-item results as their own object
        # (option A): Put once after scrape, even when
        # attempted-0, so close strictness is uniform. A
        # Put failure fails the dispatch loud; bodies
        # already stored stay (article_id keys, idempotent)
        # and same-run_id repair completes the pair.
        try:
            scrape_results_obj = build_scrape_results(
                run_id=run_id, date_str=date_str,
                manifest_key=manifest_key,
                partition_version=partition_version,
                triage_report_key=report_key, scrape=scrape)
        except DecisionIndexError as exc:
            raise TriageActionsError(
                exc.reason, exc.detail) from exc
        if standing_results is not None:
            # Force re-scrape attestation: the standing
            # object is never overwritten with different
            # content. Substantively identical results
            # (fetched_at/size aside -- a re-fetch restamps
            # both) keep the standing object; a substantive
            # difference fails loud and the superseding
            # partition is the sanctioned path.
            def substantive(obj):
                return (obj["summary"], [
                    {k: v for k, v in entry.items()
                     if k not in ("fetched_at", "size")}
                    for entry in obj["results"]])
            if substantive(scrape_results_obj) != \
                    substantive(standing_results):
                raise TriageActionsError(
                    "scrape_results_conflict",
                    "force re-scrape of run %r produced "
                    "results differing substantively from "
                    "standing %r; refusing to overwrite it "
                    "-- re-dispatch with the supersede_"
                    "partition flag to land a new versioned "
                    "pair" % (run_id, results_key))
            scrape_results_obj = standing_results
            scrape_results_status = \
                "force_rescrape_standing_results_kept"
        else:
            try:
                writer.put(
                    results_key,
                    serialize_scrape_results(
                        scrape_results_obj),
                    content_type="application/json")
            except Exception as exc:
                raise TriageActionsError(
                    "scrape_results_put_failed",
                    "scrape results Put to %r failed after "
                    "scrape (%s: %s); bodies already stored "
                    "stay, rerun the same run_id to repair "
                    "(the standing report/results keys are "
                    "deterministic)"
                    % (results_key, type(exc).__name__, exc)) \
                    from exc
            scrape_results_status = "put_after_scrape"
    edgar_outcomes = edgar_scrape_outcomes(
        edgar_plan, scrape.get("results"),
        prior_transport_failure_ids=effective_prior_ids)
    failure_decided_ids = sorted(
        edgar_outcomes["failure_decided_ids"])
    if edgar_plan["selected_ids"]:
        # Finalize the persisted outcomes same cycle (Data
        # BLOCK items 1-2): re-Put the headline log with
        # FAILURE-DECIDED lines first (pending dedupe counts
        # the decision even if the report Put then fails),
        # then the triage report with final outcomes + the
        # failure_decided pool-subset bucket. A failure here
        # fails the dispatch loud; same-run_id repair
        # re-derives from the standing scrape results and
        # completes the pair idempotently. Close refuses a
        # still-pending report by name.
        final_report = candidate_report(
            partition_version, outcomes=edgar_outcomes,
            failure_ids=failure_decided_ids)
        final_report_body = serialize_triage_report(
            final_report)
        try:
            if failure_decided_ids:
                final_log_text = build_headline_reject_log(
                    records, reject_ids,
                    stale_drop_ids=stale_drop_ids,
                    failure_decided_ids=failure_decided_ids)
                writer.put(
                    rejects_key,
                    final_log_text.encode("utf-8"),
                    content_type="text/plain")
                log_text = final_log_text
                log_body = final_log_text.encode("utf-8")
            writer.put(report_key, final_report_body,
                       content_type="application/json")
        except Exception as exc:
            raise TriageActionsError(
                "edgar_outcomes_finalize_put_failed",
                "finalizing EDGAR outcomes for run %r "
                "failed (%s: %s); the standing report may "
                "still read pending_scrape and close will "
                "refuse it by name. Rerun the same run_id "
                "to repair -- outcomes re-derive from the "
                "standing scrape results"
                % (run_id, type(exc).__name__, exc)) from exc
        submitted_report = final_report
        report_body = final_report_body
    items_seen = completeness["items_seen"]
    yield_report = {
        "items_seen": items_seen,
        "headline_rejects": len(reject_ids),
        "ranked_pool": len(ranked_pool_ids),
        "not_selected_below_pool": len(below_pool_ids),
        "already_curated": len(already_curated_ids),
        "stale_drop": len(stale_drop_ids),
        "failure_decided": len(failure_decided_ids),
        "fetchable_bodies": scrape.get(
            "fetchable_bodies", scrape["scraped"]),
        "fetchable_per_100_headlines": (
            round(100.0 * scrape.get(
                "fetchable_bodies", scrape["scraped"])
                / items_seen, 4)
            if items_seen else None),
        # Briefs are decided after this dispatch; briefs/100
        # headlines is reported at close, not guessed here.
        "briefs_per_100_headlines": None,
        "target_fetchable": TARGET_FETCHABLE,
        "target_reached": scrape["target_reached"],
        "pool_exhausted": scrape["pool_exhausted"],
        "stop_reason": scrape["stop_reason"],
        "tranches": scrape["tranches"],
        "resurface_count": (
            len(resurface_ids)
            if resurface_ids is not None else None),
    }
    return {
        "outcome": "success",
        "dry_run": dry_run,
        "run_id": run_id,
        "date": date_str,
        "manifest_key": manifest_key,
        "completeness": completeness,
        "already_curated_ids": list(already_curated_ids),
        "dedupe_source": ("dedupe_block" if use_dedupe_block
                          else "hand_carried"),
        "dedupe_block": dedupe_block_summary,
        "rejects_key": rejects_key,
        "reject_log_lines": len(reject_ids)
        + len(stale_drop_ids) + len(failure_decided_ids),
        "stale_drop_ids": stale_drop_ids,
        "failure_decided_ids": failure_decided_ids,
        "edgar_selection": edgar_plan,
        "edgar_outcomes": edgar_outcomes,
        "edgar_prior_transport_failure_ids":
            list(effective_prior_ids),
        "edgar_prior_transport_failure_source":
            prior_ids_source,
        "triage_report_key": report_key,
        "partition_version": partition_version,
        "supersede_partition": supersede_partition,
        "superseded_partition_version":
            superseded_partition_version,
        "triage_report": submitted_report,
        "scrape_results_key": results_key,
        "scrape_results_status": scrape_results_status,
        "scrape_results": scrape_results_obj,
        "unfetchable_domain_list_version":
            submitted_report[
                "unfetchable_domain_list_version"],
        "unfetchable_domain_flags":
            submitted_report["unfetchable_domain_flags"],
        "canonical_url_validation_version":
            submitted_report[
                "canonical_url_validation_version"],
        "canonical_url_flags":
            submitted_report["canonical_url_flags"],
        "event_candidates":
            submitted_report["event_candidates"],
        "event_candidate_summary":
            submitted_report["event_candidate_summary"],
        "audit_sample_ids":
            list(submitted_report["audit_sample_ids"]),
        "audit_sample_below_pool_ids": list(
            submitted_report["audit_sample_below_pool_ids"]),
        "false_negative_sampling": false_negative_sampling,
        "resurface_count": (
            len(resurface_ids)
            if resurface_ids is not None else None),
        "resurface_ids": resurface_ids,
        "scrape": scrape,
        "yield": yield_report,
        "window_key": window_key,
        "duplicate_guard": duplicate_guard,
        "cap_usage": caps.usage(),
        "would_be_objects": list(getattr(writer, "would_be", [])),
        "writes_attempted": writer.writes_attempted,
    }


def _curation_writes_enabled_from_env():
    # Curation's own enable variable, separate from ingest's
    # PIPELINE_WRITES_ENABLED (which stays deleted/absent):
    # the surfaces enable independently, Ben-gated each.
    return os.environ.get("CURATION_WRITES_ENABLED", "").strip() \
        .lower() in ("1", "true", "yes")


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Headline-triage dispatch (dry-run default).")
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--date", required=True,
                        help="Run date YYYY-MM-DD (UTC).")
    parser.add_argument("--reject-ids", default="",
                        help="Comma/whitespace separated IDs.")
    parser.add_argument("--survivor-ids", default="",
                        help="Legacy alias for --ranked-pool-ids.")
    parser.add_argument("--ranked-pool-ids", default="",
                        help="Ranked pool IDs in rank order "
                             "(max 24; order = rank).")
    parser.add_argument("--below-pool-ids", default="",
                        help="Not-selected-below-pool IDs "
                             "(undecided, not rejects).")
    parser.add_argument("--rank-tie-break", default="",
                        help="Tie-break used inside equal "
                             "headline merit (priors "
                             "tiebreak-only). Required with a "
                             "non-empty pool.")
    parser.add_argument(
        "--pre-tie-break-ranked-pool-ids", default="",
        help="Ranked pool IDs in pre-tie-break-prior order "
             "(same set as --ranked-pool-ids). Required when "
             "a proven-unfetchable-domain item is in the "
             "pool, so rank before/after the prior lands in "
             "the triage report.")
    parser.add_argument("--prior-undecided-ids", default="",
                        help="Prior cycle below-pool + "
                             "unscraped remainder IDs, for "
                             "the resurface count.")
    parser.add_argument(
        "--edgar-prior-transport-failure-ids", default="",
        help="Selected EDGAR IDs that already burned their "
             "one transport retry in a prior cycle; a second "
             "transport failure is failure-decided by name.")
    parser.add_argument("--already-curated-ids", default="",
                        help="Cross-tick dedupe bucket IDs from "
                             "the pre-triage dedupe report "
                             "(comma/whitespace separated).")
    parser.add_argument(
        "--use-dedupe-block", action="store_true",
        help="Take already_curated from the manifest-"
             "adjacent dedupe block the curation-bound "
             "ingest tick landed (pinned run_id binding, "
             "index-generation re-check, fail-loud missing/"
             "incomplete with manual pipeline-dedupe.yml "
             "recovery). Mutually exclusive with a non-empty "
             "--already-curated-ids.")
    parser.add_argument("--audit-sample-size", type=int, default=0)
    parser.add_argument("--mode", choices=("dry-run", "write"),
                        default="dry-run")
    parser.add_argument("--window-key", default=None,
                        help="Duplicate-guard q15 slot "
                             "YYYYMMDDTHHMMZ; must match the "
                             "run's derived slot.")
    parser.add_argument("--force-window", action="store_true",
                        help="Explicit recorded retry past an "
                             "existing triage claim.")
    parser.add_argument("--supersede-partition",
                        action="store_true",
                        help="Explicit sanctioned second pass "
                             "over an already-triaged manifest "
                             "with a shifted partition: lands "
                             "the next versioned superseding "
                             "report + headline-log pair. "
                             "Without it a shifted partition "
                             "fails closed.")
    parser.add_argument("--store-dir", default=None,
                        help="Local store directory (fixtures/dev "
                             "only; the workflow never passes it).")
    parser.add_argument("--report", default=None)
    args = parser.parse_args(argv)

    def emit(report, code):
        text = json.dumps(report, indent=2, sort_keys=True)
        if args.report:
            with open(args.report, "w", encoding="utf-8") as fh:
                fh.write(text + "\n")
        print(text)
        return code

    writer = None
    try:
        reject_ids = parse_id_list(args.reject_ids)
        survivor_ids = parse_id_list(args.survivor_ids)
        ranked_pool_ids = parse_id_list(args.ranked_pool_ids)
        below_pool_ids = parse_id_list(args.below_pool_ids)
        pre_tie_break_ids = parse_id_list(
            args.pre_tie_break_ranked_pool_ids)
        prior_undecided_ids = parse_id_list(
            args.prior_undecided_ids)
        already_curated_ids = parse_id_list(
            args.already_curated_ids)
        edgar_prior_transport_failure_ids = parse_id_list(
            args.edgar_prior_transport_failure_ids)
        _validate_audit_sample_size(args.audit_sample_size)
        # Same dispatch-path guard as run_triage_dispatch, run
        # before writer/store construction so an over-limit
        # declaration fails by name even on a dry-run dispatch
        # that holds no credentials.
        if args.rank_tie_break:
            try:
                validate_rank_tie_break_input(args.rank_tie_break)
            except DecisionIndexError as exc:
                raise TriageActionsError(
                    exc.reason, exc.detail) from exc
        curation_enabled = _curation_writes_enabled_from_env()
        caps = CapCounter()
        if args.store_dir:
            # Local fixtures/dev only; the workflow never
            # passes --store-dir. Writer factory first: write
            # mode + curation enabled fails closed on missing
            # R2 config before any store read or fetch, like
            # ingest. No kill-switch guard locally: it reads
            # real R2 and local runs hold no credentials.
            writer = make_writer(
                args.mode, curation_enabled, caps=caps)
            store = LocalDirectoryStore(args.store_dir)
            guard = None
        elif args.mode == "write" and not curation_enabled:
            raise TriageActionsError(
                "writes_not_enabled",
                "write mode but CURATION_WRITES_ENABLED is not "
                "set; both switches must be on before any real "
                "R2 read or Put, and enabling them is Ben's "
                "call. Nothing was read, fetched, or written.")
        elif args.mode != "write":
            raise TriageActionsError(
                "r2_store_unavailable_phase3",
                "dry-run dispatch holds no R2 credentials (the "
                "workflow wires secrets only for mode=write "
                "with CURATION_WRITES_ENABLED set), so the run "
                "manifest cannot be read; dispatch inputs were "
                "received and validated, nothing was read, "
                "fetched, or written.")
        else:
            # Both gates on: real store + writer + guard on
            # one caps ledger. Construction fails closed on
            # missing/invalid R2 config before any request.
            writer = make_writer(args.mode, True, caps=caps)
            store = make_r2_store(args.mode, True, caps=caps)
            guard = make_kill_switch_guard(
                args.mode, True, caps=caps)
        report = run_triage_dispatch(
            store,
            NoFollowTransport(),
            run_id=args.run_id, date_str=args.date,
            reject_ids=reject_ids,
            survivor_ids=survivor_ids or None,
            ranked_pool_ids=ranked_pool_ids or None,
            below_pool_ids=below_pool_ids,
            already_curated_ids=already_curated_ids,
            rank_tie_break=args.rank_tie_break or None,
            pre_tie_break_ranked_pool_ids=(
                pre_tie_break_ids
                if args.pre_tie_break_ranked_pool_ids.strip()
                else None),
            prior_undecided_ids=(
                prior_undecided_ids
                if args.prior_undecided_ids.strip() else None),
            edgar_prior_transport_failure_ids=(
                edgar_prior_transport_failure_ids),
            audit_sample_size=args.audit_sample_size,
            writer=writer, dry_run=(args.mode == "dry-run"),
            now=datetime.now(timezone.utc),
            kill_switch_guard=guard,
            # EDGAR fair-access contact for sec.gov scrape
            # fetches (same USER_AGENT_CONTACT secret ingest
            # uses; workflow maps it only behind both curation
            # gates). Header-only: never in report/body.
            user_agent_contact=os.environ.get(
                "USER_AGENT_CONTACT"),
            window_key=args.window_key or None,
            force_window=args.force_window,
            supersede_partition=args.supersede_partition,
            use_dedupe_block=args.use_dedupe_block)
        return emit(report, 0)
    except (TriageError, TriageActionsError,
            DedupeBlockError, ScraperError,
            DuplicateGuardError,
            WritePathUnavailable, R2StoreError, R2WriteError,
            CapExceeded, CounterUnavailable) as exc:
        # R2WriteError included now that the real writer can
        # be constructed here: a failed reject-log/body Put
        # must emit the counted report (actual
        # writes_attempted), never a bare traceback.
        return emit({
            "outcome": "failed",
            "reason": getattr(exc, "reason", type(exc).__name__),
            "detail": str(exc),
            "run_id": args.run_id,
            # Actual attempts, not a hardcoded 0: a failure
            # after the reject-log Put must report it (Data
            # BLOCK on #300).
            "writes_attempted": (
                writer.writes_attempted if writer is not None
                else 0),
        }, 1)


if __name__ == "__main__":
    raise SystemExit(main())
