"""Guard tests for the early-exit / below-pool-cache note.

Design only (Data token read #pipeline ts 1798393582.446819;
Pipeline ts 1798396007.042969; Primary sequencing ts
1798398340.272559; Ben q60 ruling ts 1798400743.559619):
these tests pin that (a) the note carries the accepted pins
-- two named early-exit gates, fail-loud gate signal,
carried work never skipped, exited runs still recorded,
below-pool cache as a separate ranking-hint object with
the decision index count-only invariant untouched, exact
(record_id, content_hash) re-entry, measure-first bounds,
Ben-gated enablement -- and (b) nothing is implemented or
enabled by the note: the proposed exit reasons and cache
object appear in no workflow and no ingest code, only in
the note, README, and these tests.
"""
import os
import unittest

PIPELINE_DIR = os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))
REPO_DIR = os.path.dirname(PIPELINE_DIR)
NOTE_PATH = os.path.join(
    PIPELINE_DIR, "docs",
    "early-exit-below-pool-cache-design.md")
README_PATH = os.path.join(PIPELINE_DIR, "README.md")


def _read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


class EarlyExitBelowPoolCacheDesignNoteTestCase(
        unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.note = _read(NOTE_PATH)
        cls.readme = _read(README_PATH)

    def test_note_states_design_only_and_gates(self):
        self.assertIn("design only. Nothing in this note "
                      "schedules,", self.note)
        for ts in ("1798393582.446819", "1798396007.042969",
                   "1798398340.272559", "1798400743.559619"):
            self.assertIn(ts, self.note)
        self.assertIn("Enablement is Ben-gated with Phase 4",
                      self.note)
        self.assertIn("merging it enables\nnothing", self.note)
        self.assertIn("q30/q15\ncuration is not the target",
                      self.note)

    def test_two_named_gates(self):
        self.assertIn("`early_exit_no_new`", self.note)
        self.assertIn("`early_exit_no_survivors`", self.note)
        self.assertIn("exact\n  `(record_id, content_hash)`",
                      self.note)
        self.assertIn("no body fetch", self.note)
        self.assertIn("gate B skips body work, not\n  "
                      "accounting", self.note)

    def test_fail_loud_and_carried_work(self):
        self.assertIn("Fail loud, never guess quiet",
                      self.note)
        self.assertIn("that failure\n  mode is banned",
                      self.note)
        self.assertIn("Carried work is never skipped",
                      self.note)
        self.assertIn("carried-only final sweep", self.note)
        self.assertIn("still writes its count partition",
                      self.note)

    def test_cache_schema_decision(self):
        self.assertIn("`curated-" "index/below-pool/"
                      "<date>.json`", self.note)
        self.assertIn("count-only invariant and exact\n  "
                      "cover byte-for-byte", self.note)
        self.assertIn("never a decision record", self.note)
        self.assertIn("Changed `content_hash`", self.note)
        self.assertIn("can never\n  resurrect a decided "
                      "record", self.note)
        self.assertIn("expiry is not a reject", self.note)
        self.assertIn("Distinct from hold_overflow",
                      self.note)

    def test_bounds_measure_first(self):
        self.assertIn("measure-first hypotheses, not settled",
                      self.note)
        self.assertIn("48 entries per date", self.note)
        self.assertIn("shadow backlog", self.note)
        self.assertIn("runs avoided", self.note)

    def test_interaction_and_dormancy(self):
        self.assertIn("cache alone never forces a\n  full run",
                      self.note)
        self.assertIn("100 Class A\nattempts/run, 80 Put/run, "
                      "500 Class B/run", self.note)
        self.assertIn("no durable cache home", self.note)
        self.assertIn("no local-only record is treated as "
                      "durable", self.note)

    def test_readme_indexes_the_note(self):
        self.assertIn(
            "docs/early-exit-below-pool-cache-design.md",
            self.readme)

    def test_nothing_implemented_or_enabled(self):
        needles = ("early_exit_no_new",
                   "early_exit_no_survivors",
                   "curated-" "index/below-pool",
                   "below-pool-cache")
        roots = [os.path.join(REPO_DIR, ".github",
                              "workflows"),
                 os.path.join(PIPELINE_DIR, "ingest")]
        for root in roots:
            for name in sorted(os.listdir(root)):
                path = os.path.join(root, name)
                if not os.path.isfile(path):
                    continue
                text = _read(path)
                for needle in needles:
                    self.assertNotIn(
                        needle, text,
                        "%s must not appear in %s before the "
                        "reviewed implementation slice"
                        % (needle, path))


if __name__ == "__main__":
    unittest.main()
