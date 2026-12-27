"""Tests for pipeline/ingest/normalize.py — structural normalization.

Golden normalized output for one fixture item. Normalization is
structural only: identity, provenance, timestamps with precision
preserved, versions. No AI and no semantic judgement at ingest.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest.normalize import (  # noqa: E402
    CODE_VERSION,
    SCHEMA_VERSION,
    build_normalized_record,
    build_raw_observation,
)
from pipeline.ingest.rss import parse_rss  # noqa: E402

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "fixtures")

FEED_URL = ("https://news.google.com/rss/search"
            "?q=earnings+guidance&hl=en-US&gl=US&ceid=US:en")
FETCHED_AT = "2026-12-21T16:04:33Z"


def basic_item(index=0):
    with open(os.path.join(FIXTURES, "google-news-basic.xml"),
              "rb") as fh:
        return parse_rss(fh.read(), "google-news").records[index]


class GoldenRecordTestCase(unittest.TestCase):
    def test_golden_normalized_record(self):
        record = build_normalized_record(
            basic_item(0), source="google-news", feed_url=FEED_URL,
            fetched_at=FETCHED_AT, registry_version="registry/v1",
            source_id="google-news-earnings-guidance")
        self.assertEqual(record, {
            "record_id":
                "789a42f647b7a2e1f755f19015a6fa847e65b0a42ccab92cccc7984862"
                "7c1f25",
            "schema_version": "normalized/v1",
            "source": "google-news",
            "source_native_id": "gn-0001-acme-guidance",
            "canonical_url":
                "https://publisher.example/news/acme-raises-guidance"
                "?foo=bar",
            "content_hash":
                "sha256:73f4605fda067a8b7261576303ba6f88dfa98dc037d64c143"
                "936afeccd321846",
            "content_hash_version": "content-hash/v1",
            "canonicalizer_version": "canonicalizer/v1",
            "title": "Acme Corp raises full-year guidance after "
                     "strong quarter",
            "snippet": "Acme Corp lifted its full-year outlook on "
                       "Monday, citing demand.",
            "published_at_raw": "Mon, 21 Dec 2026 15:04:33 GMT",
            "published_at_precision": "timestamp",
            "fetched_at": FETCHED_AT,
            "version": 1,
            "previous_version": None,
            "registry_version": "registry/v1",
            "code_version": "ingest/v1",
            "tickers": [],
            "provenance": {
                "source_id": "google-news-earnings-guidance",
                "outlet_name": "Publisher Example",
                "outlet_url": "https://publisher.example/",
                "feed_url": FEED_URL,
                "feed_item_guid": "gn-0001-acme-guidance",
                "body_source": "",
            },
        })

    def test_date_only_precision_preserved(self):
        record = build_normalized_record(
            basic_item(1), source="google-news", feed_url=FEED_URL,
            fetched_at=FETCHED_AT, registry_version="registry/v1",
            source_id="google-news-earnings-guidance")
        self.assertEqual(record["published_at_raw"], "2026-12-21")
        self.assertEqual(record["published_at_precision"], "date")

    def test_versions(self):
        self.assertEqual(SCHEMA_VERSION, "normalized/v1")
        self.assertEqual(CODE_VERSION, "ingest/v1")

    def test_version_linking(self):
        first = build_normalized_record(
            basic_item(0), source="google-news", feed_url=FEED_URL,
            fetched_at=FETCHED_AT, registry_version="registry/v1",
            source_id="google-news-earnings-guidance")
        with open(os.path.join(FIXTURES, "google-news-edited.xml"),
                  "rb") as fh:
            edited = parse_rss(fh.read(), "google-news").records[0]
        second = build_normalized_record(
            edited, source="google-news", feed_url=FEED_URL,
            fetched_at="2026-12-21T16:19:33Z",
            registry_version="registry/v1", version=2,
            previous_version={
                "content_hash": first["content_hash"],
                "fetched_at": first["fetched_at"],
            }, source_id="google-news-earnings-guidance")
        # Same identity, new version: never a silent refresh.
        self.assertEqual(second["record_id"], first["record_id"])
        self.assertEqual(second["version"], 2)
        self.assertNotEqual(second["content_hash"],
                            first["content_hash"])
        self.assertEqual(second["previous_version"]["content_hash"],
                         first["content_hash"])
        self.assertEqual(second["published_at_raw"],
                         first["published_at_raw"])


class RawObservationTestCase(unittest.TestCase):
    def test_raw_observation_keeps_raw_fields(self):
        raw = build_raw_observation(
            basic_item(0), source="google-news", feed_url=FEED_URL,
            fetched_at=FETCHED_AT,
            source_id="google-news-earnings-guidance")
        self.assertEqual(raw["source"], "google-news")
        # Registry attribution + outlet provenance survive to raw.
        self.assertEqual(raw["source_id"],
                         "google-news-earnings-guidance")
        self.assertEqual(raw["outlet_name"], "Publisher Example")
        self.assertEqual(raw["outlet_url"], "https://publisher.example/")
        self.assertEqual(raw["source_native_id"], "gn-0001-acme-guidance")
        self.assertEqual(raw["fetched_at"], FETCHED_AT)
        self.assertEqual(raw["feed_url"], FEED_URL)
        # Raw link keeps tracking params; canonicalization is the
        # normalized layer's job, not the raw layer's.
        self.assertIn("utm_source=google", raw["link"])
        self.assertEqual(raw["record_id"],
                         build_normalized_record(
                             basic_item(0), source="google-news",
                             feed_url=FEED_URL, fetched_at=FETCHED_AT,
                             registry_version="registry/v1",
                             source_id="google-news-earnings-guidance"
                             )["record_id"])


class SourceIdRequiredTestCase(unittest.TestCase):
    """PR 2 (Data nit on PR #276): source_id is a required kwarg —
    a blank attribution must be impossible, not a silent default."""

    def test_normalized_requires_source_id(self):
        with self.assertRaises(TypeError):
            build_normalized_record(
                basic_item(0), source="google-news", feed_url=FEED_URL,
                fetched_at=FETCHED_AT, registry_version="registry/v1")

    def test_raw_requires_source_id(self):
        with self.assertRaises(TypeError):
            build_raw_observation(
                basic_item(0), source="google-news", feed_url=FEED_URL,
                fetched_at=FETCHED_AT)

    def test_empty_source_id_rejected(self):
        with self.assertRaises(ValueError):
            build_normalized_record(
                basic_item(0), source="google-news", feed_url=FEED_URL,
                fetched_at=FETCHED_AT, registry_version="registry/v1",
                source_id="")
        with self.assertRaises(ValueError):
            build_raw_observation(
                basic_item(0), source="google-news", feed_url=FEED_URL,
                fetched_at=FETCHED_AT, source_id="  ")


class MalformedLinkRawRetentionTestCase(unittest.TestCase):
    """PR 2 (Data nit): raw retains the malformed link verbatim so a
    later canonicalizer fix can replay it; normalized still excludes
    it (terminal failure in run.py)."""

    def test_raw_keeps_malformed_link_verbatim(self):
        item = basic_item(0)
        item.link = "https://publisher.example:99999/news/bad"
        raw = build_raw_observation(
            item, source="google-news", feed_url=FEED_URL,
            fetched_at=FETCHED_AT,
            source_id="google-news-earnings-guidance")
        self.assertEqual(raw["link"],
                         "https://publisher.example:99999/news/bad")
        self.assertIsNone(raw["record_id"])
        self.assertTrue(raw["malformed_link"])
        self.assertEqual(raw["source_id"],
                         "google-news-earnings-guidance")
        self.assertEqual(raw["title"], item.title)

    def test_valid_raw_not_flagged_malformed(self):
        raw = build_raw_observation(
            basic_item(0), source="google-news", feed_url=FEED_URL,
            fetched_at=FETCHED_AT,
            source_id="google-news-earnings-guidance")
        self.assertFalse(raw["malformed_link"])
        self.assertIsNotNone(raw["record_id"])


if __name__ == "__main__":
    unittest.main()
