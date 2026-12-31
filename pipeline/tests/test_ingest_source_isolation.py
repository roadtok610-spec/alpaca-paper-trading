"""Per-source failure isolation (Ben Dec 30, 2026, via Data
#pipeline ts 1798697041.816579; Primary assignment ts
1798697154.052549).

The 22:15 MST Dec 30 tick (run 52907222374) aborted whole-tick on
one source's feed_parse_error ("feed root is 'h1'") before the
remaining sources fetched, and failures[] carried no source field,
so the culprit could not be named from the run log. Contract now:
a fetch/parse failure is isolated to its source -- a counted,
named source_failed entry, the source id in top-level failures[]
and failed_sources (report + manifest) -- and the tick continues
with surviving sources. It fails closed only when no enabled
source fetched successfully (all-fail: no batches, no manifest,
outcome failed), preserving the single-source broken-feed
behaviour. Auth containment (dry-run) and auth fail-closed
(write mode) are unchanged; throttled_skip is unchanged.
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
NOW = datetime(2026, 12, 31, 5, 15, 0, tzinfo=timezone.utc)
# The Dec 30 22:15 shape: an HTML error page where a feed was
# expected (run log detail: "feed root is 'h1'").
H1_PAGE = b"<html><body><h1>Service unavailable</h1></body></html>"


def read_fixture(name):
    with open(os.path.join(FIXTURES, name), "rb") as fh:
        return fh.read()


def two_source_registry():
    """Earnings (healthy) + M&A, broken source first in order so
    continuation past the failure is what the tests prove."""
    registry = google_only_registry()
    for source in registry["sources"]:
        if source["id"] == "google-news-ma":
            source["enabled"] = True
    registry["sources"].sort(
        key=lambda s: 0 if s["id"] == "google-news-ma" else 1)
    return registry


class RoutingTransport(Transport):
    """M&A query gets the configured failure; earnings is healthy."""

    def __init__(self, ma_status=200, ma_body=H1_PAGE,
                 earnings_body=None):
        self.ma_status = ma_status
        self.ma_body = ma_body
        self.earnings_body = (
            read_fixture("google-news-basic.xml")
            if earnings_body is None else earnings_body)
        self.calls = []

    def get(self, url, headers, timeout):
        self.calls.append(url)
        if "merger" in url:
            return self.ma_status, {}, self.ma_body
        return 200, {}, self.earnings_body


def run(transport, registry=None):
    return run_ingest(
        registry=registry or two_source_registry(),
        transport=transport, store=MockR2(), now=NOW,
        run_id="isolation-1", sleep=lambda seconds: None)


class SourceIsolationTestCase(unittest.TestCase):
    def test_parse_failure_isolated_healthy_source_proceeds(self):
        report = run(RoutingTransport())
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(report["failed_sources"],
                         ["google-news-ma"])
        self.assertEqual(report["manifest"]["failed_sources"],
                         ["google-news-ma"])
        by_id = {s["source"]: s for s in report["sources"]}
        broken = by_id["google-news-ma"]
        self.assertTrue(broken["source_failed"])
        self.assertEqual(broken["failure_reason"],
                         "feed_parse_error")
        self.assertEqual(broken["attempt_outcome"],
                         "feed_parse_error")
        self.assertEqual(broken["records"], 0)
        healthy = by_id["google-news-earnings-guidance"]
        self.assertEqual(healthy["records"], 3)
        self.assertEqual(report["records"], 3)
        # Named in top-level failures[] with the source id, so the
        # run log alone identifies the culprit (the Dec 30 gap).
        named = [f for f in report["failures"]
                 if f.get("source") == "google-news-ma"]
        self.assertEqual(len(named), 1)
        self.assertEqual(named[0]["reason"], "feed_parse_error")
        # Surviving records still batch + manifest.
        self.assertEqual([o["layer"] for o in report["objects"]],
                         ["raw", "normalized", "manifest"])
        self.assertEqual(report["writes_attempted"], 0)

    def test_fetch_failure_isolated_healthy_source_proceeds(self):
        report = run(RoutingTransport(ma_status=404,
                                      ma_body=b"not found"))
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(report["failed_sources"],
                         ["google-news-ma"])
        by_id = {s["source"]: s for s in report["sources"]}
        self.assertTrue(by_id["google-news-ma"]["source_failed"])
        self.assertEqual(by_id["google-news-ma"]["failure_reason"],
                         "http_404")
        self.assertEqual(
            by_id["google-news-earnings-guidance"]["records"], 3)
        named = [f for f in report["failures"]
                 if f.get("source") == "google-news-ma"]
        self.assertEqual([f["reason"] for f in named], ["http_404"])

    def test_all_sources_fail_fails_closed_no_objects(self):
        report = run(RoutingTransport(earnings_body=H1_PAGE))
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"], "feed_parse_error")
        self.assertEqual(sorted(report["failed_sources"]),
                         ["google-news-earnings-guidance",
                          "google-news-ma"])
        self.assertEqual(report["objects"], [])
        self.assertIsNone(report["manifest"])
        self.assertEqual(report["writes_attempted"], 0)
        self.assertEqual(report["records"], 0)

    def test_healthy_tick_has_no_failed_sources(self):
        registry = google_only_registry()
        report = run(RoutingTransport(), registry=registry)
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(report["failed_sources"], [])
        self.assertEqual(report["manifest"]["failed_sources"], [])


if __name__ == "__main__":
    unittest.main()
