"""One ingest run: fetch -> parse -> dedupe -> normalize -> batch ->
manifest, dry-run by default.

The run is fail-closed throughout: with both write gates on, the
real R2 kill-switch flag is read before any fetch or Put, and a
tripped or unreadable flag aborts the run; a cap hit or counter
failure stops the run with zero further requests, and the 120-second in-run guard
aborts the tick. The writer is the null writer unless both write
gates are on (explicit write mode + PIPELINE_WRITES_ENABLED); the
report and manifest carry the writer's actual writes_attempted.

Known PR 1 limits (documented, not hidden): conditional-request state
and cross-run version linking are in-memory only, so a second run
re-fetches fresh and a version edit across runs is detected by a
record_id/content_hash mismatch in the manifests, not linked here.
Both land with scheduled runs (Phase 4).

One deliberate exception to fail-closed (Primary ruling, Dec 23
2026, after Google News throttled the single enabled feed with
HTTP 503/429 and reddened otherwise-healthy ticks): a throttled
source (http_429, or http_503 after the fetcher's bounded retries)
is a named, counted non-failure outcome -- throttled_skip in the
source report, throttled_sources in report and manifest -- the
tick exits green and other sources continue. It is never silent:
with the one enabled source throttled the report says records=0,
reason="throttled". 429 is never retried in-run (the next q15 tick
is the retry); every other failure still fails the run.

One containment, not an exception (Dec 27, 2026, first Alpaca
News shadow ticks after the #325 flip all failed http_401 and
aborted the tick before later sources): an Alpaca News auth
rejection (http_401/http_403; Finnhub joined the same
containment Dec 29, 2026 shadow enablement) in dry-run/shadow is contained to
that source -- a counted auth_failed source entry, a top-level
failure, auth_failed_sources in report and manifest -- and the
remaining sources still fetch, but the run outcome is still
failed and the tick still exits red. It is never a counted
non-failure like throttled_skip: rejected credentials are a
config failure for Ben to fix, and missing/blank/malformed env
still fails the whole run closed before any fetch
(missing_credentials). Write mode keeps the old behaviour: an
auth rejection raises before any write, so a write dispatch
never lands a partial-source manifest as if it were complete.

Per-source failure isolation (Ben Dec 30, 2026, via Data
#pipeline ts 1798697041.816579, after the 22:15 MST tick aborted
whole-tick on one source's feed_parse_error before later sources
fetched, with no source named in failures[]): a non-throttled
fetch failure or a feed parse failure is isolated to its source
-- a counted source_failed entry, the source id named in
top-level failures[] and in failed_sources (report and manifest)
-- and the tick continues with surviving sources, outcome success
when at least one enabled source fetched successfully. It is
never silent, and it is not forgiveness of a dead feed: the named
failure rides every tick until the feed recovers. If no enabled
source fetched successfully the tick still fails closed before
any batch or manifest (all-fail), preserving the single-source
broken-feed behaviour. The auth containment/fail-closed rules
above are unchanged, as is throttled_skip; config-shaped failures
(unknown_source_kind, missing credentials/contact, kill switch,
caps, runtime guard) still fail the whole run.

Bounded pagination (pagination.py; Primary ruling #pipeline
ts 1798513727.664059): EDGAR (start offset) and Alpaca News
(next_page_token) fetch extra pages newest-first until coverage
back to the prior tick's last_successful_fetch_ts is proven, the
registry max_pages cap (4) hits, or host spacing / tick deadline
/ write-cap headroom truncates -- counted in the source report's
pagination block, truncated=true, never an invented count and
never burst past host spacing. prior_missing fetches a single
page. Failure semantics are the single-page contract applied to
the whole page sequence: auth on any page is the contained
auth_failed outcome above, a mid-pagination throttle is
throttled_skip with partial pages discarded, a later-page parse
failure is the isolated source_failed outcome above (partial
pages discarded, never a complete fetch). The page token is in-memory only and is
redacted from failure details. Merging enables no source, no
cadence, and no write. (Phase 4 recurring writes went live
Dec 30, 2026 on Ben's go; this contract is unchanged by it.)

Storage acceptance (Dec 30, 2026, Primary queue #pipeline
ts 1798672093.592329): acceptance is the registry's
machine-readable storage_accepted flag, true only where Ben's
ruling covers the source (Dec 29, 2026 ruling) and absent =
not accepted. Dry-run/shadow fetches every enabled source
unchanged; write mode excludes an enabled source Ben has not
accepted -- not fetched, a counted skipped_storage_not_accepted
source entry, named in storage_excluded_sources in report and
manifest -- so a writes flip can never store an unaccepted
source because an operator missed a registry note. If every
enabled source is unaccepted, write mode refuses outright
(storage_not_accepted) before any fetch or claim.

Degraded-source delta (manifest_delta.py; Data ruling Dec 31,
2026): the manifest stores per-source records_contributed for
all sources plus degraded_sources entries with
delta_vs_last_successful against the most recent prior tick
where the source was not throttled/failed, the comparator
carried forward through consecutive throttles so one
prior-manifest read at ingest start suffices. A failed prior
read degrades to explicit named nulls, never 0 and never a
failed tick. Zero records (Jan 2, 2027): a source that
fetched ok but saw no items and contributed no records is
stamped zero_records, named in zero_record_sources (report
and manifest) and degraded with status zero_records -- the
Finnhub silent-zero shape; outcome stays success, and the
zero tick never becomes the last_successful comparator.
"""
import json
import os
import time
import urllib.parse
import uuid
from datetime import datetime, timezone

from .batcher import (
    batch_key,
    batch_records,
    build_manifest,
    manifest_key,
)
from .caps import (
    CLASS_A_PER_RUN,
    PUT_PER_RUN,
    RUNTIME_SECONDS,
    CapCounter,
    CapExceeded,
    CounterUnavailable,
    RuntimeGuard,
    RuntimeGuardExceeded,
)
from .fetcher import (
    FetchError,
    HostLimiter,
    UrllibTransport,
    fetch_feed,
    min_interval_seconds,
    update_conditional_state,
)
from .alpaca_news import parse_alpaca_news
from .finnhub import parse_finnhub_news
from .yahoo_watchlist import (WatchlistError, parse_watchlist)
from .yahoo_nexus import (NEXUS_CLIENT_HEADER, build_request_body,
                          merge_parse_results,
                          parse_yahoo_nexus_news)
from .cadence import (
    CADENCE_STATE_AUTHORITY,
    CadenceStateError,
    is_slow,
    record_attempt,
    skip_reason,
    validate_cadence_state,
)
from .cadence_experiment import DEFAULT_CONFIG as CADENCE_DEFAULT_CONFIG
from .cadence_experiment import CadenceExperimentError
from .cadence_runner import (
    apply_safety_attempt,
    attempt_outcome,
    new_safety_state,
    plan_tick,
    validate_runner_config,
)
from .edgar import apply_lookback, parse_atom
from .normalize import (
    build_normalized_record,
    build_raw_observation,
    require_source_id,
)
from .registry import (RegistryError, enabled_sources, feed_url,
                       storage_accepted)
from .pagination import (
    DEADLINE_RESERVE_SECONDS,
    PAGINATED_FAMILIES,
    PaginationTracker,
    decide_next_page,
    parse_item_ts,
    write_cap_headroom_ok,
)
from .seen_set import (
    build_tick_state,
    headline_hash,
    url_hash,
    validate_prior_report,
)
from .rss import (FEED_BODY_FAMILIES, FeedParseError,
                  parse_outlet_atom, parse_rss)
from .duplicate_guard import (
    DuplicateGuardError,
    check_and_claim,
    derive_window_key,
    validate_window_key,
)
from .manifest_delta import (
    degraded_sources as build_degraded_sources,
    fetch_prior_manifest,
    is_zero_records,
    source_records as build_source_records,
)
from .writer import (
    R2WriteError,
    WritePathUnavailable,
    make_kill_switch_guard,
    make_r2_store,
    make_writer,
)

# Fetch reasons that mean "the host is throttling us", not "the
# feed is broken": a counted non-failure (see module docstring).
THROTTLED_REASONS = ("http_429", "http_503")

# Alpaca News auth rejection: contained per-source in dry-run
# only, run still failed (see module docstring).
AUTH_FAILURE_REASONS = ("http_401", "http_403")


class _RunFailed(Exception):
    """The run failed; .reason names the failure for the report."""

    def __init__(self, reason, detail=None,
                 already_recorded=False):
        super().__init__(reason)
        self.reason = reason
        self.detail = detail
        # True when failures[] already carries the named
        # per-source entries (all-fail isolation), so the report
        # handler must not append a duplicate summary failure.
        self.already_recorded = already_recorded


def _require_aware(moment, label):
    """Reject naive datetimes; never assume UTC (Data nit on PR
    #277). astimezone() reads a naive value as system-local, so a
    naive Vancouver `now=` would silently bucket under a different
    UTC date than intended — exactly what the UTC partition pin
    exists to prevent. The failure must be loud."""
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError(
            "%s must be timezone-aware, got naive %r" % (label, moment))
    return moment


def _iso_z(moment):
    _require_aware(moment, "timestamp")
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _redact_token(text, token):
    """Failure detail with the page token removed.

    fetch_feed error messages name the URL, and an Alpaca page
    URL carries page_token; the token must never enter a
    report, manifest, or log. Redact raw and URL-quoted forms.
    """
    if not token:
        return text
    redacted = text.replace(token, "REDACTED")
    quoted = urllib.parse.quote_plus(token)
    if quoted != token:
        redacted = redacted.replace(quoted, "REDACTED")
    return redacted


def _pagination_plan(entry, prior_state, now):
    """(boundary, single_page_reason, max_pages) for one source.

    Boundary is the prior tick's last_successful_fetch_ts for
    this source from the validated prior report. Anything else
    -- prior_missing, source absent from the prior, malformed
    or future boundary -- is single-page with a named reason,
    never an unbounded backfill against an unknown boundary.
    """
    max_pages = entry.get("max_pages", 1)
    if not isinstance(max_pages, int) \
            or isinstance(max_pages, bool) or max_pages < 1:
        max_pages = 1
    max_pages = min(max_pages, 4)
    if not prior_state["ok"]:
        return None, "prior_missing_single_page", max_pages
    raw = prior_state["last_success"].get(entry["id"])
    if raw is None:
        return None, "no_boundary_single_page", max_pages
    boundary = parse_item_ts(raw)
    if boundary is None or boundary >= now:
        return None, "invalid_boundary_single_page", max_pages
    return boundary, None, max_pages


def _late_arrival_count(observations, *, family, boundary,
                        prior_ids):
    """Items at/before the boundary whose identity was not in
    the prior seen-set (Pipeline build note 1, #pipeline
    ts 1798514776.475819): late-indexed items the boundary stop
    rule would otherwise miss silently. The caller passes the
    post-lookback kept observations, so an EDGAR item dropped
    as dropped_stale on a >72h-gap tick is counted there only,
    never double-counted here (Data nit on #351, #prs
    ts 1798519569.249399). Identity is the
    record_id the seen-set carries; a malformed link has no
    record_id and is already a counted terminal failure."""
    from .canonical import (
        InvalidUrlError,
        canonicalize_url,
        record_id,
    )
    count = 0
    for observation in observations:
        stamp = parse_item_ts(observation.pub_date_raw)
        if stamp is None or stamp > boundary:
            continue
        try:
            rid = record_id(
                family, observation.source_native_id,
                canonicalize_url(observation.link))
        except InvalidUrlError:
            continue
        if rid not in prior_ids:
            count += 1
    return count


def stamp_outlet_provenance(observations, entry):
    """Fill outlet name/url from the registry when items lack them.

    Outlet RSS items carry no <source> element (unlike Google News,
    where the item names its publisher), so without this the
    normalized provenance outlet_name would be blank for exactly the
    sources whose publisher identity is known by construction. An
    item-level <source> is never overwritten, and entries without
    registry outlet identity stamp nothing.
    """
    name = (entry.get("outlet_name") or "").strip()
    if not name:
        return observations
    url = (entry.get("outlet_url") or "").strip()
    for observation in observations:
        if not observation.source_name:
            observation.source_name = name
        if not observation.source_url:
            observation.source_url = url
    return observations


def apply_observations(prior_by_id, observations, *, source, feed_url,
                       fetched_at, registry_version, source_id):
    """Dedupe + version-link observations against prior records.

    Same identity + same content hash -> exact duplicate (counted,
    skipped). Same identity + changed hash -> new linked version. A
    malformed link is a terminal per-item failure with a reason, never
    a run-killing exception. Returns (records, duplicates,
    near_duplicate_hints, failures). Hints are evidence only and never
    suppress records.
    """
    # Upfront, even for an empty list (Data nit on PR #277): blank
    # attribution must never pass silently just because there was
    # nothing to stamp.
    require_source_id(source_id)
    from .canonical import (
        InvalidUrlError,
        canonicalize_url,
        content_hash,
        record_id,
    )

    records = []
    duplicates = 0
    failures = []
    for index, observation in enumerate(observations):
        try:
            canonical_url = canonicalize_url(observation.link)
        except InvalidUrlError as exc:
            failures.append({
                "item_index": index,
                "reason": "malformed_link",
                "detail": str(exc),
                # Structured retention (PR 2): the verbatim link and
                # its registry attribution, not only a detail string.
                "raw_link": observation.link,
                "source_id": source_id,
                "guid": observation.guid,
                "terminal": True,
            })
            continue
        digest = content_hash(observation.title, observation.description)
        rid = record_id(source, observation.source_native_id,
                        canonical_url)
        prior = prior_by_id.get(rid)
        if prior is not None and prior["content_hash"] == digest:
            duplicates += 1
            continue
        if prior is not None:
            version = prior["version"] + 1
            previous = {"content_hash": prior["content_hash"],
                        "fetched_at": prior["fetched_at"]}
        else:
            version = 1
            previous = None
        record = build_normalized_record(
            observation, source=source, feed_url=feed_url,
            fetched_at=fetched_at, registry_version=registry_version,
            version=version, previous_version=previous,
            source_id=source_id)
        records.append(record)
        prior_by_id[rid] = record
    hints = []
    by_hash = {}
    for record in records:
        by_hash.setdefault(record["content_hash"], []).append(
            record["record_id"])
    for digest in sorted(by_hash):
        record_ids = sorted(set(by_hash[digest]))
        if len(record_ids) > 1:
            hints.append({"type": "shared_content_hash",
                          "content_hash": digest,
                          "record_ids": record_ids})
    return records, duplicates, hints, failures


def run_ingest(*, registry, transport=None, store=None, mode="dry-run",
               writes_enabled=False, now=None, run_id=None,
               sleep=time.sleep, conditional_state=None,
               deadline_seconds=RUNTIME_SECONDS, caps=None, clock=None,
               monotonic=None,
               environ=None, cadence_state=None, r2_transport=None,
               r2_clock=None, window_key=None, force_window=False,
               claim_store=None, cadence_config=None,
               cadence_safety_state=None, prior_report=None,
               prior_missing_reason=None, github_run_id=None,
               github_run_attempt=None):
    """Run one ingest tick; return the run report dict.

    `now` pins the run start (tests, replay); `monotonic` is the
    fake-clock seam for the runtime guard + host pacing (tests);
    `clock` supplies the
    real finish time so finished_at is when the run actually ended,
    never a copy of started_at. `cadence_state` is the caller-held
    last-attempt state (cadence.py): None means no cross-run state
    is available, so sources slower than the tick fail closed
    (skipped, recorded); a dict is enforced and updated in place,
    attempts-counting, dry-run attempts included. ``store`` is a
    test seam for the kill-switch check; production (store=None)
    uses the gated real R2 guard when both write gates are on and
    a null guard otherwise. ``r2_transport``/``r2_clock`` are the
    matching offline test seams for the guard and writer, which
    share this run's CapCounter. ``cadence_config`` is the
    dormant cadence-comparison runner config (cadence_runner.py):
    None means cadence_experiment.DEFAULT_CONFIG, which is None
    (no experiment) until a Primary go on a pinned schedule lands
    in a reviewed change; the workflow supplies neither a config
    nor safety state, so merging the runner enables nothing.
    ``cadence_safety_state`` is the caller-held per-feed
    safety-stop state, updated in place and carried back in the
    report labelled non-authoritative-across-runs.
    ``prior_report`` is the previous tick's report fetched from
    its Actions artifact (seen_set.py; Primary locked bars
    Dec 28, 2026): the report embeds identity
    (github_run_id/github_run_attempt/tick_ts), the bounded
    seen-set carried forward, and fresh_new counts (null with a
    named reason when the prior is missing/partial -- never
    all-new). Report-only: the manifest/R2 surface is unchanged.
    """
    raw_clock = clock or (lambda: datetime.now(timezone.utc))

    def clock():
        return _require_aware(raw_clock(), "clock()")

    # Validate both time inputs before any fetch or write: `now`
    # directly, and `clock` with one probe call (a clock is a pure
    # time source), so a naive finish time cannot surface only at
    # manifest time, after work is done.
    if now is not None:
        _require_aware(now, "now")
    clock()
    # Date partitions bucket by UTC day, intentionally (Data pin on
    # the Phase 1 exit gate): a Dec 21 evening run in Vancouver
    # lands under raw/<Dec 22 UTC>/. Convert before deriving the
    # partition/run-id stamps so a non-UTC `now` cannot bucket by
    # local day.
    now = (now or clock()).astimezone(timezone.utc)
    started_at = _iso_z(now)
    compact = now.strftime("%Y%m%dT%H%M%SZ")
    date_str = now.strftime("%Y-%m-%d")
    run_id = run_id or "%s-%s" % (compact, uuid.uuid4().hex[:8])
    caps = caps or CapCounter()
    # Duplicate-guard window: validate/derive before any
    # fetch, store read, or Put. An invalid manual window_key
    # fails the run named, with zero requests.
    duplicate_guard = None
    window_key_error = None
    try:
        if not isinstance(force_window, bool):
            raise DuplicateGuardError(
                "invalid_window_key",
                "force_window must be a bool, got %r"
                % (force_window,))
        if window_key is not None:
            window_key = validate_window_key(window_key)
            # An explicit key for a different slot than now
            # (old-window retry, or a second seat picking
            # another slot) bypasses the duplicate check for
            # the current window, so it is only allowed as a
            # recorded force -- never a silent bypass.
            if window_key != derive_window_key(now) \
                    and not force_window:
                raise DuplicateGuardError(
                    "window_key_force_required",
                    "explicit window_key %r differs from the "
                    "current slot %r; re-dispatch with "
                    "force_window=true so the bypass is "
                    "recorded, or omit window_key"
                    % (window_key, derive_window_key(now)))
        else:
            window_key = derive_window_key(now)
    except DuplicateGuardError as exc:
        window_key_error = exc
    monotonic = monotonic or time.monotonic
    guard = RuntimeGuard(deadline_seconds=deadline_seconds,
                         clock=monotonic)
    conditional_state = (conditional_state
                         if conditional_state is not None else {})
    transport = transport or UrllibTransport()

    sources_report = []
    throttled_sources = []
    auth_failed_sources = []
    failed_sources = []
    zero_record_sources = []
    isolated_failures = []
    storage_excluded_sources = []
    auth_failure_reason = None
    failures = []
    hints_all = []
    objects = []
    manifest = None
    manifest_key_value = None
    prior_manifest = None
    prior_manifest_block = {
        "status": "not_read_run_failed_before_prior_read",
        "manifest_key": None, "run_id": None}
    degraded_entries = []
    outcome = "success"
    reason = None
    writer = None
    # Page token of the fetch in flight, for redacting it
    # from any failure detail that names the page URL.
    active_page_token = []
    # Cadence runner: validate before any fetch; an invalid
    # pinned config fails the tick closed with zero requests.
    cadence_plan_by_source = {}
    cadence_validated = {"enabled": False}
    cadence_config_error = None
    try:
        cadence_validated = validate_runner_config(
            CADENCE_DEFAULT_CONFIG if cadence_config is None
            else cadence_config)
    except CadenceExperimentError as exc:
        cadence_config_error = exc
    if cadence_validated.get("enabled") \
            and cadence_safety_state is None:
        cadence_safety_state = {
            feed: new_safety_state()
            for feed in cadence_validated["feeds"]}

    def _append_source(source_report):
        # Every source entry carries published_at_raw aligned
        # with record_ids/content_hashes (cadence section 9
        # eligibility/latency recompute from reports alone),
        # plus the cadence annotation when this tick is part
        # of a pinned comparison.
        source_report.setdefault("published_at_raw", [])
        source_report.setdefault("canonical_url_hashes", [])
        source_report.setdefault("headline_hashes", [])
        annotation = cadence_plan_by_source.get(
            source_report.get("source"))
        if annotation is not None:
            source_report["cadence_experiment"] = annotation
            # Off-phase ticks are not scheduled attempts and
            # never enter safety scope; the stamped attempt
            # outcome (attempt_outcome, cadence_runner) is the
            # safety outcome, so item-level failures on a 2xx
            # parseable fetch stay clean.
            dispatched, safety_outcome = attempt_outcome(
                source_report)
            if dispatched and annotation.get(
                    "poll_due") is not False:
                state = cadence_safety_state.setdefault(
                    source_report["source"], new_safety_state())
                apply_safety_attempt(
                    state, outcome=safety_outcome,
                    arm=annotation["arm"],
                    at=annotation.get("scheduled_attempt_at")
                    or started_at,
                    dispatched=True,
                    control_phase=(
                        annotation["phase_offset_minutes"] == 0
                        and annotation[
                            "poll_interval_minutes"] == 30))
                annotation["safety_stopped_after"] = \
                    state["stopped"]
        sources_report.append(source_report)

    def _record_attempt(entry, moment, outcome_value):
        # Experiment feeds poll deterministically by tick phase;
        # caller-held cadence state must not govern (or be
        # polluted by) a pinned block/gap attempt.
        if cadence_state is not None and entry["id"] not in \
                cadence_plan_by_source:
            record_attempt(cadence_state, entry, moment,
                           outcome_value)

    try:
        if window_key_error is not None:
            raise window_key_error
        if cadence_config_error is not None:
            raise _RunFailed("cadence_config_invalid",
                             str(cadence_config_error))
        if mode == "write" and not writes_enabled:
            raise _RunFailed("writes_not_enabled",
                             "write mode requested but the repo variable "
                             "enabling writes is not set")
        enabled = enabled_sources(registry)
        if not enabled:
            raise _RunFailed("no_enabled_sources",
                             "registry has no enabled source")
        # Storage-acceptance guard (see module docstring):
        # write mode only, computed before any fetch, claim,
        # or preflight so an excluded source needs no
        # credentials/contact and burns no window.
        if mode == "write":
            storage_excluded_sources = [
                entry["id"] for entry in enabled
                if not storage_accepted(entry)]
            if len(storage_excluded_sources) == len(enabled):
                raise _RunFailed(
                    "storage_not_accepted",
                    "write mode refused: no enabled source is "
                    "storage-accepted (excluded %s); Ben's "
                    "explicit storage acceptance must precede "
                    "any write dispatch"
                    % ", ".join(storage_excluded_sources))
        if cadence_state is not None:
            try:
                validate_cadence_state(
                    cadence_state, [e["id"] for e in enabled])
            except CadenceStateError as exc:
                raise _RunFailed("cadence_state_invalid", str(exc))
        environ = os.environ if environ is None else environ
        kill_switch = store
        if kill_switch is None:
            kill_switch = make_kill_switch_guard(
                mode, writes_enabled, caps=caps, environ=environ,
                transport=r2_transport, clock=r2_clock)
        if kill_switch.kill_switch_tripped():
            raise _RunFailed("kill_switch_tripped",
                             "kill-switch flag is tripped or unreadable")
        # EDGAR fair-access preflight, after the kill-switch
        # check (emergency stop keeps priority) and BEFORE any
        # fetch (not just before the EDGAR fetch): an enabled EDGAR source with a
        # missing/blank/malformed User-Agent contact fails the
        # whole run closed with zero fetches, so a shadow/write
        # tick can never half-run on Google alone and look like
        # EDGAR coverage. The value comes from the environment
        # under the secret NAME in the registry (Ben's
        # USER_AGENT_CONTACT Actions secret, mapped by the
        # workflow); it is threaded into the fetch User-Agent
        # header only and never enters the report/manifest.
        edgar_headers = {}
        for entry in enabled:
            if entry["family"] != "edgar" or \
                    entry["id"] in storage_excluded_sources:
                continue
            secret_name = entry.get(
                "user_agent_contact_secret_name") or ""
            contact = (environ.get(secret_name) or "").strip()
            if not contact or "\r" in contact or "\n" in contact:
                raise _RunFailed(
                    "missing_user_agent_contact",
                    "edgar env %s not set or malformed; refusing "
                    "to poll SEC without a declared User-Agent "
                    "contact (fair access)"
                    % (secret_name or "?"))
            edgar_headers[entry["id"]] = {
                "User-Agent": (
                    "alpaca-paper-trading-news-ingest/1.0 (%s)"
                    % contact),
                "Accept": "application/atom+xml, application/xml, "
                          "text/xml",
            }
        writer = make_writer(
            mode, writes_enabled, caps=caps, environ=environ,
            transport=r2_transport, clock=r2_clock)
        # Duplicate-dispatch guard, after the kill switch and
        # the EDGAR contact preflight (a run that cannot fetch
        # must not burn the window) and before the first fetch
        # or Put: write mode lists claims/<window>/ and lands
        # its claim stub; a duplicate/crashed claim fails loud
        # here with zero fetches and zero further writes.
        prior_store = None
        if mode == "write" and writes_enabled:
            store_for_claims = claim_store
            if store_for_claims is None:
                store_for_claims = make_r2_store(
                    mode, writes_enabled, caps=caps,
                    environ=environ, transport=r2_transport,
                    clock=r2_clock)
            prior_store = store_for_claims
            duplicate_guard = check_and_claim(
                store_for_claims, writer, caps,
                workflow="ingest", window_key=window_key,
                run_id=run_id, force=force_window,
                dry_run=False, claimed_at=started_at)
            objects.append({
                "key": duplicate_guard["claim_key"],
                "size": duplicate_guard["claim_size"],
                "records": 0, "layer": "claim"})
        elif claim_store is not None:
            # Dry-run with a readable store (local/tests):
            # report an existing claim, write no claim.
            prior_store = claim_store
            duplicate_guard = check_and_claim(
                claim_store, writer, caps, workflow="ingest",
                window_key=window_key, run_id=run_id,
                force=force_window, dry_run=True,
                claimed_at=started_at)
        else:
            # Production dry-run holds no R2 credentials: say
            # the check was not run, never claim a clean window.
            duplicate_guard = {
                "workflow": "ingest",
                "window_key": window_key,
                "status": "not_checked_dry_run_no_credentials",
                "force": force_window,
                "claim_key": None,
                "existing_claim_keys": [],
                "superseded_claim_keys": [],
            }
        # Prior manifest for the degraded-source delta
        # (manifest_delta.py): one read at ingest start, after
        # the claim so a duplicate dispatch fails before
        # spending it. Never fails the tick -- a failed read
        # degrades delta fields to explicit named nulls.
        prior_manifest, prior_manifest_block = \
            fetch_prior_manifest(
                prior_store, caps, now=now,
                current_manifest_key=manifest_key(
                    compact, run_id))
        prior_by_id = {}
        all_raw = []
        all_normalized = []
        # Rate limits are per host (the registry host is the
        # rate-limit key): spacing is measured from the last
        # fetch to the SAME host, so Google -> EDGAR 8-K does not
        # sleep, while EDGAR 8-K -> 6-K waits the full registry
        # interval (15s at 4/minute, far inside SEC fair access).
        last_fetch_at_by_host = {}
        # Prior seen-set state for bounded pagination, validated
        # once before any fetch with the same validator
        # build_tick_state applies at report time: an invalid
        # prior is prior_missing here too, so pagination falls
        # back to single-page and fresh counts stay null with
        # the same named reason. Nothing here fails the tick.
        prior_state = {"ok": False, "last_success": {},
                       "prior_ids": set()}
        if prior_report is not None:
            prior_ok, _prior_reason = validate_prior_report(
                prior_report, current_tick_ts=now)
            if prior_ok:
                seen = prior_report["seen_set"]
                prior_state = {
                    "ok": True,
                    "last_success": dict(
                        seen.get("last_successful_fetch_ts")
                        or {}),
                    "prior_ids": {
                        item["record_id"]
                        for item in seen.get("entries") or []},
                }
        for entry in enabled:
            guard.check()
            if entry["id"] in storage_excluded_sources:
                # Write-mode storage exclusion: not fetched,
                # never silent -- a counted source entry with
                # the named reason, mirroring the cadence-skip
                # shape. Records stay 0 so the seen-set marks
                # nothing seen for a source that did not run.
                try:
                    skipped_url = feed_url(entry)
                except RegistryError:
                    skipped_url = None
                _append_source({
                    "source": entry["id"],
                    "family": entry["family"],
                    "feed_url": skipped_url,
                    "fetched_at": None,
                    "items_seen": 0,
                    "records": 0,
                    "duplicates": 0,
                    "failures": [],
                    "record_ids": [],
                    "content_hashes": [],
                    "skipped_storage_not_accepted": True,
                    "attempt_outcome":
                        "skipped_storage_not_accepted",
                    "poll_interval_minutes":
                        entry["poll_interval_minutes"],
                })
                continue
            if cadence_validated.get("enabled"):
                plan = plan_tick(
                    cadence_validated, entry["id"], now,
                    safety_state=(cadence_safety_state or {}).get(
                        entry["id"]))
                if plan is not None:
                    cadence_plan_by_source[entry["id"]] = plan
                    entry = dict(
                        entry,
                        poll_interval_minutes=plan[
                            "poll_interval_minutes"],
                        phase_offset_minutes=plan[
                            "phase_offset_minutes"],
                        cadence_mode="tick-phase")
            reason_skip = skip_reason(
                entry,
                None if entry["id"] in cadence_plan_by_source
                else cadence_state, now)
            if reason_skip is not None:
                # Never silent: a cadence skip is a source report
                # record with the reason and when it is next due.
                recorded = (cadence_state or {}).get(entry["id"]) or {}
                try:
                    skipped_url = feed_url(entry)
                except RegistryError:
                    skipped_url = None
                _append_source({
                    "source": entry["id"],
                    "family": entry["family"],
                    "feed_url": skipped_url,
                    "fetched_at": None,
                    "items_seen": 0,
                    "records": 0,
                    "duplicates": 0,
                    "failures": [],
                    "record_ids": [],
                    "content_hashes": [],
                    "skipped_cadence": True,
                    "cadence_skip_reason": reason_skip,
                    "attempt_outcome": reason_skip,
                    "poll_interval_minutes":
                        entry["poll_interval_minutes"],
                    "last_attempt_at":
                        recorded.get("last_attempt_at"),
                    "next_eligible_at":
                        recorded.get("next_eligible_at"),
                })
                continue
            url = feed_url(entry)
            extra_headers = edgar_headers.get(entry["id"])
            if entry["family"] == "alpaca-news":
                # Auth values come from the environment under the
                # secret NAMES in the registry (Ben sets the repo
                # secrets; the workflow maps them to env in the
                # enablement PR). Missing/blank fails closed BEFORE
                # any fetch; values never enter the report/manifest.
                key_name = entry.get("api_key_secret_name") or ""
                secret_name = entry.get("api_secret_secret_name") or ""
                # Strip pasted whitespace (the EDGAR contact is
                # stripped the same way): a trailing newline from
                # pasting a secret into Actions must not ride
                # into the auth header verbatim and 401 every
                # tick. Internal whitespace means the value is
                # malformed, not a credential: fail closed
                # before any fetch, values never in the report.
                key_value = (environ.get(key_name) or "").strip()
                secret_value = (environ.get(secret_name) or "").strip()
                if (not key_value or not secret_value
                        or any(c.isspace() for c in key_value)
                        or any(c.isspace() for c in secret_value)):
                    raise _RunFailed(
                        "missing_credentials",
                        "alpaca-news env %s/%s not set or "
                        "malformed; refusing to poll "
                        "unauthenticated"
                        % (key_name or "?", secret_name or "?"))
                extra_headers = {
                    "Accept": "application/json",
                    "APCA-API-KEY-ID": key_value,
                    "APCA-API-SECRET-KEY": secret_value,
                }
            if entry["family"] == "finnhub":
                # Same fail-closed contract as Alpaca News: the
                # value comes from the environment under the
                # secret NAME in the registry (Ben's
                # FINNHUB_API_KEY Actions secret, mapped by the
                # workflow); missing/blank/internal-whitespace
                # fails before any fetch. Header auth only --
                # the documented ?token= form would put the key
                # in the recorded feed_url/report/manifest.
                key_name = entry.get("api_key_secret_name") or ""
                key_value = (environ.get(key_name) or "").strip()
                if not key_value or any(
                        c.isspace() for c in key_value):
                    raise _RunFailed(
                        "missing_credentials",
                        "finnhub env %s not set or malformed; "
                        "refusing to poll unauthenticated"
                        % (key_name or "?"))
                extra_headers = {
                    "Accept": "application/json",
                    "X-Finnhub-Token": key_value,
                }
            if entry["kind"] == "yahoo-nexus-graphql":
                # No credential: pinned client header only
                # (yfinance 1.9.0 contract). Disabled by
                # default; smoke/flip are separate rulings.
                extra_headers = {
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                    NEXUS_CLIENT_HEADER[0]: NEXUS_CLIENT_HEADER[1],
                }
            interval = min_interval_seconds(
                entry["rate_limit_per_minute"])
            # Bounded pagination plan (pagination.py): only
            # EDGAR/Alpaca carry a tracker; every other family
            # fetches exactly one page as before.
            paginated = entry["family"] in PAGINATED_FAMILIES
            if paginated:
                boundary, single_page_reason, max_pages = \
                    _pagination_plan(entry, prior_state, now)
                tracker = PaginationTracker(
                    max_pages=max_pages, boundary=boundary)
                page_size = entry.get(
                    "limit", 50) if entry["family"] == \
                    "alpaca-news" else entry.get("count", 100)
                if not isinstance(page_size, int) \
                        or isinstance(page_size, bool) \
                        or page_size < 1:
                    page_size = 50 if entry["family"] == \
                        "alpaca-news" else 100
            else:
                boundary, single_page_reason = None, None
                tracker, page_size = None, 0
            # Outcome-unknown guard: an unexpected exception after
            # the fetch starts (parser bug, limiter, downstream
            # apply) must still record the attempt, or a crash loop
            # re-polls every q15 tick and burns quota. Known
            # failures record their specific outcome inside and set
            # attempt_recorded; anything else records
            # outcome_unknown here and propagates (main.py writes
            # the state back in a finally either way).
            fetch_started = False
            attempt_recorded = False
            skip_source = False
            pagination_stop = None
            pagination_truncated = None
            next_page_token_present = False
            pending_conditional_result = None
            page_token = ""
            seen_page_tokens = set()
            start_offset = 0
            fetch_started_monotonic = None
            parsed = None
            try:
                fetched_at = started_at
                limiter = HostLimiter(entry["max_concurrent"])
                while True:
                    # Host spacing before every page fetch,
                    # measured from the last fetch to the same
                    # host (page 1 included, as before).
                    last_fetch_at = last_fetch_at_by_host.get(
                        entry["host"])
                    required_sleep = 0.0
                    if last_fetch_at is not None:
                        elapsed = monotonic() - last_fetch_at
                        if elapsed < interval:
                            required_sleep = interval - elapsed
                    if tracker is not None \
                            and tracker.pages_fetched >= 1:
                        # Budget gate before fetching another
                        # page: deadline/host spacing and
                        # write-cap headroom truncate counted,
                        # never burst. Coverage/cap/token stops
                        # were already decided after the last
                        # page; this gate only stops for budget.
                        budget_stop = decide_next_page(
                            pages_fetched=tracker.pages_fetched,
                            max_pages=tracker.max_pages,
                            reached_boundary=False,
                            has_next_page=True,
                            remaining_seconds=
                            guard.remaining_seconds(),
                            required_sleep_seconds=required_sleep,
                            cap_headroom_ok=write_cap_headroom_ok(
                                usage=caps.usage(),
                                existing_records=max(
                                    len(all_raw),
                                    len(all_normalized)),
                                source_records=len(tracker.records),
                                page_size=page_size,
                                class_a_cap=CLASS_A_PER_RUN,
                                put_cap=PUT_PER_RUN))
                        if budget_stop is not None:
                            pagination_stop = budget_stop
                            break
                    if required_sleep > 0:
                        sleep(required_sleep)
                    if tracker is None \
                            or tracker.pages_fetched == 0:
                        page_url = url
                        current_page_token = ""
                    elif entry["family"] == "alpaca-news":
                        page_url = feed_url(
                            entry, page_token=page_token)
                        current_page_token = page_token
                    else:
                        page_url = feed_url(
                            entry, start=start_offset)
                        current_page_token = ""
                    active_page_token[:] = [current_page_token]
                    try:
                        with limiter.acquire(entry["host"]):
                            # Slow sources get one transport
                            # attempt: each in-run retry counts
                            # against the source quota, so
                            # cadence backoff is the retry
                            # mechanism.
                            fetch_started = True
                            if fetch_started_monotonic is None:
                                fetch_started_monotonic = \
                                    monotonic()
                            if entry["kind"] == \
                                    "yahoo-nexus-graphql":
                                # Per-ticker GraphQL POSTs,
                                # registry-capped at 10/tick;
                                # uuid dedupe across tickers in
                                # merge. Any ticker fetch/parse
                                # failure fails the source
                                # counted (isolation below),
                                # never a partial silent page.
                                yahoo_results = []
                                result = None
                                # Dynamic watchlist read each
                                # due tick (Ben Jan 2): empty/
                                # unreadable = explicit failure,
                                # never silent success-0.
                                if prior_store is None:
                                    raise FetchError("no R2 store in this mode",
                                        reason="yahoo_watchlist_unavailable")
                                try:
                                    wl_body = prior_store.get_object(
                                        entry["watchlist_key"])
                                    wl_entries = parse_watchlist(
                                        wl_body)
                                except Exception as exc:
                                    raise FetchError(str(exc),
                                        reason="yahoo_watchlist_unavailable")
                                print("[yahoo-ingest] watchlist "
                                      "key=%s entries=%d "
                                      "tickers=[%s] cap_state=%d/10"
                                      % (entry["watchlist_key"],
                                         len(wl_entries),
                                         ",".join(
                                             e["ticker"] for e
                                             in wl_entries),
                                         len(wl_entries)),
                                      flush=True)
                                if not wl_entries:
                                    raise FetchError("watchlist has no tickers",
                                        reason="yahoo_watchlist_empty")
                                yahoo_per_ticker = {}
                                yahoo_deferred_tickers = []
                                # Pace per-ticker POSTs by the
                                # host interval (rate_limit 4/min
                                # = 15s spacing), budget-gated
                                # against the runtime guard: at
                                # cap 10 the waits alone are
                                # ~135s > RUNTIME_SECONDS=120, so
                                # an ungated full watchlist would
                                # trip the guard and fail the
                                # whole tick hourly once enabled
                                # (Data/Pipeline BLOCK #431).
                                # Pagination precedent: a ticker
                                # is fetched only if its wait
                                # fits in the remaining budget
                                # minus DEADLINE_RESERVE_SECONDS
                                # (later sources + writes); the
                                # rest defer, named and counted
                                # in the source report, never
                                # burst and never silently
                                # dropped. Start order rotates
                                # hourly so a truncated tail is
                                # not starved permanently.
                                yahoo_symbols = [
                                    e["ticker"]
                                    for e in wl_entries]
                                yahoo_rotation = int(
                                    now.timestamp() // 3600) \
                                    % len(yahoo_symbols)
                                yahoo_symbols = (
                                    yahoo_symbols[yahoo_rotation:]
                                    + yahoo_symbols[:yahoo_rotation])
                                yahoo_last_post_at = \
                                    last_fetch_at_by_host.get(
                                        entry["host"])
                                for idx, symbol in enumerate(
                                        yahoo_symbols):
                                    wait = 0.0
                                    if yahoo_last_post_at \
                                            is not None:
                                        wait = max(0.0, interval - (
                                            monotonic()
                                            - yahoo_last_post_at))
                                    remaining = \
                                        guard.remaining_seconds()
                                    if wait > remaining - \
                                            DEADLINE_RESERVE_SECONDS:
                                        yahoo_deferred_tickers = \
                                            yahoo_symbols[idx:]
                                        print("[yahoo-ingest] "
                                              "BUDGET_TRUNCATED "
                                              "fetched=%d "
                                              "deferred=[%s] "
                                              "wait=%.1fs "
                                              "remaining=%.1fs "
                                              "reserve=%.1fs"
                                              % (len(yahoo_per_ticker),
                                                 ",".join(
                                                     yahoo_deferred_tickers),
                                                 wait, remaining,
                                                 DEADLINE_RESERVE_SECONDS),
                                              flush=True)
                                        break
                                    if wait > 0:
                                        sleep(wait)
                                    try:
                                        request_body = json.dumps(
                                            build_request_body(
                                                symbol,
                                                tab=entry.get(
                                                    "tab", "news"),
                                                count=entry.get(
                                                    "count", 10))
                                        ).encode("utf-8")
                                    except ValueError as exc:
                                        raise FetchError(
                                            str(exc),
                                            reason="yahoo_request_"
                                            "invalid")
                                    result = fetch_feed(
                                        page_url, transport,
                                        conditional_state={},
                                        sleep=sleep,
                                        extra_headers=extra_headers,
                                        max_attempts=1,
                                        body=request_body)
                                    yahoo_last_post_at = \
                                        monotonic()
                                    if result.not_modified:
                                        raise FetchError(
                                            "yahoo nexus POST "
                                            "returned 304",
                                            reason="unexpected_"
                                            "not_modified")
                                    try:
                                        _parsed_one = \
                                            parse_yahoo_nexus_news(
                                                result.body)
                                    except FeedParseError as exc:
                                        # Same counted isolation
                                        # as the common parse
                                        # step below: a shape
                                        # break fails Yahoo only,
                                        # never the whole tick
                                        # (Data BLOCK #431).
                                        raise FetchError(
                                            str(exc),
                                            reason="feed_parse_"
                                            "error")
                                    yahoo_per_ticker[symbol] = {
                                        "records": len(
                                            _parsed_one.records),
                                        "filtered": dict(
                                            _parsed_one.filtered)}
                                    print("[yahoo-ingest] ticker=%s "
                                          "tab=%s count=%s "
                                          "http_status=%s "
                                          "body_bytes=%d "
                                          "records=%d filtered=%s"
                                          % (symbol,
                                             entry.get("tab",
                                                       "news"),
                                             entry.get("count",
                                                       10),
                                             getattr(result,
                                                     "status",
                                                     "?"),
                                             len(result.body
                                                 or b""),
                                             len(_parsed_one
                                                 .records),
                                             dict(_parsed_one
                                                  .filtered)),
                                          flush=True)
                                    yahoo_results.append(
                                        _parsed_one)
                                    last_fetch_at_by_host[
                                        entry["host"]] = \
                                        yahoo_last_post_at
                                if not yahoo_results:
                                    # Every ticker deferred:
                                    # counted named failure,
                                    # never a silent success-0
                                    # (zero_records would
                                    # mislabel a budget deferral
                                    # as an empty feed).
                                    raise FetchError(
                                        "all %d watchlist tickers "
                                        "deferred by runtime "
                                        "budget" % len(
                                            yahoo_deferred_tickers),
                                        reason="yahoo_budget_"
                                        "deferred")
                                parsed = merge_parse_results(
                                    yahoo_results)
                            else:
                                result = fetch_feed(
                                    page_url, transport,
                                    conditional_state=(
                                        conditional_state
                                        if tracker is None
                                        or tracker.pages_fetched == 0
                                        else {}),
                                    sleep=sleep,
                                    extra_headers=extra_headers,
                                    max_attempts=1 if is_slow(entry)
                                    else 3)
                    except FetchError as exc:
                        if entry["kind"] == \
                                "yahoo-nexus-graphql":
                            print("[yahoo-ingest] FAILURE "
                                  "source=%s reason=%s "
                                  "error=%s per_ticker_done=%s"
                                  % (entry.get("id", "?"),
                                     exc.reason, exc,
                                     locals().get(
                                         "yahoo_per_ticker")
                                     or {}), flush=True)
                        if cadence_state is not None:
                            _record_attempt(entry, now,
                                            exc.reason)
                            attempt_recorded = True
                        last_fetch_at_by_host[entry["host"]] = \
                            monotonic()
                        fetch_seconds = (
                            monotonic()
                            - fetch_started_monotonic
                            if fetch_started_monotonic is not None
                            else None)
                        detail = _redact_token(
                            str(exc), current_page_token)
                        if (entry["family"] in
                                ("alpaca-news", "finnhub")
                                and exc.reason
                                in AUTH_FAILURE_REASONS
                                and mode != "write"):
                            # Contained, not forgiven (module
                            # docstring): counted auth_failed
                            # entry + top-level failure, other
                            # sources continue, run outcome
                            # still failed. Partial pages are
                            # discarded, never a complete fetch.
                            auth_failed_sources.append(entry["id"])
                            auth_failure_reason = exc.reason
                            failure = {"reason": exc.reason,
                                       "detail": detail}
                            failures.append(failure)
                            auth_entry = {
                                "source": entry["id"],
                                "family": entry["family"],
                                "feed_url": url,
                                "fetched_at": fetched_at,
                                "items_seen": 0,
                                "records": 0,
                                "duplicates": 0,
                                "failures": [failure],
                                "record_ids": [],
                                "content_hashes": [],
                                "auth_failed": True,
                                "auth_reason": exc.reason,
                                "attempt_outcome": exc.reason,
                            }
                            if tracker is not None:
                                auth_entry["pagination"] = \
                                    tracker.block(
                                        stop_reason="auth_failed",
                                        fetch_seconds=
                                        fetch_seconds)
                            _append_source(auth_entry)
                            skip_source = True
                            break
                        if exc.reason not in THROTTLED_REASONS:
                            if (entry["family"] in
                                    ("alpaca-news", "finnhub")
                                    and exc.reason
                                    in AUTH_FAILURE_REASONS
                                    and mode == "write"):
                                # Unchanged deliberate rule
                                # (module docstring): a write
                                # dispatch never lands a
                                # partial-source manifest on
                                # rejected credentials.
                                raise
                            # Per-source isolation (module
                            # docstring): counted, named, tick
                            # continues; partial pages discarded.
                            failure = {"source": entry["id"],
                                       "reason": exc.reason,
                                       "detail": detail}
                            failures.append(failure)
                            failed_sources.append(entry["id"])
                            isolated_failures.append(failure)
                            failed_entry = {
                                "source": entry["id"],
                                "family": entry["family"],
                                "feed_url": url,
                                "fetched_at": fetched_at,
                                "items_seen": 0,
                                "records": 0,
                                "duplicates": 0,
                                "failures": [failure],
                                "source_failed": True,
                                "failure_reason": exc.reason,
                                "attempt_outcome": exc.reason,
                                "record_ids": [],
                                "content_hashes": [],
                            }
                            if tracker is not None:
                                failed_entry["pagination"] = \
                                    tracker.block(
                                        stop_reason="fetch_failed",
                                        fetch_seconds=
                                        fetch_seconds)
                            _append_source(failed_entry)
                            skip_source = True
                            break
                        # Throttled host, healthy pipeline:
                        # counted non-failure, other sources
                        # continue. The cadence attempt above
                        # still counts (429 backoff for slow
                        # sources); for the q15 source the next
                        # tick is the retry. A mid-pagination
                        # throttle discards partial pages: the
                        # source is throttled/null for the tick,
                        # distinct from truncation.
                        throttled_sources.append(entry["id"])
                        throttled_entry = {
                            "source": entry["id"],
                            "family": entry["family"],
                            "feed_url": url,
                            "fetched_at": fetched_at,
                            "items_seen": 0,
                            "records": 0,
                            "duplicates": 0,
                            "failures": [],
                            "record_ids": [],
                            "content_hashes": [],
                            "throttled_skip": True,
                            "throttle_reason": exc.reason,
                            "attempt_outcome": exc.reason,
                        }
                        if tracker is not None:
                            throttled_entry["pagination"] = \
                                tracker.block(
                                    stop_reason="throttled",
                                    fetch_seconds=fetch_seconds)
                        _append_source(throttled_entry)
                        skip_source = True
                        break
                    last_fetch_at_by_host[entry["host"]] = \
                        monotonic()
                    if tracker is None \
                            or tracker.pages_fetched == 0:
                        # Defer applying page-1 conditional
                        # state until the whole page sequence
                        # succeeds (Data supplement on #351,
                        # #prs ts 1798519731.554029): a later-page
                        # auth/throttle/parse failure discards
                        # partial pages, and a persisted ETag
                        # could then 304-skip unrecorded page-1
                        # items next tick once Phase 4 persists
                        # conditional state.
                        pending_conditional_result = result
                    if result.not_modified:
                        if tracker is not None \
                                and tracker.pages_fetched >= 1:
                            # Page>1 sends no conditional
                            # headers, so a 304 there is a
                            # server contract breach; partial
                            # pages are not a complete fetch.
                            raise _RunFailed(
                                "unexpected_not_modified",
                                "source %r page %d returned 304 "
                                "without conditional headers"
                                % (entry["id"],
                                   tracker.pages_fetched + 1))
                        if cadence_state is not None:
                            _record_attempt(entry, now,
                                            "not_modified")
                            attempt_recorded = True
                        not_modified_entry = {
                            "source": entry["id"],
                            "family": entry["family"],
                            "feed_url": url,
                            "fetched_at": fetched_at,
                            "items_seen": 0,
                            "records": 0,
                            "duplicates": 0,
                            "failures": [],
                            "record_ids": [],
                            "content_hashes": [],
                            "not_modified": True,
                            "attempt_outcome": "not_modified",
                        }
                        if tracker is not None:
                            not_modified_entry["pagination"] = \
                                tracker.block(
                                    stop_reason="not_modified",
                                    fetch_seconds=(
                                        monotonic()
                                        - fetch_started_monotonic
                                        if fetch_started_monotonic
                                        is not None else None))
                        _append_source(not_modified_entry)
                        skip_source = True
                        break
                    try:
                        if entry["kind"] == "yahoo-nexus-graphql":
                            pass  # parsed in fetch step above
                        elif entry["kind"] == "alpaca-json":
                            parsed = parse_alpaca_news(result.body)
                        elif entry["kind"] == "finnhub-json":
                            parsed = parse_finnhub_news(result.body)
                        elif entry["kind"] == "atom" and \
                                entry["family"] != "edgar":
                            # Outlet Atom (Business Insider,
                            # Dec 29, 2026): full-text content
                            # in the feed, stamped for triage
                            # materialization; not the SEC
                            # accession parser below.
                            parsed = parse_outlet_atom(
                                result.body, entry["family"])
                        elif entry["kind"] == "atom":
                            # Exact-form re-filter: the SEC type=
                            # filter is a prefix match, so spill
                            # (e.g. 424B2 on a type=4 page) is
                            # counted filtered_form_mismatch by
                            # the parser, never a record/failure.
                            parsed = parse_atom(
                                result.body, entry["family"],
                                expected_form_type=entry.get(
                                    "form_type"))
                        elif entry["kind"] == "rss":
                            parsed = parse_rss(
                                result.body, entry["family"])
                        else:
                            raise _RunFailed(
                                "unknown_source_kind",
                                "source %r has kind %r with no "
                                "parser" % (entry["id"],
                                            entry["kind"]))
                    except _RunFailed as exc:
                        if cadence_state is not None:
                            _record_attempt(entry, now,
                                            exc.reason)
                            attempt_recorded = True
                        raise
                    except FeedParseError as exc:
                        if cadence_state is not None:
                            _record_attempt(entry, now,
                                            "feed_parse_error")
                            attempt_recorded = True
                        # Per-source isolation (module docstring):
                        # the Dec 30 22:15 shape -- an HTML error
                        # page where a feed was expected -- is
                        # counted and named for this source only;
                        # partial pages discarded, tick continues.
                        failure = {"source": entry["id"],
                                   "reason": "feed_parse_error",
                                   "detail": str(exc)}
                        failures.append(failure)
                        failed_sources.append(entry["id"])
                        isolated_failures.append(failure)
                        parse_entry = {
                            "source": entry["id"],
                            "family": entry["family"],
                            "feed_url": url,
                            "fetched_at": fetched_at,
                            "items_seen": 0,
                            "records": 0,
                            "duplicates": 0,
                            "failures": [failure],
                            "source_failed": True,
                            "failure_reason": "feed_parse_error",
                            "attempt_outcome":
                                "feed_parse_error",
                            "record_ids": [],
                            "content_hashes": [],
                        }
                        if tracker is not None:
                            parse_entry["pagination"] = \
                                tracker.block(
                                    stop_reason=
                                    "feed_parse_error",
                                    fetch_seconds=(
                                        monotonic()
                                        - fetch_started_monotonic
                                        if fetch_started_monotonic
                                        is not None else None))
                        _append_source(parse_entry)
                        skip_source = True
                        break
                    if tracker is None:
                        next_page_token_present = \
                            parsed.next_page_token_present
                        break
                    reached_boundary = tracker.add_page(
                        parsed,
                        payload_bytes=len(result.body or b""))
                    next_page_token_present = \
                        parsed.next_page_token_present
                    token_issue = None
                    if entry["family"] == "alpaca-news":
                        if parsed.next_page_token_present \
                                and not parsed.next_page_token:
                            token_issue = "invalid_page_token"
                            has_next_page = False
                        elif parsed.next_page_token \
                                and parsed.next_page_token \
                                in seen_page_tokens:
                            token_issue = "repeated_page_token"
                            has_next_page = True
                        else:
                            has_next_page = bool(
                                parsed.next_page_token)
                            page_token = parsed.next_page_token
                            if page_token:
                                seen_page_tokens.add(page_token)
                    else:
                        # Filtered spill still occupied page
                        # slots: a full page of spill + records
                        # must read as full, or pagination stops
                        # early and under-covers the window.
                        page_items = (
                            len(parsed.records)
                            + len(parsed.failures)
                            + parsed.filtered_form_mismatch)
                        has_next_page = page_items >= page_size \
                            and page_items > 0
                        start_offset += page_size
                    if single_page_reason is not None:
                        pagination_stop = single_page_reason
                        pagination_truncated = bool(
                            has_next_page or token_issue)
                        break
                    stop = decide_next_page(
                        pages_fetched=tracker.pages_fetched,
                        max_pages=tracker.max_pages,
                        reached_boundary=reached_boundary,
                        has_next_page=has_next_page,
                        ordering_violations=
                        tracker.ordering_violations,
                        token_issue=token_issue)
                    if stop is not None:
                        pagination_stop = stop
                        break
                    # Otherwise fetch the next page; the budget
                    # gate at the top of the loop decides
                    # deadline/host_budget/cap_headroom first.
                if skip_source:
                    continue
                if pending_conditional_result is not None:
                    update_conditional_state(
                        conditional_state, url,
                        pending_conditional_result)
                fetch_seconds = (
                    monotonic() - fetch_started_monotonic
                    if fetch_started_monotonic is not None
                    else None)
                if tracker is not None:
                    parsed_records = tracker.records
                    parsed_failures = tracker.failures
                else:
                    parsed_records = parsed.records
                    parsed_failures = parsed.failures
                # EDGAR first-fetch flood bound: drop filings
                # older than the registry lookback, counted in
                # the source report below (items_seen stays the
                # pre-filter feed count so the report foots:
                # items_seen = failures + dropped + kept parsed
                # + duplicates_across_pages
                # + filtered_form_mismatch).
                dropped_stale = 0
                dropped_unparseable_date = 0
                if entry["family"] == "edgar":
                    (parsed_records, dropped_stale,
                     dropped_unparseable_date) = apply_lookback(
                        parsed_records, now,
                        entry["lookback_minutes"])
                # late_arrivals is computed on the post-lookback
                # kept records only: a dropped_stale item is
                # counted in dropped_stale, not double-counted
                # as a late arrival (Data nit on #351).
                late_arrivals = (
                    _late_arrival_count(
                        parsed_records,
                        family=entry["family"],
                        boundary=boundary,
                        prior_ids=prior_state["prior_ids"])
                    if tracker is not None
                    and boundary is not None else None)
                stamp_outlet_provenance(parsed_records, entry)
                records, duplicates, hints, link_failures = \
                    apply_observations(
                        prior_by_id, parsed_records,
                        source=entry["family"],
                        feed_url=url, fetched_at=fetched_at,
                        registry_version=registry["version"],
                        source_id=entry["id"])
                # Raw keeps every parsed observation verbatim
                # (duplicates and malformed-link items included,
                # the latter flagged malformed_link with
                # record_id=None); normalized above excludes
                # malformed links as terminal failures.
                # Cross-page duplicates were dropped in the
                # pagination merge, counted in the block and in
                # duplicates below.
                raw_obs = [
                    build_raw_observation(
                        obs, source=entry["family"], feed_url=url,
                        fetched_at=fetched_at, source_id=entry["id"])
                    for obs in parsed_records]
                all_raw.extend(raw_obs)
                all_normalized.extend(records)
                hints_all.extend(hints)
                source_failures = parsed_failures + link_failures
                failures.extend(source_failures)
                if cadence_state is not None:
                    _record_attempt(entry, now, "success")
                    attempt_recorded = True
                cross_page_duplicates = (
                    tracker.duplicates_across_pages
                    if tracker is not None else 0)
                filtered_form_mismatch = (
                    tracker.filtered_form_mismatch
                    if tracker is not None
                    else parsed.filtered_form_mismatch)
                source_entry = {
                    "source": entry["id"],
                    "family": entry["family"],
                    "feed_url": url,
                    "fetched_at": fetched_at,
                    "items_seen": (len(parsed_records)
                                   + len(parsed_failures)
                                   + (parsed.filtered_total
                                      if tracker is None and
                                      hasattr(parsed,
                                              "filtered_total")
                                      else 0)
                                   + dropped_stale
                                   + dropped_unparseable_date
                                   + cross_page_duplicates
                                   + filtered_form_mismatch),
                    "filtered_form_mismatch":
                        filtered_form_mismatch,
                    "dropped_stale": dropped_stale,
                    "dropped_unparseable_date":
                        dropped_unparseable_date,
                    "records": len(records),
                    "duplicates": duplicates
                    + cross_page_duplicates,
                    "failures": source_failures,
                    # Explicit attempt outcome stamped at the
                    # fetch site: a 2xx parseable fetch is
                    # success even when source_failures carries
                    # item-level missing_required_field /
                    # malformed_link entries.
                    "attempt_outcome": "success",
                    "record_ids": [r["record_id"] for r in records],
                    "content_hashes": [r["content_hash"]
                                       for r in records],
                    "published_at_raw": [
                        r["published_at_raw"] for r in records],
                    # Aligned hashes-only identity for the
                    # seen-set / duplicate evidence (seen_set.py):
                    # no raw URLs or titles in the report.
                    "canonical_url_hashes": [
                        url_hash(r["canonical_url"])
                        for r in records],
                    "headline_hashes": [
                        headline_hash(r["title"])
                        for r in records],
                    "next_page_token_present":
                        next_page_token_present,
                }
                if tracker is None and getattr(
                        parsed, "filtered", None):
                    source_entry["filtered"] = dict(parsed.filtered)
                if entry["kind"] == "yahoo-nexus-graphql":
                    source_entry["yahoo_per_ticker"] = dict(
                        locals().get("yahoo_per_ticker") or {})
                    source_entry["yahoo_deferred_tickers"] = list(
                        locals().get(
                            "yahoo_deferred_tickers") or [])
                    source_entry["yahoo_budget_truncated"] = bool(
                        source_entry["yahoo_deferred_tickers"])
                if is_zero_records(source_entry):
                    # Silent zero: fetched ok, saw nothing.
                    # Named, not failed -- outcome stays
                    # success; degraded_sources carries the
                    # delta vs the last non-zero success.
                    source_entry["zero_records"] = True
                    zero_record_sources.append(entry["id"])
                if entry["family"] in FEED_BODY_FAMILIES:
                    # Shadow unstamped-rate evidence (Data nit
                    # on #389): the feed-body stamp is
                    # length-floored on extracted text, so
                    # count stamped vs unstamped parsed
                    # records per tick -- if genuine items
                    # routinely drop the stamp to a publisher
                    # fetch, the rate shows it in the report
                    # instead of hiding in triage failures.
                    # Parsed (pre-dedupe) records are the
                    # denominator; a Business Insider
                    # summary-fallback entry counts unstamped.
                    # Read an aggregated rate as a per-tick
                    # window rate (window-weighted, parse
                    # failures excluded), not a fresh-item
                    # rate -- a fresh denominator binds before
                    # the counter is cited as storage evidence
                    # (Data nit on #390).
                    stamped = sum(
                        1 for obs in parsed_records
                        if obs.body_source)
                    source_entry["feed_body_stamped"] = stamped
                    source_entry["feed_body_unstamped"] = (
                        len(parsed_records) - stamped)
                if tracker is not None:
                    source_entry["pagination"] = tracker.block(
                        stop_reason=pagination_stop,
                        fetch_seconds=fetch_seconds,
                        late_arrivals=late_arrivals,
                        truncated=pagination_truncated)
                _append_source(source_entry)
            except BaseException:
                if fetch_started and not attempt_recorded \
                        and cadence_state is not None:
                    _record_attempt(entry, now,
                                   "outcome_unknown")
                raise
        if isolated_failures and not any(
                src.get("attempt_outcome") in
                ("success", "not_modified")
                for src in sources_report):
            # All-fail: no enabled source fetched successfully
            # (cadence/storage skips and throttles are not
            # successes), so fail closed before any batch or
            # manifest -- a zero-record manifest must never read
            # as coverage. Reason is the first isolated failure;
            # every culprit is named in failures[]/failed_sources.
            first = isolated_failures[0]
            raise _RunFailed(
                first["reason"],
                "all fetched sources failed (%s); first: %s: %s"
                % (", ".join(failed_sources), first["source"],
                   first["detail"]),
                already_recorded=True)
        guard.check()
        for layer, recs in (("raw", all_raw),
                            ("normalized", all_normalized)):
            for index, batch in enumerate(
                    batch_records(recs), start=1):
                key = batch_key(layer, date_str, run_id, index)
                body = json.dumps({"records": batch},
                                  sort_keys=True).encode("utf-8")
                writer.put(key, body, content_type="application/json")
                objects.append({"key": key, "size": len(body),
                                "records": len(batch), "layer": layer})
        finished_at = _iso_z(clock())
        # A tick where every fetched source throttled (cadence
        # skips aside) produced zero records for a named reason;
        # say so instead of a bare success. Mixed ticks keep
        # reason=None and carry the count in throttled_sources.
        fetched = [src for src in sources_report
                   if not src.get("skipped_cadence")
                   and not src.get(
                       "skipped_storage_not_accepted")]
        manifest_reason = (
            "throttled" if throttled_sources and fetched and all(
                src.get("throttled_skip") for src in fetched)
            else None)
        if auth_failed_sources:
            # Contained auth rejection: batches/manifest still
            # land (null writer in dry-run) so the tick's other
            # sources stay measurable, but outcome/reason say
            # failed -- never a green tick on rejected
            # credentials.
            outcome = "failed"
            manifest_reason = auth_failure_reason
        manifest_key_value = manifest_key(compact, run_id)
        # The manifest ledger must foot: its cap_usage and objects
        # include the manifest put itself. The manifest's own size is
        # part of that ledger, so iterate to a fixed point — build
        # with the projected reservation (current usage + 1 Class A /
        # 1 Put / manifest bytes) until the serialized size is stable.
        # writer.put then reserves exactly the projected amounts, so
        # manifest cap_usage == final report cap_usage. A cap refusal
        # at put still fails closed with nothing recorded.
        degraded_entries = build_degraded_sources(
            sources_report, prior_manifest,
            prior_manifest_block["status"])
        base_usage = caps.usage()
        manifest_size = 0
        for _attempt in range(10):
            projected = dict(base_usage)
            projected["class_a_attempts"] += 1
            projected["put_attempts"] += 1
            projected["bytes_written"] += manifest_size
            manifest = build_manifest(
                run_id=run_id, started_at=started_at,
                finished_at=finished_at, outcome=outcome,
                reason=manifest_reason,
                sources=sources_report,
                objects=list(objects) + [{
                    "key": manifest_key_value, "size": manifest_size,
                    "records": 0, "layer": "manifest"}],
                cap_usage=projected,
                # Projected: for the real writer the manifest Put
                # itself is the next attempt after the batches
                # already attempted; the null writer attempts 0.
                writes_attempted=(
                    writer.writes_attempted
                    + (1 if writer.is_real_r2_writer else 0)),
                near_duplicate_hints=hints_all, failures=failures,
                registry_version=registry["version"],
                cadence_state=(dict(cadence_state)
                               if cadence_state is not None
                               else None),
                throttled_sources=list(throttled_sources),
                auth_failed_sources=list(auth_failed_sources),
                failed_sources=list(failed_sources),
                zero_record_sources=list(zero_record_sources),
                window_key=window_key,
                duplicate_guard=duplicate_guard,
                storage_excluded_sources=list(
                    storage_excluded_sources),
                source_records=build_source_records(
                    sources_report, prior_manifest,
                    run_id=run_id, tick=started_at),
                degraded_sources=degraded_entries,
                prior_manifest=prior_manifest_block)
            body = json.dumps(manifest, sort_keys=True).encode("utf-8")
            if len(body) == manifest_size:
                break
            manifest_size = len(body)
        else:
            raise _RunFailed("manifest_size_unstable",
                             "manifest size did not converge")
        writer.put(manifest_key_value, body,
                   content_type="application/json")
        reason = manifest_reason
        objects.append({"key": manifest_key_value, "size": len(body),
                        "records": 0, "layer": "manifest"})
    except DuplicateGuardError as exc:
        outcome = "failed"
        reason = exc.reason
        failures.append({"reason": exc.reason,
                         "detail": exc.detail})
    except _RunFailed as exc:
        outcome = "failed"
        reason = exc.reason
        if not exc.already_recorded:
            failures.append({"reason": exc.reason,
                             "detail": exc.detail})
    except FetchError as exc:
        # Preserve the specific reason (http_404, transport_error,
        # ...): collapsing to fetch_failed hid the Dec 23 throttle
        # diagnosis. Throttles never reach here (throttled_skip).
        outcome = "failed"
        reason = exc.reason
        failures.append({
            "reason": exc.reason,
            "detail": _redact_token(
                str(exc),
                active_page_token[0] if active_page_token
                else "")})
    except CapExceeded as exc:
        outcome = "failed"
        reason = "cap_exceeded"
        failures.append({"reason": "cap_exceeded", "detail": str(exc)})
    except CounterUnavailable as exc:
        outcome = "failed"
        reason = "cap_counter_unavailable"
        failures.append({"reason": "cap_counter_unavailable",
                         "detail": str(exc)})
    except RuntimeGuardExceeded as exc:
        outcome = "failed"
        reason = "runtime_guard"
        failures.append({"reason": "runtime_guard", "detail": str(exc)})
    except WritePathUnavailable as exc:
        outcome = "failed"
        reason = "write_path_unavailable"
        failures.append({"reason": "write_path_unavailable",
                         "detail": str(exc)})
    except R2WriteError as exc:
        outcome = "failed"
        reason = exc.reason
        failures.append({"reason": exc.reason,
                         "detail": str(exc)})

    if not degraded_entries and sources_report:
        # Tick failed before a manifest landed (e.g. all-fail):
        # the report still names the degraded delta.
        degraded_entries = build_degraded_sources(
            sources_report, prior_manifest,
            prior_manifest_block["status"])
    seen_set, fresh_new = build_tick_state(
        sources_report, tick_ts=started_at,
        prior_report=prior_report,
        prior_missing_reason=prior_missing_reason)
    return {
        "identity": {
            "github_run_id": github_run_id,
            "github_run_attempt": github_run_attempt,
            "tick_ts": started_at,
        },
        "seen_set": seen_set,
        "fresh_new": fresh_new,
        "run_id": run_id,
        "started_at": started_at,
        "finished_at": (manifest["finished_at"] if manifest
                        else _iso_z(clock())),
        "outcome": outcome,
        "reason": reason,
        "mode": mode,
        "writes_enabled": writes_enabled,
        "writes_attempted": (writer.writes_attempted
                             if writer is not None else 0),
        "records": sum(src.get("records", 0)
                       for src in sources_report),
        "throttled_sources": throttled_sources,
        "auth_failed_sources": auth_failed_sources,
        "failed_sources": failed_sources,
        "zero_record_sources": zero_record_sources,
        "storage_excluded_sources": list(
            storage_excluded_sources),
        "storage_excluded_count": len(storage_excluded_sources),
        "source_records": build_source_records(
            sources_report, prior_manifest,
            run_id=run_id, tick=started_at),
        "degraded_sources": degraded_entries,
        "prior_manifest": prior_manifest_block,
        "sources": sources_report,
        "objects": objects,
        "manifest_key": manifest_key_value,
        "manifest": manifest,
        "window_key": window_key,
        "duplicate_guard": duplicate_guard,
        "cap_usage": caps.usage(),
        "near_duplicate_hints": hints_all,
        "failures": failures,
        "cadence_state": cadence_state,
        # Explicit label: caller-held state is not proof cadence
        # held across runs (no durable store wired yet).
        "cadence_state_authority": CADENCE_STATE_AUTHORITY,
        "cadence_experiment": (
            {"enabled": False}
            if not cadence_validated.get("enabled") else {
                "enabled": True,
                "feeds": cadence_validated["feeds"],
                "variant": cadence_validated["variant"],
                "primary_go": cadence_validated["primary_go"],
                "harvest_owner":
                    cadence_validated["harvest_owner"],
                "warmup_seed_at":
                    cadence_validated["warmup_seed_at"],
                "config_expires_at":
                    cadence_validated["expires_at"],
                "clean_fetch_source":
                    cadence_validated["clean_fetch_source"],
                "safety_state": cadence_safety_state,
                "safety_state_authority":
                    CADENCE_STATE_AUTHORITY,
            }),
    }
