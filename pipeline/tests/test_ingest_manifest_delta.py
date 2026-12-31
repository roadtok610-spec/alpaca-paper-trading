"""Manifest degraded-source delta (Data ruling Dec 31, 2026,
#pipeline ts 1798731952.306839; Primary pin ts
1798733323.223529; QA acceptance ts 1798732636.459159).

Acceptance: consecutive-throttle carry-forward,
first-throttle-after-clean, prior-manifest read failure ->
explicit nulls + named reason (tick still green),
no-prior-success -> null never 0. Plus legacy prior
manifests, clean-tick source_records for all sources, and
the crawl-delay group-name fold-in (Data nit Dec 31).
"""
import json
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
from pipeline.ingest.scraper import parse_robots  # noqa: E402
from pipeline.mock_r2 import MockR2  # noqa: E402
from pipeline.tests.helpers import google_only_registry  # noqa: E402

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "fixtures")
NOW = datetime(2026, 12, 23, 17, 4, 33, tzinfo=timezone.utc)
GOOGLE = "google-news-earnings-guidance"
PRIOR_KEY = ("manifests/20261223T164500Z-"
             "20261223T164500Z-prior123.json")


def read_fixture(name):
    with open(os.path.join(FIXTURES, name), "rb") as fh:
        return fh.read()


class StatusTransport(Transport):
    def __init__(self, status=200, by_substring=None):
        self.status = status
        self.by_substring = by_substring or {}

    def get(self, url, headers, timeout):
        status = self.status
        for needle, code in self.by_substring.items():
            if needle in url:
                status = code
        if status == 200:
            return 200, {}, read_fixture("google-news-basic.xml")
        return status, {}, b""


class FakeStore:
    def __init__(self, objects=None, fail_get=False):
        self.objects = dict(objects or {})
        self.fail_get = fail_get

    def list_page(self, prefix, continuation_token=None):
        keys = sorted(k for k in self.objects
                      if k.startswith(prefix))
        return {"objects": [{"key": k} for k in keys],
                "continuation_token": None}

    def get_object(self, key):
        if self.fail_get:
            raise RuntimeError("boom")
        return self.objects[key]


def prior_manifest(**overrides):
    manifest = {
        "manifest_version": "manifest/v1",
        "run_id": "20261223T164500Z-prior123",
        "started_at": "2026-12-23T16:45:00Z",
        "outcome": "success",
        "sources": [{
            "source": GOOGLE, "records": 100,
            "attempt_outcome": "success"}],
        "throttled_sources": [],
        "failed_sources": [],
        "auth_failed_sources": [],
    }
    manifest.update(overrides)
    return manifest


def run(transport, store=None, **kwargs):
    kwargs.setdefault("store", MockR2())
    kwargs.setdefault("now", NOW)
    kwargs.setdefault("run_id", "delta-test")
    kwargs.setdefault("sleep", lambda seconds: None)
    if store is not None:
        kwargs.setdefault("claim_store", store)
    return run_ingest(registry=google_only_registry(),
                      transport=transport, **kwargs)


def store_with(manifest, key=PRIOR_KEY):
    return FakeStore({key: json.dumps(manifest).encode()})


class ManifestDeltaTestCase(unittest.TestCase):
    def test_first_throttle_after_clean_legacy_prior(self):
        # Legacy prior manifest (no source_records /
        # degraded_sources): comparator derives from sources[].
        report = run(StatusTransport(status=429),
                     store=store_with(prior_manifest()))
        self.assertEqual(report["outcome"], "success")
        manifest = report["manifest"]
        self.assertEqual(manifest["prior_manifest"]["status"],
                         "ok")
        self.assertEqual(
            manifest["prior_manifest"]["manifest_key"],
            PRIOR_KEY)
        [entry] = manifest["degraded_sources"]
        self.assertEqual(entry["source"], GOOGLE)
        self.assertEqual(entry["status"], "throttled")
        self.assertEqual(entry["reason"], "http_429")
        self.assertEqual(entry["records_contributed"], 0)
        self.assertEqual(entry["last_successful_records"], 100)
        self.assertEqual(entry["delta_vs_last_successful"], -100)
        self.assertEqual(entry["last_successful_run_id"],
                         "20261223T164500Z-prior123")
        self.assertEqual(entry["comparator_status"], "ok")
        # Report mirrors the manifest fields.
        self.assertEqual(report["degraded_sources"],
                         manifest["degraded_sources"])

    def test_consecutive_throttle_carries_forward(self):
        prior = prior_manifest(
            sources=[{"source": GOOGLE, "records": 0,
                      "attempt_outcome": "http_429",
                      "throttled_skip": True}],
            throttled_sources=[GOOGLE],
            source_records=[{
                "source": GOOGLE, "records_contributed": 0,
                "attempt_outcome": "http_429"}],
            degraded_sources=[{
                "source": GOOGLE, "status": "throttled",
                "reason": "http_429", "records_contributed": 0,
                "last_successful_records": 100,
                "delta_vs_last_successful": -100,
                "last_successful_run_id":
                    "20261223T163000Z-clean456",
                "last_successful_tick": "2026-12-23T16:30:00Z",
                "comparator_status": "ok"}])
        report = run(StatusTransport(status=429),
                     store=store_with(prior))
        [entry] = report["manifest"]["degraded_sources"]
        self.assertEqual(entry["last_successful_records"], 100)
        self.assertEqual(entry["delta_vs_last_successful"], -100)
        self.assertEqual(entry["last_successful_run_id"],
                         "20261223T163000Z-clean456")

    def test_prior_read_failure_nulls_named_tick_green(self):
        store = store_with(prior_manifest())
        store.fail_get = True
        report = run(StatusTransport(status=429), store=store)
        self.assertEqual(report["outcome"], "success")
        manifest = report["manifest"]
        self.assertTrue(manifest["prior_manifest"]["status"]
                        .startswith(
                            "prior_manifest_read_failed:"))
        [entry] = manifest["degraded_sources"]
        self.assertIsNone(entry["last_successful_records"])
        self.assertIsNone(entry["delta_vs_last_successful"])
        self.assertTrue(entry["comparator_status"].startswith(
            "unknown:prior_manifest_read_failed:"))

    def test_no_prior_success_null_never_zero(self):
        # Prior tick throttled with no carried comparator
        # (legacy): unknown, never a 0 comparator.
        prior = prior_manifest(
            sources=[{"source": GOOGLE, "records": 0,
                      "attempt_outcome": "http_429",
                      "throttled_skip": True}],
            throttled_sources=[GOOGLE])
        report = run(StatusTransport(status=429),
                     store=store_with(prior))
        [entry] = report["manifest"]["degraded_sources"]
        self.assertIsNone(entry["last_successful_records"])
        self.assertIsNone(entry["delta_vs_last_successful"])
        self.assertEqual(
            entry["comparator_status"],
            "unknown:no_prior_success_recorded")

    def test_no_prior_manifest_named(self):
        report = run(StatusTransport(status=429),
                     store=FakeStore())
        self.assertEqual(
            report["manifest"]["prior_manifest"]["status"],
            "no_prior_manifest")
        [entry] = report["manifest"]["degraded_sources"]
        self.assertIsNone(entry["delta_vs_last_successful"])
        self.assertEqual(entry["comparator_status"],
                         "unknown:no_prior_manifest")

    def test_dry_run_without_store_named_null(self):
        report = run(StatusTransport(status=429))
        self.assertEqual(
            report["manifest"]["prior_manifest"]["status"],
            "unavailable_dry_run_no_credentials")
        [entry] = report["manifest"]["degraded_sources"]
        self.assertIsNone(entry["delta_vs_last_successful"])

    def test_clean_tick_source_records_all_sources(self):
        report = run(StatusTransport(status=200),
                     store=store_with(prior_manifest()))
        manifest = report["manifest"]
        self.assertEqual(manifest["degraded_sources"], [])
        [record] = manifest["source_records"]
        self.assertEqual(record["source"], GOOGLE)
        self.assertGreater(record["records_contributed"], 0)
        self.assertEqual(record["attempt_outcome"], "success")
        self.assertEqual(record["last_successful_records"],
                         record["records_contributed"])
        self.assertEqual(record["last_successful_run_id"],
                         "delta-test")

    def test_clean_skip_throttled_delta_vs_clean(self):
        # Data BLOCK on PR #410: a q30 source is cadence-
        # skipped on alternate q15 ticks, so the comparator
        # must carry THROUGH the skip tick. Chain the real
        # builders tick by tick: clean -> skip -> throttled.
        clean = prior_manifest(source_records=build_source_records(
            [{"source": GOOGLE, "records": 100,
              "attempt_outcome": "success"}],
            run_id="20261223T164500Z-prior123",
            tick="2026-12-23T16:45:00Z"))
        [clean_record] = clean["source_records"]
        self.assertEqual(
            clean_record["last_successful_records"], 100)
        skip = prior_manifest(
            run_id="20261223T170000Z-skip0001",
            started_at="2026-12-23T17:00:00Z",
            sources=[{"source": GOOGLE, "records": 0,
                      "attempt_outcome": "not_due_tick_phase"}],
            source_records=build_source_records(
                [{"source": GOOGLE, "records": 0,
                  "attempt_outcome": "not_due_tick_phase"}],
                clean, run_id="20261223T170000Z-skip0001",
                tick="2026-12-23T17:00:00Z"),
            degraded_sources=[])
        [skip_record] = skip["source_records"]
        self.assertEqual(skip_record["records_contributed"], 0)
        self.assertEqual(
            skip_record["last_successful_records"], 100)
        self.assertEqual(skip_record["last_successful_run_id"],
                         "20261223T164500Z-prior123")
        report = run(StatusTransport(status=429),
                     store=store_with(skip))
        [entry] = report["manifest"]["degraded_sources"]
        self.assertEqual(entry["last_successful_records"], 100)
        self.assertEqual(entry["delta_vs_last_successful"], -100)
        self.assertEqual(entry["last_successful_run_id"],
                         "20261223T164500Z-prior123")
        self.assertEqual(entry["comparator_status"], "ok")
        # The throttled tick's own source_records keeps
        # carrying the clean comparator for the next skip.
        [record] = report["manifest"]["source_records"]
        self.assertEqual(record["last_successful_records"], 100)

    def test_throttled_skip_throttled_comparator_holds(self):
        # Throttled due tick -> cadence skip (empty
        # degraded_sources) -> throttled again: comparator is
        # still the pre-throttle clean tick.
        throttled_report = [{
            "source": GOOGLE, "records": 0,
            "attempt_outcome": "http_429",
            "throttled_skip": True,
            "throttle_reason": "http_429"}]
        clean = prior_manifest(source_records=build_source_records(
            [{"source": GOOGLE, "records": 100,
              "attempt_outcome": "success"}],
            run_id="20261223T163000Z-clean456",
            tick="2026-12-23T16:30:00Z"))
        skip = prior_manifest(
            run_id="20261223T170000Z-skip0001",
            started_at="2026-12-23T17:00:00Z",
            sources=[{"source": GOOGLE, "records": 0,
                      "attempt_outcome": "not_due"}],
            source_records=build_source_records(
                [{"source": GOOGLE, "records": 0,
                  "attempt_outcome": "not_due"}],
                prior_manifest(
                    source_records=build_source_records(
                        throttled_report, clean,
                        run_id="20261223T164500Z-throt001",
                        tick="2026-12-23T16:45:00Z"),
                    degraded_sources=build_degraded(
                        throttled_report, clean, "ok")),
                run_id="20261223T170000Z-skip0001",
                tick="2026-12-23T17:00:00Z"),
            degraded_sources=[])
        [skip_record] = skip["source_records"]
        self.assertEqual(
            skip_record["last_successful_records"], 100)
        self.assertEqual(skip_record["last_successful_run_id"],
                         "20261223T163000Z-clean456")
        report = run(StatusTransport(status=429),
                     store=store_with(skip))
        [entry] = report["manifest"]["degraded_sources"]
        self.assertEqual(entry["last_successful_records"], 100)
        self.assertEqual(entry["delta_vs_last_successful"], -100)
        self.assertEqual(entry["last_successful_run_id"],
                         "20261223T163000Z-clean456")
        self.assertEqual(entry["comparator_status"], "ok")

    def test_yesterday_manifest_found_after_midnight(self):
        now = datetime(2026, 12, 24, 0, 4, 33,
                       tzinfo=timezone.utc)
        report = run(StatusTransport(status=429),
                     store=store_with(prior_manifest()),
                     now=now)
        self.assertEqual(
            report["manifest"]["prior_manifest"]["status"],
            "ok")
        [entry] = report["manifest"]["degraded_sources"]
        self.assertEqual(entry["delta_vs_last_successful"],
                         -100)


class CrawlDelayGroupTestCase(unittest.TestCase):
    def test_inherited_star_delay_names_star(self):
        rules = parse_robots(
            "User-agent: *\nCrawl-delay: 30\n\n"
            "User-agent: alpaca-paper-trading-news-ingest\n"
            "Allow: /\n")
        self.assertEqual(rules.crawl_delay(), 30)
        self.assertEqual(rules.crawl_delay_group(), "*")
        self.assertEqual(
            rules.matched_group("https://example.com/a"),
            "alpaca-paper-trading-news-ingest")

    def test_exact_group_delay_names_token(self):
        rules = parse_robots(
            "User-agent: *\nCrawl-delay: 30\n\n"
            "User-agent: alpaca-paper-trading-news-ingest\n"
            "Crawl-delay: 5\nAllow: /\n")
        self.assertEqual(rules.crawl_delay(), 5)
        self.assertEqual(
            rules.crawl_delay_group(),
            "alpaca-paper-trading-news-ingest")


if __name__ == "__main__":
    unittest.main()
