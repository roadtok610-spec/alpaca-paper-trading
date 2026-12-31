"""Step-summary readout tests (Ben ruling Dec 25, 2026).

The summary is the run-page readout that replaces artifact-zip
download for agents: capped at 8 KiB, allowlist-rendered (no ID
lists, bodies, or unknown fields), and never able to fail the job.
"""

import json
import os
import tempfile
import unittest
from unittest import mock

from pipeline.ingest.step_summary import (
    MAX_SUMMARY_BYTES,
    main,
    render_report_file,
    render_summary,
)


def _triage_report(survivors=2):
    results = [{
        "article_id": "art-%d" % i,
        "outlet": "Example Wire",
        "status": "scraped" if i == 0 else "failed",
        "reason": None if i == 0 else "robots_disallowed",
        "decode_reason": None,
        "source_url": "https://example.invalid/%d" % i,
    } for i in range(survivors)]
    return {
        "outcome": "success",
        "dry_run": False,
        "run_id": "20261226T030859Z-d7f29d8e",
        "date": "2026-12-26",
        "manifest_key": "manifests/20261226/run.json",
        "completeness": {
            "items_seen": 300, "headline_rejects": 292,
            "survivors": 8, "already_curated": 0,
            "complete": True,
        },
        "already_curated_ids": ["secret-already-1"],
        "rejects_key": "curated/2026-12-26/run/rejected/"
                       "rejects-headline.txt",
        "reject_log_lines": 292,
        "triage_report_key": "triage-reports/"
                             "2026-12-26/run.json",
        "triage_report": {
            "reject_ids": ["secret-reject-1", "secret-reject-2"],
            "survivor_ids": ["art-0"],
            "already_curated_ids": [],
        },
        "audit_sample_ids": ["secret-audit-1"] * 5,
        "scrape": {
            "survivors": survivors, "scraped": 1,
            "failed": survivors - 1, "deferred_cap": 0,
            "complete": True, "scrape_budget": 78,
            "robots_fetches": 2, "article_fetches": 2,
            "decode": {
                "attempted": 1, "resolved": 0, "failed": 1,
                "failures_by_reason": {"decode_429": 1},
                "breakage": {
                    "signal": "decode_collapse",
                    "dominant_reason": "decode_429", "failed": 1,
                },
            },
            "failures_by_reason": {"robots_disallowed": 1},
            "failures_by_outlet": {"Example Wire": 1},
            "cap_usage": {"class_a_attempts": 4,
                          "put_attempts": 3,
                          "class_b_attempts": 2,
                          "bytes_written": 1234},
            "results": results,
        },
        "cap_usage": {"class_a_attempts": 4, "put_attempts": 3,
                      "class_b_attempts": 2,
                      "bytes_written": 1234},
        "writes_attempted": 3,
        "unknown_future_field": "secret-unknown",
    }


class RenderSummaryTests(unittest.TestCase):
    def test_triage_success_readout(self):
        text = render_summary(_triage_report(),
                              "Pipeline headline triage")
        self.assertIn("## Pipeline headline triage", text)
        self.assertIn("- outcome: success", text)
        self.assertIn("- mode: write", text)
        self.assertIn("run_id: 20261226T030859Z-d7f29d8e", text)
        self.assertIn(
            "items_seen=300 = headline_rejects=292 + "
            "survivors=8 + already_curated=0 (complete)", text)
        self.assertIn(
            "triage_report_key: triage-reports/",
            text)
        self.assertIn("- audit_sample_size: 5", text)
        self.assertIn("decode: attempted=1 resolved=0 failed=1",
                      text)
        self.assertIn("decode_collapse", text)
        self.assertIn("robots_disallowed=1", text)
        self.assertIn("class_a_attempts=4", text)
        self.assertIn("| art-0 | Example Wire | scraped |", text)
        self.assertIn("| art-1 | Example Wire | failed | "
                      "robots_disallowed |", text)
        self.assertLessEqual(
            len(text.encode("utf-8")), MAX_SUMMARY_BYTES)

    def test_no_id_lists_or_unknown_fields_render(self):
        text = render_summary(_triage_report(), "Triage")
        for leaked in ("secret-reject", "secret-already",
                       "secret-audit", "secret-unknown",
                       "example.invalid"):
            self.assertNotIn(leaked, text)

    def test_failure_report(self):
        text = render_summary({
            "outcome": "failed", "reason": "writes_not_enabled",
            "detail": "write mode but the variable is not set",
            "run_id": "run-1", "writes_attempted": 0,
        }, "Pipeline headline triage")
        self.assertIn("- outcome: failed", text)
        self.assertIn("- reason: writes_not_enabled", text)
        self.assertIn("- writes_attempted: 0", text)

    def test_dedupe_index_gaps_render_counts_reasons_only(self):
        # Data BLOCK on #400: gaps nested under decision_index
        # must not read as clean success in the capped summary.
        text = render_summary({
            "outcome": "success", "run_id": "run-now",
            "writes_attempted": 0,
            "degraded_zero_filtration": True,
            "decision_index": {
                "index_gap_count": 2,
                "degraded_zero_filtration": True,
                "surviving_decision_triples": 0,
                "index_gaps": [
                    {"date": "2026-12-24", "run_id": None,
                     "reason": "decision_index_corrupt",
                     "detail": "secret-gap-detail"},
                    {"date": "2026-12-25", "run_id": "run-x",
                     "reason": "decision_index_missing",
                     "detail": "secret-gap-detail-2"},
                ],
            },
        }, "Pipeline dedupe")
        self.assertIn(
            "- index_gap_count: 2 "
            "degraded_zero_filtration=true "
            "surviving_decision_triples=0", text)
        self.assertIn("decision_index_corrupt=1", text)
        self.assertIn("decision_index_missing=1", text)
        self.assertNotIn("secret-gap-detail", text)
        self.assertNotIn("run-x", text)

    def test_close_index_gap_renders_reason_and_count(self):
        text = render_summary({
            "outcome": "success", "run_id": "run-now",
            "writes_attempted": 1,
            "index_gap": {
                "reason": "decision_index_missing",
                "run_ids": ["run-secret-1", "run-secret-2"],
                "detail": "secret-close-detail",
            },
        }, "Pipeline close")
        self.assertIn(
            "- close_index_gap: present "
            "reason=decision_index_missing run_count=2", text)
        self.assertNotIn("run-secret", text)
        self.assertNotIn("secret-close-detail", text)
        clean = render_summary({
            "outcome": "success", "index_gap": None,
        }, "Pipeline close")
        self.assertIn("- close_index_gap: none", clean)

    def test_detail_never_renders(self):
        # #317 nit: detail is str(exc) at some call sites, not
        # clean by construction; the named reason is the readout.
        text = render_summary({
            "outcome": "failed", "reason": "store_unavailable",
            "detail": "secret-detail https://example.invalid/x",
            "writes_attempted": 0,
        }, "Triage")
        self.assertIn("- reason: store_unavailable", text)
        self.assertNotIn("secret-detail", text)
        self.assertNotIn("- detail:", text)

    def test_markdown_link_chars_stripped(self):
        report = _triage_report()
        report["scrape"]["results"][0]["outlet"] = \
            "[click](https://example.invalid) [x](y)"
        text = render_summary(report, "Triage")
        self.assertNotIn("[click]", text)
        self.assertNotIn("](https://", text)
        for char in "[]()":
            self.assertNotIn(char, text.split("| art-0 |")[1]
                             .split("\n")[0])

    def test_completeness_equation_mismatch_flagged(self):
        report = _triage_report()
        report["completeness"] = {
            "items_seen": 300, "headline_rejects": 292,
            "survivors": 8, "already_curated": 5,
            "complete": True,
        }
        text = render_summary(report, "Triage")
        self.assertIn("already_curated=5 (EQUATION MISMATCH)",
                      text)

    def test_scrape_equation_mismatch_flagged(self):
        report = _triage_report()
        report["scrape"]["scraped"] = 5
        text = render_summary(report, "Triage")
        self.assertIn("scrape EQUATION MISMATCH", text)

    def test_summary_steps_continue_on_error(self):
        root = os.path.join(
            os.path.dirname(__file__), "..", "..",
            ".github", "workflows")
        for name in ("pipeline-ingest.yml",
                     "pipeline-triage.yml",
                     "pipeline-dedupe.yml",
                     "pipeline-deletion.yml"):
            with open(os.path.join(root, name),
                      encoding="utf-8") as fh:
                text = fh.read()
            step = text.split(
                "- name: Step summary (report readout)")[1]
            step = step.split("- name:")[0]
            self.assertIn("continue-on-error: true", step, name)
            self.assertIn("if: always()", step, name)

    def test_already_complete_without_scrape(self):
        report = _triage_report()
        report["outcome"] = "already_complete"
        report["scrape"] = None
        text = render_summary(report, "Triage")
        self.assertIn("- outcome: already_complete", text)
        self.assertNotIn("| article_id |", text)

    def test_cap_drops_rows_with_counted_note(self):
        report = _triage_report(survivors=500)
        for entry in report["scrape"]["results"]:
            entry["outlet"] = "Outlet " + "x" * 200
        text = render_summary(report, "Triage")
        self.assertLessEqual(
            len(text.encode("utf-8")), MAX_SUMMARY_BYTES)
        self.assertIn("more survivor row(s) truncated", text)

    def test_untrusted_strings_sanitized(self):
        report = _triage_report()
        report["scrape"]["results"][0]["outlet"] = \
            "Evil | outlet\n## forged `code` <b>"
        text = render_summary(report, "Triage")
        self.assertNotIn("\n## forged", text)
        self.assertNotIn("`code`", text)
        self.assertNotIn("<b>", text)

    def test_non_dict_report_fallback(self):
        text = render_summary(["not", "a", "dict"], "Triage")
        self.assertIn("report unavailable", text)

    def test_generic_report_allowlist(self):
        text = render_summary({
            "outcome": "success", "run_id": "run-2",
            "dry_run": True, "writes_attempted": 0,
            "cap_usage": {"class_b_attempts": 7},
            "new_id_list": ["secret-generic"],
        }, "Pipeline dedupe")
        self.assertIn("- mode: dry-run", text)
        self.assertIn("class_b_attempts=7", text)
        self.assertNotIn("secret-generic", text)


class ReportFileAndCliTests(unittest.TestCase):
    def test_missing_file_fallback(self):
        text = render_report_file(
            "/nonexistent/pipeline-triage-report.json", "Triage")
        self.assertIn("was not written", text)

    def test_malformed_json_fallback(self):
        with tempfile.NamedTemporaryFile(
                "w", suffix=".json", delete=False) as fh:
            fh.write("{not json")
            path = fh.name
        try:
            text = render_report_file(path, "Triage")
        finally:
            os.unlink(path)
        self.assertIn("could not be read as JSON", text)

    def test_cli_appends_to_step_summary_and_exits_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            report_path = os.path.join(tmp, "report.json")
            summary_path = os.path.join(tmp, "summary.md")
            with open(report_path, "w", encoding="utf-8") as fh:
                json.dump(_triage_report(), fh)
            with open(summary_path, "w", encoding="utf-8") as fh:
                fh.write("existing\n")
            with mock.patch.dict(
                    os.environ,
                    {"GITHUB_STEP_SUMMARY": summary_path}):
                code = main(["--report", report_path,
                             "--title", "Pipeline headline "
                                        "triage"])
            self.assertEqual(code, 0)
            with open(summary_path, encoding="utf-8") as fh:
                content = fh.read()
        self.assertTrue(content.startswith("existing\n"))
        self.assertIn("## Pipeline headline triage", content)
        self.assertLessEqual(
            len(content.encode("utf-8")),
            MAX_SUMMARY_BYTES + len("existing\n"))

    def test_cli_missing_report_still_exits_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            summary_path = os.path.join(tmp, "summary.md")
            with mock.patch.dict(
                    os.environ,
                    {"GITHUB_STEP_SUMMARY": summary_path}):
                code = main([
                    "--report", os.path.join(tmp, "absent.json"),
                    "--title", "Triage"])
            self.assertEqual(code, 0)
            with open(summary_path, encoding="utf-8") as fh:
                self.assertIn("was not written", fh.read())


def _ingest_report():
    return {
        "outcome": "success",
        "mode": "dry-run",
        "run_id": "20261228T181500Z-abc12345",
        "started_at": "2026-12-28T18:15:00Z",
        "records": 5,
        "writes_attempted": 0,
        "throttled_sources": ["google-news-earnings"],
        "sources": [
            {
                "source": "alpaca-news",
                "family": "alpaca-news",
                "items_seen": 4,
                "records": 3,
                "dropped_stale": 0,
                "duplicates": 1,
                "failures": [],
                "attempt_outcome": "success",
                "record_ids": ["secret-id-a1", "secret-id-a2",
                               "secret-id-a3"],
                "published_at_raw": [
                    "2026-12-28T18:10:00Z",
                    "2026-12-28T18:14:30Z",
                    "2026-12-28T17:00:00Z",
                ],
            },
            {
                "source": "edgar-8k",
                "family": "edgar",
                "items_seen": 10,
                "records": 2,
                "dropped_stale": 7,
                "duplicates": 0,
                "failures": [{"reason": "malformed_link",
                              "detail": "secret-detail"}],
                "attempt_outcome": "success",
                "record_ids": ["secret-id-e1", "secret-id-e2"],
                "published_at_raw": [
                    "Mon, 28 Dec 2026 18:05:00 GMT",
                    "not a date",
                ],
            },
            {
                "source": "google-news-earnings",
                "family": "google-news",
                "items_seen": 0,
                "records": 0,
                "duplicates": 0,
                "failures": [],
                "throttled_skip": True,
                "throttle_reason": "http_429",
                "attempt_outcome": "http_429",
                "record_ids": [],
                "published_at_raw": [],
            },
            {
                "source": "cnbc-finance",
                "family": "cnbc",
                "items_seen": 0,
                "records": 0,
                "duplicates": 0,
                "failures": [],
                "skipped_cadence": True,
                "cadence_skip_reason": "tick_phase_off",
                "attempt_outcome": "tick_phase_off",
                "record_ids": [],
                "published_at_raw": [],
            },
        ],
    }


class IngestReadoutTests(unittest.TestCase):
    def test_per_source_and_total_counts(self):
        text = render_summary(_ingest_report(), "Pipeline ingest")
        self.assertIn(
            "- alpaca-news: items_seen=4 records=3 "
            "dropped_stale=0 duplicates=1", text)
        self.assertIn(
            "- edgar-8k: items_seen=10 records=2 "
            "dropped_stale=7 duplicates=0", text)
        self.assertIn(
            "- total: items_seen=14 records=5 dropped_stale=7 "
            "duplicates=1 throttled=1 skipped=1", text)

    def test_throttled_and_skipped_carry_reasons(self):
        text = render_summary(_ingest_report(), "Pipeline ingest")
        self.assertIn("google-news-earnings:", text)
        self.assertIn("throttled=http_429", text)
        self.assertIn("cnbc-finance:", text)
        self.assertIn("skipped=tick_phase_off", text)

    def test_fresh_published_in_last_15m_first_class(self):
        # Alpaca 2 of 3 within 15m of started_at, EDGAR 1 of 2
        # (one unparseable, counted not guessed).
        text = render_summary(_ingest_report(), "Pipeline ingest")
        self.assertIn("published_in_last_15m=3", text)
        self.assertIn("alpaca-news: items_seen=4 records=3 "
                      "dropped_stale=0 duplicates=1 "
                      "dropped_unparseable_date=0 "
                      "published_in_last_15m=2", text)
        self.assertIn("published_unparseable=1", text)

    def test_new_vs_previous_not_computable_named(self):
        text = render_summary(_ingest_report(), "Pipeline ingest")
        self.assertIn("new_vs_previous_tick: not computable",
                      text)

    def test_new_vs_previous_computed_from_previous_report(self):
        previous = _ingest_report()
        previous["sources"][0]["record_ids"] = [
            "secret-id-a1", "secret-id-old"]
        previous["sources"][1]["record_ids"] = [
            "secret-id-e1", "secret-id-e2"]
        text = render_summary(_ingest_report(), "Pipeline ingest",
                              previous=previous)
        # Alpaca a2+a3 new, EDGAR none new.
        self.assertIn("new_vs_previous_tick=2", text)
        self.assertIn("new_vs_previous=2", text)

    def test_record_ids_and_detail_never_render(self):
        text = render_summary(_ingest_report(), "Pipeline ingest")
        self.assertNotIn("secret-id", text)
        self.assertNotIn("secret-detail", text)
        self.assertIn("malformed_link", text)

    def test_total_records_mismatch_flagged(self):
        report = _ingest_report()
        report["records"] = 99
        text = render_summary(report, "Pipeline ingest")
        self.assertIn("EQUATION MISMATCH", text)

    def test_cli_previous_report_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            report_path = os.path.join(tmp, "report.json")
            previous_path = os.path.join(tmp, "previous.json")
            summary_path = os.path.join(tmp, "summary.md")
            with open(report_path, "w", encoding="utf-8") as fh:
                json.dump(_ingest_report(), fh)
            previous = _ingest_report()
            previous["sources"][0]["record_ids"] = ["secret-id-a1"]
            with open(previous_path, "w", encoding="utf-8") as fh:
                json.dump(previous, fh)
            with mock.patch.dict(
                    os.environ,
                    {"GITHUB_STEP_SUMMARY": summary_path}):
                code = main(["--report", report_path,
                             "--previous-report", previous_path,
                             "--title", "Pipeline ingest"])
            self.assertEqual(code, 0)
            with open(summary_path, encoding="utf-8") as fh:
                content = fh.read()
        self.assertIn("new_vs_previous_tick=2", content)


    def test_future_dated_not_fresh_counted_separately(self):
        report = _ingest_report()
        report["sources"][0]["published_at_raw"][0] = \
            "2026-12-28T19:10:00Z"
        text = render_summary(report, "Pipeline ingest")
        self.assertIn("published_future_dated=1", text)
        # Alpaca fresh drops 2 -> 1; headline 3 -> 2.
        self.assertIn("published_in_last_15m=2", text)

    def test_malformed_previous_is_prior_missing_not_all_new(self):
        previous = _ingest_report()
        del previous["sources"][0]["record_ids"]
        text = render_summary(_ingest_report(), "Pipeline ingest",
                              previous=previous)
        self.assertIn("new_vs_previous_tick=null", text)
        self.assertIn("prior_missing", text)
        self.assertNotIn("new_vs_previous_tick=5", text)

    def test_unreadable_previous_file_named_prior_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            report_path = os.path.join(tmp, "report.json")
            summary_path = os.path.join(tmp, "summary.md")
            with open(report_path, "w", encoding="utf-8") as fh:
                json.dump(_ingest_report(), fh)
            with mock.patch.dict(
                    os.environ,
                    {"GITHUB_STEP_SUMMARY": summary_path}):
                code = main([
                    "--report", report_path,
                    "--previous-report",
                    os.path.join(tmp, "absent.json"),
                    "--title", "Pipeline ingest"])
            self.assertEqual(code, 0)
            with open(summary_path, encoding="utf-8") as fh:
                content = fh.read()
        self.assertIn("new_vs_previous_tick=null", content)
        self.assertIn("previous_report_unreadable", content)
        self.assertNotIn("no previous tick report supplied",
                         content)

    def test_dropped_unparseable_and_auth_totals_render(self):
        report = _ingest_report()
        report["sources"][1]["dropped_unparseable_date"] = 2
        report["sources"][1]["items_seen"] = 12
        report["sources"].append({
            "source": "alpaca-news-2", "items_seen": 0,
            "records": 0, "dropped_stale": 0, "duplicates": 0,
            "auth_failed": True, "auth_reason": "http_401",
            "record_ids": [], "published_at_raw": [],
            "failures": []})
        report["sources"].append({
            "source": "edgar-6k", "items_seen": 0, "records": 0,
            "dropped_stale": 0, "duplicates": 0,
            "not_modified": True, "record_ids": [],
            "published_at_raw": [], "failures": []})
        text = render_summary(report, "Pipeline ingest")
        self.assertIn("dropped_unparseable_date=2", text)
        self.assertIn("auth_failed=1", text)
        self.assertIn("not_modified=1", text)

    def test_embedded_fresh_new_and_seen_set_render(self):
        report = _ingest_report()
        report["fresh_new"] = {
            "prior_status": "ok",
            "prior_missing_reason": None,
            "new_vs_previous_tick": 2,
            "first_seen": 3,
            "duplicates_vs_seen": {
                "denominator": 5, "url_only": 1,
                "headline_only": 0, "union": 1},
            "per_source": {
                "alpaca-news": {"new_vs_previous": 2,
                                "first_seen": 2,
                                "null_reason": None,
                                "gap_seconds": 900},
                "google-news-earnings": {
                    "new_vs_previous": None,
                    "first_seen": None,
                    "null_reason": "throttled:http_429",
                    "gap_seconds": 1800},
            },
        }
        report["seen_set"] = {
            "size": 42, "window_hours": 24,
            "window_truncated": True,
            "seeded_at": "2026-12-28T18:00:00Z",
            "window_start": "2026-12-27T18:15:00Z",
            "window_end": "2026-12-28T18:15:00Z",
            "schema_version": "seen-set/v1",
            "hash_canonicalization_version":
                "seen-hash/v1+canonicalizer/v1",
            "entries": [{"record_id": "secret-seen"}],
        }
        text = render_summary(report, "Pipeline ingest")
        self.assertIn("new_vs_previous_tick=2", text)
        self.assertIn(
            "first_seen=3 (partial: 1 source(s) null)", text)
        self.assertIn("url_only=1", text)
        self.assertIn("seen_set: size=42", text)
        self.assertIn("window_truncated=true", text)
        self.assertIn("gap_seconds=1800", text)
        self.assertNotIn("secret-seen", text)

    def test_embedded_zero_computable_named_not_prior_missing(self):
        # Data/QA #348 nit 1: prior-ok, zero computable sources
        # (all throttled) names no-computable-sources; never
        # prior_missing: unknown, never first_seen=0.
        report = _ingest_report()
        report["fresh_new"] = {
            "prior_status": "ok",
            "prior_missing_reason": None,
            "new_vs_previous_tick": None,
            "first_seen": None,
            "computable_sources": 0,
            "null_sources": 2,
            "first_seen_computable_sources": 0,
            "first_seen_null_sources": 2,
            "duplicates_vs_seen": {
                "denominator": 0, "url_only": 0,
                "headline_only": 0, "union": 0},
            "per_source": {
                "alpaca-news": {
                    "new_vs_previous": None, "first_seen": None,
                    "null_reason": "throttled:http_429"},
                "google-news-earnings": {
                    "new_vs_previous": None, "first_seen": None,
                    "null_reason": "throttled:http_429"},
            },
        }
        text = render_summary(report, "Pipeline ingest")
        self.assertIn(
            "new_vs_previous_tick=null "
            "(no computable sources: 2 source(s) null)", text)
        self.assertIn(
            "first_seen=null "
            "(no computable sources: 2 source(s) null)", text)
        self.assertNotIn("prior_missing: unknown", text)
        self.assertNotIn("first_seen=0", text)

    def test_embedded_prior_missing_renders_null_reason(self):
        report = _ingest_report()
        report["fresh_new"] = {
            "prior_status": "prior_missing",
            "prior_missing_reason": "prior_artifact_expired",
            "new_vs_previous_tick": None,
            "first_seen": None,
            "duplicates_vs_seen": None,
            "per_source": {},
        }
        text = render_summary(report, "Pipeline ingest")
        self.assertIn("new_vs_previous_tick=null", text)
        self.assertIn("prior_artifact_expired", text)


class ContainedDegradationTests(unittest.TestCase):
    """QA morning report Dec 31: contained-red ticks (Google
    throttled 7 ticks, outcome success, failures[] empty) must
    not read as clean in the step summary. The top-level named
    source lists were in the scalar allowlist but are lists, so
    the scalar renderer silently dropped them."""

    def test_throttled_sources_render_named_with_degraded_line(self):
        text = render_summary(_ingest_report(), "Pipeline ingest")
        self.assertIn(
            "- throttled_sources: google-news-earnings (1)", text)
        self.assertIn("- degraded:", text)
        self.assertIn("throttled_sources=1", text)

    def test_failed_and_auth_and_storage_excluded_render(self):
        report = _ingest_report()
        report["throttled_sources"] = []
        report["failed_sources"] = ["benzinga"]
        report["auth_failed_sources"] = ["finnhub"]
        report["storage_excluded_sources"] = ["yahoo-finance"]
        report["failures"] = [
            {"source": "benzinga", "reason": "http_403",
             "detail": "secret-detail"},
            {"reason": "http_401", "detail": "secret-detail"},
        ]
        text = render_summary(report, "Pipeline ingest")
        self.assertIn("- throttled_sources: none (0)", text)
        self.assertIn("- failed_sources: benzinga (1)", text)
        self.assertIn("- auth_failed_sources: finnhub (1)", text)
        self.assertIn(
            "- storage_excluded_sources: yahoo-finance (1)", text)
        self.assertIn("- failures: 2 (http_401=1, http_403=1)",
                      text)
        self.assertNotIn("secret-detail", text)
        self.assertIn("failed_sources=1", text)

    def test_clean_tick_has_no_degraded_line(self):
        report = _ingest_report()
        report["throttled_sources"] = []
        report["failed_sources"] = []
        report["auth_failed_sources"] = []
        report["failures"] = []
        text = render_summary(report, "Pipeline ingest")
        self.assertNotIn("- degraded:", text)
        self.assertIn("- failures: 0", text)

    def test_malformed_list_entries_counted_not_rendered(self):
        report = _ingest_report()
        report["throttled_sources"] = ["ok-source", 42, None]
        text = render_summary(report, "Pipeline ingest")
        self.assertIn("- throttled_sources: ok-source (3)", text)
        self.assertIn("2 unnamed", text)


if __name__ == "__main__":
    unittest.main()
