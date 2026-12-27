"""Guard tests for the Phase 3 canary/switch runbook (item 1,
amended Dec 23 2026 with Primary's rulings on Data's section-6
answers and Data's five canary/switch nits, #prs
ts 1798060023.558409; second amendment round on Data's #297
review, #prs ts 1798076989.988399, QA concurring, Primary hold
ts 1798077935.562609).

Primary's ruling, Dec 23 2026 (#pipeline, ahead of the runbook
itself): the runbook draft is prep only — no writes, no
enablement — and must carry throttle rate per source/host as a
precondition, propose the streak / all-sources-throttled
escalation threshold plus where that state lives, cite Data's
item-2 packet in Drive, and state Data's two #294 nits correctly
(manifest has no top-level records count; a slow-source 503 is
throttled_skip after one attempt, not bounded retries).

The runbook-content tests pin the draft says that; the two
behaviour tests pin the facts it states about the code, so the
runbook cannot drift from what the code actually does.
"""
import copy
import os
import re
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest.cadence import seed_entry  # noqa: E402
from pipeline.ingest.fetcher import Transport  # noqa: E402
from pipeline.ingest.run import run_ingest  # noqa: E402
from pipeline.mock_r2 import MockR2  # noqa: E402
from pipeline.tests.helpers import google_only_registry  # noqa: E402

PIPELINE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUNBOOK_PATH = os.path.join(
    PIPELINE_DIR, "docs", "phase3-canary-switch-runbook.md")
FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "fixtures")
NOW = datetime(2026, 12, 23, 19, 4, 33, tzinfo=timezone.utc)
SOURCE_ID = "google-news-earnings-guidance"
PACKET_URL = ("https://docs.google.com/document/d/"
              "1BwgxCclaIZ8BuclRfW2JHwo6qeLKR7gA/edit")


def read_fixture(name):
    with open(os.path.join(FIXTURES, name), "rb") as fh:
        return fh.read()


class StatusTransport(Transport):
    def __init__(self, status=200):
        self.status = status
        self.calls = []

    def get(self, url, headers, timeout):
        self.calls.append(url)
        if self.status == 200:
            return 200, {}, read_fixture("google-news-basic.xml")
        return self.status, {}, b""


def run(transport, registry=None, **kwargs):
    kwargs.setdefault("store", MockR2())
    kwargs.setdefault("now", NOW)
    kwargs.setdefault("run_id", "phase3-runbook-test")
    kwargs.setdefault("sleep", lambda seconds: None)
    return run_ingest(registry=registry or google_only_registry(),
                      transport=transport, **kwargs)


def slow_registry(interval_minutes=1440):
    registry = google_only_registry()
    for entry in registry["sources"]:
        if entry["id"] == SOURCE_ID:
            entry["poll_interval_minutes"] = interval_minutes
    return registry


class Phase3RunbookTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(RUNBOOK_PATH, encoding="utf-8") as fh:
            cls.runbook = fh.read()

    def test_runbook_is_ruled_prep_only(self):
        self.assertIn("ruled Dec 23, 2026", self.runbook)
        self.assertIn("states them as ruled, not proposed",
                      self.runbook)
        self.assertIn("Prep only", self.runbook)
        self.assertIn("Nothing here enables, schedules, registers, "
                      "or writes anything", self.runbook)
        self.assertIn("Ben's explicit\ngo-ahead", self.runbook)

    def test_runbook_cites_item2_packet(self):
        self.assertIn("Dormant-source re-verification\n"
                      "evidence packet", self.runbook)
        self.assertIn(PACKET_URL, self.runbook)
        self.assertIn("2026-12-23 (Data)", self.runbook)

    def test_runbook_carries_throttle_preconditions(self):
        # Throttle rate per source/host as a precondition.
        self.assertIn("Throttle rate per source/host", self.runbook)
        self.assertIn("throttled_sources", self.runbook)
        # Data's denominator (adopted by Primary Dec 23): cadence
        # skips excluded from numerator and denominator.
        self.assertIn("throttled fetched ticks", self.runbook)
        self.assertIn("Cadence\nskips are excluded from both "
                      "numerator and denominator", self.runbook)
        # Streak / all-sources-throttled escalation threshold +
        # where that state lives.
        self.assertIn("Streak", self.runbook)
        self.assertIn("all-sources-throttled", self.runbook)
        self.assertIn("there is no\ndurable cross-run store today",
                      self.runbook)
        self.assertIn("latest manifest", self.runbook)

    def test_runbook_states_data_nits_correctly(self):
        # Nit 1: manifest has no top-level records; per-source sum.
        self.assertIn("manifest has no top-level `records` count",
                      self.runbook)
        self.assertIn("per-source sum", self.runbook)
        # Nit 2: slow-source 503 after one attempt, not retries.
        self.assertIn("slow-source 503 is `throttled_skip` after "
                      "ONE attempt", self.runbook)
        self.assertIn("max_attempts=1", self.runbook)

    def test_runbook_carries_switch_plan_flags(self):
        self.assertIn("EDGAR first", self.runbook)
        self.assertIn("Alpaca News second", self.runbook)
        self.assertIn("Google last", self.runbook)
        self.assertIn("poll_interval_minutes >= 60", self.runbook)
        self.assertIn("shadow fetch from the Actions runner",
                      self.runbook)
        self.assertIn("user_agent_contact", self.runbook)


    # --- Dec 23 amendment (Primary rulings + Data's five nits) ---

    def test_amendment_fetched_tick_denominator(self):
        self.assertIn("attempted fetches\n= success + throttled "
                      "+ fetch_failed", self.runbook)

    def test_amendment_precanary_evidence_source_named(self):
        # No stored manifests pre-canary: Actions history/reports,
        # operator-reconstructed, recorded in the canary PR.
        self.assertIn("no\nstored manifests before the canary",
                      self.runbook)
        self.assertIn("GitHub Actions run\nhistory and the run "
                      "reports", self.runbook)
        self.assertIn("reconstructed by the operator from the "
                      "**GitHub Actions run", self.runbook)
        self.assertIn("recorded in\nthe canary PR", self.runbook)

    def test_amendment_throttle_threshold_ruled(self):
        # Both bounds (Data nit 3 on #297, Primary ruling): rate
        # AND count; at-most-4 is the full-96 illustration only.
        self.assertIn("**both bounds\napply**", self.runbook)
        self.assertIn("fewer than\n5% of attempted fetches "
                      "**and** on at most 4 attempted",
                      self.runbook)
        self.assertIn("full-96 illustration of the rate\nbound, "
                      "not a substitute for it", self.runbook)
        self.assertIn("40-attempted window with 4 throttled is\n"
                      "10% and fails the rate bound", self.runbook)
        self.assertIn("rising across consecutive windows",
                      self.runbook)

    def test_amendment_all_sources_block_condition(self):
        self.assertIn("only when 2+ families are\n  enabled",
                      self.runbook)
        self.assertIn("or inside an active streak", self.runbook)

    def test_amendment_google_terms_checklist(self):
        self.assertIn("Ben's canary go-ahead must explicitly "
                      "cover the Google\n  terms reading",
                      self.runbook)
        self.assertIn('generic "enable writes" does not cover it',
                      self.runbook)

    def test_amendment_packet_corrections(self):
        self.assertIn("Seeking Alpha\n   is omitted",
                      self.runbook)
        self.assertIn("its feed terms limit\n   use to "
                      "personal/non-commercial", self.runbook)
        self.assertIn("Investing.com's storage/reproduction "
                      "terms are treated\n   like Nasdaq's",
                      self.runbook)
        self.assertIn("shadow-counted\n   for dedupe",
                      self.runbook)
        self.assertIn("pins the exact feed URL", self.runbook)

    def test_amendment_class_b_verification_count(self):
        self.assertIn("expected 3 Class B reads", self.runbook)
        self.assertIn("at most\n   10 Class B reads",
                      self.runbook)

    def test_amendment_canary_object_retention(self):
        self.assertIn("Canary-object retention/expiry (decided "
                      "here", self.runbook)
        self.assertIn("expiry candidate under the\n   14-day "
                      "raw rule once a real expiry job is "
                      "Ben-enabled", self.runbook)
        self.assertIn("normalized batch and manifest are kept "
                      "long", self.runbook)

    def test_amendment_dashboard_read_condition(self):
        self.assertIn("only with the read values and\n  their "
                      "timestamp recorded in the canary PR",
                      self.runbook)
        self.assertIn("otherwise the canary waits for #259",
                      self.runbook)
        self.assertIn("manual Cloudflare dashboard read by\n"
                      "  Ben/Primary — acceptable **only with "
                      "the read values and", self.runbook)

    # --- Second amendment round (Data #297 nits 1, 2, 5) ---

    def test_deferred_items_labelled_deferred(self):
        # Nit 1: Benzinga/Alpaca shadow-count and EDGAR exact URL
        # stated explicitly as deferred to the enablement PR, in
        # both section 3 and section 6.6, with adjacency pinned.
        self.assertRegex(
            self.runbook,
            r"\*\*Deferred to the enablement PR:\*\* pinning "
            r"that exact EDGAR\s+feed URL is deferred to the "
            r"EDGAR enablement PR")
        self.assertRegex(
            self.runbook,
            r"\*\*Deferred to the\s+enablement PR:\*\* the "
            r"Benzinga/Alpaca News overlap\s+shadow-count is "
            r"deferred to the enablement PR")
        self.assertRegex(
            self.runbook,
            r"\*\*Deferred to the enablement PR:\*\* the "
            r"Benzinga/Alpaca\s+overlap shadow-count for dedupe "
            r"is deferred to the\s+enablement PR, and pinning "
            r"the EDGAR exact URL is deferred\s+to the EDGAR "
            r"enablement PR")

    def test_body_reconciled_to_rulings(self):
        # Nit 2: no superseded proposal/undecided/draft language
        # an operator could follow instead of section 6. Round 3
        # (Data nit a on @537af6c): the same stale list is scanned
        # against pipeline/README.md too -- the README runbook
        # label escaped round 2 because only the runbook was
        # scanned.
        with open(os.path.join(PIPELINE_DIR, "README.md"),
                  encoding="utf-8") as fh:
            readme = fh.read()
        # The exact deletion-state identifier is current
        # vocabulary, not stale undecided-item language. Pin both
        # directions: the identifier passes, bare phrasing fails.
        def has_bare_undecided(text):
            # Maximize-passes ruled terms (pool_undecided,
            # undecided buckets) are current vocabulary, like
            # body_expired_undecided; bare stale usage is not.
            for ruled in ("body_expired_undecided",
                          "pool_undecided", "pool-undecided",
                          "undecided buckets",
                          "undecided IDs"):
                text = text.replace(ruled, "")
            return "undecided" in text

        self.assertFalse(has_bare_undecided(
            "expired bodies are body_expired_undecided"))
        self.assertTrue(has_bare_undecided(
            "the undecided item remains open"))
        self.assertFalse(has_bare_undecided(self.runbook))
        self.assertFalse(has_bare_undecided(readme))
        self.assertIn("body_expired_undecided", readme)
        for stale in ("draft for Data review",
                      "not settled", "Proposal, for Data review",
                      "proposals for the canary PR to ratify",
                      "decisions, not settled calls",
                      "proposed enablement order",
                      "Canary run procedure (proposed)",
                      "Until that wiring exists and is ruled on"):
            self.assertNotIn(stale, self.runbook, stale)
            self.assertNotIn(stale, readme, stale)
        self.assertIn("and switch runbook, ruled Dec 23, 2026",
                      readme)
        # Round 3 (Data nit c): section 4 is a numbered list with
        # no 4.1/4.4 subsections; cross-refs name items instead.
        self.assertNotIn("§4.4", self.runbook)
        self.assertNotIn("§4.1", self.runbook)
        self.assertIn("batches it names (§4\nitems 1 and 4)",
                      self.runbook)
        self.assertIn("keep the per-source sum; no top-level "
                      "`records` field is\n  added",
                      self.runbook)
        self.assertIn("Ruled home, mirroring the cadence-state",
                      self.runbook)
        self.assertIn("## 3. Switch plan: ruled enablement order",
                      self.runbook)

    def test_class_b_wording_aligned(self):
        # Nit 5: expected-3 Class B reads everywhere; retry scope
        # stated; no "one necessary read" left beside it.
        self.assertNotIn("one\nnecessary read", self.runbook)
        self.assertNotIn("Verification (one necessary read)",
                         self.runbook)
        self.assertIn("expected 3 Class B reads through the read "
                      "Worker", self.runbook)
        self.assertIn("one\n   retry of any single one of the "
                      "expected 3 reads fits", self.runbook)
        self.assertIn("at most 10 Class B reads in total",
                      self.runbook)

    def test_readme_sequence_runbook_amendment_first(self):
        # Data nit 1 on PR #296: README must not encode the
        # superseded "scraper core next" order.
        with open(os.path.join(PIPELINE_DIR, "README.md"),
                  encoding="utf-8") as fh:
            readme = fh.read()
        self.assertIn("the Phase 3 runbook amendment first, then "
                      "the\n  parser/scraper core", readme)
        self.assertNotIn("one PR each: scraper core", readme)

    def test_manifest_has_no_top_level_records(self):
        # Data nit 1, behaviourally: the report carries a
        # top-level records count; the manifest does not, and the
        # per-source sum in the manifest equals the report total.
        report = run(StatusTransport(status=200))
        self.assertEqual(report["outcome"], "success")
        self.assertGreater(report["records"], 0)
        manifest = report["manifest"]
        self.assertNotIn("records", manifest)
        per_source = sum(src.get("records", 0)
                         for src in manifest["sources"])
        self.assertEqual(per_source, report["records"])

    def test_slow_source_503_throttled_skip_after_one_attempt(self):
        # Data nit 2, behaviourally: a slow source (interval > 15)
        # gets max_attempts=1, so a 503 is throttled_skip after
        # exactly one transport attempt — not bounded retries.
        transport = StatusTransport(status=503)
        state = {SOURCE_ID: seed_entry(NOW)}
        report = run(transport, registry=slow_registry(),
                     cadence_state=state)
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(report["reason"], "throttled")
        source = report["sources"][0]
        self.assertTrue(source["throttled_skip"])
        self.assertEqual(source["throttle_reason"], "http_503")
        self.assertEqual(len(transport.calls), 1)


if __name__ == "__main__":
    unittest.main()
