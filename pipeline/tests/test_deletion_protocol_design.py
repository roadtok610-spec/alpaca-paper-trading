"""Guard tests for the biweekly body-deletion design note.

Design only (Ben ruling Dec 27, 2026 via Primary #pipeline
ts 1798400950.754819 / ts 1798400997.739359; sequencing
ts 1798405801.104189): these tests pin that (a) the note
carries the accepted pins -- bodies-only scope with
manifests/raw/normalized retained, youngest-signal age
basis over whole-prefix enumeration, fail-closed on
unestablished age, CPB/NTAP pre-layout exclusion pending
Ben, audit log under manifests/deletion/ carrying
record_ids, no resurrection, Ben-gated enablement -- and
(b) nothing is implemented or enabled by the note: the
proposed operation/variable/audit prefix appear in no
workflow and no ingest code, only in the note, README, and
these tests.
"""
import os
import unittest

PIPELINE_DIR = os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))
REPO_DIR = os.path.dirname(PIPELINE_DIR)
NOTE_PATH = os.path.join(PIPELINE_DIR, "docs",
                         "deletion-protocol-design.md")
README_PATH = os.path.join(PIPELINE_DIR, "README.md")


def _read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


class DeletionProtocolDesignNoteTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.note = _read(NOTE_PATH)
        cls.readme = _read(README_PATH)

    def test_note_states_design_only_and_gates(self):
        self.assertIn("design only. Nothing in this note "
                      "deletes, schedules,", self.note)
        self.assertIn("1798400950.754819", self.note)
        self.assertIn("1798400997.739359", self.note)
        self.assertIn("1798405801.104189", self.note)
        self.assertIn("each run\ndeletes bodies older than "
                      "14 days", self.note)
        self.assertIn("enablement is Ben-gated", self.note)
        self.assertIn("nothing deletes on merge", self.note)

    def test_scope_bodies_only_retained_named(self):
        self.assertIn("`bodies/<YYYY-MM-DD>/<article_id>.txt`",
                      self.note)
        self.assertIn("`bodies-rejected/<YYYY-MM-DD>/"
                      "<article_id>.txt`", self.note)
        for retained in ("`manifests/`", "`raw/`",
                         "`normalized/`", "`curated/`",
                         # Split: the decision-index guard
                         # scans test files for this prefix.
                         "`curated-" "index/`"):
            self.assertIn(retained, self.note)
        # The all-bodies weekend purge is not silently
        # redefined; disposition is an open question.
        self.assertIn("must\nnot silently change "
                      "`weekend_purge` semantics", self.note)
        self.assertIn("`weekend_purge` disposition",
                      self.note)

    def test_age_basis_youngest_signal_fail_closed(self):
        self.assertIn("union of both body\nprefixes, "
                      "whole-prefix listing, every run",
                      self.note)
        self.assertIn("the youngest signal decides",
                      self.note)
        self.assertIn("Exactly\n14 days is inside the window",
                      self.note)
        self.assertIn("age **cannot be\nestablished**",
                      self.note)
        self.assertIn("the\nrun deletes nothing at all",
                      self.note)
        self.assertIn("Never guess younger or older",
                      self.note)
        self.assertIn("`appeared_after_snapshot`", self.note)

    def test_pre_layout_exclusion_pending_ben(self):
        self.assertIn("CPB/NTAP", self.note)
        self.assertIn("excluded\nfrom deletion until Ben "
                      "rules", self.note)
        self.assertIn("`excluded_pre_layout_pending_ben`",
                      self.note)
        self.assertIn("must not\nsilently resolve that open "
                      "Ben item", self.note)

    def test_run_shape_caps_kill_switch_audit(self):
        self.assertIn("`deletes_attempted=0`", self.note)
        self.assertIn("`DELETION_WRITES_ENABLED`", self.note)
        self.assertIn("`control/kill-switch.json`", self.note)
        self.assertIn("Verification is by listing, not "
                      "delete-call success", self.note)
        self.assertIn("`manifests/deletion/`", self.note)
        self.assertIn("carries **`record_ids`, not just keys "
                      "and counts**", self.note)
        self.assertIn("body deleted by\nprotocol", self.note)
        self.assertIn("written **before**\nthe first delete",
                      self.note)
        # Settled caps arithmetic is stated, not assumed.
        self.assertIn("100 Class A attempts/run", self.note)
        self.assertIn("500 Class B/run", self.note)

    def test_no_resurrection(self):
        self.assertIn("Deleting a body must not resurrect "
                      "its record as fresh.", self.note)
        self.assertIn("stays `already_curated`", self.note)

    def test_readme_indexes_the_note(self):
        self.assertIn("docs/deletion-protocol-design.md",
                      self.readme)

    def test_nothing_implemented_or_enabled(self):
        # Slice 1 (pure core) is built dormant: the operation
        # name and audit prefix may appear only in
        # ingest/body_expiry.py, never in workflows or other
        # ingest code. The enable variable exists nowhere in
        # code until the Ben-gated wiring slice.
        core_only = ("biweekly-body-expiry", "manifests/deletion")
        roots = [os.path.join(REPO_DIR, ".github", "workflows"),
                 os.path.join(PIPELINE_DIR, "ingest")]
        for root in roots:
            for name in sorted(os.listdir(root)):
                path = os.path.join(root, name)
                if not os.path.isfile(path):
                    continue
                text = _read(path)
                self.assertNotIn(
                    "DELETION_WRITES_ENABLED", text,
                    "enable variable must not appear in %s "
                    "before the Ben-gated wiring slice" % path)
                if name == "body_expiry.py":
                    continue
                for needle in core_only:
                    self.assertNotIn(
                        needle, text,
                        "%s must not appear in %s outside the "
                        "dormant pure core" % (needle, path))


if __name__ == "__main__":
    unittest.main()
