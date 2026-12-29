"""Biweekly body-expiry pure core (design PR #336 slice 1).

Pins Data's five binding nits: named dry-run credential
gate, two-phase linkage with excluded > age_unestablished
precedence and record_id null on absent linkage, pre-delete
audit without outcomes, max(1, ceil) caps arithmetic with
the kill-switch GET in Class B, and UTC calendar-date age
units (date-diff >= 15 candidate, exactly 14 kept).
"""

import unittest
from datetime import date, datetime, timedelta, timezone

from pipeline.ingest import body_expiry
from pipeline.ingest.body_expiry import (
    audit_keys,
    build_completion_audit,
    build_pre_delete_audit,
    caps_projection,
    classify_snapshot,
    listing_pages,
)

RUN_DATE = date(2026, 12, 29)
UTC = timezone.utc


def obj(key, *, modified_days_ago=20, size=100):
    modified = datetime(2026, 12, 29, 12, tzinfo=UTC) - timedelta(
        days=modified_days_ago)
    return {"key": key, "size": size, "last_modified": modified}


def classify(objects, **kwargs):
    kwargs.setdefault("run_date", RUN_DATE)
    return classify_snapshot(objects, **kwargs)


class AgeBasisTestCase(unittest.TestCase):
    def test_all_signals_old_is_candidate(self):
        report = classify([obj("bodies/2026-12-01/abc.txt")])
        self.assertEqual(report["candidate_count"], 1)
        entry = report["buckets"]["candidate"][0]
        self.assertEqual(entry["youngest_age_days"], 20)
        self.assertIsNone(entry["record_id"])

    def test_exactly_14_days_kept_15_candidate(self):
        kept = classify([obj("bodies/2026-12-15/abc.txt",
                             modified_days_ago=14)])
        self.assertEqual(kept["bucket_counts"]["kept_young"], 1)
        gone = classify([obj("bodies/2026-12-14/abc.txt",
                             modified_days_ago=15)])
        self.assertEqual(gone["candidate_count"], 1)

    def test_youngest_signal_decides(self):
        # Old key date, young last_modified (repair rerun /
        # move-on-reject shape): kept, never deleted on the
        # oldest signal.
        report = classify([obj("bodies/2026-11-01/abc.txt",
                               modified_days_ago=2)])
        self.assertEqual(report["bucket_counts"]["kept_young"], 1)
        self.assertEqual(report["candidate_count"], 0)

    def test_age_units_are_utc_calendar_dates(self):
        # Instant age 14d23h (>14*24h) but UTC date-diff 14:
        # kept. An instant rule would delete this body.
        report = classify_snapshot(
            [{"key": "bodies/2026-12-01/abc.txt", "size": 1,
              "last_modified":
                  datetime(2026, 12, 15, 0, 30, tzinfo=UTC)}],
            run_date=datetime(2026, 12, 29, 23, 30, tzinfo=UTC))
        self.assertEqual(report["bucket_counts"]["kept_young"], 1)
        # Converse: instant age 14d1h but UTC date-diff 15:
        # candidate. The calendar date decides both ways.
        report = classify_snapshot(
            [{"key": "bodies/2026-12-01/abc.txt", "size": 1,
              "last_modified":
                  datetime(2026, 12, 14, 23, 30, tzinfo=UTC)}],
            run_date=datetime(2026, 12, 29, 0, 30, tzinfo=UTC))
        self.assertEqual(report["candidate_count"], 1)
        self.assertEqual(report["age_basis"],
                         "utc_calendar_date_diff>=15")

    def test_future_dated_signal_aborts(self):
        report = classify([obj("bodies/2027-01-05/abc.txt",
                               modified_days_ago=20)])
        self.assertEqual(
            report["bucket_counts"]["age_unestablished"], 1)
        self.assertTrue(report["deletes_nothing"])
        self.assertIn("age_unestablished_present",
                      report["blockers"])

    def test_missing_or_naive_last_modified_unestablished(self):
        for bad in (None, datetime(2026, 12, 1, 12)):
            report = classify([{
                "key": "bodies/2026-12-01/abc.txt", "size": 1,
                "last_modified": bad}])
            self.assertEqual(
                report["bucket_counts"]["age_unestablished"], 1)

    def test_unparseable_key_unestablished(self):
        report = classify([obj("bodies/not-a-date/abc.txt")])
        entry = report["buckets"]["age_unestablished"][0]
        self.assertEqual(entry["reason"], "unparseable_body_key")


class LinkageTestCase(unittest.TestCase):
    KEY = "bodies/2026-12-01/abc.txt"

    def test_absent_linkage_normal_record_id_null(self):
        report = classify([obj(self.KEY)])
        self.assertEqual(report["candidate_count"], 1)
        self.assertIsNone(
            report["buckets"]["candidate"][0]["record_id"])

    def test_linkage_date_can_keep_young(self):
        report = classify(
            [obj(self.KEY)],
            linkage={self.KEY: {"record_id": "r1",
                                "linkage_date": "2026-12-20"}})
        self.assertEqual(report["bucket_counts"]["kept_young"], 1)
        entry = report["buckets"]["kept_young"][0]
        self.assertEqual(entry["record_id"], "r1")

    def test_linkage_error_aborts(self):
        report = classify(
            [obj(self.KEY)],
            linkage={self.KEY: {"error": "read failed"}})
        self.assertEqual(
            report["bucket_counts"]["age_unestablished"], 1)
        self.assertTrue(report["deletes_nothing"])

    def test_linkage_only_for_prescreen_candidates(self):
        # A kept-young body never reaches phase 2, so a
        # linkage error recorded for it cannot abort the run.
        young = "bodies/2026-12-28/abc.txt"
        report = classify(
            [obj(young, modified_days_ago=1)],
            linkage={young: {"error": "must not be consulted"}})
        self.assertEqual(report["bucket_counts"]["kept_young"], 1)
        self.assertEqual(
            report["bucket_counts"]["age_unestablished"], 0)


class ExclusionTestCase(unittest.TestCase):
    def test_excluded_beats_unestablished(self):
        key = "bodies/2026-12-25/pre-layout.txt"
        report = classify(
            [{"key": key, "size": 5, "last_modified": None}],
            exclusion_keys=[key], exclusions_reviewed=True)
        self.assertEqual(
            report["bucket_counts"]
            ["excluded_pre_layout_pending_ben"], 1)
        self.assertEqual(
            report["bucket_counts"]["age_unestablished"], 0)

    def test_unreviewed_exclusions_never_write_ready(self):
        report = classify(
            [obj("bodies/2026-12-01/abc.txt")],
            mode="write", candidate_ceiling=10)
        self.assertFalse(report["write_ready"])
        self.assertIn("exclusions_unreviewed", report["blockers"])

    def test_write_ready_requires_ceiling_from_first_dry_run(self):
        base = dict(mode="write", exclusions_reviewed=True)
        unset = classify([obj("bodies/2026-12-01/abc.txt")], **base)
        self.assertIn("candidate_ceiling_unset", unset["blockers"])
        self.assertFalse(unset["write_ready"])
        over = classify([obj("bodies/2026-12-01/abc.txt")],
                        candidate_ceiling=0, **base)
        self.assertIn("candidate_ceiling_exceeded",
                      over["blockers"])
        ready = classify([obj("bodies/2026-12-01/abc.txt")],
                         candidate_ceiling=10, **base)
        self.assertTrue(ready["write_ready"])
        self.assertFalse(ready["deletes_nothing"])
        self.assertEqual(ready["deletes_attempted"], 0)


class ReportShapeTestCase(unittest.TestCase):
    def test_buckets_foot_per_prefix_and_total(self):
        report = classify([
            obj("bodies/2026-12-01/a.txt"),
            obj("bodies-rejected/2026-12-01/b.txt"),
            obj("bodies/2026-12-28/c.txt", modified_days_ago=1),
            obj("bodies/junk/d.txt"),
        ])
        self.assertEqual(report["snapshot_count"], 4)
        self.assertEqual(
            sum(report["bucket_counts"].values()), 4)
        self.assertEqual(
            report["per_prefix_bucket_counts"]["bodies/"]
            ["candidate"], 1)
        self.assertEqual(
            report["per_prefix_bucket_counts"]["bodies-rejected/"]
            ["candidate"], 1)
        self.assertEqual(report["candidate_bytes"], 200)

    def test_dry_run_credential_gate_named_read_only(self):
        report = classify([])
        self.assertEqual(report["credential_gate"],
                         "read_only_snapshot")
        self.assertFalse(report["write_ready"])
        self.assertEqual(report["deletes_attempted"], 0)
        write = classify([], mode="write")
        self.assertEqual(write["credential_gate"],
                         "deletion_writes_enabled")


class CapsTestCase(unittest.TestCase):
    def test_listing_pages_minimum_one(self):
        self.assertEqual(listing_pages(0), 1)
        self.assertEqual(listing_pages(1000), 1)
        self.assertEqual(listing_pages(1001), 2)

    def test_projection_counts_kill_switch_get_class_b(self):
        projection = caps_projection(
            bodies_count=0, rejected_count=0, linkage_lookups=0)
        self.assertEqual(projection["class_a_attempts"],
                         2 * 2 + 2)
        self.assertEqual(projection["class_b_attempts"], 1)
        self.assertFalse(projection["refuses"])

    def test_class_a_binds_near_48k_single_prefix(self):
        # 24k in one prefix: 2 * (24 + 1) + 2 = 52, fine.
        fine = caps_projection(bodies_count=24000,
                               rejected_count=0,
                               linkage_lookups=0)
        self.assertEqual(fine["class_a_attempts"], 52)
        self.assertFalse(fine["refuses"])
        # 48k: 2 * (48 + 1) + 2 = 100, at cap; 49k refuses.
        at_cap = caps_projection(bodies_count=48000,
                                 rejected_count=0,
                                 linkage_lookups=0)
        self.assertEqual(at_cap["class_a_attempts"], 100)
        self.assertFalse(at_cap["refuses"])
        over = caps_projection(bodies_count=49000,
                               rejected_count=0,
                               linkage_lookups=0)
        self.assertTrue(over["refuses"])

    def test_linkage_lookups_charged_class_b(self):
        projection = caps_projection(
            bodies_count=10, rejected_count=0,
            linkage_lookups=500)
        self.assertEqual(projection["class_b_attempts"], 501)
        self.assertTrue(projection["refuses"])


class AuditTestCase(unittest.TestCase):
    KEY = "bodies/2026-12-01/abc.txt"

    def _report(self):
        return classify(
            [obj(self.KEY)],
            linkage={self.KEY: {"record_id": "r1",
                                "linkage_date": "2026-12-01"}})

    def test_audit_keys_are_siblings(self):
        pre, completion = audit_keys(RUN_DATE, "dispatch-1")
        self.assertEqual(
            pre, "manifests/deletion/2026-12-29/dispatch-1.json")
        self.assertEqual(
            completion,
            "manifests/deletion/2026-12-29/"
            "dispatch-1.completion.json")
        with self.assertRaises(ValueError):
            audit_keys(RUN_DATE, "../escape")

    def test_pre_delete_audit_has_no_outcomes(self):
        audit = build_pre_delete_audit(
            self._report(), dispatch_id="d1",
            kill_switch_state="clear")
        self.assertEqual(audit["record_ids"], ["r1"])
        self.assertNotIn("outcomes", audit)
        self.assertNotIn("outcome", audit["candidates"][0])
        self.assertEqual(
            audit["candidates"][0]["signals"]["key_date"],
            "2026-12-01")

    def test_completion_audit_outcomes_exact_cover(self):
        report = self._report()
        audit = build_completion_audit(
            report, dispatch_id="d1",
            outcomes={self.KEY: "already_absent"},
            verification={"verified": True})
        self.assertEqual(audit["already_absent"], 1)
        self.assertEqual(audit["deleted_this_run"], 0)
        with self.assertRaises(ValueError):
            build_completion_audit(
                report, dispatch_id="d1", outcomes={},
                verification={})
        with self.assertRaises(ValueError):
            build_completion_audit(
                report, dispatch_id="d1",
                outcomes={self.KEY: "deleted_maybe"},
                verification={})


class DormancyTestCase(unittest.TestCase):
    def test_core_imports_no_store_or_workflow(self):
        import pathlib
        source = pathlib.Path(body_expiry.__file__).read_text()
        for needle in ("import requests", "urllib", "boto",
                       "os.environ", "subprocess"):
            self.assertNotIn(needle, source)


class BindingNits354TestCase(unittest.TestCase):
    """Data #354 nits binding before dry-run reliance/wiring
    (#prs ts 1798530332.948089 + ts 1798530623.033079)."""

    def test_per_prefix_footing_counts_unparseable_and_excluded(self):
        excluded = "bodies-rejected/pre-layout-junk.txt"
        report = classify([
            obj("bodies/2026-12-01/a.txt", size=10),
            obj("bodies/junk/d.txt", size=20),
            obj(excluded, size=30),
            obj("bodies-rejected/2026-12-28/e.txt",
                modified_days_ago=1, size=40),
        ], exclusion_keys=[excluded], exclusions_reviewed=True)
        per_prefix = report["per_prefix_bucket_counts"]
        self.assertEqual(
            sum(sum(c.values()) for c in per_prefix.values()),
            report["snapshot_count"])
        self.assertEqual(per_prefix["bodies/"]["age_unestablished"], 1)
        self.assertEqual(
            per_prefix["bodies-rejected/"]
            ["excluded_pre_layout_pending_ben"], 1)
        # Caps snapshot counts charge the junk/excluded keys too.
        self.assertEqual(
            report["per_prefix_snapshot"]["bodies/"],
            {"count": 2, "bytes": 30})
        self.assertEqual(
            report["per_prefix_snapshot"]["bodies-rejected/"],
            {"count": 2, "bytes": 70})
        self.assertEqual(report["snapshot_bytes"], 100)

    def test_linkage_class_b_charges_prescreen_consultations(self):
        # 600 pre-screen, linkage keeps 200 young: final
        # candidates 400 but 600 lookups happened, so Class B
        # is 601 and the projection refuses (Data example).
        objects, linkage = [], {}
        for i in range(600):
            key = "bodies/2026-12-01/%04d.txt" % i
            objects.append(obj(key))
            if i < 200:
                linkage[key] = {"record_id": "r%d" % i,
                                "linkage_date": "2026-12-20"}
        report = classify(objects, linkage=linkage)
        self.assertEqual(report["candidate_count"], 400)
        self.assertEqual(report["linkage_consulted_count"], 600)
        projection = report["caps_projection"]
        self.assertEqual(projection["linkage_lookups"], 600)
        self.assertEqual(projection["class_b_attempts"], 601)
        self.assertTrue(projection["refuses"])
        self.assertIn("caps_projection_exceeds_cap",
                      report["blockers"])

    def test_audit_keys_dispatch_id_completion_suffix_rejected(self):
        # 'd1.completion' pre-delete key would collide with
        # the completion key for dispatch 'd1'.
        with self.assertRaises(ValueError):
            audit_keys(RUN_DATE, "d1.completion")

    def test_pre_delete_audit_snapshot_bytes_and_gate_fields(self):
        key = "bodies/2026-12-01/abc.txt"
        report = classify(
            [obj(key, size=123),
             obj("bodies-rejected/2026-12-01/x.txt", size=7)],
            mode="write", exclusions_reviewed=True,
            candidate_ceiling=10)
        audit = build_pre_delete_audit(
            report, dispatch_id="d1", kill_switch_state="clear")
        self.assertEqual(audit["snapshot_bytes"], 130)
        self.assertEqual(
            audit["per_prefix_snapshot"]["bodies/"],
            {"count": 1, "bytes": 123})
        self.assertEqual(audit["credential_gate"],
                         "deletion_writes_enabled")
        self.assertTrue(audit["exclusions_reviewed"])
        self.assertEqual(audit["candidate_ceiling"], 10)
        self.assertTrue(audit["write_ready"])
        self.assertEqual(audit["blockers"], [])

    def test_duplicate_snapshot_keys_rejected(self):
        with self.assertRaises(ValueError):
            classify([obj("bodies/2026-12-01/a.txt"),
                      obj("bodies/2026-12-01/a.txt")])


if __name__ == "__main__":
    unittest.main()
