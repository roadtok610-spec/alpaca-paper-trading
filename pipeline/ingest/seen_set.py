"""Previous-tick seen-set carried in the ingest report artifact.

Primary locked bars Dec 28, 2026 (#pipeline ts 1798499222.191639,
amend ruling ts 1798502848.750999; Data ts 1798494493.437689 /
1798497967.467289, QA ts 1798495186.981819 / 1798498579.368989):
the fresh/new readout must be instrumented, not scoped down to a
manual --previous-report diff. State lives in the prior run's
``pipeline-ingest-report`` artifact (already uploaded
``if: always()``, 7-day retention, concurrency-serialized ticks):
no R2/curated write, no new storage surface, no evictable cache
and no silent cache fallback. Fetching it needs the deliberate
``actions: read`` widening pinned in pipeline-ingest.yml
(read-only, same repo, token scoped to the ingest step env).

Rules, all fixture-testable without a live artifact:

- Selection: the newest *completed* run of this workflow on
  ``main`` with run_id strictly before the current run. That run
  is the only candidate -- there is no walk-back. If it failed,
  its artifact is expired/missing/unparseable, it was a
  write-mode tick, or its embedded identity does not verify,
  the prior is ``prior_missing``: new counts are null (never 0,
  never all-new), a fresh seen-set is seeded stamped
  ``seeded_at``, and ``window_truncated`` stays true until the
  window fills. A feature-branch dispatch is never a candidate
  (selection is main-only), so it cannot poison the shadow
  seen-set; a write-mode tick on main *is* selected and then
  rejected by its embedded mode, which is the same
  prior_missing outcome, stated rather than skipped past.
- Embedded identity: every report carries
  ``identity = {github_run_id, github_run_attempt, tick_ts}``
  (tick_ts == started_at). Selection verifies it against the
  API run the artifact was fetched from; mismatch or missing
  identity on a report is prior_missing. Artifact name/metadata
  is never the identity source. A rerun of an older tick gets a
  new attempt and a later tick_ts, so it cannot rewind the
  seen-set past a newer tick: run_id ordering picks the newest
  run, and the embedded tick must be strictly earlier than the
  current tick, so a same-run rerun can never be its own prior.
- Seen-set: compact entries (record_id + canonical-URL hash +
  headline hash + first_seen_at + source; hashes only, no
  titles/bodies/raw URLs), schema- and hash-canonicalization-
  versioned, bounded by window (24 h) and max entries (10,000,
  oldest pruned first, prune counted). Size, window bounds,
  seeded_at and window_truncated render in the readout so a
  shrinking or reset seen-set is visible, not inferred from a
  first-seen spike.
- Per source: a throttled / cadence-skipped / auth-failed /
  parse-failed source carries its seen entries forward
  untouched and reports new = null with the named reason; other
  sources still compute. A source the seen-set was never seeded
  for -- not fetched on the prior_missing seed tick (cadence-
  skipped or throttled that tick), so it has neither carried
  entries nor a ``last_successful_fetch_ts`` in the prior --
  reports first_seen = null named
  ``seen_set_unseeded_for_source:...`` on its first fetched
  tick after the seed, never its whole window as all-new
  (measured 2026-12-30: the 23:15 UTC http_404 tick made
  23:30 UTC the seed tick, and the q30 sources not due that
  tick read first_seen 20/20, 15/15, 25/25, 28/30 at 23:45 UTC;
  Google, throttled on the seed tick, read 100/100 at
  00:00 UTC). That tick seeds the source, so the next fetched
  tick computes normally; duplicate evidence likewise excludes
  an unseeded source from its denominator.
  ``last_successful_fetch_ts`` and
  ``gap_seconds`` ride along so a rate over a gap is never
  silently read as a 15-minute rate. A source absent from the
  prior report (registry addition) reports null with
  ``source_absent_in_prior`` and seeds its entries, rather than
  resetting the whole seen-set or counting its first fetch as
  new supply.
- Duplicate evidence is reported separately as URL-only,
  headline-hash-only, and union counts over the current tick's
  fetched records (denominator stated), against the prior
  seen-set hashes.

Nothing here fails the tick: any fetch/parse/validation failure
degrades to prior_missing with a named reason.
"""

import hashlib
import io
import json
import re
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime, timedelta, timezone

SCHEMA_VERSION = "seen-set/v1"
# Canonical URL comes from canonicalizer/v1 (canonical.py); the
# headline normalization below is part of this version. A change
# to either silently resets duplicate detection, so the version
# rides with the schema version and a mismatch is prior_missing.
HASH_CANONICALIZATION_VERSION = "seen-hash/v1+canonicalizer/v1"
WINDOW_HOURS = 24
MAX_ENTRIES = 10000
ARTIFACT_NAME = "pipeline-ingest-report"
REPORT_FILENAME = "pipeline-ingest-report.json"
WORKFLOW_FILE = "pipeline-ingest.yml"

_FETCHED_OK = ("success", "not_modified")


def _iso_z(moment):
    return moment.astimezone(timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def parse_ts(value):
    """Aware datetime for an ISO-Z timestamp string, or None."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(
            value.strip().replace("Z", "+00:00")
            if value.strip().endswith("Z") else value.strip())
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def url_hash(canonical_url):
    """128-bit hash of an already-canonicalized URL."""
    digest = hashlib.sha256(
        (canonical_url or "").encode("utf-8")).hexdigest()
    return "sha256:" + digest[:32]


def headline_hash(title):
    """128-bit hash of the normalized headline (seen-hash/v1).

    NFC, casefold, whitespace collapse. No outlet-suffix
    stripping: that is a canonicalization decision that would
    need its own version bump and evidence.
    """
    text = unicodedata.normalize("NFC", title or "")
    text = re.sub(r"\s+", " ", text).casefold().strip()
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return "sha256:" + digest[:32]


def _is_str_list(value):
    return isinstance(value, list) and all(
        isinstance(item, str) for item in value)


def source_fetched_ok(entry):
    return entry.get("attempt_outcome") in _FETCHED_OK


def source_null_reason(entry):
    """Named reason a source's new count is null, or None."""
    if entry.get("throttled_skip") is True:
        return "throttled:%s" % (entry.get("throttle_reason")
                                  or "unknown")
    if entry.get("skipped_cadence") is True:
        return "skipped:%s" % (entry.get("cadence_skip_reason")
                                or "unknown")
    if entry.get("auth_failed") is True:
        return "auth_failed:%s" % (entry.get("auth_reason")
                                    or "unknown")
    outcome = entry.get("attempt_outcome")
    if outcome not in _FETCHED_OK:
        return str(outcome or "not_fetched")
    return None


def validate_prior_report(report, *, expected_run_id=None,
                          expected_attempt=None,
                          current_tick_ts=None):
    """(True, None) or (False, reason) for a prior tick report.

    Partial/malformed is prior_missing, never a partial diff:
    outcome must be success, mode dry-run, every source entry
    must carry aligned record_ids / canonical_url_hashes /
    headline_hashes string lists, the seen-set must be present
    and schema/hash-version current with well-formed entries,
    and the embedded identity must match the API run it was
    fetched from (when expected values are supplied) with a
    tick strictly earlier than the current tick.
    """
    if not isinstance(report, dict):
        return False, "prior_report_not_object"
    if report.get("outcome") != "success":
        return False, "prior_tick_not_success:%s" % (
            report.get("outcome") or "unknown")
    if report.get("mode") != "dry-run":
        return False, "prior_tick_not_dry_run:%s" % (
            report.get("mode") or "unknown")
    identity = report.get("identity")
    if not isinstance(identity, dict):
        return False, "prior_identity_missing"
    run_id = identity.get("github_run_id")
    attempt = identity.get("github_run_attempt")
    tick_ts = identity.get("tick_ts")
    if not isinstance(run_id, int) or isinstance(run_id, bool) \
            or not isinstance(attempt, int) \
            or isinstance(attempt, bool):
        return False, "prior_identity_malformed"
    if expected_run_id is not None and run_id != expected_run_id:
        return False, "prior_identity_run_mismatch"
    if expected_attempt is not None \
            and attempt != expected_attempt:
        return False, "prior_identity_attempt_mismatch"
    tick = parse_ts(tick_ts)
    if tick is None or tick_ts != report.get("started_at"):
        return False, "prior_identity_tick_mismatch"
    if current_tick_ts is not None:
        current = parse_ts(current_tick_ts) \
            if isinstance(current_tick_ts, str) \
            else current_tick_ts
        if current is not None and not tick < current:
            return False, "prior_tick_not_strictly_earlier"
    sources = report.get("sources")
    if not isinstance(sources, list) or not sources:
        return False, "prior_sources_missing"
    for entry in sources:
        if not isinstance(entry, dict) \
                or not isinstance(entry.get("source"), str):
            return False, "prior_source_malformed"
        ids = entry.get("record_ids")
        urls = entry.get("canonical_url_hashes")
        heads = entry.get("headline_hashes")
        if not _is_str_list(ids) or not _is_str_list(urls) \
                or not _is_str_list(heads) \
                or not (len(ids) == len(urls) == len(heads)):
            return False, "prior_source_ids_malformed:%s" % (
                entry.get("source"))
    seen = report.get("seen_set")
    if not isinstance(seen, dict):
        return False, "prior_seen_set_missing"
    if seen.get("schema_version") != SCHEMA_VERSION:
        return False, "prior_seen_set_schema_mismatch"
    if seen.get("hash_canonicalization_version") \
            != HASH_CANONICALIZATION_VERSION:
        return False, "prior_seen_set_hash_version_mismatch"
    entries = seen.get("entries")
    if not isinstance(entries, list) \
            or seen.get("size") != len(entries):
        return False, "prior_seen_set_size_mismatch"
    if parse_ts(seen.get("seeded_at")) is None:
        return False, "prior_seen_set_seeded_at_malformed"
    for item in entries:
        if not isinstance(item, dict) \
                or not all(isinstance(item.get(key), str)
                           and item.get(key)
                           for key in ("record_id", "source",
                                       "url_hash",
                                       "headline_hash")) \
                or parse_ts(item.get("first_seen_at")) is None:
            return False, "prior_seen_set_entry_malformed"
    # Data/QA #348 nit 3: a malformed (non-dict, or bad-value)
    # last_successful_fetch_ts is prior_missing here, so
    # build_tick_state's dict(...) can never raise on it --
    # the readout never fails the tick.
    last_success = seen.get("last_successful_fetch_ts")
    if not isinstance(last_success, dict) or any(
            not isinstance(name, str)
            or parse_ts(value) is None
            for name, value in last_success.items()):
        return False, "prior_seen_set_last_success_malformed"
    return True, None


def select_prior_run(runs, *, current_run_id):
    """The single prior candidate run dict, or (None, reason).

    Newest completed main run of this workflow with run_id
    strictly before the current run. No walk-back: a failed
    newest candidate is returned as the candidate and rejected
    by the caller as prior_missing, never skipped for an older
    success. Ordering is by run_id (monotonic); created_at is
    not trusted over it, and a rerun keeps its original run_id
    so it can never outrank a newer tick.
    """
    candidates = []
    for run in runs or []:
        if not isinstance(run, dict):
            continue
        if run.get("head_branch") != "main":
            continue
        if run.get("status") != "completed":
            continue
        run_id = run.get("id")
        if not isinstance(run_id, int) \
                or isinstance(run_id, bool):
            continue
        if current_run_id is not None \
                and not run_id < current_run_id:
            continue
        candidates.append(run)
    if not candidates:
        return None, "no_prior_run"
    return max(candidates, key=lambda run: run["id"]), None


class _NoAuthRedirect(urllib.request.HTTPRedirectHandler):
    """Strip Authorization on redirect (artifact download 302s
    to a signed URL on another host; the token never follows)."""

    def redirect_request(self, req, fp, code, msg, headers,
                         newurl):
        new = super().redirect_request(
            req, fp, code, msg, headers, newurl)
        if new is not None:
            new.remove_header("Authorization")
        return new


def _api_get(url, token, *, opener=None, timeout=20):
    request = urllib.request.Request(url, headers={
        "Authorization": "Bearer %s" % token,
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "alpaca-pipeline-ingest",
    })
    opener = opener or urllib.request.build_opener(
        _NoAuthRedirect())
    with opener.open(request, timeout=timeout) as response:
        return response.read()


def fetch_prior_report(*, repo, token, current_run_id,
                       opener=None):
    """(report_or_None, reason_or_None); never raises.

    Any failure is prior_missing with a named reason -- the
    readout state must never fail the tick, and there is no
    cache fallback to degrade to.
    """
    if not repo or not token or current_run_id is None:
        return None, "prior_fetch_not_configured"
    base = "https://api.github.com/repos/%s" % repo
    try:
        raw = _api_get(
            "%s/actions/workflows/%s/runs?branch=main"
            "&status=completed&per_page=20" % (base, WORKFLOW_FILE),
            token, opener=opener)
        runs = json.loads(raw.decode("utf-8")).get(
            "workflow_runs")
    except Exception as exc:  # noqa: BLE001 - degrade, named
        return None, "prior_runs_fetch_failed:%s" % (
            type(exc).__name__)
    run, reason = select_prior_run(
        runs, current_run_id=current_run_id)
    if run is None:
        return None, reason
    if run.get("conclusion") != "success":
        return None, "prior_tick_not_success:%s" % (
            run.get("conclusion") or "unknown")
    try:
        raw = _api_get(
            "%s/actions/runs/%d/artifacts?per_page=20"
            % (base, run["id"]), token, opener=opener)
        artifacts = json.loads(raw.decode("utf-8")).get(
            "artifacts") or []
    except Exception as exc:  # noqa: BLE001
        return None, "prior_artifacts_fetch_failed:%s" % (
            type(exc).__name__)
    artifact = None
    for item in artifacts:
        if isinstance(item, dict) \
                and item.get("name") == ARTIFACT_NAME:
            artifact = item
            break
    if artifact is None:
        return None, "prior_artifact_missing"
    if artifact.get("expired") is True:
        return None, "prior_artifact_expired"
    try:
        blob = _api_get(
            "%s/actions/artifacts/%d/zip" % (base, artifact["id"]),
            token, opener=opener)
        with zipfile.ZipFile(io.BytesIO(blob)) as archive:
            payload = archive.read(REPORT_FILENAME)
        report = json.loads(payload.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        return None, "prior_artifact_unparseable:%s" % (
            type(exc).__name__)
    ok, reason = validate_prior_report(
        report, expected_run_id=run["id"],
        expected_attempt=run.get("run_attempt"))
    if not ok:
        return None, reason
    return report, None


def build_tick_state(sources, *, tick_ts, prior_report=None,
                     prior_missing_reason=None):
    """(seen_set, fresh_new) for one tick.

    ``sources`` is the current tick's source report list (each
    entry aligned record_ids / canonical_url_hashes /
    headline_hashes). ``prior_report`` must already have passed
    validate_prior_report against this tick; anything else is
    prior_missing and seeds fresh.
    """
    tick = parse_ts(tick_ts)
    window_start = tick - timedelta(hours=WINDOW_HOURS)
    prior_ok = prior_report is not None
    if prior_ok:
        ok, reason = validate_prior_report(
            prior_report, current_tick_ts=tick)
        if not ok:
            prior_ok = False
            prior_missing_reason = reason
    if prior_ok:
        prior_seen = prior_report["seen_set"]
        seeded_at = prior_seen["seeded_at"]
        entries = [dict(item) for item in prior_seen["entries"]
                   if parse_ts(item["first_seen_at"])
                   >= window_start]
        pruned_window = len(prior_seen["entries"]) - len(entries)
        last_success = dict(
            prior_seen.get("last_successful_fetch_ts") or {})
        prior_sources = {entry["source"]: entry
                         for entry in prior_report["sources"]}
    else:
        seeded_at = tick_ts
        entries = []
        pruned_window = 0
        last_success = {}
        prior_sources = {}
        if not prior_missing_reason:
            prior_missing_reason = "no_prior_report"
    # Coverage snapshot before this tick mutates last_success:
    # a source with neither carried entries nor a prior
    # last_successful_fetch_ts was never seeded into this
    # seen-set (not fetched on the seed tick), so a first_seen
    # diff for it would read its whole window as all-new.
    prior_entry_sources = {item["source"] for item in entries}
    prior_last_success = set(last_success)
    by_id = {item["record_id"]: item for item in entries}
    prior_ids = set(by_id)
    prior_url_hashes = {item["url_hash"] for item in entries}
    prior_headline_hashes = {item["headline_hash"]
                             for item in entries}

    per_source = {}
    totals = {"new_vs_previous_tick": 0, "first_seen": 0,
              "computable_sources": 0, "null_sources": 0,
              "first_seen_computable_sources": 0,
              "first_seen_null_sources": 0}
    duplicates = {"denominator": 0, "url_only": 0,
                  "headline_only": 0, "union": 0}
    for entry in sources:
        name = entry.get("source")
        if not isinstance(name, str):
            continue
        ids = entry.get("record_ids") \
            if _is_str_list(entry.get("record_ids")) else []
        urls = entry.get("canonical_url_hashes") \
            if _is_str_list(
                entry.get("canonical_url_hashes")) else []
        heads = entry.get("headline_hashes") \
            if _is_str_list(entry.get("headline_hashes")) else []
        aligned = len(ids) == len(urls) == len(heads)
        previous_success = last_success.get(name)
        gap = None
        if parse_ts(previous_success) is not None:
            gap = int((tick - parse_ts(
                previous_success)).total_seconds())
        info = {"new_vs_previous": None, "first_seen": None,
                "null_reason": None,
                "last_successful_fetch_ts": previous_success,
                "gap_seconds": gap}
        null_reason = source_null_reason(entry)
        if not aligned:
            null_reason = null_reason or "current_ids_malformed"
        if not prior_ok:
            info["null_reason"] = "prior_missing:%s" % (
                prior_missing_reason)
        elif null_reason is not None:
            info["null_reason"] = null_reason
        elif name not in prior_sources:
            info["null_reason"] = "source_absent_in_prior"
        else:
            prior_entry = prior_sources[name]
            if source_fetched_ok(prior_entry):
                info["new_vs_previous"] = len(
                    set(ids) - set(prior_entry["record_ids"]))
            else:
                # Prior tick did not fetch this source; its
                # record_ids are empty by construction, so a
                # diff would read as all-new. first_seen against
                # the carried seen-set still computes -- unless
                # the seen-set was never seeded for this source
                # (below), when there is nothing carried to
                # diff against.
                info["null_reason"] = \
                    "prior_source_not_fetched:%s" % (
                        source_null_reason(prior_entry)
                        or "unknown")
            if name in prior_entry_sources \
                    or name in prior_last_success:
                info["first_seen"] = len(set(ids) - prior_ids)
            else:
                # Unseeded source: null, never all-new. This
                # tick's fetch seeds it (below), so the next
                # fetched tick computes against real coverage.
                info["null_reason"] = \
                    "seen_set_unseeded_for_source:%s" % (
                        source_null_reason(prior_entry)
                        or "not_fetched_on_seed_tick")
        if info["new_vs_previous"] is not None:
            totals["new_vs_previous_tick"] += \
                info["new_vs_previous"]
            totals["computable_sources"] += 1
        else:
            totals["null_sources"] += 1
        if info["first_seen"] is not None:
            totals["first_seen"] += info["first_seen"]
            totals["first_seen_computable_sources"] += 1
        else:
            totals["first_seen_null_sources"] += 1
        if source_fetched_ok(entry) and aligned:
            last_success[name] = tick_ts
            info["last_successful_fetch_ts"] = tick_ts
            if prior_ok and name in prior_sources and (
                    name in prior_entry_sources
                    or name in prior_last_success):
                # An unseeded source has no carried hashes to
                # match against; counting it would dilute the
                # duplicate rate with guaranteed non-matches.
                for rid, url, head in zip(ids, urls, heads):
                    duplicates["denominator"] += 1
                    if rid in prior_ids:
                        continue
                    by_url = url in prior_url_hashes
                    by_head = head in prior_headline_hashes
                    if by_url and by_head:
                        duplicates["union"] += 1
                    elif by_url:
                        duplicates["url_only"] += 1
                        duplicates["union"] += 1
                    elif by_head:
                        duplicates["headline_only"] += 1
                        duplicates["union"] += 1
            # Seed/extend the seen-set from every fetched source,
            # including a prior_missing seed tick and a source
            # absent from the prior: first_seen_at is this tick
            # for records not already carried.
            for rid, url, head in zip(ids, urls, heads):
                if rid not in by_id:
                    item = {"record_id": rid, "source": name,
                            "url_hash": url,
                            "headline_hash": head,
                            "first_seen_at": tick_ts}
                    entries.append(item)
                    by_id[rid] = item
        per_source[name] = info

    pruned_cap = 0
    if len(entries) > MAX_ENTRIES:
        entries.sort(key=lambda item: (
            item["first_seen_at"], item["record_id"]))
        pruned_cap = len(entries) - MAX_ENTRIES
        entries = entries[pruned_cap:]
    entries.sort(key=lambda item: (
        item["first_seen_at"], item["source"],
        item["record_id"]))
    seeded = parse_ts(seeded_at)
    window_truncated = bool(
        pruned_cap
        or seeded is None
        or seeded + timedelta(hours=WINDOW_HOURS) > tick)
    seen_set = {
        "schema_version": SCHEMA_VERSION,
        "hash_canonicalization_version":
            HASH_CANONICALIZATION_VERSION,
        "window_hours": WINDOW_HOURS,
        "max_entries": MAX_ENTRIES,
        "seeded_at": seeded_at,
        "window_start": _iso_z(window_start),
        "window_end": tick_ts,
        "window_truncated": window_truncated,
        "size": len(entries),
        "pruned_window": pruned_window,
        "pruned_cap": pruned_cap,
        "last_successful_fetch_ts": last_success,
        "entries": entries,
    }
    fresh_new = {
        "prior_status": "ok" if prior_ok else "prior_missing",
        "prior_missing_reason": (None if prior_ok
                                 else prior_missing_reason),
        "prior_tick_ts": (prior_report.get("started_at")
                          if prior_ok else None),
        "new_vs_previous_tick": (
            totals["new_vs_previous_tick"]
            if totals["computable_sources"] else None),
        # Data/QA #348 nit 1: prior-ok with zero first-seen-
        # computable sources (e.g. all throttled) is null,
        # never a false 0. Nit 2: the computable/null split
        # rides along so the headline can qualify a partial
        # first_seen the same way it qualifies new.
        "first_seen": (totals["first_seen"]
                       if totals[
                           "first_seen_computable_sources"]
                       else None),
        "computable_sources": totals["computable_sources"],
        "null_sources": totals["null_sources"],
        "first_seen_computable_sources":
            totals["first_seen_computable_sources"],
        "first_seen_null_sources":
            totals["first_seen_null_sources"],
        "duplicates_vs_seen": duplicates if prior_ok else None,
        "per_source": per_source,
    }
    return seen_set, fresh_new
