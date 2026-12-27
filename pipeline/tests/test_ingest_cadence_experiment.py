"""Dormant cadence-comparison wiring tests (preregistration §10.2).

Pins: config defaults to no experiment; Primary-go and q15
terms-record gates; registry phase_offset_minutes validation and
tick_phase_due offset windows; §7 accounting with the binding
excluded-pair pin (valid sibling of an invalid block is
reporting-only, never in the rate/floor denominator); §6 decision
bars; cluster/safety scope over every dispatched attempt.
"""
import copy
import json
import os
import unittest
from datetime import datetime, timezone

from pipeline.ingest import cadence, cadence_experiment as ce
from pipeline.ingest.registry import RegistryError, validate_registry

REGISTRY_PATH = os.path.join(
    os.path.dirname(__file__), "..", "ingest", "registry.json")


def block(block_id, pair_id, arm, first_seen=8, outcomes=None,
          stratum="market", **extra):
    outcomes = ["success", "success"] if outcomes is None else outcomes
    record = {
        "block_id": block_id, "pair_id": pair_id, "arm": arm,
        "stratum": stratum,
        "scheduled_attempts": len(outcomes)
        + len(extra.get("never_dispatched_reasons", [])),
        "attempt_outcomes": outcomes,
        "first_seen": first_seen,
    }
    record.update(extra)
    return record


def full_design(control_first=8, variant_first=12, stratum="market"):
    blocks = []
    for i in range(24):
        blocks.append(block("c%d" % i, "p%d" % i, "control",
                            control_first, stratum=stratum))
        blocks.append(block("v%d" % i, "p%d" % i, "variant",
                            variant_first, stratum=stratum))
    return blocks


class ConfigTest(unittest.TestCase):
    def test_default_is_no_experiment(self):
        self.assertIsNone(ce.DEFAULT_CONFIG)
        self.assertEqual(ce.validate_config(None), {"enabled": False})
        self.assertEqual(ce.validate_config(ce.DEFAULT_CONFIG),
                         {"enabled": False})

    def test_primary_go_required(self):
        with self.assertRaises(ce.CadenceExperimentError):
            ce.validate_config({"feed": "cnbc-finance",
                                "variant": "offset-q30"})

    def test_q15_needs_terms_record(self):
        with self.assertRaises(ce.CadenceExperimentError):
            ce.validate_config({"feed": "cnbc-finance",
                                "variant": "q15",
                                "primary_go": "ts 1"})
        ok = ce.validate_config(
            {"feed": "cnbc-finance", "variant": "q15",
             "primary_go": "ts 1",
             "terms_record": "sub-30 cleared, evidence in notes"})
        self.assertTrue(ok["enabled"])

    def test_unknown_feed_or_variant_rejected(self):
        for cfg in ({"feed": "marketwatch", "variant": "offset-q30",
                     "primary_go": "ts"},
                    {"feed": "cnbc-finance", "variant": "q5",
                     "primary_go": "ts"}):
            with self.assertRaises(ce.CadenceExperimentError):
                ce.validate_config(cfg)

    def test_phase_for_arm(self):
        self.assertEqual(ce.phase_for_arm("offset-q30", "control"),
                         (30, 0))
        self.assertEqual(ce.phase_for_arm("offset-q30", "variant"),
                         (30, 15))
        self.assertEqual(ce.phase_for_arm("q15", "variant"), (15, 0))


class PhaseOffsetTest(unittest.TestCase):
    def entry(self, offset):
        return {"poll_interval_minutes": 30,
                "phase_offset_minutes": offset}

    def at(self, minute):
        return datetime(2026, 12, 27, 12, minute,
                        tzinfo=timezone.utc)

    def test_control_windows_unchanged(self):
        for minute, due in ((0, True), (14, True), (15, False),
                            (30, True), (45, False)):
            self.assertEqual(
                cadence.tick_phase_due(self.entry(0), self.at(minute)),
                due, minute)

    def test_offset_variant_windows(self):
        for minute, due in ((0, False), (15, True), (29, True),
                            (30, False), (45, True)):
            self.assertEqual(
                cadence.tick_phase_due(self.entry(15), self.at(minute)),
                due, minute)

    def registry_with_offset(self, source_id, offset, mode="tick-phase"):
        with open(REGISTRY_PATH) as handle:
            registry = json.load(handle)
        registry = copy.deepcopy(registry)
        for entry in registry["sources"]:
            if entry["id"] == source_id:
                entry["phase_offset_minutes"] = offset
                if mode is None:
                    entry.pop("cadence_mode", None)
                else:
                    entry["cadence_mode"] = mode
        return registry

    def test_registry_control_offsets_pinned_zero(self):
        with open(REGISTRY_PATH) as handle:
            registry = json.load(handle)
        validate_registry(registry)
        for entry in registry["sources"]:
            if entry["id"] in ce.FEEDS:
                self.assertEqual(entry["phase_offset_minutes"], 0)

    def test_registry_offset_validation(self):
        validate_registry(
            self.registry_with_offset("cnbc-finance", 15))
        for bad in (10, 30, -15, True, "15", 15.0):
            with self.assertRaises(RegistryError, msg=repr(bad)):
                validate_registry(
                    self.registry_with_offset("cnbc-finance", bad))
        with self.assertRaisesRegex(RegistryError, "got None"):
            validate_registry(self.registry_with_offset(
                "cnbc-finance", 15, mode=None))

    def test_cadence_fields_rejected_on_non_outlet(self):
        # skip_reason honors cadence_mode/offset family-blind, but
        # tick-phase is outlet-only (quota/auth sources keep the
        # fail-closed cadence-state rule), so the fields must not
        # validate on any other family, even at offset 0.
        for source_id, offset, mode in (
                ("google-news-earnings-guidance", 15, "tick-phase"),
                ("edgar-8k", 0, "tick-phase"),
                ("alpaca-news", 0, None)):
            with self.assertRaises(RegistryError, msg=source_id):
                validate_registry(self.registry_with_offset(
                    source_id, offset, mode=mode))


class AccountingTest(unittest.TestCase):
    def test_excluded_pair_sibling_reporting_only(self):
        # The binding pin: pair p0's variant block is invalid
        # (cap-truncated), so its valid control sibling must not
        # enter the §7 rate/floor denominator.
        blocks = full_design()
        blocks[1] = block("v0", "p0", "variant", 12,
                          outcomes=["success"],
                          never_dispatched_reasons=["cap_truncated"],
                          cap_truncated=True)
        report = ce.summarize_blocks(blocks, "offset-q30")
        self.assertEqual(report["excluded_pairs"], ["p0"])
        self.assertEqual(
            report["arms"]["control"]["rate_denominator"], 46)
        self.assertEqual(
            report["arms"]["control"]["reporting_only_dispatched"], 2)
        self.assertEqual(
            report["arms"]["variant"]["rate_denominator"], 46)
        reasons = {b["block_id"]: b["reason"]
                   for b in report["reporting_only_blocks"]}
        self.assertEqual(reasons["c0"], "excluded_pair_sibling")
        self.assertEqual(reasons["v0"], "invalid_block")
        # 23 valid pairs: inconclusive, never a pass by default.
        self.assertEqual(report["decision"],
                         "inconclusive_keep_control")

    def test_discarded_replacement_reporting_only_and_budget(self):
        blocks = full_design()
        blocks.append(block("rc", "rp", "control", 8, counted=False,
                            replacement_quad_id="rq1"))
        blocks.append(block("rv", "rp", "variant", 20, counted=False,
                            replacement_quad_id="rq1"))
        report = ce.summarize_blocks(blocks, "offset-q30")
        self.assertEqual(report["replacement_budget_charges"], 1)
        self.assertEqual(report["discarded_pairs"],
                         [{"pair_id": "rp", "first_seen": 28}])
        self.assertEqual(
            report["arms"]["variant"]["rate_denominator"], 48)
        self.assertEqual(report["decision"],
                         "variant_replaces_control")

    def test_offset_bar_and_majority(self):
        # +1.0/15 mean diff (12 vs 8 per block), wins 24/24.
        report = ce.summarize_blocks(full_design(), "offset-q30")
        self.assertEqual(report["decision"],
                         "variant_replaces_control")
        self.assertEqual(report["pair_wins"], 24)
        # Same counts under q15 bar: +50% and +1.0 meets it too;
        # a smaller lift (+0.5/15) fails q15 absolute floor.
        small = ce.summarize_blocks(
            full_design(control_first=8, variant_first=10), "q15")
        self.assertEqual(small["decision"], "keep_control")

    def test_throttle_rate_and_floor(self):
        blocks = full_design()
        for i in range(3):  # variant failures 3/48 vs control 0
            blocks[2 * i + 1]["attempt_outcomes"] = \
                ["http_500", "success"]
        report = ce.summarize_blocks(blocks, "offset-q30")
        self.assertFalse(report["throttle_rule_passed"])
        self.assertEqual(report["decision"], "keep_control")

    def test_variant_cluster_in_invalid_block_still_counts(self):
        blocks = full_design()
        blocks[1] = block("v0", "p0", "variant", 0,
                          outcomes=["http_429", "http_503"],
                          cap_truncated=True)
        report = ce.summarize_blocks(blocks, "offset-q30")
        self.assertTrue(report["variant_cluster_unpaired"])
        self.assertTrue(any(
            c["kind"] == "within_block" for c in report["clusters"]))

    def test_safety_stop_attribution(self):
        blocks = [
            block("c0", "p0", "control", 0,
                  outcomes=["http_429", "success"]),
            block("v0", "p0", "variant", 0,
                  outcomes=["http_429", "http_503"]),
        ]
        report = ce.summarize_blocks(blocks, "offset-q30")
        # Streak spans the arm boundary: 1 control + 2 variant
        # consecutive throttles after the success break... the
        # variant pair alone is 2, so no 3-streak completes.
        self.assertEqual(report["safety_stops"], [])
        blocks[0]["attempt_outcomes"] = ["success", "http_429"]
        report = ce.summarize_blocks(blocks, "offset-q30")
        self.assertEqual(len(report["safety_stops"]), 1)
        self.assertTrue(report["safety_stops"][0]["variant_failed"])

    def test_replacement_budget_over_cap_inconclusive(self):
        # Data nit on #327: charges were reported but the decision
        # never failed closed over the section 8 hard cap (2), so
        # a runner violating it could still reach a variant win.
        blocks = full_design()
        for i in range(3):
            blocks.append(block("rc%d" % i, "rp%d" % i, "control",
                                8, counted=False,
                                replacement_quad_id="rq%d" % i))
            blocks.append(block("rv%d" % i, "rp%d" % i, "variant",
                                20, counted=False,
                                replacement_quad_id="rq%d" % i))
        report = ce.summarize_blocks(blocks, "offset-q30")
        self.assertEqual(report["replacement_budget_charges"], 3)
        self.assertEqual(report["decision"],
                         "inconclusive_keep_control")
        self.assertIn("replacement budget",
                      report["decision_reason"])

    def test_pair_stratum_mismatch_raises(self):
        blocks = full_design()
        blocks[1]["stratum"] = "overnight"
        with self.assertRaises(ce.CadenceExperimentError):
            ce.summarize_blocks(blocks, "offset-q30")

    def test_duplicate_block_id_raises(self):
        blocks = full_design()
        blocks[1]["block_id"] = blocks[0]["block_id"]
        with self.assertRaises(ce.CadenceExperimentError):
            ce.summarize_blocks(blocks, "offset-q30")

    def test_malformed_block_fails_closed(self):
        bad = block("c0", "p0", "control")
        bad["scheduled_attempts"] = 5
        with self.assertRaises(ce.CadenceExperimentError):
            ce.summarize_blocks([bad], "offset-q30")


if __name__ == "__main__":
    unittest.main()
