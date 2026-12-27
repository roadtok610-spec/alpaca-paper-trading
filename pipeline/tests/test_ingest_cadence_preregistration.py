"""Guard tests for the CNBC/Benzinga cadence comparison
pre-registration clarification amendment (Dec 26, 2026).

#323 merged the pre-registration with Data's four nits + QA's
denominator add binding before wiring/blocks (#prs thread
ts 1798338558.699509). Primary ruled the resolutions in that
thread (ts 1798344417.025839) with Data's three scope gaps
and QA's adds binding, plus the two frozen definitions
Data/QA flagged before the amendment PR (resume "clean"
predicate, replacement-budget worked examples). These tests
pin that the amended document states each resolution, so the
wiring slice cannot drift from the ruled text. Doc-only:
nothing here enables a variant or dispatches a block.
"""
import os
import unittest

PIPELINE_DIR = os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))
DOC_PATH = os.path.join(
    PIPELINE_DIR, "docs", "cadence-comparison-preregistration.md")
README_PATH = os.path.join(PIPELINE_DIR, "README.md")


class CadencePreregistrationAmendmentTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(DOC_PATH, encoding="utf-8") as fh:
            cls.doc = fh.read()
        with open(README_PATH, encoding="utf-8") as fh:
            cls.readme = fh.read()

    def test_amendment_authority_and_dormancy(self):
        self.assertIn("Clarification amendment (Dec 26, 2026", self.doc)
        self.assertIn("1798344417.025839", self.doc)
        self.assertIn("changes no bar, variant, or sample size",
                      self.doc)
        self.assertIn("no block runs on this amendment merging",
                      self.doc)
        self.assertIn("clarification amendment resolves alignment",
                      self.readme)

    def test_alignment_half_hour_et_starts(self):
        self.assertIn("Block starts are on :00/:30 ET", self.doc)
        self.assertIn("09:30 ET is :30 UTC in both EST and", self.doc)
        self.assertNotIn("aligned to a UTC hour boundary", self.doc)

    def test_scheduled_vs_dispatched_denominators(self):
        self.assertIn("Scheduled vs dispatched attempts (frozen split)",
                      self.doc)
        self.assertIn("never enters any rate or floor", self.doc)
        self.assertIn("can never satisfy the denominator floor",
                      self.doc)
        self.assertIn(
            "at least 40 pooled dispatched attempts per arm in valid,",
            self.doc)
        self.assertIn("reporting-only for rates", self.doc)

    def test_cluster_safety_positive_scope(self):
        self.assertIn("Cluster (positive scope rule)", self.doc)
        self.assertIn(
            "Every dispatched\n  attempt counts for cluster attribution "
            "regardless of block", self.doc)
        self.assertIn("throttling cannot erase itself", self.doc)
        self.assertIn("Safety stop (feed-level, positive scope rule)",
                      self.doc)
        self.assertIn("at least 2 of the 3", self.doc)
        self.assertIn("2 control attempts then 1 variant attempt",
                      self.doc)

    def test_replacement_contribution_and_budget(self):
        self.assertIn("only the pair matching the excluded pair's "
                      "position/order", self.doc)
        self.assertIn("Valid pairs\n  therefore stay exactly 24",
                      self.doc)
        self.assertIn("at least 13 of 24", self.doc)
        self.assertIn("2 replacement quads per comparison total",
                      self.doc)
        self.assertIn("per replacement quad\n  dispatched, regardless "
                      "of outcome", self.doc)
        self.assertIn("scheduled quad with both pairs invalid",
                      self.doc)
        self.assertIn("discarded pair going invalid charges nothing",
                      self.doc)
        self.assertIn("first-seen count\n  is reported (not silently "
                      "seeded)", self.doc)

    def test_control_arm_stop_resume_clean_predicate(self):
        self.assertIn("no\n  self-resume", self.doc)
        self.assertIn("at least 4 consecutive clean scheduled q30 "
                      "control", self.doc)
        self.assertIn("dispatched,\n  2xx, no 429/503/403, and a "
                      "parseable feed response", self.doc)
        self.assertIn("neither counts toward nor breaks the", self.doc)
        self.assertIn("any dispatched\n  non-clean fetch breaks it",
                      self.doc)


if __name__ == "__main__":
    unittest.main()
