"""Offline tests for the gated real R2 kill-switch guard.

Fake transport only: nothing here touches the network,
Cloudflare, or real credentials. Credential values below are
obviously fake fixtures.
"""
import json
import os
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest.caps import (  # noqa: E402
    CapCounter,
    CapExceeded,
    CounterUnavailable,
)
from pipeline.ingest.fetcher import Transport  # noqa: E402
from pipeline.ingest.run import run_ingest  # noqa: E402
from pipeline.tests.helpers import google_only_registry  # noqa: E402
from pipeline.ingest.writer import (  # noqa: E402
    KILL_SWITCH_KEY,
    MAX_KILL_SWITCH_BYTES,
    NullKillSwitchGuard,
    R2KillSwitchGuard,
    make_kill_switch_guard,
)

NOW = datetime(2026, 12, 24, 12, 0, 0, tzinfo=timezone.utc)
FAKE_ENV = {
    "CLOUDFLARE_ACCOUNT_ID": "0123456789abcdef0123456789abcdef",
    "R2_ACCESS_KEY_ID": "fake-access-key-for-tests",
    "R2_SECRET_ACCESS_KEY": "fake-secret-key-for-tests-only",
}
FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "fixtures")


class FakeR2Transport:
    """Records requests; canned response, sequence, or error."""

    def __init__(self, status=404, headers=None, body=b"",
                 error=None, responses=None):
        self.status = status
        self.headers = headers or {}
        self.body = body
        self.error = error
        self.responses = list(responses or [])
        self.calls = []

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append({
            "method": method, "url": url,
            "headers": dict(headers), "body": body,
            "timeout": timeout,
        })
        if self.error is not None:
            raise self.error
        if self.responses:
            return self.responses.pop(0)
        return self.status, dict(self.headers), self.body

    @property
    def methods(self):
        return [call["method"] for call in self.calls]


class ExplodingEnviron(dict):
    def get(self, *args, **kwargs):
        raise AssertionError("credentials read behind a closed gate")


class FixtureTransport(Transport):
    def __init__(self):
        with open(os.path.join(FIXTURES, "google-news-basic.xml"),
                  "rb") as fh:
            self.body = fh.read()
        self.calls = []

    def get(self, url, headers, timeout):
        self.calls.append(url)
        return 200, {}, self.body


def make_guard(transport=None, caps=None, environ=None):
    return make_kill_switch_guard(
        "write", writes_enabled=True, caps=caps or CapCounter(),
        environ=dict(FAKE_ENV) if environ is None else environ,
        transport=transport or FakeR2Transport(),
        clock=lambda: NOW)


class GuardSemanticsTestCase(unittest.TestCase):
    def test_absent_flag_is_clear_and_request_shape(self):
        caps = CapCounter()
        transport = FakeR2Transport(
            status=404,
            body=b"<Error><Code>NoSuchKey</Code></Error>")
        guard = make_guard(transport, caps)
        self.assertIsInstance(guard, R2KillSwitchGuard)
        self.assertFalse(guard.kill_switch_tripped())
        self.assertEqual(guard.read_attempts, 1)
        self.assertEqual(caps.usage()["class_b_attempts"], 1)
        self.assertEqual(len(transport.calls), 1)
        call = transport.calls[0]
        self.assertEqual(call["method"], "GET")
        self.assertEqual(
            call["url"],
            "https://0123456789abcdef0123456789abcdef"
            ".r2.cloudflarestorage.com/paper-alpaca-data/"
            + KILL_SWITCH_KEY)
        self.assertIsNone(call["body"])
        self.assertEqual(call["timeout"], 30)
        self.assertIn("Authorization", call["headers"])
        self.assertNotIn("x-amz-storage-class", call["headers"])
        self.assertNotIn(FAKE_ENV["R2_SECRET_ACCESS_KEY"],
                         repr(guard))

    def test_explicit_clear_and_tripped(self):
        for tripped in (False, True):
            transport = FakeR2Transport(
                status=200,
                body=json.dumps({"tripped": tripped}).encode())
            self.assertEqual(
                make_guard(transport).kill_switch_tripped(), tripped)

    def test_malformed_flag_states_are_tripped(self):
        bodies = [
            b"not json",
            b"\xff\xfe",
            b"[]",
            b'"clear"',
            b"{}",
            b'{"tripped": 0}',
            b'{"tripped": 1}',
            b'{"tripped": "false"}',
            b'{"tripped": null}',
            b"x" * (MAX_KILL_SWITCH_BYTES + 1),
        ]
        for body in bodies:
            caps = CapCounter()
            transport = FakeR2Transport(status=200, body=body)
            guard = make_guard(transport, caps)
            self.assertTrue(guard.kill_switch_tripped(), body[:40])
            self.assertEqual(caps.usage()["class_b_attempts"], 1)

    def test_non_bytes_body_is_tripped(self):
        transport = FakeR2Transport(
            status=200, body='{"tripped": false}')
        self.assertTrue(make_guard(transport).kill_switch_tripped())

    def test_http_error_is_tripped_and_counts_attempt(self):
        for status in (301, 401, 403, 500):
            caps = CapCounter()
            transport = FakeR2Transport(status=status, body=b"no")
            guard = make_guard(transport, caps)
            self.assertTrue(guard.kill_switch_tripped(), status)
            self.assertEqual(guard.read_attempts, 1)
            self.assertEqual(caps.usage()["class_b_attempts"], 1)
            self.assertEqual(len(transport.calls), 1)

    def test_transport_error_is_tripped_and_counts_attempt(self):
        caps = CapCounter()
        transport = FakeR2Transport(
            error=RuntimeError(
                "boom " + FAKE_ENV["R2_SECRET_ACCESS_KEY"]))
        guard = make_guard(transport, caps)
        self.assertTrue(guard.kill_switch_tripped())
        self.assertEqual(guard.read_attempts, 1)
        self.assertEqual(caps.usage()["class_b_attempts"], 1)
        self.assertEqual(len(transport.calls), 1)

    def test_cap_refusal_makes_no_request(self):
        caps = CapCounter()
        caps.reserve(class_b=500)
        transport = FakeR2Transport()
        guard = make_guard(transport, caps)
        with self.assertRaises(CapExceeded):
            guard.kill_switch_tripped()
        self.assertEqual(guard.read_attempts, 0)
        self.assertEqual(transport.calls, [])
        self.assertEqual(caps.usage()["class_b_attempts"], 500)

    def test_counter_failure_makes_no_request(self):
        caps = CapCounter()
        caps.simulate_failure()
        transport = FakeR2Transport()
        guard = make_guard(transport, caps)
        with self.assertRaises(CounterUnavailable):
            guard.kill_switch_tripped()
        self.assertEqual(guard.read_attempts, 0)
        self.assertEqual(transport.calls, [])


class GuardFactoryTestCase(unittest.TestCase):
    def test_either_gate_off_reads_no_credentials_no_request(self):
        for mode, enabled in (("dry-run", True),
                              ("write", False),
                              ("dry-run", False)):
            caps = CapCounter()
            transport = FakeR2Transport()
            guard = make_kill_switch_guard(
                mode, writes_enabled=enabled, caps=caps,
                environ=ExplodingEnviron(), transport=transport,
                clock=lambda: NOW)
            self.assertIsInstance(guard, NullKillSwitchGuard)
            self.assertFalse(guard.kill_switch_tripped())
            self.assertEqual(guard.read_attempts, 0)
            self.assertEqual(transport.calls, [])
            self.assertEqual(caps.usage()["class_b_attempts"], 0)

    def test_missing_or_invalid_config_is_tripped_no_request(self):
        environs = []
        for missing in FAKE_ENV:
            environ = dict(FAKE_ENV)
            del environ[missing]
            environs.append(environ)
        for name, value in (
                ("CLOUDFLARE_ACCOUNT_ID", "bad/account"),
                ("R2_ACCESS_KEY_ID", "has space"),
                ("R2_SECRET_ACCESS_KEY", "  ")):
            environ = dict(FAKE_ENV)
            environ[name] = value
            environs.append(environ)
        for environ in environs:
            caps = CapCounter()
            transport = FakeR2Transport()
            guard = make_guard(transport, caps, environ)
            self.assertTrue(guard.kill_switch_tripped(), environ)
            self.assertEqual(guard.read_attempts, 0)
            self.assertEqual(transport.calls, [])
            self.assertEqual(caps.usage()["class_b_attempts"], 0)


class ProductionWiringTestCase(unittest.TestCase):
    def run_production(self, r2_transport, **kwargs):
        feed = FixtureTransport()
        kwargs.setdefault("registry", google_only_registry())
        kwargs.setdefault("transport", feed)
        kwargs.setdefault("now", NOW)
        kwargs.setdefault("run_id", "kill-switch-test")
        kwargs.setdefault("r2_transport", r2_transport)
        kwargs.setdefault("r2_clock", lambda: NOW)
        # No store=: this is the production construction path.
        report = run_ingest(**kwargs)
        return report, feed

    def test_tripped_flag_aborts_before_fetch_and_put(self):
        r2 = FakeR2Transport(
            status=200, body=b'{"tripped": true}')
        report, feed = self.run_production(
            r2, mode="write", writes_enabled=True,
            environ=dict(FAKE_ENV))
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"], "kill_switch_tripped")
        self.assertEqual(feed.calls, [])
        self.assertEqual(r2.methods, ["GET"])
        self.assertEqual(report["writes_attempted"], 0)
        self.assertEqual(report["cap_usage"]["class_b_attempts"], 1)
        self.assertEqual(report["cap_usage"]["put_attempts"], 0)

    def test_unreadable_flag_aborts_before_fetch_and_put(self):
        r2 = FakeR2Transport(status=500, body=b"no")
        report, feed = self.run_production(
            r2, mode="write", writes_enabled=True,
            environ=dict(FAKE_ENV))
        self.assertEqual(report["reason"], "kill_switch_tripped")
        self.assertEqual(feed.calls, [])
        self.assertEqual(r2.methods, ["GET"])
        self.assertEqual(report["writes_attempted"], 0)

    def test_missing_config_aborts_as_kill_switch_no_request(self):
        r2 = FakeR2Transport()
        report, feed = self.run_production(
            r2, mode="write", writes_enabled=True, environ={})
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"], "kill_switch_tripped")
        self.assertEqual(feed.calls, [])
        self.assertEqual(r2.calls, [])
        self.assertEqual(report["writes_attempted"], 0)
        self.assertEqual(report["cap_usage"]["class_b_attempts"], 0)

    def test_clear_flag_then_writes_share_caps_ledger(self):
        r2 = FakeR2Transport(responses=[
            (404, {}, b"<Error><Code>NoSuchKey</Code></Error>"),
            # Duplicate-guard claims listing: empty window.
            (200, {}, b"<ListBucketResult>"
                      b"<IsTruncated>false</IsTruncated>"
                      b"</ListBucketResult>"),
            (200, {"ETag": '"claim"'}, b""),
            # Prior-manifest delta read listings (today +
            # yesterday, both empty).
            (200, {}, b"<ListBucketResult>"
                      b"<IsTruncated>false</IsTruncated>"
                      b"</ListBucketResult>"),
            (200, {}, b"<ListBucketResult>"
                      b"<IsTruncated>false</IsTruncated>"
                      b"</ListBucketResult>"),
            (200, {"ETag": '"raw"'}, b""),
            (200, {"ETag": '"normalized"'}, b""),
            (200, {"ETag": '"manifest"'}, b""),
        ])
        report, feed = self.run_production(
            r2, mode="write", writes_enabled=True,
            environ=dict(FAKE_ENV))
        self.assertEqual(report["outcome"], "success", report)
        self.assertEqual(len(feed.calls), 1)
        # Kill-switch GET, claims-listing GET, claim Put,
        # prior-manifest listing GETs, then raw + normalized +
        # manifest Puts on one ledger.
        self.assertEqual(r2.methods,
                         ["GET", "GET", "PUT", "GET", "GET",
                          "PUT", "PUT", "PUT"])
        self.assertEqual(report["writes_attempted"], 4)
        self.assertEqual(report["cap_usage"]["class_b_attempts"], 1)
        self.assertEqual(report["cap_usage"]["class_a_attempts"], 7)
        self.assertEqual(report["cap_usage"]["put_attempts"], 4)

    def test_dry_run_unchanged_no_credentials_no_r2_request(self):
        r2 = FakeR2Transport()
        report, feed = self.run_production(
            r2, mode="dry-run", writes_enabled=True,
            environ=ExplodingEnviron())
        self.assertEqual(report["outcome"], "success", report)
        self.assertEqual(len(feed.calls), 1)
        self.assertEqual(r2.calls, [])
        self.assertEqual(report["writes_attempted"], 0)
        self.assertEqual(report["cap_usage"]["class_b_attempts"], 0)


if __name__ == "__main__":
    unittest.main()
