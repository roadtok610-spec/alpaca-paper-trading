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
from pipeline.ingest.deletion import (  # noqa: E402
    DeletionError,
    DeletionVerificationError,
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
            report["deletion"]["results"][0]["state"], "would_move")
        self.assertTrue(os.path.exists(body_path(self.root, "a1")))
        # a2 has a reject record but was not requested: reported,
        # never acted on (its record is not even read).
        self.assertEqual(report["unrequested_reject_ids"], ["a2"])
        # 1 decision-record read (Class B) + 3 listing pages
        # (Class A: enumeration + bodies/ and bodies-rejected/
        # snapshots); dry-run puts/deletes nothing.
        self.assertEqual(report["cap_usage"]["class_b_attempts"], 1)
        self.assertEqual(report["cap_usage"]["class_a_attempts"], 3)
        self.assertEqual(report["cap_usage"]["put_attempts"], 0)

    def test_write_mode_deletes_only_rejected_and_verifies(self):
        report = self.dispatch(reject_ids=["a1", "a2"], dry_run=False)
        self.assertEqual(report["deletes_attempted"], 2)
        self.assertEqual(report["deletion"]["moved"], 2)
        self.assertEqual(report["writes_attempted"], 2)
        self.assertEqual(report["bodies_invariant_violation"], 0)
        for aid in ("a1", "a2"):
            self.assertTrue(os.path.exists(os.path.join(
                self.root, "bodies-rejected", DATE,
                aid + ".txt")))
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

    def test_unrequested_reject_reported_never_acted_on(self):
        # a2's reject record exists but a2 was not dispatched:
        # the report names it, its body and record stay put.
        report = self.dispatch(reject_ids=["a1"], dry_run=False)
        self.assertEqual(report["unrequested_reject_ids"], ["a2"])
        self.assertEqual(report["deletes_attempted"], 1)
        self.assertFalse(os.path.exists(body_path(self.root, "a1")))
        self.assertTrue(os.path.exists(body_path(self.root, "a2")))
        self.assertTrue(os.path.exists(os.path.join(
            self.root, "curated", DATE, RUN, "a2.reject.txt")))

    def test_unrequested_enumeration_paginates(self):
        seed(self.root, ids=("a3",))
        # One key per listing page: enumeration must follow
        # continuation tokens to prove the extra list complete.
        with mock.patch(
                "pipeline.ingest.triage_actions."
                "LOCAL_LIST_PAGE_KEYS", 1):
            report = self.dispatch(reject_ids=["a1"])
        self.assertEqual(report["unrequested_reject_ids"],
                         ["a2", "a3"])

    def test_incomplete_enumeration_fails_loud_pre_delete(self):
        # A listing that cannot prove completeness (malformed
        # second page) refuses before any delete: a partial
        # unrequested list is never presented as complete.
        inner = self.store

        class BrokenListingStore:
            is_real_r2_store = True

            def list_page(self, prefix, token=None):
                if prefix.startswith("curated/"):
                    if token is None:
                        return {"objects": [{
                            "key": "curated/%s/%s/a1.reject.txt"
                                   % (DATE, RUN)}],
                            "continuation_token": "page-2"}
                    return {"objects": "not-a-list",
                            "continuation_token": None}
                return inner.list_page(prefix, token)

            def get_object(self, key):
                return inner.get_object(key)

            def delete_object(self, key):
                raise AssertionError("must not be called")

        with self.assertRaises(DeletionActionsError) as ctx:
            run_deletion_dispatch(
                BrokenListingStore(),
                operation="delete-on-reject", run_id=RUN,
                date_str=DATE, reject_ids=["a1"], dry_run=False)
        self.assertEqual(ctx.exception.reason,
                         "reject_record_listing_malformed")
        self.assertEqual(ctx.exception.deletes_attempted, 0)
        self.assertTrue(os.path.exists(body_path(self.root, "a1")))

    def test_invalid_and_duplicate_ids_refused_pre_store(self):
        # Direct-caller validation: duplicates / traversal-shaped
        # / non-string IDs fail before the store is touched at
        # all (no Class A/B spent, no key built from a bad ID).
        calls = []

        class CountingStore:
            def list_page(self, prefix, token=None):
                calls.append(("list", prefix))
                return {"objects": [], "continuation_token": None}

            def get_object(self, key):
                calls.append(("get", key))
                return reject_record("a1").encode("utf-8")

            def delete_object(self, key):
                calls.append(("delete", key))

        for bad in (["a1", "a1"], ["../a1"], ["a/b"], ["a b"],
                    [""], [None], "a1"):
            with self.assertRaises(DeletionActionsError):
                run_deletion_dispatch(
                    CountingStore(),
                    operation="delete-on-reject", run_id=RUN,
                    date_str=DATE, reject_ids=bad)
        self.assertEqual(calls, [])

    def test_body_filepath_wrong_bucket_refused(self):
        # Exact template form only: another bucket/prefix before
        # bodies/ is not provenance, even naming the right body.
        rec = os.path.join(self.root, "curated", DATE, RUN,
                           "a1.reject.txt")
        for filepath in (
                "r2://other-bucket/bodies/%s/a1.txt" % DATE,
                "bodies/%s/a1.txt" % DATE,
                "r2://paper-alpaca-data/x/bodies/%s/a1.txt" % DATE):
            with open(rec, "w", encoding="utf-8") as fh:
                fh.write(reject_record("a1").replace(
                    "r2://paper-alpaca-data/bodies/%s/a1.txt"
                    % DATE, filepath))
            with self.assertRaises(DeletionActionsError) as ctx:
                self.dispatch(dry_run=False)
            self.assertEqual(
                ctx.exception.reason,
                "decision_record_body_filepath_invalid")
            self.assertTrue(
                os.path.exists(body_path(self.root, "a1")))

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

    def test_mid_purge_store_failure_reports_deletes_attempted(
            self):
        # A symlink body escaping the root fails mid-purge, after
        # real deletes: the wrapped error carries the actual
        # deletes_attempted (including the refused attempt), so
        # the count is never left unreported.
        with tempfile.TemporaryDirectory() as outside:
            secret = os.path.join(outside, "secret.txt")
            with open(secret, "w", encoding="utf-8") as fh:
                fh.write("outside")
            os.symlink(secret, os.path.join(
                self.root, "bodies", DATE, "zlink.txt"))
            with self.assertRaises(DeletionActionsError) as ctx:
                run_deletion_dispatch(
                    self.store, operation="weekend-purge",
                    dry_run=False)
            self.assertEqual(ctx.exception.reason,
                             "invalid_store_key")
            # a1, a2, b1 deleted, then the zlink attempt refused.
            self.assertEqual(ctx.exception.deletes_attempted, 4)
            self.assertTrue(os.path.exists(secret))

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
            env={"CURATION_WRITES_ENABLED": "",
                 "PIPELINE_WRITES_ENABLED": "true"})
        self.assertEqual(code, 1)
        self.assertEqual(report["reason"], "writes_not_enabled")
        self.assertTrue(os.path.exists(body_path(self.root, "a1")))

    def test_symlink_escape_emits_report_not_traceback(self):
        # The requested reject record is a symlink escaping the
        # store root: the CLI must emit a counted failure report
        # (reason + deletes_attempted), never a bare traceback.
        with tempfile.TemporaryDirectory() as outside:
            secret = os.path.join(outside, "secret.txt")
            with open(secret, "w", encoding="utf-8") as fh:
                fh.write(reject_record("a1"))
            rec = os.path.join(self.root, "curated", DATE, RUN,
                               "a1.reject.txt")
            os.remove(rec)
            os.symlink(secret, rec)
            code, report = self.run_cli([
                "--operation", "delete-on-reject", "--run-id", RUN,
                "--date", DATE, "--reject-ids", "a1",
                "--store-dir", self.root])
            self.assertEqual(code, 1)
            self.assertEqual(report["outcome"], "failed")
            self.assertEqual(report["reason"], "invalid_store_key")
            self.assertEqual(report["deletes_attempted"], 0)
            self.assertTrue(os.path.exists(secret))
            self.assertTrue(
                os.path.exists(body_path(self.root, "a1")))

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


class CurationCliGateTestCase(unittest.TestCase):
    """CURATION_WRITES_ENABLED gates curation independently;
    failure reports carry unrequested_reject_ids (QA, PR #301):
    the enumerated list post-enumeration, null before it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        seed(self.root)
        self.report = os.path.join(self.root, "report.json")

    def run_cli(self, argv, env):
        with mock.patch.dict(os.environ, env, clear=True):
            with mock.patch("sys.stdout"):
                code = main(argv + ["--report", self.report])
        with open(self.report, encoding="utf-8") as fh:
            return code, json.load(fh)

    def test_dry_run_with_curation_variable_still_no_store(self):
        code, report = self.run_cli([
            "--operation", "delete-on-reject", "--run-id", RUN,
            "--date", DATE, "--reject-ids", "a1"],
            {"CURATION_WRITES_ENABLED": "true"})
        self.assertEqual(code, 1)
        self.assertEqual(report["reason"],
                         "r2_store_unavailable_phase3")
        self.assertIsNone(report["unrequested_reject_ids"])
        self.assertEqual(report["deletes_attempted"], 0)

    def test_write_enabled_missing_r2_config_fails_closed(self):
        code, report = self.run_cli([
            "--operation", "weekend-purge", "--mode", "write"],
            {"CURATION_WRITES_ENABLED": "true"})
        self.assertEqual(code, 1)
        self.assertEqual(report["reason"], "WritePathUnavailable")
        self.assertIsNone(report["unrequested_reject_ids"])
        self.assertTrue(os.path.exists(body_path(self.root, "a1")))

    def test_write_enabled_constructs_store_and_guard(self):
        class RealLocalStore(LocalDirectoryStore):
            is_real_r2_store = True

        class ClearGuard:
            def kill_switch_tripped(self):
                return False

        calls = []

        def fake_store(mode, enabled, caps=None):
            calls.append(("store", mode, enabled))
            return RealLocalStore(self.root)

        def fake_guard(mode, enabled, caps=None):
            calls.append(("guard", mode, enabled))
            return ClearGuard()

        with mock.patch.object(deletion_actions, "make_r2_store",
                               fake_store), \
                mock.patch.object(
                    deletion_actions, "make_kill_switch_guard",
                    fake_guard):
            code, report = self.run_cli([
                "--operation", "delete-on-reject",
                "--run-id", RUN, "--date", DATE,
                "--reject-ids", "a1", "--mode", "write"],
                {"CURATION_WRITES_ENABLED": "yes"})
        self.assertEqual(code, 0)
        self.assertEqual(report["deletes_attempted"], 1)
        self.assertEqual(report["unrequested_reject_ids"], ["a2"])
        self.assertFalse(os.path.exists(body_path(self.root, "a1")))
        self.assertTrue(os.path.exists(body_path(self.root, "a2")))
        self.assertEqual(calls, [("store", "write", True),
                                 ("guard", "write", True)])

    def test_post_enumeration_failure_carries_unrequested(self):
        # a3 has no reject record: refusal after enumeration,
        # so the failure report names unrequested a2 (PR #301).
        code, report = self.run_cli([
            "--operation", "delete-on-reject", "--run-id", RUN,
            "--date", DATE, "--reject-ids", "a1,a3",
            "--store-dir", self.root], {})
        self.assertEqual(code, 1)
        self.assertEqual(report["reason"],
                         "decision_record_absent")
        self.assertEqual(report["unrequested_reject_ids"], ["a2"])
        self.assertEqual(report["deletes_attempted"], 0)
        self.assertTrue(os.path.exists(body_path(self.root, "a1")))

    def test_verification_failure_carries_unrequested(self):
        class StubbornStore:
            is_real_r2_store = True

            def list_page(self, prefix, token=None):
                if prefix.startswith("curated/"):
                    keys = ["curated/%s/%s/%s.reject.txt"
                            % (DATE, RUN, i) for i in ("a1", "a2")]
                elif prefix.startswith("bodies-rejected/"):
                    keys = (["bodies-rejected/%s/a1.txt" % DATE]
                            if getattr(self, "copied", False)
                            else [])
                else:
                    keys = ["bodies/%s/a1.txt" % DATE]
                return {"objects": [{"key": k} for k in keys],
                        "continuation_token": None}

            def get_object(self, key):
                if key.startswith("curated/"):
                    return reject_record("a1").encode("utf-8")
                return b"body-a1"

            def put_object(self, key, body):
                self.copied = True
                return {"key": key, "size": len(body)}

            def delete_object(self, key):
                return {"key": key, "deleted": True}  # lies

        with self.assertRaises(DeletionVerificationError) as ctx:
            run_deletion_dispatch(
                StubbornStore(), operation="delete-on-reject",
                run_id=RUN, date_str=DATE, reject_ids=["a1"],
                dry_run=False)
        self.assertEqual(ctx.exception.unrequested_reject_ids,
                         ["a2"])
        self.assertEqual(
            ctx.exception.report["unrequested_reject_ids"], ["a2"])

    def test_pre_enumeration_failure_unrequested_is_none(self):
        store = LocalDirectoryStore(self.root)
        with self.assertRaises(DeletionActionsError) as ctx:
            run_deletion_dispatch(
                store, operation="delete-on-reject", run_id=RUN,
                date_str=DATE, reject_ids=["a1", "a1"])
        self.assertIsNone(ctx.exception.unrequested_reject_ids)


    def test_core_failure_after_enumeration_carries_unrequested(self):
        class MalformedSnapshotStore:
            is_real_r2_store = True

            def list_page(self, prefix, token=None):
                if prefix.startswith("curated/"):
                    keys = ["curated/%s/%s/%s.reject.txt"
                            % (DATE, RUN, i) for i in ("a1", "a2")]
                    return {"objects": [{"key": k} for k in keys],
                            "continuation_token": None}
                return {"objects": "not-a-list",
                        "continuation_token": None}

            def get_object(self, key):
                return reject_record("a1").encode("utf-8")

            def delete_object(self, key):
                raise AssertionError("must not be called")

        with self.assertRaises(DeletionError) as ctx:
            run_deletion_dispatch(
                MalformedSnapshotStore(),
                operation="delete-on-reject", run_id=RUN,
                date_str=DATE, reject_ids=["a1"], dry_run=False)
        self.assertEqual(ctx.exception.unrequested_reject_ids,
                         ["a2"])
        self.assertEqual(ctx.exception.deletes_attempted, 0)


if __name__ == "__main__":
    unittest.main()
