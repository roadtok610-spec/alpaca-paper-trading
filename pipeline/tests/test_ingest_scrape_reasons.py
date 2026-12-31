"""Named scrape-failure reasons (Dec 31, 2026 overnight flags).

Primary #pipeline ts 1798700903.069479 + QA ts 1798701027.254159,
accepted as next slice ts 1798704544.588669: (1) a robots.txt fetch
refused with 401/403 must not collapse into the same reason as a
parsed Disallow rule (the Reuters-via-Finnhub case: 4/4
robots_disallowed, articles never fetched, log could not tell
rule-denied from robots-fetch-refused); (2) a fetched body that
does not match its headline (PENN headline, Pluang body) is a
named failure, not a stored wrong-content body Data discovers by
reading. Offline: fake transport, null writer, dry-run.
"""
import unittest
from datetime import datetime, timezone

from pipeline.ingest.scraper import scrape_survivors
from pipeline.ingest.writer import NullWriter
from pipeline.tests.test_ingest_scraper import (
    ARTICLE_HTML, FakeTransport, ok_routes, survivor)

NOW = datetime(2026, 12, 31, 9, 0, tzinfo=timezone.utc)
WRONG_BODY_HTML = (
    "<html><body><article><h1>Pluang crypto trading platform</h1>"
    "<p>%s</p></article></body></html>"
    % " ".join(["pluang", "thailand", "exchange", "tokens"] * 30))


def scrape(survivors, routes):
    transport = FakeTransport(routes)
    report = scrape_survivors(survivors, transport, NullWriter(),
                              now=NOW)
    return report, transport


class RobotsReasonSplitTestCase(unittest.TestCase):
    def test_robots_fetch_403_is_named_forbidden_not_disallowed(self):
        routes = ok_routes()
        routes["https://example.com/robots.txt"] = (403, {}, "")
        report, transport = scrape([survivor()], routes)
        entry = report["results"][0]
        self.assertEqual(entry["reason"], "robots_fetch_forbidden")
        self.assertEqual(entry["robots_fetch_status"], 403)
        self.assertNotIn("https://example.com/story",
                         transport.requested)
        self.assertEqual(report["failures_by_reason"],
                         {"robots_fetch_forbidden": 1})

    def test_robots_fetch_401_is_named_forbidden(self):
        routes = ok_routes()
        routes["https://example.com/robots.txt"] = (401, {}, "")
        report, _ = scrape([survivor()], routes)
        entry = report["results"][0]
        self.assertEqual(entry["reason"], "robots_fetch_forbidden")
        self.assertEqual(entry["robots_fetch_status"], 401)

    def test_parsed_disallow_names_matched_rule_and_status(self):
        routes = ok_routes(
            robots="User-agent: *\nDisallow: /story\n")
        report, transport = scrape([survivor()], routes)
        entry = report["results"][0]
        self.assertEqual(entry["reason"], "robots_disallowed")
        self.assertEqual(entry["robots_matched_rule"], "/story")
        self.assertEqual(entry["robots_fetch_status"], 200)
        self.assertNotIn("https://example.com/story",
                         transport.requested)

    def test_robots_5xx_unavailable_carries_fetch_status(self):
        routes = ok_routes()
        routes["https://example.com/robots.txt"] = (503, {}, "")
        report, _ = scrape([survivor()], routes)
        entry = report["results"][0]
        self.assertEqual(entry["reason"], "robots_unavailable")
        self.assertEqual(entry["robots_fetch_status"], 503)


class HeadlineBodyMismatchTestCase(unittest.TestCase):
    def test_wrong_content_body_is_named_failure_not_stored(self):
        item = survivor()
        item["title"] = ("Penn National Gaming expands casino "
                         "resort")
        routes = ok_routes(html=WRONG_BODY_HTML)
        report, _ = scrape([item], routes)
        entry = report["results"][0]
        self.assertEqual(entry["reason"], "headline_body_mismatch")
        self.assertEqual(entry["headline_tokens_matched"], 0)
        self.assertGreaterEqual(entry["headline_tokens_checked"], 3)
        self.assertEqual(report["scraped"], 0)
        self.assertEqual(report["writes_attempted"], 0)
        self.assertEqual(report["failures_by_reason"],
                         {"headline_body_mismatch": 1})

    def test_matching_headline_still_scrapes(self):
        item = survivor()
        item["title"] = "Earnings guidance raised for quarter"
        report, _ = scrape([item], ok_routes())
        self.assertEqual(report["scraped"], 1)

    def test_short_generic_headline_is_not_checked(self):
        item = survivor()
        item["title"] = "Stocks rise"
        routes = ok_routes(html=WRONG_BODY_HTML)
        report, _ = scrape([item], routes)
        self.assertEqual(report["scraped"], 1)

    def test_missing_title_is_not_checked(self):
        routes = ok_routes(html=WRONG_BODY_HTML)
        report, _ = scrape([survivor()], routes)
        self.assertEqual(report["scraped"], 1)


if __name__ == "__main__":
    unittest.main()
