"""Capped ``$GITHUB_STEP_SUMMARY`` readout for pipeline reports.

Ben ruling Dec 25, 2026 (via Data, #pipeline ts 1798260723.779639):
artifact-zip download stays blocked for agents, so each pipeline
workflow that emits a report JSON also appends a capped summary of
that report to the run's step summary -- the human/agent readout on
the run page itself, no artifact download needed. This module is
that readout for ``pipeline-triage.yml`` (the cycle-2 blocker) and,
through the same allowlisted generic path, the ingest / dedupe /
deletion report workflows.

Contract, pinned by tests:

- Output is markdown, at most ``MAX_SUMMARY_BYTES`` (8 KiB) of
  UTF-8, always. Per-survivor rows are dropped from the end with a
  counted truncation note before the hard cap is reached.
- Allowlist rendering only: fields not named here never render, so
  a future report field (or an ID list such as the persisted
  triage report's ``reject_ids`` / ``already_curated_ids``, or the
  audit sample IDs) cannot leak into the summary by accident. No
  article bodies, no secrets, no full reject ID list.
- Untrusted strings (outlet names, reasons) are sanitized for
  markdown tables and length-capped per field, link syntax
  included. The report ``detail`` field never renders: at some
  call sites it is ``str(exc)``, not clean by construction.
- Completeness and scrape counts are equation-checked in the
  readout; counts that do not foot render EQUATION MISMATCH
  even when the report claims complete.
- Ingest reports render per-source fetched-article counts
  (items_seen / records / dropped_stale / duplicates, throttled
  and cadence-skipped sources with their named reason) plus a
  total line equation-checked against the report's top-level
  records count. The fresh/new number is first-class (Ben
  assignment Dec 28, 2026, via Primary #pipeline ts
  1798480746.884839): published_in_last_15m counts records whose
  published_at_raw falls in [started_at - 15m, started_at],
  computed in-run, future-dated counted separately;
  new_vs_previous_tick / first_seen render from the report's
  embedded fresh_new state, computed by seen_set.py against
  the previous tick's ingest-report artifact (identity-verified,
  no walk-back; a missing/partial/failed prior is
  prior_missing with null counts, never all-new, and a
  prior-ok tick with zero computable sources renders null
  named no-computable-sources, never a false 0; partial
  totals carry a partial qualifier). Reports without embedded
  state fall back to a previous tick report supplied via
  --previous-report, named not computable otherwise -- the
  readout never invents the diff. Record IDs themselves never
  render, only counts.
- Bounded pagination (pagination.py; Primary ruling #pipeline
  ts 1798513727.664059) renders per paginated source
  (pages_fetched/page_cap, stop_reason, truncated=true/false
  with no invented missed count, late_arrivals, cross-page
  duplicates, payload_bytes/fetch_seconds) plus one aggregate
  pagination line (pages, cap hits, truncated sources,
  stop_reason counts) so market-hours truncation is observable
  against first_seen in the same readout.
- Contained degradation is named at the top, not buried in
  per-source rows: the report's named-source lists
  (``throttled_sources``, ``failed_sources``,
  ``auth_failed_sources``, ``storage_excluded_sources``,
  ``zero_record_sources``)
  render with their source IDs and counts (``none (0)`` when
  empty), ``failures`` renders as a count with reason tallies
  (never ``detail``), and any non-empty list adds a
  ``degraded:`` line so a success-outcome tick that lost
  sources to throttling/isolation cannot read as clean (QA
  morning report Dec 31, 2026: Google News throttled 7 ticks
  with ``failures[]`` empty). These lists were previously in
  the scalar allowlist, where the scalar renderer silently
  dropped them.
- Dedupe/close index gaps render as counts + reasons only
  (``index_gap_count``, ``degraded_zero_filtration``, close
  ``index_gap`` reason/run count), never gap details or IDs,
  so a degraded zero-filtration tick cannot read as clean
  success in the capped summary the overnight watcher scans.
- The CLI never fails the job: a missing, unreadable, or malformed
  report renders a named fallback line, and the process exits 0.
  The summary is a readout, not a gate; the dispatch step's own
  outcome stays the outcome of record. Workflows run it with
  ``if: always()`` after the dispatch step.
"""

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

MAX_SUMMARY_BYTES = 8192
_FIELD_CAP = 120

# Top-level scalar fields rendered for any pipeline report, in
# display order. Anything not listed (lists, nested report bodies,
# unknown future fields) is never rendered.
_SCALAR_FIELDS = (
    "outcome", "reason", "run_id", "date", "mode", "dry_run",
    "window_key",
    "manifest_key", "rejects_key", "reject_log_lines",
    "triage_report_key", "writes_attempted", "deletes_attempted",
    "items_seen", "records_written", "bytes_written",
    # Dedupe-into-ingest readout (option B): counts and the
    # block binding only, never ID lists.
    "new", "already_curated", "resurfaced",
    "enumeration_complete", "curation_bound_tick",
    "dedupe_block_key",
)
# Named-source lists rendered by _degradation_lines, in display
# order. Lists, not scalars: keeping them in _SCALAR_FIELDS
# silently dropped them (the scalar renderer skips non-scalars).
_SOURCE_LIST_FIELDS = (
    "throttled_sources", "failed_sources",
    "auth_failed_sources", "storage_excluded_sources",
    "zero_record_sources",
)
_SOURCE_LIST_CAP = 24
# Nested counter dicts rendered as ``key=value`` pairs; only
# int/bool values inside them render.
_COUNTER_FIELDS = ("cap_usage", "usage")


def _clean(value, cap=_FIELD_CAP):
    """One markdown-safe, length-capped field."""
    text = "" if value is None else str(value)
    text = " ".join(text.split())
    for char in ("|", "`", "<", ">", "[", "]", "(", ")"):
        text = text.replace(char, "/")
    if len(text) > cap:
        text = text[:cap - 1] + "…"
    return text


def _is_count(value):
    # Counts are never negative: a negative value is
    # malformed readout input, not a count to render
    # (#417 readout nit; same shape as manifest_delta).
    return isinstance(value, int) \
        and not isinstance(value, bool) and value >= 0


def _counter_line(name, counters):
    if not isinstance(counters, dict):
        return None
    pairs = [
        "%s=%s" % (_clean(key, 60), counters[key])
        for key in sorted(counters)
        if _is_count(counters[key])
    ]
    if not pairs:
        return None
    return "- %s: %s" % (name, ", ".join(pairs))


def _reason_counts(name, counts):
    if not isinstance(counts, dict) or not counts:
        return None
    pairs = [
        "%s=%s" % (_clean(key, 60), counts[key])
        for key in sorted(counts, key=lambda k: str(k))
        if _is_count(counts[key])
    ]
    if not pairs:
        return None
    return "- %s: %s" % (name, ", ".join(pairs))



def _source_list_line(name, value):
    """One named-source list line, or None if not a list."""
    if not isinstance(value, list):
        return None
    names = [_clean(item, 60) for item in value
             if isinstance(item, str) and item]
    unnamed = len(value) - len(names)
    shown = names[:_SOURCE_LIST_CAP]
    rendered = ", ".join(shown) if shown else "none"
    if len(names) > _SOURCE_LIST_CAP:
        rendered += ", +%d more" % (len(names) - _SOURCE_LIST_CAP)
    line = "- %s: %s (%d)" % (name, rendered, len(value))
    if unnamed:
        line += " [%d unnamed]" % unnamed
    return line


def _failures_line(value):
    """Top-level failures as count + reason tallies, no detail."""
    if not isinstance(value, list):
        return None
    if not value:
        return "- failures: 0"
    reasons = {}
    for failure in value:
        if isinstance(failure, dict) and isinstance(
                failure.get("reason"), str) and failure["reason"]:
            reason = _clean(failure["reason"], 40)
            reasons[reason] = reasons.get(reason, 0) + 1
    line = "- failures: %d" % len(value)
    if reasons:
        line += " (%s)" % ", ".join(
            "%s=%d" % (reason, reasons[reason])
            for reason in sorted(reasons))
    unnamed = len(value) - sum(reasons.values())
    if unnamed:
        line += " [%d unnamed]" % unnamed
    return line


def _degradation_lines(report):
    """Named-source lists + failures + degraded headline.

    The degraded line fires on any non-empty named-source list
    regardless of outcome: a success tick that lost sources is
    contained, not clean, and the readout must say so where a
    scanner looks first. Outcome itself is unchanged.
    """
    lines = []
    degraded = []
    for key in _SOURCE_LIST_FIELDS:
        if key not in report:
            continue
        line = _source_list_line(key, report[key])
        if line is None:
            continue
        lines.append(line)
        if report[key]:
            degraded.append("%s=%d" % (key, len(report[key])))
    line = _failures_line(report.get("failures"))
    if line is not None:
        lines.append(line)
    if degraded:
        lines.insert(0, "- degraded: %s (contained; outcome "
                        "unchanged)" % ", ".join(degraded))
    return lines


def _duplicate_guard_line(report):
    guard = report.get("duplicate_guard")
    if not isinstance(guard, dict):
        return None
    status = guard.get("status")
    if not isinstance(status, str) or not status:
        return None
    line = "- duplicate_guard: %s" % _clean(status, 60)
    if guard.get("force") is True:
        line += " (force)"
    superseded = guard.get("superseded_claim_keys")
    if isinstance(superseded, list) and superseded:
        line += " superseded_claims=%d (%s)" % (
            len(superseded),
            ", ".join(_clean(k, 80) for k in superseded[:3]))
    existing = guard.get("existing_claim_keys")
    if isinstance(existing, list) and existing \
            and status != "forced":
        line += " existing_claims=%d" % len(existing)
    return line


def _index_gap_lines(report):
    """Dedupe/close index-gap visibility, counts/reasons only.

    Gap ``detail`` strings and run IDs never render (detail is
    not clean by construction); reasons are sanitized/capped.
    """
    lines = []
    decision_index = report.get("decision_index")
    if isinstance(decision_index, dict):
        gap_count = decision_index.get("index_gap_count")
        gaps = decision_index.get("index_gaps")
        if not _is_count(gap_count) and isinstance(gaps, list):
            gap_count = len(gaps)
        if _is_count(gap_count):
            degraded = decision_index.get(
                "degraded_zero_filtration")
            if not isinstance(degraded, bool):
                degraded = report.get("degraded_zero_filtration")
            line = "- index_gap_count: %d" % gap_count
            if isinstance(degraded, bool):
                line += " degraded_zero_filtration=%s" % (
                    "true" if degraded else "false")
            surviving = decision_index.get(
                "surviving_decision_triples")
            if _is_count(surviving):
                line += (" surviving_decision_triples=%d"
                         % surviving)
            if isinstance(gaps, list) and gaps:
                reasons = {}
                for gap in gaps:
                    if isinstance(gap, dict) and isinstance(
                            gap.get("reason"), str):
                        reason = _clean(gap["reason"], 60)
                        reasons[reason] = reasons.get(reason, 0) + 1
                if reasons:
                    line += " reasons: " + ", ".join(
                        "%s=%d" % (reason, reasons[reason])
                        for reason in sorted(reasons))
            lines.append(line)
    elif isinstance(report.get("degraded_zero_filtration"), bool):
        lines.append(
            "- degraded_zero_filtration: %s" % (
                "true" if report["degraded_zero_filtration"]
                else "false"))
    close_gap = report.get("index_gap")
    if isinstance(close_gap, dict):
        line = "- close_index_gap: present"
        reason = close_gap.get("reason")
        if isinstance(reason, str) and reason:
            line += " reason=%s" % _clean(reason, 60)
        run_ids = close_gap.get("run_ids")
        if isinstance(run_ids, list):
            line += " run_count=%d" % len(run_ids)
        lines.append(line)
    elif close_gap is None and "index_gap" in report:
        lines.append("- close_index_gap: none")
    return lines


_AUDIT_WARNING_STRATA = ("headline_rejects",
                         "not_selected_below_pool")
_AUDIT_WARNING_REASONS = frozenset({
    "requested_below_spec_with_non_empty_strata",
    "sampled_below_min_spec_stratum_size:headline_rejects",
    "sampled_below_min_spec_stratum_size:"
    "not_selected_below_pool",
})


def _audit_sample_warning_line(report):
    """Below-spec audit warning readout (Primary ruling
    #curation ts 1798787170.591359): counts only, allowlisted
    warning/reason names, never sample IDs. A malformed or
    absent warning renders nothing -- the summary is a
    readout, not a gate."""
    sampling = report.get("false_negative_sampling")
    if not isinstance(sampling, dict):
        return None
    warning = sampling.get("audit_sample_size_warning")
    if not isinstance(warning, dict) \
            or warning.get("warning") \
            != "audit_sample_size_below_spec":
        return None
    requested = warning.get("requested_audit_sample_size")
    spec = warning.get("spec_audit_sample_size")
    strata = warning.get("strata_sizes")
    sampled = warning.get("sampled_counts")
    if not _is_count(requested) or not _is_count(spec) \
            or not isinstance(strata, dict) \
            or not isinstance(sampled, dict) \
            or not all(_is_count(strata.get(k))
                       and _is_count(sampled.get(k))
                       for k in _AUDIT_WARNING_STRATA):
        return None
    line = ("- WARNING audit_sample_size_below_spec: "
            "requested=%d spec=%d strata %s sampled %s"
            % (requested, spec,
               " ".join("%s=%d" % (k, strata[k])
                        for k in _AUDIT_WARNING_STRATA),
               " ".join("%s=%d" % (k, sampled[k])
                        for k in _AUDIT_WARNING_STRATA)))
    reasons = warning.get("reasons")
    if isinstance(reasons, list):
        # Dedupe before rendering, first occurrence wins
        # (#417 readout nit); non-string reasons drop
        # instead of raising on the allowlist lookup.
        known = list(dict.fromkeys(
            r for r in reasons
            if isinstance(r, str)
            and r in _AUDIT_WARNING_REASONS))
        if known:
            line += " reasons: " + ", ".join(known)
    return line


def _completeness_line(report):
    completeness = report.get("completeness")
    if not isinstance(completeness, dict):
        return None
    keys = ("items_seen", "headline_rejects", "survivors",
            "already_curated")
    if not all(_is_count(completeness.get(k)) for k in keys):
        return None
    below = completeness.get("not_selected_below_pool")
    if _is_count(below):
        line = (
            "- exact cover: items_seen=%d = headline_rejects=%d "
            "+ ranked_pool=%d + not_selected_below_pool=%d + "
            "already_curated=%d"
            % (completeness["items_seen"],
               completeness["headline_rejects"],
               completeness["survivors"], below,
               completeness["already_curated"]))
        total = (completeness["headline_rejects"]
                 + completeness["survivors"] + below
                 + completeness["already_curated"])
    else:
        line = (
            "- exact cover: items_seen=%d = headline_rejects=%d + "
            "survivors=%d + already_curated=%d"
            % tuple(completeness[k] for k in keys))
        total = (completeness["headline_rejects"]
                 + completeness["survivors"]
                 + completeness["already_curated"])
    if completeness["items_seen"] != total:
        # The equation is checked, not trusted (#317 nit): a
        # complete=True flag cannot paper over counts that do
        # not foot.
        line += " (EQUATION MISMATCH)"
    elif completeness.get("complete") is True:
        line += " (complete)"
    elif completeness.get("complete") is False:
        line += " (INCOMPLETE)"
    return line


def _scrape_lines(report):
    scrape = report.get("scrape")
    if not isinstance(scrape, dict):
        return [], []
    lines = []
    keys = ("survivors", "scraped", "failed", "deferred_cap")
    if all(_is_count(scrape.get(k)) for k in keys):
        not_target = scrape.get(
            "not_attempted_target_reached", 0)
        not_time = scrape.get("not_attempted_time_budget", 0)
        if not _is_count(not_target):
            not_target = 0
        if not _is_count(not_time):
            not_time = 0
        materialized = scrape.get("body_materialized", 0)
        if not _is_count(materialized):
            materialized = 0
        materialized_existing = scrape.get(
            "body_materialized_existing", 0)
        if not _is_count(materialized_existing):
            materialized_existing = 0
        body_in_record = materialized + materialized_existing
        if not body_in_record:
            # Pre-materialization reports (#331 shape).
            legacy = scrape.get("body_in_record", 0)
            body_in_record = legacy if _is_count(legacy) else 0
        line = (
            "- scrape: survivors=%d scraped=%d failed=%d "
            "deferred_cap=%d" % tuple(scrape[k] for k in keys))
        if body_in_record:
            line += (" body_materialized=%d "
                     "body_materialized_existing=%d"
                     % (materialized, materialized_existing))
        if not_target or not_time:
            line += (
                " not_attempted_target_reached=%d "
                "not_attempted_time_budget=%d"
                % (not_target, not_time))
        if scrape["survivors"] != (
                scrape["scraped"] + scrape["failed"]
                + scrape["deferred_cap"] + not_target
                + not_time + body_in_record):
            line += " (scrape EQUATION MISMATCH)"
        elif scrape.get("complete") is True:
            line += " (complete)"
        lines.append(line)
    stop = scrape.get("stop_reason")
    if isinstance(stop, str) and stop:
        lines.append("- stop_reason: %s" % _clean(stop, 40))
    tranches = scrape.get("tranches")
    if isinstance(tranches, list):
        for tranche in tranches:
            if not isinstance(tranche, dict):
                continue
            tkeys = ("tranche", "attempted", "stored",
                     "failed", "deferred_cap")
            if all(_is_count(tranche.get(k)) for k in tkeys):
                rate = tranche.get("fetch_rate")
                lines.append(
                    "- tranche %d: attempted=%d stored=%d "
                    "failed=%d deferred_cap=%d fetch_rate=%s"
                    % (tranche["tranche"],
                       tranche["attempted"], tranche["stored"],
                       tranche["failed"],
                       tranche["deferred_cap"],
                       rate if isinstance(rate, (int, float))
                       and not isinstance(rate, bool)
                       else "n/a"))
    decode = scrape.get("decode")
    if isinstance(decode, dict):
        dkeys = ("attempted", "resolved", "failed")
        if all(_is_count(decode.get(k)) for k in dkeys):
            lines.append(
                "- decode: attempted=%d resolved=%d failed=%d"
                % tuple(decode[k] for k in dkeys))
        line = _reason_counts(
            "decode failures by reason",
            decode.get("failures_by_reason"))
        if line:
            lines.append(line)
        breakage = decode.get("breakage")
        if isinstance(breakage, dict) and breakage.get("signal"):
            lines.append(
                "- decode breakage: %s (dominant_reason=%s, "
                "failed=%s)" % (
                    _clean(breakage.get("signal"), 60),
                    _clean(breakage.get("dominant_reason"), 60),
                    _clean(breakage.get("failed"), 20)))
    for name, key in (("scrape failures by reason",
                       "failures_by_reason"),
                      ("scrape failures by outlet",
                       "failures_by_outlet")):
        line = _reason_counts(name, scrape.get(key))
        if line:
            lines.append(line)
    fetch_keys = ("robots_fetches", "article_fetches",
                  "scrape_budget")
    if any(_is_count(scrape.get(k)) for k in fetch_keys):
        lines.append("- fetches: " + ", ".join(
            "%s=%s" % (k, scrape[k]) for k in fetch_keys
            if _is_count(scrape.get(k))))
    line = _counter_line("scrape cap_usage",
                         scrape.get("cap_usage"))
    if line:
        lines.append(line)

    rows = []
    results = scrape.get("results")
    if isinstance(results, list):
        for entry in results:
            if not isinstance(entry, dict):
                continue
            rows.append("| %s | %s | %s | %s | %s |" % (
                _clean(entry.get("article_id"), 80),
                _clean(entry.get("outlet"), 60),
                _clean(entry.get("status"), 40),
                _clean(entry.get("reason"), 60) or "-",
                _clean(entry.get("decode_reason"), 60) or "-",
            ))
    return lines, rows


FRESH_WINDOW = timedelta(minutes=15)


def _parse_published(value):
    """Aware datetime for a published_at_raw string, or None.

    ISO-8601 (EDGAR/Alpaca) and RFC-822 (RSS pubDate) both occur.
    A date with no time of day is not parseable for freshness:
    midnight would be a guess, and a guessed fresh count is
    worse than a counted unparseable. Naive values are read as
    UTC (feed timestamps that omit an offset are GMT in every
    registered feed's practice).
    """
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        return None
    parsed = None
    try:
        parsed = datetime.fromisoformat(
            text.replace("Z", "+00:00")
            if text.endswith("Z") else text)
    except ValueError:
        try:
            parsed = parsedate_to_datetime(text)
        except (TypeError, ValueError):
            return None
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _previous_ids(previous):
    """(ids_by_source_or_None, prior_missing_reason_or_None).

    ``previous`` is None (none supplied), a report dict, or the
    ("__prior_missing__", reason) sentinel from _load_previous
    for a supplied-but-unreadable file. A supplied report whose
    sources are missing/malformed -- including any source entry
    without a record_ids string list -- is prior_missing, never
    a partial diff against an empty set (Data BLOCK on #348,
    #prs ts 1798501710.427329).
    """
    if previous is None:
        return None, None
    if isinstance(previous, tuple) and len(previous) == 2 \
            and previous[0] == "__prior_missing__":
        return None, previous[1]
    if not isinstance(previous, dict) \
            or not isinstance(previous.get("sources"), list) \
            or not previous["sources"]:
        return None, "previous_report_malformed"
    ids = {}
    for entry in previous["sources"]:
        if not isinstance(entry, dict) \
                or not isinstance(entry.get("source"), str) \
                or not isinstance(entry.get("record_ids"), list) \
                or not all(isinstance(rid, str)
                           for rid in entry["record_ids"]):
            return None, "previous_source_ids_malformed:%s" % (
                entry.get("source")
                if isinstance(entry, dict) else "unknown")
        ids[entry["source"]] = set(entry["record_ids"])
    return ids, None


def _source_lines(report, previous):
    """Per-source ingest readout lines, or [] for other reports."""
    sources = report.get("sources")
    if not isinstance(sources, list):
        return []
    entries = [s for s in sources if isinstance(s, dict)
               and isinstance(s.get("source"), str)]
    if not entries:
        return []
    started = _parse_published(report.get("started_at"))
    fresh_new = report.get("fresh_new")
    if not isinstance(fresh_new, dict):
        fresh_new = None
    seen_set = report.get("seen_set")
    if not isinstance(seen_set, dict):
        seen_set = None
    previous_ids, prior_missing_reason = (None, None) \
        if fresh_new is not None else _previous_ids(previous)
    totals = {"items_seen": 0, "records": 0, "dropped_stale": 0,
              "duplicates": 0, "dropped_unparseable_date": 0,
              "filtered_form_mismatch": 0,
              "throttled": 0, "skipped": 0, "auth_failed": 0,
              "source_failed": 0,
              "not_modified": 0, "fresh": 0, "future": 0,
              "unparseable": 0, "new": 0, "new_sources": 0,
              "null_sources": 0}
    pagination_totals = {"sources": 0, "pages_fetched": 0,
                         "page_cap_hits": 0,
                         "truncated_sources": 0,
                         "late_arrivals": 0,
                         "late_null_sources": 0,
                         "stop_reasons": {}}
    per_source = []
    for entry in entries:
        counts = {}
        for key in ("items_seen", "records", "dropped_stale",
                    "duplicates", "dropped_unparseable_date",
                    "filtered_form_mismatch"):
            value = entry.get(key)
            counts[key] = value if _is_count(value) else 0
            totals[key] += counts[key]
        fresh = 0
        future = 0
        published = entry.get("published_at_raw")
        if started is not None and isinstance(published, list):
            for raw in published:
                moment = _parse_published(raw)
                if moment is None:
                    totals["unparseable"] += 1
                elif moment > started:
                    # Zero clock-skew allowance, named: a
                    # future-dated record is not fresh supply.
                    future += 1
                elif moment >= started - FRESH_WINDOW:
                    fresh += 1
        totals["fresh"] += fresh
        totals["future"] += future
        line = ("- %s: items_seen=%d records=%d dropped_stale=%d "
                "duplicates=%d dropped_unparseable_date=%d" % (
                    _clean(entry["source"], 60),
                    counts["items_seen"], counts["records"],
                    counts["dropped_stale"], counts["duplicates"],
                    counts["dropped_unparseable_date"]))
        # EDGAR prefix-match spill, rendered only when present
        # so zero-spill readouts keep their exact prior shape;
        # when present it is part of the items_seen footing.
        if counts["filtered_form_mismatch"]:
            line += (" filtered_form_mismatch=%d"
                     % counts["filtered_form_mismatch"])
        if started is not None:
            line += " published_in_last_15m=%d" % fresh
            if future:
                line += " published_future_dated=%d" % future
        if fresh_new is not None:
            info = (fresh_new.get("per_source") or {}).get(
                entry["source"]) or {}
            new = info.get("new_vs_previous")
            first = info.get("first_seen")
            if _is_count(new):
                line += " new_vs_previous=%d" % new
            if _is_count(first):
                line += " first_seen=%d" % first
            if not _is_count(new):
                totals["null_sources"] += 1
                if info.get("null_reason"):
                    line += " new=null (%s)" % _clean(
                        info["null_reason"], 80)
            gap = info.get("gap_seconds")
            if _is_count(gap) and gap > 900:
                line += " gap_seconds=%d" % gap
        elif previous_ids is not None:
            if entry["source"] not in previous_ids:
                totals["null_sources"] += 1
                line += (" new=null "
                         "(source_absent_in_prior)")
            else:
                ids = entry.get("record_ids")
                current = {rid for rid in ids
                           if isinstance(rid, str)} \
                    if isinstance(ids, list) else set()
                new = len(current
                          - previous_ids[entry["source"]])
                totals["new"] += new
                totals["new_sources"] += 1
                line += " new_vs_previous=%d" % new
        if entry.get("throttled_skip") is True:
            totals["throttled"] += 1
            line += " throttled=%s" % _clean(
                entry.get("throttle_reason"), 40)
        elif entry.get("skipped_cadence") is True:
            totals["skipped"] += 1
            line += " skipped=%s" % _clean(
                entry.get("cadence_skip_reason"), 40)
        elif entry.get("auth_failed") is True:
            totals["auth_failed"] += 1
            line += " auth_failed=%s" % _clean(
                entry.get("auth_reason"), 40)
        elif entry.get("source_failed") is True:
            totals["source_failed"] += 1
            line += " source_failed=%s" % _clean(
                entry.get("failure_reason"), 40)
        elif entry.get("not_modified") is True:
            totals["not_modified"] += 1
            line += " not_modified"
        pagination = entry.get("pagination")
        if isinstance(pagination, dict):
            pagination_totals["sources"] += 1
            pages = pagination.get("pages_fetched")
            cap = pagination.get("page_cap")
            if _is_count(pages):
                pagination_totals["pages_fetched"] += pages
            if pagination.get("page_cap_hit") is True:
                pagination_totals["page_cap_hits"] += 1
            if pagination.get("truncated") is True:
                pagination_totals["truncated_sources"] += 1
            stop_reason = pagination.get("stop_reason")
            if isinstance(stop_reason, str) and stop_reason:
                reasons = pagination_totals["stop_reasons"]
                reasons[stop_reason] = \
                    reasons.get(stop_reason, 0) + 1
            late = pagination.get("late_arrivals")
            if _is_count(late):
                pagination_totals["late_arrivals"] += late
            else:
                pagination_totals["late_null_sources"] += 1
            line += " pagination: pages_fetched=%s/%s" % (
                pages if _is_count(pages) else "null",
                cap if _is_count(cap) else "null")
            line += " stop_reason=%s truncated=%s" % (
                _clean(stop_reason or "null", 40),
                "true" if pagination.get("truncated") is True
                else "false")
            line += " late_arrivals=%s" % (
                late if _is_count(late) else "null")
            for key in ("duplicates_across_pages",
                        "ordering_violations",
                        "payload_bytes"):
                value = pagination.get(key)
                if _is_count(value):
                    line += " %s=%d" % (key, value)
            fetch_seconds = pagination.get("fetch_seconds")
            if isinstance(fetch_seconds, (int, float)) \
                    and not isinstance(fetch_seconds, bool):
                line += " fetch_seconds=%.3f" % fetch_seconds
        failures = entry.get("failures")
        if isinstance(failures, list) and failures:
            reasons = {}
            for failure in failures:
                if isinstance(failure, dict) and isinstance(
                        failure.get("reason"), str):
                    reason = _clean(failure["reason"], 40)
                    reasons[reason] = reasons.get(reason, 0) + 1
            if reasons:
                line += " failures: " + ", ".join(
                    "%s=%d" % (reason, reasons[reason])
                    for reason in sorted(reasons))
        per_source.append(line)
    if started is not None:
        headline = ("- fresh/new: published_in_last_15m=%d"
                    % totals["fresh"])
        if totals["future"]:
            headline += (" published_future_dated=%d"
                         % totals["future"])
        if totals["unparseable"]:
            headline += (" published_unparseable=%d"
                         % totals["unparseable"])
    else:
        headline = ("- fresh/new: published_in_last_15m not "
                    "computable (no parseable started_at)")
    if fresh_new is not None:
        # Null-source counts: the embedded fresh_new counts are
        # authoritative; older reports without them derive the
        # split from per_source (Data/QA #348 nits 1-2).
        per_source_info = fresh_new.get("per_source")
        if not isinstance(per_source_info, dict):
            per_source_info = {}

        def _null_sources(count_key, info_key, fallback):
            explicit = fresh_new.get(count_key)
            if _is_count(explicit):
                return explicit
            if per_source_info:
                return sum(
                    1 for info in per_source_info.values()
                    if not isinstance(info, dict)
                    or not _is_count(info.get(info_key)))
            return fallback

        new_null = _null_sources(
            "null_sources", "new_vs_previous",
            totals["null_sources"])
        first_null = _null_sources(
            "first_seen_null_sources", "first_seen",
            totals["null_sources"])
        prior_ok = fresh_new.get("prior_status") == "ok"
        prior_reason = _clean(
            fresh_new.get("prior_missing_reason") or "unknown",
            80)
        new_total = fresh_new.get("new_vs_previous_tick")
        if _is_count(new_total):
            headline += " new_vs_previous_tick=%d" % new_total
            if new_null:
                headline += " (partial: %d source(s) null)" % (
                    new_null)
        elif prior_ok:
            # Prior valid but no source computable (e.g. all
            # throttled): name it, never prior_missing: unknown.
            headline += (
                " new_vs_previous_tick=null "
                "(no computable sources: %d source(s) null)"
                % new_null)
        else:
            headline += (" new_vs_previous_tick=null "
                         "(prior_missing: %s)" % prior_reason)
        first_total = fresh_new.get("first_seen")
        if _is_count(first_total):
            headline += " first_seen=%d" % first_total
            if first_null:
                headline += " (partial: %d source(s) null)" % (
                    first_null)
        elif prior_ok:
            headline += (
                " first_seen=null "
                "(no computable sources: %d source(s) null)"
                % first_null)
        else:
            headline += (" first_seen=null "
                         "(prior_missing: %s)" % prior_reason)
        duplicates = fresh_new.get("duplicates_vs_seen")
        if isinstance(duplicates, dict) and all(
                _is_count(duplicates.get(key)) for key in (
                    "denominator", "url_only", "headline_only",
                    "union")):
            headline += (
                " duplicates_vs_seen: url_only=%d "
                "headline_only=%d union=%d of %d"
                % (duplicates["url_only"],
                   duplicates["headline_only"],
                   duplicates["union"],
                   duplicates["denominator"]))
    elif prior_missing_reason is not None:
        headline += (" new_vs_previous_tick=null "
                     "(prior_missing: %s)"
                     % _clean(prior_missing_reason, 80))
    elif previous_ids is not None:
        headline += " new_vs_previous_tick=%d" % totals["new"]
        if totals["null_sources"]:
            headline += " (partial: %d source(s) null)" % (
                totals["null_sources"])
    else:
        headline += (" new_vs_previous_tick: not computable "
                     "(no previous tick report supplied to "
                     "this readout)")
    lines = [headline]
    if seen_set is not None and _is_count(seen_set.get("size")):
        lines.append(
            "- seen_set: size=%d window_hours=%s "
            "window_truncated=%s seeded_at=%s "
            "window=[%s, %s] schema=%s hash=%s" % (
                seen_set["size"],
                _clean(seen_set.get("window_hours"), 20),
                "true" if seen_set.get("window_truncated")
                else "false",
                _clean(seen_set.get("seeded_at"), 40),
                _clean(seen_set.get("window_start"), 40),
                _clean(seen_set.get("window_end"), 40),
                _clean(seen_set.get("schema_version"), 40),
                _clean(seen_set.get(
                    "hash_canonicalization_version"), 60)))
    if pagination_totals["sources"]:
        stop_counts = ", ".join(
            "%s=%d" % (_clean(reason, 40),
                       pagination_totals["stop_reasons"][reason])
            for reason in sorted(
                pagination_totals["stop_reasons"]))
        pagination_line = (
            "- pagination: sources=%d pages_fetched=%d "
            "page_cap_hits=%d truncated_sources=%d "
            "late_arrivals=%d" % (
                pagination_totals["sources"],
                pagination_totals["pages_fetched"],
                pagination_totals["page_cap_hits"],
                pagination_totals["truncated_sources"],
                pagination_totals["late_arrivals"]))
        if pagination_totals["late_null_sources"]:
            pagination_line += (
                " (partial: %d source(s) null)"
                % pagination_totals["late_null_sources"])
        if stop_counts:
            pagination_line += " stop_reasons: " + stop_counts
        lines.append(pagination_line)
    total_line = ("- total: items_seen=%d records=%d "
                  "dropped_stale=%d duplicates=%d throttled=%d "
                  "skipped=%d auth_failed=%d not_modified=%d "
                  "dropped_unparseable_date=%d" % (
                      totals["items_seen"], totals["records"],
                      totals["dropped_stale"],
                      totals["duplicates"], totals["throttled"],
                      totals["skipped"], totals["auth_failed"],
                      totals["not_modified"],
                      totals["dropped_unparseable_date"]))
    if totals["source_failed"]:
        total_line += " source_failed=%d" % totals["source_failed"]
    if totals["filtered_form_mismatch"]:
        total_line += (" filtered_form_mismatch=%d"
                       % totals["filtered_form_mismatch"])
    if _is_count(report.get("records")) \
            and report["records"] != totals["records"]:
        total_line += " (EQUATION MISMATCH)"
    return lines + per_source + [total_line]


def _fit(lines, rows, total_rows):
    """Assemble under the byte cap, dropping survivor rows first."""
    head = "\n".join(lines) + "\n"
    if not rows:
        text = head
    else:
        table_head = (
            "\n| article_id | outlet | status | reason | "
            "decode_reason |\n| --- | --- | --- | --- | --- |\n")
        kept = list(rows)
        while True:
            dropped = total_rows - len(kept)
            note = ""
            if dropped:
                note = ("\n- … %d more survivor row(s) truncated "
                        "for the 8 KiB cap; full detail in the "
                        "report artifact / R2 triage report.\n"
                        % dropped)
            text = head + table_head + "\n".join(kept) + "\n" + note
            if len(text.encode("utf-8")) <= MAX_SUMMARY_BYTES \
                    or not kept:
                break
            kept.pop()
    encoded = text.encode("utf-8")
    if len(encoded) > MAX_SUMMARY_BYTES:
        note = "\n- … summary truncated for the 8 KiB cap.\n"
        budget = MAX_SUMMARY_BYTES - len(note.encode("utf-8"))
        text = encoded[:budget].decode("utf-8", errors="ignore") \
            + note
    return text


def render_summary(report, title, previous=None):
    """Markdown step summary for one report dict (<= 8 KiB)."""
    lines = ["## %s" % _clean(title, 100), ""]
    if not isinstance(report, dict):
        lines.append("- report unavailable: not a JSON object; "
                     "see the dispatch step log / artifact.")
        return _fit(lines, [], 0)
    for key in _SCALAR_FIELDS:
        if key not in report:
            continue
        value = report[key]
        if isinstance(value, bool):
            rendered = "true" if value else "false"
        elif _is_count(value):
            rendered = str(value)
        elif isinstance(value, str) and value:
            rendered = _clean(value)
        else:
            continue
        lines.append("- %s: %s" % (key, rendered))
    if "mode" not in report \
            and isinstance(report.get("dry_run"), bool):
        lines.append("- mode: %s" % (
            "dry-run" if report["dry_run"] else "write"))
    lines.extend(_degradation_lines(report))
    # "detail" never renders (#317 follow-up nit): at some call
    # sites it is str(exc), not clean by construction. The named
    # reason above is the readout; detail stays in the artifact.
    line = _duplicate_guard_line(report)
    if line:
        lines.append(line)
    line = _completeness_line(report)
    if line:
        lines.append(line)
    lines.extend(_index_gap_lines(report))
    audit = report.get("audit_sample_ids")
    if isinstance(audit, list):
        lines.append("- audit_sample_size: %d" % len(audit))
    line = _audit_sample_warning_line(report)
    if line:
        lines.append(line)
    if _is_count(report.get("resurface_count")):
        lines.append("- resurface_count: %d"
                     % report["resurface_count"])
    yield_report = report.get("yield")
    if isinstance(yield_report, dict):
        for key in ("fetchable_per_100_headlines",
                    "briefs_per_100_headlines"):
            value = yield_report.get(key)
            if isinstance(value, (int, float)) \
                    and not isinstance(value, bool):
                lines.append("- %s: %s" % (key, value))
    for key in _COUNTER_FIELDS:
        line = _counter_line(key, report.get(key))
        if line:
            lines.append(line)
    lines.extend(_source_lines(report, previous))
    scrape_lines, rows = _scrape_lines(report)
    lines.extend(scrape_lines)
    if len(lines) == 2:
        lines.append("- report carried no allowlisted summary "
                     "fields; see the dispatch step log / "
                     "artifact.")
    return _fit(lines, rows, len(rows))


def _load_previous(path):
    """Previous tick report, None, or prior_missing sentinel.

    None means no --previous-report was supplied. A supplied
    but unreadable/malformed file is prior_missing with a named
    reason, never misnamed as no report supplied (Data BLOCK
    on #348). Never raises.
    """
    if not path:
        return None
    try:
        with open(path, "r", encoding="utf-8") as handle:
            previous = json.load(handle)
    except FileNotFoundError:
        return ("__prior_missing__",
                "previous_report_unreadable:FileNotFoundError")
    except (OSError, ValueError) as exc:
        return ("__prior_missing__",
                "previous_report_unreadable:%s"
                % type(exc).__name__)
    if not isinstance(previous, dict):
        return ("__prior_missing__",
                "previous_report_not_object")
    return previous


def render_report_file(path, title, previous=None):
    """Summary for a report file; named fallback, never raises."""
    try:
        with open(path, "r", encoding="utf-8") as handle:
            report = json.load(handle)
    except FileNotFoundError:
        return _fit(
            ["## %s" % _clean(title, 100), "",
             "- report unavailable: %s was not written; see the "
             "dispatch step log." % _clean(path, 100)], [], 0)
    except (OSError, ValueError) as exc:
        return _fit(
            ["## %s" % _clean(title, 100), "",
             "- report unavailable: %s could not be read as JSON "
             "(%s); see the dispatch step log / artifact."
             % (_clean(path, 100), type(exc).__name__)], [], 0)
    return render_summary(report, title, previous=previous)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Append a capped report summary to "
                    "$GITHUB_STEP_SUMMARY (never fails the job).")
    parser.add_argument("--report", required=True)
    parser.add_argument(
        "--previous-report", default=None,
        help="previous tick report JSON; enables the "
             "new_vs_previous_tick diff (counts only)")
    parser.add_argument("--title", default="Pipeline report")
    args = parser.parse_args(argv)
    try:
        text = render_report_file(
            args.report, args.title,
            previous=_load_previous(args.previous_report))
    except Exception as exc:  # readout only; never mask the job
        text = ("## %s\n\n- step summary renderer failed (%s); "
                "see the dispatch step log / artifact.\n"
                % (_clean(args.title, 100), type(exc).__name__))
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        try:
            with open(summary_path, "a", encoding="utf-8") as fh:
                fh.write(text)
            return 0
        except OSError:
            pass  # fall through to stdout; still not a job failure
    sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
