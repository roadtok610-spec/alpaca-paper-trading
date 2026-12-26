"""End-to-end tests for pipeline/ingest/run.py — one dry run.

The run fetches, parses, dedupes, validates, batches, and manifests,
and writes nothing: writes_attempted is always 0 in PR 1.
"""
import copy
import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest.caps import CapCounter  # noqa: E402
from pipeline.ingest.fetcher import FetchError, Transport  # noqa: E402
from pipeline.ingest.registry import feed_url, load_registry  # noqa: E402
from pipeline.ingest.run import apply_observations, run_ingest  # noqa: E402
from pipeline.ingest.rss import parse_rss  # noqa: E402
from pipeline.mock_r2 import MockR2  # noqa: E402
from pipeline.tests.helpers import google_only_registry  # noqa: E402

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "fixtures")
NOW = datetime(2026, 12, 21, 16, 4, 33, tzinfo=timezone.utc)


def read_fixture(name):
    with open(os.path.join(FIXTURES, name), "rb") as fh:
        return fh.read()


class FixtureTransport(Transport):
    """Returns one fixture feed for the enabled Google News query."""

    def __init__(self, fixture_name):
        self.fixture_name = fixture_name
        self.calls = []

    def get(self, url, headers, timeout):
        self.calls.append(url)
        return 200, {}, read_fixture(self.fixture_name)


def registry_with_fixture(fixture_name):
    registry = load_registry()
    return registry


class DryRunTestCase(unittest.TestCase):
    def run_basic(self, **kwargs):
        kwargs.setdefault("registry", google_only_registry())
        kwargs.setdefault("transport",
                          FixtureTransport("google-news-basic.xml"))
        kwargs.setdefault("store", MockR2())
        kwargs.setdefault("now", NOW)
        kwargs.setdefault("run_id", "test-run-1")
        return run_ingest(**kwargs)

    def test_success_dry_run_writes_nothing(self):
        report = self.run_basic()
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(report["writes_attempted"], 0)
        self.assertEqual(report["manifest"]["writes_attempted"], 0)
        self.assertEqual(report["mode"], "dry-run")
        self.assertEqual(report["run_id"], "test-run-1")

    def test_three_records_and_three_would_be_objects(self):
        report = self.run_basic()
        source = report["sources"][0]
        self.assertEqual(source["source"],
                         "google-news-earnings-guidance")
        self.assertEqual(source["family"], "google-news")
        self.assertEqual(source["items_seen"], 3)
        self.assertEqual(source["records"], 3)
        self.assertEqual(source["duplicates"], 0)
        self.assertEqual(source["failures"], [])
        # Raw batch + normalized batch + manifest = 3 would-be objects.
        self.assertEqual(len(report["objects"]), 3)
        layers = [o["layer"] for o in report["objects"]]
        self.assertEqual(layers, ["raw", "normalized", "manifest"])
        keys = [o["key"] for o in report["objects"]]
        self.assertTrue(keys[0].startswith("raw/2026-12-21/test-run-1/"))
        self.assertTrue(keys[1].startswith(
            "normalized/2026-12-21/test-run-1/"))
        self.assertEqual(keys[2],
                         "manifests/20261221T160433Z-test-run-1.json")

    def test_cap_usage_counts_would_be_writes(self):
        report = self.run_basic()
        self.assertEqual(report["cap_usage"]["class_a_attempts"], 3)
        self.assertEqual(report["cap_usage"]["put_attempts"], 3)
        self.assertGreater(report["cap_usage"]["bytes_written"], 0)

    def test_manifest_lists_record_ids_and_hashes(self):
        report = self.run_basic()
        manifest = report["manifest"]
        self.assertEqual(manifest["manifest_version"], "manifest/v1")
        self.assertEqual(manifest["run_id"], "test-run-1")
        self.assertEqual(manifest["outcome"], "success")
        self.assertEqual(len(manifest["sources"][0]["record_ids"]), 3)
        self.assertTrue(all(h.startswith("sha256:")
                            for h in manifest["sources"][0]["content_hashes"]))

    def test_manifest_ledger_foots(self):
        report = self.run_basic()
        manifest = report["manifest"]
        # Manifest cap_usage/objects include the manifest put itself:
        # they equal the final report totals exactly.
        self.assertEqual(manifest["cap_usage"], report["cap_usage"])
        self.assertEqual(manifest["objects"], report["objects"])
        self.assertEqual(manifest["cap_usage"]["class_a_attempts"], 3)
        self.assertEqual(manifest["cap_usage"]["put_attempts"], 3)
        self.assertEqual(
            manifest["cap_usage"]["bytes_written"],
            sum(o["size"] for o in report["objects"]))

    def test_finished_at_is_real_not_started_at(self):
        finish = NOW + timedelta(seconds=7)
        report = self.run_basic(clock=lambda: finish)
        self.assertEqual(report["started_at"], "2026-12-21T16:04:33Z")
        self.assertEqual(report["finished_at"], "2026-12-21T16:04:40Z")
        self.assertEqual(report["manifest"]["finished_at"],
                         report["finished_at"])

    def test_outlet_and_source_id_in_provenance_end_to_end(self):
        # Normalized provenance is asserted in the golden test; here
        # the run must stamp the registry id, not just the family.
        report = self.run_basic()
        self.assertEqual(report["sources"][0]["source"],
                         "google-news-earnings-guidance")

    def test_report_is_json_serializable(self):
        json.dumps(self.run_basic())  # no raise


class ReplayTestCase(unittest.TestCase):
    def test_idempotent_replay_same_feed(self):
        first = run_ingest(
            registry=google_only_registry(),
            transport=FixtureTransport("google-news-basic.xml"),
            store=MockR2(), now=NOW, run_id="replay-1")
        second = run_ingest(
            registry=google_only_registry(),
            transport=FixtureTransport("google-news-basic.xml"),
            store=MockR2(), now=NOW, run_id="replay-2")
        first_ids = first["manifest"]["sources"][0]["record_ids"]
        second_ids = second["manifest"]["sources"][0]["record_ids"]
        self.assertEqual(first_ids, second_ids)
        self.assertEqual(
            first["manifest"]["sources"][0]["content_hashes"],
            second["manifest"]["sources"][0]["content_hashes"])


class DedupeTestCase(unittest.TestCase):
    def test_duplicates_deduped_syndication_kept_with_hint(self):
        report = run_ingest(
            registry=google_only_registry(),
            transport=FixtureTransport("google-news-duplicates.xml"),
            store=MockR2(), now=NOW, run_id="dupe-1")
        source = report["sources"][0]
        self.assertEqual(source["items_seen"], 4)
        self.assertEqual(source["duplicates"], 1)
        # Exact duplicate dropped; syndicated copy kept (different
        # identity), with a near-duplicate hint — never suppressed.
        self.assertEqual(source["records"], 3)
        self.assertEqual(len(report["near_duplicate_hints"]), 1)
        hint = report["near_duplicate_hints"][0]
        self.assertEqual(hint["type"], "shared_content_hash")
        self.assertEqual(len(hint["record_ids"]), 2)

    def test_edited_item_is_new_linked_version(self):
        basic = parse_rss(read_fixture("google-news-basic.xml"),
                          "google-news").records
        edited = parse_rss(read_fixture("google-news-edited.xml"),
                           "google-news").records
        records, duplicates, _hints, _failures = apply_observations(
            {}, basic, source="google-news",
            feed_url="https://news.google.com/rss/search?q=x",
            fetched_at="2026-12-21T16:04:33Z",
            registry_version="registry/v1",
            source_id="google-news-earnings-guidance")
        prior = {r["record_id"]: r for r in records}
        again, duplicates2, _h, _f = apply_observations(
            prior, edited, source="google-news",
            feed_url="https://news.google.com/rss/search?q=x",
            fetched_at="2026-12-21T16:19:33Z",
            registry_version="registry/v1",
            source_id="google-news-earnings-guidance")
        self.assertEqual(duplicates, 0)
        self.assertEqual(duplicates2, 0)
        self.assertEqual(len(again), 1)
        self.assertEqual(again[0]["version"], 2)
        self.assertEqual(again[0]["record_id"],
                         records[0]["record_id"])
        self.assertIsNotNone(again[0]["previous_version"])

    def test_malformed_items_recorded_as_failures(self):
        report = run_ingest(
            registry=google_only_registry(),
            transport=FixtureTransport("google-news-malformed.xml"),
            store=MockR2(), now=NOW, run_id="malformed-1")
        self.assertEqual(report["outcome"], "success")
        source = report["sources"][0]
        self.assertEqual(source["items_seen"], 3)
        self.assertEqual(source["records"], 1)
        self.assertEqual(len(source["failures"]), 2)


BAD_LINK_FEED = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel>
<title>Google News</title><link>https://news.google.com/</link>
<item><title>Bad port story</title>
<link>https://publisher.example:99999/news/bad</link>
<guid isPermaLink="false">gn-bad-port</guid>
<pubDate>Mon, 21 Dec 2026 15:04:33 GMT</pubDate>
<description>Malformed link.</description>
<source url="https://publisher.example/">Publisher Example</source>
</item>
<item><title>Good story</title>
<link>https://publisher.example/news/good</link>
<guid isPermaLink="false">gn-good</guid>
<pubDate>Mon, 21 Dec 2026 15:05:33 GMT</pubDate>
<description>Fine.</description>
<source url="https://publisher.example/">Publisher Example</source>
</item>
</channel></rss>"""


class BadLinkTransport(Transport):
    def get(self, url, headers, timeout):
        return 200, {}, BAD_LINK_FEED


class MalformedLinkTestCase(unittest.TestCase):
    def test_bad_port_is_terminal_failure_not_run_death(self):
        report = run_ingest(
            registry=google_only_registry(), transport=BadLinkTransport(),
            store=MockR2(), now=NOW, run_id="badlink-1")
        self.assertEqual(report["outcome"], "success")
        source = report["sources"][0]
        self.assertEqual(source["items_seen"], 2)
        self.assertEqual(source["records"], 1)
        self.assertEqual(len(source["failures"]), 1)
        failure = source["failures"][0]
        self.assertEqual(failure["reason"], "malformed_link")
        self.assertTrue(failure["terminal"])
        self.assertEqual(failure["guid"], "gn-bad-port")
        # PR 2: the raw link text is retained structurally, and the
        # raw layer keeps the item (2 raw records: bad + good) while
        # normalized keeps only the good one.
        self.assertEqual(
            failure["raw_link"],
            "https://publisher.example:99999/news/bad")
        self.assertEqual(failure["source_id"],
                         "google-news-earnings-guidance")
        layers = {o["layer"]: o["records"]
                  for o in report["objects"]}
        self.assertEqual(layers["raw"], 2)
        self.assertEqual(layers["normalized"], 1)

    def test_apply_observations_requires_source_id(self):
        with self.assertRaises(TypeError):
            apply_observations(
                {}, [], source="google-news",
                feed_url="https://news.google.com/rss/search?q=x",
                fetched_at="2026-12-21T16:04:33Z",
                registry_version="registry/v1")

    def test_date_partition_is_utc(self):
        # Data pin (Phase 1 exit gate): partitions bucket by UTC day,
        # so a Dec 21 evening run in Vancouver (UTC-8) lands under
        # raw/2026-12-22/. Intentional; shadow counts bucket the
        # same way.
        vancouver_evening = datetime(
            2026, 12, 21, 20, 4, 33,
            tzinfo=timezone(timedelta(hours=-8)))
        report = run_ingest(
            registry=google_only_registry(),
            transport=FixtureTransport("google-news-basic.xml"),
            store=MockR2(), now=vancouver_evening, run_id="utc-1",
            clock=lambda: vancouver_evening)
        self.assertEqual(report["started_at"], "2026-12-22T04:04:33Z")
        keys = [o["key"] for o in report["objects"]]
        self.assertTrue(keys[0].startswith("raw/2026-12-22/utc-1/"))
        self.assertTrue(keys[1].startswith(
            "normalized/2026-12-22/utc-1/"))
        self.assertEqual(keys[2],
                         "manifests/20261222T040433Z-utc-1.json")

    def test_naive_now_rejected_before_fetch(self):
        # Data nit on PR #277, Primary call in #prs: a naive `now=`
        # would be read as system-local by astimezone, silently
        # bucketing under the wrong UTC date. Reject (raise, never
        # assume UTC) before any fetch.
        transport = FixtureTransport("google-news-basic.xml")
        with self.assertRaises(ValueError):
            run_ingest(
                registry=google_only_registry(), transport=transport,
                store=MockR2(),
                now=datetime(2026, 12, 21, 20, 4, 33),
                run_id="naive-now-1")
        self.assertEqual(transport.calls, [])

    def test_naive_clock_rejected_before_fetch(self):
        # Same contract for `clock=`: validated up front so a naive
        # finish time fails before fetch/writes, not at manifest time.
        transport = FixtureTransport("google-news-basic.xml")
        with self.assertRaises(ValueError):
            run_ingest(
                registry=google_only_registry(), transport=transport,
                store=MockR2(), now=NOW, run_id="naive-clock-1",
                clock=lambda: datetime(2026, 12, 21, 16, 4, 40))
        self.assertEqual(transport.calls, [])


class FailureModeTestCase(unittest.TestCase):
    def test_broken_feed_fails_run(self):
        transport = FixtureTransport("google-news-broken.xml")
        report = run_ingest(registry=google_only_registry(), transport=transport,
                            store=MockR2(), now=NOW, run_id="broken-1")
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"], "feed_parse_error")
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(report["objects"], [])

    def test_kill_switch_tripped_aborts_before_fetch(self):
        store = MockR2()
        store.trip_kill_switch("usage at 95%", tripped_by="usage-monitor")
        transport = FixtureTransport("google-news-basic.xml")
        report = run_ingest(registry=google_only_registry(), transport=transport,
                            store=store, now=NOW, run_id="ks-1")
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"], "kill_switch_tripped")
        self.assertEqual(transport.calls, [])

    def test_unreadable_kill_switch_fails_closed(self):
        store = MockR2()
        store.set_kill_switch_unreadable(True)
        transport = FixtureTransport("google-news-basic.xml")
        report = run_ingest(registry=google_only_registry(), transport=transport,
                            store=store, now=NOW, run_id="ks-2")
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"], "kill_switch_tripped")
        self.assertEqual(transport.calls, [])

    def test_runtime_guard_aborts_before_fetch(self):
        transport = FixtureTransport("google-news-basic.xml")
        report = run_ingest(registry=google_only_registry(), transport=transport,
                            store=MockR2(), now=NOW, run_id="guard-1",
                            deadline_seconds=0)
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"], "runtime_guard")
        self.assertEqual(transport.calls, [])

    def test_cap_hit_stops_run_and_writes_nothing(self):
        caps = CapCounter()
        caps.reserve(class_a=99, put=79)
        report = run_ingest(registry=google_only_registry(),
                            transport=FixtureTransport(
                                "google-news-basic.xml"),
                            store=MockR2(), now=NOW, run_id="cap-1",
                            caps=caps)
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"], "cap_exceeded")
        self.assertEqual(report["writes_attempted"], 0)
        # Reserve-before-request: the refused put was never recorded.
        self.assertEqual(len(report["objects"]), 1)

    def test_write_mode_without_repo_variable_fails_closed(self):
        transport = FixtureTransport("google-news-basic.xml")
        report = run_ingest(registry=google_only_registry(), transport=transport,
                            store=MockR2(), now=NOW, run_id="w-1",
                            mode="write", writes_enabled=False)
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"], "writes_not_enabled")
        self.assertEqual(transport.calls, [])

    def test_no_enabled_sources_fails(self):
        registry = load_registry()
        for source in registry["sources"]:
            source["enabled"] = False
        report = run_ingest(registry=registry,
                            transport=FixtureTransport(
                                "google-news-basic.xml"),
                            store=MockR2(), now=NOW, run_id="none-1")
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"], "no_enabled_sources")

    def test_counter_failure_fails_closed(self):
        caps = CapCounter()
        caps.simulate_failure()
        report = run_ingest(registry=google_only_registry(),
                            transport=FixtureTransport(
                                "google-news-basic.xml"),
                            store=MockR2(), now=NOW, run_id="cf-1",
                            caps=caps)
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"], "cap_counter_unavailable")


if __name__ == "__main__":
    unittest.main()
