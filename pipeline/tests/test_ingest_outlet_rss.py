"""Tests for outlet RSS (plan Phases 6a/6b, protocol 1-3).

CNBC + Benzinga enabled Dec 26, 2026 shadow-first q30 tick-phase
and MarketWatch enabled Dec 28, 2026 shadow-first q60 tick-phase
(Ben source-expansion ruling via Primary); Nasdaq /
Investing.com / Seeking Alpha stay registered DISABLED. Yahoo Finance and Zacks
(also 6b in the plan) are deliberately NOT registered: Yahoo's feed
is per-ticker and reported retired (404, Nov 2026), and no clear
public Zacks feed URL was found -- a guessed URL would be fake
coverage. Both wait for the verification wave. Nothing polls
them: enabling requires terms/host-tolerance verification recorded as
terms_status="verified" (protocol step 2), enforced in registry
validation, plus Ben's enablement go-ahead. Fixture is synthetic,
never captured live. Each outlet is its own family so record_id is
outlet-level (guid collisions across outlets cannot merge records).
"""
import copy
import os
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest.registry import (  # noqa: E402
    OUTLET_FAMILIES,
    RegistryError,
    enabled_sources,
    feed_url,
    load_registry,
    validate_registry,
)
from pipeline.ingest.rss import parse_rss  # noqa: E402
from pipeline.ingest.run import (  # noqa: E402
    run_ingest,
    stamp_outlet_provenance,
)

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "fixtures")

EXPECTED = {
    "cnbc-finance": (
        "cnbc", "www.cnbc.com",
        "https://www.cnbc.com/id/10000664/device/rss/rss.html"),
    "marketwatch-top-stories": (
        "marketwatch", "feeds.content.dowjones.io",
        "https://feeds.content.dowjones.io/public/rss/mw_topstories"),
    "benzinga-top-stories": (
        "benzinga", "www.benzinga.com",
        "https://www.benzinga.com/feed"),
    "nasdaq-original": (
        "nasdaq", "www.nasdaq.com",
        "https://www.nasdaq.com/feed/nasdaq-original/rss.xml"),
    "investing-stock-market": (
        "investing", "www.investing.com",
        "https://www.investing.com/rss/news_25.rss"),
    "seeking-alpha-market-currents": (
        "seeking-alpha", "seekingalpha.com",
        "https://seekingalpha.com/market_currents.xml"),
}


def fixture_bytes(name):
    with open(os.path.join(FIXTURES, name), "rb") as fh:
        return fh.read()


class OutletRegistryTestCase(unittest.TestCase):
    def setUp(self):
        self.registry = load_registry()
        self.outlets = [s for s in self.registry["sources"]
                        if s["family"] in OUTLET_FAMILIES]

    def test_outlets_registered_cnbc_benzinga_q30_marketwatch_q60(self):
        self.assertEqual(sorted(s["id"] for s in self.outlets),
                         sorted(EXPECTED))
        for source in self.outlets:
            family, host, url = EXPECTED[source["id"]]
            live = source["id"] in ("cnbc-finance",
                                    "marketwatch-top-stories",
                                    "benzinga-top-stories")
            self.assertEqual(source["enabled"], live, source["id"])
            if live:
                self.assertEqual(
                    source["poll_interval_minutes"],
                    60 if source["id"] == "marketwatch-top-stories"
                    else 30, source["id"])
                self.assertEqual(source["cadence_mode"],
                                 "tick-phase")
            self.assertEqual(source["family"], family)
            self.assertEqual(source["kind"], "rss")
            self.assertEqual(source["host"], host)
            self.assertEqual(source["feed_url"], url)
            self.assertEqual(feed_url(source), url)
            self.assertEqual(source["reconciliation"],
                             "statistical-only")
            self.assertEqual(source["terms_status"],
                             "verified" if live
                             else "pending-verification")
            self.assertTrue(source["outlet_name"].strip())
            self.assertTrue(source["outlet_url"].startswith("https://"))
        enabled = enabled_sources(self.registry)
        # EDGAR Dec 25 + CNBC/Benzinga Dec 26 + MarketWatch
        # Dec 28, shadow-first.
        self.assertEqual([s["id"] for s in enabled],
                         ["google-news-earnings-guidance",
                          "edgar-8k", "edgar-6k",
                          "alpaca-news", "cnbc-finance",
                          "marketwatch-top-stories",
                          "benzinga-top-stories"])

    def test_enabling_without_terms_verification_rejected(self):
        # Every outlet, 6a and 6b alike: no terms verification,
        # no polling. Checked per-outlet so a family accidentally
        # left out of OUTLET_FAMILIES cannot slip through.
        for outlet_id in EXPECTED:
            bad = copy.deepcopy(self.registry)
            for source in bad["sources"]:
                if source["id"] == outlet_id:
                    source["enabled"] = True
                    source["terms_status"] = "pending-verification"
            with self.assertRaises(RegistryError, msg=outlet_id):
                validate_registry(bad)

    def test_yahoo_and_zacks_not_registered(self):
        # Plan 6b names them, but neither has a registrable feed
        # yet (see module docstring). Pinning their absence keeps
        # a guessed/dead URL from being added silently; adding
        # either needs verified feed evidence in review.
        ids = [s["id"] for s in self.registry["sources"]]
        families = [s["family"] for s in self.registry["sources"]]
        for absent in ("yahoo", "yahoo-finance", "zacks"):
            self.assertNotIn(absent, families)
            self.assertFalse(any(absent in i for i in ids), absent)

    def test_enabling_with_terms_verified_passes(self):
        ok = copy.deepcopy(self.registry)
        for source in ok["sources"]:
            if source["id"] == "cnbc-finance":
                source["enabled"] = True
                source["terms_status"] = "verified"
        validate_registry(ok)  # no raise

    def test_feed_url_host_mismatch_rejected(self):
        bad = copy.deepcopy(self.registry)
        for source in bad["sources"]:
            if source["id"] == "benzinga-top-stories":
                source["feed_url"] = "https://evil.example/feed"
        with self.assertRaises(RegistryError):
            validate_registry(bad)

    def test_non_https_or_credentialed_feed_url_rejected(self):
        for url in ("http://www.benzinga.com/feed",
                    "https://user:pass@www.benzinga.com/feed",
                    "https://www.benzinga.com/feed#frag"):
            bad = copy.deepcopy(self.registry)
            for source in bad["sources"]:
                if source["id"] == "benzinga-top-stories":
                    source["feed_url"] = url
            with self.assertRaises(RegistryError, msg=url):
                validate_registry(bad)

    def test_missing_feed_url_or_outlet_name_rejected(self):
        for field in ("feed_url", "outlet_name", "outlet_url"):
            bad = copy.deepcopy(self.registry)
            for source in bad["sources"]:
                if source["id"] == "marketwatch-top-stories":
                    del source[field]
            with self.assertRaises(RegistryError, msg=field):
                validate_registry(bad)

    def test_outlet_kind_must_be_rss(self):
        bad = copy.deepcopy(self.registry)
        for source in bad["sources"]:
            if source["id"] == "cnbc-finance":
                source["kind"] = "atom"
        with self.assertRaises(RegistryError):
            validate_registry(bad)


    def test_faster_than_approved_cadence_rejected(self):
        for outlet_id, interval in (("cnbc-finance", 15),
                                    ("benzinga-top-stories", 15),
                                    ("marketwatch-top-stories", 30)):
            bad = copy.deepcopy(self.registry)
            for source in bad["sources"]:
                if source["id"] == outlet_id:
                    source["poll_interval_minutes"] = interval
            with self.assertRaises(RegistryError, msg=outlet_id):
                validate_registry(bad)

    def test_enabled_slow_outlet_needs_tick_phase(self):
        bad = copy.deepcopy(self.registry)
        for source in bad["sources"]:
            if source["id"] == "cnbc-finance":
                del source["cadence_mode"]
        with self.assertRaises(RegistryError):
            validate_registry(bad)

    def test_tick_phase_interval_must_be_tick_multiple(self):
        for interval in (15, 20, 45.5):
            bad = copy.deepcopy(self.registry)
            for source in bad["sources"]:
                if source["id"] == "cnbc-finance":
                    source["poll_interval_minutes"] = interval
            with self.assertRaises(RegistryError, msg=str(interval)):
                validate_registry(bad)


class OutletParseTestCase(unittest.TestCase):
    def test_fixture_golden(self):
        result = parse_rss(fixture_bytes("outlet-rss.xml"), "cnbc")
        self.assertEqual(len(result.records), 2)
        first, second = result.records
        self.assertEqual(first.source_native_id, "outlet-0001-acme")
        self.assertEqual(first.title,
                         "Acme shares climb after guidance raise")
        # Permalink guid is the identity when that is what feed gives.
        self.assertEqual(second.source_native_id, second.link)
        # Outlet items carry no <source>; provenance is stamped from
        # the registry at run time (see dispatch test), not invented
        # by the parser.
        self.assertEqual(first.source_name, "")
        self.assertEqual(first.body_source, "")
        self.assertEqual(len(result.failures), 1)
        self.assertEqual(result.failures[0]["field"], "link")
        self.assertTrue(result.failures[0]["terminal"])

    def test_benzinga_description_stamped_full_text(self):
        # Ben ruling Dec 27, 2026: Benzinga RSS description is
        # verified full text; stamp it for triage
        # materialization. Other outlets stamp nothing, and a
        # blank Benzinga description claims no body.
        feed = (b"<rss><channel>"
                b"<item><title>T</title>"
                b"<link>https://www.benzinga.com/x</link>"
                b"<description>full text here</description>"
                b"</item>"
                b"<item><title>T2</title>"
                b"<link>https://www.benzinga.com/y</link>"
                b"<description> </description></item>"
                b"</channel></rss>")
        records = parse_rss(feed, "benzinga").records
        self.assertEqual(records[0].body_source,
                         "benzinga-rss-full-text")
        self.assertEqual(records[1].body_source, "")
        self.assertEqual(
            parse_rss(feed, "cnbc").records[0].body_source, "")


class _FixtureTransport:
    def __init__(self, body):
        self.body = body
        self.urls = []

    def get(self, url, headers, timeout):
        self.urls.append(url)
        return 200, {}, self.body


class OutletRunDispatchTestCase(unittest.TestCase):
    def test_run_dispatches_outlet_rss_dry_run(self):
        registry = copy.deepcopy(load_registry())
        for source in registry["sources"]:
            source["enabled"] = source["id"] == "cnbc-finance"
            if source["id"] == "cnbc-finance":
                source["terms_status"] = "verified"
        validate_registry(registry)
        transport = _FixtureTransport(fixture_bytes("outlet-rss.xml"))
        report = run_ingest(
            registry=registry, transport=transport,
            now=datetime(2026, 12, 26, 12, 0,
                         tzinfo=timezone.utc),
            sleep=lambda _s: None)
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(report["writes_attempted"], 0)
        self.assertEqual(report["sources"][0]["source"],
                         "cnbc-finance")
        self.assertEqual(report["sources"][0]["records"], 2)
        self.assertEqual(transport.urls, [EXPECTED["cnbc-finance"][2]])
        self.assertEqual(report["manifest"]["sources"][0]["family"],
                         "cnbc")

    def test_registry_outlet_identity_stamped_when_no_source_element(self):
        entry = [s for s in load_registry()["sources"]
                 if s["id"] == "cnbc-finance"][0]
        parsed = parse_rss(fixture_bytes("outlet-rss.xml"), "cnbc")
        stamp_outlet_provenance(parsed.records, entry)
        for record in parsed.records:
            self.assertEqual(record.source_name, entry["outlet_name"])
            self.assertEqual(record.source_url, entry["outlet_url"])
        # An item-level <source> (Google News shape) is never
        # overwritten by a registry fallback.
        parsed.records[0].source_name = "Item Outlet"
        stamp_outlet_provenance(parsed.records, entry)
        self.assertEqual(parsed.records[0].source_name, "Item Outlet")
        # Entries without outlet identity (Google News) stamp nothing.
        google = enabled_sources(load_registry())[0]
        parsed.records[1].source_name = ""
        stamp_outlet_provenance(parsed.records, google)
        self.assertEqual(parsed.records[1].source_name, "")


if __name__ == "__main__":
    unittest.main()
