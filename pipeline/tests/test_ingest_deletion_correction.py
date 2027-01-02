"""Deletion-correction path tests (Primary ruling Jan 1, 2027,
#pipeline ts 1798841157.678339; cycle-47 Salty Donut invariant,
Data ts 1798865434.519349 / QA ts 1798865902.639959).

Two stranded-body shapes, one repair route each, originals
preserved as audit evidence:

- Cycle-40 CNBC: the body-reject record stamped
  ``Body filepath (R2): none`` although the body was stored, so
  move-on-reject refused the whole batch
  (``decision_record_body_filepath_invalid``) and the body stayed
  in bodies/. Repair: a versioned superseding correction record
  ``<article_id>.reject.superseding-<n>.txt`` beside the
  preserved original; the deletion parser reads the standing
  (highest, chain-complete) version. No delete+re-PUT of the
  original record.
- Cycle-47 Salty Donut: a resurfaced changed-content reject --
  new body in bodies/, prior copy in bodies-rejected/ with
  different bytes -- failed closed
  (``deletion_verification_failed``) and left the body in
  bodies/ violating passed-only. Repair: the move lands the
  new copy at a versioned bodies-rejected key
  ``<article_id>.superseding-<n>.txt``, preserving both
  copies, then deletes the bodies/ original. No manual delete.

Plus QA's prevention check: record-write derives/validates the
Body filepath from scrape status+key together and fails before
PUT on inconsistency (status=scraped + stored key +
filepath=none).
"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest import deletion  # noqa: E402
from pipeline.ingest.caps import CapCounter  # noqa: E402
from pipeline.ingest.cross_tick_dedupe import (  # noqa: E402
    DedupeError,
    classify_curated_key,
)
from pipeline.ingest.deletion_actions import (  # noqa: E402
    DeletionActionsError,
    run_deletion_dispatch,
)
from pipeline.ingest.headline_triage import (  # noqa: E402
    TriageError,
    curated_rejected_correction_key,
    derive_body_filepath,
    validate_reject_record_body_fields,
)
from pipeline.ingest.triage_actions import (  # noqa: E402
    LocalDirectoryStore,
)

DATE = "2027-01-02"
RUN = "run-47"


def reject_record(article_id, filepath, extra=""):
    return ("Article ID: %s\n"
            "Body filepath (R2): %s\n"
            "Decision: REJECT-BODY\n"
            "%s" % (article_id, filepath, extra))


def body_filepath(article_id, prefix="bodies", day=DATE):
    return "r2://paper-alpaca-data/%s/%s/%s.txt" % (
        prefix, day, article_id)


class CorrectionClassifyTest(unittest.TestCase):
    def test_correction_key_classifies_with_version(self):
        entry = classify_curated_key(
            "curated/%s/%s/rejected/a1.reject.superseding-2.txt"
            % (DATE, RUN))
        self.assertEqual(entry["kind"], "body_reject_correction")
        self.assertEqual(entry["record_id"], "a1")
        self.assertEqual(entry["version"], 2)
        self.assertEqual(entry["layout"], "split")

    def test_correction_key_builder(self):
        self.assertEqual(
            curated_rejected_correction_key(DATE, RUN, "a1", 1),
            "curated/%s/%s/rejected/a1.reject.superseding-1.txt"
            % (DATE, RUN))
        for bad in (0, -1, True, "1"):
            with self.assertRaises(TriageError):
                curated_rejected_correction_key(
                    DATE, RUN, "a1", bad)

    def test_malformed_correction_name_refused_by_name(self):
        # Never reinterpreted as a brief with a nonsense ID.
        for name in ("a1.reject.superseding-0.txt",
                     "a1.reject.superseding-x.txt",
                     "a1.reject.superseding-.txt"):
            with self.assertRaises(DedupeError):
                classify_curated_key(
                    "curated/%s/%s/rejected/%s" % (DATE, RUN, name))

    def test_correction_under_accepted_refused(self):
        with self.assertRaises(DedupeError):
            classify_curated_key(
                "curated/%s/%s/accepted/a1.reject.superseding-1.txt"
                % (DATE, RUN))


class VersionedRejectedBodyKeyTest(unittest.TestCase):
    def test_build_and_parse(self):
        self.assertEqual(
            deletion.rejected_body_key(DATE, "a1"),
            "bodies-rejected/%s/a1.txt" % DATE)
        self.assertEqual(
            deletion.rejected_body_key(DATE, "a1", version=1),
            "bodies-rejected/%s/a1.superseding-1.txt" % DATE)
        self.assertEqual(
            deletion.parse_any_body_key(
                "bodies-rejected/%s/a1.superseding-3.txt" % DATE),
            ("bodies-rejected/", DATE, "a1"))
        self.assertEqual(
            deletion.parse_any_body_key_versioned(
                "bodies-rejected/%s/a1.superseding-3.txt" % DATE),
            ("bodies-rejected/", DATE, "a1", 3))
        self.assertEqual(
            deletion.parse_any_body_key_versioned(
                "bodies/%s/a1.txt" % DATE),
            ("bodies/", DATE, "a1", 0))

    def test_malformed_version_refused(self):
        self.assertIsNone(deletion.parse_any_body_key(
            "bodies-rejected/%s/a1.superseding-0.txt" % DATE))
        for bad in (-1, True, "1"):
            with self.assertRaises(deletion.DeletionError):
                deletion.rejected_body_key(DATE, "a1", version=bad)


class CorrectionDispatchTest(unittest.TestCase):
    """Local-directory store; original record preserved."""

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

    def read(self, key):
        with open(os.path.join(self.root, key), "rb") as fh:
            return fh.read()

    def exists(self, key):
        return os.path.exists(os.path.join(self.root, key))

    def seed_stranded(self):
        # Cycle-40 shape: record says filepath none, body stored.
        self.write(
            "curated/%s/%s/rejected/a1.reject.txt" % (DATE, RUN),
            reject_record("a1", "none"))
        self.write("bodies/%s/a1.txt" % DATE, "body-a1")

    def write_correction(self, version=1, supersedes=None,
                         reason="filepath was none; body stored",
                         filepath=None):
        if supersedes is None:
            supersedes = ("a1.reject.txt" if version == 1 else
                          "a1.reject.superseding-%d.txt"
                          % (version - 1))
        extra = ""
        if supersedes:
            extra += "Supersedes: %s\n" % supersedes
        if reason:
            extra += "Correction reason: %s\n" % reason
        self.write(
            "curated/%s/%s/rejected/a1.reject.superseding-%d.txt"
            % (DATE, RUN, version),
            reject_record(
                "a1", filepath or body_filepath("a1"), extra))

    def dispatch(self, **kw):
        kw.setdefault("operation", "move-on-reject")
        kw.setdefault("run_id", RUN)
        kw.setdefault("date_str", DATE)
        kw.setdefault("reject_ids", ["a1"])
        kw.setdefault("dry_run", False)
        return run_deletion_dispatch(
            LocalDirectoryStore(self.root), **kw)

    def test_correction_record_unstrands_body(self):
        self.seed_stranded()
        original = self.read(
            "curated/%s/%s/rejected/a1.reject.txt" % (DATE, RUN))
        self.write_correction()
        report = self.dispatch()
        self.assertEqual(report["deletion"]["moved"], 1)
        self.assertEqual(report["correction_versions_used"],
                         {"a1": 1})
        self.assertFalse(self.exists("bodies/%s/a1.txt" % DATE))
        self.assertEqual(
            self.read("bodies-rejected/%s/a1.txt" % DATE),
            b"body-a1")
        # Original preserved byte-identical: audit evidence.
        self.assertEqual(
            self.read(
                "curated/%s/%s/rejected/a1.reject.txt"
                % (DATE, RUN)),
            original)

    def test_no_correction_still_fails_closed(self):
        self.seed_stranded()
        with self.assertRaises(DeletionActionsError) as ctx:
            self.dispatch()
        self.assertEqual(
            ctx.exception.reason,
            "decision_record_body_filepath_invalid")
        self.assertTrue(self.exists("bodies/%s/a1.txt" % DATE))

    def test_highest_chain_version_stands(self):
        self.seed_stranded()
        self.write_correction(
            version=1, filepath=body_filepath("a1", day="2027-01-01"))
        self.write_correction(version=2)
        report = self.dispatch()
        self.assertEqual(report["correction_versions_used"],
                         {"a1": 2})
        self.assertEqual(report["deletion"]["moved"], 1)

    def test_incomplete_chain_refused(self):
        self.seed_stranded()
        self.write_correction(version=2)
        with self.assertRaises(DeletionActionsError) as ctx:
            self.dispatch()
        self.assertEqual(ctx.exception.reason,
                         "correction_chain_incomplete")
        self.assertTrue(self.exists("bodies/%s/a1.txt" % DATE))

    def test_correction_without_original_refused(self):
        self.write_correction()
        self.write("bodies/%s/a1.txt" % DATE, "body-a1")
        with self.assertRaises(DeletionActionsError) as ctx:
            self.dispatch()
        self.assertEqual(ctx.exception.reason,
                         "correction_without_original")

    def test_correction_must_name_supersedes_and_reason(self):
        self.seed_stranded()
        self.write_correction(supersedes="", reason="")
        with self.assertRaises(DeletionActionsError) as ctx:
            self.dispatch()
        self.assertEqual(ctx.exception.reason,
                         "correction_record_invalid")
        self.assertTrue(self.exists("bodies/%s/a1.txt" % DATE))

    def test_correction_supersedes_wrong_record_refused(self):
        self.seed_stranded()
        self.write_correction(supersedes="other.reject.txt")
        with self.assertRaises(DeletionActionsError) as ctx:
            self.dispatch()
        self.assertEqual(ctx.exception.reason,
                         "correction_record_invalid")


class VersionedMoveTest(unittest.TestCase):
    """Cycle-47 resurfaced changed-content reject."""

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

    def read(self, key):
        with open(os.path.join(self.root, key), "rb") as fh:
            return fh.read()

    def exists(self, key):
        return os.path.exists(os.path.join(self.root, key))

    def seed_resurfaced(self):
        self.write(
            "curated/%s/%s/rejected/a1.reject.txt" % (DATE, RUN),
            reject_record("a1", body_filepath("a1")))
        self.write("bodies/%s/a1.txt" % DATE, "new-body-6414")
        self.write("bodies-rejected/%s/a1.txt" % DATE,
                   "prior-body-6265")

    def dispatch(self, **kw):
        kw.setdefault("operation", "move-on-reject")
        kw.setdefault("run_id", RUN)
        kw.setdefault("date_str", DATE)
        kw.setdefault("reject_ids", ["a1"])
        kw.setdefault("dry_run", False)
        return run_deletion_dispatch(
            LocalDirectoryStore(self.root), **kw)

    def test_changed_content_moves_to_versioned_key(self):
        self.seed_resurfaced()
        caps = CapCounter()
        report = self.dispatch(caps=caps)
        result = report["deletion"]["results"][0]
        self.assertEqual(result["state"], "moved_versioned")
        self.assertTrue(result["move_completed"])
        self.assertEqual(
            result["bodies_rejected_key"],
            "bodies-rejected/%s/a1.superseding-1.txt" % DATE)
        self.assertEqual(result["superseding_version"], 1)
        self.assertEqual(report["deletion"]["moved"], 1)
        self.assertEqual(report["bodies_invariant_violation"], 0)
        self.assertEqual(caps.put_attempts, 1)
        # Both copies preserved; bodies/ cleared.
        self.assertFalse(self.exists("bodies/%s/a1.txt" % DATE))
        self.assertEqual(
            self.read("bodies-rejected/%s/a1.txt" % DATE),
            b"prior-body-6265")
        self.assertEqual(
            self.read(
                "bodies-rejected/%s/a1.superseding-1.txt" % DATE),
            b"new-body-6414")

    def test_second_resurface_takes_next_version(self):
        self.seed_resurfaced()
        self.write(
            "bodies-rejected/%s/a1.superseding-1.txt" % DATE,
            "second-body")
        report = self.dispatch()
        result = report["deletion"]["results"][0]
        self.assertEqual(result["state"], "moved_versioned")
        self.assertEqual(result["superseding_version"], 2)
        self.assertEqual(
            self.read(
                "bodies-rejected/%s/a1.superseding-2.txt" % DATE),
            b"new-body-6414")

    def test_identical_versioned_copy_resumes_delete_no_put(self):
        # Crash after the versioned Put, before the delete:
        # rerun resumes the delete, no second Put.
        self.seed_resurfaced()
        self.write(
            "bodies-rejected/%s/a1.superseding-1.txt" % DATE,
            "new-body-6414")
        caps = CapCounter()
        report = self.dispatch(caps=caps)
        result = report["deletion"]["results"][0]
        self.assertEqual(result["state"], "resumed_delete")
        self.assertTrue(result["move_completed"])
        self.assertEqual(caps.put_attempts, 0)
        self.assertFalse(self.exists("bodies/%s/a1.txt" % DATE))

    def test_dry_run_names_versioned_destination(self):
        self.seed_resurfaced()
        report = self.dispatch(dry_run=True)
        result = report["deletion"]["results"][0]
        self.assertEqual(result["state"], "would_move_versioned")
        self.assertEqual(
            result["bodies_rejected_key"],
            "bodies-rejected/%s/a1.superseding-1.txt" % DATE)
        # Standing violation still named until repaired.
        self.assertEqual(report["bodies_invariant_violation"], 1)
        self.assertTrue(self.exists("bodies/%s/a1.txt" % DATE))
        self.assertFalse(self.exists(
            "bodies-rejected/%s/a1.superseding-1.txt" % DATE))


class PreventionCheckTest(unittest.TestCase):
    """QA prevention check at record-write time."""

    def entry(self, status, body_key=None, key=None):
        e = {"article_id": "a1", "status": status,
             "body_key": body_key}
        if key is not None:
            e["key"] = key
        return e

    def test_scraped_with_key_and_none_filepath_fails(self):
        # The cycle-40 shape, caught before PUT.
        with self.assertRaises(TriageError):
            validate_reject_record_body_fields(
                self.entry("scraped",
                           body_key="bodies/%s/a1.txt" % DATE),
                "none")

    def test_scraped_key_in_key_field_also_checked(self):
        # Data's writer keyed off body_key while the path sat
        # in the scrape result's key field.
        with self.assertRaises(TriageError):
            validate_reject_record_body_fields(
                self.entry("scraped", body_key=None,
                           key="bodies/%s/a1.txt" % DATE),
                "none")

    def test_scraped_consistent_passes_and_derives(self):
        e = self.entry("scraped",
                       body_key="bodies/%s/a1.txt" % DATE)
        self.assertEqual(
            derive_body_filepath(e), body_filepath("a1"))
        validate_reject_record_body_fields(
            e, body_filepath("a1"))

    def test_stored_status_without_key_fails(self):
        with self.assertRaises(TriageError):
            derive_body_filepath(self.entry("scraped"))
        with self.assertRaises(TriageError):
            derive_body_filepath(
                self.entry("body_materialized",
                           body_key="bodies/%s/other.txt" % DATE))

    def test_failed_with_bodies_filepath_fails(self):
        with self.assertRaises(TriageError):
            validate_reject_record_body_fields(
                self.entry("failed"), body_filepath("a1"))

    def test_failed_none_passes_and_derives_none(self):
        e = self.entry("failed")
        self.assertEqual(derive_body_filepath(e), "none")
        validate_reject_record_body_fields(e, "none")

    def test_unknown_status_fails(self):
        with self.assertRaises(TriageError):
            derive_body_filepath(self.entry("mystery"))


if __name__ == "__main__":
    unittest.main()
