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

    def test_feed_skipped_when_robots_disallows_feed(self):
        # BLOCK 1: the verdict gates the fetch -- a disallow
        # is learned and the feed is never requested.
        wire = probe.WIRES[1]
        fetch, calls = fake_fetch_factory(overrides={
            wire["robots_url"]: (
                200, {"Content-Type": "text/plain"},
                b"User-agent: *\nDisallow: /rss/\n")})
        result = probe.probe_wire(wire, fetch=fetch)
        self.assertTrue(result["feed"]["skipped"])
        self.assertEqual(result["feed"]["skip_reason"],
                         "robots_disallowed")
        self.assertNotIn(wire["feed_url"], calls)
        self.assertIsNone(result["feed"]["shape"])
        self.assertFalse(result["article_sample"]["attempted"])
        self.assertEqual(result["article_sample"]["refusal"],
                         "robots_disallowed")

    def test_feed_fetched_when_no_robots_file(self):
        # A 404 robots file is not a disallow: the feed
        # still fetches.
        wire = probe.WIRES[0]
        fetch, calls = fake_fetch_factory(overrides={
            wire["robots_url"]: (
                404, {"Content-Type": "text/plain"}, b"")})
        result = probe.probe_wire(wire, fetch=fetch)
        self.assertEqual(
            result["robots"]["verdict"]["fetch_verdict"],
            "no_robots_file")
        self.assertIn(wire["feed_url"], calls)
        self.assertEqual(result["feed"]["http_status"], 200)

    def test_feed_skipped_when_robots_unavailable(self):
        wire = probe.WIRES[0]
        fetch, calls = fake_fetch_factory(overrides={
            wire["robots_url"]: (
                500, {"Content-Type": "text/plain"}, b"")})
        result = probe.probe_wire(wire, fetch=fetch)
        self.assertEqual(result["feed"]["skip_reason"],
                         "robots_unavailable")
        self.assertNotIn(wire["feed_url"], calls)
        self.assertFalse(result["article_sample"]["attempted"])
        self.assertEqual(result["article_sample"]["refusal"],
                         "robots_unavailable")

    def test_redirect_hop_rechecked_against_robots(self):
        # BLOCK 1: a same-host redirect hop into a
        # disallowed path is reported, never requested.
        wire = probe.WIRES[0]
        target = ("https://www.globenewswire.com/blocked/feed")
        fetch, calls = fake_fetch_factory(overrides={
            wire["robots_url"]: (
                200, {"Content-Type": "text/plain"},
                b"User-agent: *\nDisallow: /blocked/\n"),
            wire["feed_url"]: (
                302, {"Location": target}, b"")})
        result = probe.probe_wire(wire, fetch=fetch)
        self.assertEqual(
            result["feed"]["redirect_refusal"],
            "robots_disallowed")
        self.assertEqual(result["feed"]["refused_url"], target)
        self.assertNotIn(target, calls)

    def test_redirect_refusals_pinned(self):
        wire = probe.WIRES[0]
        cases = [
            ("http://www.globenewswire.com/feed",
             "not_https"),
            ("https://user@www.globenewswire.com/feed",
             "userinfo"),
            ("https://www.globenewswire.com:8443/feed",
             "non_default_port"),
        ]
        for target, reason in cases:
            fetch, calls = fake_fetch_factory(overrides={
                wire["feed_url"]: (
                    302, {"Location": target}, b"")})
            result = probe.probe_wire(wire, fetch=fetch)
            self.assertEqual(
                result["feed"]["redirect_refusal"], reason,
                target)
            self.assertNotIn(target, calls)

    def test_crawl_delay_paced_then_exceeded_skips(self):
        wire = probe.WIRES[0]
        sleeps = []
        fetch, calls = fake_fetch_factory(overrides={
            wire["robots_url"]: (
                200, {"Content-Type": "text/plain"},
                b"User-agent: *\nCrawl-delay: 10\n")})
        result = probe.probe_wire(
            wire, fetch=fetch,
            sleep=sleeps.append,
            clock=lambda: 1000.0)
        self.assertIn(10.0, sleeps)
        self.assertEqual(result["feed"]["http_status"], 200)
        # Above the scraper's 60s cap: the feed is skipped,
        # never fetched, never stalled.
        fetch2, calls2 = fake_fetch_factory(overrides={
            wire["robots_url"]: (
                200, {"Content-Type": "text/plain"},
                b"User-agent: *\nCrawl-delay: 120\n")})
        result2 = probe.probe_wire(wire, fetch=fetch2)
        self.assertEqual(result2["feed"]["skip_reason"],
                         "crawl_delay_exceeded")
        self.assertNotIn(wire["feed_url"], calls2)

    def test_crawl_delay_invalid_skips_feed(self):
        wire = probe.WIRES[0]
        fetch, calls = fake_fetch_factory(overrides={
            wire["robots_url"]: (
                200, {"Content-Type": "text/plain"},
                b"User-agent: *\nCrawl-delay: banana\n")})
        result = probe.probe_wire(wire, fetch=fetch)
        self.assertEqual(result["feed"]["skip_reason"],
                         "crawl_delay_invalid")
        self.assertNotIn(wire["feed_url"], calls)

    def test_article_link_disallowed_by_robots(self):
        # BLOCK 1: the article link itself must be allowed,
        # not just under the prefix.
        wire = probe.WIRES[0]
        fetch, calls = fake_fetch_factory(overrides={
            wire["robots_url"]: (
                200, {"Content-Type": "text/plain"},
                b"User-agent: *\nDisallow: /news-release/\n")})
        result = probe.probe_wire(wire, fetch=fetch)
        self.assertEqual(result["feed"]["http_status"], 200)
        self.assertFalse(result["article_sample"]["attempted"])
        self.assertEqual(result["article_sample"]["refusal"],
                         "robots_disallowed")
        self.assertNotIn(
            "https://www.globenewswire.com/news-release/2027"
            "/01/02/1/0/en/acme.html", calls)

    def test_article_link_outside_prefix_refused(self):
        wire = probe.WIRES[0]
        feed = GNW_FEED.replace(
            b"/news-release/2027/01/02/1/0/en/acme.html",
            b"/news/2027/01/02/acme.html")
        fetch, calls = fake_fetch_factory(overrides={
            wire["feed_url"]: (
                200, {"Content-Type": "application/rss+xml"},
                feed)})
        result = probe.probe_wire(wire, fetch=fetch)
        self.assertFalse(result["article_sample"]["attempted"])
        self.assertEqual(
            result["article_sample"]["refusal"],
            "outside_article_prefix")

    def test_non200_article_carries_null_extracted_chars(self):
        wire = probe.WIRES[0]
        fetch, _ = fake_fetch_factory(overrides={
            "https://www.globenewswire.com/news-release/2027"
            "/01/02/1/0/en/acme.html": (
                403, {"Content-Type": "text/html"},
                b"bot wall")})
        result = probe.probe_wire(wire, fetch=fetch)
        self.assertTrue(result["article_sample"]["attempted"])
        self.assertEqual(
            result["article_sample"]["http_status"], 403)
        self.assertIsNone(
            result["article_sample"]["extracted_chars"])
        self.assertIsNone(
            result["article_sample"]["extract_method"])

    def test_mixed_naive_aware_pubdates_do_not_crash(self):
        # BLOCK 2: "-0000" parses naive, "GMT" aware;
        # max/min over the mix used to raise TypeError and
        # lose both wires' evidence with no report file.
        feed = (b'<?xml version="1.0"?><rss version="2.0">'
                b"<channel><title>T</title>"
                b"<item><pubDate>Sat, 02 Jan 2027 12:00:00 "
                b"-0000</pubDate></item>"
                b"<item><pubDate>Sat, 02 Jan 2027 11:00:00 "
                b"GMT</pubDate></item></channel></rss>")
        shape = probe.feed_shape(feed)
        self.assertEqual(shape["pubdate_parseable"], 2)
        self.assertIsNotNone(shape["pubdate_newest"])
        self.assertIsNotNone(shape["pubdate_oldest"])

    def test_description_counts_nested_markup_text(self):
        feed = (b'<?xml version="1.0"?><rss version="2.0">'
                b"<channel><title>T</title><item>"
                b"<description>Lead <b>bold bit</b> tail."
                b"</description></item></channel></rss>")
        shape = probe.feed_shape(feed)
        self.assertEqual(shape["description_chars"]["max"],
                         len("Lead bold bit tail."))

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
