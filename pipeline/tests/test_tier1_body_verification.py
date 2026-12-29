"""Guard tests for the Tier 1 body-verification record (Pipeline slice).

Ben's instruction via Primary (#pipeline ts 1798481336.457059):
verify bodies are fetchable before building on a Tier 1 source.
Pipeline's slice verdicts (Dec 28, 2026) are all negative --
Yahoo Finance per-ticker RSS (robots disallow-all on the feed
host), GDELT DOC API (metadata only, HTTP 429 from shared
egress), FinancialJuice (terms bar automated collection,
headline-only). These tests pin (a) the verdict record exists
with its evidence, and (b) none of the three has leaked into
the registry: a future registration must supersede the record
explicitly, with new evidence, not drift in.
"""
import json
import os
import unittest

PIPELINE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NOTE_PATH = os.path.join(
    PIPELINE_DIR, "docs", "tier1-body-verification.md")
REGISTRY_PATH = os.path.join(PIPELINE_DIR, "ingest", "registry.json")
README_PATH = os.path.join(PIPELINE_DIR, "README.md")


class Tier1BodyVerificationTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(NOTE_PATH, encoding="utf-8") as fh:
            cls.note = fh.read()

    def test_record_states_no_registration(self):
        self.assertIn("Nothing here\nregisters, enables, or polls",
                      self.note)
        self.assertIn("storage\nacceptance stay Ben's", self.note)

    def test_yahoo_verdict_robots_disallow_all(self):
        self.assertIn("Yahoo Finance per-ticker RSS — NO", self.note)
        self.assertIn("`feeds.finance.yahoo.com`", self.note)
        self.assertIn("`User-agent: *` / `Disallow: /`", self.note)
        self.assertIn("No feed fetch was made", self.note)

    def test_gdelt_verdict_metadata_only_and_throttled(self):
        self.assertIn("GDELT DOC 2.0 API — NO", self.note)
        self.assertIn("HTTP 429", self.note)
        self.assertIn("metadata and links only, never article text",
                      self.note)

    def test_financialjuice_verdict_terms_and_headline_only(self):
        self.assertIn("FinancialJuice — NO", self.note)
        self.assertIn("personal-use licence only", self.note)
        self.assertIn("no article body", self.note)

    def test_none_of_the_three_in_registry(self):
        with open(REGISTRY_PATH, encoding="utf-8") as fh:
            registry = json.load(fh)
        for source in registry["sources"]:
            haystack = " ".join(
                str(source.get(field, ""))
                for field in ("id", "family", "host", "feed_url"))
            for banned in ("yahoo", "gdelt", "financialjuice"):
                self.assertNotIn(
                    banned, haystack.lower(),
                    "%s leaked into registry source %s; supersede "
                    "docs/tier1-body-verification.md first"
                    % (banned, source.get("id")))

    def test_readme_points_at_record(self):
        with open(README_PATH, encoding="utf-8") as fh:
            readme = fh.read()
        self.assertIn("docs/tier1-body-verification.md", readme)


if __name__ == "__main__":
    unittest.main()
