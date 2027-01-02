"""Per-date decision index core (slice 1: pure, dormant).

Design: ``pipeline/docs/decision-index-design.md`` (#310, merged).
Slicing ruling: Primary, #pipeline ts 1798214721.744649, adopting
Data ts 1798213561.825079 and QA ts 1798214150.999339. This module
is slice 1 only -- schema v1 parse/validate/build/merge, exact-cover
footing, kind-conflict validation, pending/missing/disagreement
classification, deterministic probabilistic sampling, and cap
projection. It is pure: no R2, no network, no workflow wiring, no
writer. Nothing here reads or writes an index object; the close
dispatch (2b), triage-report persistence (2a), backfill (3), and
the dedupe read-path switch (4) are later slices, and every write
or enablement stays behind the existing Ben gates.

The index is a derived cache at ``curated-index/<YYYY-MM-DD>.json``
(schema ``decision-index/v1``), never the source of truth. A corrupt
index must fail loud with a named reason, never degrade into a
smaller ``already_curated`` set: unknown schema, a date that does
not match the key, counts that do not foot, malformed
record_id/content_hash/kind, a duplicate run_id, or the same
``(record_id, content_hash)`` pair under two kinds all raise
:class:`DecisionIndexError`. Exact duplicate pairs under the same
kind collapse (union semantics, as in ``cross_tick_dedupe``) and
are counted in the report. ``already_curated`` records are never
re-indexed under the closing run -- only ``already_curated_count``
is recorded, so ``len(entries) + already_curated_count`` foots to
the run manifest's record count.

Age-provenance contract (nit (b), pinned here for slice 4): a
pending run's age comes from the **R2-adapter listing** -- the
``list_page`` object shape ``writer.R2Store`` already returns,
``{"key", "size"?, "last_modified"?}`` with ``last_modified`` an
aware datetime parsed from ListObjectsV2 ``LastModified`` -- taking
the earliest object in the run folder, per the design note's
"earliest object last-modified time in the listing". The read-api
Worker listing carries no ``last_modified`` field (it carries
``uploaded``), so slice 4's read surface must present this adapter
shape (a dedicated read-only R2 credential listing, or an adapter
that normalizes the Worker's ``uploaded`` to ``last_modified``
before calling this core); it must not hand this core a listing
with no age and hope. Missing, naive, or unparseable age is a
named fail of the whole dedupe tick
(``decision_index_pending_age_missing`` / ``..._age_invalid``):
never default-young, never silently ignore the pending folder,
no decisions that tick.

Sampling (nit (d) / ruling item 6): deterministic probabilistic
sampling, seed derived from date + dispatch id, no persisted
state. It is *not* guaranteed rotation -- coverage is
probabilistic, and the dispatch report must record the seed and
sampled run_ids this helper returns so a sample is reproducible
after the fact.

Cap arithmetic (nit (a)): steady state 37 Class B of 500 at q15
(4 index + 1 current manifest + 4 sampled runs/date x 4 dates x
log+manifest); one pending run worst case 40 (37 + log + manifest
+ the +1 triage-report read the absent-log zero rule needs);
sampled worst case 53 (37 + 16 triage-report reads, one per
sampled run whose log is absent); combined worst case 56
(one absent-log pending run coinciding with the sampled
worst case, #344 nit 2; pending scales at 2-3 reads per
folder). :func:`project_class_b_reads`
carries the report reads explicitly so no caller tests against
the stale pre-nit 39.
"""
import hashlib
import json
import re
from datetime import date, datetime, timedelta, timezone


SCHEMA = "decision-index/v1"
# triage-report/v4 (Data ruling #pipeline ts 1798717546.934369,
# Primary assignment ts 1798718784.887839): v3 buckets + audit
# fields plus scrape_results_key naming the separate
# scrape-results/v1 object the triage dispatch Puts after
# scrape. v1-v3 reports still parse, scrape-results state
# named not_recorded_legacy_schema, never upgraded.
# triage-report/v5 (Primary assignment #curation
# ts 1798747578.422909, Data acceptance ts 1798746335.474579):
# v4 plus the mechanical proven-unfetchable-domain flag --
# every flagged item wherever it lands (ranked pool incl.
# remainder, or below-pool) with domain-list version, pool
# rank, and rank before/after the tie-break prior, so carry
# tracking fires from the artifact Data already reads instead
# of memory across cycles (the cycle-13 copper-Reuters miss).
# v1-v4 reports still parse, flag state named
# not_recorded_legacy_schema, never upgraded.
# triage-report/v6 (Primary ruling #pipeline
# ts 1798761986.024289, Data confirm ts 1798760751.662529,
# QA concur ts 1798761368.500889): v5 plus log-only
# canonical-URL validation flags -- deterministic URL-shape
# reasons a canonical URL is provably not an article page
# (missing / malformed / aggregator token / generic landing /
# outlet homepage / shared across records), derived in the
# dispatch from the run records. No reject-behaviour change:
# code flags and logs, Data still decides. Shape only -- a
# well-formed article URL for the wrong article (QA audit
# ts 1798751424.123349) is not detectable here and is never
# claimed. v1-v5 reports still parse, flag state named
# not_recorded_legacy_schema, never upgraded.
# triage-report/v7 (Primary ruling #pipeline
# ts 1798826861.854229, confirmed ts 1798830368.750919 /
# 1798833957.058659): v6 plus log-only event-dedupe stage-1
# candidates (event_dedupe.py) -- three separately tagged
# signal classes against prior-cycle accepts within 48 h,
# matched tokens + source fields logged, per-class counts
# including zero, verdict persisted null (stage 2 is Data's;
# class 3 verdicts split same-event vs
# same-filer-different-event). Never auto-rejecting: a
# candidate changes no bucket, rank, or decision. v1-v6
# reports still parse, candidate state named
# not_recorded_legacy_schema, never upgraded.
# triage-report/v9 (Data BLOCK on PR #429): v8 plus the
# failure_decided bucket (pool-subset, see below) and the
# persisted EDGAR outcome accounting incl. prior-cycle
# transport-failure IDs. v1-v8 reports still parse;
# failure_decided normalizes to [] and outcomes to
# not_recorded_legacy_schema, never fabricated.
TRIAGE_REPORT_SCHEMA = "triage-report/v9"
TRIAGE_REPORT_SCHEMA_V8 = "triage-report/v8"
TRIAGE_REPORT_SCHEMA_V7 = "triage-report/v7"
TRIAGE_REPORT_SCHEMA_V6 = "triage-report/v6"
TRIAGE_REPORT_SCHEMA_V5 = "triage-report/v5"
TRIAGE_REPORT_SCHEMA_V4 = "triage-report/v4"
TRIAGE_REPORT_SCHEMA_V3 = "triage-report/v3"
TRIAGE_REPORT_SCHEMA_V2 = "triage-report/v2"
TRIAGE_REPORT_SCHEMA_V1 = "triage-report/v1"
SCRAPE_RESULTS_SCHEMA = "scrape-results/v2"
SCRAPE_RESULTS_SCHEMA_V1 = "scrape-results/v1"
# Audit-sample selection (Data acceptance #pipeline ts
# 1798706771.405239, split ruling ts 1798710362.237099): the
# persisted triage report carries the exact sampled IDs in
# sampled order plus this rule/version and the run_id seed, so
# the sample reproduces from R2 alone. Hash order applies even
# when the pool is short (all taken), unlike the in-memory
# audit_sample() caller-order short-pool return -- caller order
# is not persisted, so it cannot reproduce from R2.
AUDIT_SELECTION_VERSION = "audit-sample/v1"
AUDIT_SELECTION_RULE = (
    "sha256(run_id + ':' + record_id) hex ascending; "
    "first sample_size_per_stratum per stratum "
    "(headline_rejects, not_selected_below_pool)")
# Proven-unfetchable publisher domains (Primary ruling
# #pipeline ts 1798740427.358899, QA guards
# ts 1798739827.013269): keyed to publisher domain, never the
# carrying source; named/versioned so a body landing or a
# matched-rule change voids the list pending re-proof.
# v1 is reuters.com only (12/12 robots_disallowed, matched
# group *, rule /, 0 bodies at ruling time).
UNFETCHABLE_DOMAIN_LIST_VERSION = "proven-unfetchable-domains/v1"
UNFETCHABLE_DOMAINS = ("reuters.com",)
# Canonical-URL validation (ruling above): versioned rule set
# so a reason/shape change is a new version, never a silent
# redefinition of flags already persisted.
CANONICAL_URL_VALIDATION_VERSION = "canonical-url-validation/v1"
# Event-dedupe stage 1 (triage-report/v7): versioned rule
# parameters; changing any is a new version, so candidate
# history stays comparable. The derive logic lives in
# event_dedupe.py, which imports these constants -- this core
# stays stdlib-only (purity-pinned).
EVENT_CANDIDATE_RULE_VERSION = "event-candidate/v1"
COMPARISON_SET_VERSION = "prior-cycle-accepts/v1"
STOPWORD_LIST_VERSION = "company-token-stopwords/v1"
JACCARD_THRESHOLD = 0.6
WINDOW_HOURS = 48
SIGNAL_CLASSES = (
    "headline_jaccard",
    "company_numeric",
    "edgar_filer_name",
)
CANDIDATE_TAGS = (
    "headline_extension",
    "short_common_single_token",
)
CORROBORATION_SIGNALS = (
    "shared_ticker",
    "shared_host",
    "shared_numeric_title",
)
VERDICTS_BY_CLASS = {
    "headline_jaccard": ("same_event", "distinct_event"),
    "company_numeric": ("same_event", "distinct_event"),
    "edgar_filer_name": ("same_event",
                         "same_filer_different_event"),
}
MATCH_FIELDS = (
    "title", "url_slug", "tickers", "outlet_name", "cik",
)
CANONICAL_URL_FLAG_REASONS = (
    "missing_canonical_url",
    "malformed_canonical_url",
    "aggregator_token_url",
    "generic_landing_url",
    "outlet_homepage_url",
    "shared_canonical_url",
)
# Move-since-publication inputs (Primary ruling #pipeline
# ts 1798761986.024289, Data conditions ts 1798760751.662529,
# QA addition ts 1798761368.500889): option (a), Data-supplied
# labelled price at decision time, no market-data fetch in the
# pipeline. Decision time is body stage -- after the pre-scrape
# triage report persists -- so inputs ride the close dispatch
# and persist as their own object beside the index. Price +
# source + as-of + publication timestamp persist, labelled
# outside research; missing is recorded missing (never imputed,
# never backfilled: a standing object with different bytes
# fails loud at close); the computed move is derived by code
# from the two stored prices and persisted beside its two
# input timestamps, so QA second-checks arithmetic on stored
# inputs, not a re-fetch.
MOVE_INPUTS_SCHEMA = "move-since-publication/v1"
MOVE_INPUTS_PREFIX = "curated-index/move-inputs/"
MOVE_INPUT_STATUSES = ("recorded", "missing")
MOVE_SOURCE_LABEL = "outside_research"
INDEX_PREFIX = "curated-index/"
TRIAGE_REPORT_PREFIX = "curated-index/triage-reports/"
SCRAPE_RESULTS_PREFIX = "curated-index/scrape-results/"
# stale_drop (Ben Jan 1, 2027 EDGAR always-pass rule, Primary
# pins ts 1798841157.180999): an EDGAR item dropped undecided
# past the 3-trading-day stale metric is its own decision kind
# -- never body_reject, so body/failure splits and reject
# metrics never absorb never-read items.
# failure_decided (Data BLOCK on PR #429): a selected EDGAR
# item whose required read failed terminally (second
# transient failure, or any permanent failure) is its own
# decision kind the same cycle -- never body_reject (no body
# was read) and never stale_drop (the read was attempted).
# Index runs written before either kind existed carry
# three- or four-kind counts; they parse with the missing
# kinds normalized to 0, never rewritten on disk until a
# merge re-serializes the date.
DECISION_KINDS = ("headline_reject", "brief", "body_reject",
                  "stale_drop", "failure_decided")
_LEGACY_DECISION_KINDS = ("headline_reject", "brief",
                          "body_reject")
_LEGACY_DECISION_KINDS_V8 = ("headline_reject", "brief",
                             "body_reject", "stale_drop")

# Pending bound (design note section 4): 2 hours from the folder's
# earliest listing last_modified -- 8 q15 ticks, long enough for
# Data's read/decide/close cycle, short enough that an abandoned
# run surfaces the same day. Named, reported with each pending
# run's age; past it is a named operational failure, not a cap one.
PENDING_AGE_BOUND = timedelta(hours=2)
PENDING_AGE_BOUND_SECONDS = int(PENDING_AGE_BOUND.total_seconds())

# Sampled reconciliation: 4 indexed runs per date per dispatch
# (Primary ruling, design note section 6), 4-date lookback window.
SAMPLE_RUNS_PER_DATE = 4
LOOKBACK_DATES = 4

# Age provenance, named so slice 4 and its fixtures test against
# the contract in the module docstring, not against a guess.
AGE_PROVENANCE = "r2_adapter_listing_last_modified"

_RECORD_ID_RE = re.compile(r"^[0-9a-f]{64}$")
_CONTENT_HASH_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_MANIFEST_KEY_RE = re.compile(
    r"^manifests/(\d{8}T\d{6}Z)-([A-Za-z0-9][A-Za-z0-9._-]*)\.json$")

_INDEX_KEYS = frozenset({"schema", "date", "generated_at", "runs"})
# below_pool_count / pool_undecided_count are the maximize-
# passes close amendment (Primary #prs ts 1798387779.071829):
# undecided buckets are count-only in the index, never entries,
# so entries + already_curated + below_pool + pool_undecided
# foots to the manifest. Runs written before the amendment
# lack the two counts; they parse as 0/0 (their exact cover
# had no undecided bucket) and normalize to the new shape.
_RUN_KEYS = frozenset({
    "run_id", "manifest_key", "counts", "already_curated_count",
    "below_pool_count", "pool_undecided_count", "entries",
})
_RUN_KEYS_LEGACY = frozenset({
    "run_id", "manifest_key", "counts", "already_curated_count",
    "entries",
})


class DecisionIndexError(Exception):
    """The index/pending input cannot be trusted; fail loudly.

    ``reason`` is the machine-readable named state
    (``decision_index_missing``, ``decision_index_disagreement``,
    ``decision_index_pending_expired``, ...); ``detail`` names the
    run(s)/values involved for the dispatch report.
    """

    def __init__(self, reason, detail):
        super().__init__(detail)
        self.reason = reason
        self.detail = detail


def _corrupt(detail):
    return DecisionIndexError("decision_index_corrupt", detail)


def _check_date(value, label="date"):
    if not isinstance(value, str) or not _DATE_RE.match(value):
        raise _corrupt("%s %r is not a YYYY-MM-DD date" % (label, value))
    try:
        date.fromisoformat(value)
    except ValueError:
        raise _corrupt("%s %r is not a real calendar date"
                       % (label, value))
    return value


def _check_run_id(value):
    if not isinstance(value, str) or not _RUN_ID_RE.match(value) \
            or ".." in value:
        raise _corrupt("run_id %r is not well-formed" % (value,))
    return value


def _check_record_id(value, label="record_id"):
    if not isinstance(value, str) or not _RECORD_ID_RE.match(value):
        raise _corrupt(
            "%s %r is not a 64-char hex record_id; refusing rather "
            "than guessing which record was decided" % (label, value))
    return value


def _check_content_hash(value):
    if not isinstance(value, str) \
            or not _CONTENT_HASH_RE.match(value):
        raise _corrupt(
            "content_hash %r is not sha256:<64 hex>; refusing "
            "rather than guessing the curated version" % (value,))
    return value


def _check_kind(value):
    if value not in DECISION_KINDS:
        raise _corrupt(
            "kind %r is not one of %s" % (value, list(DECISION_KINDS)))
    return value


def _check_count(value, label):
    if isinstance(value, bool) or not isinstance(value, int) \
            or value < 0:
        raise _corrupt("%s %r is not a non-negative int"
                       % (label, value))
    return value


def index_key(date_str):
    """``curated-index/<YYYY-MM-DD>.json`` for a date partition."""
    return "%s%s.json" % (INDEX_PREFIX, _check_date(date_str))


def triage_report_key(date_str, run_id):
    """Persisted triage-report key (design note section 3).

    Deterministic in (date, run_id): a repair rerun of the same
    run overwrites the same key with byte-identical content
    (slice 2a rerun identity, Primary ruling ts 1798214721.744649
    item 5); a new run_id names a different manifest, so the same
    manifest's decisions cannot be double-counted under two runs.
    """
    return "%s%s/%s.json" % (
        TRIAGE_REPORT_PREFIX, _check_date(date_str),
        _check_run_id(run_id))


# Superseding partitions (Dec 27, 2026 two-pass folder,
# #pipeline ts 1798597804.957399; Data pins
# ts 1798598783.906209, QA concur ts 1798599469.903259): a
# second curation pass over one manifest can land valid
# decisions outside the persisted pass-1 partition. The
# repair is a versioned superseding report (and matching
# headline log) alongside the preserved originals -- never
# an overwrite, never folder-side deletion. Version 0 is
# the base ``<run-id>.json``; version n>=1 is
# ``<run-id>.superseding-<n>.json``. Every reader selects
# deterministically: highest version present, with the
# full 0..n chain required -- a gap means an original was
# lost, so selection fails loud instead of guessing which
# partition stands.
_SUPERSEDING_REPORT_RE = re.compile(
    r"^([A-Za-z0-9][A-Za-z0-9._-]*)\.superseding-([1-9][0-9]*)"
    r"\.json$")


def superseding_triage_report_key(date_str, run_id, version):
    """Key of superseding triage report ``version`` (>=1)."""
    if isinstance(version, bool) or not isinstance(version, int) \
            or version < 1:
        raise _corrupt(
            "superseding version %r is not a positive int"
            % (version,))
    return "%s%s/%s.superseding-%d.json" % (
        TRIAGE_REPORT_PREFIX, _check_date(date_str),
        _check_run_id(run_id), version)


def scrape_results_key(date_str, run_id, version=0):
    """Persisted scrape-results key for a partition version.

    Version 0 is ``<run-id>.json``; a superseding partition
    version n>=1 is ``<run-id>.v<n>.json`` beside the preserved
    earlier versions, never an overwrite (Data ruling
    #pipeline ts 1798717546.934369, option A).
    """
    if isinstance(version, bool) or not isinstance(version, int) \
            or version < 0:
        raise _corrupt(
            "scrape-results partition version %r is not a "
            "non-negative int" % (version,))
    suffix = "" if version == 0 else ".v%d" % version
    return "%s%s/%s%s.json" % (
        SCRAPE_RESULTS_PREFIX, _check_date(date_str),
        _check_run_id(run_id), suffix)


def move_inputs_key(date_str, run_id):
    """Persisted move-inputs key for one run (see schema note
    above). Deterministic in (date, run_id); the close dispatch
    refuses a different-bytes resubmission, so the key names
    exactly one recorded decision-time input set."""
    return "%s%s/%s.json" % (
        MOVE_INPUTS_PREFIX, _check_date(date_str),
        _check_run_id(run_id))


_SCRAPE_RESULTS_KEY_RE = re.compile(
    r"^curated-index/scrape-results/(\d{4}-\d{2}-\d{2})/"
    r"([A-Za-z0-9][A-Za-z0-9._-]*?)(?:\.v([1-9][0-9]*))?\.json$")


def parse_scrape_results_key(key, *, date_str=None, run_id=None):
    """(date, run_id, partition_version) for a results key.

    Anything else is corruption, never ignored: a results
    object under an unrecognised key cannot prove which
    partition's scrape it records.
    """
    match = _SCRAPE_RESULTS_KEY_RE.match(key) \
        if isinstance(key, str) else None
    if not match or ".." in key:
        raise _corrupt(
            "scrape_results_key %r is not curated-index/"
            "scrape-results/<date>/<run-id>[.v<n>].json" % (key,))
    key_date, key_run, version = match.groups()
    _check_date(key_date)
    _check_run_id(key_run)
    if date_str is not None and key_date != date_str:
        raise _corrupt(
            "scrape_results_key %r is not filed under date %s"
            % (key, date_str))
    if run_id is not None and key_run != run_id:
        raise _corrupt(
            "scrape_results_key %r names run %r, not %r"
            % (key, key_run, run_id))
    return key_date, key_run, int(version) if version else 0


def parse_triage_report_key(key, *, date_str=None):
    """(run_id, version) for a triage-report key, else corrupt.

    Version 0 is the base report. Anything under the prefix
    that is neither shape is corruption, never ignored: an
    unrecognised report ignored is a partition resurrected.
    """
    prefix = TRIAGE_REPORT_PREFIX
    if date_str is not None:
        prefix += _check_date(date_str) + "/"
    if not isinstance(key, str) or not key.startswith(prefix):
        raise _corrupt(
            "triage report key %r is outside %r" % (key, prefix))
    rest = key[len(prefix):]
    if date_str is None:
        parts = rest.split("/")
        if len(parts) != 2:
            raise _corrupt(
                "triage report key %r is not "
                "curated-index/triage-reports/<date>/<name>"
                % (key,))
        _check_date(parts[0])
        rest = parts[1]
    if "/" in rest:
        raise _corrupt(
            "triage report key %r nests below its date" % (key,))
    match = _SUPERSEDING_REPORT_RE.match(rest)
    if match:
        return _check_run_id(match.group(1)), int(match.group(2))
    if ".superseding-" in rest:
        raise _corrupt(
            "triage report key %r carries a malformed "
            "superseding version" % (key,))
    if rest.endswith(".json") and len(rest) > len(".json"):
        return _check_run_id(rest[:-len(".json")]), 0
    raise _corrupt(
        "triage report key %r is not <run-id>.json or "
        "<run-id>.superseding-<n>.json" % (key,))


def select_triage_report_key(keys, *, date_str, run_id):
    """(key, version) of the standing report for one run.

    ``keys`` is a listing of triage-report keys for the date
    (other runs' keys are ignored, malformed keys are not).
    Returns (None, None) when the run has no report. The
    0..max chain must be complete: a superseding report
    without its preserved originals is refused loud.
    """
    _check_run_id(run_id)
    versions = {}
    for key in keys:
        key_run, version = parse_triage_report_key(
            key, date_str=date_str)
        if key_run != run_id:
            continue
        if version in versions:
            raise _corrupt(
                "run %s lists triage report version %d twice "
                "(%r, %r)" % (run_id, version,
                              versions[version], key))
        versions[version] = key
    if not versions:
        return None, None
    top = max(versions)
    missing = [v for v in range(top + 1) if v not in versions]
    if missing:
        raise _corrupt(
            "run %s triage reports %s lack version(s) %s; a "
            "superseding partition without its preserved "
            "originals cannot be trusted to stand"
            % (run_id, sorted(versions.values()), missing))
    return versions[top], top


_TRIAGE_REPORT_KEYS_V1 = frozenset({
    "schema", "run_id", "date", "manifest_key", "reject_ids",
    "survivor_ids", "already_curated_ids", "counts",
})
_TRIAGE_REPORT_COUNT_KEYS_V1 = frozenset({
    "items_seen", "headline_rejects", "survivors",
    "already_curated",
})
# triage-report/v2 (maximize-passes ruling, Primary #curation
# ts 1798301316.074459): ranked_pool_ids order = rank,
# preserved verbatim incl. the declared rank_tie_break (priors
# tiebreak-only, default-keep); not_selected_below_pool_ids is
# the fourth bucket -- undecided, never indexed, never a
# reject. Other buckets sort for byte-identical repair; pool
# order is semantic, so a same-set/different-rank resubmission
# is a shifted partition (fail-closed pin-2 guard in
# triage_actions), not a repair.
_TRIAGE_REPORT_KEYS_V2 = frozenset({
    "schema", "run_id", "date", "manifest_key", "reject_ids",
    "ranked_pool_ids", "not_selected_below_pool_ids",
    "already_curated_ids", "rank_tie_break", "counts",
})
# triage-report/v3: v2 buckets plus the audit-sample fields
# above. v1/v2 reports still parse (normalized audit fields
# named not_recorded_legacy_schema, schema preserved, never
# silently rewritten as v3); a same-partition repair of a
# pre-v3 standing report therefore reads as a shifted
# partition and needs the explicit supersede flag, same as
# the v1 -> v2 precedent -- fail closed, never a silent
# in-place upgrade of a standing report.
_TRIAGE_REPORT_KEYS_V3 = _TRIAGE_REPORT_KEYS_V2 | frozenset({
    "audit_sample_ids", "audit_sample_below_pool_ids",
    "audit_selection",
})
_TRIAGE_REPORT_KEYS_V4 = _TRIAGE_REPORT_KEYS_V3 | frozenset({
    "scrape_results_key",
})
_TRIAGE_REPORT_KEYS_V5 = _TRIAGE_REPORT_KEYS_V4 | frozenset({
    "unfetchable_domain_list_version",
    "unfetchable_domain_flags",
    "pre_tie_break_ranked_pool_ids",
})
_TRIAGE_REPORT_KEYS_V6 = _TRIAGE_REPORT_KEYS_V5 | frozenset({
    "canonical_url_validation_version",
    "canonical_url_flags",
})
_TRIAGE_REPORT_KEYS_V7 = _TRIAGE_REPORT_KEYS_V6 | frozenset({
    "event_candidates",
    "event_candidate_summary",
})
# triage-report/v8 (EDGAR always-pass, edgar_triage.py): v7
# plus the code-derived stale_drop bucket and the persisted
# EDGAR selection (cap, priority order, exhibit counts incl.
# unknowns, per-item disposition/age) close exact-covers and
# QA cap-adherence checks read from. v1-v7 reports still
# parse; stale_drop normalizes to [] and the selection to
# not_recorded_legacy_schema, never fabricated.
_TRIAGE_REPORT_KEYS_V8 = _TRIAGE_REPORT_KEYS_V7 | frozenset({
    "stale_drop_ids",
    "edgar_selection",
})
# triage-report/v9 (Data BLOCK on PR #429): v8 plus the
# failure_decided bucket and the persisted EDGAR outcomes.
# failure_decided_ids is a SUBSET of ranked_pool_ids (the
# items were selected and pooled; their read failed
# terminally), not a disjoint partition bucket -- unlike
# stale_drop, which is carved out of below-pool before
# scrape. It therefore adds nothing to items_seen; close
# carves it out of pool_undecided instead. edgar_outcomes
# is pending_scrape in the pre-scrape report Put (carrying
# the prior-cycle transport-failure IDs) and final in the
# post-scrape re-Put; v1-v8 reports parse with
# failure_decided [] / outcomes not_recorded_legacy_schema.
_TRIAGE_REPORT_KEYS = _TRIAGE_REPORT_KEYS_V8 | frozenset({
    "failure_decided_ids",
    "edgar_outcomes",
})
_EDGAR_OUTCOMES_KEYS = frozenset({
    "rule_version", "status", "selected", "slots_consumed",
    "counts_by_outcome", "carry_ids", "failure_decided_ids",
    "prior_transport_failure_ids", "unknown_failure_reasons",
    "outcomes",
})
_EDGAR_OUTCOME_KEYS = frozenset({
    "record_id", "outcome", "classification", "scrape_status",
    "scrape_reason", "slot_consumed",
    "prior_transport_failure",
})
_EDGAR_OUTCOME_NAMES = (
    "body_stored", "transport_failure_carry",
    "transport_failure_decided", "permanent_failure_decided",
    "not_attempted_carry",
)
_EDGAR_CLASSIFICATIONS = (
    "transient", "permanent", "operator_side_carry",
    "unknown_default_transient",
)
_EDGAR_SELECTION_KEYS = frozenset({
    "rule_version", "cap", "stale_trading_days",
    "carry_known", "new_edgar", "exhibit_counts",
    "selected_ids", "overflow_carry_ids", "stale_drop_ids",
    "items",
})
_EDGAR_ITEM_KEYS = frozenset({
    "record_id", "exhibit", "carry", "published_date",
    "age_trading_days", "disposition",
})
_EDGAR_EXHIBITS = ("ex_99_1", "non_exhibit", "unknown")
_EDGAR_DISPOSITIONS = ("selected", "overflow_carry",
                       "stale_drop")
_EVENT_CANDIDATE_KEYS = frozenset({
    "signal_class", "record_id", "bucket", "pool_rank",
    "prior_record_id", "prior_run_id", "prior_date",
    "headline_jaccard", "matched_tokens", "tags",
    "corroboration", "verdict",
})
_EVENT_CANDIDATE_SUMMARY_KEYS = frozenset({
    "rule_version", "comparison_set_version",
    "stopword_list_version", "jaccard_threshold",
    "window_hours", "prior_accept_count", "pairs_compared",
    "skipped_unparseable_published_pairs", "counts_by_class",
    "comparison_dates",
})
_MATCHED_TOKEN_KEYS = frozenset({
    "token", "current_field", "prior_field",
})
_CANONICAL_URL_FLAG_KEYS = frozenset({
    "record_id", "bucket", "pool_rank", "reason",
    "canonical_url_host", "source_family",
})
_UNFETCHABLE_FLAG_KEYS = frozenset({
    "record_id", "domain", "matched_by", "bucket",
    "pool_rank", "rank_before_tie_break",
    "rank_after_tie_break",
})
_AUDIT_SELECTION_KEYS = frozenset({
    "rule", "version", "seed", "sample_size_per_stratum",
    "headline_reject_pool_size", "below_pool_size",
    "headline_reject_status", "below_pool_status",
})
_TRIAGE_REPORT_COUNT_KEYS = frozenset({
    "items_seen", "headline_rejects", "ranked_pool",
    "survivors", "not_selected_below_pool", "already_curated",
    "stale_drop", "failure_decided",
})
_TRIAGE_REPORT_COUNT_KEYS_V8 = frozenset({
    "items_seen", "headline_rejects", "ranked_pool",
    "survivors", "not_selected_below_pool", "already_curated",
    "stale_drop",
})
_TRIAGE_REPORT_COUNT_KEYS_LEGACY = frozenset({
    "items_seen", "headline_rejects", "ranked_pool",
    "survivors", "not_selected_below_pool", "already_curated",
})


def _check_ranked_pool(ids, label="ranked_pool_ids"):
    """Ranked pool bucket: validated, duplicates loud, order
    preserved verbatim (order = rank; never sorted)."""
    if isinstance(ids, (str, bytes, dict)) or ids is None:
        raise _corrupt("%s must be an iterable of record_ids, "
                       "not %r" % (label, ids))
    checked = []
    seen = set()
    for record_id in ids:
        _check_record_id(record_id, label=label)
        if record_id in seen:
            raise _corrupt("%s lists record_id %s twice"
                           % (label, record_id))
        seen.add(record_id)
        checked.append(record_id)
    return checked


RANK_TIE_BREAK_MAX_CHARS = 200


def validate_rank_tie_break_input(value):
    """Dispatch-path guard for the declared tie-break.

    Cycles 8 and 16 (Dec 31, 2026) each burned a first triage
    dispatch on a rank_tie_break over the limit, discovered only
    after the manifest load. This check runs before any store
    read and names the actual length, the limit and the excess
    so the redispatch is a mechanical shorten, not a guess. It
    never truncates: the declaration stays the operator's words,
    shortened by the operator, not silently rewritten by code.
    """
    if not isinstance(value, str) or not value.strip() \
            or "\n" in value:
        raise DecisionIndexError(
            "invalid_rank_tie_break",
            "rank_tie_break must be non-empty one-line text "
            "(<=%d chars); pool order = rank must carry the "
            "tie-break used, priors tiebreak-only"
            % RANK_TIE_BREAK_MAX_CHARS)
    if len(value) > RANK_TIE_BREAK_MAX_CHARS:
        raise DecisionIndexError(
            "rank_tie_break_too_long",
            "rank_tie_break is %d chars, limit is %d "
            "(%d over); shorten the declaration and "
            "redispatch -- nothing was read, fetched, or "
            "written" % (len(value), RANK_TIE_BREAK_MAX_CHARS,
                         len(value) - RANK_TIE_BREAK_MAX_CHARS))
    return value


def _check_tie_break(value):
    if not isinstance(value, str) or not value.strip() \
            or len(value) > RANK_TIE_BREAK_MAX_CHARS \
            or "\n" in value:
        raise _corrupt(
            "rank_tie_break %r is not a declared tie-break "
            "(non-empty text, <=%d chars, one line); pool "
            "order = rank must carry the tie-break used, "
            "priors tiebreak-only"
            % (value, RANK_TIE_BREAK_MAX_CHARS))
    return value


def _url_host(url):
    """Hostname of an http(s) URL, else None. Hand-parsed so
    this core keeps its stdlib-minimal import pin (hashlib /
    json / re / datetime, purity-tested)."""
    match = re.match(
        r"^[A-Za-z][A-Za-z0-9+.-]*://([^/?#]+)", url.strip())
    if not match:
        return None
    authority = match.group(1).rsplit("@", 1)[-1]
    host = authority.split(":", 1)[0].strip().lower()
    return host or None


def _host_matches_domain(host, domain):
    host = (host or "").strip().lower().rstrip(".")
    return host == domain or host.endswith("." + domain)


def _unfetchable_match(record):
    """(domain, matched_by) for a normalized record, or None.

    Publisher domain only (Primary ruling ts 1798740427.358899):
    the canonical URL host (Finnhub carries the publisher URL),
    else the provenance outlet_url host (Google News carries a
    token URL as canonical and the outlet homepage as
    outlet_url). The carrying source is never the key, so a
    fetchable publisher on the same feed is never flagged.
    """
    if not isinstance(record, dict):
        return None
    provenance = record.get("provenance") or {}
    for matched_by, url in (
            ("canonical_url_host", record.get("canonical_url")),
            ("outlet_url_host", provenance.get("outlet_url"))):
        if not isinstance(url, str) or not url.strip():
            continue
        host = _url_host(url)
        for domain in UNFETCHABLE_DOMAINS:
            if _host_matches_domain(host, domain):
                return domain, matched_by
    return None


def derive_unfetchable_domain_flags(
        records_by_id, ranked_pool_ids, below_pool_ids,
        pre_tie_break_ranked_pool_ids=None):
    """Mechanical flags for proven-unfetchable-domain items.

    Pool flags in rank order (remainder included -- wherever
    the item lands in the pool), then below-pool flags in
    sorted bucket order (record_id order, matching
    _check_id_bucket) regardless of submitted order -- the
    validator pins flag order to the sorted bucket, so
    deriving in submitted order fails closed on any unsorted
    below-pool submission (cycle 33, canonical flags). ``rank_before_tie_break`` comes from the
    operator-submitted pre-prior pool order; without it a pool
    flag's before-rank is None here and the report validator
    refuses to persist it, so the before/after log cannot
    silently depend on prose again.
    """
    pre_rank = {}
    if pre_tie_break_ranked_pool_ids is not None:
        pre_rank = {
            record_id: index + 1
            for index, record_id in enumerate(
                pre_tie_break_ranked_pool_ids)}
    flags = []
    for index, record_id in enumerate(ranked_pool_ids):
        match = _unfetchable_match(records_by_id.get(record_id))
        if match is None:
            continue
        domain, matched_by = match
        flags.append({
            "record_id": record_id,
            "domain": domain,
            "matched_by": matched_by,
            "bucket": "ranked_pool",
            "pool_rank": index + 1,
            "rank_before_tie_break": pre_rank.get(record_id),
            "rank_after_tie_break": index + 1,
        })
    for record_id in sorted(below_pool_ids):
        match = _unfetchable_match(records_by_id.get(record_id))
        if match is None:
            continue
        domain, matched_by = match
        flags.append({
            "record_id": record_id,
            "domain": domain,
            "matched_by": matched_by,
            "bucket": "not_selected_below_pool",
            "pool_rank": None,
            "rank_before_tie_break": None,
            "rank_after_tie_break": None,
        })
    return flags


def _check_unfetchable_fields(report, *, pool, below):
    """Validate v5 flag fields against the buckets.

    The validator cannot re-derive domains (it holds no
    records), so it pins everything the buckets prove: list
    version, flag order, pool rank = position, before-rank =
    position in the submitted pre-prior order (same set as the
    pool), and a pool flag without a pre-prior order is
    corruption, never a silently unlogged demotion.
    """
    version = report["unfetchable_domain_list_version"]
    if version != UNFETCHABLE_DOMAIN_LIST_VERSION:
        raise _corrupt(
            "unfetchable_domain_list_version %r is not %r; an "
            "unversioned flag list cannot be audited"
            % (version, UNFETCHABLE_DOMAIN_LIST_VERSION))
    pre = report["pre_tie_break_ranked_pool_ids"]
    if pre is not None:
        pre = _check_ranked_pool(
            pre, label="pre_tie_break_ranked_pool_ids")
        if sorted(pre) != sorted(pool):
            raise _corrupt(
                "pre_tie_break_ranked_pool_ids %r is not the "
                "ranked pool %r in a different order; the "
                "before-rank must come from the same pool"
                % (pre, pool))
    flags = report["unfetchable_domain_flags"]
    if not isinstance(flags, list):
        raise _corrupt(
            "unfetchable_domain_flags %r is not a list"
            % (flags,))
    pool_rank = {r: i + 1 for i, r in enumerate(pool)}
    pre_rank = ({r: i + 1 for i, r in enumerate(pre)}
                if pre is not None else {})
    below_set = set(below)
    seen = set()
    order_keys = []
    for flag in flags:
        if not isinstance(flag, dict) \
                or set(flag) != _UNFETCHABLE_FLAG_KEYS:
            raise _corrupt(
                "unfetchable flag keys %r are not exactly %s"
                % (sorted(flag) if isinstance(flag, dict)
                   else flag, sorted(_UNFETCHABLE_FLAG_KEYS)))
        record_id = _check_record_id(
            flag["record_id"], label="unfetchable flag")
        if record_id in seen:
            raise _corrupt(
                "unfetchable_domain_flags lists %s twice"
                % record_id)
        seen.add(record_id)
        if flag["domain"] not in UNFETCHABLE_DOMAINS:
            raise _corrupt(
                "unfetchable flag domain %r is not on %s %r"
                % (flag["domain"],
                   UNFETCHABLE_DOMAIN_LIST_VERSION,
                   list(UNFETCHABLE_DOMAINS)))
        if flag["matched_by"] not in (
                "canonical_url_host", "outlet_url_host"):
            raise _corrupt(
                "unfetchable flag matched_by %r is not a "
                "publisher-domain match" % (flag["matched_by"],))
        if flag["bucket"] == "ranked_pool":
            if record_id not in pool_rank:
                raise _corrupt(
                    "unfetchable flag %s claims ranked_pool "
                    "but is not in the pool" % record_id)
            rank = pool_rank[record_id]
            if flag["pool_rank"] != rank \
                    or flag["rank_after_tie_break"] != rank:
                raise _corrupt(
                    "unfetchable flag %s pool_rank / "
                    "rank_after_tie_break %r/%r does not foot "
                    "to pool position %d"
                    % (record_id, flag["pool_rank"],
                       flag["rank_after_tie_break"], rank))
            if pre is None:
                raise _corrupt(
                    "unfetchable flag %s at pool rank %d has "
                    "no pre_tie_break_ranked_pool_ids; rank "
                    "before the tie-break prior must be "
                    "logged in the report, not prose"
                    % (record_id, rank))
            if flag["rank_before_tie_break"] != \
                    pre_rank[record_id]:
                raise _corrupt(
                    "unfetchable flag %s "
                    "rank_before_tie_break %r does not foot "
                    "to pre-prior position %d"
                    % (record_id,
                       flag["rank_before_tie_break"],
                       pre_rank[record_id]))
            order_keys.append((0, rank))
        elif flag["bucket"] == "not_selected_below_pool":
            if record_id not in below_set:
                raise _corrupt(
                    "unfetchable flag %s claims "
                    "not_selected_below_pool but is not in "
                    "that bucket" % record_id)
            if flag["pool_rank"] is not None \
                    or flag["rank_before_tie_break"] is not None \
                    or flag["rank_after_tie_break"] is not None:
                raise _corrupt(
                    "unfetchable flag %s below-pool ranks "
                    "%r/%r/%r must be explicit nulls; it was "
                    "never ranked"
                    % (record_id, flag["pool_rank"],
                       flag["rank_before_tie_break"],
                       flag["rank_after_tie_break"]))
            order_keys.append((1, below.index(record_id)))
        else:
            raise _corrupt(
                "unfetchable flag bucket %r is not "
                "ranked_pool / not_selected_below_pool"
                % (flag["bucket"],))
    if order_keys != sorted(order_keys):
        raise _corrupt(
            "unfetchable_domain_flags order %r is not pool "
            "rank order then below-pool bucket order"
            % (order_keys,))
    return version, [dict(f) for f in flags], pre


# Path shapes that are a landing/index page, never an article:
# root, or one generic segment with no query. A query string
# (e.g. /?p=12345) can carry the article identity, so generic
# shapes with a query are not flagged on shape alone.
_GENERIC_LANDING_PATHS = frozenset({
    "", "/", "/home", "/index", "/index.html", "/news",
    "/newsroom", "/press", "/press-releases",
    "/press_releases", "/media", "/stories",
})


def _url_parts(url):
    """(scheme, host, path, has_query) hand-parsed, or Nones.

    Same stdlib-minimal import pin as _url_host.
    """
    match = re.match(
        r"^([A-Za-z][A-Za-z0-9+.-]*)://([^/?#]+)([^?#]*)"
        r"(\?[^#]*)?(?:#.*)?$", url.strip())
    if not match:
        return None, None, None, False
    authority = match.group(2).rsplit("@", 1)[-1]
    host = authority.split(":", 1)[0].strip().lower()
    # A bare "?" carries no article identity (Data nit on
    # #414): only a query with content exempts a generic path.
    return (match.group(1).lower(), host or None,
            match.group(3) or "",
            bool(match.group(4)) and len(match.group(4)) > 1)


def _canonical_url_reason(record, shared_urls):
    """(reason, host) for a normalized record, or (None, host).

    Deterministic shape only, first match wins in audit
    severity order. ``shared_urls`` is the set of canonical
    URLs carried by 2+ distinct records in pool+below-pool.
    """
    if not isinstance(record, dict):
        return "missing_canonical_url", None
    url = record.get("canonical_url")
    if not isinstance(url, str) or not url.strip():
        return "missing_canonical_url", None
    scheme, host, path, has_query = _url_parts(url)
    if scheme not in ("http", "https") or not host:
        return "malformed_canonical_url", host
    if _host_matches_domain(host, "news.google.com"):
        return "aggregator_token_url", host
    provenance = record.get("provenance") or {}
    outlet_url = provenance.get("outlet_url")
    if isinstance(outlet_url, str) and outlet_url.strip() \
            and url.strip().rstrip("/") \
            == outlet_url.strip().rstrip("/"):
        return "outlet_homepage_url", host
    if path.rstrip("/").lower() in _GENERIC_LANDING_PATHS \
            and not has_query:
        return "generic_landing_url", host
    if url.strip() in shared_urls:
        return "shared_canonical_url", host
    return None, host


def derive_canonical_url_flags(
        records_by_id, ranked_pool_ids, below_pool_ids):
    """Log-only canonical-URL flags, pool rank order then
    below-pool sorted bucket order (record_id order,
    matching _check_id_bucket; same footing as the v5
    unfetchable flags) regardless of submitted order -- the
    validator pins flag order to the sorted bucket, so
    deriving in submitted order failed triage closed 4x in
    cycle 33 whenever flagged below-pool items were not
    already monotonic in record_id. Headline rejects and already-curated
    items are not flagged: no brief copies their URL, and
    flagging them would bury the pool signal. A record absent
    from ``records_by_id`` flags missing -- never silently
    unflagged."""
    url_owners = {}
    for record_id in list(ranked_pool_ids) + list(below_pool_ids):
        record = records_by_id.get(record_id)
        if isinstance(record, dict):
            url = record.get("canonical_url")
            if isinstance(url, str) and url.strip():
                url_owners.setdefault(url.strip(), set()).add(
                    record_id)
    shared_urls = {url for url, owners in url_owners.items()
                   if len(owners) > 1}
    flags = []
    buckets = (
        ("ranked_pool", ranked_pool_ids),
        ("not_selected_below_pool", sorted(below_pool_ids)),
    )
    for bucket, ids in buckets:
        for index, record_id in enumerate(ids):
            record = records_by_id.get(record_id)
            reason, host = _canonical_url_reason(
                record, shared_urls)
            if reason is None:
                continue
            source = (record.get("source")
                      if isinstance(record, dict) else None)
            flags.append({
                "record_id": record_id,
                "bucket": bucket,
                "pool_rank": (index + 1
                              if bucket == "ranked_pool"
                              else None),
                "reason": reason,
                "canonical_url_host": host,
                "source_family": (source if isinstance(
                    source, str) and source.strip() else None),
            })
    return flags


def _check_canonical_url_fields(report, *, pool, below):
    """Validate v6 flag fields against the buckets.

    The validator holds no records, so it cannot re-derive
    reasons; it pins version, exact keys, reason enum, bucket
    membership, pool rank = position, below-pool rank null,
    and pool-then-below order -- a flag that does not foot
    is corruption, never a silently dropped warning."""
    version = report["canonical_url_validation_version"]
    if version != CANONICAL_URL_VALIDATION_VERSION:
        raise _corrupt(
            "canonical_url_validation_version %r is not %r; "
            "an unversioned flag list cannot be audited"
            % (version, CANONICAL_URL_VALIDATION_VERSION))
    flags = report["canonical_url_flags"]
    if not isinstance(flags, list):
        raise _corrupt(
            "canonical_url_flags %r is not a list" % (flags,))
    pool_rank = {r: i + 1 for i, r in enumerate(pool)}
    below_index = {r: i for i, r in enumerate(below)}
    seen = set()
    order_keys = []
    for flag in flags:
        if not isinstance(flag, dict) \
                or set(flag) != _CANONICAL_URL_FLAG_KEYS:
            raise _corrupt(
                "canonical_url flag keys %r are not exactly %s"
                % (sorted(flag) if isinstance(flag, dict)
                   else flag, sorted(_CANONICAL_URL_FLAG_KEYS)))
        record_id = _check_record_id(
            flag["record_id"], label="canonical_url flag")
        if record_id in seen:
            raise _corrupt(
                "canonical_url_flags lists %s twice" % record_id)
        seen.add(record_id)
        if flag["reason"] not in CANONICAL_URL_FLAG_REASONS:
            raise _corrupt(
                "canonical_url flag reason %r is not on %s %r"
                % (flag["reason"],
                   CANONICAL_URL_VALIDATION_VERSION,
                   list(CANONICAL_URL_FLAG_REASONS)))
        for label in ("canonical_url_host", "source_family"):
            value = flag[label]
            if value is not None and (
                    not isinstance(value, str)
                    or not value.strip()):
                raise _corrupt(
                    "canonical_url flag %s %r is not a "
                    "non-empty string or null" % (label, value))
        if flag["bucket"] == "ranked_pool":
            if record_id not in pool_rank:
                raise _corrupt(
                    "canonical_url flag %s claims ranked_pool "
                    "but is not in the pool" % record_id)
            if flag["pool_rank"] != pool_rank[record_id]:
                raise _corrupt(
                    "canonical_url flag %s pool_rank %r does "
                    "not foot to pool position %d"
                    % (record_id, flag["pool_rank"],
                       pool_rank[record_id]))
            order_keys.append((0, pool_rank[record_id]))
        elif flag["bucket"] == "not_selected_below_pool":
            if record_id not in below_index:
                raise _corrupt(
                    "canonical_url flag %s claims "
                    "not_selected_below_pool but is not in "
                    "that bucket" % record_id)
            if flag["pool_rank"] is not None:
                raise _corrupt(
                    "canonical_url flag %s below-pool "
                    "pool_rank %r must be explicit null; it "
                    "was never ranked"
                    % (record_id, flag["pool_rank"]))
            order_keys.append((1, below_index[record_id]))
        else:
            raise _corrupt(
                "canonical_url flag bucket %r is not "
                "ranked_pool / not_selected_below_pool"
                % (flag["bucket"],))
    if order_keys != sorted(order_keys):
        raise _corrupt(
            "canonical_url_flags order %r is not pool rank "
            "order then below-pool bucket order" % (order_keys,))
    return version, [dict(f) for f in flags]


def _check_event_candidate_fields(report, *, pool, below):
    """Validate v7 event-candidate fields against the buckets.

    The validator holds no records, so it cannot re-derive
    matches; it pins the rule/comparison-set/stopword versions,
    exact keys, class/tag/corroboration enums, bucket
    membership + pool rank footing, matched-token provenance
    (a verdict Data cannot reconstruct from the log is not a
    calibration datum), per-class counts footing including
    zero-count classes, and deterministic order. A candidate
    that does not foot is corruption, never a silently dropped
    calibration row. ``verdict`` is null in stage 1; the enum
    is pinned now (class 3: same-event vs
    same-filer-different-event) so stage-2 verdicts land in a
    stable shape.
    """
    summary = report["event_candidate_summary"]
    if not isinstance(summary, dict) \
            or set(summary) != _EVENT_CANDIDATE_SUMMARY_KEYS:
        raise _corrupt(
            "event_candidate_summary keys %r are not exactly %s"
            % (sorted(summary) if isinstance(summary, dict)
               else summary,
               sorted(_EVENT_CANDIDATE_SUMMARY_KEYS)))
    for label, expected in (
            ("rule_version", EVENT_CANDIDATE_RULE_VERSION),
            ("comparison_set_version", COMPARISON_SET_VERSION),
            ("stopword_list_version", STOPWORD_LIST_VERSION),
            ("jaccard_threshold", JACCARD_THRESHOLD),
            ("window_hours", WINDOW_HOURS)):
        if summary[label] != expected:
            raise _corrupt(
                "event_candidate_summary.%s %r is not %r; an "
                "unversioned candidate list cannot be audited"
                % (label, summary[label], expected))
    for label in ("prior_accept_count", "pairs_compared",
                  "skipped_unparseable_published_pairs"):
        _check_count(summary[label],
                     "event_candidate_summary." + label)
    dates = summary["comparison_dates"]
    if not isinstance(dates, list):
        raise _corrupt(
            "event_candidate_summary.comparison_dates %r is "
            "not a list" % (dates,))
    for entry in dates:
        if not isinstance(entry, dict) or set(entry) != {
                "date", "status", "briefs_loaded_count",
                "run_gaps"}:
            raise _corrupt(
                "comparison_dates entry %r does not carry "
                "exactly date/status/briefs_loaded_count/"
                "run_gaps"
                % (entry,))
        _check_date(entry["date"], label="comparison date")
        if entry["status"] not in (
                "read", "absent", "malformed_gap",
                "unreadable_gap"):
            raise _corrupt(
                "comparison date %s status %r is not "
                "read/absent/malformed_gap/unreadable_gap"
                % (entry["date"], entry["status"]))
        _check_count(entry["briefs_loaded_count"],
                     "briefs_loaded_count")
        if not isinstance(entry["run_gaps"], list) or any(
                not isinstance(g, str) or not g
                for g in entry["run_gaps"]):
            raise _corrupt(
                "comparison date %s run_gaps %r is not a list "
                "of named gaps" % (entry["date"],
                                   entry["run_gaps"]))
    seen_dates = [entry["date"] for entry in dates]
    if len(set(seen_dates)) != len(seen_dates):
        raise _corrupt(
            "comparison_dates %r repeats a date"
            % (seen_dates,))
    if sum(entry["briefs_loaded_count"] for entry in dates) \
            != summary["prior_accept_count"]:
        raise _corrupt(
            "comparison_dates briefs_loaded_count does not "
            "foot to prior_accept_count %r"
            % (summary["prior_accept_count"],))
    candidates = report["event_candidates"]
    if not isinstance(candidates, list):
        raise _corrupt(
            "event_candidates %r is not a list" % (candidates,))
    pool_rank = {r: i + 1 for i, r in enumerate(pool)}
    below_index = {r: i for i, r in enumerate(below)}
    counts = {cls: 0 for cls in SIGNAL_CLASSES}
    order_keys = []
    candidate_keys = set()
    for cand in candidates:
        if not isinstance(cand, dict) \
                or set(cand) != _EVENT_CANDIDATE_KEYS:
            raise _corrupt(
                "event candidate keys %r are not exactly %s"
                % (sorted(cand) if isinstance(cand, dict)
                   else cand, sorted(_EVENT_CANDIDATE_KEYS)))
        signal_class = cand["signal_class"]
        if signal_class not in SIGNAL_CLASSES:
            raise _corrupt(
                "event candidate signal_class %r is not one "
                "of %r" % (signal_class, list(SIGNAL_CLASSES)))
        counts[signal_class] += 1
        record_id = _check_record_id(
            cand["record_id"], label="event candidate")
        _check_record_id(cand["prior_record_id"],
                         label="event candidate prior")
        if cand["prior_record_id"] == record_id:
            raise _corrupt(
                "event candidate %s names itself as its prior "
                "accept; exact repeats are upstream dedupe"
                % record_id)
        if not isinstance(cand["prior_run_id"], str) \
                or not cand["prior_run_id"]:
            raise _corrupt(
                "event candidate prior_run_id %r is not a "
                "non-empty string" % (cand["prior_run_id"],))
        _check_date(cand["prior_date"], label="prior_date")
        if cand["prior_date"] not in seen_dates:
            raise _corrupt(
                "event candidate prior_date %r is not one of "
                "the comparison_dates %r"
                % (cand["prior_date"], seen_dates))
        candidate_key = (record_id, cand["prior_record_id"],
                         signal_class)
        if candidate_key in candidate_keys:
            raise _corrupt(
                "duplicate event candidate %r"
                % (candidate_key,))
        candidate_keys.add(candidate_key)
        jaccard = cand["headline_jaccard"]
        if isinstance(jaccard, bool) \
                or not isinstance(jaccard, (int, float)) \
                or not 0 <= jaccard <= 1:
            raise _corrupt(
                "event candidate headline_jaccard %r is not "
                "a score in [0, 1]" % (jaccard,))
        matched = cand["matched_tokens"]
        if not isinstance(matched, list) or not matched:
            raise _corrupt(
                "event candidate %s/%s matched_tokens %r is "
                "empty; the log must reconstruct the match"
                % (record_id, signal_class, matched))
        for token in matched:
            if not isinstance(token, dict) \
                    or set(token) != _MATCHED_TOKEN_KEYS \
                    or not isinstance(token["token"], str) \
                    or not token["token"] \
                    or token["current_field"] not in MATCH_FIELDS \
                    or token["prior_field"] not in MATCH_FIELDS:
                raise _corrupt(
                    "event candidate matched token %r does not "
                    "carry token + current/prior fields from %r"
                    % (token, list(MATCH_FIELDS)))
        if not isinstance(cand["tags"], list) or any(
                t not in CANDIDATE_TAGS for t in cand["tags"]) \
                or len(set(cand["tags"])) != len(cand["tags"]):
            raise _corrupt(
                "event candidate tags %r are not from %r"
                % (cand["tags"], list(CANDIDATE_TAGS)))
        if not isinstance(cand["corroboration"], list) or any(
                c not in CORROBORATION_SIGNALS
                for c in cand["corroboration"]):
            raise _corrupt(
                "event candidate corroboration %r is not from "
                "%r" % (cand["corroboration"],
                        list(CORROBORATION_SIGNALS)))
        if signal_class == "headline_jaccard" \
                and not cand["corroboration"]:
            raise _corrupt(
                "headline_jaccard candidate %s carries no "
                "corroboration; slug numerics never corroborate"
                % record_id)
        verdict = cand["verdict"]
        if verdict is not None and verdict not in \
                VERDICTS_BY_CLASS[signal_class]:
            raise _corrupt(
                "event candidate verdict %r is not null or "
                "one of %r for class %s"
                % (verdict, list(VERDICTS_BY_CLASS[signal_class]),
                   signal_class))
        if cand["bucket"] == "ranked_pool":
            if record_id not in pool_rank:
                raise _corrupt(
                    "event candidate %s claims ranked_pool but "
                    "is not in the pool" % record_id)
            if cand["pool_rank"] != pool_rank[record_id]:
                raise _corrupt(
                    "event candidate %s pool_rank %r does not "
                    "foot to pool position %d"
                    % (record_id, cand["pool_rank"],
                       pool_rank[record_id]))
            subject_key = (0, pool_rank[record_id])
        elif cand["bucket"] == "not_selected_below_pool":
            if record_id not in below_index:
                raise _corrupt(
                    "event candidate %s claims "
                    "not_selected_below_pool but is not in "
                    "that bucket" % record_id)
            if cand["pool_rank"] is not None:
                raise _corrupt(
                    "event candidate %s below-pool pool_rank "
                    "%r must be explicit null"
                    % (record_id, cand["pool_rank"]))
            subject_key = (1, below_index[record_id])
        else:
            raise _corrupt(
                "event candidate bucket %r is not ranked_pool "
                "/ not_selected_below_pool" % (cand["bucket"],))
        order_keys.append((
            subject_key, cand["prior_record_id"],
            SIGNAL_CLASSES.index(signal_class)))
    if order_keys != sorted(order_keys):
        raise _corrupt(
            "event_candidates order is not pool rank / "
            "below-pool bucket order, then prior_record_id, "
            "then signal class")
    if summary["counts_by_class"] != counts:
        raise _corrupt(
            "event_candidate_summary.counts_by_class %r does "
            "not foot to the candidates %r (zero-count classes "
            "included)" % (summary["counts_by_class"], counts))
    return candidates, summary

_MOVE_INPUT_KEYS = frozenset({
    "schema", "run_id", "date", "manifest_key",
    "triage_report_key", "entries", "counts",
})
_MOVE_ENTRY_KEYS = frozenset({
    "record_id", "pool_rank", "ticker", "status",
    "missing_reason", "publication_timestamp",
    "reference_price", "reference_price_as_of",
    "decision_price", "decision_price_as_of",
    "price_source", "source_label", "computed_move_pct",
})
_MOVE_SUBMITTED_RECORDED_KEYS = frozenset({
    "record_id", "ticker", "status", "publication_timestamp",
    "reference_price", "reference_price_as_of",
    "decision_price", "decision_price_as_of", "price_source",
})
_MOVE_SUBMITTED_MISSING_KEYS = frozenset({
    "record_id", "ticker", "status", "publication_timestamp",
    "missing_reason",
})
_MOVE_TIMESTAMP_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
_TICKER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.\-]{0,11}$")


def _check_move_timestamp(value, label):
    if not isinstance(value, str) \
            or not _MOVE_TIMESTAMP_RE.match(value):
        raise _corrupt(
            "move input %s %r is not YYYY-MM-DDTHH:MM:SSZ"
            % (label, value))
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        raise _corrupt(
            "move input %s %r is not a real timestamp"
            % (label, value))


def _check_move_price(value, label):
    if isinstance(value, bool) \
            or not isinstance(value, (int, float)) \
            or value != value or value in (float("inf"),
                                           float("-inf")) \
            or value <= 0:
        raise _corrupt(
            "move input %s %r is not a positive finite price"
            % (label, value))
    return value


def _check_move_text(value, label, *, max_len=200):
    if not isinstance(value, str) or not value.strip() \
            or len(value) > max_len or "\n" in value \
            or "\r" in value:
        raise _corrupt(
            "move input %s %r is not one-line text (<=%d chars)"
            % (label, value, max_len))
    return value


def _computed_move_pct(reference_price, decision_price):
    return round(
        (decision_price - reference_price)
        / reference_price * 100, 4)


def _validate_move_entry(entry, *, now=None):
    """One stored entry, strict. The computed move is
    re-derived from the two stored prices: a move that does
    not foot to its inputs is corruption, never a number QA
    has to trust. Missing entries carry no price at all --
    a missing that smuggles one in is imputation by shape."""
    if not isinstance(entry, dict) \
            or set(entry) != _MOVE_ENTRY_KEYS:
        raise _corrupt(
            "move entry keys %r are not exactly %s"
            % (sorted(entry) if isinstance(entry, dict)
               else entry, sorted(_MOVE_ENTRY_KEYS)))
    _check_record_id(entry["record_id"], label="move entry")
    rank = entry["pool_rank"]
    if isinstance(rank, bool) or not isinstance(rank, int) \
            or rank < 1:
        raise _corrupt(
            "move entry pool_rank %r is not a positive int"
            % (rank,))
    ticker = entry["ticker"]
    if not isinstance(ticker, str) \
            or not _TICKER_RE.match(ticker):
        raise _corrupt(
            "move entry ticker %r is not a ticker symbol"
            % (ticker,))
    if entry["source_label"] != MOVE_SOURCE_LABEL:
        raise _corrupt(
            "move entry source_label %r is not %r; decision-time"
            " prices are outside research and must say so"
            % (entry["source_label"], MOVE_SOURCE_LABEL))
    published = _check_move_timestamp(
        entry["publication_timestamp"], "publication_timestamp")
    # Future bound (Data/QA #415 review): at build/close time
    # no submitted timestamp may lie after close now -- a
    # future decision/publication as-of is a claim about a
    # price not yet observable. Strict, no skew allowance:
    # decision time precedes the close dispatch by
    # construction. Stored-object parsing passes no now, so
    # historical objects stay readable.
    if now is not None and published > now:
        raise _corrupt(
            "move entry %s publication_timestamp %r is after "
            "close now; future timestamps are refused"
            % (entry["record_id"],
               entry["publication_timestamp"]))
    status = entry["status"]
    if status == "recorded":
        if entry["missing_reason"] is not None:
            raise _corrupt(
                "recorded move entry %s carries missing_reason"
                " %r" % (entry["record_id"],
                         entry["missing_reason"]))
        reference = _check_move_price(
            entry["reference_price"], "reference_price")
        decision = _check_move_price(
            entry["decision_price"], "decision_price")
        reference_at = _check_move_timestamp(
            entry["reference_price_as_of"],
            "reference_price_as_of")
        decision_at = _check_move_timestamp(
            entry["decision_price_as_of"],
            "decision_price_as_of")
        _check_move_text(entry["price_source"], "price_source")
        if reference_at < published:
            raise _corrupt(
                "move entry %s reference_price_as_of %r is"
                " before publication_timestamp %r; the"
                " reference price cannot predate the article"
                % (entry["record_id"],
                   entry["reference_price_as_of"],
                   entry["publication_timestamp"]))
        if decision_at < reference_at:
            raise _corrupt(
                "move entry %s decision_price_as_of %r is"
                " before reference_price_as_of %r"
                % (entry["record_id"],
                   entry["decision_price_as_of"],
                   entry["reference_price_as_of"]))
        if now is not None and decision_at > now:
            # decision >= reference >= publication, so bounding
            # decision + publication bounds all three.
            raise _corrupt(
                "move entry %s decision_price_as_of %r is "
                "after close now; future timestamps are "
                "refused" % (entry["record_id"],
                             entry["decision_price_as_of"]))
        expected = _computed_move_pct(reference, decision)
        if entry["computed_move_pct"] != expected:
            raise _corrupt(
                "move entry %s computed_move_pct %r does not"
                " foot to its stored prices (%r); the move is"
                " arithmetic on stored inputs, not a claim"
                % (entry["record_id"],
                   entry["computed_move_pct"], expected))
    elif status == "missing":
        _check_move_text(entry["missing_reason"],
                         "missing_reason")
        for label in ("reference_price",
                      "reference_price_as_of", "decision_price",
                      "decision_price_as_of", "price_source",
                      "computed_move_pct"):
            if entry[label] is not None:
                raise _corrupt(
                    "missing move entry %s carries %s %r;"
                    " missing is recorded missing, never"
                    " imputed" % (entry["record_id"], label,
                                  entry[label]))
    else:
        raise _corrupt(
            "move entry status %r is not one of %s"
            % (status, list(MOVE_INPUT_STATUSES)))
    return dict(entry)


def _validate_move_inputs(obj, *, expected_date=None,
                          expected_run_id=None, now=None):
    if not isinstance(obj, dict) or set(obj) != _MOVE_INPUT_KEYS:
        raise _corrupt(
            "move inputs keys %r are not exactly %s"
            % (sorted(obj) if isinstance(obj, dict) else obj,
               sorted(_MOVE_INPUT_KEYS)))
    if obj["schema"] != MOVE_INPUTS_SCHEMA:
        raise _corrupt(
            "move inputs schema %r is not %r"
            % (obj["schema"], MOVE_INPUTS_SCHEMA))
    run_id = _check_run_id(obj["run_id"])
    date_str = _check_date(obj["date"])
    if expected_run_id is not None and run_id != expected_run_id:
        raise _corrupt(
            "move inputs run_id %r does not match expected %r"
            % (run_id, expected_run_id))
    if expected_date is not None and date_str != expected_date:
        raise _corrupt(
            "move inputs date %r does not match expected %r"
            % (date_str, expected_date))
    _check_manifest_key(obj["manifest_key"], run_id=run_id,
                        date_str=date_str)
    report_key = obj["triage_report_key"]
    if not isinstance(report_key, str):
        raise _corrupt(
            "move inputs triage_report_key %r is not a string"
            % (report_key,))
    key_run, _version = parse_triage_report_key(
        report_key, date_str=date_str)
    if key_run != run_id:
        raise _corrupt(
            "move inputs triage_report_key %r names run %r,"
            " not %r" % (report_key, key_run, run_id))
    if not isinstance(obj["entries"], list) or not obj["entries"]:
        raise _corrupt(
            "move inputs entries %r is not a non-empty list; an"
            " empty submission is not a record"
            % (obj["entries"],))
    entries = [_validate_move_entry(e, now=now)
               for e in obj["entries"]]
    ids = [e["record_id"] for e in entries]
    if len(set(ids)) != len(ids):
        raise _corrupt(
            "move inputs list a record_id twice: %r" % (ids,))
    ranks = [e["pool_rank"] for e in entries]
    if ranks != sorted(ranks) or len(set(ranks)) != len(ranks):
        raise _corrupt(
            "move inputs pool_ranks %r are not unique pool-rank"
            " order" % (ranks,))
    counts = obj["counts"]
    expected_counts = {
        "entries": len(entries),
        "recorded": sum(1 for e in entries
                        if e["status"] == "recorded"),
        "missing": sum(1 for e in entries
                       if e["status"] == "missing"),
    }
    if counts != expected_counts:
        raise _corrupt(
            "move inputs counts %r do not foot to the entries"
            " (%r)" % (counts, expected_counts))
    return {
        "schema": MOVE_INPUTS_SCHEMA,
        "run_id": run_id,
        "date": date_str,
        "manifest_key": obj["manifest_key"],
        "triage_report_key": report_key,
        "entries": entries,
        "counts": expected_counts,
    }


def build_move_inputs(*, run_id, date_str, manifest_key,
                      triage_report_key, ranked_pool_ids,
                      entries, now=None):
    """The persisted move-inputs object, move-since-
    publication/v1, from Data's submitted entries.

    Submitted entries carry exactly the operator fields for
    their status (recorded: ticker + publication timestamp +
    reference/decision price, each with its as-of, + price
    source; missing: ticker + publication timestamp +
    missing_reason) -- a supplied computed_move_pct is refused,
    the move is derived here. Entries must be ranked-pool
    items, once each; they persist in pool-rank order with
    pool_rank stamped. A partial submission is allowed (only
    the items Data priced or named missing); absence of an
    entry means not submitted, never missing. When ``now``
    (the close dispatch time) is given, every submitted
    timestamp must be at or before it -- no future as-of.
    """
    if now is not None:
        # Accept the close dispatch's aware UTC now; compare
        # naive-UTC like the submitted timestamps.
        if not isinstance(now, datetime) or now.tzinfo is None:
            raise _corrupt(
                "move inputs now %r is not an aware datetime"
                % (now,))
        now = now.astimezone(timezone.utc).replace(tzinfo=None)
    pool = _check_ranked_pool(ranked_pool_ids)
    pool_rank = {r: i + 1 for i, r in enumerate(pool)}
    if isinstance(entries, (str, bytes, dict)) \
            or entries is None:
        raise _corrupt(
            "move inputs entries must be a list of submitted"
            " entries, not %r" % (entries,))
    stored = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise _corrupt(
                "submitted move entry %r is not an object"
                % (entry,))
        status = entry.get("status")
        want = (_MOVE_SUBMITTED_RECORDED_KEYS
                if status == "recorded"
                else _MOVE_SUBMITTED_MISSING_KEYS
                if status == "missing" else None)
        if want is None or set(entry) != want:
            raise _corrupt(
                "submitted move entry keys %r are not exactly"
                " the %s operator fields %s; the computed move"
                " is derived, never supplied"
                % (sorted(entry), status, sorted(want or ())))
        record_id = _check_record_id(
            entry["record_id"], label="move entry")
        if record_id not in pool_rank:
            raise _corrupt(
                "move entry %s is not in the ranked pool; only"
                " pool decisions carry a move input"
                % record_id)
        recorded_entry = status == "recorded"
        stored.append({
            "record_id": record_id,
            "pool_rank": pool_rank[record_id],
            "ticker": entry["ticker"],
            "status": status,
            "missing_reason": (None if recorded_entry
                               else entry["missing_reason"]),
            "publication_timestamp":
                entry["publication_timestamp"],
            "reference_price": (entry["reference_price"]
                                if recorded_entry else None),
            "reference_price_as_of": (
                entry["reference_price_as_of"]
                if recorded_entry else None),
            "decision_price": (entry["decision_price"]
                               if recorded_entry else None),
            "decision_price_as_of": (
                entry["decision_price_as_of"]
                if recorded_entry else None),
            "price_source": (entry["price_source"]
                             if recorded_entry else None),
            "source_label": MOVE_SOURCE_LABEL,
            "computed_move_pct": (
                _computed_move_pct(
                    _check_move_price(entry["reference_price"],
                                      "reference_price"),
                    _check_move_price(entry["decision_price"],
                                      "decision_price"))
                if recorded_entry else None),
        })
    stored.sort(key=lambda e: e["pool_rank"])
    return _validate_move_inputs({
        "schema": MOVE_INPUTS_SCHEMA,
        "run_id": run_id,
        "date": date_str,
        "manifest_key": manifest_key,
        "triage_report_key": triage_report_key,
        "entries": stored,
        "counts": {
            "entries": len(stored),
            "recorded": sum(1 for e in stored
                            if e["status"] == "recorded"),
            "missing": sum(1 for e in stored
                           if e["status"] == "missing"),
        },
    }, now=now)


def serialize_move_inputs(obj):
    """Canonical bytes for the move-inputs Put (sorted keys,
    compact; entries stay in pool-rank order)."""
    validated = _validate_move_inputs(obj)
    return (json.dumps(validated, sort_keys=True,
                       separators=(",", ":")) + "\n") \
        .encode("utf-8")


def parse_move_inputs(payload, *, expected_date=None,
                      expected_run_id=None):
    """Parse + strictly validate a stored move-inputs object.
    Any corruption raises ``decision_index_corrupt`` named."""
    if isinstance(payload, (bytes, bytearray)):
        try:
            payload = payload.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise _corrupt(
                "move inputs are not UTF-8: %s" % exc)
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError as exc:
            raise _corrupt(
                "move inputs are not JSON: %s" % exc)
    return _validate_move_inputs(
        payload, expected_date=expected_date,
        expected_run_id=expected_run_id)


def _audit_status(pool_size, sample_size):
    """Named audit-pool state, never silently short."""
    if sample_size == 0:
        return "no_sample_requested"
    if pool_size == 0:
        return "empty_pool"
    if pool_size < sample_size:
        return "short_pool_all_taken"
    return "sampled"


def _audit_sample_ids(pool_ids, sample_size, *, run_id):
    """Deterministic sample in sampled (hash) order."""
    ranked = sorted(
        pool_ids,
        key=lambda record_id: hashlib.sha256(
            ("%s:%s" % (run_id, record_id)).encode("utf-8")
        ).hexdigest())
    return ranked[:sample_size]


def _legacy_audit_selection(reject_count, below_count):
    return {
        "rule": AUDIT_SELECTION_RULE,
        "version": "not_recorded_legacy_schema",
        "seed": None,
        "sample_size_per_stratum": None,
        "headline_reject_pool_size": reject_count,
        "below_pool_size": below_count,
        "headline_reject_status":
            "not_recorded_legacy_schema",
        "below_pool_status": "not_recorded_legacy_schema",
    }


def _check_audit_fields(report, *, run_id, reject_ids,
                        below_ids):
    """Validate v3 audit fields against the buckets: exact
    sampled IDs in sampled order, reproducible from the
    stored rule/version/seed alone; any disagreement is
    corruption, never a smaller sample."""
    sample = _check_ranked_pool(
        report["audit_sample_ids"], label="audit_sample_ids")
    below_sample = _check_ranked_pool(
        report["audit_sample_below_pool_ids"],
        label="audit_sample_below_pool_ids")
    selection = report["audit_selection"]
    if not isinstance(selection, dict) \
            or set(selection) != _AUDIT_SELECTION_KEYS:
        raise _corrupt(
            "audit_selection keys %r are not exactly %s"
            % (sorted(selection)
               if isinstance(selection, dict) else selection,
               sorted(_AUDIT_SELECTION_KEYS)))
    if selection["rule"] != AUDIT_SELECTION_RULE \
            or selection["version"] != AUDIT_SELECTION_VERSION:
        raise _corrupt(
            "audit_selection rule/version %r/%r is not %r/%r; "
            "an unreproducible sample must fail loud"
            % (selection["rule"], selection["version"],
               AUDIT_SELECTION_RULE, AUDIT_SELECTION_VERSION))
    if selection["seed"] != run_id:
        raise _corrupt(
            "audit_selection seed %r is not run_id %r"
            % (selection["seed"], run_id))
    size = selection["sample_size_per_stratum"]
    if not isinstance(size, int) or isinstance(size, bool) \
            or size < 0:
        raise _corrupt(
            "audit_selection sample_size_per_stratum %r is "
            "not a non-negative int" % (size,))
    expected = {
        "headline_reject_pool_size": len(reject_ids),
        "below_pool_size": len(below_ids),
        "headline_reject_status":
            _audit_status(len(reject_ids), size),
        "below_pool_status": _audit_status(len(below_ids), size),
    }
    for label, want in expected.items():
        if selection[label] != want:
            raise _corrupt(
                "audit_selection %s %r does not foot to the "
                "buckets (%r)" % (label, selection[label], want))
    if sample != _audit_sample_ids(reject_ids, size,
                                   run_id=run_id):
        raise _corrupt(
            "audit_sample_ids %r does not reproduce from "
            "reject_ids under %s seed %r"
            % (sample, AUDIT_SELECTION_VERSION, run_id))
    if below_sample != _audit_sample_ids(below_ids, size,
                                         run_id=run_id):
        raise _corrupt(
            "audit_sample_below_pool_ids %r does not "
            "reproduce from not_selected_below_pool_ids "
            "under %s seed %r"
            % (below_sample, AUDIT_SELECTION_VERSION, run_id))
    return sample, below_sample, dict(selection)


def _check_edgar_selection(selection, *, stale_drop_ids):
    """Validate the v8 EDGAR selection against its bucket.

    The selection is code-derived (edgar_triage.plan_edgar_
    cycle); a stored selection whose selected/overflow/stale
    lists do not foot to its per-item dispositions, whose
    exhibit counts do not foot, or whose stale list disagrees
    with the report bucket is corruption -- QA cap adherence
    reads this artifact, so it must never be a claim.
    """
    if not isinstance(selection, dict) \
            or set(selection) != _EDGAR_SELECTION_KEYS:
        raise _corrupt(
            "edgar_selection keys %r are not exactly %s"
            % (sorted(selection)
               if isinstance(selection, dict) else selection,
               sorted(_EDGAR_SELECTION_KEYS)))
    if selection["rule_version"] != "edgar-always-pass/v1":
        raise _corrupt(
            "edgar_selection rule_version %r is not %r"
            % (selection["rule_version"],
               "edgar-always-pass/v1"))
    cap = _check_count(selection["cap"], "edgar_selection.cap")
    if cap == 0:
        raise _corrupt("edgar_selection cap 0 selects nothing")
    _check_count(selection["stale_trading_days"],
                 "edgar_selection.stale_trading_days")
    if not isinstance(selection["carry_known"], bool):
        raise _corrupt(
            "edgar_selection carry_known %r is not a bool"
            % (selection["carry_known"],))
    items = selection["items"]
    if not isinstance(items, list):
        raise _corrupt("edgar_selection items is not a list")
    checked = []
    seen = set()
    for item in items:
        if not isinstance(item, dict) \
                or set(item) != _EDGAR_ITEM_KEYS:
            raise _corrupt(
                "edgar_selection item keys %r are not exactly "
                "%s" % (sorted(item) if isinstance(item, dict)
                        else item, sorted(_EDGAR_ITEM_KEYS)))
        record_id = _check_record_id(
            item["record_id"], label="edgar_selection item")
        if record_id in seen:
            raise _corrupt(
                "edgar_selection lists %s twice" % record_id)
        seen.add(record_id)
        if item["exhibit"] not in _EDGAR_EXHIBITS:
            raise _corrupt(
                "edgar_selection item %s exhibit %r is not "
                "one of %s" % (record_id, item["exhibit"],
                               list(_EDGAR_EXHIBITS)))
        if not isinstance(item["carry"], bool):
            raise _corrupt(
                "edgar_selection item %s carry %r is not a "
                "bool" % (record_id, item["carry"]))
        if item["published_date"] is not None:
            _check_date(item["published_date"],
                        "edgar_selection published_date")
        if item["age_trading_days"] is not None:
            _check_count(item["age_trading_days"],
                         "edgar_selection age_trading_days")
        if item["disposition"] not in _EDGAR_DISPOSITIONS:
            raise _corrupt(
                "edgar_selection item %s disposition %r is "
                "not one of %s"
                % (record_id, item["disposition"],
                   list(_EDGAR_DISPOSITIONS)))
        checked.append(dict(item))
    if checked != sorted(checked,
                          key=lambda i: i["record_id"]):
        raise _corrupt(
            "edgar_selection items are not record_id order; "
            "repair bytes must reproduce")
    selected = _check_ranked_pool(
        selection["selected_ids"],
        label="edgar_selection.selected_ids")
    overflow = _check_ranked_pool(
        selection["overflow_carry_ids"],
        label="edgar_selection.overflow_carry_ids")
    stale = _check_id_bucket(
        selection["stale_drop_ids"],
        "edgar_selection.stale_drop_ids")
    for label, ids, disposition in (
            ("selected_ids", selected, "selected"),
            ("overflow_carry_ids", overflow,
             "overflow_carry"),
            ("stale_drop_ids", stale, "stale_drop")):
        want = sorted(i["record_id"] for i in checked
                      if i["disposition"] == disposition)
        if sorted(ids) != want:
            raise _corrupt(
                "edgar_selection %s %r does not foot to its "
                "items' %s dispositions %r"
                % (label, ids, disposition, want))
    if len(selected) > cap:
        raise _corrupt(
            "edgar_selection selected %d over cap %d"
            % (len(selected), cap))
    if stale != sorted(stale_drop_ids):
        raise _corrupt(
            "edgar_selection stale_drop_ids %r disagrees "
            "with the report stale_drop bucket %r"
            % (stale, sorted(stale_drop_ids)))
    if _check_count(selection["new_edgar"],
                    "edgar_selection.new_edgar") \
            != len(checked):
        raise _corrupt(
            "edgar_selection new_edgar %r does not foot to "
            "%d items" % (selection["new_edgar"],
                          len(checked)))
    counts = selection["exhibit_counts"]
    if not isinstance(counts, dict) \
            or set(counts) != set(_EDGAR_EXHIBITS):
        raise _corrupt(
            "edgar_selection exhibit_counts keys %r are not "
            "exactly %s"
            % (sorted(counts) if isinstance(counts, dict)
               else counts, list(_EDGAR_EXHIBITS)))
    for exhibit in _EDGAR_EXHIBITS:
        want = sum(1 for i in checked
                   if i["exhibit"] == exhibit)
        if _check_count(counts[exhibit],
                        "exhibit_counts[%s]" % exhibit) != want:
            raise _corrupt(
                "edgar_selection exhibit_counts[%s] %r does "
                "not foot to items (%d)"
                % (exhibit, counts[exhibit], want))
    return {
        "rule_version": selection["rule_version"],
        "cap": cap,
        "stale_trading_days":
            selection["stale_trading_days"],
        "carry_known": selection["carry_known"],
        "new_edgar": len(checked),
        "exhibit_counts": {e: counts[e]
                           for e in _EDGAR_EXHIBITS},
        "selected_ids": selected,
        "overflow_carry_ids": overflow,
        "stale_drop_ids": stale,
        "items": checked,
    }


def _check_edgar_outcomes(outcomes, *, selected_ids,
                          failure_decided_ids, pool_ids):
    """Validate persisted v9 EDGAR outcomes against buckets.

    Pending shape (pre-scrape Put): no outcomes yet, but the
    prior-cycle transport-failure IDs are already persisted
    so the retry bound cannot reset on a forgotten input.
    Final shape (post-scrape re-Put): one outcome per
    selected item in selection order, counts/carry/failure
    lists footing, outcome/classification/prior-flag pairing
    consistent with edgar_triage's classification (the sets
    themselves live there; this core stays stdlib-only and
    checks the pairing, close recomputes the derivation
    from scrape results). failure_decided_ids (the report
    bucket) must equal the outcomes' failure list and sit
    inside the ranked pool -- pool-subset, never a disjoint
    bucket.
    """
    if not isinstance(outcomes, dict) \
            or set(outcomes) != _EDGAR_OUTCOMES_KEYS:
        raise _corrupt(
            "edgar_outcomes keys %r are not exactly %s"
            % (sorted(outcomes)
               if isinstance(outcomes, dict) else outcomes,
               sorted(_EDGAR_OUTCOMES_KEYS)))
    if outcomes["rule_version"] != "edgar-always-pass/v1":
        raise _corrupt(
            "edgar_outcomes rule_version %r is not %r"
            % (outcomes["rule_version"],
               "edgar-always-pass/v1"))
    status = outcomes["status"]
    if status not in ("pending_scrape", "final"):
        raise _corrupt(
            "edgar_outcomes status %r is not pending_scrape "
            "or final" % (status,))
    if _check_count(outcomes["selected"],
                    "edgar_outcomes.selected") \
            != len(selected_ids):
        raise _corrupt(
            "edgar_outcomes selected %r does not foot to "
            "the selection's %d selected_ids"
            % (outcomes["selected"], len(selected_ids)))
    prior = _check_id_bucket(
        outcomes["prior_transport_failure_ids"],
        "edgar_outcomes.prior_transport_failure_ids")
    carry = _check_ranked_pool(
        outcomes["carry_ids"], label="edgar_outcomes.carry_ids")
    failure = _check_ranked_pool(
        outcomes["failure_decided_ids"],
        label="edgar_outcomes.failure_decided_ids")
    if sorted(failure) != sorted(failure_decided_ids):
        raise _corrupt(
            "edgar_outcomes failure_decided_ids %r disagrees "
            "with the report failure_decided bucket %r"
            % (failure, sorted(failure_decided_ids)))
    outside_pool = sorted(set(failure_decided_ids)
                          - set(pool_ids))
    if outside_pool:
        raise _corrupt(
            "failure_decided_ids %s are outside the ranked "
            "pool; failure-decided items were selected and "
            "pooled, so the bucket is a pool subset"
            % outside_pool)
    unknown = outcomes["unknown_failure_reasons"]
    if not isinstance(unknown, dict):
        raise _corrupt(
            "edgar_outcomes unknown_failure_reasons %r is "
            "not an object" % (unknown,))
    for name, count in unknown.items():
        if not isinstance(name, str) or not name \
                or len(name) > 100 or "\n" in name:
            raise _corrupt(
                "unknown_failure_reasons name %r is not a "
                "bounded reason name" % (name,))
        if _check_count(count, "unknown_failure_reasons") == 0:
            raise _corrupt(
                "unknown_failure_reasons[%r] is 0; zero "
                "counts are omitted, never recorded" % (name,))
    counts = outcomes["counts_by_outcome"]
    if not isinstance(counts, dict) or any(
            name not in _EDGAR_OUTCOME_NAMES
            for name in counts):
        raise _corrupt(
            "edgar_outcomes counts_by_outcome %r names an "
            "outcome outside %s"
            % (counts, list(_EDGAR_OUTCOME_NAMES)))
    for name, count in counts.items():
        if _check_count(count, "counts_by_outcome") == 0:
            raise _corrupt(
                "counts_by_outcome[%r] is 0; zero counts "
                "are omitted, never recorded" % (name,))
    rows = outcomes["outcomes"]
    if not isinstance(rows, list):
        raise _corrupt("edgar_outcomes outcomes is not a list")
    if status == "pending_scrape":
        if not selected_ids:
            raise _corrupt(
                "edgar_outcomes pending_scrape with an empty "
                "selection; nothing to scrape is final")
        if rows or counts or carry or failure or unknown \
                or outcomes["slots_consumed"] != 0:
            raise _corrupt(
                "edgar_outcomes pending_scrape carries "
                "outcomes/counts before the scrape ran")
        return {
            "rule_version": outcomes["rule_version"],
            "status": status,
            "selected": len(selected_ids),
            "slots_consumed": 0,
            "counts_by_outcome": {},
            "carry_ids": [],
            "failure_decided_ids": [],
            "prior_transport_failure_ids": prior,
            "unknown_failure_reasons": {},
            "outcomes": [],
        }
    if _check_count(outcomes["slots_consumed"],
                    "edgar_outcomes.slots_consumed") \
            != len(selected_ids):
        raise _corrupt(
            "edgar_outcomes slots_consumed %r does not foot "
            "to %d selected (every selected item consumes "
            "its slot)" % (outcomes["slots_consumed"],
                           len(selected_ids)))
    checked = []
    for row in rows:
        if not isinstance(row, dict) \
                or set(row) != _EDGAR_OUTCOME_KEYS:
            raise _corrupt(
                "edgar_outcomes outcome keys %r are not "
                "exactly %s"
                % (sorted(row) if isinstance(row, dict)
                   else row, sorted(_EDGAR_OUTCOME_KEYS)))
        record_id = _check_record_id(
            row["record_id"], label="edgar_outcomes outcome")
        if row["outcome"] not in _EDGAR_OUTCOME_NAMES:
            raise _corrupt(
                "edgar_outcomes outcome %r is not one of %s"
                % (row["outcome"],
                   list(_EDGAR_OUTCOME_NAMES)))
        if row["classification"] is not None and \
                row["classification"] \
                not in _EDGAR_CLASSIFICATIONS:
            raise _corrupt(
                "edgar_outcomes classification %r is not "
                "one of %s or null"
                % (row["classification"],
                   list(_EDGAR_CLASSIFICATIONS)))
        for field in ("scrape_status", "scrape_reason"):
            value = row[field]
            if value is not None and (
                    not isinstance(value, str) or not value
                    or len(value) > 100 or "\n" in value):
                raise _corrupt(
                    "edgar_outcomes %s %r is not a bounded "
                    "name or null" % (field, value))
        if row["slot_consumed"] is not True:
            raise _corrupt(
                "edgar_outcomes outcome for %s does not "
                "consume its slot" % record_id)
        if not isinstance(row["prior_transport_failure"],
                          bool):
            raise _corrupt(
                "edgar_outcomes prior_transport_failure %r "
                "is not a bool"
                % (row["prior_transport_failure"],))
        if row["prior_transport_failure"] != \
                (record_id in set(prior)):
            raise _corrupt(
                "edgar_outcomes outcome for %s prior flag "
                "disagrees with prior_transport_failure_ids"
                % record_id)
        name, klass = row["outcome"], row["classification"]
        if name == "body_stored":
            ok = klass is None and row["scrape_status"] in (
                "scraped", "body_materialized",
                "body_materialized_existing")
        elif name == "transport_failure_carry":
            ok = klass in ("transient",
                           "unknown_default_transient") \
                and row["scrape_status"] == "failed" \
                and not row["prior_transport_failure"]
        elif name == "transport_failure_decided":
            ok = klass in ("transient",
                           "unknown_default_transient") \
                and row["scrape_status"] == "failed" \
                and row["prior_transport_failure"]
        elif name == "permanent_failure_decided":
            ok = klass == "permanent" \
                and row["scrape_status"] == "failed"
        else:  # not_attempted_carry
            ok = (klass is None and row["scrape_status"]
                  not in ("scraped", "body_materialized",
                          "body_materialized_existing",
                          "failed")) or (
                      klass == "operator_side_carry"
                      and row["scrape_status"] == "failed"
                      and row["scrape_reason"] in (
                          "edgar_contact_missing",
                          "cap_exceeded"))
        if not ok:
            raise _corrupt(
                "edgar_outcomes outcome %r with "
                "classification %r, scrape_status %r, "
                "reason %r, prior %r is not a derivable "
                "pairing" % (name, klass,
                             row["scrape_status"],
                             row["scrape_reason"],
                             row["prior_transport_failure"]))
        checked.append(dict(row))
    if [r["record_id"] for r in checked] != list(selected_ids):
        raise _corrupt(
            "edgar_outcomes outcomes %s are not exactly "
            "the selected_ids %s in selection order"
            % ([r["record_id"] for r in checked],
               list(selected_ids)))
    want_counts = {}
    for row in checked:
        want_counts[row["outcome"]] = \
            want_counts.get(row["outcome"], 0) + 1
    if counts != want_counts:
        raise _corrupt(
            "edgar_outcomes counts_by_outcome %r does not "
            "foot to its outcomes %r" % (counts, want_counts))
    if carry != [r["record_id"] for r in checked
                 if r["outcome"].endswith("_carry")]:
        raise _corrupt(
            "edgar_outcomes carry_ids %r does not foot to "
            "its outcomes" % (carry,))
    if failure != [r["record_id"] for r in checked
                   if r["outcome"].endswith("_decided")]:
        raise _corrupt(
            "edgar_outcomes failure_decided_ids %r does "
            "not foot to its outcomes" % (failure,))
    want_unknown = {}
    for row in checked:
        if row["classification"] == \
                "unknown_default_transient":
            name = row["scrape_reason"] or "<missing_reason>"
            want_unknown[name] = want_unknown.get(name, 0) + 1
    if unknown != want_unknown:
        raise _corrupt(
            "edgar_outcomes unknown_failure_reasons %r "
            "does not foot to its outcomes %r"
            % (unknown, want_unknown))
    return {
        "rule_version": outcomes["rule_version"],
        "status": status,
        "selected": len(selected_ids),
        "slots_consumed": len(selected_ids),
        "counts_by_outcome": counts,
        "carry_ids": carry,
        "failure_decided_ids": failure,
        "prior_transport_failure_ids": prior,
        "unknown_failure_reasons": unknown,
        "outcomes": checked,
    }


def _validate_triage_report(report, *, expected_date=None,
                            expected_run_id=None):
    """Strict triage-report validation; returns the report.

    Accepts triage-report/v9 (current), v8, v7, v6, v5, v4,
    v3, v2 and v1 (persisted before failure-decided outcomes /
    event candidates /
    canonical-URL flags /
    unfetchable-domain flags /
    scrape-results / audit fields / maximize-passes;
    normalized to the current bucket names with its schema
    preserved, so close can exact-cover old runs and a legacy
    report is never silently rewritten as v7; normalized
    audit / scrape-results / flag fields for legacy reports
    are named not_recorded_legacy_schema, never a fabricated
    sample, key or flag). The report is
    the only persisted home of the already_curated and
    below-pool lists close exact-covers against, so a corrupt
    or mismatched report must fail loud named, never degrade
    into a smaller bucket. Buckets must be ID-level disjoint
    and counts must foot to them.
    """
    if not isinstance(report, dict):
        raise _corrupt("triage report %r is not an object"
                       % (report,))
    normalized_status = normalized_version = None
    if "ranked_pool_ids" in report and "survivor_ids" in report:
        # Normalized shape (build/parse return): the legacy
        # alias must agree with the ranked pool, then the
        # stored shape is validated strictly below. The
        # normalized-only scrape-results fields are checked
        # against the stored shape, never trusted.
        pool = report["ranked_pool_ids"]
        alias = report["survivor_ids"]
        if not isinstance(pool, list) \
                or not isinstance(alias, list) \
                or sorted(pool) != sorted(alias):
            raise _corrupt(
                "triage report survivor_ids %r disagrees with "
                "ranked_pool_ids %r" % (alias, pool))
        normalized_status = report.get("scrape_results_status")
        normalized_version = report.get("partition_version")
        report = {k: v for k, v in report.items()
                  if k not in ("survivor_ids",
                               "scrape_results_status",
                               "partition_version")}
    schema = report.get("schema")
    if schema == TRIAGE_REPORT_SCHEMA_V1:
        keys, count_keys = (_TRIAGE_REPORT_KEYS_V1,
                            _TRIAGE_REPORT_COUNT_KEYS_V1)
    elif schema == TRIAGE_REPORT_SCHEMA_V2:
        keys, count_keys = (_TRIAGE_REPORT_KEYS_V2,
                            _TRIAGE_REPORT_COUNT_KEYS_LEGACY)
    elif schema == TRIAGE_REPORT_SCHEMA_V3:
        keys, count_keys = (_TRIAGE_REPORT_KEYS_V3,
                            _TRIAGE_REPORT_COUNT_KEYS_LEGACY)
    elif schema == TRIAGE_REPORT_SCHEMA_V4:
        keys, count_keys = (_TRIAGE_REPORT_KEYS_V4,
                            _TRIAGE_REPORT_COUNT_KEYS_LEGACY)
    elif schema == TRIAGE_REPORT_SCHEMA_V5:
        keys, count_keys = (_TRIAGE_REPORT_KEYS_V5,
                            _TRIAGE_REPORT_COUNT_KEYS_LEGACY)
    elif schema == TRIAGE_REPORT_SCHEMA_V6:
        keys, count_keys = (_TRIAGE_REPORT_KEYS_V6,
                            _TRIAGE_REPORT_COUNT_KEYS_LEGACY)
    elif schema == TRIAGE_REPORT_SCHEMA_V7:
        keys, count_keys = (_TRIAGE_REPORT_KEYS_V7,
                            _TRIAGE_REPORT_COUNT_KEYS_LEGACY)
    elif schema == TRIAGE_REPORT_SCHEMA_V8:
        keys, count_keys = (_TRIAGE_REPORT_KEYS_V8,
                            _TRIAGE_REPORT_COUNT_KEYS_V8)
    elif schema == TRIAGE_REPORT_SCHEMA:
        keys, count_keys = (_TRIAGE_REPORT_KEYS,
                            _TRIAGE_REPORT_COUNT_KEYS)
    else:
        raise _corrupt(
            "triage report schema %r is not %r, %r, %r, %r, "
            "%r, %r, %r, %r or %r"
            % (schema, TRIAGE_REPORT_SCHEMA,
               TRIAGE_REPORT_SCHEMA_V8,
               TRIAGE_REPORT_SCHEMA_V7,
               TRIAGE_REPORT_SCHEMA_V6,
               TRIAGE_REPORT_SCHEMA_V5,
               TRIAGE_REPORT_SCHEMA_V4,
               TRIAGE_REPORT_SCHEMA_V3,
               TRIAGE_REPORT_SCHEMA_V2,
               TRIAGE_REPORT_SCHEMA_V1))
    if set(report) != keys:
        raise _corrupt(
            "triage report keys %r are not exactly %s"
            % (sorted(report), sorted(keys)))
    run_id = _check_run_id(report["run_id"])
    date_str = _check_date(report["date"])
    if expected_run_id is not None and run_id != expected_run_id:
        raise _corrupt("triage report run_id %r does not match "
                       "expected %r" % (run_id, expected_run_id))
    if expected_date is not None and date_str != expected_date:
        raise _corrupt("triage report date %r does not match "
                       "expected %r" % (date_str, expected_date))
    _check_manifest_key(report["manifest_key"], run_id=run_id,
                        date_str=date_str)
    if schema == TRIAGE_REPORT_SCHEMA_V1:
        pool = _check_id_bucket(
            report["survivor_ids"], "survivor_ids")
        below = []
        tie_break = "legacy_v1_not_recorded"
    else:
        pool = _check_ranked_pool(report["ranked_pool_ids"])
        if len(pool) > 24:
            raise _corrupt(
                "ranked_pool_ids has %d IDs, over the ruled "
                "pool cap 24 (max 24 scrapes/cycle)" % len(pool))
        below = _check_id_bucket(
            report["not_selected_below_pool_ids"],
            "not_selected_below_pool_ids")
        tie_break = _check_tie_break(report["rank_tie_break"])
    stale_drop = (_check_id_bucket(
        report["stale_drop_ids"], "stale_drop_ids")
        if schema in (TRIAGE_REPORT_SCHEMA,
                      TRIAGE_REPORT_SCHEMA_V8) else [])
    # failure_decided is a ranked-pool subset (v9), never a
    # disjoint bucket: it is validated against the pool and
    # the outcomes below and adds nothing to items_seen.
    failure_decided = (_check_id_bucket(
        report["failure_decided_ids"], "failure_decided_ids")
        if schema == TRIAGE_REPORT_SCHEMA else [])
    buckets = {
        "reject_ids": _check_id_bucket(
            report["reject_ids"], "reject_ids"),
        "ranked_pool_ids": pool,
        "not_selected_below_pool_ids": below,
        "already_curated_ids": _check_id_bucket(
            report["already_curated_ids"], "already_curated_ids"),
        "stale_drop_ids": stale_drop,
    }
    seen = set()
    overlap = set()
    for ids in buckets.values():
        for record_id in ids:
            if record_id in seen:
                overlap.add(record_id)
            seen.add(record_id)
    if overlap:
        raise _corrupt(
            "triage report buckets overlap on %s; already_"
            "curated, headline rejects, ranked pool, "
            "below-pool and stale_drop must be ID-level "
            "disjoint"
            % sorted(overlap))
    counts = report["counts"]
    if not isinstance(counts, dict) \
            or set(counts) != count_keys:
        raise _corrupt("triage report counts keys %r are not "
                       "exactly %s"
                       % (sorted(counts)
                          if isinstance(counts, dict) else counts,
                          sorted(count_keys)))
    expected_counts = {
        "items_seen": len(seen),
        "headline_rejects": len(buckets["reject_ids"]),
        "ranked_pool": len(pool),
        "survivors": len(pool),
        "not_selected_below_pool": len(below),
        "already_curated": len(buckets["already_curated_ids"]),
        "stale_drop": len(stale_drop),
        "failure_decided": len(failure_decided),
    }
    for label, expected in expected_counts.items():
        if label in count_keys and _check_count(
                counts[label], label) != expected:
            raise _corrupt(
                "triage report counts.%s %r does not foot to "
                "the ID lists (%d)" % (label, counts[label],
                                       expected))
    if schema in (TRIAGE_REPORT_SCHEMA,
                  TRIAGE_REPORT_SCHEMA_V8,
                  TRIAGE_REPORT_SCHEMA_V7,
                  TRIAGE_REPORT_SCHEMA_V6,
                  TRIAGE_REPORT_SCHEMA_V5,
                  TRIAGE_REPORT_SCHEMA_V4,
                  TRIAGE_REPORT_SCHEMA_V3):
        (audit_sample_ids, audit_sample_below_pool_ids,
         audit_selection) = _check_audit_fields(
            report, run_id=run_id,
            reject_ids=buckets["reject_ids"], below_ids=below)
    else:
        audit_sample_ids = []
        audit_sample_below_pool_ids = []
        audit_selection = _legacy_audit_selection(
            len(buckets["reject_ids"]), len(below))
    if schema in (TRIAGE_REPORT_SCHEMA,
                  TRIAGE_REPORT_SCHEMA_V8,
                  TRIAGE_REPORT_SCHEMA_V7,
                  TRIAGE_REPORT_SCHEMA_V6,
                  TRIAGE_REPORT_SCHEMA_V5,
                  TRIAGE_REPORT_SCHEMA_V4):
        results_key = report["scrape_results_key"]
        _d, _r, partition_version = parse_scrape_results_key(
            results_key, date_str=date_str, run_id=run_id)
        scrape_results_status = "recorded"
    else:
        results_key = None
        partition_version = None
        scrape_results_status = "not_recorded_legacy_schema"
    if schema in (TRIAGE_REPORT_SCHEMA,
                  TRIAGE_REPORT_SCHEMA_V8,
                  TRIAGE_REPORT_SCHEMA_V7,
                  TRIAGE_REPORT_SCHEMA_V6,
                  TRIAGE_REPORT_SCHEMA_V5):
        (unfetchable_version, unfetchable_flags,
         pre_tie_break_ids) = _check_unfetchable_fields(
            report, pool=pool, below=below)
    else:
        unfetchable_version = "not_recorded_legacy_schema"
        unfetchable_flags = []
        pre_tie_break_ids = None
    if schema in (TRIAGE_REPORT_SCHEMA,
                  TRIAGE_REPORT_SCHEMA_V8,
                  TRIAGE_REPORT_SCHEMA_V7,
                  TRIAGE_REPORT_SCHEMA_V6):
        (canonical_url_version,
         canonical_url_flags) = _check_canonical_url_fields(
            report, pool=pool, below=below)
    else:
        canonical_url_version = "not_recorded_legacy_schema"
        canonical_url_flags = []
    if schema in (TRIAGE_REPORT_SCHEMA,
                  TRIAGE_REPORT_SCHEMA_V8,
                  TRIAGE_REPORT_SCHEMA_V7):
        (event_candidates,
         event_candidate_summary) = \
            _check_event_candidate_fields(
                report, pool=pool, below=below)
    else:
        event_candidates = []
        event_candidate_summary = "not_recorded_legacy_schema"
    if schema in (TRIAGE_REPORT_SCHEMA,
                  TRIAGE_REPORT_SCHEMA_V8):
        edgar_selection = _check_edgar_selection(
            report["edgar_selection"],
            stale_drop_ids=stale_drop)
    else:
        edgar_selection = "not_recorded_legacy_schema"
    if schema == TRIAGE_REPORT_SCHEMA:
        edgar_outcomes = _check_edgar_outcomes(
            report["edgar_outcomes"],
            selected_ids=edgar_selection["selected_ids"],
            failure_decided_ids=failure_decided,
            pool_ids=pool)
    else:
        edgar_outcomes = "not_recorded_legacy_schema"
    if normalized_status is not None \
            and normalized_status != scrape_results_status:
        raise _corrupt(
            "triage report scrape_results_status %r disagrees "
            "with schema %r (%r)"
            % (normalized_status, schema,
               scrape_results_status))
    if normalized_version is not None \
            and normalized_version != partition_version:
        raise _corrupt(
            "triage report partition_version %r disagrees "
            "with scrape_results_key %r"
            % (normalized_version, results_key))
    return {
        "schema": schema,
        "run_id": run_id,
        "date": date_str,
        "manifest_key": report["manifest_key"],
        "reject_ids": buckets["reject_ids"],
        "ranked_pool_ids": pool,
        "survivor_ids": list(pool),
        "not_selected_below_pool_ids": below,
        "already_curated_ids": buckets["already_curated_ids"],
        "rank_tie_break": tie_break,
        "audit_sample_ids": audit_sample_ids,
        "audit_sample_below_pool_ids":
            audit_sample_below_pool_ids,
        "audit_selection": audit_selection,
        "scrape_results_key": results_key,
        "scrape_results_status": scrape_results_status,
        "partition_version": partition_version,
        "unfetchable_domain_list_version":
            unfetchable_version,
        "unfetchable_domain_flags": unfetchable_flags,
        "pre_tie_break_ranked_pool_ids": pre_tie_break_ids,
        "canonical_url_validation_version":
            canonical_url_version,
        "canonical_url_flags": canonical_url_flags,
        "event_candidates": event_candidates,
        "event_candidate_summary": event_candidate_summary,
        "stale_drop_ids": stale_drop,
        "edgar_selection": edgar_selection,
        "failure_decided_ids": failure_decided,
        "edgar_outcomes": edgar_outcomes,
        "counts": expected_counts,
    }


def build_triage_report(*, run_id, date_str, manifest_key,
                        reject_ids, survivor_ids=None,
                        ranked_pool_ids=None, below_pool_ids=(),
                        already_curated_ids=(),
                        rank_tie_break=None,
                        audit_sample_size=0,
                        partition_version=0,
                        unfetchable_domain_flags=(),
                        pre_tie_break_ranked_pool_ids=None,
                        canonical_url_flags=(),
                        event_candidates=(),
                        event_candidate_summary=None,
                        stale_drop_ids=(),
                        edgar_selection=None,
                        failure_decided_ids=(),
                        edgar_outcomes=None):
    """The persisted triage report, triage-report/v9.

    ``stale_drop_ids`` / ``edgar_selection`` are the EDGAR
    always-pass derivation (edgar_triage.py): code-derived,
    persisted so close indexes the stale_drop kind and QA
    verifies cap adherence from the artifact. The default
    selection is the explicit empty plan (no new EDGAR this
    cycle), never an absent field. ``failure_decided_ids``
    (ranked-pool subset) and ``edgar_outcomes`` persist the
    scrape-outcome accounting incl. prior-cycle transport-
    failure IDs: pending_scrape pre-scrape, final in the
    post-scrape re-Put. The default outcomes are the
    explicit final-empty state, valid only with an empty
    selection -- a non-empty selection without supplied
    outcomes fails validation loud, never fabricates a
    final state before the scrape.

    ``event_candidates`` / ``event_candidate_summary`` are
    derived by the caller (event_dedupe.derive_event_candidates
    against prior-cycle accepts), log-only: they never change a
    bucket, a rank, or a decision. The default summary is the
    explicit zero state (no prior accepts supplied), counts
    including zero per class -- never an absent field.

    ``canonical_url_flags`` are derived by the caller from
    the run records (derive_canonical_url_flags), log-only:
    they never change a bucket, a rank, or a decision.

    ``unfetchable_domain_flags`` are derived by the caller
    from the run records (derive_unfetchable_domain_flags);
    the validator foots them against the buckets and refuses
    a pool flag without ``pre_tie_break_ranked_pool_ids``
    (the operator's pre-prior pool order, same set), so rank
    before/after the tie-break prior is in the artifact.

    ``partition_version`` names the scrape-results object
    this partition's dispatch owes after scrape
    (``scrape_results_key``); the report Put itself still
    lands pre-scrape, so close can fail loud when the named
    results object is missing.

    ``audit_sample_size`` is per stratum (headline rejects
    and below-pool); the sampled IDs are derived here from
    the sorted buckets under AUDIT_SELECTION_RULE, so the
    persisted report alone reproduces them. Zero is the
    explicit no-sample-requested state, named in
    audit_selection, never an absent field.

    ``ranked_pool_ids`` order = rank, preserved verbatim;
    ``survivor_ids`` is the legacy alias for the same bucket.
    ``rank_tie_break`` declares the tie-break used inside
    equal headline merit (priors tiebreak-only, default-keep,
    no code priors table in v1); it is required when the pool
    is non-empty so rank is never persisted unexplained.
    No timestamp; non-pool buckets sort, so a same-run_id
    repair with the identical partition (incl. rank) Puts
    byte-identical bytes.
    """
    if ranked_pool_ids is not None and survivor_ids is not None:
        raise _corrupt(
            "ranked_pool_ids and survivor_ids are the same "
            "bucket under two names; submit one")
    legacy_alias = ranked_pool_ids is None \
        and survivor_ids is not None
    if ranked_pool_ids is None:
        ranked_pool_ids = survivor_ids if survivor_ids is not None \
            else ()
    pool = _check_ranked_pool(ranked_pool_ids)
    if rank_tie_break is None and legacy_alias and pool:
        # Legacy survivor_ids callers predate the declaration;
        # record that plainly instead of inventing a tie-break.
        # The ranked_pool_ids path requires the declaration.
        rank_tie_break = "not_declared_legacy_survivor_ids"
    if rank_tie_break is None:
        if pool:
            raise _corrupt(
                "rank_tie_break is required with a non-empty "
                "ranked pool; declare the tie-break used "
                "(priors tiebreak-only)")
        rank_tie_break = "no_pool"
    rejects = _check_id_bucket(reject_ids, "reject_ids")
    below = _check_id_bucket(
        below_pool_ids, "not_selected_below_pool_ids")
    stale_drop = _check_id_bucket(
        stale_drop_ids, "stale_drop_ids")
    failure_decided = _check_id_bucket(
        failure_decided_ids, "failure_decided_ids")
    already = _check_id_bucket(
        already_curated_ids, "already_curated_ids")
    if not isinstance(audit_sample_size, int) \
            or isinstance(audit_sample_size, bool) \
            or audit_sample_size < 0:
        raise _corrupt(
            "audit_sample_size %r is not a non-negative int"
            % (audit_sample_size,))
    checked_run_id = _check_run_id(run_id)
    return _validate_triage_report({
        "schema": TRIAGE_REPORT_SCHEMA,
        "run_id": run_id,
        "date": date_str,
        "manifest_key": manifest_key,
        "reject_ids": rejects,
        "ranked_pool_ids": pool,
        "not_selected_below_pool_ids": below,
        "already_curated_ids": already,
        "stale_drop_ids": stale_drop,
        "edgar_selection": (
            edgar_selection if edgar_selection is not None
            else {
                "rule_version": "edgar-always-pass/v1",
                "cap": 5,
                "stale_trading_days": 3,
                "carry_known": False,
                "new_edgar": 0,
                "exhibit_counts": {
                    "ex_99_1": 0, "non_exhibit": 0,
                    "unknown": 0},
                "selected_ids": [],
                "overflow_carry_ids": [],
                "stale_drop_ids": [],
                "items": [],
            }),
        "failure_decided_ids": failure_decided,
        "edgar_outcomes": (
            edgar_outcomes if edgar_outcomes is not None
            else {
                "rule_version": "edgar-always-pass/v1",
                "status": "final",
                "selected": 0,
                "slots_consumed": 0,
                "counts_by_outcome": {},
                "carry_ids": [],
                "failure_decided_ids": [],
                "prior_transport_failure_ids": [],
                "unknown_failure_reasons": {},
                "outcomes": [],
            }),
        "rank_tie_break": rank_tie_break,
        "audit_sample_ids": _audit_sample_ids(
            rejects, audit_sample_size,
            run_id=checked_run_id),
        "audit_sample_below_pool_ids": _audit_sample_ids(
            below, audit_sample_size, run_id=checked_run_id),
        "scrape_results_key": scrape_results_key(
            date_str, checked_run_id, partition_version),
        "unfetchable_domain_list_version":
            UNFETCHABLE_DOMAIN_LIST_VERSION,
        "unfetchable_domain_flags":
            [dict(f) for f in unfetchable_domain_flags],
        "pre_tie_break_ranked_pool_ids": (
            list(pre_tie_break_ranked_pool_ids)
            if pre_tie_break_ranked_pool_ids is not None
            else None),
        "canonical_url_validation_version":
            CANONICAL_URL_VALIDATION_VERSION,
        "canonical_url_flags":
            [dict(f) for f in canonical_url_flags],
        "event_candidates":
            [dict(c) for c in event_candidates],
        "event_candidate_summary": (
            event_candidate_summary
            if event_candidate_summary is not None else {
                "rule_version": EVENT_CANDIDATE_RULE_VERSION,
                "comparison_set_version":
                    COMPARISON_SET_VERSION,
                "stopword_list_version": STOPWORD_LIST_VERSION,
                "jaccard_threshold": JACCARD_THRESHOLD,
                "window_hours": WINDOW_HOURS,
                "prior_accept_count": 0,
                "pairs_compared": 0,
                "skipped_unparseable_published_pairs": 0,
                "counts_by_class": {
                    cls: 0 for cls in SIGNAL_CLASSES},
                "comparison_dates": [],
            }),
        "audit_selection": {
            "rule": AUDIT_SELECTION_RULE,
            "version": AUDIT_SELECTION_VERSION,
            "seed": checked_run_id,
            "sample_size_per_stratum": audit_sample_size,
            "headline_reject_pool_size": len(rejects),
            "below_pool_size": len(below),
            "headline_reject_status":
                _audit_status(len(rejects), audit_sample_size),
            "below_pool_status":
                _audit_status(len(below), audit_sample_size),
        },
        "counts": {
            "items_seen": len(rejects) + len(pool)
            + len(below) + len(already) + len(stale_drop),
            "headline_rejects": len(rejects),
            "ranked_pool": len(pool),
            "survivors": len(pool),
            "not_selected_below_pool": len(below),
            "already_curated": len(already),
            "stale_drop": len(stale_drop),
            # Pool subset: counted, never added to
            # items_seen above (already in ranked_pool).
            "failure_decided": len(failure_decided),
        },
    })


def _stored_triage_report(validated):
    """The on-disk shape for a validated report (v9 keys, or
    the legacy version's keys for a legacy report being
    re-serialized -- normalized legacy fields never land on
    disk)."""
    if validated["schema"] == TRIAGE_REPORT_SCHEMA_V1:
        return {
            "schema": TRIAGE_REPORT_SCHEMA_V1,
            "run_id": validated["run_id"],
            "date": validated["date"],
            "manifest_key": validated["manifest_key"],
            "reject_ids": validated["reject_ids"],
            "survivor_ids": validated["survivor_ids"],
            "already_curated_ids":
                validated["already_curated_ids"],
            "counts": {k: validated["counts"][k] for k in
                       _TRIAGE_REPORT_COUNT_KEYS_V1},
        }
    legacy = {
        TRIAGE_REPORT_SCHEMA_V2: (
            _TRIAGE_REPORT_KEYS_V2,
            _TRIAGE_REPORT_COUNT_KEYS_LEGACY),
        TRIAGE_REPORT_SCHEMA_V3: (
            _TRIAGE_REPORT_KEYS_V3,
            _TRIAGE_REPORT_COUNT_KEYS_LEGACY),
        TRIAGE_REPORT_SCHEMA_V4: (
            _TRIAGE_REPORT_KEYS_V4,
            _TRIAGE_REPORT_COUNT_KEYS_LEGACY),
        TRIAGE_REPORT_SCHEMA_V5: (
            _TRIAGE_REPORT_KEYS_V5,
            _TRIAGE_REPORT_COUNT_KEYS_LEGACY),
        TRIAGE_REPORT_SCHEMA_V6: (
            _TRIAGE_REPORT_KEYS_V6,
            _TRIAGE_REPORT_COUNT_KEYS_LEGACY),
        TRIAGE_REPORT_SCHEMA_V7: (
            _TRIAGE_REPORT_KEYS_V7,
            _TRIAGE_REPORT_COUNT_KEYS_LEGACY),
        TRIAGE_REPORT_SCHEMA_V8: (
            _TRIAGE_REPORT_KEYS_V8,
            _TRIAGE_REPORT_COUNT_KEYS_V8),
    }
    if validated["schema"] in legacy:
        keys, count_keys = legacy[validated["schema"]]
        stored = {k: validated[k] for k in keys}
        stored["counts"] = {
            k: validated["counts"][k] for k in count_keys}
        return stored
    return {k: validated[k] for k in _TRIAGE_REPORT_KEYS}

def serialize_triage_report(report):
    """Canonical bytes for the report Put (sorted keys,
    compact; ranked_pool_ids order = rank is preserved).
    Accepts the stored shape or the normalized shape
    build/parse return."""
    if isinstance(report, dict) and "ranked_pool_ids" in report             and "survivor_ids" in report:
        # Normalized shape: re-validate via the stored shape.
        report = _stored_triage_report(report)
    validated = _validate_triage_report(report)
    return (json.dumps(_stored_triage_report(validated),
                       sort_keys=True,
                       separators=(",", ":")) + "\n")         .encode("utf-8")


def parse_triage_report(payload, *, expected_date=None,
                        expected_run_id=None):
    """Parse + strictly validate a stored triage report.

    Accepts bytes/str/dict, schema v9, v8, v7, v6, v5, v4, v3,
    v2 or v1. Any
    corruption raises ``decision_index_corrupt`` named; close
    must never trust an unvalidated bucket.
    """
    if isinstance(payload, (bytes, bytearray)):
        try:
            payload = payload.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise _corrupt("triage report is not UTF-8: %s" % exc)
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError as exc:
            raise _corrupt("triage report is not JSON: %s" % exc)
    return _validate_triage_report(
        payload, expected_date=expected_date,
        expected_run_id=expected_run_id)


# --- scrape-results/v2 (v1 legacy parse) ------------------------
# Per-item scrape outcomes persisted as their own object Put
# after scrape (Data ruling #pipeline ts 1798717546.934369
# option A; QA edges ts 1798718157.926739; Primary assignment
# ts 1798718784.887839). The pre-scrape triage report (v5, v4 before it)
# names the expected key; this object carries one entry per
# ranked-pool item in rank order -- including not-attempted /
# deferred remainder, named in R2 rather than inferred -- so
# a cycle's scrape reasons (robots rule/group/URL, bot-wall,
# decode, headline/body mismatch) reproduce from R2 alone
# instead of dispatch stdout. v2 (Primary assignment
# #pipeline ts 1798769158.791019) adds transport_error_class /
# transport_error_message: bounded sanitized exception detail
# on reason=transport_error only, explicit null elsewhere, so
# timeout vs reset vs masked status reproduces from R2. v1
# objects still parse (detail absent, never upgraded, detail
# smuggled into v1 is corrupt). final_url only (no decoded_url:
# it duplicates the record/decode path), explicit null where
# no fetch landed (feed-body materialized, not-attempted).
SCRAPE_RESULT_STATUSES = (
    "scraped", "body_materialized",
    "body_materialized_existing", "failed", "deferred_cap",
    "not_attempted_target_reached",
    "not_attempted_time_budget")
_SCRAPE_STORED_STATUSES = frozenset({
    "scraped", "body_materialized",
    "body_materialized_existing"})
_SCRAPE_REASON_STATUSES = frozenset({
    "failed", "deferred_cap",
    "not_attempted_target_reached",
    "not_attempted_time_budget",
    "body_materialized_existing"})
_SCRAPE_RESULTS_KEYS = frozenset({
    "schema", "run_id", "date", "manifest_key",
    "partition_version", "triage_report_key",
    "scrape_results_key", "summary", "results"})
_SCRAPE_SUMMARY_KEYS = frozenset({
    "attempted", "scraped", "body_materialized",
    "body_materialized_existing", "bodies_stored",
    "fetchable_bodies", "failed", "deferred_cap",
    "not_attempted_target_reached",
    "not_attempted_time_budget", "failed_by_reason",
    "target_scraped", "target_reached", "pool_exhausted",
    "stop_reason"})
_SCRAPE_ENTRY_KEYS_V1 = frozenset({
    "article_id", "rank", "tranche", "status", "reason",
    "outlet", "final_url", "body_key", "body_source",
    "body_depth", "robots_fetch_status",
    "robots_matched_rule", "robots_matched_user_agent_group",
    "robots_txt_url", "decode_reason", "extracted_chars",
    "size", "fetched_at", "extractor",
    "headline_tokens_checked", "headline_tokens_matched"})
_SCRAPE_ENTRY_KEYS = _SCRAPE_ENTRY_KEYS_V1 | frozenset({
    "transport_error_class", "transport_error_message"})
_TRANSPORT_CLASS_RE = re.compile(
    r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$")
_SCRAPE_STOP_REASONS = frozenset({
    "target_reached", "deferred_cap", "time_budget",
    "pool_exhausted"})
_BODY_KEY_RE = re.compile(
    r"^bodies/(\d{4}-\d{2}-\d{2})/([0-9a-f]{64})\.txt$")
_FETCHED_AT_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


def _check_optional_text(value, label, *, max_len=4096):
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip() \
            or len(value) > max_len or "\n" in value \
            or "\r" in value:
        raise _corrupt(
            "scrape result %s %r is not one-line text or null"
            % (label, value))
    return value


def _check_optional_count(value, label):
    if value is None:
        return None
    return _check_count(value, label)


def _scrape_entry_from_result(result, position):
    """Whitelisted persisted entry from a scraper result dict.

    Fields the scraper did not record land as explicit null,
    never omitted: absence is a stated fact, not a schema
    gap. decoded_url / source_url never persist (final_url
    only). A body key persists only for a stored status --
    a deferred feed body carries a would-be key in the
    scraper dict, and persisting it would claim a body that
    was never Put.
    """
    if not isinstance(result, dict):
        raise _corrupt(
            "scrape result %r is not an object" % (result,))
    status = result.get("status")
    stored = status in _SCRAPE_STORED_STATUSES
    return {
        "article_id": result.get("article_id"),
        "rank": result.get("rank", position + 1),
        "tranche": result.get("tranche", 1),
        "status": status,
        "reason": result.get("reason"),
        "outlet": result.get("outlet"),
        "final_url": result.get("final_url"),
        "body_key": result.get("key") if stored else None,
        "body_source": result.get("body_source"),
        "body_depth": result.get("body_depth"),
        "robots_fetch_status":
            result.get("robots_fetch_status"),
        "robots_matched_rule":
            result.get("robots_matched_rule"),
        "robots_matched_user_agent_group":
            result.get("robots_matched_user_agent_group"),
        "robots_txt_url": result.get("robots_txt_url"),
        "decode_reason": result.get("decode_reason"),
        "extracted_chars": result.get("extracted_chars"),
        "size": result.get("size"),
        "fetched_at": result.get("fetched_at"),
        "extractor": result.get("extractor"),
        "headline_tokens_checked":
            result.get("headline_tokens_checked"),
        "headline_tokens_matched":
            result.get("headline_tokens_matched"),
        "transport_error_class":
            result.get("transport_error_class"),
        "transport_error_message":
            result.get("transport_error_message"),
    }


def _scrape_summary(entries, *, target_scraped, stop_reason):
    """Summary counts recomputed from entries, never trusted."""
    def count(status):
        return sum(1 for e in entries if e["status"] == status)
    failed_by_reason = {}
    for entry in entries:
        if entry["status"] == "failed":
            reason = entry["reason"]
            failed_by_reason[reason] = \
                failed_by_reason.get(reason, 0) + 1
    scraped = count("scraped")
    materialized = count("body_materialized")
    existing = count("body_materialized_existing")
    fetchable = scraped + materialized + existing
    return {
        # Fetch attempts only, mirroring scrape_survivors: a
        # feed-body failure is counted failed, never attempted.
        "attempted": scraped + sum(
            1 for e in entries if e["status"] == "failed"
            and e["reason"] != "feed_body_too_short"),
        "scraped": scraped,
        "body_materialized": materialized,
        "body_materialized_existing": existing,
        "bodies_stored": scraped + materialized,
        "fetchable_bodies": fetchable,
        "failed": count("failed"),
        "deferred_cap": count("deferred_cap"),
        "not_attempted_target_reached":
            count("not_attempted_target_reached"),
        "not_attempted_time_budget":
            count("not_attempted_time_budget"),
        "failed_by_reason": failed_by_reason,
        "target_scraped": target_scraped,
        "target_reached": (
            target_scraped is not None
            and fetchable >= target_scraped),
        "pool_exhausted": stop_reason == "pool_exhausted",
        "stop_reason": stop_reason,
    }


def build_scrape_results(*, run_id, date_str, manifest_key,
                         partition_version, triage_report_key,
                         scrape):
    """The persisted scrape-results object, scrape-results/v2.

    ``scrape`` is the scrape_survivors report dict; entries
    are whitelisted from its results[] in rank order and the
    summary is recomputed from the entries. Attempted-0 /
    all-not-attempted still builds an object, so close
    strictness is uniform.
    """
    if not isinstance(scrape, dict) \
            or not isinstance(scrape.get("results"), list):
        raise _corrupt(
            "scrape report %r has no results list" % (scrape,))
    entries = [_scrape_entry_from_result(result, position)
               for position, result in enumerate(
                   scrape["results"])]
    return _validate_scrape_results({
        "schema": SCRAPE_RESULTS_SCHEMA,
        "run_id": run_id,
        "date": date_str,
        "manifest_key": manifest_key,
        "partition_version": partition_version,
        "triage_report_key": triage_report_key,
        "scrape_results_key": scrape_results_key(
            date_str, run_id, partition_version),
        "summary": _scrape_summary(
            entries,
            target_scraped=scrape.get("target_scraped"),
            stop_reason=scrape.get("stop_reason")),
        "results": entries,
    })


def _validate_scrape_entry(entry, position,
                           schema=SCRAPE_RESULTS_SCHEMA):
    expected_keys = (_SCRAPE_ENTRY_KEYS_V1
                     if schema == SCRAPE_RESULTS_SCHEMA_V1
                     else _SCRAPE_ENTRY_KEYS)
    if not isinstance(entry, dict) \
            or set(entry) != expected_keys:
        raise _corrupt(
            "scrape result entry keys %r are not exactly %s"
            % (sorted(entry) if isinstance(entry, dict)
               else entry, sorted(expected_keys)))
    article_id = _check_record_id(
        entry["article_id"], label="article_id")
    if entry["rank"] != position + 1:
        raise _corrupt(
            "scrape result rank %r at position %d; entries "
            "are the ranked pool in rank order"
            % (entry["rank"], position))
    tranche = entry["tranche"]
    if isinstance(tranche, bool) or not isinstance(tranche, int) \
            or tranche < 1:
        raise _corrupt(
            "scrape result tranche %r is not a positive int"
            % (tranche,))
    status = entry["status"]
    if status not in SCRAPE_RESULT_STATUSES:
        raise _corrupt(
            "scrape result status %r is not one of %s"
            % (status, list(SCRAPE_RESULT_STATUSES)))
    reason = _check_optional_text(entry["reason"], "reason",
                                  max_len=200)
    if status in _SCRAPE_REASON_STATUSES and reason is None:
        raise _corrupt(
            "scrape result %s status %r carries no reason; "
            "a failure/deferral without its reason is not "
            "reproducible" % (article_id, status))
    if status not in _SCRAPE_REASON_STATUSES \
            and reason is not None:
        raise _corrupt(
            "scrape result %s status %r carries reason %r"
            % (article_id, status, reason))
    outlet = entry["outlet"]
    if not isinstance(outlet, str) or not outlet.strip() \
            or len(outlet) > 200 or "\n" in outlet:
        raise _corrupt(
            "scrape result outlet %r is not one-line text"
            % (outlet,))
    final_url = _check_optional_text(
        entry["final_url"], "final_url")
    if final_url is not None and not (
            final_url.startswith("http://")
            or final_url.startswith("https://")):
        raise _corrupt(
            "scrape result final_url %r is not http(s)"
            % (final_url,))
    if status == "scraped" and final_url is None:
        raise _corrupt(
            "scrape result %s scraped with no final_url"
            % article_id)
    if status in ("body_materialized",
                  "body_materialized_existing",
                  "not_attempted_target_reached",
                  "not_attempted_time_budget") \
            and final_url is not None:
        raise _corrupt(
            "scrape result %s status %r carries final_url "
            "%r; no fetch landed, so it must be explicit null"
            % (article_id, status, final_url))
    body_key = entry["body_key"]
    if status in _SCRAPE_STORED_STATUSES:
        match = _BODY_KEY_RE.match(body_key) \
            if isinstance(body_key, str) else None
        if not match or match.group(2) != article_id:
            raise _corrupt(
                "scrape result %s stored status %r body_key "
                "%r is not bodies/<date>/%s.txt"
                % (article_id, status, body_key, article_id))
        _check_date(match.group(1), label="body_key date")
    elif body_key is not None:
        raise _corrupt(
            "scrape result %s status %r carries body_key %r; "
            "no body was stored" % (article_id, status, body_key))
    body_source = _check_optional_text(
        entry["body_source"], "body_source", max_len=200)
    body_depth = entry["body_depth"]
    if body_depth not in (None, "full_text", "summary"):
        raise _corrupt(
            "scrape result body_depth %r is not full_text / "
            "summary / null" % (body_depth,))
    if (body_source is None) != (body_depth is None):
        raise _corrupt(
            "scrape result %s body_source/body_depth %r/%r "
            "must be recorded together or both null"
            % (article_id, body_source, body_depth))
    robots_status = entry["robots_fetch_status"]
    if robots_status is not None and (
            isinstance(robots_status, bool)
            or not isinstance(robots_status, int)
            or not 100 <= robots_status <= 599):
        raise _corrupt(
            "scrape result robots_fetch_status %r is not an "
            "HTTP status or null" % (robots_status,))
    matched_rule = _check_optional_text(
        entry["robots_matched_rule"], "robots_matched_rule",
        max_len=1000)
    matched_group = _check_optional_text(
        entry["robots_matched_user_agent_group"],
        "robots_matched_user_agent_group", max_len=200)
    robots_url = _check_optional_text(
        entry["robots_txt_url"], "robots_txt_url")
    if robots_url is not None and not (
            robots_url.startswith("http://")
            or robots_url.startswith("https://")):
        raise _corrupt(
            "scrape result robots_txt_url %r is not http(s)"
            % (robots_url,))
    if reason == "robots_disallowed":
        # The Reuters diagnostic (QA edge): the record must
        # show which group and which robots.txt produced the
        # rule, or it cannot show the rule applies to us.
        if matched_rule is None or matched_group is None \
                or robots_url is None \
                or robots_status is None:
            raise _corrupt(
                "scrape result %s robots_disallowed without "
                "matched rule / user-agent group / robots.txt "
                "URL / fetch status (%r/%r/%r/%r)"
                % (article_id, matched_rule, matched_group,
                   robots_url, robots_status))
    elif matched_rule is not None:
        raise _corrupt(
            "scrape result %s reason %r carries "
            "robots_matched_rule %r"
            % (article_id, reason, matched_rule))
    if reason in ("robots_fetch_forbidden",
                  "robots_unavailable",
                  "crawl_delay_invalid",
                  "crawl_delay_exceeded") \
            and robots_url is None:
        raise _corrupt(
            "scrape result %s reason %r without robots_txt_url"
            % (article_id, reason))
    decode_reason = _check_optional_text(
        entry["decode_reason"], "decode_reason", max_len=200)
    extracted = _check_optional_count(
        entry["extracted_chars"], "extracted_chars")
    size = _check_optional_count(entry["size"], "size")
    fetched_at = entry["fetched_at"]
    if fetched_at is not None and not (
            isinstance(fetched_at, str)
            and _FETCHED_AT_RE.match(fetched_at)):
        raise _corrupt(
            "scrape result fetched_at %r is not "
            "YYYY-MM-DDTHH:MM:SSZ or null" % (fetched_at,))
    extractor = _check_optional_text(
        entry["extractor"], "extractor", max_len=200)
    if status in ("scraped", "body_materialized"):
        if size is None or fetched_at is None \
                or extractor is None:
            raise _corrupt(
                "scrape result %s status %r without size / "
                "fetched_at / extractor (%r/%r/%r)"
                % (article_id, status, size, fetched_at,
                   extractor))
    checked = _check_optional_count(
        entry["headline_tokens_checked"],
        "headline_tokens_checked")
    matched = _check_optional_count(
        entry["headline_tokens_matched"],
        "headline_tokens_matched")
    if (checked is None) != (matched is None) or (
            checked is not None and matched > checked):
        raise _corrupt(
            "scrape result %s headline tokens %r/%r do not foot"
            % (article_id, checked, matched))
    if schema != SCRAPE_RESULTS_SCHEMA_V1:
        error_class = _check_optional_text(
            entry["transport_error_class"],
            "transport_error_class", max_len=100)
        error_message = _check_optional_text(
            entry["transport_error_message"],
            "transport_error_message", max_len=300)
        if reason == "transport_error":
            if error_class is None or not _TRANSPORT_CLASS_RE \
                    .match(error_class):
                raise _corrupt(
                    "scrape result %s transport_error without "
                    "a bounded exception class (%r)"
                    % (article_id, error_class))
        elif error_class is not None \
                or error_message is not None:
            raise _corrupt(
                "scrape result %s reason %r carries transport "
                "detail %r/%r; detail is transport_error only"
                % (article_id, reason, error_class,
                   error_message))
    return dict(entry)


def _validate_scrape_results(obj, *, expected_date=None,
                             expected_run_id=None,
                             ranked_pool_ids=None,
                             triage_report=None,
                             expected_triage_report_key=None):
    """Strict scrape-results validation; returns the object.

    Entries must be exactly the ranked pool in rank order
    when the pool (or its triage report) is supplied, and
    the summary must recompute from the entries -- a tampered
    or drifted count is corruption, never a smaller scrape.
    """
    if not isinstance(obj, dict) \
            or set(obj) != _SCRAPE_RESULTS_KEYS:
        raise _corrupt(
            "scrape results keys %r are not exactly %s"
            % (sorted(obj) if isinstance(obj, dict) else obj,
               sorted(_SCRAPE_RESULTS_KEYS)))
    if obj["schema"] not in (SCRAPE_RESULTS_SCHEMA,
                             SCRAPE_RESULTS_SCHEMA_V1):
        raise _corrupt(
            "scrape results schema %r is not %r or legacy %r"
            % (obj["schema"], SCRAPE_RESULTS_SCHEMA,
               SCRAPE_RESULTS_SCHEMA_V1))
    run_id = _check_run_id(obj["run_id"])
    date_str = _check_date(obj["date"])
    if expected_run_id is not None and run_id != expected_run_id:
        raise _corrupt(
            "scrape results run_id %r does not match expected %r"
            % (run_id, expected_run_id))
    if expected_date is not None and date_str != expected_date:
        raise _corrupt(
            "scrape results date %r does not match expected %r"
            % (date_str, expected_date))
    _check_manifest_key(obj["manifest_key"], run_id=run_id,
                        date_str=date_str)
    version = obj["partition_version"]
    if isinstance(version, bool) or not isinstance(version, int) \
            or version < 0:
        raise _corrupt(
            "scrape results partition_version %r is not a "
            "non-negative int" % (version,))
    if obj["scrape_results_key"] != scrape_results_key(
            date_str, run_id, version):
        raise _corrupt(
            "scrape results key %r does not name date %s run "
            "%s partition %d" % (obj["scrape_results_key"],
                                 date_str, run_id, version))
    report_key = obj["triage_report_key"]
    key_run, key_version = parse_triage_report_key(
        report_key, date_str=date_str)
    if key_run != run_id or key_version != version:
        raise _corrupt(
            "scrape results triage_report_key %r does not pair "
            "with run %s partition %d"
            % (report_key, run_id, version))
    if expected_triage_report_key is not None \
            and report_key != expected_triage_report_key:
        raise _corrupt(
            "scrape results triage_report_key %r is not the "
            "standing report %r"
            % (report_key, expected_triage_report_key))
    if triage_report is not None:
        if triage_report.get("run_id") != run_id \
                or triage_report.get("date") != date_str \
                or triage_report.get("manifest_key") \
                != obj["manifest_key"] \
                or triage_report.get("scrape_results_key") \
                != obj["scrape_results_key"]:
            raise _corrupt(
                "scrape results %r do not pair with triage "
                "report run %r date %r manifest %r key %r"
                % (obj["scrape_results_key"],
                   triage_report.get("run_id"),
                   triage_report.get("date"),
                   triage_report.get("manifest_key"),
                   triage_report.get("scrape_results_key")))
        if ranked_pool_ids is None:
            ranked_pool_ids = triage_report["ranked_pool_ids"]
    if not isinstance(obj["results"], list):
        raise _corrupt("scrape results results is not a list")
    if len(obj["results"]) > 24:
        raise _corrupt(
            "scrape results has %d entries, over the ruled "
            "pool cap 24" % len(obj["results"]))
    entries = [_validate_scrape_entry(
                   entry, position, schema=obj["schema"])
               for position, entry in enumerate(obj["results"])]
    if ranked_pool_ids is not None and [
            e["article_id"] for e in entries] \
            != list(ranked_pool_ids):
        raise _corrupt(
            "scrape result IDs %s are not exactly the ranked "
            "pool %s in rank order"
            % ([e["article_id"] for e in entries],
               list(ranked_pool_ids)))
    summary = obj["summary"]
    if not isinstance(summary, dict) \
            or set(summary) != _SCRAPE_SUMMARY_KEYS:
        raise _corrupt(
            "scrape results summary keys %r are not exactly %s"
            % (sorted(summary) if isinstance(summary, dict)
               else summary, sorted(_SCRAPE_SUMMARY_KEYS)))
    target = summary["target_scraped"]
    if target is not None and (
            isinstance(target, bool)
            or not isinstance(target, int) or target < 1):
        raise _corrupt(
            "scrape results target_scraped %r is not a "
            "positive int or null" % (target,))
    if summary["stop_reason"] not in _SCRAPE_STOP_REASONS:
        raise _corrupt(
            "scrape results stop_reason %r is not one of %s"
            % (summary["stop_reason"],
               sorted(_SCRAPE_STOP_REASONS)))
    expected_summary = _scrape_summary(
        entries, target_scraped=target,
        stop_reason=summary["stop_reason"])
    if summary != expected_summary:
        raise _corrupt(
            "scrape results summary %r does not recompute "
            "from its entries (%r)"
            % (summary, expected_summary))
    return dict(obj, results=entries)


def serialize_scrape_results(obj):
    """Canonical bytes for the results Put (sorted keys)."""
    validated = _validate_scrape_results(obj)
    return (json.dumps(validated, sort_keys=True,
                       separators=(",", ":")) + "\n") \
        .encode("utf-8")


def parse_scrape_results(payload, *, expected_date=None,
                         expected_run_id=None,
                         ranked_pool_ids=None,
                         triage_report=None,
                         expected_triage_report_key=None):
    """Parse + strictly validate a stored scrape-results
    object. Any corruption raises ``decision_index_corrupt``
    named; close/repair must never trust an unvalidated
    scrape record."""
    if isinstance(payload, (bytes, bytearray)):
        try:
            payload = payload.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise _corrupt("scrape results is not UTF-8: %s" % exc)
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError as exc:
            raise _corrupt("scrape results is not JSON: %s" % exc)
    return _validate_scrape_results(
        payload, expected_date=expected_date,
        expected_run_id=expected_run_id,
        ranked_pool_ids=ranked_pool_ids,
        triage_report=triage_report,
        expected_triage_report_key=expected_triage_report_key)


def _check_manifest_key(value, *, run_id, date_str=None):
    if not isinstance(value, str):
        raise _corrupt("manifest_key %r is not a string" % (value,))
    match = _MANIFEST_KEY_RE.match(value)
    if not match or ".." in value:
        raise _corrupt(
            "manifest_key %r is not "
            "manifests/<compact-ts>-<run-id>.json" % (value,))
    compact, key_run_id = match.groups()
    if key_run_id != run_id:
        raise _corrupt(
            "manifest_key %r names run %r, not %r"
            % (value, key_run_id, run_id))
    try:
        datetime.strptime(compact, "%Y%m%dT%H%M%SZ")
    except ValueError:
        raise _corrupt(
            "manifest_key %r carries an unparseable compact "
            "timestamp" % (value,))
    if date_str is not None \
            and compact[:8] != date_str.replace("-", ""):
        raise _corrupt(
            "manifest_key %r is not filed under date partition %s"
            % (value, date_str))
    return value


def _parse_generated_at(value):
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, str):
        try:
            moment = datetime.fromisoformat(
                value.replace("Z", "+00:00"))
        except ValueError:
            raise _corrupt("generated_at %r is not ISO-8601"
                           % (value,))
    else:
        raise _corrupt("generated_at %r is not a timestamp"
                       % (value,))
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise _corrupt(
            "generated_at %r is naive; index timestamps are UTC"
            % (value,))
    return moment.astimezone(timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def _validate_triple(entry, label="entry"):
    if not isinstance(entry, (list, tuple)) or len(entry) != 3:
        raise _corrupt(
            "%s %r is not a [record_id, content_hash, kind] triple"
            % (label, entry))
    record_id, content_hash, kind = entry
    return [_check_record_id(record_id),
            _check_content_hash(content_hash),
            _check_kind(kind)]


def _validate_run(run, *, date_str=None, manifest_record_count=None):
    """One run object, normalized (entries sorted, counts footed)."""
    if not isinstance(run, dict):
        raise _corrupt("run %r is not an object" % (run,))
    if set(run) not in (_RUN_KEYS, _RUN_KEYS_LEGACY):
        raise _corrupt(
            "run keys %s are not exactly %s (or legacy %s); "
            "unknown/missing fields in a derived cache are "
            "corruption, not extensibility"
            % (sorted(run), sorted(_RUN_KEYS),
               sorted(_RUN_KEYS_LEGACY)))
    run_id = _check_run_id(run["run_id"])
    manifest_key = _check_manifest_key(
        run["manifest_key"], run_id=run_id, date_str=date_str)
    already = _check_count(
        run["already_curated_count"], "already_curated_count")
    below_pool = _check_count(
        run.get("below_pool_count", 0), "below_pool_count")
    pool_undecided = _check_count(
        run.get("pool_undecided_count", 0),
        "pool_undecided_count")
    counts_in = run["counts"]
    if not isinstance(counts_in, dict) \
            or set(counts_in) not in (
                set(DECISION_KINDS),
                set(_LEGACY_DECISION_KINDS_V8),
                set(_LEGACY_DECISION_KINDS)):
        raise _corrupt(
            "run %s counts keys %r are not exactly the decision "
            "kinds %s (or legacy %s / %s)" % (run_id,
                          sorted(counts_in)
                          if isinstance(counts_in, dict) else counts_in,
                          list(DECISION_KINDS),
                          list(_LEGACY_DECISION_KINDS_V8),
                          list(_LEGACY_DECISION_KINDS)))
    counts = {kind: _check_count(counts_in.get(kind, 0),
                                  "counts[%s]" % kind)
              for kind in DECISION_KINDS}
    entries_in = run["entries"]
    if not isinstance(entries_in, list):
        raise _corrupt("run %s entries is not a list" % run_id)
    entries = []
    seen_ids = set()
    actual = {kind: 0 for kind in DECISION_KINDS}
    for entry in entries_in:
        triple = _validate_triple(entry, label="run %s entry" % run_id)
        if triple[0] in seen_ids:
            raise _corrupt(
                "run %s indexes record_id %s twice; exact-cover "
                "buckets are disjoint, so one run decides a record "
                "at most once" % (run_id, triple[0]))
        seen_ids.add(triple[0])
        actual[triple[2]] += 1
        entries.append(triple)
    if actual != counts:
        raise _corrupt(
            "run %s counts %s do not foot to its entries %s"
            % (run_id, counts, actual))
    if manifest_record_count is not None:
        _check_count(manifest_record_count, "manifest_record_count")
        if len(entries) + already + below_pool \
                + pool_undecided != manifest_record_count:
            raise _corrupt(
                "run %s does not foot to its manifest: %d entries "
                "+ %d already_curated_count + %d below_pool_count "
                "+ %d pool_undecided_count != %d manifest records"
                % (run_id, len(entries), already, below_pool,
                   pool_undecided, manifest_record_count))
    entries.sort(key=lambda t: (t[0], t[1], t[2]))
    return {
        "run_id": run_id,
        "manifest_key": manifest_key,
        "counts": counts,
        "already_curated_count": already,
        "below_pool_count": below_pool,
        "pool_undecided_count": pool_undecided,
        "entries": entries,
    }


def build_run_entry(*, run_id, manifest_key, entries,
                    already_curated_count, below_pool_count=0,
                    pool_undecided_count=0,
                    manifest_record_count=None, date_str=None):
    """A validated schema-v1 run object from decision triples.

    ``entries`` are the run's own decisions only -- headline
    rejects, briefs, body rejects, stale drops, failure-
    decided. ``already_curated`` records get
    no entries here (the prior run owns their kind attribution);
    below-pool and undecided-pool records likewise get no
    entries (undecided is not a decision -- maximize-passes
    close amendment); only their counts are recorded, and when
    the manifest count is known the footing is checked here.
    """
    if isinstance(entries, (str, bytes, dict)) or entries is None:
        raise _corrupt("entries must be an iterable of triples, "
                       "not %r" % (entries,))
    triples = [_validate_triple(e) for e in entries]
    counts = {kind: 0 for kind in DECISION_KINDS}
    for triple in triples:
        counts[triple[2]] += 1
    return _validate_run(
        {"run_id": run_id, "manifest_key": manifest_key,
         "counts": counts,
         "already_curated_count": already_curated_count,
         "below_pool_count": below_pool_count,
         "pool_undecided_count": pool_undecided_count,
         "entries": triples},
        date_str=date_str,
        manifest_record_count=manifest_record_count)


def _check_id_bucket(ids, label):
    if isinstance(ids, (str, bytes, dict)) or ids is None:
        raise _corrupt("%s must be an iterable of record_ids, "
                       "not %r" % (label, ids))
    checked = []
    seen = set()
    for record_id in ids:
        _check_record_id(record_id, label=label)
        if record_id in seen:
            raise _corrupt("%s lists record_id %s twice"
                           % (label, record_id))
        seen.add(record_id)
        checked.append(record_id)
    # Sorted, not caller order (#312 Data/QA nit): triage-report
    # buckets must serialize byte-identically for a same-run_id
    # repair regardless of submitted ID order.
    return sorted(checked)


def exact_cover_expected_vs_actual(manifest_record_ids, buckets):
    """Expected-vs-actual counts for one exact-cover check.

    ``buckets`` maps bucket name to its submitted record_ids.
    Expected is the manifest record count the buckets must
    partition; actual is each bucket's submitted count plus
    the unknown / overlap / missing tallies. Logged in the
    close report and named in every mismatch detail so a
    fail-closed close (cycle 3, Dec 31, 2026) shows the
    arithmetic gap at a glance, not only offender IDs.
    """
    manifest_set = set(manifest_record_ids)
    submitted = [rid for ids in buckets.values() for rid in ids]
    seen = set()
    overlap = set()
    for record_id in submitted:
        if record_id in seen:
            overlap.add(record_id)
        seen.add(record_id)
    return {
        "expected_manifest_records": len(manifest_set),
        "actual_bucket_counts": {
            name: len(ids) for name, ids in buckets.items()},
        "actual_submitted_total": len(submitted),
        "unknown_count": len(set(submitted) - manifest_set),
        "overlap_count": len(overlap),
        "missing_count": len(manifest_set - seen),
    }


def validate_exact_cover(*, manifest_record_ids, headline_reject_ids,
                         brief_ids, body_reject_ids,
                         already_curated_ids,
                         ranked_pool_ids=None, below_pool_ids=(),
                         stale_drop_ids=(),
                         failure_decided_ids=()):
    """The exact cover close/backfill must prove, ID-level.

    Maximize-passes amendment (Primary #prs
    ts 1798387779.071829 -- the close cover moves with the
    triage partition, never drifts from it): when
    ``ranked_pool_ids`` is given (triage-report/v2),

        headline_reject + brief + body_reject
        + already_curated + not_selected_below_pool
        + pool_undecided = manifest exactly,

    where pool_undecided = ranked_pool - brief - body_reject
    - failure_decided (unscraped remainder, non-EDGAR scrape
    failures, scraped-but-unbriefed: undecided, never
    indexed) and brief/body_reject must be subsets of the
    ranked pool -- a brief naming a below-pool or headline-
    reject ID fails even when counts foot. failure_decided
    (Data BLOCK on PR #429) is the selected-EDGAR pool subset
    whose required read failed terminally: it must sit inside
    the ranked pool, disjoint from brief/body_reject (a
    failure-decided item has no body record to decide), and
    it indexes under its own kind -- close must not require
    a brief/body_reject record for it. Below-pool and pool-
    undecided IDs are provably absent from the index entries
    this cover feeds. Without
    ``ranked_pool_ids`` (legacy v1 report) the pre-amendment
    four-bucket cover applies unchanged. Any overlap, unknown
    ID, or limbo record raises
    ``decision_index_exact_cover_mismatch`` naming offenders.
    """
    manifest_ids = _check_id_bucket(
        manifest_record_ids, "manifest record_ids")
    headline = _check_id_bucket(
        headline_reject_ids, "headline_reject_ids")
    brief = _check_id_bucket(brief_ids, "brief_ids")
    body = _check_id_bucket(body_reject_ids, "body_reject_ids")
    already = _check_id_bucket(
        already_curated_ids, "already_curated_ids")
    below = _check_id_bucket(
        below_pool_ids, "not_selected_below_pool_ids")
    stale_drop = _check_id_bucket(
        stale_drop_ids, "stale_drop_ids")
    failure_decided = _check_id_bucket(
        failure_decided_ids, "failure_decided_ids")
    if ranked_pool_ids is None:
        if below or failure_decided:
            raise DecisionIndexError(
                "decision_index_exact_cover_mismatch",
                "below-pool IDs %s / failure-decided IDs %s "
                "submitted without a ranked pool; the v2 "
                "cover needs the pool bucket"
                % (below, failure_decided))
        pool = sorted(set(brief) | set(body))
        undecided = []
    else:
        pool = _check_ranked_pool(ranked_pool_ids)
        decided = set(brief) | set(body)
        outside = sorted(decided - set(pool))
        if outside:
            raise DecisionIndexError(
                "decision_index_exact_cover_mismatch",
                "brief/body_reject IDs %s are outside the "
                "ranked pool; only pool members can be "
                "briefed or body-rejected, below-pool and "
                "headline-reject IDs are never decided here"
                % outside)
        failure_outside = sorted(
            set(failure_decided) - set(pool))
        if failure_outside:
            raise DecisionIndexError(
                "decision_index_exact_cover_mismatch",
                "failure-decided IDs %s are outside the "
                "ranked pool; only selected pool members "
                "can be failure-decided" % failure_outside)
        undecided = sorted(
            set(pool) - decided - set(failure_decided))
    buckets = {
        "headline_reject": headline,
        "brief": brief,
        "body_reject": body,
        "already_curated": already,
        "not_selected_below_pool": below,
        "pool_undecided": undecided,
        "stale_drop": stale_drop,
        "failure_decided": failure_decided,
    }
    manifest_set = set(manifest_ids)
    submitted = [rid for ids in buckets.values() for rid in ids]
    unknown = sorted(set(submitted) - manifest_set)
    seen = set()
    overlap = set()
    for record_id in submitted:
        if record_id in seen:
            overlap.add(record_id)
        seen.add(record_id)
    missing = sorted(manifest_set - seen)
    expected_vs_actual = exact_cover_expected_vs_actual(
        manifest_ids, buckets)
    if unknown or overlap or missing:
        raise DecisionIndexError(
            "decision_index_exact_cover_mismatch",
            "exact cover broken: expected %d manifest records, "
            "actual buckets %s (submitted total %d, unknown %d, "
            "overlap %d, missing %d); unknown=%s overlap=%s "
            "missing=%s; headline rejects + briefs + body "
            "rejects + already_curated + below-pool + "
            "pool-undecided + stale_drop + failure_decided "
            "must partition the manifest "
            "exactly, ID-level"
            % (expected_vs_actual["expected_manifest_records"],
               expected_vs_actual["actual_bucket_counts"],
               expected_vs_actual["actual_submitted_total"],
               expected_vs_actual["unknown_count"],
               expected_vs_actual["overlap_count"],
               expected_vs_actual["missing_count"],
               unknown, sorted(overlap), missing))
    return {
        "manifest_records": len(manifest_ids),
        "headline_reject": len(headline),
        "brief": len(brief),
        "body_reject": len(body),
        "already_curated": len(already),
        "ranked_pool": len(pool),
        "not_selected_below_pool": len(below),
        "pool_undecided": len(undecided),
        "stale_drop": len(stale_drop),
        "failure_decided": len(failure_decided),
        "expected_vs_actual": expected_vs_actual,
        "complete": True,
    }


def build_closed_run(*, run_id, manifest_key, manifest_records,
                     headline_reject_ids, brief_ids, body_reject_ids,
                     already_curated_ids, ranked_pool_ids=None,
                     below_pool_ids=(), date_str=None,
                     stale_drop_ids=(),
                     failure_decided_ids=()):
    """Run entry for a closing run, exact-cover verified.

    ``manifest_records`` is an iterable of (record_id,
    content_hash) pairs (or dicts with those keys) from the run's
    own manifest -- the hash join, lookup only. Entries are built
    for the decision buckets only (headline reject, brief,
    body reject, stale_drop, failure_decided);
    ``already_curated``,
    below-pool and pool-undecided contribute counts, never
    entries, so undecided records are provably absent from the
    index and resurface through normal dedupe. The result
    foots: entries + already_curated_count + below_pool_count
    + pool_undecided_count = manifest record count.
    """
    if isinstance(manifest_records, (str, bytes, dict)) \
            or manifest_records is None:
        raise _corrupt("manifest_records must be an iterable of "
                       "(record_id, content_hash) pairs")
    hashes = {}
    for record in manifest_records:
        if isinstance(record, dict):
            pair = (record.get("record_id"),
                    record.get("content_hash"))
        elif isinstance(record, (list, tuple)) and len(record) == 2:
            pair = tuple(record)
        else:
            raise _corrupt("manifest record %r is not a "
                           "(record_id, content_hash) pair"
                           % (record,))
        record_id = _check_record_id(pair[0], label="manifest record")
        if record_id in hashes:
            raise _corrupt("manifest lists record_id %s twice"
                           % record_id)
        hashes[record_id] = _check_content_hash(pair[1])
    cover = validate_exact_cover(
        manifest_record_ids=list(hashes),
        headline_reject_ids=headline_reject_ids,
        brief_ids=brief_ids,
        body_reject_ids=body_reject_ids,
        already_curated_ids=already_curated_ids,
        ranked_pool_ids=ranked_pool_ids,
        below_pool_ids=below_pool_ids,
        stale_drop_ids=stale_drop_ids,
        failure_decided_ids=failure_decided_ids)
    entries = []
    for kind, ids in (("headline_reject", headline_reject_ids),
                      ("brief", brief_ids),
                      ("body_reject", body_reject_ids),
                      ("stale_drop", stale_drop_ids),
                      ("failure_decided", failure_decided_ids)):
        for record_id in ids:
            entries.append([record_id, hashes[record_id], kind])
    return build_run_entry(
        run_id=run_id, manifest_key=manifest_key, entries=entries,
        already_curated_count=cover["already_curated"],
        below_pool_count=cover["not_selected_below_pool"],
        pool_undecided_count=cover["pool_undecided"],
        manifest_record_count=cover["manifest_records"],
        date_str=date_str)


def combine_decision_triples(index, pending_triples=()):
    """Union of indexed + pending triples, kind conflicts loud.

    Nit (d): kind-conflict validation applies to the combined
    index+pending set, not the index alone -- a pending folder
    deciding a pair under a different kind than the index holds
    is the same audit falsification as two indexed runs doing it.
    Exact duplicate pairs under the same kind collapse and are
    counted. Returns unique triples (sorted), the pair set as a
    sorted list for ``filter_already_curated``, counts by kind
    over unique triples, and the collapsed-duplicate count.
    """
    triples = []
    if index is not None:
        parsed = parse_index(index)
        for run in parsed["runs"]:
            triples.extend(run["entries"])
    if isinstance(pending_triples, (str, bytes, dict)) \
            or pending_triples is None:
        raise _corrupt("pending_triples must be an iterable of "
                       "triples, not %r" % (pending_triples,))
    for entry in pending_triples:
        triples.append(_validate_triple(entry, label="pending entry"))
    return _combine_triples(triples)


def _combine_triples(triples):
    """Union already-validated triples; kind conflict fails loud."""
    kind_by_pair = {}
    duplicates = 0
    for record_id, content_hash, kind in triples:
        pair = (record_id, content_hash)
        existing = kind_by_pair.get(pair)
        if existing is None:
            kind_by_pair[pair] = kind
        elif existing != kind:
            raise DecisionIndexError(
                "decision_index_kind_conflict",
                "record_id %s (%s) is decided as both %s and %s; "
                "kind attribution is audit data and silently "
                "picking one would falsify it"
                % (record_id, content_hash, existing, kind))
        else:
            duplicates += 1
    unique = sorted(
        [rid, chash, kind]
        for (rid, chash), kind in kind_by_pair.items())
    counts = {kind: 0 for kind in DECISION_KINDS}
    for triple in unique:
        counts[triple[2]] += 1
    return {
        "triples": unique,
        "pairs": [[rid, chash] for rid, chash, _kind in unique],
        "counts_by_kind": counts,
        "duplicate_pairs_collapsed": duplicates,
    }


def parse_index(payload, *, expected_date=None):
    """Parse + strictly validate a schema-v1 index object.

    ``payload`` is bytes, str, or an already-decoded dict.
    ``expected_date`` is the date from the key the object was read
    under; a mismatch is corruption (the wrong date's cache must
    never answer for this date). Returns the normalized index
    (runs sorted by run_id, entries sorted) -- a fresh dict, so
    callers cannot mutate the input through the result.
    """
    if isinstance(payload, (bytes, bytearray)):
        try:
            payload = bytes(payload).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise _corrupt("index object is not UTF-8: %s" % exc)
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError as exc:
            raise _corrupt("index object is not readable JSON: %s"
                           % exc)
    if not isinstance(payload, dict):
        raise _corrupt("index %r is not a JSON object" % (payload,))
    if set(payload) != _INDEX_KEYS:
        raise _corrupt(
            "index keys %s are not exactly %s"
            % (sorted(payload), sorted(_INDEX_KEYS)))
    if payload["schema"] != SCHEMA:
        raise _corrupt(
            "index schema %r is not %r; an unknown schema must "
            "never degrade into a smaller decided set"
            % (payload["schema"], SCHEMA))
    date_str = _check_date(payload["date"], label="index date")
    if expected_date is not None:
        _check_date(expected_date, label="expected_date")
        if date_str != expected_date:
            raise _corrupt(
                "index date %s does not match its key date %s"
                % (date_str, expected_date))
    generated_at = _parse_generated_at(payload["generated_at"])
    runs_in = payload["runs"]
    if not isinstance(runs_in, list):
        raise _corrupt("index runs is not a list")
    runs = []
    seen_run_ids = set()
    for run in runs_in:
        validated = _validate_run(run, date_str=date_str)
        if validated["run_id"] in seen_run_ids:
            raise _corrupt("index lists run_id %s twice"
                           % validated["run_id"])
        seen_run_ids.add(validated["run_id"])
        runs.append(validated)
    runs.sort(key=lambda r: r["run_id"])
    index = {"schema": SCHEMA, "date": date_str,
             "generated_at": generated_at, "runs": runs}
    # Kind conflicts across runs are corruption at parse time,
    # not something a later reader may trip over silently.
    _combine_triples(
        [entry for run in runs for entry in run["entries"]])
    return index


def build_index(*, date_str, generated_at, runs):
    """A validated schema-v1 index from run objects."""
    if isinstance(runs, (str, bytes, dict)) or runs is None:
        raise _corrupt("runs must be an iterable of run objects")
    return parse_index(
        {"schema": SCHEMA, "date": _check_date(date_str),
         "generated_at": _parse_generated_at(generated_at),
         "runs": list(runs)},
        expected_date=date_str)


def serialize_index(index):
    """Deterministic compact bytes for the index object.

    Compact separators are the size arithmetic in the design note
    (~1.6 MB at a full q15 date); sort_keys + the normalized
    run/entry order make re-serializing the same index
    byte-identical, which is what close idempotence compares.
    """
    parsed = parse_index(index)
    return (json.dumps(parsed, separators=(",", ":"),
                       sort_keys=True) + "\n").encode("utf-8")


def merge_run(index, *, date_str, generated_at, run):
    """Append one closed run to a date's index (pure).

    ``index`` is the existing index (dict/bytes/str) or None when
    absent -- creating it is the caller's first-close decision
    (design note section 3: only when every other listed folder
    is young pending; that listing check is the close dispatch's,
    slice 2b). Returns ``(new_index, report)``. Re-merging the
    identical run is an idempotent no-op returning the index
    unchanged; the same run_id with different entries fails loud
    ``decision_index_disagreement``, never overwrites; a kind
    conflict with an existing run fails loud before any merge.
    """
    _check_date(date_str)
    validated_run = _validate_run(run, date_str=date_str)
    if index is None:
        created = build_index(date_str=date_str,
                              generated_at=generated_at,
                              runs=[validated_run])
        return created, {"outcome": "created",
                         "run_id": validated_run["run_id"],
                         "runs": 1}
    parsed = parse_index(index, expected_date=date_str)
    for existing in parsed["runs"]:
        if existing["run_id"] == validated_run["run_id"]:
            if existing == validated_run:
                return parsed, {"outcome": "idempotent_noop",
                                "run_id": validated_run["run_id"],
                                "runs": len(parsed["runs"])}
            raise DecisionIndexError(
                "decision_index_disagreement",
                "run %s is already indexed with different entries; "
                "refusing to overwrite indexed decisions"
                % validated_run["run_id"])
    # Kind-conflict check on the would-be combined set, before
    # the merged index exists anywhere.
    combine_decision_triples(
        parsed, pending_triples=validated_run["entries"])
    merged = build_index(
        date_str=date_str, generated_at=generated_at,
        runs=parsed["runs"] + [validated_run])
    return merged, {"outcome": "appended",
                    "run_id": validated_run["run_id"],
                    "runs": len(merged["runs"])}


def pending_run_age_seconds(listing_objects, *, now, run_id=None):
    """Age of a pending folder from its listing objects.

    Age provenance (module docstring): ``listing_objects`` are
    R2-adapter listing objects for the one run folder, each
    ``{"key", "last_modified": aware datetime, ...}``; age is
    ``now`` minus the earliest ``last_modified``. An empty
    listing, or any object missing ``last_modified``, raises
    ``decision_index_pending_age_missing`` -- never default-young
    (a folder of unknown age treated as young would keep an
    abandoned run pending forever). A naive or future
    ``last_modified`` raises ``decision_index_pending_age_invalid``.
    Either is a named fail of the whole dedupe tick (ruling
    item 3); the caller must not decide that tick.
    """
    label = "pending run %s" % run_id if run_id else "pending run"
    if not isinstance(now, datetime) or now.tzinfo is None \
            or now.utcoffset() is None:
        raise DecisionIndexError(
            "decision_index_pending_age_invalid",
            "%s age needs an aware 'now', got %r" % (label, now))
    if isinstance(listing_objects, (str, bytes, dict)) \
            or listing_objects is None:
        raise DecisionIndexError(
            "decision_index_pending_age_missing",
            "%s has no listing objects to age from (%s contract); "
            "failing the whole dedupe tick rather than defaulting "
            "young" % (label, AGE_PROVENANCE))
    objects = list(listing_objects)
    if not objects:
        raise DecisionIndexError(
            "decision_index_pending_age_missing",
            "%s listing is empty; no last_modified to age from "
            "(%s contract); failing the whole dedupe tick rather "
            "than defaulting young" % (label, AGE_PROVENANCE))
    earliest = None
    for obj in objects:
        if not isinstance(obj, dict) \
                or obj.get("last_modified") is None:
            raise DecisionIndexError(
                "decision_index_pending_age_missing",
                "%s listing object %r carries no last_modified "
                "(%s contract); failing the whole dedupe tick "
                "rather than defaulting young"
                % (label, obj.get("key") if isinstance(obj, dict)
                   else obj, AGE_PROVENANCE))
        modified = obj["last_modified"]
        if not isinstance(modified, datetime) \
                or modified.tzinfo is None \
                or modified.utcoffset() is None:
            raise DecisionIndexError(
                "decision_index_pending_age_invalid",
                "%s listing object %r last_modified %r is not an "
                "aware datetime (%s contract)"
                % (label, obj.get("key"), modified, AGE_PROVENANCE))
        if earliest is None or modified < earliest:
            earliest = modified
    age = (now - earliest).total_seconds()
    if age < 0:
        raise DecisionIndexError(
            "decision_index_pending_age_invalid",
            "%s earliest last_modified %s is in the future "
            "relative to now %s; refusing to read clock skew as "
            "young" % (label, earliest.isoformat(),
                       now.isoformat()))
    return age


def classify_index_date(*, date_str, index, listed_runs, now,
                        tolerant=False):
    """Partition one date's listed folders: indexed vs pending.

    ``listed_runs`` is what the slice-4 listing proved, one dict
    per run folder: ``{"run_id", "objects" (R2-adapter listing
    objects for the folder, the age source), "brief_ids",
    "body_reject_ids"}`` -- brief/body-reject IDs from the listing
    keys, required (possibly empty) so the cross-check below can
    never be silently skipped. ``index`` is the parsed index,
    raw payload, or None when the index object is absent.

    Returns the classification report for the dispatch:
    ``state`` is ``empty`` (no folders; the listing proves
    emptiness), ``indexed`` (every folder indexed), or
    ``decision_index_pending`` (young unindexed folders whose
    decisions still count, read folder-by-folder by the caller).
    Raises, distinctly: ``decision_index_missing`` (folders
    listed, index absent, any folder past the pending bound --
    a missing index never reads as "nothing curated yet"),
    ``decision_index_pending_expired`` (index present, a pending
    folder past the bound), ``decision_index_disagreement``
    (indexed run no longer listed, or listing brief/body-reject
    keys disagreeing), and the pending-age reasons -- unless
    ``tolerant`` (Ben Dec 30, 2026: curation is agent-based, so
    missing/malformed indexes will recur and dedupe must adapt
    rather than fail closed): then each such run is dropped
    from filtration and returned in ``gap_runs`` loud and
    counted (``{run_id, reason, detail}``), surviving indexed
    and young-pending runs classify normally, and ``state`` is
    ``decision_index_gap`` when gaps are all that remains.
    Strict mode is unchanged for repair/close callers.
    """
    _check_date(date_str)
    parsed = None
    if index is not None:
        parsed = parse_index(index, expected_date=date_str)
    if isinstance(listed_runs, (str, bytes, dict)) \
            or listed_runs is None:
        raise _corrupt("listed_runs must be an iterable of folder "
                       "dicts, not %r" % (listed_runs,))
    folders = {}
    for folder in listed_runs:
        if not isinstance(folder, dict):
            raise _corrupt("listed run %r is not an object"
                           % (folder,))
        for field in ("run_id", "objects", "brief_ids",
                      "body_reject_ids"):
            if field not in folder:
                raise _corrupt(
                    "listed run %r lacks %r; the classification "
                    "cross-checks must not be silently skipped"
                    % (folder.get("run_id"), field))
        run_id = _check_run_id(folder["run_id"])
        if run_id in folders:
            raise _corrupt("run folder %s listed twice" % run_id)
        prefix = "curated/%s/%s/" % (date_str, run_id)
        objects = folder["objects"]
        if isinstance(objects, (list, tuple)):
            for obj in objects:
                if isinstance(obj, dict) \
                        and isinstance(obj.get("key"), str) \
                        and not obj["key"].startswith(prefix):
                    raise DecisionIndexError(
                        "decision_index_disagreement",
                        "listing object %r is not in run folder %s; "
                        "the adapter mixed folders"
                        % (obj["key"], prefix))
        folders[run_id] = {
            "objects": objects,
            "brief_ids": _check_id_bucket(
                folder["brief_ids"], "brief_ids"),
            "body_reject_ids": _check_id_bucket(
                folder["body_reject_ids"], "body_reject_ids"),
        }
    indexed = {}
    if parsed is not None:
        indexed = {run["run_id"]: run for run in parsed["runs"]}
    # Cross-check before trusting the index (design note s4):
    # every indexed run still listed, and the listing's
    # brief/body-reject keys match the index entries of those
    # kinds. Headline rejects are the sampled part -- the listing
    # cannot check them, reconciliation does.
    gap_runs = []

    def _gap_or_raise(run_id, reason, detail):
        if not tolerant:
            raise DecisionIndexError(reason, detail)
        gap_runs.append({"run_id": run_id, "reason": reason,
                         "detail": detail})

    for run_id, run in sorted(list(indexed.items())):
        if run_id not in folders:
            _gap_or_raise(
                run_id, "decision_index_disagreement",
                "indexed run %s is no longer listed under "
                "curated/%s/; the index and the folders disagree"
                % (run_id, date_str))
            del indexed[run_id]
            continue
        for kind, field in (("brief", "brief_ids"),
                            ("body_reject", "body_reject_ids")):
            indexed_ids = {t[0] for t in run["entries"]
                           if t[2] == kind}
            listed_ids = set(folders[run_id][field])
            if indexed_ids != listed_ids:
                _gap_or_raise(
                    run_id, "decision_index_disagreement",
                    "run %s %s keys in the listing %s disagree "
                    "with the index %s"
                    % (run_id, kind, sorted(listed_ids),
                       sorted(indexed_ids)))
                del indexed[run_id]
                break
    gapped_ids = {g["run_id"] for g in gap_runs}
    pending = []
    for run_id in sorted(set(folders) - set(indexed)
                         - gapped_ids):
        try:
            age = pending_run_age_seconds(
                folders[run_id]["objects"], now=now,
                run_id=run_id)
        except DecisionIndexError as exc:
            _gap_or_raise(run_id, exc.reason, exc.detail)
            continue
        pending.append({
            "run_id": run_id,
            "age_seconds": age,
            "age_bound_seconds": PENDING_AGE_BOUND_SECONDS,
            "within_bound": age <= PENDING_AGE_BOUND_SECONDS,
        })
    expired = [p["run_id"] for p in pending
               if not p["within_bound"]]
    if expired and parsed is None:
        if not tolerant:
            raise DecisionIndexError(
                "decision_index_missing",
                "run folders %s are listed for %s past the %ds "
                "pending bound but no index object exists; a "
                "missing index must never read as nothing "
                "curated yet -- repair is backfill, not a "
                "fallback to folder reads"
                % (expired, date_str,
                   PENDING_AGE_BOUND_SECONDS))
        for run_id in expired:
            gap_runs.append({
                "run_id": run_id,
                "reason": "decision_index_missing",
                "detail": "run folder %s is listed for %s past "
                          "the %ds pending bound but no index "
                          "object exists; dropped from "
                          "filtration, repair is backfill"
                          % (run_id, date_str,
                             PENDING_AGE_BOUND_SECONDS)})
    elif expired:
        if not tolerant:
            raise DecisionIndexError(
                "decision_index_pending_expired",
                "pending run(s) %s for %s are past the %ds "
                "pending bound; treated as abandoned until "
                "Data closes them or backfill re-derives the "
                "date" % (expired, date_str,
                          PENDING_AGE_BOUND_SECONDS))
        for run_id in expired:
            gap_runs.append({
                "run_id": run_id,
                "reason": "decision_index_pending_expired",
                "detail": "pending run %s for %s is past the "
                          "%ds pending bound; dropped from "
                          "filtration until Data closes it or "
                          "backfill re-derives the date"
                          % (run_id, date_str,
                             PENDING_AGE_BOUND_SECONDS)})
    if expired:
        pending = [p for p in pending if p["within_bound"]]
    gap_runs.sort(key=lambda g: g["run_id"])
    if not folders and not gap_runs:
        state = "empty"
    elif pending:
        state = "decision_index_pending"
    elif indexed:
        state = "indexed"
    elif gap_runs:
        state = "decision_index_gap"
    else:
        state = "empty"
    return {
        "date": date_str,
        "state": state,
        "index_present": parsed is not None,
        "indexed_run_ids": sorted(indexed),
        "pending_runs": pending,
        "gap_runs": gap_runs,
        "age_bound_seconds": PENDING_AGE_BOUND_SECONDS,
        "age_provenance": AGE_PROVENANCE,
    }


def probabilistic_sample_runs(*, date_str, dispatch_id, run_ids,
                              sample_size=SAMPLE_RUNS_PER_DATE):
    """Deterministic probabilistic sample of indexed runs.

    Seed = sha256 over date + dispatch id (ruling item 6); runs
    are ranked by sha256(seed, run_id) and the lowest
    ``sample_size`` are sampled (all of them if fewer exist).
    No persisted state, so this is probabilistic sampling, not
    guaranteed rotation -- the same run can be sampled on
    consecutive dispatches and another skipped; the report
    fields returned here (seed + sampled run_ids) are what the
    dispatch records so the sample is reproducible after the
    fact. Hash ranking, not ``random``, so the sample does not
    depend on a Python version's sampling algorithm.
    """
    _check_date(date_str)
    if isinstance(dispatch_id, bool) \
            or not isinstance(dispatch_id, (str, int)) \
            or not str(dispatch_id).strip():
        raise _corrupt("dispatch_id %r cannot seed a sample"
                       % (dispatch_id,))
    dispatch_id = str(dispatch_id)
    if isinstance(sample_size, bool) \
            or not isinstance(sample_size, int) or sample_size < 1:
        raise _corrupt("sample_size %r is not a positive int"
                       % (sample_size,))
    if isinstance(run_ids, (str, bytes, dict)) or run_ids is None:
        raise _corrupt("run_ids must be an iterable of run_ids")
    candidates = []
    seen = set()
    for run_id in run_ids:
        _check_run_id(run_id)
        if run_id in seen:
            raise _corrupt("run_id %s listed twice for sampling"
                           % run_id)
        seen.add(run_id)
        candidates.append(run_id)
    seed = hashlib.sha256(
        ("decision-index-sample/v1\x00%s\x00%s"
         % (date_str, dispatch_id)).encode("utf-8")).hexdigest()
    ranked = sorted(
        candidates,
        key=lambda rid: hashlib.sha256(
            ("%s\x00%s" % (seed, rid)).encode("utf-8")).hexdigest())
    sampled = sorted(ranked[:sample_size])
    return {
        "sampling": "probabilistic",
        "guaranteed_rotation": False,
        "seed": seed,
        "date": date_str,
        "dispatch_id": dispatch_id,
        "sample_size": sample_size,
        "candidate_runs": len(candidates),
        "sampled_run_ids": sampled,
    }


def _check_projection_count(value, label):
    if isinstance(value, bool) or not isinstance(value, int) \
            or value < 0:
        raise _corrupt("%s %r is not a non-negative int"
                       % (label, value))
    return value


def project_class_b_reads(*, dates=LOOKBACK_DATES,
                          sampled_runs_per_date=SAMPLE_RUNS_PER_DATE,
                          pending_runs=0,
                          pending_absent_log_report_reads=0,
                          sampled_absent_log_report_reads=0,
                          current_manifest_reads=1):
    """Class B read projection for one dedupe dispatch (nit (a)).

    Steady state (defaults): 4 index objects + 1 current manifest
    + 4 sampled runs/date x 4 dates x (log + manifest) = **37**.
    Each pending run adds log + manifest (2), plus the +1
    triage-report read when its reject log is absent and the
    zero rule needs the report to prove zero headline rejects --
    one pending worst case **40**, not the stale pre-nit 39.
    Each sampled run with an absent log likewise adds its +1
    report read -- sampled worst case 37 + 16 = **53**, and
    the combined worst case (one absent-log pending run plus
    the sampled worst case) is 53 + 3 = **56**. Report
    reads are explicit parameters, bounded by the runs they
    belong to, so a projection cannot quietly omit or invent
    them. Listing pages are Class A and not counted here.
    """
    dates = _check_projection_count(dates, "dates")
    sampled_runs_per_date = _check_projection_count(
        sampled_runs_per_date, "sampled_runs_per_date")
    pending_runs = _check_projection_count(
        pending_runs, "pending_runs")
    pending_reports = _check_projection_count(
        pending_absent_log_report_reads,
        "pending_absent_log_report_reads")
    sampled_reports = _check_projection_count(
        sampled_absent_log_report_reads,
        "sampled_absent_log_report_reads")
    current_manifest_reads = _check_projection_count(
        current_manifest_reads, "current_manifest_reads")
    if dates < 1:
        raise _corrupt("dates must be at least 1")
    if pending_reports > pending_runs:
        raise _corrupt(
            "pending_absent_log_report_reads %d exceeds pending "
            "runs %d" % (pending_reports, pending_runs))
    sampled_runs = dates * sampled_runs_per_date
    if sampled_reports > sampled_runs:
        raise _corrupt(
            "sampled_absent_log_report_reads %d exceeds sampled "
            "runs %d" % (sampled_reports, sampled_runs))
    breakdown = {
        "index_reads": dates,
        "current_manifest_reads": current_manifest_reads,
        "sampled_reconciliation_reads": sampled_runs * 2,
        "sampled_absent_log_report_reads": sampled_reports,
        "pending_reads": pending_runs * 2,
        "pending_absent_log_report_reads": pending_reports,
    }
    breakdown["total_class_b_reads"] = sum(breakdown.values())
    return breakdown


def cap_projection_scenarios():
    """The four pinned q15 numbers, from the projection helper.

    37 steady / 40 one pending (worst, incl. its triage-report
    read) / 53 sampled worst (every sampled log absent, 16
    report reads) / 56 combined worst (one absent-log pending
    run coinciding with the sampled worst case, #344 nit 2;
    pending scales at 2-3 reads per folder). Tests and docs
    pin these, never stale 39.
    """
    return {
        "steady_state": project_class_b_reads(
        )["total_class_b_reads"],
        "one_pending_worst": project_class_b_reads(
            pending_runs=1,
            pending_absent_log_report_reads=1,
        )["total_class_b_reads"],
        "sampled_worst": project_class_b_reads(
            sampled_absent_log_report_reads=(
                LOOKBACK_DATES * SAMPLE_RUNS_PER_DATE),
        )["total_class_b_reads"],
        "combined_worst": project_class_b_reads(
            pending_runs=1,
            pending_absent_log_report_reads=1,
            sampled_absent_log_report_reads=(
                LOOKBACK_DATES * SAMPLE_RUNS_PER_DATE),
        )["total_class_b_reads"],
    }
