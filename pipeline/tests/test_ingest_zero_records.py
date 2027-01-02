"""zero_records degraded surfacing (Finnhub silent zeros,
Jan 1, 2027: 05:30/17:00/20:00/21:15 MST ticks fetched
success with items_seen=0, records_contributed=0 and no
degraded/failed/throttled entry, neighbours at 100 -- QA
#pipeline ts 1798849634.852429, 1798860476.162029,
1798864072.647969; Primary queue ts 1798866425.795949).

A fetched-ok source that saw no items at all is named
degraded with status zero_records and the usual
delta_vs_last_successful, in report and manifest, with a
top-level zero_record_sources list. The tick outcome stays
success (surfacing, not a failure), and a zero tick never
becomes the last_successful comparator, so consecutive
zeros still compare against the last non-zero success.
"""
import os
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest.fetcher import Transport  # noqa: E402
from pipeline.ingest.manifest_delta import (  # noqa: E402
    degraded_sources as build_degraded,
    source_records as build_source_records)
from pipeline.ingest.run import run_ingest  # noqa: E402
from pipeline.ingest.step_summary import (  # noqa: E402
    render_summary)
from pipeline.mock_r2 import MockR2  # noqa: E402
from pipeline.tests.helpers import google_only_registry  # noqa: E402

NOW = datetime(2027, 1, 2, 4, 15, 0, tzinfo=timezone.utc)
GOOGLE = "google-news-earnings-guidance"
EMPTY_RSS = (b'<?xml version="1.0" encoding="UTF-8"?>'
             b'<rss version="2.0"><channel>'
             b"<title>empty</title></channel></rss>")


def zero_entry(**overrides):
    entry = {"source": "finnhub-general", "records": 0,
             "items_seen": 0, "attempt_outcome": "success",
             "zero_records": True}
    entry.update(overrides)
    return entry


def prior_with(records=100):
    return {
        "run_id": "prior-clean",
        "started_at": "2027-01-02T04:00:00Z",
        "source_records": [{
            "source": "finnhub-general",
            "records_contributed": records,
            "attempt_outcome": "success",
            "last_successful_records": records,
            "last_successful_run_id": "prior-clean",
            "last_successful_tick": "2027-01-02T04:00:00Z"}],
        "degraded_sources": [],
    }


class ZeroRecordsUnitTestCase(unittest.TestCase):
    def test_silent_zero_named_degraded_with_delta(self):
        [entry] = build_degraded(
            [zero_entry()], prior_with(100), "ok")
        self.assertEqual(entry["source"], "finnhub-general")
        self.assertEqual(entry["status"], "zero_records")
        self.assertEqual(entry["reason"], "zero_records")
        self.assertEqual(entry["records_contributed"], 0)
        self.assertEqual(entry["items_seen"], 0)
        self.assertEqual(entry["last_successful_records"], 100)
        self.assertEqual(entry["delta_vs_last_successful"], -100)
        self.assertEqual(entry["comparator_status"], "ok")

    def test_consecutive_zero_comparator_not_poisoned(self):
        # Tick 1 zero: source_records carries the prior 100,
        # never itself as last_successful=0.
        [record] = build_source_records(
            [zero_entry()], prior_with(100),
            run_id="zero-1", tick="2027-01-02T04:15:00Z")
        self.assertEqual(record["records_contributed"], 0)
        self.assertEqual(record["last_successful_records"], 100)
        self.assertEqual(record["last_successful_run_id"],
                         "prior-clean")
        # Tick 2 zero against tick 1's manifest shape (degraded
        # entry + source_records): delta still vs 100.
        prior = prior_with(100)
        prior["source_records"] = [record]
        prior["degraded_sources"] = build_degraded(
            [zero_entry()], prior_with(100), "ok")
        [entry] = build_degraded([zero_entry()], prior, "ok")
        self.assertEqual(entry["status"], "zero_records")
        self.assertEqual(entry["last_successful_records"], 100)
        self.assertEqual(entry["delta_vs_last_successful"], -100)

    def test_no_prior_still_named_null_delta(self):
        [entry] = build_degraded(
            [zero_entry()], None, "no_prior_manifest")
        self.assertEqual(entry["status"], "zero_records")
        self.assertIsNone(entry["last_successful_records"])
        self.assertIsNone(entry["delta_vs_last_successful"])
        self.assertEqual(entry["comparator_status"],
                         "unknown:no_prior_manifest")

    def test_explained_zeroes_not_flagged(self):
        cases = [
            # Conditional GET: unchanged feed, legitimately 0.
            zero_entry(attempt_outcome="not_modified",
                       zero_records=False),
            # Items seen but all dropped/deduped: the source
            # entry's own counters explain the zero.
            zero_entry(items_seen=12, zero_records=False),
            # Non-zero success.
            zero_entry(records=100, items_seen=100,
                       zero_records=False),
            # Cadence skip is not a fetch.
            zero_entry(attempt_outcome="not_due_tick_phase",
                       zero_records=False),
        ]
        for case in cases:
            self.assertEqual(
                build_degraded([case], prior_with(100), "ok"),
                [], case)


class EmptyFeedTransport(Transport):
    def get(self, url, headers, timeout):
        return 200, {}, EMPTY_RSS


class ZeroRecordsRunTestCase(unittest.TestCase):
    def test_empty_feed_tick_green_but_named(self):
        report = run_ingest(
            registry=google_only_registry(),
            transport=EmptyFeedTransport(), store=MockR2(),
            now=NOW, run_id="zero-test",
            sleep=lambda seconds: None)
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(report["zero_record_sources"], [GOOGLE])
        [source] = report["sources"]
        self.assertEqual(source["attempt_outcome"], "success")
        self.assertIs(source["zero_records"], True)
        [entry] = report["degraded_sources"]
        self.assertEqual(entry["status"], "zero_records")
        manifest = report["manifest"]
        self.assertEqual(manifest["zero_record_sources"],
                         [GOOGLE])
        self.assertEqual(manifest["degraded_sources"],
                         report["degraded_sources"])
        [record] = manifest["source_records"]
        self.assertEqual(record["records_contributed"], 0)
        # No prior success recorded: explicit null, never a
        # self-stamped 0 comparator.
        self.assertIsNone(record["last_successful_records"])

    def test_step_summary_names_zero_record_sources(self):
        text = render_summary({
            "outcome": "success", "run_id": "zero-test",
            "zero_record_sources": ["finnhub-general"]}, "Ingest")
        self.assertIn("zero_record_sources", text)
        self.assertIn("finnhub-general", text)
        self.assertIn("degraded:", text)


if __name__ == "__main__":
    unittest.main()
