"""Tests for the offline EDGAR sizing analyzer (dormant).

Pure computation over recorded page-1 fields: no fetch, no
registry change, nothing registered/enabled/polled. The
definitions pinned here are the recorded measurement method
(Primary #prs ts 1798553155.847609): entries within 15m
before fetched_at, censored flag when page 1 does not reach
back across the window, lower bound never extrapolated.
"""
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest.edgar_sizing import (  # noqa: E402
    allocate_pages,
    pacing_seconds,
    pacing_wait_seconds,
    pages_needed,
    summarize_page,
)

FETCHED = datetime(2026, 12, 29, 21, 30, tzinfo=timezone.utc)


def stamps(*minutes_before):
    return [FETCHED - timedelta(minutes=m) for m in minutes_before]


class SummarizePageTestCase(unittest.TestCase):
    def test_short_page_is_exact(self):
        summary = summarize_page("4", FETCHED, stamps(1, 5, 14))
        self.assertEqual(summary["entries"], 3)
        self.assertFalse(summary["page_full"])
        self.assertFalse(summary["censored"])
        self.assertEqual(summary["fresh_per_window"], 3)
        self.assertTrue(summary["fresh_per_window_exact"])
        self.assertEqual(summary["span_seconds"], 13 * 60)

    def test_window_boundary_belongs_to_previous_tick(self):
        # Exactly at window start: previous tick's coverage.
        # Exactly at fetched_at: counted fresh.
        summary = summarize_page(
            "SCHEDULE 13D", FETCHED,
            [FETCHED - timedelta(minutes=15), FETCHED,
             FETCHED - timedelta(minutes=16)])
        self.assertEqual(summary["entries_in_window"], 1)

    def test_full_page_inside_window_is_censored_lower_bound(self):
        page = stamps(*[i / 10 for i in range(100)])  # 0..9.9m ago
        summary = summarize_page("4", FETCHED, page)
        self.assertTrue(summary["page_full"])
        self.assertTrue(summary["censored"])
        self.assertEqual(summary["fresh_per_window"], 100)
        self.assertFalse(summary["fresh_per_window_exact"])

    def test_full_page_reaching_window_start_is_exact(self):
        page = stamps(20, *[i / 10 for i in range(99)])
        summary = summarize_page("8-K", FETCHED, page)
        self.assertTrue(summary["page_full"])
        self.assertFalse(summary["censored"])
        self.assertEqual(summary["fresh_per_window"], 99)
        self.assertTrue(summary["fresh_per_window_exact"])

    def test_future_dated_counted_separately_never_fresh(self):
        summary = summarize_page(
            "4", FETCHED,
            stamps(1) + [FETCHED + timedelta(minutes=2)])
        self.assertEqual(summary["future_dated"], 1)
        self.assertEqual(summary["entries_in_window"], 1)
        # Fail-closed (Data #360 nit 1): a future-dated stamp
        # makes the count inexact, matching the README.
        self.assertFalse(summary["fresh_per_window_exact"])

    def test_unparseable_and_naive_make_summary_inexact(self):
        summary = summarize_page(
            "4", FETCHED,
            stamps(1) + ["not-a-date", "2026-12-29T21:29:00", None])
        self.assertEqual(summary["unparseable_timestamps"], 3)
        self.assertEqual(summary["entries"], 4)
        self.assertEqual(summary["fresh_per_window"], 1)
        self.assertFalse(summary["fresh_per_window_exact"])

    def test_iso_strings_and_offsets_parse(self):
        summary = summarize_page(
            "4", "2026-12-29T21:30:00Z",
            ["2026-12-29T21:29:00+00:00",
             "2026-12-29T16:28:00-05:00"])  # = 21:28 UTC
        self.assertEqual(summary["entries_in_window"], 2)
        self.assertEqual(summary["fetched_at"],
                         "2026-12-29T21:30:00+00:00")

    def test_empty_page_is_exact_zero(self):
        summary = summarize_page("SCHEDULE 13D", FETCHED, [])
        self.assertEqual(summary["fresh_per_window"], 0)
        self.assertTrue(summary["fresh_per_window_exact"])
        self.assertIsNone(summary["oldest"])
        self.assertIsNone(summary["span_seconds"])

    def test_naive_fetched_at_rejected(self):
        with self.assertRaises(ValueError):
            summarize_page("4", datetime(2026, 12, 29, 21, 30), [])


class UniqueAccessionTestCase(unittest.TestCase):
    # Data pin (#prs ts 1798584386.212059): 13D page entries
    # are role pairs per filing, so unique accessions and
    # entries-per-unique must be pinned before depth reliance.
    def test_role_pair_entries_count_once_per_filing(self):
        # 100 entries / 50 filings, each accession twice, all
        # in window: the Dec 29 daytime 13D shape.
        page = stamps(*[i / 10 for i in range(50)] * 2)
        accessions = ["0000000001-26-%06d" % i
                      for i in range(50)] * 2
        summary = summarize_page("SCHEDULE 13D", FETCHED, page,
                                 entry_accessions=accessions)
        self.assertTrue(summary["accession_identity_recorded"])
        self.assertEqual(summary["entries"], 100)
        self.assertEqual(summary["unique_accessions"], 50)
        self.assertEqual(summary["duplicate_entries"], 50)
        self.assertEqual(
            summary["entries_per_unique_accession"], 2.0)
        self.assertEqual(
            summary["unique_accessions_in_window"], 50)
        self.assertEqual(summary["missing_accessions"], 0)

    def test_unique_in_window_uses_paired_stamps(self):
        # Same filing straddling the window start counts once
        # in-window; a filing only outside does not.
        summary = summarize_page(
            "SCHEDULE 13D", FETCHED, stamps(20, 5, 30),
            entry_accessions=["0000000001-26-000001",
                              "0000000001-26-000001",
                              "0000000001-26-000002"])
        self.assertEqual(summary["unique_accessions"], 2)
        self.assertEqual(
            summary["unique_accessions_in_window"], 1)
        self.assertTrue(summary["unique_accessions_exact"])

    def test_missing_accession_makes_unique_inexact(self):
        summary = summarize_page(
            "4", FETCHED, stamps(1, 2, 3),
            entry_accessions=["0000000001-26-000001", None, "  "])
        self.assertEqual(summary["unique_accessions"], 1)
        self.assertEqual(summary["missing_accessions"], 2)
        self.assertFalse(summary["unique_accessions_exact"])
        self.assertFalse(
            summary["unique_accessions_exact_for_page"])
        self.assertFalse(
            summary["unique_accessions_exact_for_window"])
        # Duplicate/ratio withheld, not identified-only values
        # dressed as page facts (Data #370 nit 1): 3 entries /
        # 1 identified / 2 missing must not read ratio 1.0,
        # duplicates 0.
        self.assertIsNone(summary["duplicate_entries"])
        self.assertIsNone(
            summary["entries_per_unique_accession"])
        # Entry count itself stays exact; only identity is not.
        self.assertTrue(summary["fresh_per_window_exact"])

    def test_censored_full_page_exact_for_page_not_window(self):
        # Data #370 nit 3: a full 100-entry / 50-filing page
        # inside the window is censored, so the in-window
        # unique count is a lower bound -- but the unique
        # count over the page itself is exact and must say so.
        page = stamps(*[i / 10 for i in range(50)] * 2)
        accessions = ["0000000001-26-%06d" % i
                      for i in range(50)] * 2
        summary = summarize_page("SCHEDULE 13D", FETCHED, page,
                                 entry_accessions=accessions)
        self.assertTrue(summary["censored"])
        self.assertEqual(summary["unique_accessions"], 50)
        self.assertTrue(
            summary["unique_accessions_exact_for_page"])
        self.assertFalse(
            summary["unique_accessions_exact_for_window"])
        self.assertFalse(summary["unique_accessions_exact"])
        # No missing identity, so duplicate/ratio still pin.
        self.assertEqual(summary["duplicate_entries"], 50)
        self.assertEqual(
            summary["entries_per_unique_accession"], 2.0)

    def test_no_accessions_recorded_is_none_never_guessed(self):
        # Duplicate timestamps alone prove no identity.
        summary = summarize_page("SCHEDULE 13D", FETCHED,
                                 stamps(1, 1))
        self.assertFalse(summary["accession_identity_recorded"])
        self.assertIsNone(summary["unique_accessions"])
        self.assertIsNone(
            summary["entries_per_unique_accession"])
        self.assertFalse(summary["unique_accessions_exact"])
        self.assertFalse(
            summary["unique_accessions_exact_for_page"])
        self.assertFalse(
            summary["unique_accessions_exact_for_window"])

    def test_accession_length_mismatch_raises(self):
        with self.assertRaises(ValueError):
            summarize_page("4", FETCHED, stamps(1, 2),
                           entry_accessions=[
                               "0000000001-26-000001"])

    def test_empty_page_unique_is_zero_not_division(self):
        summary = summarize_page("4", FETCHED, [],
                                 entry_accessions=[])
        self.assertEqual(summary["unique_accessions"], 0)
        self.assertIsNone(
            summary["entries_per_unique_accession"])
        self.assertEqual(summary["duplicate_entries"], 0)
        self.assertTrue(
            summary["unique_accessions_exact_for_page"])
        self.assertTrue(
            summary["unique_accessions_exact_for_window"])


class PagesNeededTestCase(unittest.TestCase):
    def test_depth_from_exact_rate(self):
        summary = summarize_page("4", FETCHED, stamps(1) * 250,
                                 page_size=1000)
        need = pages_needed(summary)
        self.assertEqual(need["pages_needed"], 3)
        self.assertFalse(need["exceeds_max_pages"])
        self.assertFalse(need["is_lower_bound"])

    def test_censored_depth_is_lower_bound_and_can_exceed_cap(self):
        summary = summarize_page("4", FETCHED, stamps(1) * 450,
                                 page_size=1000)
        summary["fresh_per_window_exact"] = False
        need = pages_needed(summary)
        self.assertEqual(need["pages_needed"], 5)
        self.assertTrue(need["exceeds_max_pages"])
        self.assertTrue(need["is_lower_bound"])

    def test_zero_fresh_still_needs_first_page(self):
        summary = summarize_page("4", FETCHED, [])
        self.assertEqual(pages_needed(summary)["pages_needed"], 1)


class PacingAndAllocationTestCase(unittest.TestCase):
    def test_four_forms_four_pages_is_240s_of_spacing(self):
        self.assertEqual(pacing_seconds([4, 4, 4, 4]), 240.0)
        self.assertEqual(pacing_seconds([1, 1]), 30.0)
        self.assertEqual(pacing_seconds([]), 0.0)

    def _needs(self, *pairs):
        return [{"form_type": form, "pages_needed": pages}
                for form, pages in pairs]

    def test_round_robin_never_starves_last_form_first(self):
        result = allocate_pages(
            self._needs(("8-K", 4), ("6-K", 4), ("4", 4),
                        ("SCHEDULE 13D", 4)),
            max_total_pages=6)
        self.assertEqual(result["allocation"],
                         {"8-K": 2, "6-K": 2, "4": 1,
                          "SCHEDULE 13D": 1})
        self.assertEqual(result["total_pages"], 6)
        self.assertEqual(sorted(result["starved"]),
                         ["4", "6-K", "8-K", "SCHEDULE 13D"])

    def test_allocation_respects_need_and_per_form_cap(self):
        result = allocate_pages(
            self._needs(("8-K", 1), ("4", 9)),
            max_total_pages=20, max_pages_per_form=4)
        self.assertEqual(result["allocation"], {"8-K": 1, "4": 4})
        # 4 is starved by the cap, named even with budget spare.
        self.assertEqual(result["starved"], ["4"])

    def test_pacing_wait_is_budget_minus_first_fetch(self):
        # Data #360 nit 3: 240s is the budget upper bound;
        # actual sleep waits at most 225s for 16 pages (first
        # fetch never sleeps, fetch time counts).
        self.assertEqual(pacing_wait_seconds([4, 4, 4, 4]), 225.0)
        self.assertEqual(pacing_wait_seconds([1]), 0.0)
        self.assertEqual(pacing_wait_seconds([]), 0.0)

    def test_lower_bound_forms_named_even_when_satisfied(self):
        # Data #360 nit 2: a censored form at its lower-bound
        # need looks satisfied; it must still be named.
        needs = [{"form_type": "8-K", "pages_needed": 1,
                  "is_lower_bound": False},
                 {"form_type": "4", "pages_needed": 2,
                  "is_lower_bound": True}]
        result = allocate_pages(needs, max_total_pages=10)
        self.assertEqual(result["allocation"], {"8-K": 1, "4": 2})
        self.assertEqual(result["starved"], [])
        self.assertEqual(result["lower_bound_forms"], ["4"])

    def test_zero_budget_allocates_nothing_and_names_all(self):
        result = allocate_pages(self._needs(("8-K", 2), ("4", 1)),
                                max_total_pages=0)
        self.assertEqual(result["allocation"], {"8-K": 0, "4": 0})
        self.assertEqual(result["starved"], ["8-K", "4"])


if __name__ == "__main__":
    unittest.main()
