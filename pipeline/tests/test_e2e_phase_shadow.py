"""E2E step 4: phase matrix + shadow assertion bands.

Primary queue call (#pipeline ts 1798657701.729629): E2E
step 4 scoping/build on synthetic fixtures only (captured
body fixtures stay Ben-gated) -- phase matrix + shadow
assertion bands per Data's E2E report (#ops
ts 1798613232.484769), stating explicitly whether
conditional-writer fault scenarios are in the slice. They
are: the #388 nit (injected 500 masking/consuming a
conditional 412/400 refusal) is closed here, in the harness
ordering and pinned below.

Phase matrix: the real ingest tick at :00/:15/:30/:45 over
a registry slice with one q15 source and two q30 tick-phase
sources at offsets 0 and 15 (the shipped cnbc-finance /
cnbc-top-news pair), replaying only the synthetic
google-news-basic.xml fixture through the real parsers.
Offset sources must be due exactly in their windows and
skipped counted (not_due_tick_phase, never silent, never
fetched) outside them, at every phase -- the tick/cadence
coupling class a single-phase test cannot see. Prior-report
chaining across the four ticks pins the seen-set side: a
not-due source's first_seen is null with its skipped
reason, never a false 0.

Shadow bands: evaluate_shadow_bands over those same real
tick reports (synthetic bands sized to the fixture, labelled
synthetic -- production bands come from measured churn, not
this file) plus synthetic breach reports, including Data's
two #391 nits (banded source absent from the report, and
skipped-source first_seen null-with-reason enforcement).
The evaluator is dormant: nothing wires it to a workflow or
alert path here.
"""
import copy
import os
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest.registry import load_registry  # noqa: E402
from pipeline.ingest.run import run_ingest  # noqa: E402
from pipeline.ingest.shadow_bands import (  # noqa: E402
    evaluate_shadow_bands,
)
from pipeline.tests.e2e_harness import (  # noqa: E402
    FakeR2Transport,
    FixtureFeedTransport,
)

KEEP = {"google-news-earnings-guidance", "cnbc-finance",
        "cnbc-top-news"}
# Synthetic bands sized to the 3-item fixture. These are NOT
# production bands: live bands are set from measured churn
# (Data #ops ts 1798613232.516009) in the wiring change.
SYNTHETIC_BANDS = {
    "sources": {
        source_id: {
            "records_min": 1, "records_max": 10,
            "failure_rate_max": 0.0,
            "first_seen_min": 0, "first_seen_max": 10,
        } for source_id in sorted(KEEP)
    },
    "throttled_max": 0,
    "first_seen_total_min": 0,
    "first_seen_total_max": 10,
}


def phase_registry():
    registry = copy.deepcopy(load_registry())
    for source in registry["sources"]:
        source["enabled"] = source["id"] in KEEP
    return registry


def run_phase(minute, prior_report=None, run_number=1000):
    transport = FixtureFeedTransport("google-news-basic.xml")
    now = datetime(2026, 12, 30, 15, minute,
                   tzinfo=timezone.utc)
    report = run_ingest(
        registry=phase_registry(), transport=transport,
        now=now, run_id="e2e-phase-%02d" % minute,
        sleep=lambda seconds: None, environ={},
        prior_report=prior_report,
        github_run_id=run_number, github_run_attempt=1)
    return report, transport


class PhaseMatrixTestCase(unittest.TestCase):
    # minute -> (cnbc-finance due, cnbc-top-news due); google
    # q15 is due at every phase.
    MATRIX = {0: (True, False), 15: (False, True),
              30: (True, False), 45: (False, True)}

    def test_phase_matrix_due_and_skipped_counted(self):
        prior = None
        for index, minute in enumerate((0, 15, 30, 45)):
            report, transport = run_phase(
                minute, prior_report=prior,
                run_number=1000 + index)
            prior = report
            self.assertEqual(report["outcome"], "success",
                             (minute, report))
            self.assertEqual(report["mode"], "dry-run")
            self.assertEqual(report["writes_attempted"], 0)
            by_id = {s["source"]: s for s in report["sources"]}
            self.assertEqual(set(by_id), KEEP)
            finance_due, top_due = self.MATRIX[minute]
            expected_due = {
                "google-news-earnings-guidance": True,
                "cnbc-finance": finance_due,
                "cnbc-top-news": top_due,
            }
            for source_id, due in expected_due.items():
                entry = by_id[source_id]
                if due:
                    self.assertEqual(
                        entry["attempt_outcome"], "success",
                        (minute, source_id))
                    self.assertEqual(entry["records"], 3,
                                     (minute, source_id))
                else:
                    # Skipped counted, named, never fetched:
                    # exactly the two due sources hit the
                    # transport at every phase.
                    self.assertTrue(entry["skipped_cadence"],
                                    (minute, source_id))
                    self.assertEqual(
                        entry["cadence_skip_reason"],
                        "not_due_tick_phase",
                        (minute, source_id))
                    self.assertEqual(entry["records"], 0)
                    per_source = report["fresh_new"][
                        "per_source"][source_id]
                    self.assertIsNone(
                        per_source["first_seen"],
                        (minute, source_id))
                    # Seed tick has no prior at all; later
                    # ticks name the skip itself.
                    self.assertEqual(
                        per_source["null_reason"],
                        "prior_missing:no_prior_report"
                        if minute == 0 else
                        "skipped:not_due_tick_phase",
                        (minute, source_id))
            self.assertEqual(len(transport.calls), 2, minute)
            # Shadow bands over the real report: ok at every
            # phase, and only due sources are band-checked.
            verdict = evaluate_shadow_bands(
                report, copy.deepcopy(SYNTHETIC_BANDS))
            self.assertEqual(verdict["status"], "ok",
                             (minute, verdict))
            self.assertEqual(
                verdict["checked_sources"],
                sorted(s for s, due in expected_due.items()
                       if due), minute)
        # After the seed tick the prior chain is computable:
        # first_seen is a real 0 (same synthetic fixture),
        # not null, once a prior report exists.
        self.assertEqual(
            prior["fresh_new"]["prior_status"], "ok")
        self.assertEqual(prior["fresh_new"]["first_seen"], 0)


def synthetic_report(**overrides):
    report = {
        "mode": "dry-run",
        "writes_attempted": 0,
        "throttled_sources": [],
        "auth_failed_sources": [],
        "sources": [{
            "source": "cnbc-finance", "records": 3,
            "items_seen": 3, "failures": [],
            "attempt_outcome": "success",
        }],
        "fresh_new": {
            "prior_status": "ok", "first_seen": 1,
            "per_source": {"cnbc-finance": {
                "first_seen": 1, "null_reason": None}},
        },
    }
    report.update(overrides)
    return report


def synthetic_bands():
    return {
        "sources": {"cnbc-finance": {
            "records_min": 1, "records_max": 10,
            "failure_rate_max": 0.5,
            "first_seen_min": 0, "first_seen_max": 5}},
        "throttled_max": 0,
        "first_seen_total_min": 0, "first_seen_total_max": 5,
    }


class ShadowBandsTestCase(unittest.TestCase):
    def test_in_band_report_ok(self):
        verdict = evaluate_shadow_bands(
            synthetic_report(), synthetic_bands())
        self.assertEqual(verdict, {
            "status": "ok", "breaches": [],
            "checked_sources": ["cnbc-finance"]})

    def test_named_breaches(self):
        cases = [
            ({"writes_attempted": 2},
             "shadow_writes_attempted:2"),
            ({"mode": "write"}, "shadow_mode_not_dry_run:write"),
            ({"auth_failed_sources": ["cnbc-finance"]},
             "shadow_auth_failed:cnbc-finance"),
            ({"throttled_sources": ["cnbc-finance"]},
             "throttled_above_band:1>0"),
        ]
        for overrides, prefix in cases:
            verdict = evaluate_shadow_bands(
                synthetic_report(**overrides), synthetic_bands())
            self.assertEqual(verdict["status"], "breach")
            self.assertTrue(
                any(b.startswith(prefix)
                    for b in verdict["breaches"]),
                (prefix, verdict))
        # Records / failure-rate / first_seen outside band.
        report = synthetic_report()
        report["sources"][0].update(
            records=0, items_seen=2,
            failures=[{"reason": "x"}, {"reason": "y"}])
        report["fresh_new"]["per_source"]["cnbc-finance"][
            "first_seen"] = 9
        report["fresh_new"]["first_seen"] = 9
        verdict = evaluate_shadow_bands(
            report, synthetic_bands())
        joined = " ".join(verdict["breaches"])
        for prefix in ("records_outside_band:cnbc-finance=0",
                       "failure_rate_above_band:cnbc-finance=2/2",
                       "first_seen_outside_band:cnbc-finance=9",
                       "first_seen_total_outside_band:9"):
            self.assertIn(prefix, joined)

    def test_unbanded_fetched_source_breaches(self):
        report = synthetic_report()
        report["sources"].append({
            "source": "zero-hedge-feed", "records": 3,
            "items_seen": 3, "failures": [],
            "attempt_outcome": "success"})
        report["fresh_new"]["per_source"]["zero-hedge-feed"] = {
            "first_seen": 0, "null_reason": None}
        verdict = evaluate_shadow_bands(
            report, synthetic_bands())
        self.assertIn("unbanded_source:zero-hedge-feed",
                      verdict["breaches"])

    def test_skipped_and_null_first_seen_rules(self):
        report = synthetic_report()
        report["sources"].append({
            "source": "cnbc-top-news", "records": 0,
            "items_seen": 0, "failures": [],
            "skipped_cadence": True,
            "cadence_skip_reason": "not_due_tick_phase",
            "attempt_outcome": "not_due_tick_phase"})
        report["fresh_new"]["per_source"]["cnbc-top-news"] = {
            "first_seen": None,
            "null_reason": "skipped:not_due_tick_phase"}
        verdict = evaluate_shadow_bands(
            report, synthetic_bands())
        self.assertEqual(verdict["status"], "ok", verdict)
        # A skipped source counted as 0 fresh is a breach,
        # as is a fetched null without its reason.
        report["fresh_new"]["per_source"]["cnbc-top-news"] = {
            "first_seen": 0, "null_reason": None}
        report["fresh_new"]["per_source"]["cnbc-finance"] = {
            "first_seen": None, "null_reason": None}
        verdict = evaluate_shadow_bands(
            report, synthetic_bands())
        joined = " ".join(verdict["breaches"])
        self.assertIn(
            "skipped_source_first_seen_not_null:cnbc-top-news=0",
            joined)
        self.assertIn(
            "first_seen_null_without_reason:cnbc-finance",
            joined)

    def test_banded_source_missing_breaches(self):
        # Data #391 nit 1: a banded source absent from the
        # report entirely must not pass by not being iterated.
        bands = synthetic_bands()
        bands["sources"]["cnbc-top-news"] = {
            "records_min": 1, "records_max": 10}
        verdict = evaluate_shadow_bands(
            synthetic_report(), bands)
        self.assertEqual(verdict["status"], "breach")
        self.assertEqual(
            verdict["breaches"],
            ["banded_source_missing:cnbc-top-news"])
        self.assertEqual(verdict["checked_sources"],
                         ["cnbc-finance"])
        # Skipped-present counts present: the same banded
        # source present as a cadence skip (with its
        # null-with-reason first_seen) is not missing and
        # is not records-band-checked.
        report = synthetic_report()
        report["sources"].append({
            "source": "cnbc-top-news", "records": 0,
            "items_seen": 0, "failures": [],
            "skipped_cadence": True,
            "cadence_skip_reason": "not_due_tick_phase",
            "attempt_outcome": "not_due_tick_phase"})
        report["fresh_new"]["per_source"]["cnbc-top-news"] = {
            "first_seen": None,
            "null_reason": "skipped:not_due_tick_phase"}
        verdict = evaluate_shadow_bands(report, bands)
        self.assertEqual(verdict["status"], "ok", verdict)

    def test_skipped_first_seen_null_reason_enforced(self):
        # Data #391 nit 2: the docstring's null-with-reason
        # for a skipped source is enforced -- a missing
        # per_source entry and a null without its reason
        # both breach, distinctly named.
        def report_with(per_source_entry):
            report = synthetic_report()
            report["sources"].append({
                "source": "cnbc-top-news", "records": 0,
                "items_seen": 0, "failures": [],
                "skipped_cadence": True,
                "cadence_skip_reason": "not_due_tick_phase",
                "attempt_outcome": "not_due_tick_phase"})
            if per_source_entry is not None:
                report["fresh_new"]["per_source"][
                    "cnbc-top-news"] = per_source_entry
            return report

        verdict = evaluate_shadow_bands(
            report_with(None), synthetic_bands())
        self.assertIn(
            "skipped_source_first_seen_missing:cnbc-top-news",
            verdict["breaches"])
        verdict = evaluate_shadow_bands(
            report_with({"first_seen": None,
                         "null_reason": None}),
            synthetic_bands())
        self.assertIn(
            "skipped_source_first_seen_null_without_reason:"
            "cnbc-top-news", verdict["breaches"])
        # Null with its reason passes, as before.
        verdict = evaluate_shadow_bands(
            report_with({
                "first_seen": None,
                "null_reason": "skipped:not_due_tick_phase"}),
            synthetic_bands())
        self.assertEqual(verdict["status"], "ok", verdict)

    def test_malformed_bands_fail_loud(self):
        bad_bands = [
            None, {}, {"sources": {}},
            {"sources": {"x": {"records_min": 5,
                               "records_max": 1}}},
            {"sources": {"x": {"records_min": 0,
                               "records_max": 1,
                               "failure_rate_max": 2}}},
            {"sources": {"x": {"records_min": 0,
                               "records_max": 1,
                               "guessed": True}}},
            {"sources": {"x": {"records_min": 0,
                               "records_max": 1}},
             "first_seen_total_min": 0},
        ]
        for bands in bad_bands:
            with self.assertRaises(ValueError, msg=repr(bands)):
                evaluate_shadow_bands(synthetic_report(), bands)
        with self.assertRaises(ValueError):
            evaluate_shadow_bands({"mode": "dry-run"},
                                  synthetic_bands())


class ConditionalWriterFaultTestCase(unittest.TestCase):
    def test_injected_500_never_masks_conditional_refusal(self):
        # Data #388 nit: conditional-writer fault scenarios
        # are in step 4 scope, and this closes the nit -- a
        # refusal is returned as 412/400 with the injection
        # still armed, not consumed by a masking 500.
        transport = FakeR2Transport(
            datetime(2026, 12, 30, 15, 0,
                     tzinfo=timezone.utc))
        url = "https://r2.example.test/bucket/key.txt"
        status, headers, _ = transport(
            "PUT", url, {"if-none-match": "*"}, b"one", 5)
        self.assertEqual(status, 200)
        transport.fail_next_put("key.txt")
        status, _, _ = transport(
            "PUT", url, {"if-none-match": "*"}, b"two", 5)
        self.assertEqual(status, 412)
        status, _, _ = transport(
            "PUT", url, {"if-match": "not-an-etag"}, b"two", 5)
        self.assertEqual(status, 400)
        # Injection untouched by either refusal: the next
        # Put that would land gets the 500, object intact.
        status, _, _ = transport("PUT", url, {}, b"two", 5)
        self.assertEqual(status, 500)
        status, _, body = transport("GET", url, {}, None, 5)
        self.assertEqual((status, body), (200, b"one"))
        # And the create-only writer recovers after the
        # fault: a conditional Put with the current ETag
        # lands once the injection is spent.
        status, _, _ = transport(
            "PUT", url, {"if-match": headers["ETag"]},
            b"two", 5)
        self.assertEqual(status, 200)


if __name__ == "__main__":
    unittest.main()
