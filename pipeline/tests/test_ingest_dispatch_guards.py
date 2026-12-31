"""Dispatch-path guard tests (item (4), Primary Dec 31, 2026).

Cycles 8 and 16 burned their first triage dispatch on a
rank_tie_break over 200 chars, found only after the manifest
load; cycle 3's exact-cover close failure named offender IDs
without the expected-vs-actual arithmetic. These tests pin:
the tie-break guard fails before any store read and names
length/limit/excess, a missing declaration with a pool fails
the same way, the CLI guard fires before store construction,
and exact-cover success/mismatch both carry expected-vs-actual
counts. Offline only.
"""
import io
import json
import os
import sys
import unittest
from contextlib import redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest.decision_index import (  # noqa: E402
    RANK_TIE_BREAK_MAX_CHARS,
    DecisionIndexError,
    exact_cover_expected_vs_actual,
    validate_exact_cover,
    validate_rank_tie_break_input,
)
from pipeline.ingest.triage_actions import (  # noqa: E402
    TriageActionsError,
    main,
    run_triage_dispatch,
)

A1, A2, A3 = "a1" * 32, "a2" * 32, "a3" * 32


def rid(n):
    return "%064x" % n


class ExplodingStore:
    """Any store access is a test failure: guards run first."""

    def __getattr__(self, name):
        raise AssertionError(
            "store touched (%s) before dispatch guard" % name)


class RankTieBreakGuardTestCase(unittest.TestCase):
    def test_at_limit_passes(self):
        value = "x" * RANK_TIE_BREAK_MAX_CHARS
        self.assertEqual(
            validate_rank_tie_break_input(value), value)

    def test_over_limit_names_length_limit_excess(self):
        with self.assertRaises(DecisionIndexError) as ctx:
            validate_rank_tie_break_input(
                "x" * (RANK_TIE_BREAK_MAX_CHARS + 17))
        self.assertEqual(
            ctx.exception.reason, "rank_tie_break_too_long")
        self.assertIn("217 chars", ctx.exception.detail)
        self.assertIn("limit is 200", ctx.exception.detail)
        self.assertIn("17 over", ctx.exception.detail)

    def test_multiline_and_blank_fail_named(self):
        for value in ("two\nlines", "   ", ""):
            with self.assertRaises(DecisionIndexError) as ctx:
                validate_rank_tie_break_input(value)
            self.assertEqual(
                ctx.exception.reason, "invalid_rank_tie_break")

    def test_dispatch_guard_before_any_store_read(self):
        with self.assertRaises(TriageActionsError) as ctx:
            run_triage_dispatch(
                ExplodingStore(), None,
                run_id="run-1", date_str="2026-12-31",
                reject_ids=[], ranked_pool_ids=[A1],
                rank_tie_break="x" * 201)
        self.assertEqual(
            ctx.exception.reason, "rank_tie_break_too_long")

    def test_missing_declaration_with_pool_fails_early(self):
        with self.assertRaises(TriageActionsError) as ctx:
            run_triage_dispatch(
                ExplodingStore(), None,
                run_id="run-1", date_str="2026-12-31",
                reject_ids=[], ranked_pool_ids=[A1, A2])
        self.assertEqual(
            ctx.exception.reason, "rank_tie_break_required")
        self.assertIn("2 IDs", ctx.exception.detail)

    def test_cli_guard_before_store_construction(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = main([
                "--run-id", "run-1", "--date", "2026-12-31",
                "--ranked-pool-ids", A1,
                "--rank-tie-break", "x" * 250])
        self.assertEqual(code, 1)
        report = json.loads(out.getvalue())
        self.assertEqual(
            report["reason"], "rank_tie_break_too_long")
        self.assertEqual(report["writes_attempted"], 0)


class ExactCoverLoggingTestCase(unittest.TestCase):
    def test_expected_vs_actual_counts(self):
        summary = exact_cover_expected_vs_actual(
            [rid(1), rid(2), rid(3)], {
                "headline_reject": [rid(1)],
                "brief": [rid(2), rid(2)],
                "already_curated": [rid(9)],
            })
        self.assertEqual(
            summary["expected_manifest_records"], 3)
        self.assertEqual(
            summary["actual_bucket_counts"]["brief"], 2)
        self.assertEqual(summary["actual_submitted_total"], 4)
        self.assertEqual(summary["unknown_count"], 1)
        self.assertEqual(summary["overlap_count"], 1)
        self.assertEqual(summary["missing_count"], 1)

    def test_success_carries_expected_vs_actual(self):
        report = validate_exact_cover(
            manifest_record_ids=[rid(1), rid(2)],
            headline_reject_ids=[rid(1)], brief_ids=[rid(2)],
            body_reject_ids=[], already_curated_ids=[])
        self.assertTrue(report["complete"])
        summary = report["expected_vs_actual"]
        self.assertEqual(
            summary["expected_manifest_records"], 2)
        self.assertEqual(summary["actual_submitted_total"], 2)
        self.assertEqual(summary["missing_count"], 0)

    def test_mismatch_detail_names_arithmetic(self):
        with self.assertRaises(DecisionIndexError) as ctx:
            validate_exact_cover(
                manifest_record_ids=[rid(1), rid(2), rid(3)],
                headline_reject_ids=[rid(1)], brief_ids=[],
                body_reject_ids=[], already_curated_ids=[rid(2)])
        self.assertEqual(
            ctx.exception.reason,
            "decision_index_exact_cover_mismatch")
        self.assertIn(
            "expected 3 manifest records",
            ctx.exception.detail)
        self.assertIn("submitted total 2", ctx.exception.detail)
        self.assertIn("missing 1", ctx.exception.detail)


if __name__ == "__main__":
    unittest.main()
