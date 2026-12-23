"""Phase 8 dormant prep: retention/decay dry-run planner.

Raw expires after 14 days; normalized/curated/manifests are kept
long. The planner only ever produces a dry-run report: tombstone
records are proposed, nothing is deleted, and there is no delete
path in the module at all (plan: decay job ships dormant and
dry-run-only, tombstone before any delete, dry-run report before
the first real deletion).
"""
import unittest
from datetime import datetime, timezone

from pipeline.ingest import retention
from pipeline.ingest.retention import (
    RAW_RETENTION_DAYS,
    build_tombstone,
    plan_retention,
)

NOW = datetime(2026, 12, 23, 4, 0, tzinfo=timezone.utc)


def obj(key, size=100):
    return {"key": key, "size": size}


def by_key(plan):
    return {a["key"]: a for a in plan["actions"]}


class RawExpiryTestCase(unittest.TestCase):
    def test_raw_older_than_14_days_is_expire_candidate(self):
        plan = plan_retention(
            [obj("raw/2026-12-01/run-a/batch-0001.json", 500)],
            now=NOW)
        action = plan["actions"][0]
        self.assertEqual(action["action"], "expire_candidate")
        self.assertEqual(action["reason"], "raw_retention_expired")
        self.assertEqual(action["age_days"], 22)
        # Primary ruling on #286: tombstones live under manifests/
        # (inside the read-Worker allowlist, kept_long), not at a
        # top-level tombstones/ prefix.
        self.assertEqual(
            action["tombstone_key"],
            "manifests/tombstones/raw/2026-12-01/run-a/"
            "batch-0001.json.json")
        self.assertEqual(plan["summary"]["expire_candidates"], 1)
        self.assertEqual(plan["summary"]["reclaimable_bytes"], 500)

    def test_boundary_exactly_14_days_is_kept(self):
        # Dec 9 partition on Dec 23 = 14 days old: still inside the
        # 14-day window. Dec 8 = 15 days: expired.
        plan = plan_retention([
            obj("raw/2026-12-09/run-a/batch-0001.json"),
            obj("raw/2026-12-08/run-a/batch-0001.json"),
        ], now=NOW)
        actions = by_key(plan)
        self.assertEqual(
            actions["raw/2026-12-09/run-a/batch-0001.json"]["action"],
            "keep")
        self.assertEqual(
            actions["raw/2026-12-08/run-a/batch-0001.json"]["action"],
            "expire_candidate")
        self.assertEqual(RAW_RETENTION_DAYS, 14)

    def test_recent_raw_is_kept(self):
        plan = plan_retention(
            [obj("raw/2026-12-22/run-a/batch-0001.json")], now=NOW)
        self.assertEqual(plan["actions"][0]["action"], "keep")
        self.assertEqual(plan["actions"][0]["reason"],
                         "within_raw_retention")
        self.assertIsNone(plan["actions"][0]["tombstone_key"])


class KeepLongTestCase(unittest.TestCase):
    def test_normalized_manifests_curated_never_expire_here(self):
        plan = plan_retention([
            obj("normalized/2020-01-01/run-a/batch-0001.json"),
            obj("manifests/20200101T000000Z-run-a.json"),
            obj("curated/2020-01-01/brief.v1.json"),
        ], now=NOW)
        for action in plan["actions"]:
            self.assertEqual(action["action"], "keep", action)
            self.assertEqual(action["reason"], "kept_long", action)
        self.assertEqual(plan["summary"]["expire_candidates"], 0)

    def test_unknown_prefix_is_kept_and_flagged(self):
        plan = plan_retention([obj("mystery/2020-01-01/x.json")],
                              now=NOW)
        action = plan["actions"][0]
        self.assertEqual(action["action"], "keep")
        self.assertEqual(action["reason"], "unknown_prefix")

    def test_unparseable_raw_key_is_kept_never_expired(self):
        # Fail closed: a raw key whose UTC partition date cannot be
        # parsed is kept and flagged, never an expire candidate.
        plan = plan_retention([
            obj("raw/not-a-date/run-a/batch-0001.json"),
            obj("raw/2026-13-40/run-a/batch-0001.json"),
            obj("raw/batch-0001.json"),
        ], now=NOW)
        for action in plan["actions"]:
            self.assertEqual(action["action"], "keep", action)
            self.assertEqual(action["reason"],
                             "unparseable_partition", action)


class HoldTestCase(unittest.TestCase):
    def test_held_raw_object_is_kept(self):
        key = "raw/2026-12-01/run-a/batch-0001.json"
        plan = plan_retention([obj(key)], now=NOW, holds={key})
        action = plan["actions"][0]
        self.assertEqual(action["action"], "keep")
        self.assertEqual(action["reason"], "held")
        self.assertEqual(plan["summary"]["held"], 1)

    def test_hold_prefix_covers_a_run(self):
        plan = plan_retention([
            obj("raw/2026-12-01/run-a/batch-0001.json"),
            obj("raw/2026-12-01/run-a/batch-0002.json"),
            obj("raw/2026-12-01/run-b/batch-0001.json"),
        ], now=NOW, holds={"raw/2026-12-01/run-a/"})
        actions = by_key(plan)
        self.assertEqual(
            actions["raw/2026-12-01/run-a/batch-0001.json"]["reason"],
            "held")
        self.assertEqual(
            actions["raw/2026-12-01/run-b/batch-0001.json"]["action"],
            "expire_candidate")


class DryRunOnlyTestCase(unittest.TestCase):
    def test_plan_is_dry_run_and_deletes_nothing(self):
        plan = plan_retention(
            [obj("raw/2026-12-01/run-a/batch-0001.json")], now=NOW)
        self.assertTrue(plan["dry_run"])
        self.assertEqual(plan["deletes_attempted"], 0)
        self.assertEqual(plan["planned_at"], "2026-12-23T04:00:00Z")

    def test_module_has_no_delete_path(self):
        for name in dir(retention):
            self.assertNotIn("delete", name.lower(), name)
            self.assertNotIn("execute", name.lower(), name)

    def test_naive_now_is_rejected(self):
        with self.assertRaises(ValueError):
            plan_retention([], now=datetime(2026, 12, 23, 4, 0))

    def test_duplicate_keys_are_rejected(self):
        key = "raw/2026-12-01/run-a/batch-0001.json"
        with self.assertRaises(ValueError):
            plan_retention([obj(key), obj(key)], now=NOW)

    def test_missing_key_is_rejected(self):
        with self.assertRaises(ValueError):
            plan_retention([{"size": 1}], now=NOW)

    def test_summary_counts(self):
        plan = plan_retention([
            obj("raw/2026-12-01/run-a/batch-0001.json", 10),
            obj("raw/2026-12-22/run-a/batch-0001.json", 20),
            obj("normalized/2026-12-01/run-a/batch-0001.json", 30),
        ], now=NOW)
        self.assertEqual(plan["summary"], {
            "objects_seen": 3,
            "expire_candidates": 1,
            "kept": 2,
            "held": 0,
            "reclaimable_bytes": 10,
        })


class TombstoneTestCase(unittest.TestCase):
    def test_tombstone_records_what_would_expire(self):
        record = build_tombstone(
            {"key": "raw/2026-12-01/run-a/batch-0001.json",
             "size": 500, "sha256": "abc123"},
            planned_at=NOW)
        self.assertEqual(record["key"],
                         "raw/2026-12-01/run-a/batch-0001.json")
        self.assertEqual(record["size"], 500)
        self.assertEqual(record["sha256"], "abc123")
        self.assertEqual(record["reason"], "raw_retention_expired")
        self.assertEqual(record["raw_retention_days"], 14)
        self.assertTrue(record["dry_run"])
        self.assertEqual(record["planned_at"], "2026-12-23T04:00:00Z")
        self.assertEqual(
            record["tombstone_key"],
            "manifests/tombstones/raw/2026-12-01/run-a/"
            "batch-0001.json.json")

    def test_tombstone_itself_is_kept_long(self):
        # A tombstone under manifests/ must never be flagged by a
        # later plan (the old top-level layout self-flagged as
        # unknown_prefix).
        plan = plan_retention([obj(
            "manifests/tombstones/raw/2020-01-01/run-a/"
            "batch-0001.json.json")], now=NOW)
        self.assertEqual(plan["actions"][0]["action"], "keep")
        self.assertEqual(plan["actions"][0]["reason"], "kept_long")

    def test_build_tombstone_rejects_bad_object(self):
        # Data nit 3 on #286: unguarded obj["key"] raised KeyError;
        # bad input is a ValueError like the rest of the planner.
        for bad in ({}, {"key": ""}, {"key": None}, {"key": 7},
                    None, "raw/2026-12-01/x.json"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                build_tombstone(bad, planned_at=NOW)

    def test_build_tombstone_rejects_bad_size(self):
        for bad_size in (-1, "500", 1.5, True):
            with self.assertRaises(ValueError, msg=repr(bad_size)):
                build_tombstone(
                    {"key": "raw/2026-12-01/run-a/batch-0001.json",
                     "size": bad_size},
                    planned_at=NOW)


class HoldBoundaryTestCase(unittest.TestCase):
    """Data nit 2 on #286: hold prefix bleed + bare-string holds."""

    def test_hold_prefix_does_not_bleed_to_sibling(self):
        # A hold on run-a must not hold run-abc just because the
        # strings share a prefix; the boundary is a path segment.
        plan = plan_retention([
            obj("raw/2026-12-01/run-a/batch-0001.json"),
            obj("raw/2026-12-01/run-abc/batch-0001.json"),
        ], now=NOW, holds={"raw/2026-12-01/run-a"})
        actions = by_key(plan)
        self.assertEqual(
            actions["raw/2026-12-01/run-a/batch-0001.json"]["reason"],
            "held")
        self.assertEqual(
            actions["raw/2026-12-01/run-abc/batch-0001.json"]
            ["action"],
            "expire_candidate")

    def test_bare_string_holds_rejected(self):
        # holds="raw/..." would iterate characters, and a one-char
        # hold prefix-matches nearly everything. Fail loudly.
        with self.assertRaises(ValueError):
            plan_retention(
                [obj("raw/2026-12-01/run-a/batch-0001.json")],
                now=NOW,
                holds="raw/2026-12-01/run-a/batch-0001.json")

    def test_bad_hold_entries_rejected(self):
        for bad in ({"", }, {None}, {7}):
            with self.assertRaises(ValueError, msg=repr(bad)):
                plan_retention([], now=NOW, holds=bad)


class FutureAndSizeTestCase(unittest.TestCase):
    """Data nit 4 on #286: future partitions + unvalidated size."""

    def test_future_dated_partition_kept_and_flagged(self):
        plan = plan_retention(
            [obj("raw/2026-12-24/run-a/batch-0001.json")], now=NOW)
        action = plan["actions"][0]
        self.assertEqual(action["action"], "keep")
        self.assertEqual(action["reason"], "future_dated_partition")
        self.assertEqual(action["age_days"], -1)
        self.assertIsNone(action["tombstone_key"])

    def test_invalid_size_rejected(self):
        # reclaimable_bytes sums candidate sizes; a negative,
        # string, float, or bool size must not distort or crash it.
        for bad_size in (-1, "500", 1.5, True):
            with self.assertRaises(ValueError, msg=repr(bad_size)):
                plan_retention(
                    [obj("raw/2026-12-01/run-a/batch-0001.json",
                         bad_size)],
                    now=NOW)

    def test_missing_size_counts_zero_reclaimable(self):
        plan = plan_retention(
            [{"key": "raw/2026-12-01/run-a/batch-0001.json"}],
            now=NOW)
        self.assertEqual(plan["summary"]["expire_candidates"], 1)
        self.assertEqual(plan["summary"]["reclaimable_bytes"], 0)


if __name__ == "__main__":
    unittest.main()
