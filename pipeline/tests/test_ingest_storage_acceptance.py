"""Storage acceptance is machine-readable and fail-closed.

Primary queue #pipeline ts 1798672093.592329 (Dec 30, 2026):
acceptance lived only in registry-notes prose, so a writes flip
could store a source Ben never accepted if the operator missed
a note. The registry now carries storage_accepted per source
(true only where Ben's Dec 29, 2026 ruling covers it, #pipeline
ts 1798580652.779559), dry-run/shadow is unchanged, and write
mode excludes unaccepted enabled sources counted -- or refuses
outright when none is accepted.
"""
import copy
import os
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest.registry import (  # noqa: E402
    RegistryError, enabled_sources, load_registry,
    storage_accepted, validate_registry)
from pipeline.ingest.run import run_ingest  # noqa: E402
from pipeline.mock_r2 import MockR2  # noqa: E402
from pipeline.tests.e2e_harness import (  # noqa: E402
    FAKE_ENV, FakeStore, FixtureFeedTransport)
from pipeline.tests.helpers import google_only_registry  # noqa: E402

NOW = datetime(2026, 12, 30, 15, 0, tzinfo=timezone.utc)

# Dec 29, 2026 ruling scope among the enabled set: current
# sources at the ruling plus Finnhub (Yahoo/Nasdaq covered too
# but disabled). Dec 30, 2026 ruling relayed by Primary
# (#pipeline ts 1798683984.543869) additionally accepts the
# five sources below after finnhub-general; Ben's
# clarification relayed by Primary (#pipeline ts
# 1798688393.786869) confirms Fed is the fifth and BBC
# stays disabled pending probe, so no enabled source is
# unaccepted.
ENABLED_ACCEPTED = [
    "google-news-earnings-guidance", "edgar-8k", "edgar-6k",
    "alpaca-news", "cnbc-finance", "benzinga-top-stories",
    "business-insider-all", "finnhub-general",
    "federal-reserve-press-releases", "oilprice-main",
    "thestreet-full", "zero-hedge-feed", "cnbc-top-news",
    "bbc-business",
]
ENABLED_NOT_ACCEPTED = []


def two_google_registry():
    """Earnings (accepted) + M&A query (not accepted) enabled."""
    registry = google_only_registry()
    for source in registry["sources"]:
        if source["id"] == "google-news-ma":
            source["enabled"] = True
    return registry


class RegistryInventoryTestCase(unittest.TestCase):
    def test_shipped_enabled_inventory(self):
        enabled = enabled_sources(load_registry())
        self.assertEqual(
            [s["id"] for s in enabled if storage_accepted(s)],
            ENABLED_ACCEPTED)
        self.assertEqual(
            [s["id"] for s in enabled
             if not storage_accepted(s)],
            ENABLED_NOT_ACCEPTED)

    def test_every_shipped_source_states_the_flag(self):
        for source in load_registry()["sources"]:
            self.assertIsInstance(
                source.get("storage_accepted"), bool, source["id"])

    def test_absent_flag_is_not_accepted(self):
        self.assertFalse(storage_accepted({"id": "x"}))
        self.assertFalse(storage_accepted(
            {"id": "x", "storage_accepted": False}))
        self.assertTrue(storage_accepted(
            {"id": "x", "storage_accepted": True}))

    def test_non_bool_flag_never_validates(self):
        for bad in ("true", 1, 0, None):
            registry = copy.deepcopy(load_registry())
            registry["sources"][0]["storage_accepted"] = bad
            with self.assertRaises(RegistryError):
                validate_registry(registry)


class WriteGuardTestCase(unittest.TestCase):
    def test_dry_run_fetches_unaccepted_unchanged(self):
        transport = FixtureFeedTransport("google-news-basic.xml")
        report = run_ingest(
            registry=two_google_registry(), transport=transport,
            store=MockR2(), now=NOW, run_id="storage-dry",
            sleep=lambda seconds: None)
        self.assertEqual(report["outcome"], "success", report)
        self.assertEqual(len(transport.calls), 2)
        self.assertEqual(report["storage_excluded_sources"], [])
        self.assertEqual(report["storage_excluded_count"], 0)
        self.assertEqual(
            report["manifest"]["storage_excluded_sources"], [])

    def test_write_mode_excludes_unaccepted_counted(self):
        fake = FakeStore(NOW)
        transport = FixtureFeedTransport("google-news-basic.xml")
        report = run_ingest(
            registry=two_google_registry(), transport=transport,
            now=NOW, run_id="storage-write", mode="write",
            writes_enabled=True, environ=dict(FAKE_ENV),
            r2_transport=fake.transport,
            r2_clock=lambda: fake.now,
            sleep=lambda seconds: None)
        self.assertEqual(report["outcome"], "success", report)
        # Only the accepted source was fetched/stored.
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(report["records"], 3)
        self.assertEqual(report["storage_excluded_sources"],
                         ["google-news-ma"])
        self.assertEqual(report["storage_excluded_count"], 1)
        self.assertEqual(
            report["manifest"]["storage_excluded_sources"],
            ["google-news-ma"])
        excluded = [s for s in report["sources"]
                    if s["source"] == "google-news-ma"][0]
        self.assertTrue(excluded["skipped_storage_not_accepted"])
        self.assertEqual(excluded["attempt_outcome"],
                         "skipped_storage_not_accepted")
        self.assertEqual(excluded["records"], 0)
        self.assertEqual(excluded["record_ids"], [])

    def test_write_mode_refuses_when_none_accepted(self):
        registry = google_only_registry()
        for source in registry["sources"]:
            source.pop("storage_accepted", None)
        fake = FakeStore(NOW)
        transport = FixtureFeedTransport("google-news-basic.xml")
        report = run_ingest(
            registry=registry, transport=transport,
            now=NOW, run_id="storage-refuse", mode="write",
            writes_enabled=True, environ=dict(FAKE_ENV),
            r2_transport=fake.transport,
            r2_clock=lambda: fake.now,
            sleep=lambda seconds: None)
        self.assertEqual(report["outcome"], "failed", report)
        self.assertEqual(report["reason"], "storage_not_accepted")
        self.assertEqual(report["writes_attempted"], 0)
        self.assertEqual(transport.calls, [])
        self.assertEqual(fake.keys(), [])


if __name__ == "__main__":
    unittest.main()
