"""Layout ruling tests (Ben via Primary, Dec 25, 2026).

bodies/ = passed only, bodies-rejected/ = body rejects
(#pipeline ts 1798229850.534289); curated/<date>/<run-id>/
accepted/ vs rejected/ incl. rejects-headline.txt under
rejected/ (ts 1798229914.044189). Binding fixture list:
Primary ruling ts 1798232827.825079 adopting Data
ts 1798231578.008189 + QA ts 1798232242.540949, plus the
crash-window fixture Data ts 1798238757.135789 / QA
ts 1798239386.141739. Offline fixtures only; dormant.
"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest import deletion  # noqa: E402
from pipeline.ingest.caps import CapCounter  # noqa: E402
from pipeline.ingest.cross_tick_dedupe import (  # noqa: E402
    DedupeError, classify_curated_key)
from pipeline.ingest.dedupe_actions import (  # noqa: E402
    DedupeActionsError, run_dedupe_dispatch)
from pipeline.ingest.deletion_actions import (  # noqa: E402
    run_deletion_dispatch)
from pipeline.ingest.headline_triage import (  # noqa: E402
    curated_accepted_key, curated_rejected_key,
    curated_rejects_key)
from pipeline.ingest.retention import plan_retention  # noqa: E402
from pipeline.ingest.triage_actions import (  # noqa: E402
    LocalDirectoryStore)
from pipeline.ingest.writer import StoreObjectAbsent  # noqa: E402
from datetime import datetime, timedelta, timezone  # noqa: E402

DATE = "2026-12-25"
RUN = "run-1"
NOW = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)


def rid(n):
    return "%064x" % n


def chash(n):
    return "sha256:%064x" % (1000 + n)


def manifest(run_id, date, pairs):
    return {
        "run_id": run_id, "outcome": "success",
        "started_at": date + "T11:00:00Z",
        "sources": [{
            "source": "google-news-earnings-guidance",
            "record_ids": [p[0] for p in pairs],
            "content_hashes": [p[1] for p in pairs]}],
        "objects": [],
    }


def manifest_key(date, run_id):
    return "manifests/%sT110000Z-%s.json" % (
        date.replace("-", ""), run_id)


class FakeStore:
    is_real_r2_store = True

    def __init__(self, objects):
        self.objects = dict(objects)

    def list_page(self, prefix, token=None):
        keys = sorted(k for k in self.objects
                      if k.startswith(prefix))
        # R2-adapter listing shape: pending age provenance
        # (decision-index slice 4) needs last_modified.
        return {"objects": [
            {"key": k,
             "last_modified": NOW - timedelta(minutes=10)}
            for k in keys],
            "continuation_token": None}

    def get_object(self, key):
        if key not in self.objects:
            raise StoreObjectAbsent(key)
        body = self.objects[key]
        if isinstance(body, dict):
            return json.dumps(body).encode("utf-8")
        return body.encode("utf-8") if isinstance(body, str) \
            else body

    def put_object(self, key, body):
        self.objects[key] = body
        return {"key": key, "size": len(body)}

    def delete_object(self, key):
        self.objects.pop(key, None)
        return {"key": key, "deleted": True}


def dedupe_objects(curated):
    objects = {
        manifest_key(DATE, "run-now"): manifest(
            "run-now", DATE,
            [(rid(1), chash(1)), (rid(2), chash(2)),
             (rid(3), chash(3)), (rid(4), chash(4))]),
        manifest_key("2026-12-24", "run-flat"): manifest(
            "run-flat", "2026-12-24", [(rid(1), chash(1))]),
        manifest_key("2026-12-24", "run-split"): manifest(
            "run-split", "2026-12-24",
            [(rid(2), chash(2)), (rid(3), chash(3))]),
    }
    objects.update(curated)
    return objects


LOG_A = "%s | H | Wire | Thu | REJECT-HEADLINE\n" % rid(1)


class KeyShapeTest(unittest.TestCase):
    def test_new_write_keys(self):
        self.assertEqual(
            curated_rejects_key(DATE, RUN),
            "curated/2026-12-25/run-1/rejected/"
            "rejects-headline.txt")
        self.assertEqual(
            curated_accepted_key(DATE, RUN, "a1"),
            "curated/2026-12-25/run-1/accepted/a1.txt")
        self.assertEqual(
            curated_rejected_key(DATE, RUN, "a1"),
            "curated/2026-12-25/run-1/rejected/a1.reject.txt")
        self.assertEqual(
            deletion.rejected_body_key(DATE, "a1"),
            "bodies-rejected/2026-12-25/a1.txt")

    def test_classify_both_layouts_and_stray(self):
        self.assertEqual(classify_curated_key(
            "curated/2026-12-25/run-1/b2.txt")["layout"], "flat")
        entry = classify_curated_key(
            "curated/2026-12-25/run-1/rejected/"
            "rejects-headline.txt")
        self.assertEqual(entry["kind"], "headline_log")
        self.assertIsNone(entry["record_id"])
        for bad in (
                "curated/2026-12-25/run-1/accepted/a1.reject.txt",
                "curated/2026-12-25/run-1/rejected/a1.txt",
                "curated/2026-12-25/run-1/pending/a1.txt",
                "curated/2026-12-25/run-1/accepted/a1.json",
                "curated/2026-12-25/run-1/a1.json",
                "curated/2026-12-25/run-1/accepted/sub/a1.txt"):
            with self.assertRaises(DedupeError, msg=bad):
                classify_curated_key(bad)


class EnumerationTransitionTest(unittest.TestCase):
    def dispatch(self, curated):
        return run_dedupe_dispatch(
            FakeStore(dedupe_objects(curated)),
            run_id="run-now", date_str=DATE, now=NOW)

    def test_flat_and_split_runs_same_date_both_enumerate(self):
        report = self.dispatch({
            "curated/2026-12-24/run-flat/rejects-headline.txt":
                LOG_A,
            "curated/2026-12-24/run-split/accepted/%s.txt"
            % rid(2): "brief",
            "curated/2026-12-24/run-split/rejected/%s.reject.txt"
            % rid(3): "reject",
            "curated/2026-12-24/run-split/rejected/"
            "rejects-headline.txt": "",
        })
        # Both folders are young pending (no index yet):
        # slice 4 counts them folder-by-folder, both layouts.
        self.assertEqual(
            sorted(report["already_curated_ids"]),
            [rid(1), rid(2), rid(3)])
        self.assertEqual(report["new_ids"], [rid(4)])
        # Log counted as log lines, never as a record.
        self.assertEqual(report["decision_counts"], {
            "headline_reject": 1, "brief": 1, "body_reject": 1, "stale_drop": 0, "failure_decided": 0})
        self.assertEqual(report["already_curated_by_kind"], {
            "headline_reject": 1, "brief": 1, "body_reject": 1, "stale_drop": 0, "failure_decided": 0})

    def test_mixed_layout_run_folder_fails_loud(self):
        with self.assertRaises(DedupeActionsError) as ctx:
            self.dispatch({
                "curated/2026-12-24/run-flat/rejects-headline.txt":
                    LOG_A,
                "curated/2026-12-24/run-flat/accepted/a1.txt":
                    "brief",
            })
        self.assertEqual(ctx.exception.reason,
                         "mixed_curated_layout")

    def test_same_id_accepted_and_rejected_fails_loud(self):
        with self.assertRaises(DedupeActionsError) as ctx:
            self.dispatch({
                "curated/2026-12-24/run-split/accepted/b2.txt":
                    "brief",
                "curated/2026-12-24/run-split/rejected/"
                "b2.reject.txt": "reject",
                "curated/2026-12-24/run-split/rejected/"
                "rejects-headline.txt": "",
            })
        self.assertEqual(ctx.exception.reason,
                         "duplicate_decision_record")

    def test_stray_suffix_fails_loud(self):
        with self.assertRaises(DedupeError):
            self.dispatch({
                "curated/2026-12-24/run-split/accepted/b2.json":
                    "{}",
            })


def reject_record(article_id, prefix="bodies"):
    return ("Article ID: %s\n"
            "Body filepath (R2): r2://paper-alpaca-data/%s/%s/%s.txt\n"
            "Decision: REJECT-BODY\n"
            % (article_id, prefix, DATE, article_id))


class MoveDispatchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name

    def write(self, key, body):
        path = os.path.join(self.root, key)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(body.encode("utf-8")
                     if isinstance(body, str) else body)

    def seed_split(self):
        self.write("curated/%s/%s/rejected/a1.reject.txt"
                   % (DATE, RUN), reject_record("a1"))
        self.write("curated/%s/%s/rejected/rejects-headline.txt"
                   % (DATE, RUN), "")
        self.write("curated/%s/%s/accepted/b2.txt" % (DATE, RUN),
                   "brief")
        self.write("bodies/%s/a1.txt" % DATE, "body-a1")
        self.write("bodies/%s/b2.txt" % DATE, "body-b2")

    def dispatch(self, **kw):
        kw.setdefault("operation", "move-on-reject")
        kw.setdefault("run_id", RUN)
        kw.setdefault("date_str", DATE)
        kw.setdefault("reject_ids", ["a1"])
        kw.setdefault("dry_run", False)
        return run_deletion_dispatch(
            LocalDirectoryStore(self.root), **kw)

    def test_move_copy_verify_delete_counted(self):
        self.seed_split()
        caps = CapCounter()
        report = self.dispatch(caps=caps)
        self.assertEqual(report["deletion"]["moved"], 1)
        self.assertEqual(report["writes_attempted"], 1)
        self.assertEqual(report["deletes_attempted"], 1)
        self.assertEqual(report["bodies_invariant_violation"], 0)
        self.assertFalse(os.path.exists(os.path.join(
            self.root, "bodies", DATE, "a1.txt")))
        with open(os.path.join(self.root, "bodies-rejected",
                               DATE, "a1.txt"), "rb") as fh:
            self.assertEqual(fh.read(), b"body-a1")
        # Passed body untouched in bodies/.
        self.assertTrue(os.path.exists(os.path.join(
            self.root, "bodies", DATE, "b2.txt")))
        # Put + listings Class A, record+body+read-back Class B.
        self.assertEqual(caps.put_attempts, 1)
        self.assertGreaterEqual(caps.class_b_attempts, 3)

    def test_already_moved_rerun_idempotent(self):
        self.write("curated/%s/%s/rejected/a1.reject.txt"
                   % (DATE, RUN),
                   reject_record("a1", "bodies-rejected"))
        self.write("bodies-rejected/%s/a1.txt" % DATE, "body-a1")
        report = self.dispatch()
        self.assertEqual(report["deletion"]["already_moved"], 1)
        self.assertEqual(report["writes_attempted"], 0)
        self.assertEqual(report["deletes_attempted"], 0)

    def test_crash_window_resume_delete_on_hash_match(self):
        # Copy verified, crash before delete, record exists:
        # both prefixes hold a1 -> violation named, delete
        # resumed only because size/sha256 match.
        self.seed_split()
        self.write("bodies-rejected/%s/a1.txt" % DATE, "body-a1")
        report = self.dispatch()
        result = report["deletion"]["results"][0]
        self.assertEqual(result["state"], "resumed_delete")
        self.assertTrue(result["move_completed"])
        self.assertEqual(report["bodies_invariant_violation"], 1)
        self.assertEqual(
            report["bodies_invariant_violation_ids"], ["a1"])
        self.assertFalse(os.path.exists(os.path.join(
            self.root, "bodies", DATE, "a1.txt")))

    def test_crash_window_mismatch_moves_versioned(self):
        # Changed-content copy already in bodies-rejected/:
        # the versioned route (cycle-47 ruling) preserves both
        # copies and clears bodies/, instead of failing closed
        # with the body stranded. Full coverage in
        # test_ingest_deletion_correction.py.
        self.seed_split()
        self.write("bodies-rejected/%s/a1.txt" % DATE, "other!")
        report = self.dispatch()
        result = report["deletion"]["results"][0]
        self.assertEqual(result["state"], "moved_versioned")
        self.assertEqual(report["bodies_invariant_violation"], 0)
        self.assertFalse(os.path.exists(os.path.join(
            self.root, "bodies", DATE, "a1.txt")))
        with open(os.path.join(
                self.root, "bodies-rejected", DATE, "a1.txt"),
                "rb") as fh:
            self.assertEqual(fh.read(), b"other!")
        with open(os.path.join(
                self.root, "bodies-rejected", DATE,
                "a1.superseding-1.txt"), "rb") as fh:
            self.assertEqual(fh.read(), b"body-a1")

    def test_failed_delete_names_violation_not_completed(self):
        store = FakeStore({
            "curated/%s/%s/rejected/a1.reject.txt" % (DATE, RUN):
                reject_record("a1"),
            "bodies/%s/a1.txt" % DATE: b"body-a1",
        })
        store.delete_object = lambda key: (_ for _ in ()).throw(
            RuntimeError("delete refused"))
        with self.assertRaises(
                deletion.DeletionVerificationError) as ctx:
            run_deletion_dispatch(
                store, operation="move-on-reject", run_id=RUN,
                date_str=DATE, reject_ids=["a1"], dry_run=False)
        report = ctx.exception.report
        self.assertEqual(report["bodies_invariant_violation"], 1)
        self.assertEqual(
            report["bodies_invariant_violation_ids"], ["a1"])
        self.assertFalse(report["results"][0]["move_completed"])
        # The failed attempt is still a delete attempt in the
        # ledger (incremented before the call, like puts).
        self.assertEqual(report["deletes_attempted"], 1)

    def test_copy_verification_failure_names_violation(self):
        # Put lands with wrong bytes: read-back mismatch, the
        # same article_id sits in both prefixes, so the report
        # must name it a bodies_invariant_violation (not 0).
        store = FakeStore({
            "curated/%s/%s/rejected/a1.reject.txt" % (DATE, RUN):
                reject_record("a1"),
            "bodies/%s/a1.txt" % DATE: b"body-a1",
        })
        real_put = store.put_object
        store.put_object = lambda key, body: real_put(
            key, b"wrong-bytes!")
        with self.assertRaises(
                deletion.DeletionVerificationError) as ctx:
            run_deletion_dispatch(
                store, operation="move-on-reject", run_id=RUN,
                date_str=DATE, reject_ids=["a1"], dry_run=False)
        report = ctx.exception.report
        self.assertEqual(report["bodies_invariant_violation"], 1)
        self.assertEqual(
            report["bodies_invariant_violation_ids"], ["a1"])
        self.assertEqual(
            report["results"][0]["state"],
            "copy_verification_failed")
        self.assertFalse(report["results"][0]["move_completed"])
        self.assertIn("bodies/%s/a1.txt" % DATE, store.objects)


class AuditAndPurgeTest(unittest.TestCase):
    def test_audit_flags_both_prefix_and_recordless_rejected(self):
        store = FakeStore({
            "bodies/%s/a1.txt" % DATE: b"x",
            "bodies-rejected/%s/a1.txt" % DATE: b"x",
            "bodies-rejected/%s/a9.txt" % DATE: b"y",
            "bodies/%s/b2.txt" % DATE: b"z",
        })
        report = deletion.audit_bodies(
            store, reject_decision_ids=["a1"])
        self.assertEqual(report["bodies_invariant_violation"], 2)
        self.assertEqual(
            report["bodies_invariant_violation_ids"],
            ["a1", "a9"])

    def test_audit_flags_unparseable_and_date_mismatched(self):
        store = FakeStore({
            "bodies-rejected/%s/a1.txt" % DATE: b"x",
            "bodies/%s/stray.bin" % DATE: b"y",
        })
        # (date, id) decision for a different date does not
        # cover this occupant; unparseable key is flagged,
        # never silently skipped.
        report = deletion.audit_bodies(
            store,
            reject_decision_ids=[("2026-12-24", "a1")])
        reasons = sorted(v["reason"] for v in report["violations"])
        self.assertEqual(reasons, [
            "rejected_body_without_decision_record",
            "unparseable_body_key"])
        self.assertEqual(report["bodies_invariant_violation"], 2)

    def test_weekend_purge_covers_both_prefixes(self):
        store = FakeStore({
            "bodies/%s/a1.txt" % DATE: b"x",
            "bodies-rejected/%s/a2.txt" % DATE: b"y",
            "curated/%s/%s/accepted/a1.txt" % (DATE, RUN): b"b",
        })
        report = deletion.weekend_purge(store, dry_run=False)
        self.assertEqual(report["snapshot_count_by_prefix"], {
            "bodies/": 1, "bodies-rejected/": 1})
        self.assertEqual(report["verified_deleted_count"], 2)
        self.assertEqual(sorted(store.objects), [
            "curated/%s/%s/accepted/a1.txt" % (DATE, RUN)])

    def test_retention_knows_body_prefixes(self):
        plan = plan_retention(
            [{"key": "bodies/%s/a1.txt" % DATE, "size": 1},
             {"key": "bodies-rejected/%s/a2.txt" % DATE,
              "size": 1}],
            now=datetime(2026, 12, 25, tzinfo=timezone.utc))
        self.assertEqual(
            [a["reason"] for a in plan["actions"]],
            ["biweekly_body_expiry_lifecycle"] * 2)
        self.assertEqual(plan["summary"]["expire_candidates"], 0)


if __name__ == "__main__":
    unittest.main()
