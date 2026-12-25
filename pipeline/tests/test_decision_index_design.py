"""Guard tests for the per-date decision index design note.

The note is a proposal, not an implementation: these tests pin that
(a) it carries Primary's Dec 25, 2026 cap ruling and the Data/QA
audit bar (derived cache, missing != empty, disagreement named,
kind counts preserved, q15 arithmetic incl. backfill and
reconciliation), and (b) no index-shaped code, prefix, or workflow
has leaked in before Data review, QA second-check, and Primary's
ruling -- and that the enabled set is unchanged.
"""
import json
import os
import unittest

PIPELINE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NOTE_PATH = os.path.join(PIPELINE_DIR, "docs",
                         "decision-index-design.md")
REGISTRY_PATH = os.path.join(PIPELINE_DIR, "ingest", "registry.json")
README_PATH = os.path.join(PIPELINE_DIR, "README.md")


class DecisionIndexDesignNoteTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(NOTE_PATH, encoding="utf-8") as fh:
            cls.note = fh.read()

    def test_note_states_proposal_and_gates(self):
        self.assertIn("proposal for Data review, QA second-check, and "
                      "Primary\nruling", self.note)
        self.assertIn("Nothing here builds, enables, or writes an "
                      "index", self.note)
        self.assertIn("fail-loud stands with no silent narrowing",
                      self.note)
        self.assertIn("remain Ben-gated", self.note)
        self.assertIn("Merging this note\nenables nothing", self.note)

    def test_note_carries_cap_arithmetic(self):
        # The merged wiring's finding the index exists to close.
        self.assertIn("R + D + 1 = 769 Class B reads against the "
                      "500/run cap", self.note)
        self.assertIn("hourly curation (193 Class B", self.note)
        # Steady state incl. sampled reconciliation, with margin.
        self.assertIn("**13 Class B of 500**", self.note)
        # Backfill is one date per dispatch, never the whole window.
        self.assertIn("R + D = 192 Class B reads", self.note)
        self.assertIn("backfill is one date per dispatch", self.note)
        # The per-run-summary alternative's margin is stated, not
        # hidden.
        self.assertIn("384 + 1 = 385 Class B at q15", self.note)

    def test_note_carries_audit_bar(self):
        # Derived cache, never source of truth.
        self.assertIn("derived cache, never the source of truth",
                      self.note)
        # Missing index never reads as nothing curated yet, and is a
        # distinct reason from disagreement.
        self.assertIn("decision_index_missing", self.note)
        self.assertIn('must never read as\n  "nothing curated yet"',
                      self.note)
        self.assertIn("decision_index_disagreement", self.note)
        self.assertIn("a reason distinct from\n"
                      "  `decision_index_missing`", self.note)
        # Kind counts preserved; sampled reconciliation bounded.
        self.assertIn("counts\nby decision kind", self.note)
        self.assertIn("Sampled reconciliation", self.note)
        # Writer, atomicity, partial-write behaviour stated.
        self.assertIn("close-run step", self.note)
        self.assertIn("one Put", self.note)
        self.assertIn("There is no torn state", self.note)
        # Credential-agnostic: scope differs, format does not.
        self.assertIn("format unchanged either way", self.note)

    def test_no_index_implementation_yet(self):
        # The proposed prefix exists only in the note and this test:
        # no ingest/read-api code or workflow may reference it before
        # the ruling and the sequenced implementation PRs.
        for root, _dirs, files in os.walk(PIPELINE_DIR):
            if "docs" in root.split(os.sep):
                continue
            for name in files:
                if name == os.path.basename(__file__):
                    continue
                if not name.endswith((".py", ".js", ".mjs", ".yaml",
                                      ".yml", ".toml", ".json")):
                    continue
                path = os.path.join(root, name)
                with open(path, encoding="utf-8",
                          errors="replace") as fh:
                    self.assertNotIn(
                        "curated-index", fh.read(),
                        "%s references curated-index before the "
                        "design is ruled" % path)
        with open(REGISTRY_PATH, encoding="utf-8") as fh:
            registry = json.load(fh)
        enabled = [s["id"] for s in registry["sources"]
                   if s["enabled"]]
        self.assertEqual(enabled, ["google-news-earnings-guidance"])

    def test_readme_links_the_note(self):
        with open(README_PATH, encoding="utf-8") as fh:
            readme = fh.read()
        self.assertIn("docs/decision-index-design.md", readme)


if __name__ == "__main__":
    unittest.main()
