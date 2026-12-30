"""Guard tests for the Tier 1 body-verification record.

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

QA's slice (Dec 29, 2026): Business Insider body YES but
terms NO as written (section 9 bars robot monitoring and AI
use), superseded the same day by Ben's recorded ruling
(paper/non-commercial use not barred; shadow enablement,
storage acceptance still his gate), EDGAR Form 4/13D
conditional YES via the existing contact-bearing route, Fool
body yes / discovery no, Zacks/IBD/CNN/Forbes no, company IR
per-issuer conditional only. Same pinning: none registered
apart from Business Insider under Ben's ruling, EDGAR
registers only edgar-8k/edgar-6k.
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
        self.assertIn("Nothing here registers, enables, or polls any",
                      self.note)
        self.assertIn("storage\nacceptance stay Ben's", self.note)

    def test_yahoo_verdict_robots_disallow_all(self):
        self.assertIn("Yahoo Finance per-ticker RSS — NO", self.note)
        self.assertIn("`feeds.finance.yahoo.com`", self.note)
        self.assertIn("`User-agent: *` / `Disallow: /`", self.note)
        self.assertIn("No feed fetch was made", self.note)

    def test_yahoo_recheck_registered_disabled_only(self):
        # Dec 29, 2026 recheck: verdict stands, registration is
        # disabled-only, enablement is Ben's explicit ruling.
        self.assertIn("Recheck Dec 29, 2026", self.note)
        self.assertIn("ts 1798563559.404739", self.note)
        self.assertIn("`yahoo-finance-headline` registered DISABLED",
                      self.note)
        self.assertIn("teaser", self.note)
        self.assertIn("Ben's explicit ruling", self.note)

    def test_gdelt_verdict_metadata_only_and_throttled(self):
        self.assertIn("GDELT DOC 2.0 API — NO", self.note)
        self.assertIn("HTTP 429", self.note)
        self.assertIn("metadata and links only, never article text",
                      self.note)

    def test_financialjuice_verdict_terms_and_headline_only(self):
        self.assertIn("FinancialJuice — NO", self.note)
        self.assertIn("personal-use licence only", self.note)
        self.assertIn("no article body", self.note)

    @staticmethod
    def _haystack(source):
        # Every string value in the entry, not just id/family/
        # host/feed_url (Data's noted-only guard-haystack nit
        # on #352/#355, folded in here): a banned source named
        # in notes/outlet fields is still a leak to supersede
        # the record for, not drift past the guard.
        return " ".join(
            value for value in source.values()
            if isinstance(value, str))

    def test_none_of_the_three_in_registry(self):
        with open(REGISTRY_PATH, encoding="utf-8") as fh:
            registry = json.load(fh)
        for source in registry["sources"]:
            haystack = self._haystack(source)
            for banned in ("gdelt", "financialjuice"):
                self.assertNotIn(
                    banned, haystack.lower(),
                    "%s leaked into registry source %s; supersede "
                    "docs/tier1-body-verification.md first"
                    % (banned, source.get("id")))

    def test_readme_points_at_record(self):
        with open(README_PATH, encoding="utf-8") as fh:
            readme = fh.read()
        self.assertIn("docs/tier1-body-verification.md", readme)

    def test_qa_slice_business_insider_body_yes_terms_no(self):
        self.assertIn(
            "Business Insider — BODY YES, TERMS NO", self.note)
        self.assertIn("`feeds.businessinsider.com/custom/all`",
                      self.note)
        # The terms bar, not just the body verdict, is pinned:
        # section 9 robot monitoring + AI use, and no shadow
        # measurement (itself automated monitoring) without a
        # Ben ruling or written permission.
        self.assertIn("monitor, scrape, index, or otherwise copy",
                      self.note)
        self.assertIn("retrieval-augmented generation", self.note)
        self.assertIn("Ben explicitly rules", self.note)
        self.assertIn("written\n  permission", self.note)
        # Superseded Dec 29, 2026 by Ben's recorded ruling:
        # shadow enablement only, storage still his gate.
        self.assertIn("Ben ruling (Dec 29, 2026", self.note)
        self.assertIn("ts 1798563188.005529", self.note)
        self.assertIn("`business-insider-all`", self.note)
        self.assertIn("storage\n  acceptance for any write "
                      "dispatch remains Ben's separate",
                      self.note)

    def test_qa_slice_edgar_4_13d_conditional_on_existing_route(self):
        self.assertIn("EDGAR Form 4 / 13D — YES, conditional",
                      self.note)
        self.assertIn("declared contact is load-bearing", self.note)

    def test_qa_slice_negative_verdicts(self):
        for heading in ("Motley Fool — BODY YES, DISCOVERY NO",
                        "Zacks — NO", "Investor's Business Daily — NO",
                        "CNN — NO as a source", "Forbes — NO",
                        "Company IR feeds — CONDITIONAL"):
            self.assertIn(heading, self.note)
        self.assertIn("`User-agent: *` /\n  `Disallow: /`", self.note)
        self.assertIn("lastBuildDate` Aug 22, 2024", self.note)

    def test_qa_slice_none_registered_edgar_forms_pinned(self):
        # Business Insider is the one superseded verdict: Ben's
        # Dec 29 ruling is recorded in the note and the source
        # is registered shadow; the rest stay banned.
        with open(REGISTRY_PATH, encoding="utf-8") as fh:
            registry = json.load(fh)
        edgar_ids = []
        for source in registry["sources"]:
            haystack = self._haystack(source)
            for banned in ("fool", "zacks", "investors.com", "cnn",
                           "forbes"):
                self.assertNotIn(
                    banned, haystack.lower(),
                    "%s leaked into registry source %s; supersede "
                    "docs/tier1-body-verification.md first"
                    % (banned, source.get("id")))
            if "edgar" in str(source.get("id", "")).lower():
                edgar_ids.append(source.get("id"))
        self.assertEqual(sorted(edgar_ids),
                         ["edgar-6k", "edgar-8k"])


    def test_finnhub_shadow_record(self):
        # Dec 29, 2026 shadow slice: summary-depth payload,
        # bodies via publisher, personal-use terms reading,
        # storage still Ben's gate.
        self.assertIn(
            "Finnhub — SUMMARY YES, BODY VIA PUBLISHER", self.note)
        self.assertIn("`finnhub-general`", self.note)
        self.assertIn("body_source=finnhub-summary", self.note)


if __name__ == "__main__":
    unittest.main()
