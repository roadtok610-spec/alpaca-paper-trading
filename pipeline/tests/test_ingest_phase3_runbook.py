"""Guard tests for the Phase 3 canary/switch runbook (item 1).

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
        self.assertIn("Cadence skips are excluded from both "
                      "numerator and denominator", self.runbook)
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
