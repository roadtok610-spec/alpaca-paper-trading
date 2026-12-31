"""Parser/scraper core tests (headline-first design record s5).

Offline only: fake no-follow transport, null writer, dry-run.
Nothing here touches the network or R2.
"""
import os
import unittest
from datetime import datetime, timezone

from pipeline.ingest.caps import CapCounter, CapExceeded
from pipeline.ingest.scraper import (
    EXTRACTOR_VERSION, MIN_BODY_CHARS, ScraperError, body_key,
    extract_body, parse_robots, scrape_budget, scrape_survivors)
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
    """No-follow transport: exact URL -> (status, headers, body).

    GET routes are keyed by URL; POST routes by ("POST", url) in
    post_routes. POSTs are recorded separately in posted.
    """

    def __init__(self, routes, post_routes=None):
        self.routes = routes
        self.post_routes = post_routes or {}
        self.requested = []
        self.posted = []
        self.request_headers = []

    def get(self, url, headers, timeout):
        self.requested.append(url)
        self.request_headers.append((url, dict(headers)))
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

    def post(self, url, headers, body, timeout):
        self.posted.append((url, body))
        assert headers["User-Agent"].startswith(
            "alpaca-paper-trading-news-ingest/")
        route = self.post_routes.get(url)
        if route is None:
            return 404, {}, b""
        if isinstance(route, list):
            route = route.pop(0)
        if isinstance(route, Exception):
            raise route
        status, resp_headers, payload = route
        if isinstance(payload, str):
            payload = payload.encode("utf-8")
        return status, resp_headers, payload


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

    def test_same_agent_groups_merge(self):
        rules = parse_robots(
            "User-agent: alpaca-paper-trading-news-ingest\n"
            "Disallow: /private/\n\n"
            "User-agent: *\nDisallow: /star-only/\n"
            "Crawl-delay: 9\n\n"
            "User-agent: alpaca-paper-trading-news-ingest\n"
            "Allow: /private/press/\nCrawl-delay: 4\n")
        self.assertFalse(rules.allowed("https://x.com/private/a"))
        self.assertTrue(
            rules.allowed("https://x.com/private/press/a"))
        self.assertTrue(rules.allowed("https://x.com/star-only/a"))
        self.assertEqual(rules.crawl_delay(), 4.0)

    def test_star_crawl_delay_is_fallback_for_specific_group(self):
        rules = parse_robots(
            "User-agent: *\nDisallow: /\nCrawl-delay: 9\n\n"
            "User-agent: alpaca-paper-trading-news-ingest\n"
            "Allow: /\n")
        self.assertTrue(rules.allowed("https://x.com/a"))
        self.assertEqual(rules.crawl_delay(), 9.0)

    def test_non_finite_and_negative_crawl_delay_rejected(self):
        for value in ("inf", "-1", "nan"):
            rules = parse_robots(
                "User-agent: *\nAllow: /\nCrawl-delay: %s\n"
                % value)
            self.assertIsNone(rules.crawl_delay(), value)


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

    def test_teaser_article_falls_through_to_main(self):
        html = ("<main><article><p>Short teaser.</p></article>"
                "<p>%s</p></main>" % LONG)
        text, method = extract_body(html)
        self.assertEqual(method, "main")
        self.assertIn(LONG, text)

    def test_nested_blocks_and_unclosed_block_at_eof(self):
        html = ("<article><blockquote>Quote lead<p>%s</p>"
                "Quote tail</blockquote><ul><li>List lead"
                "<p>List body</p>List tail</li></ul>"
                "<p>Unclosed final block" % LONG)
        text, method = extract_body(html)
        self.assertEqual(method, "article")
        for expected in ("Quote lead", LONG, "Quote tail",
                         "List lead", "List body", "List tail",
                         "Unclosed final block"):
            self.assertIn(expected, text)
        self.assertEqual(text.count(LONG), 1)

    def test_deeply_nested_json_ld_is_counted_not_raised(self):
        nested = "[" * 2000 + "]" * 2000
        html = ('<script type="application/ld+json">%s</script>'
                "<article><p>%s</p></article>" % (nested, LONG))
        text, method = extract_body(html)
        self.assertEqual(method, "article")
        self.assertIn(LONG, text)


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
        # Fail-closed unchanged (article never fetched); the
        # reason is now named robots_fetch_forbidden, apart
        # from a parsed Disallow rule (Dec 31 Reuters case).
        routes = ok_routes()
        routes["https://example.com/robots.txt"] = (403, {}, "")
        report, transport = self.scrape([survivor()], routes)
        self.assertEqual(report["results"][0]["reason"],
                         "robots_fetch_forbidden")
        self.assertEqual(
            report["results"][0]["robots_fetch_status"], 403)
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
            "https://example.com/robots.txt": (
                200, {}, "User-agent: *\nAllow: /\n"),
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

    def test_malformed_url_without_outlet_does_not_crash_batch(self):
        report, transport = self.scrape(
            [survivor("bad", url="https://[::1", outlet=None),
             survivor("good")],
            ok_routes())
        self.assertEqual(
            [r["status"] for r in report["results"]],
            ["failed", "scraped"])
        self.assertEqual(report["results"][0]["reason"],
                         "invalid_url")
        self.assertEqual(report["results"][0]["outlet"], "unknown")
        self.assertEqual(transport.requested, [
            "https://example.com/robots.txt",
            "https://example.com/story"])

    def test_non_bytes_response_bodies_are_counted_not_raised(self):
        routes = ok_routes()
        routes["https://example.com/story"] = (
            200, {"Content-Type": "text/html"}, {"not": "bytes"})
        report, _ = self.scrape([survivor()], routes)
        self.assertEqual(report["results"][0]["reason"],
                         "invalid_response_body")

        routes = ok_routes()
        routes["https://example.com/robots.txt"] = (
            200, {}, {"not": "bytes"})
        report, transport = self.scrape([survivor()], routes)
        self.assertEqual(report["results"][0]["reason"],
                         "robots_unavailable")
        self.assertNotIn("https://example.com/story",
                         transport.requested)

    def test_ssrf_literal_hosts_never_fetched(self):
        urls = (
            "http://127.0.0.1/story",
            "http://10.0.0.1/story",
            "http://169.254.169.254/latest/meta-data",
            "http://[::1]/story",
            "http://localhost./story",
            "http://[::ffff:127.0.0.1]/story",
            "http://0.0.0.0/story",
            "http://2130706433/story",
            "http://0177.0.0.1/story",
            "http://0x7f000001/story",
            "http://127.1/story",
        )
        for url in urls:
            report, transport = self.scrape(
                [survivor(url=url)], ok_routes())
            self.assertEqual(report["results"][0]["reason"],
                             "invalid_url", url)
            self.assertEqual(transport.requested, [], url)

    def test_public_literal_ip_is_not_blanket_banned(self):
        routes = {
            "https://8.8.8.8/robots.txt": (
                200, {}, "User-agent: *\nAllow: /\n"),
            "https://8.8.8.8/story": (
                200, {"Content-Type": "text/html"}, ARTICLE_HTML),
        }
        report, _ = self.scrape(
            [survivor(url="https://8.8.8.8/story")], routes)
        self.assertEqual(report["scraped"], 1)

    def test_redirect_and_robots_redirect_to_private_rejected(self):
        routes = ok_routes()
        routes["https://example.com/story"] = (
            302, {"Location": "http://127.0.0.1/admin"}, "")
        report, transport = self.scrape([survivor()], routes)
        self.assertEqual(report["results"][0]["reason"],
                         "invalid_url")
        self.assertEqual(report["results"][0]["final_url"],
                         "https://example.com/story")
        self.assertNotIn("http://127.0.0.1/admin",
                         transport.requested)

        routes = ok_routes()
        routes["https://example.com/robots.txt"] = (
            302, {"Location": "http://127.0.0.1/robots.txt"}, "")
        report, transport = self.scrape([survivor()], routes)
        self.assertEqual(report["results"][0]["reason"],
                         "robots_unavailable")
        self.assertNotIn("http://127.0.0.1/robots.txt",
                         transport.requested)
        self.assertNotIn("https://example.com/story",
                         transport.requested)

    def test_dry_run_true_refuses_writing_writer_before_fetch(self):
        class WritingWriter:
            is_real_r2_writer = True
            writes_attempted = 0

            def __init__(self):
                self.caps = CapCounter()
                self.puts = []

            def put(self, key, body, content_type=None):
                self.puts.append(key)
                return {"key": key, "size": len(body)}

        writer = WritingWriter()
        transport = FakeTransport(ok_routes())
        with self.assertRaises(WritePathUnavailable):
            scrape_survivors([survivor()], transport, writer,
                             dry_run=True, now=NOW)
        self.assertEqual(transport.requested, [])
        self.assertEqual(writer.puts, [])

    def test_crawl_delay_over_cap_defers_unfetched_distinctly(self):
        routes = ok_routes(
            robots="User-agent: *\nAllow: /\nCrawl-delay: 61\n")
        report, transport = self.scrape([survivor()], routes)
        self.assertEqual(report["results"][0]["reason"],
                         "crawl_delay_exceeded")
        self.assertEqual(report["failures_by_reason"],
                         {"crawl_delay_exceeded": 1})
        self.assertEqual(report["deferred_cap"], 0)
        self.assertNotIn("https://example.com/story",
                         transport.requested)

    def test_invalid_crawl_delay_defers_unfetched_distinctly(self):
        for value in ("inf", "-1", "nan"):
            routes = ok_routes(
                robots="User-agent: *\nAllow: /\n"
                       "Crawl-delay: %s\n" % value)
            report, transport = self.scrape([survivor()], routes)
            self.assertEqual(report["results"][0]["reason"],
                             "crawl_delay_invalid", value)
            self.assertNotIn("https://example.com/story",
                             transport.requested)

    def test_crawl_delay_at_cap_is_waited_not_deferred(self):
        routes = ok_routes(
            robots="User-agent: *\nAllow: /\nCrawl-delay: 60\n")
        routes["https://example.com/other"] = (
            200, {"Content-Type": "text/html"}, ARTICLE_HTML)
        waits = []
        report, _ = self.scrape(
            [survivor("a1"),
             survivor("a2", url="https://example.com/other")],
            routes, sleep=waits.append, clock=lambda: 100.0)
        self.assertEqual(report["scraped"], 2)
        self.assertEqual(waits, [60.0])

    def test_exactly_min_body_chars_scrapes_and_one_less_fails(self):
        for chars, status in ((200, "scraped"), (199, "failed")):
            html = "<article><p>%s</p></article>" % ("a" * chars)
            report, _ = self.scrape(
                [survivor()], ok_routes(html=html))
            self.assertEqual(report["results"][0]["status"],
                             status, chars)
            self.assertEqual(
                report["results"][0]["extracted_chars"], chars)

    def test_cap_exceeded_defers_remaining_survivors_unfetched(self):
        class CapWriter(NullWriter):
            def put(self, key, body, content_type=None):
                raise CapExceeded("cap exhausted")

        routes = ok_routes()
        routes["https://example.com/other"] = (
            200, {"Content-Type": "text/html"}, ARTICLE_HTML)
        routes["https://example.com/third"] = (
            200, {"Content-Type": "text/html"}, ARTICLE_HTML)
        report, transport = self.scrape(
            [survivor("a1"),
             survivor("a2", url="https://example.com/other"),
             survivor("a3", url="https://example.com/third")],
            routes, CapWriter())
        self.assertEqual(
            [r["status"] for r in report["results"]],
            ["failed", "deferred_cap", "deferred_cap"])
        self.assertEqual(report["results"][0]["reason"],
                         "cap_exceeded")
        self.assertEqual(report["article_fetches"], 1)
        self.assertNotIn("https://example.com/other",
                         transport.requested)
        self.assertNotIn("https://example.com/third",
                         transport.requested)

    def test_outlet_newlines_cannot_forge_provenance_header(self):
        class CapturingWriter(NullWriter):
            def put(self, key, body, content_type=None):
                self.captured = body
                return super().put(key, body, content_type)

        writer = CapturingWriter()
        report, _ = self.scrape(
            [survivor(outlet="Example\nfetched_at: forged\r\nNews")],
            ok_routes(), writer)
        self.assertEqual(report["results"][0]["outlet"],
                         "Example fetched_at: forged News")
        self.assertIn(
            "outlet: Example fetched_at: forged News\n",
            writer.captured)
        self.assertEqual(
            sum(1 for line in writer.captured.splitlines()
                if line.startswith("fetched_at:")), 1)

    def test_final_url_recorded_on_transport_failure(self):
        routes = ok_routes()
        routes["https://example.com/story"] = ConnectionError("down")
        report, _ = self.scrape([survivor()], routes)
        self.assertEqual(report["results"][0]["final_url"],
                         "https://example.com/story")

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



class RealArticleFixtureTestCase(unittest.TestCase):
    """Ben-directed live-candidate test (2026-12-24, via Primary).

    The fixture is a real downloaded earnings/guidance article --
    Micron's Q1 FY2027 Exhibit 99.1 press release from SEC EDGAR --
    not synthetic markup. Provenance (source URL, fetched date,
    redistribution basis) is recorded in the fixture's README
    sidecar. Offline only: the file is read from disk and the
    scrape run uses the fake transport; nothing touches the
    network or R2.

    This fixture is also the regression test for a real parser
    gap it exposed: the release lays text out in divs and table
    cells with no p/h/li at all, and the v1 paragraph-only
    extractor returned an empty body for it. div/td/th are block
    tags from body-extractor/v2.
    """

    FIXTURE = os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "fixtures",
        "real-article-micron-q1-fy2027-earnings.htm")
    SOURCE_URL = (
        "https://www.sec.gov/Archives/edgar/data/723125/"
        "000072312526000042/a2027q1ex991-pressrelease.htm")

    @classmethod
    def setUpClass(cls):
        with open(cls.FIXTURE, "rb") as handle:
            cls.html_bytes = handle.read()
        cls.html = cls.html_bytes.decode("utf-8", errors="replace")

    def test_real_article_extracts_without_error(self):
        # Ben's bar: parsing a real article throws no errors. The
        # length/method assertions keep a silent empty parse from
        # passing that bar.
        text, method = extract_body(self.html)
        self.assertIn(method, ("json_ld", "article", "main", "body"))
        self.assertGreaterEqual(len(text), MIN_BODY_CHARS)
        self.assertIn("MICRON TECHNOLOGY, INC. REPORTS", text)
        self.assertIn("guidance", text.lower())

    def test_real_article_scrapes_counted_success_dry_run(self):
        routes = {
            "https://www.sec.gov/robots.txt": (
                200, {}, "User-agent: *\nAllow: /\n"),
            self.SOURCE_URL: (
                200, {"Content-Type": "text/html; charset=utf-8"},
                self.html_bytes),
        }
        report = scrape_survivors(
            [survivor("micron-q1-fy2027", url=self.SOURCE_URL,
                      outlet="SEC EDGAR (Micron Exhibit 99.1)")],
            FakeTransport(routes), NullWriter(), now=NOW)
        self.assertEqual(report["scraped"], 1)
        self.assertEqual(report["failed"], 0)
        self.assertTrue(report["complete"])
        self.assertEqual(report["writes_attempted"], 0)
        entry = report["results"][0]
        self.assertEqual(entry["status"], "scraped")
        self.assertGreaterEqual(entry["extracted_chars"], MIN_BODY_CHARS)

    def test_div_and_table_cell_layout_extracts(self):
        # The layout class the fixture exposed, pinned synthetically
        # so the fix does not depend on one captured page: div and
        # td/th text is collected exactly once, nested divs do not
        # duplicate, and skipped furniture stays skipped.
        html = (
            "<html><body>"
            "<nav><div>nav furniture must not appear</div></nav>"
            "<div><div>Outer lead</div><div>%s</div></div>"
            "<table><tr><th>Revenue</th><td>$63.61 billion</td></tr>"
            "</table></body></html>" % LONG)
        text, method = extract_body(html)
        self.assertEqual(method, "body")
        self.assertIn("Outer lead", text)
        self.assertIn("Revenue", text)
        self.assertIn("$63.61 billion", text)
        self.assertNotIn("furniture", text)
        self.assertEqual(text.count(LONG), 1)


class RecordingNullWriter(NullWriter):
    """Null writer that also keeps would-be bodies for assertions."""

    def __init__(self):
        super().__init__()
        self.bodies = {}

    def put(self, key, body, content_type=None):
        put = super().put(key, body, content_type=content_type)
        self.bodies[key] = body
        return put


class GoogleNewsDecodeTestCase(unittest.TestCase):
    """Google News URLs decode (vendored batchexecute) before the
    robots check. Fixtures are SYNTHETIC, shaped from the upstream
    library's documented live protocol (see
    test_ingest_gnews_decoder.py) -- not captured live pages."""

    GOOGLE_URL = ("https://news.google.com/rss/articles/"
                  "CBMiAUyqLtestid?hl=en-US&gl=US&ceid=US%3Aen")
    PARAMS_URL = ("https://news.google.com/rss/articles/"
                  "CBMiAUyqLtestid?hl=en-US&gl=US&ceid=US%3Aen")
    PUBLISHER_URL = "https://www.kalkine.com/article/lly-earnings"
    SG = "AUyqLsignatureVALUE"
    TS = "1798160000000"
    PARAMS_HTML = (
        "<!DOCTYPE html><html><head><title>Google News</title></head>"
        "<body><c-wiz><div jscontroller=\"X\" "
        "data-n-a-sg=\"AUyqLsignatureVALUE\" "
        "data-n-a-ts=\"1798160000000\">"
        "</div></c-wiz></body></html>")

    def rpc_response(self, url):
        import json
        inner = json.dumps(["garturlres", url],
                           separators=(",", ":"))
        row = ["wrb.fr", "Fbv4je", inner, None, None, None, "0"]
        return ")]}'\n\n" + json.dumps([row], separators=(",", ":"))

    def routes(self, publisher_robots="User-agent: *\nAllow: /\n",
               params_html=None, rpc_body=None):
        return {
            self.PARAMS_URL: (
                200, {}, params_html or self.PARAMS_HTML),
            "https://www.kalkine.com/robots.txt": (
                200, {}, publisher_robots),
            self.PUBLISHER_URL: (
                200, {"Content-Type": "text/html; charset=utf-8"},
                ARTICLE_HTML),
        }

    def post_routes(self, rpc_body=None):
        from pipeline.ingest.gnews_decoder import BATCHEXECUTE_URL
        return {BATCHEXECUTE_URL: (
            200, {}, rpc_body or self.rpc_response(self.PUBLISHER_URL))}

    def scrape_google(self, routes, post_routes, **kwargs):
        writer = RecordingNullWriter()
        transport = FakeTransport(routes, post_routes)
        report = scrape_survivors(
            [survivor("g1", url=self.GOOGLE_URL,
                      outlet="Kalkine")],
            transport, writer, now=NOW, **kwargs)
        return report, writer, transport

    def test_google_url_decodes_then_scrapes_at_outlet(self):
        report, writer, transport = self.scrape_google(
            self.routes(), self.post_routes())
        self.assertEqual(report["scraped"], 1)
        entry = report["results"][0]
        self.assertEqual(entry["source_url"], self.GOOGLE_URL)
        self.assertEqual(entry["decoded_url"], self.PUBLISHER_URL)
        self.assertEqual(entry["final_url"], self.PUBLISHER_URL)
        self.assertIsNone(entry["decode_reason"])
        stored = writer.bodies[entry["key"]]
        self.assertIn("source_url: %s" % self.GOOGLE_URL, stored)
        self.assertIn("decoded_url: %s" % self.PUBLISHER_URL, stored)
        self.assertEqual(report["decode"], {
            "attempted": 1, "resolved": 1, "failed": 0,
            "failures_by_reason": {}, "breakage": None})
        # The Google URL is touched only by the decoder's params
        # fetch (once); the article fetch goes to the publisher.
        self.assertEqual(
            transport.requested.count(self.PARAMS_URL), 1)
        self.assertIn(self.PUBLISHER_URL, transport.requested)

    def test_outlet_robots_disallow_after_decode_is_not_decode_failure(
            self):
        report, _, _ = self.scrape_google(
            self.routes(publisher_robots="User-agent: *\nDisallow: /\n"),
            self.post_routes())
        entry = report["results"][0]
        self.assertEqual(entry["reason"], "robots_disallowed")
        self.assertEqual(entry["decoded_url"], self.PUBLISHER_URL)
        self.assertEqual(report["decode"]["resolved"], 1)
        self.assertIsNone(report["decode"]["breakage"])

    def test_signature_missing_is_counted_collapse_breakage(self):
        no_sig = ("<!DOCTYPE html><html><body><c-wiz>"
                  "<div jscontroller=\"X\"></div>"
                  "</c-wiz></body></html>")
        report, _, _ = self.scrape_google(
            self.routes(params_html=no_sig), self.post_routes())
        entry = report["results"][0]
        self.assertEqual(entry["reason"], "signature_missing")
        self.assertIsNone(entry["decoded_url"])
        self.assertEqual(report["decode"], {
            "attempted": 1, "resolved": 0, "failed": 1,
            "failures_by_reason": {"signature_missing": 1},
            "breakage": {"signal": "decode_collapse",
                         "dominant_reason": "signature_missing",
                         "failed": 1}})
        self.assertEqual(report["scraped"], 0)

    def test_rpc_429_backs_off_then_succeeds(self):
        from pipeline.ingest.gnews_decoder import BATCHEXECUTE_URL
        waits = []
        routes = self.routes()
        post_routes = {BATCHEXECUTE_URL: [
            (429, {}, ""), (200, {}, self.rpc_response(
                self.PUBLISHER_URL))]}
        report, _, _ = self.scrape_google(
            routes, post_routes, sleep=waits.append)
        self.assertEqual(report["scraped"], 1)
        self.assertEqual(waits, [5.0])

    def test_mixed_batch_decode_stats_no_breakage_when_one_resolves(
            self):
        plain = survivor("p1")
        second_google = ("https://news.google.com/rss/articles/"
                         "CBMiAUyqLsecond?hl=en-US&gl=US&ceid=US%3Aen")
        second_params = ("https://news.google.com/rss/articles/"
                         "CBMiAUyqLsecond?hl=en-US&gl=US&ceid=US%3Aen")
        no_sig = ("<!DOCTYPE html><html><body><c-wiz>"
                  "<div jscontroller=\"X\"></div>"
                  "</c-wiz></body></html>")
        routes = self.routes()
        routes[second_params] = (200, {}, no_sig)
        routes.update(ok_routes())
        waits = []
        report = scrape_survivors(
            [survivor("g1", url=self.GOOGLE_URL, outlet="Kalkine"),
             survivor("g2", url=second_google, outlet="Kalkine"),
             plain],
            FakeTransport(routes, self.post_routes()),
            NullWriter(), now=NOW, sleep=waits.append,
            clock=lambda: 100.0)
        # Second decode start is paced to the 5s floor (fixed
        # clock, so the full floor is waited); first never waits.
        self.assertEqual(waits, [5.0])
        self.assertEqual(report["decode"], {
            "attempted": 2, "resolved": 1, "failed": 1,
            "failures_by_reason": {"signature_missing": 1},
            "breakage": None})
        self.assertEqual(report["scraped"], 2)
        self.assertEqual(report["failed"], 1)

    def test_plain_url_has_empty_decode_section(self):
        report = scrape_survivors(
            [survivor()], FakeTransport(ok_routes()),
            NullWriter(), now=NOW)
        self.assertEqual(report["decode"], {
            "attempted": 0, "resolved": 0, "failed": 0,
            "failures_by_reason": {}, "breakage": None})



class FeedBodyMaterializationTestCase(unittest.TestCase):
    """Ben ruling Dec 27, 2026: feed bodies materialize a
    bodies/ entry at triage (Benzinga full text + Alpaca
    summary), superseding #331 never-Put body_in_record."""

    def recording_writer(self, caps=None):
        class RecordingWriter(NullWriter):
            def __init__(self, caps=None):
                super().__init__(caps)
                self.bodies = {}
            def put(self, key, body, content_type=None):
                result = super().put(key, body, content_type)
                self.bodies[key] = body
                return result
        return RecordingWriter(caps)

    def feed(self, article_id, source="benzinga-rss-full-text",
             text=None, content_hash="hash-1"):
        return dict(
            survivor(article_id, "https://www.benzinga.com/story"),
            feed_body_text=text or ("full text body " * 30),
            body_source=source, content_hash=content_hash)

    def test_materializes_never_fetched_counts_split(self):
        transport = FakeTransport(ok_routes())
        writer = self.recording_writer()
        pool = [
            self.feed("a" * 64),
            survivor("b" * 64),
            survivor("c" * 64, "https://example.com/other"),
        ]
        report = scrape_survivors(
            pool, transport, writer=writer, now=NOW,
            target_scraped=2, tranche_sizes=(3,))
        self.assertEqual(
            [r["status"] for r in report["results"]],
            ["body_materialized", "scraped",
             "not_attempted_target_reached"])
        self.assertEqual(report["body_materialized"], 1)
        self.assertEqual(report["bodies_stored"], 2)
        self.assertEqual(report["fetchable_bodies"], 2)
        # Materialization is not a fetch attempt.
        self.assertEqual(report["attempted"], 1)
        self.assertEqual(report["tranches"][0]["attempted"], 1)
        self.assertEqual(report["tranches"][0]["stored"], 2)
        self.assertEqual(report["tranches"][0]["fetch_rate"], 1.0)
        self.assertNotIn("https://www.benzinga.com/story",
                         transport.requested)
        key = body_key("2026-12-24", "a" * 64)
        self.assertEqual(report["results"][0]["key"], key)
        header = writer.bodies[key].split("\n---\n")[0]
        self.assertIn("body_source: benzinga-rss-full-text",
                      header)
        self.assertIn("body_depth: full_text", header)
        self.assertIn("content_hash: hash-1", header)
        self.assertEqual(report["results"][0]["body_depth"],
                         "full_text")

    def test_alpaca_summary_depth_survives_materialization(self):
        writer = self.recording_writer()
        report = scrape_survivors(
            [self.feed("a" * 64,
                       source="alpaca-include-content",
                       text="summary paragraph " * 20)],
            FakeTransport({}), writer=writer, now=NOW)
        entry = report["results"][0]
        self.assertEqual(entry["status"], "body_materialized")
        self.assertEqual(entry["body_depth"], "summary")
        header = writer.bodies[entry["key"]].split("\n---\n")[0]
        self.assertIn("body_depth: summary (not full text)",
                      header)

    def test_feed_body_after_target_does_not_overshoot(self):
        # Data nit 2 on #331, re-derived: stop checks run
        # before materialization.
        report = scrape_survivors(
            [survivor("b" * 64), self.feed("a" * 64)],
            FakeTransport(ok_routes()), now=NOW,
            target_scraped=1, tranche_sizes=(2,))
        self.assertEqual(
            [r["status"] for r in report["results"]],
            ["scraped", "not_attempted_target_reached"])
        self.assertEqual(report["fetchable_bodies"], 1)
        self.assertEqual(report["body_materialized"], 0)

    def test_existing_same_hash_no_put_changed_hash_rematerializes(self):
        writer = self.recording_writer()
        pool = [self.feed("a" * 64, content_hash="same"),
                self.feed("b" * 64, content_hash="new")]
        existing = {"a" * 64: "same", "b" * 64: "old"}
        report = scrape_survivors(
            pool, FakeTransport({}), writer=writer, now=NOW,
            existing_body_lookup=existing.get)
        self.assertEqual(
            [r["status"] for r in report["results"]],
            ["body_materialized_existing", "body_materialized"])
        self.assertEqual(report["bodies_stored"], 1)
        self.assertEqual(len(writer.would_be), 1)
        self.assertEqual(writer.would_be[0]["key"],
                         body_key("2026-12-24", "b" * 64))

    def test_existing_body_not_deferred_by_put_budget(self):
        # Data nit 1 split: already-stored needs no Put slot.
        caps = CapCounter()
        caps.reserve(class_a=100, put=80)
        report = scrape_survivors(
            [self.feed("a" * 64, content_hash="same"),
             self.feed("b" * 64, content_hash="new")],
            FakeTransport({}), writer=NullWriter(caps), now=NOW,
            existing_body_lookup=lambda i: "same"
            if i == "a" * 64 else None)
        self.assertEqual(
            [r["status"] for r in report["results"]],
            ["body_materialized_existing", "deferred_cap"])
        self.assertEqual(report["fetchable_bodies"], 1)

    def test_short_feed_body_counted_failure_never_fetched(self):
        transport = FakeTransport(ok_routes())
        report = scrape_survivors(
            [self.feed("a" * 64, text="too short")],
            transport, now=NOW)
        self.assertEqual(report["results"][0]["status"],
                         "failed")
        self.assertEqual(report["results"][0]["reason"],
                         "feed_body_too_short")
        self.assertEqual(transport.requested, [])
        self.assertEqual(report["attempted"], 0)


if __name__ == "__main__":
    unittest.main()


class EdgarSubmissionTestCase(unittest.TestCase):
    """EDGAR filing-index survivors (cycle-1 blocker, Dec 25 2026):
    the stored body was the SEC filing-INDEX page, so EDGAR yield
    was zero. The scraper must fetch the complete-submission .txt
    for the same accession and extract the primary document
    (8-K/6-K) plus the EX-99.1 earnings exhibit from its SGML
    <DOCUMENT> sections -- never store the index page.

    Fixture shape is from a live probe Dec 25 2026 of a real
    accession's complete submission (SEC-DOCUMENT / SEC-HEADER /
    DOCUMENT+TYPE+SEQUENCE+FILENAME+DESCRIPTION+TEXT, primary
    TYPE 8-K then TYPE EX-99.1, XBRL exhibit sections after);
    the filing text here is synthetic.
    """

    INDEX_URL = ("https://www.sec.gov/Archives/edgar/data/723125/"
                 "000072312526000042/"
                 "0000723125-26-000042-index.htm")
    TXT_URL = ("https://www.sec.gov/Archives/edgar/data/723125/"
               "000072312526000042/0000723125-26-000042.txt")
    CONTACT = "Test Contact test@example.invalid"

    def submission(self, primary_type="8-K", exhibit_type="EX-99.1"):
        primary = " ".join(["primaryitem"] * 40)
        exhibit = " ".join(["guidance"] * 40)
        return (
            "<SEC-DOCUMENT>0000723125-26-000042.txt : 20261217\n"
            "<SEC-HEADER>header junk accession</SEC-HEADER>\n"
            "<DOCUMENT>\n<TYPE>%s\n<SEQUENCE>1\n"
            "<FILENAME>primary.htm\n<DESCRIPTION>%s\n<TEXT>\n"
            "<html><body><div><p>Item 2.02 %s</p></div></body>"
            "</html>\n</TEXT>\n</DOCUMENT>\n"
            "<DOCUMENT>\n<TYPE>%s\n<SEQUENCE>2\n"
            "<FILENAME>ex991.htm\n<DESCRIPTION>EX-99.1 RELEASE\n"
            "<TEXT>\n<html><body><div><p>Q4 EPS %s</p></div>"
            "</body></html>\n</TEXT>\n</DOCUMENT>\n"
            "<DOCUMENT>\n<TYPE>EX-101.INS\n<SEQUENCE>3\n"
            "<FILENAME>xbrl.xml\n<TEXT><xbrl>junkxbrl</xbrl>"
            "</TEXT>\n</DOCUMENT>\n"
            % (primary_type, primary_type, primary,
               exhibit_type, exhibit))

    def routes(self, body):
        return {
            "https://www.sec.gov/robots.txt": (
                200, {}, "User-agent: *\nAllow: /Archives/edgar/data\n"),
            self.TXT_URL: (200, {"Content-Type": "text/plain"}, body),
            self.INDEX_URL: (200, {"Content-Type": "text/html"},
                             "<html><body><p>filing index page "
                             + LONG + "</p></body></html>"),
        }

    def scrape(self, routes, url=None, contact=CONTACT):
        transport = FakeTransport(routes)
        writer = RecordingNullWriter()
        report = scrape_survivors(
            [survivor(url=url or self.INDEX_URL, outlet="ACME CORP")],
            transport, writer=writer, now=NOW,
            user_agent_contact=contact)
        return transport, writer, report

    def test_index_survivor_extracts_primary_and_exhibit(self):
        transport, writer, report = self.scrape(
            self.routes(self.submission()))
        entry = report["results"][0]
        self.assertEqual(entry["status"], "scraped", entry)
        self.assertEqual(entry["final_url"], self.TXT_URL)
        self.assertEqual(entry["extraction"], "edgar_submission")
        self.assertEqual(
            [(d["type"], d["filename"])
             for d in entry["edgar_documents"]],
            [("8-K", "primary.htm"), ("EX-99.1", "ex991.htm")])
        # The index page itself is never fetched as the body.
        self.assertNotIn(self.INDEX_URL, transport.requested)
        self.assertIn(self.TXT_URL, transport.requested)
        stored = list(writer.bodies.values())[0]
        self.assertIn("Item 2.02", stored)
        self.assertIn("Q4 EPS", stored)
        self.assertNotIn("filing index page", stored)
        self.assertNotIn("junkxbrl", stored)
        self.assertIn("edgar_documents: 8-K primary.htm; "
                      "EX-99.1 ex991.htm", stored)
        self.assertIn("source_url: " + self.INDEX_URL, stored)

    def test_sec_fetch_declares_contact_and_never_stores_it(self):
        transport, writer, report = self.scrape(
            self.routes(self.submission()))
        sec_uas = [h["User-Agent"] for url, h
                   in transport.request_headers
                   if "sec.gov" in url]
        self.assertTrue(sec_uas)
        for ua in sec_uas:
            self.assertIn(self.CONTACT, ua)
        self.assertNotIn(self.CONTACT,
                         list(writer.bodies.values())[0])
        self.assertNotIn(self.CONTACT, repr(report))

    def test_missing_contact_fails_closed_unfetched(self):
        for contact in (None, "", "  ", "x\r\nInjected: y"):
            transport, writer, report = self.scrape(
                self.routes(self.submission()), contact=contact)
            entry = report["results"][0]
            self.assertEqual(entry["status"], "failed", entry)
            self.assertEqual(entry["reason"], "edgar_contact_missing")
            self.assertEqual(transport.requested, [])
            self.assertEqual(writer.would_be, [])

    def test_no_primary_or_exhibit_is_counted_never_index(self):
        body = ("<DOCUMENT>\n<TYPE>EX-10.1\n<SEQUENCE>1\n"
                "<FILENAME>contract.htm\n<TEXT><html><body><p>"
                + LONG + "</p></body></html></TEXT>\n</DOCUMENT>\n")
        transport, writer, report = self.scrape(self.routes(body))
        entry = report["results"][0]
        self.assertEqual(entry["status"], "failed", entry)
        self.assertEqual(entry["reason"],
                         "edgar_no_primary_document")
        self.assertEqual(writer.would_be, [])

    def test_6k_primary_and_unnumbered_ex99(self):
        transport, writer, report = self.scrape(self.routes(
            self.submission(primary_type="6-K",
                            exhibit_type="EX-99")))
        entry = report["results"][0]
        self.assertEqual(entry["status"], "scraped", entry)
        self.assertEqual([d["type"] for d in entry["edgar_documents"]],
                         ["6-K", "EX-99"])

    def test_plain_text_primary_document(self):
        body = ("<DOCUMENT>\n<TYPE>8-K\n<SEQUENCE>1\n"
                "<FILENAME>primary.txt\n<TEXT>\nItem 1.01 "
                + " ".join(["agreement"] * 40)
                + "\n</TEXT>\n</DOCUMENT>\n")
        transport, writer, report = self.scrape(self.routes(body))
        entry = report["results"][0]
        self.assertEqual(entry["status"], "scraped", entry)
        self.assertIn("Item 1.01",
                      list(writer.bodies.values())[0])

    def test_direct_sec_document_url_scrapes_normally(self):
        url = ("https://www.sec.gov/Archives/edgar/data/723125/"
               "000072312526000042/ex991.htm")
        routes = {
            "https://www.sec.gov/robots.txt": (
                200, {}, "User-agent: *\nAllow: /\n"),
            url: (200, {"Content-Type": "text/html"}, ARTICLE_HTML),
        }
        transport, writer, report = self.scrape(routes, url=url)
        entry = report["results"][0]
        self.assertEqual(entry["status"], "scraped", entry)
        self.assertEqual(entry["final_url"], url)
        self.assertNotIn("edgar_documents", entry)

    def test_lookalike_index_url_not_rewritten(self):
        # Accession in filename != accession directory, and a
        # non-sec.gov host with an index-shaped path: neither
        # rewrites to a submission fetch.
        from pipeline.ingest.scraper import edgar_submission_url
        self.assertIsNone(edgar_submission_url(
            "https://www.sec.gov/Archives/edgar/data/723125/"
            "000072312526000099/0000723125-26-000042-index.htm"))
        self.assertIsNone(edgar_submission_url(
            "https://example.com/Archives/edgar/data/723125/"
            "000072312526000042/0000723125-26-000042-index.htm"))
        self.assertEqual(edgar_submission_url(self.INDEX_URL),
                         self.TXT_URL)

    # --- Form 4 / Schedule 13D primaries (Dec 29, 2026, QA) ---
    # Dormant ahead of registration: the named filing-body test
    # cannot pass for these forms while the scraper only
    # recognises 8-K/6-K primaries. Fixture shapes are from
    # search-index evidence of real complete submissions
    # (labelled, no live SEC fetch from the QA seat): Form 4
    # TYPE 4 with an <XML> ownershipDocument primary plus an
    # EX-24 power-of-attorney section; Schedule 13D TYPE
    # SCHEDULE 13D (current) / SC 13D (legacy) primaries.

    def form4_submission(self, primary_type="4"):
        return ((
            "<SEC-DOCUMENT>0000723125-26-000042.txt : 20261217\n"
            "<DOCUMENT>\n<TYPE>%s\n<SEQUENCE>1\n"
            "<FILENAME>form4.xml\n<DESCRIPTION>PRIMARY DOCUMENT\n"
            "<TEXT>\n<XML>\n<?xml version=\"1.0\"?>\n"
            "<ownershipDocument>"
            "<documentType>4</documentType>"
            "<periodOfReport>2026-12-16</periodOfReport>"
            "<issuer><issuerName>ACME CORP</issuerName>"
            "<issuerTradingSymbol>ACME</issuerTradingSymbol></issuer>"
            "<reportingOwner><reportingOwnerId>"
            "<rptOwnerName>Doe Jane</rptOwnerName>"
            "</reportingOwnerId></reportingOwner>"
            "<nonDerivativeTable><nonDerivativeTransaction>"
            "<securityTitle><value>Common Stock</value>"
            "</securityTitle>"
            "<transactionDate><value>2026-12-16</value>"
            "</transactionDate>"
            "<transactionAmounts>"
            "<transactionShares><value>1000</value>"
            "</transactionShares>"
            "<transactionPricePerShare><value>42.50</value>"
            "</transactionPricePerShare>"
            "<transactionAcquiredDisposedCode><value>P</value>"
            "</transactionAcquiredDisposedCode>"
            "</transactionAmounts>"
            "</nonDerivativeTransaction></nonDerivativeTable>"
            "<footnotes><footnote id=\"F1\">Open market purchase "
            "under a pre-arranged trading plan adopted earlier."
            "</footnote></footnotes>"
            "</ownershipDocument>\n</XML>\n</TEXT>\n</DOCUMENT>\n"
            "<DOCUMENT>\n<TYPE>EX-24\n<SEQUENCE>2\n"
            "<FILENAME>poa.txt\n<TEXT>\nPOWER OF ATTORNEY "
            + " ".join(["poajunk"] * 40)
            + "\n</TEXT>\n</DOCUMENT>\n") % primary_type)

    def test_form4_xml_primary_renders_field_lines(self):
        transport, writer, report = self.scrape(
            self.routes(self.form4_submission()))
        entry = report["results"][0]
        self.assertEqual(entry["status"], "scraped", entry)
        self.assertEqual(
            [(d["type"], d["filename"])
             for d in entry["edgar_documents"]],
            [("4", "form4.xml")])
        stored = list(writer.bodies.values())[0]
        # Field names survive: values are attributable, not bare.
        self.assertIn("issuer/issuerName: ACME CORP", stored)
        self.assertIn("rptOwnerName: Doe Jane", stored)
        self.assertIn("transactionShares/value: 1000", stored)
        self.assertIn(
            "transactionPricePerShare/value: 42.50", stored)
        self.assertIn("Open market purchase", stored)
        # EX-24 power of attorney is never extracted.
        self.assertNotIn("poajunk", stored)
        self.assertNotIn("POWER OF ATTORNEY", stored)

    def test_form4_amendment_primary(self):
        transport, writer, report = self.scrape(
            self.routes(self.form4_submission("4/A")))
        entry = report["results"][0]
        self.assertEqual(entry["status"], "scraped", entry)
        self.assertEqual([d["type"] for d in entry["edgar_documents"]],
                         ["4/A"])

    def test_schedule_13d_current_and_legacy_labels(self):
        for label in ("SCHEDULE 13D", "SCHEDULE 13D/A",
                      "SC 13D", "SC 13D/A"):
            transport, writer, report = self.scrape(self.routes(
                self.submission(primary_type=label)))
            entry = report["results"][0]
            self.assertEqual(entry["status"], "scraped",
                             (label, entry))
            self.assertEqual(
                [d["type"] for d in entry["edgar_documents"]],
                [label, "EX-99.1"], label)

    def test_schedule_13g_stays_out_of_scope(self):
        # 13G is filtered out at ingest (#358 scope pin); a 13G
        # primary must not become a stored body through the
        # scraper either.
        for label in ("SCHEDULE 13G", "SC 13G"):
            body = ("<DOCUMENT>\n<TYPE>%s\n<SEQUENCE>1\n"
                    "<FILENAME>primary.htm\n<TEXT><html><body><p>"
                    % label + LONG
                    + "</p></body></html></TEXT>\n</DOCUMENT>\n")
            transport, writer, report = self.scrape(
                self.routes(body))
            entry = report["results"][0]
            self.assertEqual(entry["status"], "failed", (label, entry))
            self.assertEqual(entry["reason"],
                             "edgar_no_primary_document", label)
            self.assertEqual(writer.would_be, [], label)

    # --- #363 review nits (Data, Dec 29 2026) ---
    # Bind before named filing-body test reliance/registration:
    # (1) XML attributes dropped, footnote linkage lost at both
    # ends; (2) XML walk recursion unbounded. Plus Pipeline's
    # size question pinned: no per-body cap/truncation, so the
    # rendered expansion ratio is the bound that matters
    # against the 2MB fetch / 50MB-per-run writer caps.

    def test_form4_footnote_linkage_survives_both_ends(self):
        body = self.form4_submission().replace(
            "<transactionShares><value>1000</value>"
            "</transactionShares>",
            "<transactionShares><value>1000</value>"
            "<footnoteId id=\"F1\"/></transactionShares>")
        transport, writer, report = self.scrape(self.routes(body))
        entry = report["results"][0]
        self.assertEqual(entry["status"], "scraped", entry)
        stored = list(writer.bodies.values())[0]
        # Definition end and reference end (the reference is an
        # empty element: attribute line is all it renders).
        self.assertIn("footnotes/footnote@id: F1", stored)
        self.assertIn("transactionShares/footnoteId@id: F1",
                      stored)
        self.assertIn("Open market purchase", stored)

    def test_xml_attribute_namespaces_stripped(self):
        from pipeline.ingest.scraper import _edgar_xml_text
        rendered = _edgar_xml_text(
            "<ownershipDocument xmlns:x=\"urn:example\">"
            "<footnote x:id=\"F2\">note text</footnote>"
            "<empty x:ref=\"F2\"/></ownershipDocument>")
        self.assertIn("ownershipDocument/footnote@id: F2",
                      rendered)
        self.assertIn("ownershipDocument/empty@ref: F2", rendered)

    def test_deeply_nested_xml_falls_back_not_raises(self):
        # ElementTree parses arbitrary depth; the walk must not
        # raise RecursionError out of the scrape. Past the depth
        # bound the section takes the plain-text fallback whole,
        # never a partial render.
        depth = 5000
        body = (
            "<DOCUMENT>\n<TYPE>4\n<SEQUENCE>1\n"
            "<FILENAME>form4.xml\n<TEXT>\n<XML>\n"
            "<ownershipDocument>" + "<nest>" * depth
            + "deepvalue " + LONG
            + "</nest>" * depth
            + "</ownershipDocument>\n</XML>\n"
            "</TEXT>\n</DOCUMENT>\n")
        transport, writer, report = self.scrape(self.routes(body))
        entry = report["results"][0]
        self.assertEqual(entry["status"], "scraped", entry)
        stored = list(writer.bodies.values())[0]
        self.assertIn("deepvalue", stored)
        self.assertNotIn("nest/nest", stored)

    def test_large_xml_render_complete_bounded_expansion(self):
        # No truncation marker exists to pin; pin completeness
        # (every leaf, last included) and an expansion ceiling
        # instead, so one large primary's charge against the
        # writer bytes cap stays predictable from fetched size.
        from pipeline.ingest.scraper import _edgar_xml_text
        transaction = (
            "<nonDerivativeTransaction><securityTitle>"
            "<value>Common Stock</value></securityTitle>"
            "<transactionAmounts><transactionShares>"
            "<value>1000</value></transactionShares>"
            "</transactionAmounts></nonDerivativeTransaction>")
        payload = ("<ownershipDocument><nonDerivativeTable>"
                   + transaction * 2000
                   + "</nonDerivativeTable></ownershipDocument>")
        rendered = _edgar_xml_text(payload)
        lines = rendered.splitlines()
        self.assertEqual(len(lines), 4000)
        self.assertTrue(lines[-1].endswith(
            "transactionShares/value: 1000"), lines[-1])
        self.assertLess(len(rendered), 2 * len(payload))

    # --- #365 review nits (Data, Dec 29 2026) ---
    # Bind before registration/named-test reliance: (1) stamp/
    # count XML-render fallback so the rate is measurable;
    # (2) depth boundary off by one vs doc, no 64/65 test.

    def nested_xml_submission(self, levels):
        # ownershipDocument is level 1; nest elements fill the
        # rest, leaf value at the deepest level.
        inner = "<nest>" * (levels - 1) + "deepvalue " + LONG \
            + "</nest>" * (levels - 1)
        return ("<DOCUMENT>\n<TYPE>4\n<SEQUENCE>1\n"
                "<FILENAME>form4.xml\n<TEXT>\n<XML>\n"
                "<ownershipDocument>" + inner
                + "</ownershipDocument>\n</XML>\n"
                "</TEXT>\n</DOCUMENT>\n")

    def test_xml_depth_boundary_64_renders_65_falls_back(self):
        # Exactly _EDGAR_XML_MAX_DEPTH rendered levels render;
        # one more takes the stamped plain-text fallback whole.
        transport, writer, report = self.scrape(
            self.routes(self.nested_xml_submission(64)))
        entry = report["results"][0]
        self.assertEqual(entry["status"], "scraped", entry)
        self.assertNotIn("xml_fallback",
                         entry["edgar_documents"][0])
        self.assertNotIn("edgar_xml_fallbacks", entry)
        stored = list(writer.bodies.values())[0]
        self.assertIn("nest/nest", stored)
        self.assertIn("deepvalue", stored)

        transport, writer, report = self.scrape(
            self.routes(self.nested_xml_submission(65)))
        entry = report["results"][0]
        self.assertEqual(entry["status"], "scraped", entry)
        self.assertEqual(
            entry["edgar_documents"][0]["xml_fallback"],
            "xml_depth_exceeded")
        self.assertEqual(entry["edgar_xml_fallbacks"],
                         {"xml_depth_exceeded": 1})
        stored = list(writer.bodies.values())[0]
        self.assertIn(
            "edgar_documents: 4 form4.xml "
            "(xml_fallback=xml_depth_exceeded)", stored)
        self.assertIn("deepvalue", stored)
        self.assertNotIn("nest/nest", stored)

    def test_unparseable_xml_fallback_stamped_and_counted(self):
        body = ("<DOCUMENT>\n<TYPE>4\n<SEQUENCE>1\n"
                "<FILENAME>form4.xml\n<TEXT>\n<XML>\n"
                "<ownershipDocument><issuer><issuerName>ACME "
                + LONG + "</issuerName></wrong>"
                "</ownershipDocument>\n</XML>\n"
                "</TEXT>\n</DOCUMENT>\n")
        transport, writer, report = self.scrape(
            self.routes(body))
        entry = report["results"][0]
        self.assertEqual(entry["status"], "scraped", entry)
        self.assertEqual(
            entry["edgar_documents"][0]["xml_fallback"],
            "xml_unparseable")
        self.assertEqual(entry["edgar_xml_fallbacks"],
                         {"xml_unparseable": 1})
        stored = list(writer.bodies.values())[0]
        self.assertIn("(xml_fallback=xml_unparseable)", stored)
        self.assertIn("ACME", stored)

    def test_clean_xml_render_carries_no_fallback_stamp(self):
        transport, writer, report = self.scrape(
            self.routes(self.form4_submission()))
        entry = report["results"][0]
        self.assertEqual(entry["status"], "scraped", entry)
        self.assertNotIn("xml_fallback",
                         entry["edgar_documents"][0])
        self.assertNotIn("edgar_xml_fallbacks", entry)
        stored = list(writer.bodies.values())[0]
        self.assertNotIn("xml_fallback", stored)

    # --- #367 review nits (Data, Dec 29 2026) ---
    # Bind before registration/fallback-rate reliance:
    # (1) xml_empty untested directly, aggregate >1/exhibit
    # fallback unpinned; (2) empty-extraction fallback dropped
    # before stamping, invisible if an exhibit remains.

    def test_xml_empty_primary_stamped_empty_exhibit_stored(self):
        body = (
            "<DOCUMENT>\n<TYPE>4\n<SEQUENCE>1\n"
            "<FILENAME>form4.xml\n<TEXT>\n<XML>\n"
            "<ownershipDocument></ownershipDocument>\n</XML>\n"
            "</TEXT>\n</DOCUMENT>\n"
            "<DOCUMENT>\n<TYPE>EX-99.1\n<SEQUENCE>2\n"
            "<FILENAME>ex991.htm\n<TEXT>\n<html><body><div><p>"
            "Q4 EPS " + " ".join(["guidance"] * 40)
            + "</p></div></body></html>\n</TEXT>\n</DOCUMENT>\n")
        transport, writer, report = self.scrape(self.routes(body))
        entry = report["results"][0]
        self.assertEqual(entry["status"], "scraped", entry)
        self.assertEqual(
            entry["edgar_documents"][0]["xml_fallback"],
            "xml_empty")
        self.assertTrue(entry["edgar_documents"][0]["empty"])
        self.assertNotIn("empty", entry["edgar_documents"][1])
        self.assertEqual(entry["edgar_xml_fallbacks"],
                         {"xml_empty": 1})
        stored = list(writer.bodies.values())[0]
        self.assertIn(
            "edgar_documents: 4 form4.xml "
            "(xml_fallback=xml_empty, empty); "
            "EX-99.1 ex991.htm", stored)
        self.assertIn("Q4 EPS", stored)
        # The empty section contributes no body section header.
        self.assertNotIn("[4 form4.xml]", stored)

    def test_xml_empty_only_section_fails_with_stamp(self):
        body = (
            "<DOCUMENT>\n<TYPE>4\n<SEQUENCE>1\n"
            "<FILENAME>form4.xml\n<TEXT>\n<XML>\n"
            "<ownershipDocument>   </ownershipDocument>\n</XML>\n"
            "</TEXT>\n</DOCUMENT>\n")
        transport, writer, report = self.scrape(self.routes(body))
        entry = report["results"][0]
        self.assertEqual(entry["status"], "failed", entry)
        self.assertEqual(entry["reason"],
                         "edgar_no_primary_document")
        self.assertEqual(
            entry["edgar_documents"][0]["xml_fallback"],
            "xml_empty")
        self.assertTrue(entry["edgar_documents"][0]["empty"])
        self.assertEqual(entry["edgar_xml_fallbacks"],
                         {"xml_empty": 1})
        self.assertEqual(writer.would_be, [])

    def test_xml_fallback_aggregate_counts_exhibit(self):
        # Primary and exhibit both fall back: the aggregate
        # counts both, not just the primary.
        body = (
            "<DOCUMENT>\n<TYPE>4\n<SEQUENCE>1\n"
            "<FILENAME>form4.xml\n<TEXT>\n<XML>\n"
            "<ownershipDocument><issuer>ACME " + LONG
            + "</wrong></ownershipDocument>\n</XML>\n"
            "</TEXT>\n</DOCUMENT>\n"
            "<DOCUMENT>\n<TYPE>EX-99.1\n<SEQUENCE>2\n"
            "<FILENAME>ex991.xml\n<TEXT>\n<XML>\n"
            "<release>guidance " + LONG
            + "</wrong></release>\n</XML>\n"
            "</TEXT>\n</DOCUMENT>\n")
        transport, writer, report = self.scrape(self.routes(body))
        entry = report["results"][0]
        self.assertEqual(entry["status"], "scraped", entry)
        self.assertEqual(
            [d.get("xml_fallback")
             for d in entry["edgar_documents"]],
            ["xml_unparseable", "xml_unparseable"])
        self.assertEqual(entry["edgar_xml_fallbacks"],
                         {"xml_unparseable": 2})
        stored = list(writer.bodies.values())[0]
        self.assertIn(
            "4 form4.xml (xml_fallback=xml_unparseable); "
            "EX-99.1 ex991.xml "
            "(xml_fallback=xml_unparseable)", stored)
