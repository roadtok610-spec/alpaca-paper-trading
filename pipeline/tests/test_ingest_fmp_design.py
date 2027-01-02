"""Guard tests for the FMP grades design note (Phase 5c).

The design note is a proposal, not an implementation: these tests
pin that (a) the note exists and carries the three ruled design
calls, and (b) nothing FMP-shaped has leaked into the registry or
the enabled set before Data review, Primary's ruling, and Ben's
free key.
"""
import json
import os
import unittest

PIPELINE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NOTE_PATH = os.path.join(PIPELINE_DIR, "docs", "fmp-grades-design.md")
REGISTRY_PATH = os.path.join(PIPELINE_DIR, "ingest", "registry.json")


class FmpDesignNoteTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(NOTE_PATH, encoding="utf-8") as fh:
            cls.note = fh.read()

    def test_note_states_proposal_and_gates(self):
        self.assertIn("proposal for Data review and Primary ruling",
                      self.note)
        self.assertIn("Ben's free FMP key", self.note)
        self.assertIn("Nothing here\nregisters, enables, or polls FMP",
                      self.note)

    def test_note_carries_ruled_design_calls(self):
        # Fetch shape + cap accounting.
        self.assertIn("one registry entry per symbol", self.note)
        self.assertIn("250 calls/day", self.note)
        self.assertIn("never poll on the q15", self.note)
        # Redacted-URL rule.
        self.assertIn("Redacted-URL rule (mandatory before registration)",
                      self.note)
        self.assertIn("parameter absent entirely", self.note)
        # Identity-only records.
        self.assertIn("no synthetic\nlink is fabricated", self.note)
        self.assertIn("<symbol>|<date>|<gradingCompany>", self.note)

    def test_no_fmp_in_registry_or_enabled_set(self):
        with open(REGISTRY_PATH, encoding="utf-8") as fh:
            registry = json.load(fh)
        families = {s["family"] for s in registry["sources"]}
        self.assertNotIn("fmp-grades", families)
        enabled = [s["id"] for s in registry["sources"] if s["enabled"]]
        # EDGAR enabled Dec 25, 2026 shadow-first; FMP itself
        # stays unregistered (asserted above).
        self.assertEqual(enabled,
                         ["google-news-earnings-guidance",
                          "edgar-8k", "edgar-6k",
                          "alpaca-news", "cnbc-finance",
                          "benzinga-top-stories",
                          "business-insider-all",
                          "finnhub-general",
                          "federal-reserve-press-releases",
                          "oilprice-main",
                          "thestreet-full",
                          "zero-hedge-feed",
                          "cnbc-top-news",
                          "bbc-business"])


if __name__ == "__main__":
    unittest.main()
