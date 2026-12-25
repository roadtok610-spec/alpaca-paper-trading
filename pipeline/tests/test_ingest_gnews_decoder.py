"""Vendored Google News decoder tests.

Offline only: fake transport, fake sleep. Nothing here touches
the network.

Fixtures are SYNTHETIC -- shaped from the upstream library's
documented live protocol (SSujitX/google-news-url-decoder
AGENTS.md: proved live 2026-09-21; article page carries
``data-n-a-sg`` / ``data-n-a-ts`` on a ``c-wiz > div`` node,
batchexecute response is ``)]}'`` + blank line + JSON rows whose
``wrb.fr`` / ``Fbv4je`` row carries a ``garturlres`` payload),
not captured from a live page. The live acceptance test is the
Ben-gated canary rerun, not these fixtures.
"""
import json
import unittest

from pipeline.ingest.gnews_decoder import (
    BACKOFF_BASE_SECONDS, BATCHEXECUTE_URL,
    INTER_SURVIVOR_PACING_SECONDS, MAX_429_RETRIES,
    GoogleNewsDecoder, article_id,
    build_batchexecute_body, is_google_news_url,
    parse_batchexecute, parse_signature, params_page_url)

GOOGLE_URL = ("https://news.google.com/rss/articles/"
              "CBMiAUyqLtestid?hl=en-US&gl=US&ceid=US%3Aen")
ART_ID = "CBMiAUyqLtestid"
PARAMS_URL = ("https://news.google.com/rss/articles/"
              "CBMiAUyqLtestid?hl=en-US&gl=US&ceid=US%3Aen")
SG = "AUyqLsignatureVALUE"
TS = "1798160000000"
PUBLISHER_URL = "https://www.kalkine.com/article/lly-earnings"

# Synthetic article-page shell, shaped like the upstream
# documented live page: a c-wiz node carrying the signature and
# timestamp Google's batchexecute RPC needs.
PARAMS_HTML = (
    "<!DOCTYPE html><html><head><title>Google News</title></head>"
    "<body><c-wiz><div jscontroller=\"X\" "
    "data-n-a-sg=\"%s\" data-n-a-ts=\"%s\">"
    "</div></c-wiz><script>/* app shell */</script></body></html>"
    % (SG, TS))
PARAMS_HTML_NO_SIGNATURE = (
    "<!DOCTYPE html><html><head><title>Google News</title></head>"
    "<body><c-wiz><div jscontroller=\"X\">"
    "</div></c-wiz></body></html>")


def rpc_response(url, req_id="0"):
    """Synthetic batchexecute response carrying one garturlres row."""
    inner = json.dumps(["garturlres", url], separators=(",", ":"))
    row = ["wrb.fr", "Fbv4je", inner, None, None, None, req_id]
    return ")]}'\n\n" + json.dumps([row], separators=(",", ":"))


class FakeDecoderTransport:
    """Method+URL -> response or list of responses in order."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []  # (method, url, body-or-None)

    def _serve(self, method, url, body=None):
        self.calls.append((method, url, body))
        route = self.routes.get((method, url))
        if route is None:
            return 404, {}, b""
        if isinstance(route, list):
            route = route.pop(0)
        if isinstance(route, Exception):
            raise route
        status, headers, payload = route
        if isinstance(payload, str):
            payload = payload.encode("utf-8")
        return status, headers, payload

    def get(self, url, headers, timeout):
        return self._serve("GET", url)

    def post(self, url, headers, body, timeout):
        return self._serve("POST", url, body)


class FakeSleep:
    def __init__(self):
        self.waits = []

    def __call__(self, seconds):
        self.waits.append(seconds)


def decoder_for(routes, sleep=None):
    transport = FakeDecoderTransport(routes)
    decoder = GoogleNewsDecoder(
        transport, timeout=10, sleep=sleep or FakeSleep())
    return decoder, transport


def ok_routes():
    return {
        ("GET", PARAMS_URL): (200, {}, PARAMS_HTML),
        ("POST", BATCHEXECUTE_URL): (
            200, {}, rpc_response(PUBLISHER_URL)),
    }


class ArticleIdTestCase(unittest.TestCase):
    def test_rss_articles_and_articles_and_read(self):
        for url in (
                "https://news.google.com/rss/articles/CBMiabc",
                "https://news.google.com/articles/CBMiabc",
                "https://news.google.com/read/CBMiabc"):
            self.assertEqual(article_id(url), "CBMiabc", url)

    def test_non_google_or_wrong_path_is_none(self):
        for url in (
                "https://example.com/rss/articles/CBMiabc",
                "https://news.google.com/rss/search?q=x",
                "https://news.google.com/rss/articles/",
                "not a url"):
            self.assertIsNone(article_id(url), url)

    def test_is_google_news_url(self):
        self.assertTrue(is_google_news_url(GOOGLE_URL))
        self.assertTrue(is_google_news_url(
            "https://news.google.com/articles/CBMiabc"))
        self.assertFalse(is_google_news_url(
            "https://example.com/story"))
        self.assertFalse(is_google_news_url(
            "https://news.google.com/rss/search?q=x"))


class ParamsPageTestCase(unittest.TestCase):
    def test_defaults(self):
        self.assertEqual(
            params_page_url(ART_ID),
            "https://news.google.com/rss/articles/CBMiAUyqLtestid"
            "?hl=en-US&gl=US&ceid=US%3Aen")

    def test_locale_copied_from_source_url(self):
        self.assertEqual(
            params_page_url(
                ART_ID,
                "https://news.google.com/rss/articles/CBMiabc"
                "?hl=de-DE&gl=DE&ceid=DE%3Ade"),
            "https://news.google.com/rss/articles/CBMiAUyqLtestid"
            "?hl=de-DE&gl=DE&ceid=DE%3Ade")


class ParseTestCase(unittest.TestCase):
    def test_parse_signature_finds_sg_and_ts(self):
        self.assertEqual(parse_signature(PARAMS_HTML), (SG, TS))

    def test_parse_signature_missing_is_none(self):
        self.assertIsNone(
            parse_signature(PARAMS_HTML_NO_SIGNATURE))

    def test_build_batchexecute_body_shape(self):
        import urllib.parse
        body = build_batchexecute_body(
            [("0", ART_ID, TS, SG)])
        self.assertTrue(body.startswith("f.req="))
        payload = json.loads(urllib.parse.unquote(
            body[len("f.req="):]))
        inner = json.loads(payload[0][0][1])
        self.assertEqual(inner[0], "garturlreq")
        self.assertEqual(inner[2], ART_ID)
        self.assertEqual(inner[4], SG)

    def test_parse_batchexecute_fixture(self):
        pairs = parse_batchexecute(rpc_response(PUBLISHER_URL))
        self.assertEqual(pairs, [("0", PUBLISHER_URL)])

    def test_parse_batchexecute_garbage_raises(self):
        with self.assertRaises(ValueError):
            parse_batchexecute(")]}'\n\nnot json")


class DecodeTestCase(unittest.TestCase):
    def test_happy_path_gets_params_then_one_rpc(self):
        decoder, transport = decoder_for(ok_routes())
        resolved, reason = decoder.decode(GOOGLE_URL)
        self.assertEqual(resolved, PUBLISHER_URL)
        self.assertIsNone(reason)
        self.assertEqual(
            [call[:2] for call in transport.calls],
            [("GET", PARAMS_URL), ("POST", BATCHEXECUTE_URL)])
        rpc_body = transport.calls[1][2]
        self.assertIn("Fbv4je", rpc_body)
        self.assertIn(SG, rpc_body)

    def test_signature_missing_never_posts(self):
        routes = {("GET", PARAMS_URL):
                  (200, {}, PARAMS_HTML_NO_SIGNATURE)}
        decoder, transport = decoder_for(routes)
        resolved, reason = decoder.decode(GOOGLE_URL)
        self.assertIsNone(resolved)
        self.assertEqual(reason, "signature_missing")
        self.assertEqual(len(transport.calls), 1)

    def test_rpc_empty_pairs_is_shape_changed(self):
        routes = ok_routes()
        routes[("POST", BATCHEXECUTE_URL)] = (200, {}, ")]}'\n\n[]")
        decoder, _ = decoder_for(routes)
        self.assertEqual(decoder.decode(GOOGLE_URL),
                         (None, "rpc_shape_changed"))

    def test_rpc_garbage_is_shape_changed(self):
        routes = ok_routes()
        routes[("POST", BATCHEXECUTE_URL)] = (200, {}, "not json")
        decoder, _ = decoder_for(routes)
        self.assertEqual(decoder.decode(GOOGLE_URL),
                         (None, "rpc_shape_changed"))

    def test_rpc_returning_a_google_url_is_shape_changed(self):
        routes = ok_routes()
        routes[("POST", BATCHEXECUTE_URL)] = (
            200, {}, rpc_response("https://news.google.com/x"))
        decoder, _ = decoder_for(routes)
        self.assertEqual(decoder.decode(GOOGLE_URL),
                         (None, "rpc_shape_changed"))

    def test_rpc_returning_non_http_url_is_shape_changed(self):
        routes = ok_routes()
        routes[("POST", BATCHEXECUTE_URL)] = (
            200, {}, rpc_response("ftp://example.com/x"))
        decoder, _ = decoder_for(routes)
        self.assertEqual(decoder.decode(GOOGLE_URL),
                         (None, "rpc_shape_changed"))

    def test_params_429_backs_off_then_succeeds(self):
        sleep = FakeSleep()
        routes = {
            ("GET", PARAMS_URL): [
                (429, {}, ""), (429, {}, ""),
                (200, {}, PARAMS_HTML)],
            ("POST", BATCHEXECUTE_URL): (
                200, {}, rpc_response(PUBLISHER_URL)),
        }
        decoder, transport = decoder_for(routes, sleep=sleep)
        resolved, reason = decoder.decode(GOOGLE_URL)
        self.assertEqual((resolved, reason), (PUBLISHER_URL, None))
        self.assertEqual(sleep.waits, [5.0, 10.0])
        self.assertEqual(
            sum(1 for call in transport.calls
                if call[0] == "GET"), 3)

    def test_params_429_persistent_is_decode_429(self):
        sleep = FakeSleep()
        routes = {("GET", PARAMS_URL): (429, {}, "")}
        decoder, _ = decoder_for(routes, sleep=sleep)
        self.assertEqual(decoder.decode(GOOGLE_URL),
                         (None, "decode_429"))
        self.assertEqual(sleep.waits, [5.0, 10.0])

    def test_rpc_429_persistent_is_decode_429(self):
        sleep = FakeSleep()
        routes = ok_routes()
        routes[("POST", BATCHEXECUTE_URL)] = (429, {}, "")
        decoder, _ = decoder_for(routes, sleep=sleep)
        self.assertEqual(decoder.decode(GOOGLE_URL),
                         (None, "decode_429"))
        self.assertEqual(sleep.waits, [5.0, 10.0])

    def test_pacing_constants_are_the_stated_numbers(self):
        # Primary's #306 hold: stated numbers in code, pinned.
        # Backoff waits 5s then 10s; 5s floor between decode
        # starts. 16 throttled survivors wait at most
        # 16 * (5 + 10) = 240s, inside the triage job's
        # 5-minute Actions timeout.
        self.assertEqual(MAX_429_RETRIES, 2)
        self.assertEqual(BACKOFF_BASE_SECONDS, 5.0)
        self.assertEqual(INTER_SURVIVOR_PACING_SECONDS, 5.0)

    def test_transport_error_is_decode_failed(self):
        routes = {("GET", PARAMS_URL): ConnectionError("down")}
        decoder, _ = decoder_for(routes)
        self.assertEqual(decoder.decode(GOOGLE_URL),
                         (None, "decode_failed"))

    def test_rpc_500_is_decode_failed(self):
        routes = ok_routes()
        routes[("POST", BATCHEXECUTE_URL)] = (500, {}, "")
        decoder, _ = decoder_for(routes)
        self.assertEqual(decoder.decode(GOOGLE_URL),
                         (None, "decode_failed"))

    def test_invalid_url_is_decode_failed(self):
        decoder, transport = decoder_for(ok_routes())
        self.assertEqual(decoder.decode("https://example.com/x"),
                         (None, "decode_failed"))
        self.assertEqual(transport.calls, [])

    def test_sequential_order_two_survivors(self):
        second = ("https://news.google.com/rss/articles/"
                  "CBMiAUyqLsecond?hl=en-US&gl=US&ceid=US%3Aen")
        second_params = ("https://news.google.com/rss/articles/"
                         "CBMiAUyqLsecond?hl=en-US&gl=US&ceid=US%3Aen")
        routes = ok_routes()
        routes[("GET", second_params)] = (200, {}, PARAMS_HTML)
        decoder, transport = decoder_for(routes)
        self.assertEqual(decoder.decode(GOOGLE_URL)[0], PUBLISHER_URL)
        self.assertEqual(decoder.decode(second)[0], PUBLISHER_URL)
        methods = [call[0] for call in transport.calls]
        self.assertEqual(methods, ["GET", "POST", "GET", "POST"])


if __name__ == "__main__":
    unittest.main()
