"""audit_sample_size named-warning tests (Primary ruling
#curation ts 1798787170.591359, assignment #pipeline ts
1798794539.752899).

Spec is 5 per stratum. A requested size below 5 with
non-empty strata, or a sampled count below min(5, stratum
size), warns by name in the triage dispatch report and the
step summary -- never fail-loud, so a deliberate test
dispatch still runs. Offline only.
"""
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone

from pipeline.ingest.step_summary import render_summary
from pipeline.ingest.triage_actions import (
    LocalDirectoryStore,
    audit_sample_size_warning,
    run_triage_dispatch,
)

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
A1, A2, A3 = "a1" * 32, "a2" * 32, "a3" * 32
BODY = ("<html><body><article>" + "<p>" + "word " * 80
        + "</p></article></body></html>")


def warning(requested, headline, below):
    return audit_sample_size_warning(
        requested,
        strata_sizes={"headline_rejects": headline[0],
                      "not_selected_below_pool": below[0]},
        sampled_counts={"headline_rejects": headline[1],
                        "not_selected_below_pool": below[1]})


class WarningDerivationTestCase(unittest.TestCase):
    def test_requested_below_spec_warns_with_counts(self):
        self.assertEqual(warning(1, (10, 1), (8, 1)), {
            "warning": "audit_sample_size_below_spec",
            "requested_audit_sample_size": 1,
            "spec_audit_sample_size": 5,
            "strata_sizes": {"headline_rejects": 10,
                             "not_selected_below_pool": 8},
            "sampled_counts": {"headline_rejects": 1,
                               "not_selected_below_pool": 1},
            "reasons": [
                "requested_below_spec_with_non_empty_strata",
                "sampled_below_min_spec_stratum_size:"
                "headline_rejects",
                "sampled_below_min_spec_stratum_size:"
                "not_selected_below_pool",
            ],
        })

    def test_spec_size_short_pool_all_taken_no_warning(self):
        # Cycle-25 shape: 3/3 headline capped + 5/5 below-pool.
        self.assertIsNone(warning(5, (3, 3), (8, 5)))

    def test_sampled_shortfall_warns_even_at_spec_request(self):
        # Code-side shortfall: requested 5, only 4 sampled from
        # a 10-item stratum.
        result = warning(5, (10, 4), (8, 5))
        self.assertEqual(result["reasons"], [
            "sampled_below_min_spec_stratum_size:"
            "headline_rejects"])
        self.assertEqual(
            result["requested_audit_sample_size"], 5)

    def test_below_spec_empty_strata_no_warning(self):
        self.assertIsNone(warning(3, (0, 0), (0, 0)))

    def test_below_spec_all_taken_warns_requested_only(self):
        result = warning(3, (3, 3), (2, 2))
        self.assertEqual(result["reasons"], [
            "requested_below_spec_with_non_empty_strata"])

    def test_zero_requested_non_empty_strata_warns(self):
        result = warning(0, (5, 0), (0, 0))
        self.assertEqual(result["reasons"], [
            "requested_below_spec_with_non_empty_strata",
            "sampled_below_min_spec_stratum_size:"
            "headline_rejects",
        ])


class FakeTransport:
    def get(self, url, headers, timeout):
        if url.endswith("/robots.txt"):
            return 404, {}, b""
        return 200, {"Content-Type": "text/html"}, \
            BODY.encode("utf-8")


def seed_store(root):
    ids = (A1, A2, A3)
    manifest = {
        "run_id": "run-1",
        "outcome": "success",
        "started_at": "2026-12-24T11:00:00Z",
        "sources": [{"source": "google-news-earnings-guidance",
                     "record_ids": list(ids)}],
        "objects": [{
            "key": "normalized/2026-12-24/run-1/batch-0001.json",
            "layer": "normalized", "records": len(ids),
        }],
    }
    files = {
        "manifests/20261224T110000Z-run-1.json": manifest,
        "normalized/2026-12-24/run-1/batch-0001.json": {
            "records": [{
                "record_id": i,
                "canonical_url": "https://example.com/%s" % i,
                "title": "Headline %s" % i,
                "published_at_raw":
                    "Thu, 24 Dec 2026 11:00:00 GMT",
                "provenance": {"outlet_name": "Example Wire"},
            } for i in ids]},
    }
    for key, payload in files.items():
        path = os.path.join(root, key)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)


class DispatchReportWarningTestCase(unittest.TestCase):
    def dispatch(self, audit_sample_size):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        seed_store(tmp.name)
        return run_triage_dispatch(
            LocalDirectoryStore(tmp.name), FakeTransport(),
            run_id="run-1", date_str="2026-12-24",
            reject_ids=[A1], survivor_ids=[A2, A3],
            audit_sample_size=audit_sample_size, now=NOW)

    def test_below_spec_dispatch_warns_not_fails(self):
        report = self.dispatch(1)
        self.assertEqual(report["outcome"], "success")
        result = report["false_negative_sampling"][
            "audit_sample_size_warning"]
        self.assertEqual(
            result["warning"], "audit_sample_size_below_spec")
        self.assertEqual(
            result["requested_audit_sample_size"], 1)
        self.assertEqual(result["spec_audit_sample_size"], 5)
        self.assertEqual(result["strata_sizes"], {
            "headline_rejects": 1,
            "not_selected_below_pool": 0})
        self.assertEqual(result["sampled_counts"], {
            "headline_rejects": 1,
            "not_selected_below_pool": 0})

    def test_spec_dispatch_warning_explicit_null(self):
        report = self.dispatch(5)
        self.assertIsNone(report["false_negative_sampling"][
            "audit_sample_size_warning"])


class StepSummaryWarningTestCase(unittest.TestCase):
    def test_warning_renders_counts_not_ids(self):
        report = {
            "outcome": "success",
            "audit_sample_ids": ["secret-audit-1"],
            "false_negative_sampling": {
                "audit_sample_size_warning":
                    warning(1, (10, 1), (8, 1)),
            },
        }
        text = render_summary(report, "Pipeline headline triage")
        self.assertIn("audit_sample_size_below_spec", text)
        self.assertIn("requested=1", text)
        self.assertIn("spec=5", text)
        self.assertIn("headline_rejects=10", text)
        self.assertIn("not_selected_below_pool=8", text)
        self.assertIn("headline_rejects=1", text)
        self.assertIn("not_selected_below_pool=1", text)
        self.assertNotIn("secret-audit-1", text)

    def test_no_warning_no_line_and_malformed_ignored(self):
        for value in (None, "audit_sample_size_below_spec",
                      {"warning": "audit_sample_size_below_spec"},
                      {"warning": "other",
                       "requested_audit_sample_size": 1,
                       "spec_audit_sample_size": 5,
                       "strata_sizes": {"headline_rejects": 10,
                                        "not_selected_below_pool": 8},
                       "sampled_counts": {"headline_rejects": 1,
                                          "not_selected_below_pool": 1}}):
            text = render_summary(
                {"outcome": "success",
                 "false_negative_sampling": {
                     "audit_sample_size_warning": value}},
                "Pipeline headline triage")
            self.assertNotIn("audit_sample_size_below_spec", text)

    def test_negative_counts_are_malformed_and_not_rendered(self):
        # #417 readout nit: a malformed warning must never
        # render negative counts; any negative field drops
        # the whole warning line.
        base = warning(1, (10, 1), (8, 1))
        variants = []
        for key in ("requested_audit_sample_size",
                    "spec_audit_sample_size"):
            value = dict(base)
            value[key] = -1
            variants.append(value)
        for key in ("strata_sizes", "sampled_counts"):
            for stratum in ("headline_rejects",
                            "not_selected_below_pool"):
                value = dict(base)
                value[key] = dict(base[key])
                value[key][stratum] = -1
                variants.append(value)
        for value in variants:
            text = render_summary(
                {"outcome": "success",
                 "false_negative_sampling": {
                     "audit_sample_size_warning": value}},
                "Pipeline headline triage")
            self.assertNotIn("audit_sample_size_below_spec", text)
            self.assertNotIn("=-1", text)

    def test_duplicate_reasons_render_once_in_order(self):
        # #417 readout nit: duplicate (malformed) reasons
        # dedupe before rendering, first occurrence wins;
        # unknown and non-string reasons still drop.
        value = warning(1, (10, 1), (8, 1))
        value["reasons"] = [
            "sampled_below_min_spec_stratum_size:"
            "headline_rejects",
            "requested_below_spec_with_non_empty_strata",
            "sampled_below_min_spec_stratum_size:"
            "headline_rejects",
            "unknown_reason",
            ["not", "a", "string"],
            "requested_below_spec_with_non_empty_strata",
        ]
        text = render_summary(
            {"outcome": "success",
             "false_negative_sampling": {
                 "audit_sample_size_warning": value}},
            "Pipeline headline triage")
        self.assertEqual(
            text.count("sampled_below_min_spec_stratum_size:"
                       "headline_rejects"), 1)
        self.assertEqual(
            text.count(
                "requested_below_spec_with_non_empty_strata"), 1)
        self.assertLess(
            text.index("sampled_below_min_spec_stratum_size:"
                       "headline_rejects"),
            text.index(
                "requested_below_spec_with_non_empty_strata"))
        self.assertNotIn("unknown_reason", text)


if __name__ == "__main__":
    unittest.main()
