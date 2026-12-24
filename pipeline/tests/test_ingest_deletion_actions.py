"""Deletion dispatch wiring tests (design record section 6).

Offline: local-directory store fixtures only. Dry-run deletes
nothing; real deletes happen only against the local store in
these tests (the workflow has no R2 adapter and fails closed).
"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest import deletion_actions  # noqa: E402
from pipeline.ingest.deletion_actions import (  # noqa: E402
    DeletionActionsError,
    main,
    run_deletion_dispatch,
)
from pipeline.ingest.triage_actions import (  # noqa: E402
    LocalDirectoryStore,
    TriageActionsError,
)

DATE = "2026-12-24"
RUN = "run-1"


def reject_record(article_id, body_date=DATE, decision="REJECT-BODY"):
    return (
        "BODY-READ REJECT TEMPLATE v1 (2026-12-23)\n"
        "Article ID:            %s\n"
        "Body filepath (R2):    r2://paper-alpaca-data/bodies/%s/%s.txt\n"
        "Decision:              %s\n"
        % (article_id, body_date, article_id, decision))


def seed(root, ids=("a1", "a2"), body_date=DATE, records=True):
    for article_id in ids:
        body = os.path.join(root, "bodies", body_date,
                            article_id + ".txt")
        os.makedirs(os.path.dirname(body), exist_ok=True)
        with open(body, "w", encoding="utf-8") as fh:
            fh.write("body of %s" % article_id)
        if records:
            rec = os.path.join(root, "curated", DATE, RUN,
                               article_id + ".reject.txt")
            os.makedirs(os.path.dirname(rec), exist_ok=True)
            with open(rec, "w", encoding="utf-8") as fh:
                fh.write(reject_record(article_id, body_date))


def body_path(root, article_id, body_date=DATE):
    return os.path.join(root, "bodies", body_date, article_id + ".txt")


class DeleteOnRejectDispatchTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        seed(self.root)
        self.store = LocalDirectoryStore(self.root)

    def dispatch(self, **kw):
        kw.setdefault("operation", "delete-on-reject")
        kw.setdefault("run_id", RUN)
        kw.setdefault("date_str", DATE)
        kw.setdefault("reject_ids", ["a1"])
        return run_deletion_dispatch(self.store, **kw)

    def test_dry_run_reports_and_deletes_nothing(self):
        report = self.dispatch()
        self.assertEqual(report["outcome"], "success")
        self.assertTrue(report["dry_run"])
        self.assertEqual(report["deletes_attempted"], 0)
        self.assertEqual(report["writes_attempted"], 0)
        self.assertEqual(
            report["deletion"]["results"][0]["state"], "would_delete")
        self.assertTrue(os.path.exists(body_path(self.root, "a1")))
        # 1 decision-record read (Class B) + 1 snapshot listing
        # page (Class A); deletes are free, no Puts.
        self.assertEqual(report["cap_usage"]["class_b_attempts"], 1)
        self.assertEqual(report["cap_usage"]["class_a_attempts"], 1)
        self.assertEqual(report["cap_usage"]["put_attempts"], 0)

    def test_write_mode_deletes_only_rejected_and_verifies(self):
        report = self.dispatch(reject_ids=["a1", "a2"], dry_run=False)
        self.assertEqual(report["deletes_attempted"], 2)
        self.assertEqual(report["deletion"]["verified_absent"], 2)
        self.assertFalse(os.path.exists(body_path(self.root, "a1")))
        self.assertFalse(os.path.exists(body_path(self.root, "a2")))
        # Reject records themselves are kept (the audit evidence).
        self.assertTrue(os.path.exists(os.path.join(
            self.root, "curated", DATE, RUN, "a1.reject.txt")))

    def test_missing_decision_record_fails_before_any_delete(self):
        # a3 has a body but no reject record: a typo or an accept
        # must never delete. Whole batch refused, a1 untouched.
        seed(self.root, ids=("a3",), records=False)
        with self.assertRaises(DeletionActionsError) as ctx:
            self.dispatch(reject_ids=["a1", "a3"], dry_run=False)
        self.assertEqual(ctx.exception.reason,
                         "decision_record_absent")
        self.assertTrue(os.path.exists(body_path(self.root, "a1")))
        self.assertTrue(os.path.exists(body_path(self.root, "a3")))

    def test_non_reject_decision_record_refused(self):
        rec = os.path.join(self.root, "curated", DATE, RUN,
                           "a1.reject.txt")
        with open(rec, "w", encoding="utf-8") as fh:
            fh.write(reject_record("a1", decision="ACCEPT"))
        with self.assertRaises(DeletionActionsError):
            self.dispatch(dry_run=False)
        self.assertTrue(os.path.exists(body_path(self.root, "a1")))

    def test_body_date_comes_from_record_filepath(self):
        # Scrape crossed midnight: body filed under the fetch
        # date, reject record under the run date. The record's
        # Body filepath is authoritative for the body key.
        seed(self.root, ids=("a9",), body_date="2026-12-25")
        report = self.dispatch(reject_ids=["a9"], dry_run=False)
        self.assertEqual(report["deletion"]["results"][0]["key"],
                         "bodies/2026-12-25/a9.txt")
        self.assertFalse(os.path.exists(
            body_path(self.root, "a9", "2026-12-25")))

    def test_already_absent_body_is_idempotent_rerun(self):
        os.remove(body_path(self.root, "a1"))
        report = self.dispatch(dry_run=False)
        self.assertEqual(report["deletes_attempted"], 0)
        self.assertEqual(report["deletion"]["already_absent"], 1)
        self.assertEqual(
            report["deletion"]["results"][0]["state"],
            "verified_absent")

    def test_empty_reject_list_refused(self):
        with self.assertRaises(DeletionActionsError):
            self.dispatch(reject_ids=[])

    def test_real_delete_refused_for_unknown_store(self):
        class FakeStore:
            def list_page(self, prefix, token=None):
                return {"objects": [], "continuation_token": None}

            def delete_object(self, key):
                raise AssertionError("must not be called")

            def get_object(self, key):
                return reject_record("a1").encode("utf-8")

        with self.assertRaises(DeletionActionsError) as ctx:
            run_deletion_dispatch(
                FakeStore(), operation="delete-on-reject",
                run_id=RUN, date_str=DATE, reject_ids=["a1"],
                dry_run=False)
        self.assertEqual(ctx.exception.reason,
                         "real_delete_store_unavailable")


class WeekendPurgeDispatchTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        seed(self.root)
        seed(self.root, ids=("b1",), body_date="2026-12-23",
             records=False)
        self.store = LocalDirectoryStore(self.root)

    def test_dry_run_snapshots_and_deletes_nothing(self):
        report = run_deletion_dispatch(
            self.store, operation="weekend-purge")
        self.assertEqual(report["deletion"]["snapshot_count"], 3)
        self.assertEqual(report["deletes_attempted"], 0)
        self.assertTrue(os.path.exists(body_path(self.root, "a1")))

    def test_write_mode_purges_all_bodies_keeps_curated(self):
        report = run_deletion_dispatch(
            self.store, operation="weekend-purge", dry_run=False)
        self.assertEqual(report["deletion"]["verified_deleted_count"],
                         3)
        self.assertFalse(os.path.exists(body_path(self.root, "a1")))
        self.assertFalse(os.path.exists(
            body_path(self.root, "b1", "2026-12-23")))
        self.assertTrue(os.path.exists(os.path.join(
            self.root, "curated", DATE, RUN, "a1.reject.txt")))

    def test_stray_inputs_refused(self):
        for kw in ({"reject_ids": ["a1"]}, {"run_id": RUN},
                   {"date_str": DATE}):
            with self.assertRaises(DeletionActionsError):
                run_deletion_dispatch(
                    self.store, operation="weekend-purge", **kw)

    def test_unknown_operation_refused(self):
        with self.assertRaises(DeletionActionsError):
            run_deletion_dispatch(self.store, operation="ttl-sweep")


class DeletionCliTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        seed(self.root)
        self.report = os.path.join(self.root, "report.json")

    def run_cli(self, argv, env=None):
        with mock.patch.dict(os.environ, env or {}, clear=False):
            with mock.patch("sys.stdout"):
                code = main(argv + ["--report", self.report])
        with open(self.report, encoding="utf-8") as fh:
            return code, json.load(fh)

    def test_no_store_fails_closed_phase3(self):
        code, report = self.run_cli([
            "--operation", "delete-on-reject", "--run-id", RUN,
            "--date", DATE, "--reject-ids", "a1"])
        self.assertEqual(code, 1)
        self.assertEqual(report["reason"],
                         "r2_store_unavailable_phase3")
        self.assertEqual(report["deletes_attempted"], 0)

    def test_write_without_writes_enabled_fails_closed(self):
        code, report = self.run_cli([
            "--operation", "weekend-purge", "--mode", "write",
            "--store-dir", self.root],
            env={"PIPELINE_WRITES_ENABLED": ""})
        self.assertEqual(code, 1)
        self.assertEqual(report["reason"], "writes_not_enabled")
        self.assertTrue(os.path.exists(body_path(self.root, "a1")))

    def test_local_dry_run_via_cli(self):
        code, report = self.run_cli([
            "--operation", "delete-on-reject", "--run-id", RUN,
            "--date", DATE, "--reject-ids", "a1, a2",
            "--store-dir", self.root])
        self.assertEqual(code, 0)
        self.assertEqual(report["deletion"]["requested"], 2)
        self.assertTrue(os.path.exists(body_path(self.root, "a1")))


class LocalStoreRealpathTestCase(unittest.TestCase):
    """Data nit carried from #300: a symlink inside the store
    root pointing outside must not be read or deleted through."""

    def test_symlink_escape_refused(self):
        with tempfile.TemporaryDirectory() as root, \
                tempfile.TemporaryDirectory() as outside:
            secret = os.path.join(outside, "secret.txt")
            with open(secret, "w", encoding="utf-8") as fh:
                fh.write("outside")
            os.symlink(secret, os.path.join(root, "link.txt"))
            store = LocalDirectoryStore(root)
            with self.assertRaises(TriageActionsError):
                store.get_object("link.txt")
            with self.assertRaises(TriageActionsError):
                store.delete_object("link.txt")
            self.assertTrue(os.path.exists(secret))


if __name__ == "__main__":
    unittest.main()
