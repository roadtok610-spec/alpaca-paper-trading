"""Tests for pipeline/ingest/rss.py — RSS 2.0 parsing to raw observations.

Malformed items are recorded as terminal failures with a reason, never
silently dropped (plan Phase 1). A malformed feed fails the whole parse.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest.rss import (  # noqa: E402
    FeedParseError,
    parse_rss,
    pub_date_precision,
)

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "fixtures")


def read_fixture(name):
    with open(os.path.join(FIXTURES, name), "rb") as fh:
        return fh.read()


class ParseBasicTestCase(unittest.TestCase):
    def test_three_items_parsed(self):
        result = parse_rss(read_fixture("google-news-basic.xml"),
                           "google-news")
        self.assertEqual(len(result.records), 3)
        self.assertEqual(result.failures, [])

    def test_item_fields(self):
        item = parse_rss(read_fixture("google-news-basic.xml"),
                         "google-news").records[0]
        self.assertEqual(item.source_native_id, "gn-0001-acme-guidance")
        self.assertEqual(item.title,
                         "Acme Corp raises full-year guidance after "
                         "strong quarter")
        self.assertIn("utm_source=google", item.link)
        self.assertEqual(
            item.description,
            "Acme Corp lifted its full-year outlook on Monday, citing "
            "demand.")
        self.assertEqual(item.pub_date_raw,
                         "Mon, 21 Dec 2026 15:04:33 GMT")

    def test_guid_falls_back_to_link(self):
        feed = (b'<?xml version="1.0"?><rss version="2.0"><channel>'
                b'<item><title>T</title>'
                b'<link>https://publisher.example/only-link</link>'
                b'</item></channel></rss>')
        item = parse_rss(feed, "google-news").records[0]
        self.assertEqual(item.source_native_id,
                         "https://publisher.example/only-link")

    def test_empty_feed_parses_to_zero_records(self):
        feed = (b'<?xml version="1.0"?><rss version="2.0"><channel>'
                b'<title>Empty</title></channel></rss>')
        result = parse_rss(feed, "google-news")
        self.assertEqual(result.records, [])
        self.assertEqual(result.failures, [])


class ParseMalformedTestCase(unittest.TestCase):
    def test_malformed_items_are_failures_not_drops(self):
        result = parse_rss(read_fixture("google-news-malformed.xml"),
                           "google-news")
        self.assertEqual(len(result.records), 1)
        self.assertEqual(result.records[0].source_native_id,
                         "gn-0012-epsilon-narrows")
        self.assertEqual(len(result.failures), 2)
        reasons = {(f["reason"], f["field"]) for f in result.failures}
        self.assertEqual(reasons, {("missing_required_field", "link"),
                                   ("missing_required_field", "title")})
        for failure in result.failures:
            self.assertIn("item_index", failure)
            self.assertEqual(failure["terminal"], True)

    def test_broken_xml_fails_whole_feed(self):
        with self.assertRaises(FeedParseError):
            parse_rss(read_fixture("google-news-broken.xml"),
                      "google-news")

    def test_empty_bytes_fail(self):
        with self.assertRaises(FeedParseError):
            parse_rss(b"", "google-news")


class PubDatePrecisionTestCase(unittest.TestCase):
    def test_rfc2822_is_timestamp(self):
        self.assertEqual(pub_date_precision("Mon, 21 Dec 2026 15:04:33 GMT"),
                         "timestamp")

    def test_date_only_stays_date(self):
        # Date-only is never upgraded to a timestamp (design §6).
        self.assertEqual(pub_date_precision("2026-12-21"), "date")

    def test_missing_or_garbage_is_unknown(self):
        self.assertEqual(pub_date_precision(""), "unknown")
        self.assertEqual(pub_date_precision(None), "unknown")
        self.assertEqual(pub_date_precision("not a date"), "unknown")

    def test_fixture_date_only_item(self):
        item = parse_rss(read_fixture("google-news-basic.xml"),
                         "google-news").records[1]
        self.assertEqual(item.pub_date_raw, "2026-12-21")
        self.assertEqual(pub_date_precision(item.pub_date_raw), "date")


if __name__ == "__main__":
    unittest.main()
