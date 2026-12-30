"""Tests for the dormant Yahoo nexus parser (Dec 30, 2026).

Primary ruling #pipeline ts 1798618220.712739 (option (b)):
nexus GraphQL FinanceTickerListNews list shape from the OSS
scan, no /caas/ probing, premium/hosted/outlink/video filtered
fail-closed before any body fetch, HTML extraction stamped
summary_only when the shell gives no body, registry disabled
until an Actions-IP smoke proves extraction. Fixtures are
synthetic in the cited field shape, never captured live; the
smoke pins the real envelope nesting.
"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest.registry import load_registry  # noqa: E402
from pipeline.ingest.rss import FeedParseError  # noqa: E402
from pipeline.ingest.scraper import FEED_BODY_DEPTHS  # noqa: E402
from pipeline.ingest.yahoo_nexus import (  # noqa: E402
    extract_yahoo_body,
    parse_yahoo_nexus_news,
)


def story(**overrides):
    base = {
        "uuid": "uuid-1",
        "title": "Example headline",
        "summary": "Example summary.",
        "description": "",
        "publisher": "Example Wire",
        "canonicalUrl": "https://finance.yahoo.com/news/x-1.html",
        "previewUrl": "https://example.invalid/thumb.jpg",
        "displayTime": 1798620000,
        "tickers": [{"symbol": "AAPL"}, "MSFT", {"symbol": "AAPL"}],
        "type": "Story",
        "isPremiumNews": False,
        "isHosted": False,
    }
    base.update(overrides)
    return base


def envelope(stories, tab="news", cursor="cur-2"):
    return json.dumps({"data": {
        "finance-US-en-US-ticker-" + tab: {
            "stream": stories, "cursor": cursor}}}).encode()


class YahooNexusParseTestCase(unittest.TestCase):
    def test_story_becomes_summary_depth_record(self):
        result = parse_yahoo_nexus_news(envelope([story()]))
        self.assertEqual(result.failures, [])
        self.assertEqual(result.filtered, {})
        self.assertEqual(result.next_cursor, "cur-2")
        self.assertEqual(len(result.records), 1)
        record = result.records[0]
        self.assertEqual(record.source_native_id, "uuid-1")
        self.assertEqual(record.guid, "uuid-1")
        self.assertEqual(
            record.link,
            "https://finance.yahoo.com/news/x-1.html")
        self.assertEqual(record.description, "Example summary.")
        self.assertEqual(record.body_source, "yahoo-nexus-summary")
        self.assertEqual(record.tickers, ("AAPL", "MSFT"))
        self.assertEqual(record.source_name, "Example Wire")
        self.assertTrue(record.pub_date_raw.endswith("Z"))
        # Summary depth must never skip scraping.
        self.assertNotIn(record.body_source, FEED_BODY_DEPTHS)

    def test_premium_hosted_outlink_video_filtered(self):
        result = parse_yahoo_nexus_news(envelope([
            story(uuid="p", isPremiumNews=True),
            story(uuid="h", isHosted=True),
            story(uuid="o", type="Outlink"),
            story(uuid="v", type="Video"),
            story(uuid="ok"),
        ]))
        self.assertEqual([r.source_native_id
                          for r in result.records], ["ok"])
        self.assertEqual(result.filtered, {
            "premium": 1, "hosted": 1,
            "outlink": 1, "video": 1})

    def test_unknown_type_and_flags_fail_closed(self):
        missing = story(uuid="m")
        del missing["isPremiumNews"]
        result = parse_yahoo_nexus_news(envelope([
            story(uuid="u", type="Gallery"),
            story(uuid="n", type=None),
            missing,
            story(uuid="s", isHosted="false"),
        ]))
        self.assertEqual(result.records, [])
        self.assertEqual(result.filtered, {
            "unknown_type": 2, "unknown_flags": 2})

    def test_missing_fields_are_counted_terminal(self):
        result = parse_yahoo_nexus_news(envelope([
            story(uuid=""),
            story(uuid="t", title=" "),
            story(uuid="l", canonicalUrl=""),
            story(uuid="d", displayTime="not-a-time"),
            "not-a-dict",
        ]))
        self.assertEqual(result.records, [])
        self.assertEqual(
            [(f["field"], f["terminal"])
             for f in result.failures],
            [("uuid", True), ("title", True),
             ("canonicalUrl", True), ("displayTime", True),
             ("story", True)])

    def test_preview_url_never_substituted_for_link(self):
        result = parse_yahoo_nexus_news(envelope([
            story(canonicalUrl=None)]))
        self.assertEqual(result.records, [])
        self.assertEqual(result.failures[0]["field"],
                         "canonicalUrl")

    def test_duplicate_uuid_keeps_first_counts_rest(self):
        result = parse_yahoo_nexus_news(envelope([
            story(title="First"), story(title="Second")]))
        self.assertEqual([r.title for r in result.records],
                         ["First"])
        self.assertEqual(result.filtered, {"duplicate_uuid": 1})

    def test_display_time_forms(self):
        for value in (1798620000, 1798620000000, "1798620000",
                      "2026-12-30T10:00:00Z"):
            result = parse_yahoo_nexus_news(envelope([
                story(displayTime=value)]))
            self.assertEqual(len(result.records), 1, value)
            self.assertTrue(
                result.records[0].pub_date_raw.endswith("Z"))

    def test_envelope_shape_breaks_raise_not_silent_zero(self):
        for payload in (b"not json",
                        b'{"errors":[{"message":"x"}]}',
                        b'{"data":{}}',
                        b'{"data":{"other":[]}}',
                        b'{"data":{"finance-US-en-US-ticker-news"'
                        b':{"nope":[]}}}',
                        b'"just a string"'):
            with self.assertRaises(FeedParseError, msg=payload):
                parse_yahoo_nexus_news(payload)

    def test_invalid_canonical_url_filtered_fail_closed(self):
        # Data #379 nit (2), scheme/host half: a Story claiming
        # Yahoo-hosted must carry an https *.yahoo.com link, or
        # it is counted and filtered before any body fetch.
        bad = [
            "http://finance.yahoo.com/news/x.html",
            "https://example.com/news/x.html",
            "https://finance.yahoo.com.evil.com/news/x.html",
            "https://evil-yahoo.com/news/x.html",
            "https://user:pass@finance.yahoo.com/news/x.html",
            "javascript:alert(1)",
            "//finance.yahoo.com/news/x.html",
        ]
        result = parse_yahoo_nexus_news(envelope(
            [story(uuid="bad-%d" % i, canonicalUrl=url)
             for i, url in enumerate(bad)]
            + [story(uuid="ok-ca",
                     canonicalUrl="https://ca.finance.yahoo.com"
                     "/news/x.html"),
               story(uuid="ok-www",
                     canonicalUrl="https://www.yahoo.com"
                     "/news/x.html")]))
        self.assertEqual(
            [r.source_native_id for r in result.records],
            ["ok-ca", "ok-www"])
        self.assertEqual(result.filtered,
                         {"invalid_canonical_url": len(bad)})
        self.assertEqual(result.failures, [])

    def test_bare_top_level_list_raises_not_accepted(self):
        # Data #379 nit (1): the cited shape is the alias
        # envelope; a bare list is broader than cited and must
        # surface at smoke, not parse as a page.
        with self.assertRaises(FeedParseError):
            parse_yahoo_nexus_news(
                json.dumps([story()]).encode())

    def test_non_string_cursor_raises_not_dropped(self):
        # Data #379 nit (3): a present non-string cursor is a
        # shape break to pin at smoke, never silent truncation;
        # null is the conventional no-next-page and parses.
        for cursor in (12345, {"next": "x"}, ["x"], True):
            with self.assertRaises(FeedParseError, msg=cursor):
                parse_yahoo_nexus_news(
                    envelope([story()], cursor=cursor))
        result = parse_yahoo_nexus_news(
            envelope([story()], cursor=None))
        self.assertEqual(result.next_cursor, "")
        self.assertEqual(len(result.records), 1)

    def test_empty_page_is_empty_not_error(self):
        result = parse_yahoo_nexus_news(envelope([]))
        self.assertEqual(result.records, [])
        self.assertEqual(result.failures, [])


class YahooBodyExtractionTestCase(unittest.TestCase):
    def test_full_article_extracts_as_full_text(self):
        body = " ".join(["Market moving sentence."] * 40)
        html = ("<html><body><article><p>%s</p></article>"
                "</body></html>" % body)
        text, body_source, _method = extract_yahoo_body(
            html, "List summary.")
        self.assertIn("Market moving sentence.", text)
        self.assertEqual(body_source, "yahoo-html-full-text")

    def test_shell_falls_back_to_summary_only_stamp(self):
        html = ("<html><body><div>Loading...</div>"
                "</body></html>")
        text, body_source, _method = extract_yahoo_body(
            html, "List summary.")
        self.assertEqual(text, "List summary.")
        self.assertEqual(body_source, "yahoo-summary-only")
        self.assertNotIn(body_source, FEED_BODY_DEPTHS)


class YahooRegistryDormantTestCase(unittest.TestCase):
    def test_yahoo_stays_registered_disabled(self):
        registry = load_registry()
        yahoo = [s for s in registry["sources"]
                 if s["family"] == "yahoo-finance"]
        self.assertEqual(len(yahoo), 1)
        self.assertFalse(yahoo[0]["enabled"])
        self.assertIn("nexus", yahoo[0]["notes"])
        self.assertIn("DISABLED", yahoo[0]["notes"])


if __name__ == "__main__":
    unittest.main()
