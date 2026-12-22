"""Tests for pipeline/ingest/writer.py and fetcher.py.

Writer: the null writer only. The real R2 writer is not constructed
unless two independent switches are set (repo variable + explicit
write mode); neither exists in PR 1's merged state, so every PR 1
configuration returns the null writer.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest.caps import CapCounter, CapExceeded  # noqa: E402
from pipeline.ingest.fetcher import (  # noqa: E402
    FetchError,
    FetchResult,
    HostLimiter,
    HostLimitExceeded,
    Transport,
    conditional_headers,
    fetch_feed,
    min_interval_seconds,
    update_conditional_state,
)
from pipeline.ingest.writer import (  # noqa: E402
    NullWriter,
    WritePathUnavailable,
    make_writer,
)


class NullWriterTestCase(unittest.TestCase):
    def test_put_records_would_be_and_writes_nothing(self):
        writer = NullWriter(CapCounter())
        result = writer.put("raw/2026-12-21/r/batch-0001.json",
                            b'{"records": []}',
                            content_type="application/json")
        self.assertEqual(writer.writes_attempted, 0)
        self.assertEqual(len(writer.would_be), 1)
        self.assertEqual(writer.would_be[0]["key"],
                         "raw/2026-12-21/r/batch-0001.json")
        self.assertEqual(writer.would_be[0]["size"], 15)
        self.assertEqual(result["would_be"], True)

    def test_put_reserves_caps_before_recording(self):
        caps = CapCounter()
        caps.reserve(class_a=100)
        writer = NullWriter(caps)
        with self.assertRaises(CapExceeded):
            writer.put("raw/x.json", b"{}")
        self.assertEqual(writer.would_be, [])

    def test_str_body_counts_utf8_bytes(self):
        writer = NullWriter(CapCounter())
        writer.put("k", "héllo")
        self.assertEqual(writer.would_be[0]["size"], 6)


class WriterFactoryTestCase(unittest.TestCase):
    def test_dry_run_returns_null_writer(self):
        writer = make_writer("dry-run", writes_enabled=False,
                             caps=CapCounter())
        self.assertIsInstance(writer, NullWriter)

    def test_write_mode_without_repo_variable_returns_null_writer(self):
        writer = make_writer("write", writes_enabled=False,
                             caps=CapCounter())
        self.assertIsInstance(writer, NullWriter)

    def test_both_switches_fail_closed_without_real_writer(self):
        # PR 1 has no real R2 writer: both switches set must raise,
        # never silently write or silently dry-run.
        with self.assertRaises(WritePathUnavailable):
            make_writer("write", writes_enabled=True, caps=CapCounter())


class FakeTransport(Transport):
    def __init__(self, responses):
        # responses: {url: [(status, headers, body), ...]}
        self.responses = {u: list(v) for u, v in responses.items()}
        self.calls = []

    def get(self, url, headers, timeout):
        self.calls.append((url, dict(headers), timeout))
        queue = self.responses.get(url)
        if not queue:
            raise FetchError("no stubbed response for %s" % url,
                             reason="unstubbed")
        return queue.pop(0)


class FetchFeedTestCase(unittest.TestCase):
    URL = "https://news.google.com/rss/search?q=x"

    def test_200_returns_body(self):
        transport = FakeTransport({self.URL: [
            (200, {"ETag": '"abc"'}, b"<rss/>")]})
        result = fetch_feed(self.URL, transport)
        self.assertEqual(result.status, 200)
        self.assertEqual(result.body, b"<rss/>")
        self.assertEqual(result.etag, '"abc"')
        self.assertFalse(result.not_modified)

    def test_304_is_not_modified(self):
        transport = FakeTransport({self.URL: [(304, {}, b"")]})
        result = fetch_feed(self.URL, transport,
                            conditional_state={self.URL: ('"abc"', None)})
        self.assertTrue(result.not_modified)
        self.assertEqual(result.body, b"")

    def test_conditional_headers_sent(self):
        transport = FakeTransport({self.URL: [(200, {}, b"<rss/>")]})
        fetch_feed(self.URL, transport,
                   conditional_state={self.URL: ('"abc"',
                                                 "Mon, 21 Dec 2026 "
                                                 "15:04:33 GMT")})
        _url, headers, _timeout = transport.calls[0]
        self.assertEqual(headers.get("If-None-Match"), '"abc"')
        self.assertEqual(headers.get("If-Modified-Since"),
                         "Mon, 21 Dec 2026 15:04:33 GMT")

    def test_500_retried_then_fails(self):
        transport = FakeTransport({self.URL: [
            (500, {}, b""), (503, {}, b""), (500, {}, b"")]})
        with self.assertRaises(FetchError):
            fetch_feed(self.URL, transport, max_attempts=3,
                       sleep=lambda s: None)
        self.assertEqual(len(transport.calls), 3)

    def test_404_fails_without_retry(self):
        transport = FakeTransport({self.URL: [(404, {}, b"")]})
        with self.assertRaises(FetchError):
            fetch_feed(self.URL, transport, sleep=lambda s: None)
        self.assertEqual(len(transport.calls), 1)

    def test_transport_error_retried_then_fails(self):
        class Exploding(Transport):
            def __init__(self):
                self.calls = 0

            def get(self, url, headers, timeout):
                self.calls += 1
                raise ConnectionError("boom")

        transport = Exploding()
        with self.assertRaises(FetchError):
            fetch_feed(self.URL, transport, max_attempts=2,
                       sleep=lambda s: None)
        self.assertEqual(transport.calls, 2)


class ConditionalStateTestCase(unittest.TestCase):
    def test_headers_empty_without_state(self):
        self.assertEqual(conditional_headers({}), {})

    def test_state_updated_from_200(self):
        state = {}
        update_conditional_state(
            state, "https://example.com/f",
            FetchResult(200, b"x", '"e1"', "Mon, 21 Dec 2026 15:04:33 GMT",
                        False))
        self.assertEqual(state["https://example.com/f"],
                         ('"e1"', "Mon, 21 Dec 2026 15:04:33 GMT"))


class HostLimiterTestCase(unittest.TestCase):
    def test_acquire_release(self):
        limiter = HostLimiter(max_concurrent=1)
        with limiter.acquire("news.google.com"):
            pass  # no raise

    def test_second_acquire_blocked(self):
        limiter = HostLimiter(max_concurrent=1)
        with limiter.acquire("news.google.com"):
            with self.assertRaises(HostLimitExceeded):
                with limiter.acquire("news.google.com"):
                    pass

    def test_different_hosts_independent(self):
        limiter = HostLimiter(max_concurrent=1)
        with limiter.acquire("a.example"):
            with limiter.acquire("b.example"):
                pass

    def test_min_interval(self):
        self.assertEqual(min_interval_seconds(4), 15.0)
        self.assertEqual(min_interval_seconds(60), 1.0)


if __name__ == "__main__":
    unittest.main()
