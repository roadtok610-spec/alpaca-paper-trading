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
    "failures", "throttled_sources", "auth_failed_sources",
)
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
    return isinstance(value, int) and not isinstance(value, bool)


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


def render_summary(report, title):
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
    # "detail" never renders (#317 follow-up nit): at some call
    # sites it is str(exc), not clean by construction. The named
    # reason above is the readout; detail stays in the artifact.
    line = _duplicate_guard_line(report)
    if line:
        lines.append(line)
    line = _completeness_line(report)
    if line:
        lines.append(line)
    audit = report.get("audit_sample_ids")
    if isinstance(audit, list):
        lines.append("- audit_sample_size: %d" % len(audit))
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
    scrape_lines, rows = _scrape_lines(report)
    lines.extend(scrape_lines)
    if len(lines) == 2:
        lines.append("- report carried no allowlisted summary "
                     "fields; see the dispatch step log / "
                     "artifact.")
    return _fit(lines, rows, len(rows))


def render_report_file(path, title):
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
    return render_summary(report, title)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Append a capped report summary to "
                    "$GITHUB_STEP_SUMMARY (never fails the job).")
    parser.add_argument("--report", required=True)
    parser.add_argument("--title", default="Pipeline report")
    args = parser.parse_args(argv)
    try:
        text = render_report_file(args.report, args.title)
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
