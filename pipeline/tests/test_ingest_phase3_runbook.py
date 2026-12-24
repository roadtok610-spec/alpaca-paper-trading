"""Guard tests for the Phase 3 canary/switch runbook (item 1,
amended Dec 23 2026 with Primary's rulings on Data's section-6
answers and Data's five canary/switch nits, #prs
ts 1798060023.558409).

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
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest.cadence import seed_entry  # noqa: E402
from pipeline.ingest.fetcher import Transport  # noqa: E402
from pipeline.ingest.registry import load_registry  # noqa: E402
from pipeline.ingest.run import run_ingest  # noqa: E402
from pipeline.mock_r2 import MockR2  # noqa: E402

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
    return run_ingest(registry=registry or load_registry(),
                      transport=transport, **kwargs)


def slow_registry(interval_minutes=1440):
    registry = load_registry()
    for entry in registry["sources"]:
        if entry["id"] == SOURCE_ID:
            entry["poll_interval_minutes"] = interval_minutes
    return registry


class Phase3RunbookTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(RUNBOOK_PATH, encoding="utf-8") as fh:
            cls.runbook = fh.read()

    def test_runbook_is_draft_prep_only(self):
        self.assertIn("draft for Data review and Primary ruling",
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
        self.assertIn("skips are excluded from both numerator "
                      "and denominator", self.runbook)
        # Streak / all-sources-throttled escalation threshold +
        # where that state lives.
        self.assertIn("Streak", self.runbook)
        self.assertIn("all-sources-throttled", self.runbook)
        self.assertIn("no durable cross-run store", self.runbook)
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
        self.assertIn("operator", self.runbook)

    def test_amendment_throttle_threshold_ruled(self):
        self.assertIn("at most 4 of 96 attempted fetches",
                      self.runbook)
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
        self.assertIn("personal/non-commercial", self.runbook)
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
        self.assertIn("14-day raw rule", self.runbook)
        self.assertIn("normalized batch and manifest are kept "
                      "long", self.runbook)

    def test_amendment_dashboard_read_condition(self):
        self.assertIn("only with the read values and\n  their "
                      "timestamp recorded in the canary PR",
                      self.runbook)
        self.assertIn("otherwise the canary waits for #259",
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
