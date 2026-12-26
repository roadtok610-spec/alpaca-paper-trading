"""Tests for Alpaca News dormant prep (plan Phase 5b, protocol 1-3).

Alpaca News is registered DISABLED with a fixture-first JSON parser.
Nothing polls data.alpaca.markets: enabling needs Ben's go-ahead plus
repo-secret NAMES in the registry (values never in code/registry),
and the run fails closed before any fetch if the named environment
variables are absent. Fixture is synthetic, never captured live.
"""
import copy
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest.alpaca_news import parse_alpaca_news  # noqa: E402
from pipeline.ingest.registry import (  # noqa: E402
    RegistryError,
    enabled_sources,
    feed_url,
    load_registry,
    validate_registry,
)
from pipeline.ingest.rss import FeedParseError  # noqa: E402
from pipeline.ingest.run import apply_observations, run_ingest  # noqa: E402

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "fixtures")


def fixture_bytes(name):
    with open(os.path.join(FIXTURES, name), "rb") as fh:
        return fh.read()


class AlpacaNewsRegistryTestCase(unittest.TestCase):
    def setUp(self):
        self.registry = load_registry()
        self.alpaca = [s for s in self.registry["sources"]
                       if s["family"] == "alpaca-news"]

    def test_registered_disabled(self):
        self.assertEqual([s["id"] for s in self.alpaca], ["alpaca-news"])
        source = self.alpaca[0]
        self.assertFalse(source["enabled"])
        self.assertEqual(source["kind"], "alpaca-json")
        self.assertEqual(source["host"], "data.alpaca.markets")
        self.assertEqual(source["terms_status"],
                         "pending-credential-wiring")
        # No secret names (and certainly no values) while disabled.
        self.assertNotIn("api_key_secret_name", source)
        self.assertNotIn("api_secret_secret_name", source)
        enabled = enabled_sources(self.registry)
        # EDGAR enabled Dec 25, 2026 shadow-first; Alpaca News
        # itself stays disabled (asserted above).
        self.assertEqual([s["id"] for s in enabled],
                         ["google-news-earnings-guidance",
                          "edgar-8k", "edgar-6k"])

    def test_feed_url(self):
        self.assertEqual(
            feed_url(self.alpaca[0]),
            "https://data.alpaca.markets/v1beta1/news"
            "?limit=50&sort=desc")

    def test_enabling_without_secret_names_rejected(self):
        bad = copy.deepcopy(self.registry)
        for source in bad["sources"]:
            if source["id"] == "alpaca-news":
                source["enabled"] = True
        with self.assertRaises(RegistryError):
            validate_registry(bad)

    def test_secret_value_instead_of_name_rejected(self):
        # A pasted credential value must not validate as a "name":
        # names are env-var shaped (upper snake case) only.
        bad = copy.deepcopy(self.registry)
        for source in bad["sources"]:
            if source["id"] == "alpaca-news":
                source["enabled"] = True
                source["api_key_secret_name"] = "PKnot-a-name"
                source["api_secret_secret_name"] = "ALPACA_SECRET"
        with self.assertRaises(RegistryError):
            validate_registry(bad)

    def test_limit_above_api_page_size_rejected(self):
        bad = copy.deepcopy(self.registry)
        for source in bad["sources"]:
            if source["id"] == "alpaca-news":
                source["limit"] = 500
        with self.assertRaises(RegistryError):
            validate_registry(bad)


class ParseAlpacaNewsTestCase(unittest.TestCase):
    def test_fixture_golden(self):
        result = parse_alpaca_news(fixture_bytes("alpaca-news.json"))
        self.assertEqual(len(result.records), 2)
        first = result.records[0]
        # Alpaca article id is the source-native identity.
        self.assertEqual(first.source_native_id, "900000001")
        self.assertEqual(first.guid, "900000001")
        self.assertEqual(first.title,
                         "Acme Corp raises full-year guidance")
        self.assertEqual(first.source_name, "example-wire")
        self.assertEqual(first.pub_date_raw, "2026-12-22T06:15:00Z")
        self.assertEqual(first.tickers, ("ACME", "BETA"))
        # Non-string / blank symbols are filtered, order preserved.
        self.assertEqual(result.records[1].tickers, ("BETA",))
        # Pagination truncation is surfaced, never silent (#252 lesson
        # from the old pipeline): presence only, token not retained.
        self.assertTrue(result.next_page_token_present)

    def test_missing_url_is_terminal_failure_not_dropped(self):
        result = parse_alpaca_news(fixture_bytes("alpaca-news.json"))
        self.assertEqual(len(result.failures), 1)
        failure = result.failures[0]
        self.assertEqual(failure["item_index"], 2)
        self.assertEqual(failure["field"], "url")
        self.assertTrue(failure["terminal"])

    def test_broken_json_raises(self):
        with self.assertRaises(FeedParseError):
            parse_alpaca_news(b"{not json")

    def test_news_not_a_list_raises(self):
        with self.assertRaises(FeedParseError):
            parse_alpaca_news(b'{"news": {"id": 1}}')

    def test_missing_id_is_terminal_failure(self):
        body = json.dumps({"news": [{
            "headline": "No id", "url": "https://example.invalid/x",
        }]}).encode()
        result = parse_alpaca_news(body)
        self.assertEqual(result.records, [])
        self.assertEqual(result.failures[0]["field"], "id")

    def test_tickers_reach_normalized_record(self):
        parsed = parse_alpaca_news(fixture_bytes("alpaca-news.json"))
        records, dupes, _h, _f = apply_observations(
            {}, parsed.records, source="alpaca-news",
            feed_url="https://data.alpaca.markets/v1beta1/news",
            fetched_at="2026-12-22T07:04:33Z",
            registry_version="registry/v1", source_id="alpaca-news")
        self.assertEqual((len(records), dupes), (2, 0))
        self.assertEqual(records[0]["tickers"], ["ACME", "BETA"])
        self.assertEqual(records[0]["source_native_id"], "900000001")


class _FixtureTransport:
    def __init__(self, body):
        self.body = body
        self.calls = []

    def get(self, url, headers, timeout):
        self.calls.append((url, dict(headers)))
        return 200, {}, self.body


def _enabled_registry():
    registry = copy.deepcopy(load_registry())
    for source in registry["sources"]:
        source["enabled"] = source["id"] == "alpaca-news"
        if source["id"] == "alpaca-news":
            source["api_key_secret_name"] = "TEST_ALPACA_KEY_ID"
            source["api_secret_secret_name"] = "TEST_ALPACA_SECRET"
    validate_registry(registry)
    return registry


class AlpacaNewsRunDispatchTestCase(unittest.TestCase):
    def test_run_dispatches_json_and_threads_auth_headers(self):
        transport = _FixtureTransport(fixture_bytes("alpaca-news.json"))
        report = run_ingest(
            registry=_enabled_registry(), transport=transport,
            sleep=lambda _s: None,
            environ={"TEST_ALPACA_KEY_ID": "fake-key-id",
                     "TEST_ALPACA_SECRET": "fake-secret-value"})
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(report["writes_attempted"], 0)
        self.assertEqual(report["sources"][0]["records"], 2)
        self.assertTrue(
            report["sources"][0]["next_page_token_present"])
        self.assertEqual(len(transport.calls), 1)
        _url, headers = transport.calls[0]
        self.assertEqual(headers["APCA-API-KEY-ID"], "fake-key-id")
        self.assertEqual(headers["APCA-API-SECRET-KEY"],
                         "fake-secret-value")
        # Credential values never reach the report/manifest.
        self.assertNotIn("fake-secret-value", json.dumps(report))
        self.assertNotIn("fake-key-id", json.dumps(report))

    def test_missing_env_fails_closed_before_fetch(self):
        transport = _FixtureTransport(fixture_bytes("alpaca-news.json"))
        report = run_ingest(
            registry=_enabled_registry(), transport=transport,
            sleep=lambda _s: None, environ={})
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"], "missing_credentials")
        self.assertEqual(transport.calls, [])


if __name__ == "__main__":
    unittest.main()
