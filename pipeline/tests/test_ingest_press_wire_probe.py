"""Press-wire bot-UA/raw-XML probe (Ben Jan 1, 2027 via
Primary; Primary scoping #pipeline ts 1798866425.795949).

Pins: hardcoded GNW/PR targets only, same-host redirect
bound, robots verdict via the scraper parser, raw-XML shape
(element inventory/namespaces, description vs
content:encoded lengths, guid uniqueness, category counts)
with no item text retained, article sample only on-host
under the article prefix, workflow dispatch-only with no
inputs/secrets.
"""
import os
import re
import unittest

from pipeline.ingest import press_wire_probe_actions as probe

REPO_ROOT = os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))))

GNW_FEED = (
    b'<?xml version="1.0"?><rss version="2.0" '
    b'xmlns:content="http://purl.org/rss/1.0/modules/content/" '
    b'xmlns:dc="http://purl.org/dc/elements/1.1/">'
    b"<channel><title>GlobeNewswire - News About Public "
    b"Companies</title>"
    b"<item><title>Acme Q4 results</title>"
    b"<link>https://www.globenewswire.com/news-release/2027"
    b"/01/02/1/0/en/acme.html</link>"
    b"<guid isPermaLink=\"false\">gnw-1</guid>"
    b"<pubDate>Sat, 02 Jan 2027 12:00:00 GMT</pubDate>"
    b"<description>Short excerpt.</description>"
    b"<content:encoded><![CDATA[<p>Full release body "
    b"text here, longer than the excerpt.</p>]]>"
    b"</content:encoded>"
    b"<dc:contributor>Acme Corp</dc:contributor>"
    b"<category>Earnings Releases and Operating Results"
    b"</category></item>"
    b"<item><title>Beta signs contract</title>"
    b"<link>https://www.globenewswire.com/news-release/2027"
    b"/01/02/2/0/en/beta.html</link>"
    b"<guid isPermaLink=\"false\">gnw-1</guid>"
    b"<pubDate>Sat, 02 Jan 2027 11:00:00 GMT</pubDate>"
    b"<description>Another excerpt, a bit longer.</"
    b"description>"
    b"<category>Contracts</category></item>"
    b"</channel></rss>")

ARTICLE = (
    b"<html><body><article><p>" + b"Release body words. " * 40
    + b"</p></article></body></html>")


def fake_fetch_factory(overrides=None):
    calls = []

    def fetch(url, max_bytes):
        calls.append(url)
        if overrides and url in overrides:
            return overrides[url]
        if url.endswith("/robots.txt"):
            return 200, {"Content-Type": "text/plain"}, \
                b"User-agent: *\nDisallow: /api/\n"
        if "globenewswire" in url and "/RssFeed/" in url:
            return 200, {"Content-Type": "application/rss+xml"}, \
                GNW_FEED
        if "prnewswire" in url and url.endswith(".rss"):
            return 403, {"Content-Type": "text/html"}, \
                b"bot wall"
        if "/news-release/" in url:
            return 200, {"Content-Type": "text/html"}, ARTICLE
        raise AssertionError("unexpected fetch %s" % url)

    return fetch, calls


class PressWireProbeTestCase(unittest.TestCase):
    def test_targets_hardcoded_gnw_and_prn_only(self):
        self.assertEqual(
            [w["wire"] for w in probe.WIRES],
            ["globenewswire", "prnewswire"])
        for wire in probe.WIRES:
            self.assertTrue(
                wire["feed_url"].startswith(
                    "https://%s/" % wire["host"]))
            self.assertTrue(
                wire["robots_url"].startswith(
                    "https://%s/" % wire["host"]))

    def test_probe_report_shape_and_no_text_retained(self):
        fetch, calls = fake_fetch_factory()
        report = probe.probe(fetch=fetch)
        self.assertEqual(report["writes_attempted"], 0)
        gnw, prn = report["wires"]
        self.assertTrue(gnw["robots"]["verdict"]["feed"]
                        ["allowed"])
        self.assertTrue(gnw["robots"]["verdict"]
                        ["article_prefix"]["allowed"])
        shape = gnw["feed"]["shape"]
        self.assertEqual(shape["item_count"], 2)
        self.assertEqual(shape["guid_present"], 2)
        self.assertEqual(shape["guid_unique"], 1)
        self.assertEqual(shape["pubdate_parseable"], 2)
        self.assertEqual(
            shape["category_counts"][
                "Earnings Releases and Operating Results"], 1)
        self.assertIsNotNone(shape["content_encoded_chars"])
        self.assertEqual(
            shape["content_encoded_chars"]["count"], 1)
        self.assertIn(
            "{http://purl.org/dc/elements/1.1/}contributor",
            shape["item_element_presence"])
        self.assertGreater(
            gnw["article_sample"]["extracted_chars"], 200)
        # PRN feed bot-wall is evidence, not a crash, and no
        # article fetch is attempted without a parsed feed.
        self.assertEqual(prn["feed"]["http_status"], 403)
        self.assertIsNone(prn["feed"]["shape"])
        self.assertFalse(prn["article_sample"]["attempted"])
        # No item/article text anywhere in the report.
        import json
        text = json.dumps(report)
        self.assertNotIn("Acme Q4 results", text)
        self.assertNotIn("Release body words", text)
        self.assertNotIn("_body", text)

    def test_robots_disallow_named_for_feed_path(self):
        wire = probe.WIRES[1]
        fetch, _ = fake_fetch_factory(overrides={
            wire["robots_url"]: (
                200, {"Content-Type": "text/plain"},
                b"User-agent: *\nDisallow: /rss/\n"
                b"Crawl-delay: 30\n")})
        result = probe.probe_wire(wire, fetch=fetch)
        verdict = result["robots"]["verdict"]
        self.assertFalse(verdict["feed"]["allowed"])
        self.assertEqual(
            verdict["feed"]["matched_rule"],
            {"allow": False, "pattern": "/rss/"})
        self.assertTrue(verdict["article_prefix"]["allowed"])
        self.assertEqual(verdict["crawl_delay_seconds"], 30.0)

    def test_cross_host_redirect_refused_not_chased(self):
        wire = probe.WIRES[0]
        fetch, calls = fake_fetch_factory(overrides={
            wire["feed_url"]: (
                302, {"Location":
                      "https://evil.example.com/feed"}, b"")})
        result = probe.probe_wire(wire, fetch=fetch)
        self.assertEqual(
            result["feed"]["redirect_refusal"],
            "out_of_scope_host")
        self.assertNotIn(
            "https://evil.example.com/feed", calls)
        self.assertIsNone(result["feed"]["shape"])

    def test_article_link_off_host_refused(self):
        wire = probe.WIRES[0]
        feed = GNW_FEED.replace(
            b"https://www.globenewswire.com/news-release/2027"
            b"/01/02/1/0/en/acme.html",
            b"https://evil.example.com/news-release/x")
        fetch, calls = fake_fetch_factory(overrides={
            wire["feed_url"]: (
                200, {"Content-Type": "application/rss+xml"},
                feed)})
        result = probe.probe_wire(wire, fetch=fetch)
        self.assertFalse(result["article_sample"]["attempted"])
        self.assertEqual(
            result["article_sample"]["refusal"],
            "out_of_scope_host")
        self.assertFalse(
            any("evil.example.com" in c for c in calls))

    def test_malformed_feed_named_not_crash(self):
        shape = probe.feed_shape(b"<rss><channel><item>")
        self.assertIsNotNone(shape["parse_error"])
        self.assertEqual(shape["item_count"], 0)

    def test_workflow_dispatch_only_no_inputs_no_secrets(self):
        path = os.path.join(
            REPO_ROOT, ".github", "workflows",
            "pipeline-press-wire-probe.yml")
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("workflow_dispatch:", text)
        self.assertNotIn("inputs:", text)
        self.assertNotIn("secrets.", text)
        self.assertNotIn("vars.", text)
        self.assertIn("contents: read", text)
        for line in text.splitlines():
            self.assertIsNone(
                re.match(r"\s*(schedule|push)\s*:", line),
                "trigger found: %r" % line)


if __name__ == "__main__":
    unittest.main()
