"""Tests for pipeline/ingest/registry.py — the versioned source registry.

PR 1 (Phase 1): Google News RSS is the only source family; one query
(earnings/guidance) is enabled, the other six draft query families are
registered but disabled.
"""
import copy
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest.registry import (  # noqa: E402
    DEFAULT_REGISTRY_PATH,
    REGISTRY_VERSION,
    RegistryError,
    enabled_sources,
    feed_url,
    load_registry,
    validate_registry,
)

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "fixtures")


class LoadRegistryTestCase(unittest.TestCase):
    def test_default_registry_loads(self):
        registry = load_registry()
        self.assertEqual(registry["version"], REGISTRY_VERSION)
        self.assertEqual(len(registry["sources"]), 25)

    def test_default_registry_path_exists(self):
        self.assertTrue(os.path.exists(DEFAULT_REGISTRY_PATH))

    def test_enabled_sources_are_google_edgar_alpaca_outlets(self):
        # Google earnings/guidance (Phase 1) + EDGAR 8-K/6-K
        # enabled Dec 25, 2026 shadow-first (Ben's
        # USER_AGENT_CONTACT secret; Primary ts 1798247255.480029)
        # + Alpaca News enabled Dec 26, 2026 shadow-first q15
        # (flip after Ben set ALPACA_NEWS_* secrets; Primary
        # #pipeline ts 1798349011.057719) + CNBC/Benzinga q30
        # tick-phase shadow (#321) + Nasdaq Stocks q30 tick-phase
        # offset 15 shadow Dec 28, 2026, removed Dec 29,
        # 2026 (Ben ruling via Primary #pipeline
        # ts 1798603696.481699; entry stays registered
        # disabled) + Business Insider
        # All Content q30 tick-phase offset 15 shadow Dec 29,
        # 2026 (Ben terms ruling via Primary #pipeline
        # ts 1798563188.005529) + Finnhub general q15 shadow
        # Dec 29, 2026 (Ben FINNHUB_API_KEY secret; Primary
        # #pipeline ts 1798563459.890349). Nothing else may enable
        # without its own ruling.
        enabled = enabled_sources(load_registry())
        self.assertEqual([s["id"] for s in enabled],
                         ["google-news-earnings-guidance",
                          "edgar-8k", "edgar-6k",
                          "alpaca-news", "cnbc-finance",
                          "benzinga-top-stories",
                          "business-insider-all",
                          "finnhub-general",
                          "federal-reserve-press-releases",
                          "oilprice-main",
                          "thestreet-full",
                          "zero-hedge-feed",
                          "cnbc-top-news",
                          "bbc-business"])
        self.assertEqual(enabled[0]["family"], "google-news")
        self.assertEqual(enabled[0]["query"], "earnings guidance")

    def test_google_news_sources_unchanged(self):
        google = [s for s in load_registry()["sources"]
                  if s["family"] == "google-news"]
        self.assertEqual(len(google), 7)
        for source in google:
            self.assertEqual(source["kind"], "rss")
            self.assertEqual(source["host"], "news.google.com")

    def test_disabled_sources_stay_disabled(self):
        disabled = [s for s in load_registry()["sources"]
                    if not s["enabled"]]
        self.assertEqual(len(disabled), 11)
        self.assertEqual(
            sorted(s["id"] for s in disabled),
            sorted([
                "google-news-ma",
                "google-news-fda-biotech",
                "google-news-analyst-actions",
                "google-news-macro-fed",
                "google-news-crypto",
                "google-news-offerings-legal",
                "marketwatch-top-stories",
                # Nasdaq removed Dec 29, 2026 (Ben ruling);
                # registered disabled for provenance.
                "nasdaq-stocks",
                "investing-stock-market",
                "seeking-alpha-market-currents",
                "yahoo-finance-headline",
                # BBC Business enabled Jan 1, 2027 (Ben
                # ruling via Primary #pipeline
                # ts 1798842655.379009), so it leaves the
                # disabled list.
            ]))

    def test_missing_file_raises(self):
        with self.assertRaises(RegistryError):
            load_registry("/nonexistent/registry.json")


class ValidateRegistryTestCase(unittest.TestCase):
    def setUp(self):
        self.registry = load_registry()

    def test_valid_registry_passes(self):
        validate_registry(self.registry)  # no raise

    def test_wrong_version_rejected(self):
        bad = copy.deepcopy(self.registry)
        bad["version"] = "registry/v99"
        with self.assertRaises(RegistryError):
            validate_registry(bad)

    def test_duplicate_source_id_rejected(self):
        bad = copy.deepcopy(self.registry)
        bad["sources"].append(copy.deepcopy(bad["sources"][0]))
        with self.assertRaises(RegistryError):
            validate_registry(bad)

    def test_enabled_source_without_query_rejected(self):
        bad = copy.deepcopy(self.registry)
        del bad["sources"][0]["query"]
        with self.assertRaises(RegistryError):
            validate_registry(bad)

    def test_unknown_reconciliation_class_rejected(self):
        bad = copy.deepcopy(self.registry)
        bad["sources"][0]["reconciliation"] = "magic"
        with self.assertRaises(RegistryError):
            validate_registry(bad)

    def test_non_positive_rate_limit_rejected(self):
        bad = copy.deepcopy(self.registry)
        bad["sources"][0]["rate_limit_per_minute"] = 0
        with self.assertRaises(RegistryError):
            validate_registry(bad)


class FeedUrlTestCase(unittest.TestCase):
    def test_google_news_search_url(self):
        entry = enabled_sources(load_registry())[0]
        self.assertEqual(
            feed_url(entry),
            "https://news.google.com/rss/search"
            "?q=earnings+guidance&hl=en-US&gl=US&ceid=US:en")

    def test_query_is_url_encoded(self):
        entry = dict(enabled_sources(load_registry())[0])
        entry["query"] = "FDA approval & biotech"
        self.assertIn("q=FDA+approval+%26+biotech", feed_url(entry))


if __name__ == "__main__":
    unittest.main()
