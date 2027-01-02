"""Audit-sample persistence tests (Data acceptance #pipeline
ts 1798706771.405239; split ruling ts 1798710362.237099;
Primary assignment #prs ts 1798711635.175749).

triage-report/v3 carries the exact audit_sample_ids (and the
below-pool stratum) in sampled order plus the selection
rule/version/seed, with empty/short-pool named, so the sample
reproduces from R2 alone. Legacy v1/v2 reports still parse
with the audit state named not_recorded_legacy_schema and are
never silently rewritten as v3. Offline only.
"""
import hashlib
import json
import unittest

from pipeline.ingest.decision_index import (
    AUDIT_SELECTION_RULE,
    AUDIT_SELECTION_VERSION,
    DecisionIndexError,
    build_triage_report,
    parse_triage_report,
    serialize_triage_report,
)

DATE = "2026-12-31"
RUN = "20261231T093102Z-f621a007"
MANIFEST_KEY = "manifests/20261231T093102Z-%s.json" % RUN


def rid(n):
    return "%064x" % n


def expected_sample(ids, size):
    return sorted(
        ids,
        key=lambda r: hashlib.sha256(
            ("%s:%s" % (RUN, r)).encode("utf-8")).hexdigest()
    )[:size]


def build(**over):
    kwargs = dict(
        run_id=RUN, date_str=DATE, manifest_key=MANIFEST_KEY,
        reject_ids=[rid(i) for i in range(1, 11)],
        ranked_pool_ids=[rid(20), rid(21)],
        below_pool_ids=[rid(i) for i in range(30, 38)],
        already_curated_ids=[rid(40)],
        rank_tie_break="headline_merit_then_priors_tiebreak_only",
        audit_sample_size=5)
    kwargs.update(over)
    return build_triage_report(**kwargs)


class AuditFieldsTestCase(unittest.TestCase):
    def test_v5_carries_exact_sample_and_rule(self):
        report = build()
        self.assertEqual(report["schema"], "triage-report/v9")
        self.assertEqual(
            report["audit_sample_ids"],
            expected_sample([rid(i) for i in range(1, 11)], 5))
        self.assertEqual(
            report["audit_sample_below_pool_ids"],
            expected_sample([rid(i) for i in range(30, 38)], 5))
        selection = report["audit_selection"]
        self.assertEqual(selection["rule"], AUDIT_SELECTION_RULE)
        self.assertEqual(
            selection["version"], AUDIT_SELECTION_VERSION)
        self.assertEqual(selection["seed"], RUN)
        self.assertEqual(selection["sample_size_per_stratum"], 5)
        self.assertEqual(selection["headline_reject_pool_size"], 10)
        self.assertEqual(selection["below_pool_size"], 8)
        self.assertEqual(
            selection["headline_reject_status"], "sampled")
        self.assertEqual(selection["below_pool_status"], "sampled")
        # Round-trips byte-stable through the stored shape.
        parsed = parse_triage_report(
            serialize_triage_report(report),
            expected_date=DATE, expected_run_id=RUN)
        self.assertEqual(parsed, report)

    def test_sampled_order_is_hash_order_not_sorted(self):
        report = build()
        self.assertNotEqual(
            report["audit_sample_ids"],
            sorted(report["audit_sample_ids"]))

    def test_empty_and_short_pool_named(self):
        report = build(
            reject_ids=[], below_pool_ids=[rid(30), rid(31)])
        selection = report["audit_selection"]
        self.assertEqual(
            selection["headline_reject_status"], "empty_pool")
        self.assertEqual(report["audit_sample_ids"], [])
        self.assertEqual(
            selection["below_pool_status"],
            "short_pool_all_taken")
        # Short pool: all taken, still hash order (reproducible
        # from the stored bucket alone).
        self.assertEqual(
            report["audit_sample_below_pool_ids"],
            expected_sample([rid(30), rid(31)], 5))

    def test_no_sample_requested_named(self):
        report = build(audit_sample_size=0)
        selection = report["audit_selection"]
        self.assertEqual(
            selection["headline_reject_status"],
            "no_sample_requested")
        self.assertEqual(
            selection["below_pool_status"], "no_sample_requested")
        self.assertEqual(report["audit_sample_ids"], [])

    def test_bad_sample_size_refused(self):
        for bad in (-1, True, 2.5, "5"):
            with self.assertRaises(DecisionIndexError):
                build(audit_sample_size=bad)

    def test_tampered_sample_is_corrupt(self):
        stored = json.loads(serialize_triage_report(build()))
        stored["audit_sample_ids"] = list(
            reversed(stored["audit_sample_ids"]))
        with self.assertRaises(DecisionIndexError):
            parse_triage_report(stored)

    def test_tampered_status_is_corrupt(self):
        stored = json.loads(serialize_triage_report(build()))
        stored["audit_selection"]["headline_reject_status"] = \
            "empty_pool"
        with self.assertRaises(DecisionIndexError):
            parse_triage_report(stored)

    def test_legacy_v2_parses_named_not_recorded(self):
        stored = json.loads(serialize_triage_report(build()))
        for key in ("audit_sample_ids",
                    "audit_sample_below_pool_ids",
                    "audit_selection", "scrape_results_key",
                    "unfetchable_domain_list_version",
                    "unfetchable_domain_flags",
                    "pre_tie_break_ranked_pool_ids",
                    "canonical_url_validation_version",
                    "canonical_url_flags",
                    "event_candidates",
                    "event_candidate_summary"):
            del stored[key]
        del stored["stale_drop_ids"]
        del stored["edgar_selection"]
        del stored["failure_decided_ids"]
        del stored["edgar_outcomes"]
        del stored["counts"]["stale_drop"]
        del stored["counts"]["failure_decided"]
        stored["schema"] = "triage-report/v2"
        parsed = parse_triage_report(stored)
        self.assertEqual(parsed["schema"], "triage-report/v2")
        self.assertEqual(parsed["audit_sample_ids"], [])
        self.assertEqual(
            parsed["audit_selection"]["version"],
            "not_recorded_legacy_schema")
        self.assertEqual(
            parsed["audit_selection"]["headline_reject_status"],
            "not_recorded_legacy_schema")
        # Re-serializing a legacy report never upgrades it.
        reserialized = json.loads(serialize_triage_report(parsed))
        self.assertEqual(reserialized["schema"], "triage-report/v2")
        self.assertNotIn("audit_sample_ids", reserialized)


if __name__ == "__main__":
    unittest.main()
