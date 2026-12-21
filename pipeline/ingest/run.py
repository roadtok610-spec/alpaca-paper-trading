"""One ingest run: fetch -> parse -> dedupe -> normalize -> batch ->
manifest, dry-run only in PR 1.

The run is fail-closed throughout: a tripped or unreadable kill
switch aborts before any fetch, a cap hit or counter failure stops
the run with zero further requests, and the 120-second in-run guard
aborts the tick. Nothing is written to Cloudflare — the writer is the
null writer, so would-be objects are recorded and writes_attempted is
always 0.

Known PR 1 limits (documented, not hidden): conditional-request state
and cross-run version linking are in-memory only, so a second run
re-fetches fresh and a version edit across runs is detected by a
record_id/content_hash mismatch in the manifests, not linked here.
Both land with scheduled runs (Phase 4).
"""
import json
import time
import uuid
from datetime import datetime, timezone

from .batcher import (
    batch_key,
    batch_records,
    build_manifest,
    manifest_key,
)
from .caps import (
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
from .normalize import build_normalized_record, build_raw_observation
from .registry import enabled_sources, feed_url
from .rss import FeedParseError, parse_rss
from .writer import WritePathUnavailable, make_writer
from pipeline.mock_r2 import MockR2


class _RunFailed(Exception):
    """The run failed; .reason names the failure for the report."""

    def __init__(self, reason, detail=None):
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


def _iso_z(moment):
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def apply_observations(prior_by_id, observations, *, source, feed_url,
                       fetched_at, registry_version):
    """Dedupe + version-link observations against prior records.

    Same identity + same content hash -> exact duplicate (counted,
    skipped). Same identity + changed hash -> new linked version.
    Returns (records, duplicates, near_duplicate_hints). Hints are
    evidence only and never suppress records.
    """
    from .canonical import canonicalize_url, content_hash, record_id

    records = []
    duplicates = 0
    for observation in observations:
        canonical_url = canonicalize_url(observation.link)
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
            version=version, previous_version=previous)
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
    return records, duplicates, hints


def run_ingest(*, registry, transport=None, store=None, mode="dry-run",
               writes_enabled=False, now=None, run_id=None,
               sleep=time.sleep, conditional_state=None,
               deadline_seconds=RUNTIME_SECONDS, caps=None):
    """Run one ingest tick; return the run report dict."""
    now = now or datetime.now(timezone.utc)
    started_at = _iso_z(now)
    compact = now.strftime("%Y%m%dT%H%M%SZ")
    date_str = now.strftime("%Y-%m-%d")
    run_id = run_id or "%s-%s" % (compact, uuid.uuid4().hex[:8])
    caps = caps or CapCounter()
    guard = RuntimeGuard(deadline_seconds=deadline_seconds)
    conditional_state = (conditional_state
                         if conditional_state is not None else {})
    store = store if store is not None else MockR2()
    transport = transport or UrllibTransport()

    sources_report = []
    failures = []
    hints_all = []
    objects = []
    manifest = None
    manifest_key_value = None
    outcome = "success"
    reason = None

    try:
        if mode == "write" and not writes_enabled:
            raise _RunFailed("writes_not_enabled",
                             "write mode requested but the repo variable "
                             "enabling writes is not set")
        enabled = enabled_sources(registry)
        if not enabled:
            raise _RunFailed("no_enabled_sources",
                             "registry has no enabled source")
        writer = make_writer(mode, writes_enabled, caps=caps)
        if store.kill_switch_tripped():
            raise _RunFailed("kill_switch_tripped",
                             "kill-switch flag is tripped or unreadable")
        prior_by_id = {}
        all_raw = []
        all_normalized = []
        last_fetch_at = None
        for entry in enabled:
            guard.check()
            url = feed_url(entry)
            interval = min_interval_seconds(
                entry["rate_limit_per_minute"])
            if last_fetch_at is not None:
                elapsed = time.monotonic() - last_fetch_at
                if elapsed < interval:
                    sleep(interval - elapsed)
            fetched_at = started_at
            limiter = HostLimiter(entry["max_concurrent"])
            with limiter.acquire(entry["host"]):
                result = fetch_feed(url, transport,
                                    conditional_state=conditional_state,
                                    sleep=sleep)
            last_fetch_at = time.monotonic()
            update_conditional_state(conditional_state, url, result)
            if result.not_modified:
                sources_report.append({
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
                })
                continue
            try:
                parsed = parse_rss(result.body, entry["family"])
            except FeedParseError as exc:
                raise _RunFailed("feed_parse_error", str(exc))
            records, duplicates, hints = apply_observations(
                prior_by_id, parsed.records, source=entry["family"],
                feed_url=url, fetched_at=fetched_at,
                registry_version=registry["version"])
            raw_obs = [build_raw_observation(
                obs, source=entry["family"], feed_url=url,
                fetched_at=fetched_at) for obs in parsed.records]
            all_raw.extend(raw_obs)
            all_normalized.extend(records)
            hints_all.extend(hints)
            failures.extend(parsed.failures)
            sources_report.append({
                "source": entry["id"],
                "family": entry["family"],
                "feed_url": url,
                "fetched_at": fetched_at,
                "items_seen": len(parsed.records) + len(parsed.failures),
                "records": len(records),
                "duplicates": duplicates,
                "failures": parsed.failures,
                "record_ids": [r["record_id"] for r in records],
                "content_hashes": [r["content_hash"] for r in records],
            })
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
        finished_at = _iso_z(now)
        manifest_key_value = manifest_key(compact, run_id)
        manifest = build_manifest(
            run_id=run_id, started_at=started_at,
            finished_at=finished_at, outcome="success", reason=None,
            sources=sources_report, objects=list(objects),
            cap_usage=caps.usage(),
            writes_attempted=writer.writes_attempted,
            near_duplicate_hints=hints_all, failures=failures,
            registry_version=registry["version"])
        body = json.dumps(manifest, sort_keys=True).encode("utf-8")
        writer.put(manifest_key_value, body,
                   content_type="application/json")
        objects.append({"key": manifest_key_value, "size": len(body),
                        "records": 0, "layer": "manifest"})
    except _RunFailed as exc:
        outcome = "failed"
        reason = exc.reason
        failures.append({"reason": exc.reason, "detail": exc.detail})
    except FetchError as exc:
        outcome = "failed"
        reason = "fetch_failed"
        failures.append({"reason": "fetch_failed",
                         "detail": str(exc)})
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

    return {
        "run_id": run_id,
        "started_at": started_at,
        "finished_at": _iso_z(now),
        "outcome": outcome,
        "reason": reason,
        "mode": mode,
        "writes_enabled": writes_enabled,
        "writes_attempted": 0,
        "sources": sources_report,
        "objects": objects,
        "manifest_key": manifest_key_value,
        "manifest": manifest,
        "cap_usage": caps.usage(),
        "near_duplicate_hints": hints_all,
        "failures": failures,
    }
