"""Throttled-source handling (Primary ruling, Dec 23 2026).

Google News throttled the single enabled feed on Dec 23 (HTTP 503
then 429 on the 08:45/09:00 MST ticks, 09:45 again, recovery
between), and each throttled tick exited red as fetch_failed.
Ruling: throttling is a named, counted non-failure outcome
(throttled_skip, http_429/http_503 preserved), the tick exits
green and other sources continue, 429 is never retried in-run
(503 keeps its bounded retries first), and genuine failures
(non-throttle HTTP, parse, write) still fail the run. No streak
escalation yet: there is no durable cross-run state while R2
writes are dormant, and the Phase 3 runbook owns that threshold.
"""
import copy
import os
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest.fetcher import Transport  # noqa: E402
from pipeline.ingest.run import run_ingest  # noqa: E402
from pipeline.mock_r2 import MockR2  # noqa: E402
from pipeline.tests.helpers import google_only_registry  # noqa: E402

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "fixtures")
NOW = datetime(2026, 12, 23, 17, 4, 33, tzinfo=timezone.utc)


def read_fixture(name):
    with open(os.path.join(FIXTURES, name), "rb") as fh:
        return fh.read()


class StatusTransport(Transport):
    """One status (or per-URL-substring statuses) for every fetch."""

    def __init__(self, status=200, by_substring=None):
        self.status = status
        self.by_substring = by_substring or {}
        self.calls = []

    def get(self, url, headers, timeout):
        self.calls.append(url)
        status = self.status
        for needle, code in self.by_substring.items():
            if needle in url:
                status = code
        if status == 200:
            return 200, {}, read_fixture("google-news-basic.xml")
        return status, {}, b""


def run(transport, registry=None, **kwargs):
    kwargs.setdefault("store", MockR2())
    kwargs.setdefault("now", NOW)
    kwargs.setdefault("run_id", "throttle-test")
    kwargs.setdefault("sleep", lambda seconds: None)
    return run_ingest(registry=registry or google_only_registry(),
                      transport=transport, **kwargs)


def two_source_registry():
    registry = google_only_registry()
    for source in registry["sources"]:
        if source["id"] == "google-news-ma":
            source["enabled"] = True
    return registry


class ThrottledSkipTestCase(unittest.TestCase):
    def test_429_is_throttled_skip_not_failure(self):
        transport = StatusTransport(status=429)
        report = run(transport)
        self.assertEqual(report["outcome"], "success")
        # One enabled source, throttled: records=0 reason=throttled,
        # never success-with-records.
        self.assertEqual(report["records"], 0)
        self.assertEqual(report["reason"], "throttled")
        self.assertEqual(report["throttled_sources"],
                         ["google-news-earnings-guidance"])
        self.assertEqual(report["failures"], [])
        self.assertEqual(report["writes_attempted"], 0)
        source = report["sources"][0]
        self.assertTrue(source["throttled_skip"])
        self.assertEqual(source["throttle_reason"], "http_429")
        self.assertEqual(source["records"], 0)
        # No 429 retry: exactly one transport attempt.
        self.assertEqual(len(transport.calls), 1)
        # Counted in the manifest too, same outcome/reason.
        manifest = report["manifest"]
        self.assertEqual(manifest["outcome"], "success")
        self.assertEqual(manifest["reason"], "throttled")
        self.assertEqual(manifest["throttled_sources"],
                         ["google-news-earnings-guidance"])
        self.assertTrue(manifest["sources"][0]["throttled_skip"])

    def test_503_retries_then_throttled_skip(self):
        transport = StatusTransport(status=503)
        report = run(transport)
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(report["records"], 0)
        self.assertEqual(report["reason"], "throttled")
        source = report["sources"][0]
        self.assertTrue(source["throttled_skip"])
        self.assertEqual(source["throttle_reason"], "http_503")
        # 503 keeps the existing bounded retries before skipping.
        self.assertEqual(len(transport.calls), 3)

    def test_throttled_plus_success_is_green_with_records(self):
        transport = StatusTransport(
            by_substring={"earnings": 429})
        report = run(transport, registry=two_source_registry())
        self.assertEqual(report["outcome"], "success")
        self.assertIsNone(report["reason"])
        self.assertGreater(report["records"], 0)
        self.assertEqual(report["throttled_sources"],
                         ["google-news-earnings-guidance"])
        by_id = {s["source"]: s for s in report["sources"]}
        self.assertTrue(
            by_id["google-news-earnings-guidance"]["throttled_skip"])
        self.assertGreater(by_id["google-news-ma"]["records"], 0)
        self.assertEqual(report["manifest"]["throttled_sources"],
                         ["google-news-earnings-guidance"])

    def test_throttled_plus_real_failure_still_red(self):
        transport = StatusTransport(
            by_substring={"earnings": 429, "merger": 404})
        report = run(transport, registry=two_source_registry())
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"], "http_404")
        self.assertEqual(report["throttled_sources"],
                         ["google-news-earnings-guidance"])
        self.assertEqual([f["reason"] for f in report["failures"]],
                         ["http_404"])

    def test_non_throttle_http_still_fails_with_reason_preserved(self):
        for status in (400, 401, 403, 404, 500):
            with self.subTest(status=status):
                report = run(StatusTransport(status=status))
                self.assertEqual(report["outcome"], "failed")
                self.assertEqual(report["reason"], "http_%d" % status)
                self.assertEqual(report["throttled_sources"], [])


if __name__ == "__main__":
    unittest.main()
