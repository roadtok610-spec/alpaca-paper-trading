"""Offline tests for the gated real Cloudflare R2 writer.

Fake transport only: nothing here touches the network, Cloudflare,
or real credentials. Credential values below are obviously fake
fixtures used to pin SigV4 signing deterministically.
"""
import hashlib
import hmac
import os
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest.caps import CapCounter, CapExceeded  # noqa: E402
from pipeline.ingest.writer import (  # noqa: E402
    DEFAULT_BUCKET,
    NullWriter,
    R2WriteError,
    R2Writer,
    WritePathUnavailable,
    make_writer,
)

NOW = datetime(2026, 12, 24, 12, 0, 0, tzinfo=timezone.utc)
FAKE_ENV = {
    "CLOUDFLARE_ACCOUNT_ID": "0123456789abcdef0123456789abcdef",
    "R2_ACCESS_KEY_ID": "fake-access-key-for-tests",
    "R2_SECRET_ACCESS_KEY": "fake-secret-key-for-tests-only",
}


class FakeTransport:
    """Records requests; returns a canned response or raises."""

    def __init__(self, status=200, headers=None, body=b"",
                 error=None):
        self.status = status
        self.headers = headers or {}
        self.body = body
        self.error = error
        self.calls = []

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append({
            "method": method, "url": url,
            "headers": dict(headers), "body": body,
            "timeout": timeout,
        })
        if self.error is not None:
            raise self.error
        return self.status, dict(self.headers), self.body


def make_real_writer(transport=None, caps=None):
    return make_writer(
        "write", writes_enabled=True, caps=caps or CapCounter(),
        environ=dict(FAKE_ENV),
        transport=transport or FakeTransport(),
        clock=lambda: NOW)


class GateMatrixTestCase(unittest.TestCase):
    def test_either_gate_off_returns_null_writer_no_request(self):
        for mode, enabled in (("dry-run", True),
                              ("write", False),
                              ("dry-run", False)):
            transport = FakeTransport()
            writer = make_writer(
                mode, writes_enabled=enabled, caps=CapCounter(),
                environ={}, transport=transport,
                clock=lambda: NOW)
            self.assertIsInstance(writer, NullWriter, (mode, enabled))
            self.assertFalse(writer.is_real_r2_writer)
            self.assertEqual(writer.writes_attempted, 0)
            self.assertEqual(transport.calls, [])

    def test_both_gates_on_constructs_real_writer(self):
        writer = make_real_writer()
        self.assertIsInstance(writer, R2Writer)
        self.assertTrue(writer.is_real_r2_writer)
        self.assertEqual(writer.bucket, DEFAULT_BUCKET)
        self.assertEqual(writer.writes_attempted, 0)

    def test_both_gates_on_missing_config_fails_closed(self):
        for missing in FAKE_ENV:
            environ = dict(FAKE_ENV)
            del environ[missing]
            transport = FakeTransport()
            with self.assertRaises(WritePathUnavailable) as ctx:
                make_writer(
                    "write", writes_enabled=True, caps=CapCounter(),
                    environ=environ, transport=transport)
            self.assertIn(missing, str(ctx.exception))
            self.assertEqual(transport.calls, [])

    def test_both_gates_on_invalid_config_fails_closed(self):
        for name, value in (
                ("CLOUDFLARE_ACCOUNT_ID", "bad/account"),
                ("CLOUDFLARE_ACCOUNT_ID", "UPPERCASEACCOUNT"),
                ("R2_ACCESS_KEY_ID", "has space"),
                ("R2_SECRET_ACCESS_KEY", "  ")):
            environ = dict(FAKE_ENV)
            environ[name] = value
            with self.assertRaises(WritePathUnavailable, msg=name):
                make_writer(
                    "write", writes_enabled=True, caps=CapCounter(),
                    environ=environ, transport=FakeTransport())

    def test_unknown_mode_fails_closed(self):
        with self.assertRaises(WritePathUnavailable):
            make_writer("sideways", writes_enabled=True,
                        caps=CapCounter(), environ=dict(FAKE_ENV),
                        transport=FakeTransport())


class R2PutTestCase(unittest.TestCase):
    def test_successful_put_request_shape_and_accounting(self):
        transport = FakeTransport(
            status=200, headers={"ETag": '"abc123"'})
        caps = CapCounter()
        writer = make_real_writer(transport=transport, caps=caps)
        body = b'{"records": []}'
        result = writer.put(
            "raw/2026-12-24/run id/batch #1.json", body,
            content_type="application/json")
        self.assertEqual(len(transport.calls), 1)
        call = transport.calls[0]
        self.assertEqual(call["method"], "PUT")
        self.assertEqual(
            call["url"],
            "https://0123456789abcdef0123456789abcdef"
            ".r2.cloudflarestorage.com/paper-alpaca-data"
            "/raw/2026-12-24/run%20id/batch%20%231.json")
        self.assertEqual(call["body"], body)
        self.assertEqual(call["timeout"], 30)
        headers = call["headers"]
        self.assertEqual(headers["content-type"],
                         "application/json")
        self.assertEqual(headers["content-length"], str(len(body)))
        self.assertEqual(
            headers["x-amz-content-sha256"],
            hashlib.sha256(body).hexdigest())
        self.assertEqual(headers["x-amz-date"], "20261224T120000Z")
        self.assertEqual(headers["x-amz-storage-class"], "STANDARD")
        self.assertIn("AWS4-HMAC-SHA256 Credential="
                      "fake-access-key-for-tests/"
                      "20261224/auto/s3/aws4_request",
                      headers["Authorization"])
        self.assertEqual(writer.writes_attempted, 1)
        self.assertEqual(caps.usage(), {
            "class_a_attempts": 1, "put_attempts": 1,
            "class_b_attempts": 0, "bytes_written": len(body)})
        self.assertEqual(result, {
            "key": "raw/2026-12-24/run id/batch #1.json",
            "size": len(body), "would_be": False, "status": 200,
            "etag": '"abc123"', "storage_class": "STANDARD"})

    def test_sigv4_signature_is_deterministic(self):
        transport = FakeTransport()
        writer = make_real_writer(transport=transport)
        body = b"hello"
        writer.put("manifests/test.json", body,
                   content_type="application/json")
        authorization = transport.calls[0]["headers"]["Authorization"]
        # Independently recompute the expected signature.
        payload_hash = hashlib.sha256(body).hexdigest()
        canonical_headers = (
            "content-length:5\n"
            "content-type:application/json\n"
            "host:0123456789abcdef0123456789abcdef"
            ".r2.cloudflarestorage.com\n"
            "x-amz-content-sha256:%s\n"
            "x-amz-date:20261224T120000Z\n"
            "x-amz-storage-class:STANDARD\n" % payload_hash)
        signed = ("content-length;content-type;host;"
                  "x-amz-content-sha256;x-amz-date;"
                  "x-amz-storage-class")
        canonical_request = "\n".join([
            "PUT", "/paper-alpaca-data/manifests/test.json", "",
            canonical_headers, signed, payload_hash])
        string_to_sign = "\n".join([
            "AWS4-HMAC-SHA256", "20261224T120000Z",
            "20261224/auto/s3/aws4_request",
            hashlib.sha256(
                canonical_request.encode("utf-8")).hexdigest()])

        def sign(key, message):
            return hmac.new(key, message.encode("utf-8"),
                            hashlib.sha256).digest()

        signing_key = sign(
            sign(sign(sign(
                b"AWS4fake-secret-key-for-tests-only",
                "20261224"), "auto"), "s3"), "aws4_request")
        expected = hmac.new(
            signing_key, string_to_sign.encode("utf-8"),
            hashlib.sha256).hexdigest()
        self.assertIn("SignedHeaders=%s" % signed, authorization)
        self.assertIn("Signature=%s" % expected, authorization)

    def test_http_error_counts_attempt_and_leaks_nothing(self):
        transport = FakeTransport(status=403)
        writer = make_real_writer(transport=transport)
        with self.assertRaises(R2WriteError) as ctx:
            writer.put("raw/x.json", b"{}")
        self.assertEqual(ctx.exception.reason, "r2_http_403")
        self.assertEqual(ctx.exception.status, 403)
        self.assertEqual(writer.writes_attempted, 1)
        text = str(ctx.exception) + repr(writer)
        self.assertNotIn(FAKE_ENV["R2_SECRET_ACCESS_KEY"], text)
        self.assertNotIn(FAKE_ENV["R2_ACCESS_KEY_ID"], text)
        self.assertNotIn("Authorization", text)

    def test_transport_error_counts_attempt_and_leaks_nothing(self):
        transport = FakeTransport(error=RuntimeError(
            "boom %s Authorization" % FAKE_ENV[
                "R2_SECRET_ACCESS_KEY"]))
        writer = make_real_writer(transport=transport)
        with self.assertRaises(R2WriteError) as ctx:
            writer.put("raw/x.json", b"{}")
        self.assertEqual(ctx.exception.reason,
                         "r2_transport_error")
        self.assertEqual(writer.writes_attempted, 1)
        text = str(ctx.exception) + repr(writer)
        self.assertNotIn(FAKE_ENV["R2_SECRET_ACCESS_KEY"], text)
        self.assertNotIn("Authorization", text)

    def test_cap_refusal_makes_no_request(self):
        transport = FakeTransport()
        caps = CapCounter()
        caps.reserve(put=80)
        writer = make_real_writer(transport=transport, caps=caps)
        with self.assertRaises(CapExceeded):
            writer.put("raw/x.json", b"{}")
        self.assertEqual(transport.calls, [])
        self.assertEqual(writer.writes_attempted, 0)

    def test_invalid_keys_refused_before_request(self):
        transport = FakeTransport()
        caps = CapCounter()
        writer = make_real_writer(transport=transport, caps=caps)
        for key in ("", "/raw/x.json", "raw//x.json",
                    "raw/../x.json", "raw/./x.json", "raw/x.json/",
                    "raw/x\n.json", None):
            with self.assertRaises(R2WriteError, msg=repr(key)):
                writer.put(key, b"{}")
        self.assertEqual(transport.calls, [])
        self.assertEqual(writer.writes_attempted, 0)
        self.assertEqual(caps.usage()["put_attempts"], 0)

    def test_str_body_counts_utf8_bytes(self):
        transport = FakeTransport()
        writer = make_real_writer(transport=transport)
        result = writer.put("curated/x.txt", "héllo",
                            content_type="text/plain")
        self.assertEqual(result["size"], 6)
        self.assertEqual(transport.calls[0]["body"],
                         "héllo".encode("utf-8"))


if __name__ == "__main__":
    unittest.main()
