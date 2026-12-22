"""Tests for pipeline/ingest/canonical.py — canonicalizer v1.

Dedupe keys (design §6): source item ID, canonical URL, versioned
content hash. Canonicalization is versioned; v1 strips tracking
parameters and fragments, lowercases scheme/host, and sorts the
remaining query parameters.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest.canonical import (  # noqa: E402
    CANONICALIZER_VERSION,
    InvalidUrlError,
    CONTENT_HASH_VERSION,
    canonicalize_url,
    content_hash,
    record_id,
)


class CanonicalizeUrlTestCase(unittest.TestCase):
    def test_strips_tracking_params_and_fragment(self):
        self.assertEqual(
            canonicalize_url(
                "https://publisher.example/news/acme-raises-guidance"
                "?utm_source=google&utm_medium=rss&foo=bar#section"),
            "https://publisher.example/news/acme-raises-guidance?foo=bar")

    def test_strips_gclid_fbclid(self):
        self.assertEqual(
            canonicalize_url(
                "https://publisher.example/a?gclid=abc&fbclid=def&x=1"),
            "https://publisher.example/a?x=1")

    def test_sorts_query_params(self):
        self.assertEqual(
            canonicalize_url("https://other.example/articles/gamma?b=2&a=1"),
            "https://other.example/articles/gamma?a=1&b=2")

    def test_lowercases_scheme_and_host(self):
        self.assertEqual(
            canonicalize_url("HTTPS://PUBLISHER.EXAMPLE/News/Acme"),
            "https://publisher.example/News/Acme")

    def test_strips_default_port(self):
        self.assertEqual(
            canonicalize_url("https://publisher.example:443/a"),
            "https://publisher.example/a")

    def test_strips_trailing_slash(self):
        self.assertEqual(
            canonicalize_url("https://publisher.example/news/acme/"),
            "https://publisher.example/news/acme")

    def test_root_path_kept(self):
        self.assertEqual(
            canonicalize_url("https://publisher.example/"),
            "https://publisher.example/")

    def test_same_story_different_tracking_same_canonical(self):
        a = canonicalize_url(
            "https://publisher.example/a?utm_source=google&x=1")
        b = canonicalize_url(
            "https://publisher.example/a?utm_source=bing&x=1")
        self.assertEqual(a, b)

    def test_strips_userinfo(self):
        self.assertEqual(
            canonicalize_url(
                "https://user:pass@publisher.example/news/acme"),
            "https://publisher.example/news/acme")

    def test_ipv6_host_keeps_brackets(self):
        self.assertEqual(
            canonicalize_url("https://[2001:db8::1]:8443/a"),
            "https://[2001:db8::1]:8443/a")
        self.assertEqual(
            canonicalize_url("https://[2001:db8::1]/a"),
            "https://[2001:db8::1]/a")

    def test_malformed_links_raise_invalid_url(self):
        for bad in ("https://publisher.example:99999/a",
                    "https://publisher.example:notaport/a",
                    "https:///no-host",
                    "not-a-url",
                    "ftp://publisher.example/a"):
            with self.assertRaises(InvalidUrlError, msg=bad):
                canonicalize_url(bad)

    def test_version_constant(self):
        self.assertEqual(CANONICALIZER_VERSION, "canonicalizer/v1")
        self.assertEqual(CONTENT_HASH_VERSION, "content-hash/v1")


class ContentHashTestCase(unittest.TestCase):
    def test_hash_is_versioned_sha256(self):
        digest = content_hash("Title", "Body text.")
        self.assertTrue(digest.startswith("sha256:"))
        self.assertEqual(len(digest), len("sha256:") + 64)

    def test_whitespace_normalized(self):
        self.assertEqual(content_hash("  Title  ", "Body   text."),
                         content_hash("Title", "Body text."))

    def test_title_or_body_change_changes_hash(self):
        base = content_hash("Title", "Body.")
        self.assertNotEqual(base, content_hash("Title!", "Body."))
        self.assertNotEqual(base, content_hash("Title", "Body!"))

    def test_empty_body_hashes(self):
        self.assertTrue(content_hash("Title", "").startswith("sha256:"))


class RecordIdTestCase(unittest.TestCase):
    def test_deterministic_and_stable(self):
        first = record_id("google-news", "gn-0001",
                          "https://publisher.example/a")
        second = record_id("google-news", "gn-0001",
                           "https://publisher.example/a")
        self.assertEqual(first, second)
        self.assertEqual(len(first), 64)

    def test_identity_fields_all_matter(self):
        base = record_id("google-news", "gn-0001",
                         "https://publisher.example/a")
        self.assertNotEqual(
            base, record_id("other", "gn-0001",
                            "https://publisher.example/a"))
        self.assertNotEqual(
            base, record_id("google-news", "gn-0002",
                            "https://publisher.example/a"))
        self.assertNotEqual(
            base, record_id("google-news", "gn-0001",
                            "https://publisher.example/b"))


if __name__ == "__main__":
    unittest.main()
