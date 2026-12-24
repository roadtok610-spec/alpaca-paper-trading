"""Parser/scraper core tests (headline-first design record s5).

Offline only: fake no-follow transport, null writer, dry-run.
Nothing here touches the network or R2.
"""
import unittest
from datetime import datetime, timezone

from pipeline.ingest.caps import CapCounter
from pipeline.ingest.scraper import (
    EXTRACTOR_VERSION, ScraperError, body_key, extract_body,
    parse_robots, scrape_budget, scrape_survivors)
from pipeline.ingest.writer import NullWriter, WritePathUnavailable

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
LONG = " ".join(["earnings"] * 60)  # > MIN_BODY_CHARS
ARTICLE_HTML = (
    "<html><head><title>t</title></head><body>"
    "<nav><p>nav furniture that must not be extracted at all</p></nav>"
    "<article><h1>Headline</h1><p>%s</p><p>Second paragraph.</p>"
    "</article><footer><p>footer furniture</p></footer>"
    "</body></html>" % LONG)


class FakeTransport:
    """No-follow transport: exact URL -> (status, headers, body)."""

    def __init__(self, routes):
        self.routes = routes
        self.requested = []

    def get(self, url, headers, timeout):
        self.requested.append(url)
        assert headers["User-Agent"].startswith(
            "alpaca-paper-trading-news-ingest/")
        route = self.routes.get(url)
        if route is None:
            return 404, {}, b""
        if isinstance(route, Exception):
            raise route
        status, resp_headers, body = route
        if isinstance(body, str):
            body = body.encode("utf-8")
        return status, resp_headers, body


def survivor(article_id="abc123", url="https://example.com/story",
             outlet="Example News"):
    return {"article_id": article_id, "canonical_url": url,
            "outlet_name": outlet}


def ok_routes(article_url="https://example.com/story",
              robots="User-agent: *\nAllow: /\n", html=ARTICLE_HTML):
    return {
        "https://example.com/robots.txt": (200, {}, robots),
        article_url: (200, {"Content-Type": "text/html; charset=utf-8"},
                      html),
    }


class RobotsTestCase(unittest.TestCase):
    def test_disallow_and_allow_longest_match(self):
        rules = parse_robots(
            "User-agent: *\nDisallow: /private/\n"
            "Allow: /private/press/\n")
        self.assertFalse(rules.allowed("https://x.com/private/a"))
        self.assertTrue(rules.allowed("https://x.com/private/press/a"))
        self.assertTrue(rules.allowed("https://x.com/public/a"))

    def test_specific_group_beats_star(self):
        rules = parse_robots(
            "User-agent: *\nDisallow: /\n\n"
            "User-agent: alpaca-paper-trading-news-ingest\n"
            "Allow: /\nCrawl-delay: 5\n")
        self.assertTrue(rules.allowed("https://x.com/anything"))
        self.assertEqual(rules.crawl_delay(), 5.0)

    def test_wildcard_and_end_anchor(self):
        rules = parse_robots(
            "User-agent: *\nDisallow: /*?output=1$\n")
        self.assertFalse(rules.allowed("https://x.com/a?output=1"))
        self.assertTrue(rules.allowed("https://x.com/a?output=12"))

    def test_empty_disallow_allows_all(self):
        rules = parse_robots("User-agent: *\nDisallow:\n")
        self.assertTrue(rules.allowed("https://x.com/a"))


class ExtractionTestCase(unittest.TestCase):
    def test_article_scope_skips_furniture(self):
        text, method = extract_body(ARTICLE_HTML)
        self.assertEqual(method, "article")
        self.assertIn("Second paragraph.", text)
        self.assertNotIn("furniture", text)

    def test_json_ld_article_body_preferred_when_longer(self):
        html = ('<script type="application/ld+json">'
                '{"@type":"NewsArticle","articleBody":"%s"}'
                "</script><article><p>short</p></article>" % LONG)
        text, method = extract_body(html)
        self.assertEqual(method, "json_ld")
        self.assertEqual(text, LONG)

    def test_broken_json_ld_ignored(self):
        html = ('<script type="application/ld+json">{broken</script>'
                "<article><p>%s</p></article>" % LONG)
        text, method = extract_body(html)
        self.assertEqual(method, "article")
        self.assertIn("earnings", text)


class ScrapeRunTestCase(unittest.TestCase):
    def scrape(self, survivors, routes, writer=None, **kwargs):
        transport = FakeTransport(routes)
        report = scrape_survivors(
            survivors, transport, writer or NullWriter(),
            now=NOW, **kwargs)
        return report, transport

    def test_happy_path_dry_run_provenance_and_key(self):
        writer = NullWriter()
        report, _ = self.scrape([survivor()], ok_routes(), writer)
        self.assertEqual(report["scraped"], 1)
        self.assertTrue(report["complete"])
        self.assertEqual(report["writes_attempted"], 0)
        entry = report["results"][0]
        self.assertEqual(entry["key"], "bodies/2026-12-24/abc123.txt")
        self.assertEqual(entry["extractor"], EXTRACTOR_VERSION)
        self.assertEqual(writer.would_be[0]["key"], entry["key"])
        self.assertEqual(report["cap_usage"]["put_attempts"], 1)
        self.assertEqual(report["cap_usage"]["class_a_attempts"], 1)

    def test_record_id_shape_accepted(self):
        record = {"record_id": "rec9",
                  "canonical_url": "https://example.com/story",
                  "outlet_name": "Example News"}
        report, _ = self.scrape([record], ok_routes())
        self.assertEqual(report["results"][0]["article_id"], "rec9")

    def test_robots_disallowed_never_fetches_article(self):
        routes = ok_routes(robots="User-agent: *\nDisallow: /story\n")
        report, transport = self.scrape([survivor()], routes)
        self.assertEqual(report["results"][0]["reason"],
                         "robots_disallowed")
        self.assertNotIn("https://example.com/story",
                         transport.requested)
        self.assertEqual(report["failures_by_outlet"],
                         {"Example News": 1})

    def test_robots_404_means_no_restrictions(self):
        routes = {"https://example.com/story": (
            200, {"Content-Type": "text/html"}, ARTICLE_HTML)}
        report, _ = self.scrape([survivor()], routes)
        self.assertEqual(report["scraped"], 1)

    def test_robots_403_disallows_everything(self):
        routes = ok_routes()
        routes["https://example.com/robots.txt"] = (403, {}, "")
        report, transport = self.scrape([survivor()], routes)
        self.assertEqual(report["results"][0]["reason"],
                         "robots_disallowed")
        self.assertNotIn("https://example.com/story",
                         transport.requested)

    def test_robots_5xx_fails_closed(self):
        routes = ok_routes()
        routes["https://example.com/robots.txt"] = (503, {}, "")
        report, transport = self.scrape([survivor()], routes)
        self.assertEqual(report["results"][0]["reason"],
                         "robots_unavailable")
        self.assertNotIn("https://example.com/story",
                         transport.requested)

    def test_robots_fetched_once_per_origin(self):
        survivors = [survivor("a1"), survivor(
            "a2", url="https://example.com/other")]
        routes = ok_routes()
        routes["https://example.com/other"] = (
            200, {"Content-Type": "text/html"}, ARTICLE_HTML)
        report, transport = self.scrape(survivors, routes)
        self.assertEqual(report["robots_fetches"], 1)
        self.assertEqual(report["scraped"], 2)

    def test_redirect_rechecks_robots_on_new_origin(self):
        routes = {
            "https://example.com/robots.txt": (200, {}, "Allow: /\n"),
            "https://example.com/story": (
                302, {"Location": "https://other.example.net/s"}, ""),
            "https://other.example.net/robots.txt": (
                200, {}, "User-agent: *\nDisallow: /\n"),
        }
        report, transport = self.scrape([survivor()], routes)
        self.assertEqual(report["results"][0]["reason"],
                         "robots_disallowed")
        self.assertNotIn("https://other.example.net/s",
                         transport.requested)

    def test_redirect_followed_within_limit(self):
        routes = ok_routes()
        routes["https://example.com/story"] = (
            301, {"Location": "/story-final"}, "")
        routes["https://example.com/story-final"] = (
            200, {"Content-Type": "text/html"}, ARTICLE_HTML)
        report, _ = self.scrape([survivor()], routes)
        self.assertEqual(report["scraped"], 1)
        self.assertEqual(report["results"][0]["final_url"],
                         "https://example.com/story-final")

    def test_failure_reasons_counted_per_outlet(self):
        cases = [
            (429, "throttled_http_429"), (503, "throttled_http_503"),
            (402, "paywalled_http_402"),
            (403, "bot_wall_or_forbidden_http_403"),
            (404, "gone_http_404"), (500, "http_500"),
        ]
        for status, reason in cases:
            routes = ok_routes()
            routes["https://example.com/story"] = (status, {}, "")
            report, _ = self.scrape([survivor()], routes)
            self.assertEqual(report["results"][0]["reason"], reason,
                             status)
            self.assertEqual(report["failures_by_reason"],
                             {reason: 1})

    def test_transport_error_is_counted_not_raised(self):
        routes = ok_routes()
        routes["https://example.com/story"] = ConnectionError("down")
        report, _ = self.scrape([survivor()], routes)
        self.assertEqual(report["results"][0]["reason"],
                         "transport_error")

    def test_paywalled_snippet_vs_too_short(self):
        snippet = ("<article><p>Subscribe to continue reading.</p>"
                   "</article>")
        report, _ = self.scrape(
            [survivor()], ok_routes(html=snippet))
        self.assertEqual(report["results"][0]["reason"],
                         "extraction_too_short")
        marked = ('<script type="application/ld+json">'
                  '{"isAccessibleForFree": false}</script>' + snippet)
        report, _ = self.scrape(
            [survivor()], ok_routes(html=marked))
        self.assertEqual(report["results"][0]["reason"],
                         "paywalled_snippet")

    def test_unsupported_content_type(self):
        routes = ok_routes()
        routes["https://example.com/story"] = (
            200, {"Content-Type": "application/pdf"}, b"%PDF-")
        report, _ = self.scrape([survivor()], routes)
        self.assertEqual(report["results"][0]["reason"],
                         "unsupported_content_type")

    def test_invalid_and_userinfo_urls_never_fetched(self):
        for url in ("ftp://example.com/s", "not a url",
                    "https://user:pass@example.com/s"):
            report, transport = self.scrape(
                [survivor(url=url)], ok_routes())
            self.assertEqual(report["results"][0]["reason"],
                             "invalid_url", url)
            self.assertIsNone(report["results"][0]["source_url"])
            self.assertEqual(transport.requested, [])

    def test_duplicate_ids_fail_loudly_before_fetch(self):
        transport = FakeTransport(ok_routes())
        with self.assertRaises(ScraperError):
            scrape_survivors([survivor(), survivor()], transport,
                             NullWriter(), now=NOW)
        self.assertEqual(transport.requested, [])

    def test_malformed_id_and_naive_now_fail_loudly(self):
        with self.assertRaises(ScraperError):
            body_key("2026-12-24", "../escape")
        with self.assertRaises(ScraperError):
            scrape_survivors([survivor()], FakeTransport(ok_routes()),
                             NullWriter(),
                             now=datetime(2026, 12, 24))

    def test_dry_run_false_without_real_writer_refused(self):
        with self.assertRaises(WritePathUnavailable):
            scrape_survivors([survivor()],
                             FakeTransport(ok_routes()),
                             NullWriter(), dry_run=False, now=NOW)

    def test_crawl_delay_waited_between_same_origin_requests(self):
        routes = ok_routes(
            robots="User-agent: *\nAllow: /\nCrawl-delay: 7\n")
        routes["https://example.com/other"] = (
            200, {"Content-Type": "text/html"}, ARTICLE_HTML)
        waits = []
        report, _ = self.scrape(
            [survivor("a1"),
             survivor("a2", url="https://example.com/other")],
            routes, sleep=waits.append, clock=lambda: 100.0)
        self.assertEqual(report["scraped"], 2)
        self.assertEqual(waits, [7.0])

    def test_failure_does_not_consume_put_budget(self):
        caps = CapCounter()
        caps.reserve(class_a=79, put=79)  # budget = 1
        routes = ok_routes()
        routes["https://example.com/blocked"] = (403, {}, "")
        report, _ = self.scrape(
            [survivor("a1", url="https://example.com/blocked"),
             survivor("a2"), survivor("a3")],
            routes, NullWriter(caps=caps))
        self.assertEqual(
            [r["status"] for r in report["results"]],
            ["failed", "scraped", "deferred_cap"])

    def test_stored_body_carries_provenance_header(self):
        class CapturingWriter(NullWriter):
            def put(self, key, body, content_type=None):
                self.captured = body
                return super().put(key, body, content_type)
        writer = CapturingWriter()
        self.scrape([survivor()], ok_routes(), writer)
        self.assertIn("source_url: https://example.com/story",
                      writer.captured)
        self.assertIn("fetched_at: 2026-12-24T12:00:00Z",
                      writer.captured)
        self.assertIn("extractor: %s (article)" % EXTRACTOR_VERSION,
                      writer.captured)
        self.assertIn(LONG, writer.captured)

    def test_put_cap_budget_defers_unfetched(self):
        # Settled caps: 80 Put/run. 100 survivors cannot all scrape
        # in one run; the excess is deferred before any fetch.
        self.assertEqual(scrape_budget(CapCounter()), 80)
        caps = CapCounter()
        caps.reserve(class_a=78, put=78)
        self.assertEqual(scrape_budget(caps), 2)
        survivors = [survivor("a%d" % i) for i in range(4)]
        report, transport = self.scrape(
            survivors, ok_routes(), NullWriter(caps=caps))
        self.assertEqual(report["scraped"], 2)
        self.assertEqual(report["deferred_cap"], 2)
        self.assertTrue(report["complete"])
        self.assertEqual(report["article_fetches"], 2)
        self.assertEqual(report["writes_attempted"], 0)


if __name__ == "__main__":
    unittest.main()
