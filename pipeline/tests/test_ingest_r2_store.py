"""Offline tests for the gated real R2 store adapter (curation).

Fake transport only: nothing here touches the network,
Cloudflare, or real credentials. Credential values are
obviously fake fixtures. The in-memory S3 fake below routes
signed requests by method/path/query exactly as R2 would
shape them, so triage/deletion dispatches run end-to-end
against the real adapter + writer + kill-switch guard with
zero real R2 requests.
"""
import io
import json
import os
import sys
import unittest
import urllib.parse
from datetime import datetime, timezone
from unittest import mock
from xml.sax.saxutils import escape

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest import writer as writer_module  # noqa: E402
from pipeline.ingest.caps import CapCounter  # noqa: E402
from pipeline.ingest.deletion_actions import (  # noqa: E402
    DeletionActionsError,
    run_deletion_dispatch,
)
from pipeline.ingest.triage_actions import (  # noqa: E402
    TriageActionsError,
    run_triage_dispatch,
)
from pipeline.ingest.writer import (  # noqa: E402
    R2ReadOnlyStore,
    R2Store,
    R2StoreError,
    StoreObjectAbsent,
    UrllibR2Transport,
    WritePathUnavailable,
    make_kill_switch_guard,
    make_r2_read_store,
    make_r2_store,
    make_writer,
)

NOW = datetime(2026, 12, 24, 12, 0, 0, tzinfo=timezone.utc)
FAKE_ENV = {
    "CLOUDFLARE_ACCOUNT_ID": "0123456789abcdef0123456789abcdef",
    "R2_ACCESS_KEY_ID": "fake-access-key-for-tests",
    "R2_SECRET_ACCESS_KEY": "fake-secret-key-for-tests-only",
}
DATE = "2026-12-24"
RUN = "run-1"


class QueueTransport:
    """Returns queued (status, body) responses; records calls."""

    def __init__(self, responses=(), error=None):
        self.responses = list(responses)
        self.error = error
        self.calls = []

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append({
            "method": method, "url": url,
            "headers": dict(headers), "body": body,
            "timeout": timeout})
        if self.error is not None:
            raise self.error
        status, resp_body = self.responses.pop(0)
        return status, {}, resp_body


def make_store(transport=None, caps=None):
    return make_r2_store(
        "write", writes_enabled=True, caps=caps or CapCounter(),
        environ=dict(FAKE_ENV),
        transport=transport or QueueTransport(),
        clock=lambda: NOW)


def list_xml(objects, truncated=False, token=None):
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<ListBucketResult xmlns="http://s3.amazonaws.com/'
        'doc/2006-03-01/">',
        "<IsTruncated>%s</IsTruncated>"
        % ("true" if truncated else "false"),
    ]
    if token:
        parts.append("<NextContinuationToken>%s"
                     "</NextContinuationToken>" % escape(token))
    for obj in objects:
        parts.append("<Contents><Key>%s</Key>" % escape(obj["key"]))
        if "size" in obj:
            parts.append("<Size>%s</Size>" % obj["size"])
        if "last_modified" in obj:
            parts.append("<LastModified>%s</LastModified>"
                         % obj["last_modified"])
        parts.append("</Contents>")
    parts.append("</ListBucketResult>")
    return "".join(parts).encode("utf-8")


class GateMatrixTestCase(unittest.TestCase):
    def test_either_gate_off_refuses_no_request(self):
        for mode, enabled in (("dry-run", True),
                              ("write", False),
                              ("dry-run", False)):
            transport = QueueTransport()
            with self.assertRaises(WritePathUnavailable):
                make_r2_store(mode, writes_enabled=enabled,
                              environ=dict(FAKE_ENV),
                              transport=transport)
            self.assertEqual(transport.calls, [])

    def test_both_gates_on_constructs_real_store(self):
        store = make_store()
        self.assertIsInstance(store, R2Store)
        self.assertTrue(store.is_real_r2_store)

    def test_both_gates_on_missing_config_fails_closed(self):
        for missing in FAKE_ENV:
            environ = dict(FAKE_ENV)
            del environ[missing]
            transport = QueueTransport()
            with self.assertRaises(WritePathUnavailable) as ctx:
                make_r2_store("write", writes_enabled=True,
                              environ=environ,
                              transport=transport)
            self.assertIn(missing, str(ctx.exception))
            self.assertEqual(transport.calls, [])

    def test_unknown_mode_fails_closed(self):
        with self.assertRaises(WritePathUnavailable):
            make_r2_store("sideways", writes_enabled=True,
                          environ=dict(FAKE_ENV),
                          transport=QueueTransport())


class ReadOnlyStoreTestCase(unittest.TestCase):
    """Dedupe read surface (Ben final call Dec 25, 2026 via
    Primary #pipeline ts 1798243610.958389): enumeration reuses
    the existing R2 key pair already on Actions, but only
    through a list/get-only interface -- no put/delete method
    reachable from dedupe code, and the transport only ever
    sees GET."""

    def make_read_store(self, transport=None):
        return make_r2_read_store(
            environ=dict(FAKE_ENV),
            transport=transport or QueueTransport(),
            clock=lambda: NOW)

    def test_constructs_read_only_store_no_write_methods(self):
        store = self.make_read_store()
        self.assertIsInstance(store, R2ReadOnlyStore)
        self.assertNotIsInstance(store, R2Store)
        for name in ("put", "put_object", "delete",
                     "delete_object"):
            self.assertFalse(hasattr(store, name), name)
        self.assertTrue(callable(store.get_object))
        self.assertTrue(callable(store.list_page))

    def test_get_and_list_are_get_only(self):
        transport = QueueTransport([
            (200, b'{"run_id": "run-1"}'),
            (200, list_xml([{"key": "curated/2026-12-25/a.txt"}])),
        ])
        store = self.make_read_store(transport)
        self.assertEqual(
            store.get_object("manifests/20261225-run-1.json"),
            b'{"run_id": "run-1"}')
        page = store.list_page("curated/2026-12-25/")
        self.assertEqual(page["objects"][0]["key"],
                         "curated/2026-12-25/a.txt")
        self.assertEqual([c["method"] for c in transport.calls],
                         ["GET", "GET"])

    def test_non_get_call_refused_before_transport(self):
        # Defence in depth: even reaching for the internal
        # request helper cannot issue a write through the
        # read-only surface.
        transport = QueueTransport()
        store = self.make_read_store(transport)
        for method in ("PUT", "DELETE", "POST"):
            with self.assertRaises(R2StoreError):
                store._call(method, "curated/x.txt", body=b"x")
        self.assertEqual(transport.calls, [])

    def test_missing_config_fails_closed_named(self):
        for missing in FAKE_ENV:
            environ = dict(FAKE_ENV)
            del environ[missing]
            transport = QueueTransport()
            with self.assertRaises(WritePathUnavailable) as ctx:
                make_r2_read_store(environ=environ,
                                   transport=transport)
            self.assertIn(missing, str(ctx.exception))
            self.assertEqual(transport.calls, [])


class GetObjectTestCase(unittest.TestCase):
    def test_get_success_shape(self):
        transport = QueueTransport([(200, b'{"run_id": "run-1"}')])
        store = make_store(transport)
        body = store.get_object("manifests/20261224-run-1.json")
        self.assertEqual(body, b'{"run_id": "run-1"}')
        call = transport.calls[0]
        self.assertEqual(call["method"], "GET")
        self.assertEqual(
            call["url"],
            "https://0123456789abcdef0123456789abcdef"
            ".r2.cloudflarestorage.com/paper-alpaca-data"
            "/manifests/20261224-run-1.json")
        self.assertIn("AWS4-HMAC-SHA256 Credential="
                      "fake-access-key-for-tests/",
                      call["headers"]["Authorization"])

    def test_get_absent_raises_store_object_absent(self):
        store = make_store(QueueTransport([(404, b"<Error/>")]))
        with self.assertRaises(StoreObjectAbsent):
            store.get_object("manifests/nope.json")

    def test_get_http_error_is_named_and_secret_free(self):
        store = make_store(QueueTransport([(500, b"oops")]))
        with self.assertRaises(R2StoreError) as ctx:
            store.get_object("manifests/x.json")
        self.assertEqual(ctx.exception.reason, "r2_http_500")
        self.assertEqual(ctx.exception.status, 500)
        self.assertNotIn("fake-secret", str(ctx.exception))

    def test_get_transport_error_is_named_and_secret_free(self):
        store = make_store(QueueTransport(
            error=OSError("dial fake-secret-key-for-tests-only")))
        with self.assertRaises(R2StoreError) as ctx:
            store.get_object("manifests/x.json")
        self.assertEqual(ctx.exception.reason,
                         "r2_transport_error")
        self.assertNotIn("fake-secret", str(ctx.exception))

    def test_invalid_key_refused_before_request(self):
        transport = QueueTransport()
        store = make_store(transport)
        for key in ("../outside.json", "/manifests/x.json",
                    "manifests//x.json", "", "manifests/"):
            with self.assertRaises(R2StoreError, msg=key):
                store.get_object(key)
        self.assertEqual(transport.calls, [])

    def test_oversized_body_refused_not_truncated(self):
        store = make_store(QueueTransport([(200, b"x" * 11)]))
        with mock.patch.object(
                writer_module, "MAX_R2_RESPONSE_BYTES", 10):
            with self.assertRaises(R2StoreError) as ctx:
                store.get_object("manifests/x.json")
        self.assertEqual(ctx.exception.reason,
                         "r2_store_malformed")


class ListPageTestCase(unittest.TestCase):
    def test_list_success_objects_and_query(self):
        body = list_xml([
            {"key": "bodies/2026-12-24/a1.txt", "size": 42,
             "last_modified": "2026-12-24T11:00:00.000Z"},
            {"key": "bodies/2026-12-24/a2.txt", "size": 7,
             "last_modified": "not-a-date"},
        ])
        transport = QueueTransport([(200, body)])
        store = make_store(transport)
        page = store.list_page("bodies/", "tok/en+1=")
        self.assertIsNone(page["continuation_token"])
        self.assertEqual(page["objects"][0]["key"],
                         "bodies/2026-12-24/a1.txt")
        self.assertEqual(page["objects"][0]["size"], 42)
        self.assertEqual(
            page["objects"][0]["last_modified"],
            datetime(2026, 12, 24, 11, 0, tzinfo=timezone.utc))
        # Unparseable LastModified is omitted, never guessed.
        self.assertNotIn("last_modified", page["objects"][1])
        call = transport.calls[0]
        self.assertEqual(call["method"], "GET")
        # Canonical (sorted, encoded) query, signed as sent.
        self.assertTrue(call["url"].endswith(
            "/paper-alpaca-data?continuation-token=tok%2Fen%2B1%3D"
            "&list-type=2&max-keys=1000&prefix=bodies%2F"),
            call["url"])

    def test_list_truncated_carries_token(self):
        body = list_xml(
            [{"key": "bodies/a.txt"}], truncated=True,
            token="next-page")
        store = make_store(QueueTransport([(200, body)]))
        page = store.list_page("bodies/")
        self.assertEqual(page["continuation_token"], "next-page")

    def test_list_malformed_pages_fail_loud(self):
        cases = [
            b"not xml at all",
            b"<Error><Code>NoSuchBucket</Code></Error>",
            list_xml([], truncated=True),  # no token
            list_xml([], truncated=False, token="stray"),
            list_xml([{"key": "curated/x.txt"}]),  # outside prefix
            list_xml([{"key": "bodies/a.txt", "size": "huge"}]),
            b"<ListBucketResult><Contents/></ListBucketResult>",
        ]
        for body in cases:
            store = make_store(QueueTransport([(200, body)]))
            with self.assertRaises(R2StoreError, msg=body[:40]):
                store.list_page("bodies/")

    def test_list_http_error_named(self):
        store = make_store(QueueTransport([(403, b"no")]))
        with self.assertRaises(R2StoreError) as ctx:
            store.list_page("bodies/")
        self.assertEqual(ctx.exception.reason, "r2_http_403")

    def test_invalid_prefix_and_token_refused_before_request(self):
        transport = QueueTransport()
        store = make_store(transport)
        for prefix in ("", "/bodies/", "bodies//x/", "../",
                       "bodies/../curated/", "/"):
            with self.assertRaises(R2StoreError, msg=prefix):
                store.list_page(prefix)
        with self.assertRaises(R2StoreError):
            store.list_page("bodies/", "")
        self.assertEqual(transport.calls, [])


class DeleteObjectTestCase(unittest.TestCase):
    def test_delete_success_idempotent_shape(self):
        transport = QueueTransport([(204, b"")])
        store = make_store(transport)
        result = store.delete_object("bodies/2026-12-24/a1.txt")
        self.assertEqual(result, {
            "key": "bodies/2026-12-24/a1.txt", "deleted": True})
        self.assertEqual(transport.calls[0]["method"], "DELETE")

    def test_delete_non_2xx_is_failure_never_absent(self):
        # Absence is proven by listing, never inferred from a
        # delete error -- not even a 404.
        for status in (404, 500):
            store = make_store(QueueTransport([(status, b"")]))
            with self.assertRaises(R2StoreError) as ctx:
                store.delete_object("bodies/2026-12-24/a1.txt")
            self.assertEqual(ctx.exception.reason,
                             "r2_http_%d" % status)


class CapsAndTransportBoundTestCase(unittest.TestCase):
    def test_store_reserves_no_caps_caller_ledger(self):
        caps = CapCounter()
        transport = QueueTransport([
            (200, b"{}"), (200, list_xml([])), (204, b"")])
        store = make_store(transport, caps=caps)
        store.get_object("manifests/x.json")
        store.list_page("bodies/")
        store.delete_object("bodies/a.txt")
        self.assertEqual(caps.usage(), {
            "class_a_attempts": 0, "put_attempts": 0,
            "class_b_attempts": 0, "bytes_written": 0})

    def test_transport_read_bound_fails_closed(self):
        with mock.patch.object(
                writer_module, "MAX_R2_RESPONSE_BYTES", 10):
            self.assertEqual(
                UrllibR2Transport._read_bounded(
                    io.BytesIO(b"x" * 10)), b"x" * 10)
            with self.assertRaises(ValueError):
                UrllibR2Transport._read_bounded(
                    io.BytesIO(b"x" * 11))


class FakeR2Transport:
    """In-memory bucket speaking the signed-request shapes."""

    def __init__(self, objects=None):
        self.objects = dict(objects or {})
        self.calls = []

    def __call__(self, method, url, headers, body, timeout):
        parsed = urllib.parse.urlparse(url)
        path = urllib.parse.unquote(parsed.path)
        assert path.startswith("/paper-alpaca-data"), path
        key = path[len("/paper-alpaca-data"):]
        key = key[1:] if key.startswith("/") else key
        query = urllib.parse.parse_qs(parsed.query)
        self.calls.append((method, key, query))
        if method == "PUT":
            self.objects[key] = body
            return 200, {"ETag": '"fake"'}, b""
        if method == "DELETE":
            self.objects.pop(key, None)
            return 204, {}, b""
        if method == "GET" and query.get("list-type") == ["2"]:
            prefix = query["prefix"][0]
            keys = sorted(k for k in self.objects
                          if k.startswith(prefix))
            return 200, {}, list_xml([
                {"key": k, "size": len(self.objects[k]),
                 "last_modified": "2026-12-24T11:00:00.000Z"}
                for k in keys])
        if method == "GET":
            if key not in self.objects:
                return 404, {}, b"<Error/>"
            return 200, {}, self.objects[key]
        raise AssertionError(method)

    def methods(self):
        return [call[0] for call in self.calls]


def record(article_id):
    return {
        "record_id": article_id,
        "canonical_url": "https://example.com/%s" % article_id,
        "title": "Headline %s" % article_id,
        "provenance": {"outlet_name": "Example Wire"},
    }


class ScrapeTransport:
    def get(self, url, headers, timeout):
        if url.endswith("/robots.txt"):
            return 404, {}, b""
        body = ("<html><body><article>" + "<p>" + "word " * 80
                + "</p></article></body></html>")
        return 200, {"Content-Type": "text/html"}, \
            body.encode("utf-8")


class CurationR2IntegrationTestCase(unittest.TestCase):
    """Triage + deletion dispatches over the real adapter,
    writer, and guard, against the in-memory bucket."""

    def gated(self, transport, caps):
        store = make_r2_store(
            "write", True, caps=caps, environ=dict(FAKE_ENV),
            transport=transport, clock=lambda: NOW)
        guard = make_kill_switch_guard(
            "write", True, caps=caps, environ=dict(FAKE_ENV),
            transport=transport, clock=lambda: NOW)
        return store, guard

    def seed_triage(self):
        manifest = {
            "run_id": RUN, "outcome": "success",
            "started_at": DATE + "T11:00:00Z",
            "sources": [{"source": "s",
                         "record_ids": ["a1" * 32, "a2" * 32, "a3" * 32]}],
            "objects": [{
                "key": "normalized/%s/%s/batch-0001.json"
                       % (DATE, RUN),
                "layer": "normalized", "records": 3}],
        }
        return FakeR2Transport({
            "manifests/20261224T110000Z-%s.json" % RUN:
                json.dumps(manifest).encode("utf-8"),
            "normalized/%s/%s/batch-0001.json" % (DATE, RUN):
                json.dumps({"records": [record(i) for i in
                                        ("a1" * 32, "a2" * 32, "a3" * 32)]})
                .encode("utf-8"),
        })

    def test_triage_dispatch_puts_reject_log_and_body(self):
        transport = self.seed_triage()
        caps = CapCounter()
        store, guard = self.gated(transport, caps)
        writer = make_writer(
            "write", True, caps=caps, environ=dict(FAKE_ENV),
            transport=transport, clock=lambda: NOW)
        report = run_triage_dispatch(
            store, ScrapeTransport(), run_id=RUN, date_str=DATE,
            reject_ids=["a1" * 32, "a3" * 32], survivor_ids=["a2" * 32],
            writer=writer, dry_run=False, now=NOW,
            kill_switch_guard=guard)
        self.assertEqual(report["outcome"], "success")
        rejects_key = "curated/%s/%s/rejected/rejects-headline.txt" % (
            DATE, RUN)
        self.assertIn(rejects_key, transport.objects)
        self.assertIn("bodies/%s/%s.txt" % (DATE, "a2" * 32),
                      transport.objects)
        # Slice 2a: triage report persisted after the log.
        self.assertIn(
            "curated-index/triage-reports/%s/%s.json"
            % (DATE, RUN), transport.objects)
        # Duplicate-guard claim + reject log + triage report
        # + one body Put + scrape results, all real; claim
        # key landed in R2.
        self.assertEqual(report["writes_attempted"], 5)
        self.assertIn(report["scrape_results_key"],
                      transport.objects)
        self.assertIn(report["duplicate_guard"]["claim_key"],
                      transport.objects)
        # Guard read + manifest + batch + standing-triage-
        # report + standing scrape-results read attempts
        # (absent counts, #312 BLOCK fix) = 5 Class B;
        # manifest listing + triage-report listing
        # (standing-partition selection, pin 2) + claims
        # listing + 5 Puts = 8 Class A.
        # +3 decision-index reads for the event-dedupe
        # comparison set (absent in this fixture).
        self.assertEqual(report["cap_usage"]["class_b_attempts"], 8)
        self.assertEqual(report["cap_usage"]["class_a_attempts"], 8)
        self.assertEqual(report["cap_usage"]["put_attempts"], 5)

    def test_triage_kill_switch_tripped_before_any_read(self):
        transport = self.seed_triage()
        transport.objects["control/kill-switch.json"] = \
            b'{"tripped": true}'
        caps = CapCounter()
        store, guard = self.gated(transport, caps)
        writer = make_writer(
            "write", True, caps=caps, environ=dict(FAKE_ENV),
            transport=transport, clock=lambda: NOW)
        with self.assertRaises(TriageActionsError) as ctx:
            run_triage_dispatch(
                store, ScrapeTransport(), run_id=RUN,
                date_str=DATE, reject_ids=["a1", "a3"],
                survivor_ids=["a2"], writer=writer,
                dry_run=False, now=NOW, kill_switch_guard=guard)
        self.assertEqual(ctx.exception.reason,
                         "kill_switch_tripped")
        self.assertEqual(writer.writes_attempted, 0)
        # Only the guard GET happened.
        self.assertEqual(transport.methods(), ["GET"])
        self.assertEqual(transport.calls[0][1],
                         "control/kill-switch.json")

    def seed_deletion(self):
        objects = {}
        for article_id in ("a1", "a2"):
            objects["curated/%s/%s/%s.reject.txt"
                    % (DATE, RUN, article_id)] = (
                "Article ID: %s\n"
                "Body filepath (R2): r2://paper-alpaca-data/"
                "bodies/%s/%s.txt\n"
                "Decision: REJECT-BODY\n"
                % (article_id, DATE, article_id)).encode("utf-8")
            objects["bodies/%s/%s.txt" % (DATE, article_id)] = \
                b"body"
        return FakeR2Transport(objects)

    def test_deletion_dispatch_deletes_and_verifies(self):
        transport = self.seed_deletion()
        caps = CapCounter()
        store, guard = self.gated(transport, caps)
        report = run_deletion_dispatch(
            store, operation="delete-on-reject", run_id=RUN,
            date_str=DATE, reject_ids=["a1"], dry_run=False,
            caps=caps, kill_switch_guard=guard)
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(report["deletes_attempted"], 1)
        self.assertEqual(report["unrequested_reject_ids"], ["a2"])
        self.assertNotIn("bodies/%s/a1.txt" % DATE,
                         transport.objects)
        self.assertIn("bodies/%s/a2.txt" % DATE,
                      transport.objects)
        # Reject records kept as audit evidence.
        self.assertIn("curated/%s/%s/a1.reject.txt" % (DATE, RUN),
                      transport.objects)
        self.assertEqual(report["deletion"]["moved"], 1)
        self.assertEqual(report["writes_attempted"], 1)
        self.assertEqual(report["bodies_invariant_violation"], 0)
        # Copy landed in bodies-rejected/ via R2Store.put_object.
        self.assertEqual(
            transport.objects["bodies-rejected/%s/a1.txt" % DATE],
            b"body")

    def test_deletion_kill_switch_tripped_before_any_delete(self):
        transport = self.seed_deletion()
        transport.objects["control/kill-switch.json"] = \
            b'{"tripped": true}'
        caps = CapCounter()
        store, guard = self.gated(transport, caps)
        with self.assertRaises(DeletionActionsError) as ctx:
            run_deletion_dispatch(
                store, operation="delete-on-reject", run_id=RUN,
                date_str=DATE, reject_ids=["a1"], dry_run=False,
                caps=caps, kill_switch_guard=guard)
        self.assertEqual(ctx.exception.reason,
                         "kill_switch_tripped")
        self.assertEqual(ctx.exception.deletes_attempted, 0)
        self.assertIsNone(ctx.exception.unrequested_reject_ids)
        self.assertEqual(transport.methods(), ["GET"])
        self.assertIn("bodies/%s/a1.txt" % DATE,
                      transport.objects)


if __name__ == "__main__":
    unittest.main()
