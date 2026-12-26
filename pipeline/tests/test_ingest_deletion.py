"""Offline tests for the deletion lifecycle (ingest/deletion.py).

No network, no credentials: a fake paginated client with
last-modified timestamps, plus the real MockR2 through its adapter.
"""
import unittest
from datetime import datetime, timedelta, timezone

from pipeline.ingest import deletion
from pipeline.ingest.caps import CapCounter, CapExceeded
from pipeline.mock_r2 import MockR2

NOW = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)


class FakeClient:
    """Paginated in-memory client; page size configurable."""

    def __init__(self, objects=None, page_size=1000):
        # key -> last_modified (aware datetime or None)
        self.objects = dict(objects or {})
        self.page_size = page_size
        self.list_calls = 0
        self.delete_calls = []
        self.refuse_deletes = set()   # keys whose delete no-ops
        self.vanish_on_delete = set()  # gone before delete lands
        self.raise_on_delete = set()   # delete raises (not absent)
        self.appear_on_delete = {}    # key -> last_modified, added
        #                               after the first delete

    def list_page(self, prefix, continuation_token=None):
        self.list_calls += 1
        keys = sorted(k for k in self.objects
                      if k.startswith(prefix))
        start = int(continuation_token or 0)
        page = keys[start:start + self.page_size]
        next_start = start + self.page_size
        token = str(next_start) if next_start < len(keys) else None
        return {
            "objects": [
                {"key": k, "size": 10,
                 "last_modified": self.objects[k]} for k in page],
            "continuation_token": token,
        }

    def delete_object(self, key):
        self.delete_calls.append(key)
        if key in self.raise_on_delete:
            raise RuntimeError("delete failed: %s" % key)
        if key in self.vanish_on_delete:
            # Concurrent purge/retry removed it first; the pinned
            # contract is idempotent-success for an absent key.
            self.objects.pop(key, None)
            return {"key": key}
        if self.appear_on_delete:
            self.objects.update(self.appear_on_delete)
            self.appear_on_delete = {}
        if key not in self.refuse_deletes:
            self.objects.pop(key, None)
        return {"key": key}


def seed(*specs):
    """specs: (date, article_id, age_hours or None)."""
    objects = {}
    for day, article_id, age_hours in specs:
        stamp = None if age_hours is None else \
            NOW - timedelta(hours=age_hours)
        objects[deletion.body_key(day, article_id)] = stamp
    return objects


class BodyKeyTest(unittest.TestCase):
    def test_key_layout(self):
        self.assertEqual(
            deletion.body_key("2026-12-23", "abc123"),
            "bodies/2026-12-23/abc123.txt")

    def test_bad_id_and_date_refused(self):
        for day, article_id in [
                ("2026-12-23", "../escape"),
                ("2026-12-23", "a/b"),
                ("2026-12-23", ""),
                ("23-12-2026", "abc"),
                ("2026-02-30", "abc")]:
            with self.assertRaises(deletion.DeletionError):
                deletion.body_key(day, article_id)

    def test_parse_round_trip_and_malformed(self):
        self.assertEqual(
            deletion.parse_body_key("bodies/2026-12-23/abc.txt"),
            ("2026-12-23", "abc"))
        for key in ["bodies/2026-12-23/abc.json",
                    "bodies/not-a-date/abc.txt",
                    "raw/2026-12-23/abc.txt",
                    "bodies/2026-12-23/.txt",
                    None]:
            self.assertIsNone(deletion.parse_body_key(key))


class DeleteOnRejectTest(unittest.TestCase):
    def setUp(self):
        self.client = FakeClient(seed(
            ("2026-12-23", "keep1", 5),
            ("2026-12-23", "rej1", 5),
            ("2026-12-24", "rej2", 5)))

    def decisions(self):
        return [
            {"article_id": "rej1", "date": "2026-12-23",
             "decision": "REJECT-BODY"},
            {"article_id": "rej2", "date": "2026-12-24",
             "decision": "reject"},
        ]

    def test_dry_run_is_default_and_deletes_nothing(self):
        report = deletion.delete_on_reject(
            self.client, self.decisions())
        self.assertTrue(report["dry_run"])
        self.assertEqual(report["deletes_attempted"], 0)
        # Stable report schema: verified_absent present (0) in
        # dry-run, same key a real run carries (Data nit, #298).
        self.assertEqual(report["verified_absent"], 0)
        self.assertEqual(self.client.delete_calls, [])
        self.assertEqual(
            [r["state"] for r in report["results"]],
            ["would_delete", "would_delete"])
        # One snapshot listing per distinct date, Class A counted.
        self.assertEqual(report["class_a_list_attempts"], 2)

    def test_real_run_deletes_and_verifies_by_listing(self):
        report = deletion.delete_on_reject(
            self.client, self.decisions(), dry_run=False)
        self.assertEqual(report["deletes_attempted"], 2)
        self.assertEqual(report["verified_absent"], 2)
        self.assertTrue(all(
            r["verified_absent"] for r in report["results"]))
        self.assertEqual(
            sorted(self.client.objects),
            ["bodies/2026-12-23/keep1.txt"])
        # Snapshot + verification listings, 2 dates each.
        self.assertEqual(report["class_a_list_attempts"], 4)
        self.assertEqual(
            report["class_a_list_pages_by_phase"],
            {"snapshot": 2, "post_delete": 2})

    def test_already_absent_reject_is_verified_absent_rerun(self):
        # Primary ruling Dec 23: a reject decision record whose
        # body is already absent is verified_absent, counted
        # separately, never deleted-this-run; batch succeeds.
        decisions = self.decisions() + [
            {"article_id": "ghost", "date": "2026-12-23",
             "decision": "REJECT-BODY"}]
        report = deletion.delete_on_reject(
            self.client, decisions, dry_run=False)
        states = {r["article_id"]: r["state"]
                  for r in report["results"]}
        self.assertEqual(states["ghost"], "verified_absent")
        self.assertEqual(report["already_absent"], 1)
        self.assertEqual(report["deletes_attempted"], 2)
        self.assertEqual(report["verified_absent"], 2)
        self.assertNotIn(
            "bodies/2026-12-23/ghost.txt", self.client.delete_calls)

    def test_full_rerun_deletes_nothing_and_spends_no_verify(self):
        deletion.delete_on_reject(
            self.client, self.decisions(), dry_run=False)
        report = deletion.delete_on_reject(
            self.client, self.decisions(), dry_run=False)
        self.assertEqual(report["already_absent"], 2)
        self.assertEqual(report["deletes_attempted"], 0)
        self.assertEqual(report["verified_absent"], 0)
        # Snapshot listings only; no post-delete listing spent.
        self.assertEqual(
            report["class_a_list_pages_by_phase"],
            {"snapshot": 2, "post_delete": 0})

    def test_non_reject_absent_id_still_fails_loudly(self):
        # No reject record = no provenance: still zero deletes.
        decisions = [{"article_id": "ghost", "date": "2026-12-23",
                      "decision": "ACCEPT"}]
        with self.assertRaises(deletion.DeletionError):
            deletion.delete_on_reject(
                self.client, decisions, dry_run=False)
        self.assertEqual(self.client.delete_calls, [])

    def test_key_vanishing_before_delete_is_idempotent_success(self):
        self.client.vanish_on_delete = {
            "bodies/2026-12-23/rej1.txt"}
        report = deletion.delete_on_reject(
            self.client, self.decisions(), dry_run=False)
        self.assertEqual(report["verified_absent"], 2)
        self.assertEqual(report["already_absent"], 0)

    def test_delete_raise_is_failure_not_verified_absent(self):
        self.client.raise_on_delete = {
            "bodies/2026-12-23/rej1.txt"}
        with self.assertRaises(RuntimeError):
            deletion.delete_on_reject(
                self.client, self.decisions(), dry_run=False)

    def test_accept_decision_refuses_whole_batch(self):
        decisions = [{"article_id": "keep1", "date": "2026-12-23",
                      "decision": "ACCEPT"}]
        with self.assertRaises(deletion.DeletionError):
            deletion.delete_on_reject(
                self.client, decisions, dry_run=False)
        self.assertEqual(self.client.delete_calls, [])

    def test_duplicate_and_bare_string_refused(self):
        with self.assertRaises(deletion.DeletionError):
            deletion.delete_on_reject(
                self.client, self.decisions() * 2)
        with self.assertRaises(deletion.DeletionError):
            deletion.delete_on_reject(self.client, "rej1")

    def test_still_present_raises_with_report(self):
        self.client.refuse_deletes = {"bodies/2026-12-23/rej1.txt"}
        with self.assertRaises(
                deletion.DeletionVerificationError) as ctx:
            deletion.delete_on_reject(
                self.client, self.decisions(), dry_run=False)
        report = ctx.exception.report
        states = {r["article_id"]: r["state"]
                  for r in report["results"]}
        self.assertEqual(states["rej1"], "still_present")
        self.assertEqual(states["rej2"], "deleted")
        self.assertEqual(report["verified_absent"], 1)

    def test_empty_batch_is_legitimate(self):
        report = deletion.delete_on_reject(
            self.client, [], dry_run=False)
        self.assertEqual(report["requested"], 0)
        self.assertEqual(report["class_a_list_attempts"], 0)

    def test_cap_counter_reserves_listings_not_deletes(self):
        counter = CapCounter()
        deletion.delete_on_reject(
            self.client, self.decisions(), dry_run=False,
            cap_counter=counter)
        self.assertEqual(counter.class_a_attempts, 4)
        self.assertEqual(counter.put_attempts, 0)

    def test_cap_refusal_issues_no_listing(self):
        counter = CapCounter()
        counter.reserve(class_a=100)
        with self.assertRaises(CapExceeded):
            deletion.delete_on_reject(
                self.client, self.decisions(), dry_run=False,
                cap_counter=counter)
        self.assertEqual(self.client.list_calls, 0)
        self.assertEqual(self.client.delete_calls, [])


class WeekendPurgeTest(unittest.TestCase):
    def setUp(self):
        objects = seed(
            ("2026-12-21", "a1", 100),
            ("2026-12-23", "a2", 50),
            ("2026-12-23", "a3", 50))
        objects["curated/2026-12-23/run1/a2.txt"] = NOW
        self.client = FakeClient(objects)

    def test_dry_run_snapshots_only(self):
        report = deletion.weekend_purge(self.client)
        self.assertTrue(report["dry_run"])
        self.assertEqual(report["snapshot_count"], 3)
        self.assertEqual(report["deletes_attempted"], 0)
        self.assertEqual(len(self.client.objects), 4)
        # Both prefixes snapshotted (bodies/ + bodies-rejected/).
        self.assertEqual(report["class_a_list_attempts"], 2)

    def test_purge_deletes_all_bodies_and_verifies_count(self):
        report = deletion.weekend_purge(self.client, dry_run=False)
        self.assertEqual(report["verified_deleted_count"], 3)
        self.assertEqual(report["still_present"], [])
        # Curated briefs are not bodies; untouched.
        self.assertEqual(
            sorted(self.client.objects),
            ["curated/2026-12-23/run1/a2.txt"])
        # Snapshot + post-delete listing, both prefixes.
        self.assertEqual(report["class_a_list_attempts"], 4)

    def test_pagination_counts_every_page_as_class_a(self):
        self.client.page_size = 2
        report = deletion.weekend_purge(self.client, dry_run=False)
        self.assertEqual(report["snapshot_count"], 3)
        # Snapshot: bodies/ 2 pages + bodies-rejected/ 1;
        # post-delete: 1 empty page per prefix.
        self.assertEqual(report["class_a_list_attempts"], 5)
        self.assertEqual(
            report["class_a_list_pages_by_phase"],
            {"snapshot": 3, "post_delete": 2})
        self.assertEqual(report["verified_deleted_count"], 3)

    def test_appeared_after_snapshot_reported_not_deleted(self):
        self.client.appear_on_delete = {
            "bodies/2026-12-27/late1.txt": NOW}
        report = deletion.weekend_purge(self.client, dry_run=False)
        self.assertEqual(
            report["appeared_after_snapshot"],
            ["bodies/2026-12-27/late1.txt"])
        self.assertEqual(report["verified_deleted_count"], 3)
        self.assertIn("bodies/2026-12-27/late1.txt",
                      self.client.objects)

    def test_still_present_raises_with_report(self):
        self.client.refuse_deletes = {"bodies/2026-12-23/a2.txt"}
        with self.assertRaises(
                deletion.DeletionVerificationError) as ctx:
            deletion.weekend_purge(self.client, dry_run=False)
        report = ctx.exception.report
        self.assertEqual(
            report["still_present"], ["bodies/2026-12-23/a2.txt"])
        self.assertEqual(report["verified_deleted_count"], 2)

    def test_empty_store_purges_clean(self):
        report = deletion.weekend_purge(FakeClient(), dry_run=False)
        self.assertEqual(report["snapshot_count"], 0)
        self.assertEqual(report["verified_deleted_count"], 0)
        self.assertEqual(report["class_a_list_attempts"], 4)


class TtlSweepTest(unittest.TestCase):
    def setUp(self):
        objects = seed(
            ("2026-12-20", "stale1", 72),      # > 48h, undecided
            ("2026-12-25", "fresh1", 24),      # within TTL
            ("2026-12-25", "edge1", 48),       # exactly TTL: kept
            ("2026-12-20", "decided1", 72),    # old but decided
            ("2026-12-20", "nostamp1", None))  # age unknowable
        objects["bodies/junk.txt"] = NOW - timedelta(hours=999)
        self.client = FakeClient(objects)

    def sweep(self, **kwargs):
        kwargs.setdefault("max_age", timedelta(hours=48))
        kwargs.setdefault("now", NOW)
        kwargs.setdefault("decided_ids", ["decided1"])
        return deletion.ttl_sweep(self.client, **kwargs)

    def test_dry_run_classifies_without_deleting(self):
        report = self.sweep()
        self.assertTrue(report["dry_run"])
        self.assertEqual(report["deletes_attempted"], 0)
        expired = report["expired_undecided"]
        self.assertEqual(
            [e["article_id"] for e in expired], ["stale1"])
        # Its own state, never a rejection.
        self.assertEqual(
            expired[0]["state"], "body_expired_undecided")
        reasons = {k["key"]: k["reason"] for k in report["kept"]}
        self.assertEqual(
            reasons["bodies/2026-12-25/fresh1.txt"], "within_ttl")
        self.assertEqual(
            reasons["bodies/2026-12-25/edge1.txt"], "within_ttl")
        self.assertEqual(
            reasons["bodies/2026-12-20/decided1.txt"],
            "has_decision_record")
        self.assertEqual(
            reasons["bodies/2026-12-20/nostamp1.txt"],
            "missing_last_modified")
        self.assertEqual(reasons["bodies/junk.txt"], "malformed_key")
        self.assertEqual(len(self.client.objects), 6)

    def test_real_sweep_deletes_only_expired_undecided(self):
        report = self.sweep(dry_run=False)
        self.assertEqual(report["deletes_attempted"], 1)
        self.assertTrue(
            report["expired_undecided"][0]["verified_absent"])
        self.assertNotIn(
            "bodies/2026-12-20/stale1.txt", self.client.objects)
        self.assertEqual(len(self.client.objects), 5)
        # Snapshot + verification listing.
        self.assertEqual(report["class_a_list_attempts"], 2)
        self.assertEqual(
            report["class_a_list_pages_by_phase"],
            {"snapshot": 1, "post_delete": 1})

    def test_max_age_is_required_positive_and_now_aware(self):
        with self.assertRaises(TypeError):
            deletion.ttl_sweep(self.client, now=NOW)
        for bad in [timedelta(0), timedelta(hours=-1), 48, None]:
            with self.assertRaises(deletion.DeletionError):
                self.sweep(max_age=bad)
        with self.assertRaises(deletion.DeletionError):
            self.sweep(now=datetime(2026, 12, 27, 12, 0))

    def test_still_present_raises_with_report(self):
        self.client.refuse_deletes = {
            "bodies/2026-12-20/stale1.txt"}
        with self.assertRaises(
                deletion.DeletionVerificationError) as ctx:
            self.sweep(dry_run=False)
        self.assertFalse(
            ctx.exception.report["expired_undecided"][0]
            ["verified_absent"])


class MockR2AdapterTest(unittest.TestCase):
    def setUp(self):
        self.mock = MockR2()
        self.mock.put_object("bodies/2026-12-23/rej1.txt", "body")
        self.mock.put_object("bodies/2026-12-23/keep1.txt", "body")
        self.client = deletion.MockR2Adapter(self.mock)

    def test_delete_on_reject_against_mock(self):
        report = deletion.delete_on_reject(
            self.client,
            [{"article_id": "rej1", "date": "2026-12-23",
              "decision": "REJECT-BODY"}],
            dry_run=False)
        self.assertEqual(report["verified_absent"], 1)
        remaining = [o["key"] for o in
                     self.mock.list_objects(prefix="bodies/")]
        self.assertEqual(remaining, ["bodies/2026-12-23/keep1.txt"])
        # Deletes are free in the mock's accounting too; the two
        # listings are the Class A attempts.
        self.assertEqual(report["class_a_list_attempts"], 2)

    def test_weekend_purge_against_mock(self):
        report = deletion.weekend_purge(self.client, dry_run=False)
        self.assertEqual(report["verified_deleted_count"], 2)
        self.assertEqual(
            self.mock.list_objects(prefix="bodies/"), [])

    def test_ttl_over_mock_flags_missing_last_modified(self):
        report = deletion.ttl_sweep(
            self.client, max_age=timedelta(hours=1), now=NOW,
            dry_run=False)
        self.assertEqual(report["deletes_attempted"], 0)
        self.assertEqual(
            {k["reason"] for k in report["kept"]},
            {"missing_last_modified"})

    def test_full_mock_page_refuses_unprovable_snapshot(self):
        mock = MockR2()
        for i in range(deletion.LIST_PAGE_KEYS):
            mock.put_object(
                "bodies/2026-12-23/a%04d.txt" % i, "x")
        with self.assertRaises(deletion.DeletionError):
            deletion.weekend_purge(deletion.MockR2Adapter(mock))


if __name__ == "__main__":
    unittest.main()
