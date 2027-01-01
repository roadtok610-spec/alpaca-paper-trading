"""Tests for Finnhub market-news shadow enablement (Dec 29, 2026).

Ben added FINNHUB_API_KEY to Actions secrets (09:57 MST via
Primary #pipeline ts 1798563459.890349); Primary assigned the
shadow slice: terms/body check, dry-run counts, Data sole
review. Terms as written: every self-serve plan is personal
use only, no redistribution of data or derived results, data
deleted when the subscription ends -- this personal paper
project fits the personal-use reading, revisit before any
real-money move, and storage acceptance for a write dispatch
stays Ben's separate gate (same shape as the other sources).
Payload is headline/summary/url class (swagger MarketNews,
probed Dec 29, 2026): bodies still land on publisher robots
via the scraper, summary stamped finnhub-summary and never
skips scraping. Fixture is synthetic in the swagger sample
shape, never captured live (the key lives only in Actions
secrets); the first shadow tick is the live count check.
Auth rides the X-Finnhub-Token header so the key never enters
a recorded feed_url, report, or manifest.
"""
import copy
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest.finnhub import parse_finnhub_news  # noqa: E402
from pipeline.ingest.registry import (  # noqa: E402
    RegistryError,
    enabled_sources,
    feed_url,
    load_registry,
    validate_registry,
)
from pipeline.ingest.rss import FeedParseError  # noqa: E402
from pipeline.ingest.run import run_ingest  # noqa: E402

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "fixtures")


def fixture_bytes(name):
    with open(os.path.join(FIXTURES, name), "rb") as fh:
        return fh.read()


class FinnhubRegistryTestCase(unittest.TestCase):
    def setUp(self):
        self.registry = load_registry()
        self.finnhub = [s for s in self.registry["sources"]
                        if s["family"] == "finnhub"]

    def test_registered_enabled_shadow(self):
        self.assertEqual([s["id"] for s in self.finnhub],
                         ["finnhub-general"])
        source = self.finnhub[0]
        self.assertTrue(source["enabled"])
        self.assertEqual(source["kind"], "finnhub-json")
        self.assertEqual(source["host"], "finnhub.io")
        self.assertEqual(source["category"], "general")
        self.assertEqual(source["terms_status"], "verified")
        self.assertEqual(source["api_key_secret_name"],
                         "FINNHUB_API_KEY")
        self.assertNotIn("api_key", source)
        self.assertEqual(source["poll_interval_minutes"], 15)
        enabled = enabled_sources(self.registry)
        # Federal Reserve press releases joined Dec 29, 2026
        # shadow q15, after Finnhub in registry order; OilPrice
        # joined the same day shadow q30; TheStreet joined
        # Dec 30, 2026 shadow q30; Zero Hedge joined Dec 30,
        # 2026 shadow q30; CNBC Top News joined Dec 30, 2026
        # shadow q30; BBC Business enabled Jan 1, 2027 q30
        # (Ben ruling via Primary), last in registry order.
        self.assertEqual(enabled[-1]["id"], "bbc-business")
        self.assertEqual(len(enabled), 14)

    def test_feed_url_carries_no_token(self):
        # The recorded feed_url must be safe to print in every
        # report/manifest: auth is header-only, never ?token=.
        self.assertEqual(
            feed_url(self.finnhub[0]),
            "https://finnhub.io/api/v1/news?category=general")

    def test_enabling_without_secret_name_rejected(self):
        bad = copy.deepcopy(self.registry)
        for source in bad["sources"]:
            if source["family"] == "finnhub":
                del source["api_key_secret_name"]
        with self.assertRaises(RegistryError):
            validate_registry(bad)

    def test_enabling_before_terms_verified_rejected(self):
        bad = copy.deepcopy(self.registry)
        for source in bad["sources"]:
            if source["family"] == "finnhub":
                source["terms_status"] = "pending-verification"
        with self.assertRaises(RegistryError):
            validate_registry(bad)

    def test_literal_api_key_rejected(self):
        bad = copy.deepcopy(self.registry)
        for source in bad["sources"]:
            if source["family"] == "finnhub":
                source["api_key"] = "pasted-value"
        with self.assertRaises(RegistryError):
            validate_registry(bad)

    def test_secret_name_trailing_junk_rejected(self):
        bad = copy.deepcopy(self.registry)
        for source in bad["sources"]:
            if source["family"] == "finnhub":
                source["api_key_secret_name"] = "FINNHUB_API_KEYx"
        with self.assertRaises(RegistryError):
            validate_registry(bad)

    def test_unknown_category_rejected(self):
        bad = copy.deepcopy(self.registry)
        for source in bad["sources"]:
            if source["family"] == "finnhub":
                source["category"] = "everything"
        with self.assertRaises(RegistryError):
            validate_registry(bad)

    def test_faster_than_q15_rejected(self):
        bad = copy.deepcopy(self.registry)
        for source in bad["sources"]:
            if source["family"] == "finnhub":
                source["poll_interval_minutes"] = 5
        with self.assertRaises(RegistryError):
            validate_registry(bad)

    def test_wrong_kind_or_host_rejected(self):
        for field, value in (("kind", "rss"),
                             ("host", "example.invalid")):
            bad = copy.deepcopy(self.registry)
            for source in bad["sources"]:
                if source["family"] == "finnhub":
                    source[field] = value
            with self.assertRaises(RegistryError):
                validate_registry(bad)


class FinnhubParserTestCase(unittest.TestCase):
    def test_fixture_parses(self):
        result = parse_finnhub_news(fixture_bytes("finnhub-news.json"))
        self.assertEqual(result.failures, [])
        self.assertEqual(len(result.records), 2)
        first = result.records[0]
        self.assertEqual(first.source_native_id, "900001")
        self.assertEqual(first.guid, "900001")
        self.assertEqual(first.title,
                         "Synthetic Finnhub headline one")
        self.assertEqual(first.link,
                         "https://example.invalid/finnhub-one")
        self.assertEqual(first.description, "Synthetic summary one.")
        self.assertEqual(first.body_source, "finnhub-summary")
        self.assertEqual(first.source_name, "Example Wire")
        self.assertEqual(first.tickers, ("AAPL", "MSFT"))
        # Epoch seconds become an ISO-Z timestamp the freshness
        # readout can parse; never a bare epoch string.
        self.assertTrue(first.pub_date_raw.endswith("Z"))
        self.assertIn("T", first.pub_date_raw)
        self.assertEqual(result.records[1].tickers, ())

    def test_non_list_payload_rejected(self):
        with self.assertRaises(FeedParseError):
            parse_finnhub_news(b'{"error": "nope"}')
        with self.assertRaises(FeedParseError):
            parse_finnhub_news(b"not json")

    def test_malformed_items_counted_not_crashing(self):
        payload = json.dumps([
            "not-a-dict",
            {"id": 0, "headline": "x", "url": "https://e.invalid/a",
             "datetime": 1798560000},
            {"id": 7, "headline": "", "url": "https://e.invalid/b",
             "datetime": 1798560000},
            {"id": 8, "headline": "x", "url": "",
             "datetime": 1798560000},
            {"id": 9, "headline": "x", "url": "https://e.invalid/c",
             "datetime": "soon"},
            {"id": True, "headline": "x",
             "url": "https://e.invalid/d",
             "datetime": 1798560000},
        ]).encode()
        result = parse_finnhub_news(payload)
        self.assertEqual(result.records, [])
        self.assertEqual(len(result.failures), 6)
        self.assertTrue(all(f["terminal"]
                            for f in result.failures))


class _Transport:
    def __init__(self, finnhub_status=200):
        self.finnhub_status = finnhub_status
        self.calls = []

    def get(self, url, headers, timeout):
        self.calls.append((url, dict(headers)))
        if "finnhub.io" in url:
            if self.finnhub_status != 200:
                return self.finnhub_status, {}, b""
            return 200, {}, fixture_bytes("finnhub-news.json")
        return 200, {}, fixture_bytes("google-news-basic.xml")


def _registry(finnhub_only=False):
    registry = copy.deepcopy(load_registry())
    for source in registry["sources"]:
        source["enabled"] = source["id"] == "finnhub-general" or (
            not finnhub_only
            and source["id"] == "google-news-earnings-guidance")
        if source["id"] == "finnhub-general":
            source["api_key_secret_name"] = "TEST_FINNHUB_KEY"
    validate_registry(registry)
    return registry


class FinnhubRunTestCase(unittest.TestCase):
    def test_dispatch_header_auth_and_no_secret_in_report(self):
        transport = _Transport()
        report = run_ingest(
            registry=_registry(finnhub_only=True),
            transport=transport, sleep=lambda _s: None,
            environ={"TEST_FINNHUB_KEY": "fake-finnhub-key"})
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(report["writes_attempted"], 0)
        self.assertEqual(report["sources"][0]["records"], 2)
        url, headers = transport.calls[0]
        self.assertEqual(
            url, "https://finnhub.io/api/v1/news?category=general")
        self.assertEqual(headers["X-Finnhub-Token"],
                         "fake-finnhub-key")
        self.assertNotIn("fake-finnhub-key", json.dumps(report))

    def test_missing_env_fails_closed_before_fetch(self):
        transport = _Transport()
        report = run_ingest(
            registry=_registry(finnhub_only=True),
            transport=transport, sleep=lambda _s: None, environ={})
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"], "missing_credentials")
        self.assertEqual(transport.calls, [])

    def test_401_contained_other_sources_counted_run_fails(self):
        # Same containment as Alpaca News: a rejected key is a
        # loud config failure, never a silent skip, and does not
        # abort the rest of the tick. This also covers the
        # header-auth proof risk on the first shadow tick.
        transport = _Transport(finnhub_status=401)
        report = run_ingest(
            registry=_registry(), transport=transport,
            sleep=lambda _s: None,
            environ={"TEST_FINNHUB_KEY": "fake-finnhub-key"})
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"], "http_401")
        self.assertEqual(report["auth_failed_sources"],
                         ["finnhub-general"])
        by_id = {s["source"]: s for s in report["sources"]}
        self.assertTrue(by_id["finnhub-general"]["auth_failed"])
        self.assertGreater(
            by_id["google-news-earnings-guidance"]["records"], 0)
        self.assertNotIn("fake-finnhub-key", json.dumps(report))


if __name__ == "__main__":
    unittest.main()
