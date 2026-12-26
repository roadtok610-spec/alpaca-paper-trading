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


if __name__ == "__main__":
    unittest.main()
