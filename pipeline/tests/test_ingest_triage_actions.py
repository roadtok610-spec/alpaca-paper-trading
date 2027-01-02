"""Actions wiring tests: dispatch orchestration, no-follow
transport, #296 hardening nits. Offline: local store fixtures
and fake transports/resolvers only."""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest.fetcher import (  # noqa: E402
    FetchError,
    NoFollowTransport,
)
from pipeline.ingest.headline_triage import (  # noqa: E402
    TriageError,
    build_headline_reject_log,
    audit_sample,
    validate_triage,
)
from pipeline.ingest import triage_actions  # noqa: E402
from pipeline.ingest.decision_index import (  # noqa: E402
    build_triage_report,
    serialize_triage_report,
)
from pipeline.ingest.triage_actions import (  # noqa: E402
    LocalDirectoryStore,
    StoreObjectAbsent,
    TriageActionsError,
    main,
    run_triage_dispatch,
)
from pipeline.ingest.writer import (  # noqa: E402
    NullWriter,
    R2WriteError,
    WritePathUnavailable,
)

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
# Real record_ids are sha256 hexdigests (64 hex); the persisted
# triage report (slice 2a) validates that shape strictly.
A1, A2, A3 = "a1" * 32, "a2" * 32, "a3" * 32
BODY = ("<html><body><article>" + "<p>" + "word " * 80
        + "</p></article></body></html>")


def record(article_id, outlet="Example Wire"):
    return {
        "record_id": article_id,
        "canonical_url": "https://example.com/%s" % article_id,
        "title": "Headline %s" % article_id,
        "published_at_raw": "Thu, 24 Dec 2026 11:00:00 GMT",
        "provenance": {"outlet_name": outlet},
    }


def seed_store(root, run_id="run-1", date="2026-12-24",
               ids=(A1, A2, A3)):
    manifest = {
        "run_id": run_id,
        "outcome": "success",
        "started_at": date + "T11:00:00Z",
        "sources": [{"source": "google-news-earnings-guidance",
                     "record_ids": list(ids)}],
        "objects": [{
            "key": "normalized/%s/%s/batch-0001.json"
                   % (date, run_id),
            "layer": "normalized", "records": len(ids),
        }],
    }
    files = {
        "manifests/20261224T110000Z-%s.json" % run_id: manifest,
        "normalized/%s/%s/batch-0001.json" % (date, run_id): {
            "records": [record(i) for i in ids]},
    }
    for key, payload in files.items():
        path = os.path.join(root, key)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
    return manifest


class FakeTransport:
    def __init__(self):
        self.calls = []

    def get(self, url, headers, timeout):
        self.calls.append(url)
        if url.endswith("/robots.txt"):
            return 404, {}, b""
        return 200, {"Content-Type": "text/html"}, \
            BODY.encode("utf-8")


class DispatchTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        seed_store(self.tmp.name)
        self.store = LocalDirectoryStore(self.tmp.name)
        self.transport = FakeTransport()

    def dispatch(self, **overrides):
        kwargs = dict(run_id="run-1", date_str="2026-12-24",
                      reject_ids=[A1], survivor_ids=[A2, A3],
                      audit_sample_size=1, now=NOW)
        kwargs.update(overrides)
        return run_triage_dispatch(
            self.store, self.transport, **kwargs)

    def test_full_dispatch_dry_run(self):
        report = self.dispatch()
        self.assertEqual(report["outcome"], "success")
        self.assertTrue(report["dry_run"])
        self.assertEqual(report["writes_attempted"], 0)
        self.assertEqual(report["completeness"], {
            "items_seen": 3, "headline_rejects": 1,
            "ranked_pool": 2, "survivors": 2,
            "not_selected_below_pool": 0,
            "already_curated": 0, "stale_drop": 0, "complete": True})
        self.assertEqual(
            report["rejects_key"],
            "curated/2026-12-24/run-1/rejected/rejects-headline.txt")
        self.assertEqual(report["audit_sample_ids"], [A1])
        self.assertEqual(report["scrape"]["scraped"], 2)
        keys = [o["key"] for o in report["would_be_objects"]]
        self.assertEqual(keys[0], report["rejects_key"])
        # Slice 2a: triage report Put immediately after the log.
        self.assertEqual(
            report["triage_report_key"],
            "curated-index/triage-reports/2026-12-24/run-1.json")
        self.assertEqual(keys[1], report["triage_report_key"])
        self.assertIn("bodies/2026-12-24/%s.txt" % A2, keys)
        # One ledger: log Put + triage-report Put + 2 body
        # Puts + scrape-results Put; manifest listing +
        # triage-report listing + duplicate-guard claims
        # listing Class A (dry-run puts no claim).
        self.assertEqual(report["cap_usage"]["put_attempts"], 5)
        self.assertEqual(
            report["cap_usage"]["class_a_attempts"], 3 + 5)
        self.assertEqual(
            report["duplicate_guard"]["status"],
            "no_existing_claim_dry_run")
        # Manifest + batch + existing-triage-report +
        # standing scrape-results read attempts (absent
        # counts, #312 BLOCK fix).
        # manifest + normalized batch + standing-report check
        # + headline-log check, plus 3 decision-index reads
        # for the event-dedupe comparison set (absent here).
        self.assertEqual(report["cap_usage"]["class_b_attempts"], 7)

    def test_feed_body_pool_materializes_without_fetch(self):
        # Benzinga full text + Alpaca summary (Ben Dec 27):
        # bodies/ entries from the record, zero publisher
        # fetch; an already-stored same-hash body is existing
        # (no Put), depth stamps differ.
        records = []
        for article_id, source, stamp, depth_hash in (
                (A2, "benzinga", "benzinga-rss-full-text", "h2"),
                (A3, "alpaca-news", "alpaca-include-content",
                 "h3")):
            rec = record(article_id)
            rec.update(source=source, content_hash=depth_hash,
                       snippet="feed body text " * 30)
            rec["provenance"]["body_source"] = stamp
            records.append(rec)
        batch = os.path.join(
            self.tmp.name,
            "normalized/2026-12-24/run-1/batch-0001.json")
        with open(batch, "w", encoding="utf-8") as fh:
            json.dump({"records": [record(A1)] + records}, fh)
        existing = os.path.join(
            self.tmp.name, "bodies/2026-12-24/%s.txt" % A3)
        os.makedirs(os.path.dirname(existing), exist_ok=True)
        with open(existing, "w", encoding="utf-8") as fh:
            fh.write("article_id: %s\ncontent_hash: h3\n"
                     "---\nold\n" % A3)
        report = self.dispatch()
        scrape = report["scrape"]
        self.assertEqual(
            [r["status"] for r in scrape["results"]],
            ["body_materialized",
             "body_materialized_existing"])
        self.assertEqual(
            [r["body_depth"] for r in scrape["results"]],
            ["full_text", "summary"])
        self.assertEqual(scrape["attempted"], 0)
        self.assertEqual(scrape["bodies_stored"], 1)
        self.assertEqual(self.transport.calls, [])
        keys = [o["key"] for o in report["would_be_objects"]]
        self.assertIn("bodies/2026-12-24/%s.txt" % A2, keys)
        self.assertNotIn("bodies/2026-12-24/%s.txt" % A3, keys)

    def test_incomplete_triage_fails_before_fetch_or_put(self):
        writer = NullWriter()
        with self.assertRaises(TriageError):
            self.dispatch(survivor_ids=[A2], writer=writer)
        self.assertEqual(self.transport.calls, [])
        self.assertEqual(writer.would_be, [])

    def test_negative_audit_sample_size_fails_before_put_fetch(self):
        # Data BLOCK #300 item 1: size validated up front, so
        # writer and transport stay untouched on a bad size.
        writer = NullWriter()
        for bad in (-1, True, 1.5, "1"):
            with self.assertRaises(TriageError, msg=repr(bad)):
                self.dispatch(audit_sample_size=bad, writer=writer)
        self.assertEqual(self.transport.calls, [])
        self.assertEqual(writer.would_be, [])
        self.assertEqual(writer.caps.usage()["put_attempts"], 0)

    def test_cli_negative_audit_sample_size_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            report_path = os.path.join(tmp, "report.json")
            code = main(["--run-id", "run-1", "--date",
                         "2026-12-24", "--reject-ids", A1,
                         "--survivor-ids", A2 + "," + A3,
                         "--audit-sample-size", "-1",
                         "--store-dir", self.tmp.name,
                         "--report", report_path])
            self.assertEqual(code, 1)
            with open(report_path, encoding="utf-8") as fh:
                report = json.load(fh)
            self.assertIn("sample_size", report["detail"])
            self.assertEqual(report["writes_attempted"], 0)

    def test_cli_failure_after_put_reports_actual_writes(self):
        # Data BLOCK #300 item 3: error report must carry the
        # writer's actual attempts, not a hardcoded 0.
        class CountingWriter(NullWriter):
            def __init__(self):
                super().__init__()
                self.attempts = 0

            @property
            def writes_attempted(self):
                return self.attempts

            def put(self, key, body, content_type=None):
                self.attempts += 1
                return super().put(key, body,
                                   content_type=content_type)

        writer = CountingWriter()
        with tempfile.TemporaryDirectory() as tmp:
            report_path = os.path.join(tmp, "report.json")
            with mock.patch.object(
                    triage_actions, "make_writer",
                    return_value=writer), \
                    mock.patch.object(
                        triage_actions, "scrape_survivors",
                        side_effect=TriageError("boom after Put")):
                code = main(["--run-id", "run-1", "--date",
                             "2026-12-24", "--reject-ids", A1,
                             "--survivor-ids", A2 + "," + A3,
                             "--store-dir", self.tmp.name,
                             "--report", report_path])
            self.assertEqual(code, 1)
            with open(report_path, encoding="utf-8") as fh:
                report = json.load(fh)
            # Reject-log + triage-report Puts happened before
            # the failure (slice 2a ordering).
            self.assertEqual(writer.attempts, 2)
            self.assertEqual(report["writes_attempted"], 2)

    def test_unknown_run_id_fails_loudly(self):
        with self.assertRaises(TriageActionsError) as ctx:
            self.dispatch(run_id="run-404")
        self.assertEqual(ctx.exception.reason, "manifest_not_found")

    def test_date_mismatch_refused(self):
        with self.assertRaises(TriageActionsError) as ctx:
            self.dispatch(date_str="2026-12-23")
        self.assertEqual(ctx.exception.reason, "date_run_mismatch")
        self.assertEqual(self.transport.calls, [])

    def test_dry_run_false_refused_before_store_read(self):
        with self.assertRaises(WritePathUnavailable):
            self.dispatch(dry_run=False)

    def test_cli_without_store_dir_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            report_path = os.path.join(tmp, "report.json")
            code = main(["--run-id", "run-1", "--date",
                         "2026-12-24", "--reject-ids", A1,
                         "--survivor-ids", A2 + "," + A3,
                         "--report", report_path])
            self.assertEqual(code, 1)
            with open(report_path, encoding="utf-8") as fh:
                report = json.load(fh)
            self.assertEqual(
                report["reason"], "r2_store_unavailable_phase3")
            self.assertEqual(report["writes_attempted"], 0)

    def test_cli_with_store_dir_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            report_path = os.path.join(tmp, "report.json")
            # Survivor fetch would hit the network via the real
            # transport; keep survivors empty and reject all.
            code = main(["--run-id", "run-1", "--date",
                         "2026-12-24",
                         "--reject-ids", ",".join([A1, A2, A3]),
                         "--survivor-ids", "",
                         "--store-dir", self.tmp.name,
                         "--report", report_path])
            self.assertEqual(code, 0)
            with open(report_path, encoding="utf-8") as fh:
                report = json.load(fh)
            self.assertEqual(report["outcome"], "success")
            self.assertEqual(report["reject_log_lines"], 3)


class LocalStoreTestCase(unittest.TestCase):
    def test_delete_object_idempotent_absent(self):
        # The pinned contract the Actions wiring consumes:
        # deleting an absent key succeeds; absence is proven by
        # listing, never inferred from a delete error.
        with tempfile.TemporaryDirectory() as tmp:
            store = LocalDirectoryStore(tmp)
            store.delete_object("bodies/2026-12-24/nope.txt")
            path = os.path.join(tmp, "bodies", "2026-12-24")
            os.makedirs(path)
            with open(os.path.join(path, "a1.txt"), "w") as fh:
                fh.write("body")
            store.delete_object("bodies/2026-12-24/a1.txt")
            store.delete_object("bodies/2026-12-24/a1.txt")
            page = store.list_page("bodies/")
            self.assertEqual(page["objects"], [])

    def test_traversal_refused_and_absent_get_loud(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = LocalDirectoryStore(tmp)
            with self.assertRaises(TriageActionsError):
                store.get_object("../outside.txt")
            with self.assertRaises(StoreObjectAbsent):
                store.get_object("manifests/nope.json")


class HardeningNitTestCase(unittest.TestCase):
    """Data nits from #296, bound to this PR."""

    MANIFEST = {"sources": [{"source": "s",
                             "record_ids": ["a1", "a2"]}]}

    def test_bare_string_list_refused(self):
        with self.assertRaises(TriageError):
            validate_triage(self.MANIFEST, reject_ids="a1",
                            survivor_ids=["a2"])
        with self.assertRaises(TriageError):
            audit_sample("a1", 1, run_id="run-1")

    def test_audit_sample_size_hardening(self):
        for bad in (-1, 1.5, "1", True, None):
            with self.assertRaises(TriageError, msg=repr(bad)):
                audit_sample(["a1"], bad, run_id="run-1")
        self.assertEqual(audit_sample(["a1"], 0, run_id="r"), [])
        self.assertEqual(
            audit_sample(["a1"], 5, run_id="r"), ["a1"])


class FakeConnection:
    def __init__(self, status=200, headers=None, body=b"ok"):
        self.status = status
        self.headers = headers or []
        self.body = body
        self.requested = None
        self.closed = False

    def request(self, method, path, headers=None):
        self.requested = (method, path, headers)

    def getresponse(self):
        return self

    def read(self, amount=None):
        return self.body[:amount] if amount else self.body

    def getheaders(self):
        return self.headers

    def close(self):
        self.closed = True


class NoFollowTransportTestCase(unittest.TestCase):
    def transport(self, conn, answers=("93.184.216.34",),
                  max_bytes=100):
        seen = {}

        def factory(scheme, host, ip, port, timeout):
            seen.update(scheme=scheme, host=host, ip=ip, port=port)
            return conn

        transport = NoFollowTransport(
            max_bytes=max_bytes,
            resolver=lambda host, port: list(answers),
            connection_factory=factory)
        return transport, seen

    def test_redirect_returned_not_followed(self):
        conn = FakeConnection(
            status=302, headers=[("Location", "https://x.test/")],
            body=b"")
        transport, seen = self.transport(conn)
        status, headers, _body = transport.get(
            "https://example.com/a?b=1", {}, 10)
        self.assertEqual(status, 302)
        self.assertEqual(headers["Location"], "https://x.test/")
        self.assertEqual(seen["ip"], "93.184.216.34")
        self.assertEqual(seen["host"], "example.com")
        self.assertEqual(conn.requested[1], "/a?b=1")
        self.assertTrue(conn.closed)

    def test_non_public_dns_answer_poisons_set(self):
        conn = FakeConnection()
        transport, _seen = self.transport(
            conn, answers=("93.184.216.34", "127.0.0.1"))
        with self.assertRaises(FetchError) as ctx:
            transport.get("https://example.com/", {}, 10)
        self.assertEqual(ctx.exception.reason, "dns_non_public")
        self.assertIsNone(conn.requested)

    def test_response_size_limit(self):
        conn = FakeConnection(body=b"x" * 101)
        transport, _seen = self.transport(conn, max_bytes=100)
        with self.assertRaises(FetchError) as ctx:
            transport.get("https://example.com/", {}, 10)
        self.assertEqual(
            ctx.exception.reason, "response_too_large")

    def test_malformed_and_non_default_ports_refused(self):
        # Data BLOCK #300 item 2 + Primary port ruling:
        # scheme-default ports only; malformed/out-of-range and
        # non-default ports are named invalid_url refusals
        # before DNS or fetch, never a bare ValueError.
        conn = FakeConnection()
        transport, _seen = self.transport(conn)
        for url in ("https://example.com:99999/a",
                    "https://example.com:abc/a",
                    "https://example.com:8443/a",
                    "http://example.com:8080/a",
                    "https://example.com:80/a",
                    "http://example.com:443/a"):
            with self.assertRaises(FetchError, msg=url) as ctx:
                transport.get(url, {}, 10)
            self.assertEqual(ctx.exception.reason, "invalid_url",
                             msg=url)
        self.assertIsNone(conn.requested)

    def test_explicit_default_port_allowed(self):
        for url, port in (("https://example.com:443/a", 443),
                          ("http://example.com:80/a", 80)):
            transport, seen = self.transport(FakeConnection())
            status, _headers, _body = transport.get(url, {}, 10)
            self.assertEqual(status, 200, msg=url)
            self.assertEqual(seen["port"], port, msg=url)

    def test_caller_host_and_encoding_headers_forced(self):
        conn = FakeConnection()
        transport, _seen = self.transport(conn)
        transport.get("https://example.com/a",
                      {"Host": "evil.test",
                       "accept-encoding": "gzip",
                       "User-Agent": "test"}, 10)
        sent = conn.requested[2]
        self.assertNotIn("Host", sent)
        self.assertNotIn("host", {k.lower() for k in sent}
                         - {"accept-encoding"})
        self.assertEqual(sent["Accept-Encoding"], "identity")
        self.assertEqual(sent["User-Agent"], "test")

    def test_userinfo_and_scheme_refused(self):
        transport, _seen = self.transport(FakeConnection())
        for url in ("https://user@example.com/",
                    "file:///etc/passwd"):
            with self.assertRaises(FetchError, msg=url):
                transport.get(url, {}, 10)


class CurationCliGateTestCase(unittest.TestCase):
    """CURATION_WRITES_ENABLED gates curation independently of
    ingest's PIPELINE_WRITES_ENABLED (which stays absent)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        seed_store(self.tmp.name)
        self.report = os.path.join(self.tmp.name, "report.json")

    def run_cli(self, argv, env):
        with mock.patch.dict(os.environ, env, clear=True):
            with mock.patch("sys.stdout"):
                code = main(argv + ["--report", self.report])
        with open(self.report, encoding="utf-8") as fh:
            return code, json.load(fh)

    def argv(self, mode):
        return ["--run-id", "run-1", "--date", "2026-12-24",
                "--reject-ids", ",".join([A1, A2, A3]), "--survivor-ids", "",
                "--mode", mode]

    def test_write_without_curation_variable_fails_closed(self):
        # Ingest's variable set does not enable curation.
        code, report = self.run_cli(self.argv("write"), {
            "PIPELINE_WRITES_ENABLED": "true"})
        self.assertEqual(code, 1)
        self.assertEqual(report["reason"], "writes_not_enabled")
        self.assertIn("CURATION_WRITES_ENABLED", report["detail"])
        self.assertEqual(report["writes_attempted"], 0)

    def test_dry_run_with_curation_variable_still_no_store(self):
        # Secrets are wired only for write+enabled; a dry-run
        # dispatch holds no credentials and cannot read R2.
        code, report = self.run_cli(self.argv("dry-run"), {
            "CURATION_WRITES_ENABLED": "true"})
        self.assertEqual(code, 1)
        self.assertEqual(report["reason"],
                         "r2_store_unavailable_phase3")
        self.assertEqual(report["writes_attempted"], 0)

    def test_write_enabled_missing_r2_config_fails_closed(self):
        code, report = self.run_cli(self.argv("write"), {
            "CURATION_WRITES_ENABLED": "true"})
        self.assertEqual(code, 1)
        self.assertEqual(report["reason"], "WritePathUnavailable")
        self.assertEqual(report["writes_attempted"], 0)

    def test_write_enabled_constructs_store_writer_guard(self):
        class FakeWriter(NullWriter):
            is_real_r2_writer = True

            def __init__(self, caps):
                super().__init__(caps=caps)
                self.attempts = 0
                self.keys = []

            @property
            def writes_attempted(self):
                return self.attempts

            def put(self, key, body, content_type=None):
                self.attempts += 1
                self.keys.append(key)
                return {"key": key, "size": len(body)}

        class ClearGuard:
            def kill_switch_tripped(self):
                return False

        calls = []

        def fake_writer(mode, enabled, caps=None):
            calls.append(("writer", mode, enabled))
            return FakeWriter(caps)

        def fake_store(mode, enabled, caps=None):
            calls.append(("store", mode, enabled))
            return LocalDirectoryStore(self.tmp.name)

        def fake_guard(mode, enabled, caps=None):
            calls.append(("guard", mode, enabled))
            return ClearGuard()

        with mock.patch.object(triage_actions, "make_writer",
                               fake_writer), \
                mock.patch.object(triage_actions, "make_r2_store",
                                  fake_store), \
                mock.patch.object(
                    triage_actions, "make_kill_switch_guard",
                    fake_guard):
            code, report = self.run_cli(self.argv("write"), {
                "CURATION_WRITES_ENABLED": "yes"})
        self.assertEqual(code, 0)
        self.assertEqual(report["outcome"], "success")
        # Duplicate-guard claim Put + reject log + triage
        # report + scrape results (attempted-0 still Puts;
        # no survivors in this CLI fixture).
        self.assertEqual(report["writes_attempted"], 4)
        self.assertEqual(
            report["duplicate_guard"]["status"], "claimed")
        self.assertEqual(calls, [("writer", "write", True),
                                 ("store", "write", True),
                                 ("guard", "write", True)])

    def test_kill_switch_tripped_cli_fails_before_store(self):
        class FakeWriter(NullWriter):
            is_real_r2_writer = True

        class TrippedGuard:
            def kill_switch_tripped(self):
                return True

        class ExplodingStore:
            def list_page(self, prefix, token=None):
                raise AssertionError("store must not be read")

            def get_object(self, key):
                raise AssertionError("store must not be read")

            def delete_object(self, key):
                raise AssertionError("store must not be read")

        with mock.patch.object(
                triage_actions, "make_writer",
                lambda mode, enabled, caps=None:
                FakeWriter(caps=caps)), \
                mock.patch.object(
                    triage_actions, "make_r2_store",
                    lambda mode, enabled, caps=None:
                    ExplodingStore()), \
                mock.patch.object(
                    triage_actions, "make_kill_switch_guard",
                    lambda mode, enabled, caps=None:
                    TrippedGuard()):
            code, report = self.run_cli(self.argv("write"), {
                "CURATION_WRITES_ENABLED": "1"})
        self.assertEqual(code, 1)
        self.assertEqual(report["reason"], "kill_switch_tripped")
        self.assertEqual(report["writes_attempted"], 0)


    def test_r2_write_failure_emits_counted_report(self):
        # Real writer constructed, reject-log Put fails: the
        # CLI report carries the actual attempt, no traceback.
        class FailingWriter(NullWriter):
            is_real_r2_writer = True

            @property
            def writes_attempted(self):
                return 1

            def put(self, key, body, content_type=None):
                raise R2WriteError(
                    "R2 Put %r returned HTTP 500" % key,
                    reason="r2_http_500", status=500)

        class ClearGuard:
            def kill_switch_tripped(self):
                return False

        with mock.patch.object(
                triage_actions, "make_writer",
                lambda mode, enabled, caps=None:
                FailingWriter(caps=caps)), \
                mock.patch.object(
                    triage_actions, "make_r2_store",
                    lambda mode, enabled, caps=None:
                    LocalDirectoryStore(self.tmp.name)), \
                mock.patch.object(
                    triage_actions, "make_kill_switch_guard",
                    lambda mode, enabled, caps=None:
                    ClearGuard()):
            code, report = self.run_cli(self.argv("write"), {
                "CURATION_WRITES_ENABLED": "true"})
        self.assertEqual(code, 1)
        self.assertEqual(report["reason"], "r2_http_500")
        self.assertEqual(report["writes_attempted"], 1)


class TriageReportPersistenceTestCase(unittest.TestCase):
    """Slice 2a (ruling item 5): report Put after the reject
    log, before scrape; failure aborts named; cap projection
    includes the report Put before the first Put; same-run_id
    repair is idempotent, new run_id cannot re-decide a
    manifest."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        seed_store(self.tmp.name)
        self.store = LocalDirectoryStore(self.tmp.name)
        self.transport = FakeTransport()

    def dispatch(self, writer, **overrides):
        kwargs = dict(run_id="run-1", date_str="2026-12-24",
                      reject_ids=[A1], survivor_ids=[A2],
                      already_curated_ids=[A3], now=NOW,
                      writer=writer)
        kwargs.update(overrides)
        return run_triage_dispatch(
            self.store, self.transport, **kwargs)

    def test_report_persisted_shape_and_order(self):
        writer = NullWriter()
        report = self.dispatch(writer)
        keys = [o["key"] for o in writer.would_be]
        self.assertEqual(keys[:2], [
            "curated/2026-12-24/run-1/rejected/rejects-headline.txt",
            "curated-index/triage-reports/2026-12-24/run-1.json"])
        self.assertEqual(report["triage_report_key"], keys[1])

    def test_report_put_failure_aborts_before_scrape(self):
        class ReportFailingWriter(NullWriter):
            @property
            def writes_attempted(self):
                return len(self.would_be)

            def put(self, key, body, content_type=None):
                if key.startswith("curated-index/"):
                    self.caps.reserve(class_a=1, put=1,
                                      bytes_=len(body))
                    raise R2WriteError(
                        "boom", reason="r2_http_500")
                return super().put(key, body,
                                   content_type=content_type)

        writer = ReportFailingWriter()
        with self.assertRaises(TriageActionsError) as ctx:
            self.dispatch(writer)
        self.assertEqual(ctx.exception.reason,
                         "triage_report_put_failed")
        # Scraper/fetcher never called; reject-log Put counted.
        self.assertEqual(self.transport.calls, [])
        self.assertEqual(writer.writes_attempted, 1)
        self.assertEqual(
            [o["key"] for o in writer.would_be],
            ["curated/2026-12-24/run-1/rejected/rejects-headline.txt"])

    def test_cap_projection_refuses_before_first_put(self):
        writer = NullWriter()
        # Leave room for exactly one Put: log+report projection
        # must refuse before either Put lands.
        writer.caps.reserve(class_a=99, put=79)
        with self.assertRaises(Exception) as ctx:
            self.dispatch(writer)
        self.assertEqual(type(ctx.exception).__name__,
                         "CapExceeded")
        self.assertEqual(writer.would_be, [])
        self.assertEqual(self.transport.calls, [])

    def seed_existing_report(self, **overrides):
        kwargs = dict(
            run_id="run-1", date_str="2026-12-24",
            manifest_key="manifests/20261224T110000Z-run-1.json",
            reject_ids=[A1], survivor_ids=[A2],
            already_curated_ids=[A3])
        kwargs.update(overrides)
        path = os.path.join(
            self.tmp.name,
            "curated-index/triage-reports/2026-12-24/run-1.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(serialize_triage_report(
                build_triage_report(**kwargs)))

    def seed_existing_log(self, text="log\n"):
        path = os.path.join(
            self.tmp.name,
            "curated/2026-12-24/run-1/rejected/"
            "rejects-headline.txt")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)

    def test_shifted_partition_fails_closed_without_flag(self):
        # Data pin 2 (Dec 27 two-pass folder, #pipeline
        # ts 1798598783.906209; Primary assignment
        # #prs ts 1798603608.930009): a second pass over an
        # already-triaged manifest with a shifted partition
        # fails loud -- the old already_complete success let
        # pool decisions land against the pass-1 partition.
        # No overwrite, no re-scrape, zero writes.
        self.seed_existing_report()
        self.seed_existing_log()
        writer = NullWriter()
        with self.assertRaises(TriageActionsError) as ctx:
            self.dispatch(
                writer, reject_ids=[A2], survivor_ids=[A1],
                already_curated_ids=[A3])
        self.assertEqual(
            ctx.exception.reason,
            "shifted_partition_requires_supersede")
        self.assertEqual(writer.would_be, [])
        self.assertEqual(self.transport.calls, [])
        self.assertEqual(writer.writes_attempted, 0)

    def test_shifted_partition_supersede_flag_lands_v1_pair(self):
        # Sanctioned path: explicit supersede flag lands the
        # versioned pair beside the preserved originals from
        # the start, so folder decisions align with the
        # standing partition readers select.
        self.seed_existing_report()
        self.seed_existing_log()
        writer = NullWriter()
        report = self.dispatch(
            writer, reject_ids=[A2], survivor_ids=[A1],
            already_curated_ids=[A3],
            supersede_partition=True)
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(report["partition_version"], 1)
        self.assertEqual(
            report["superseded_partition_version"], 0)
        self.assertEqual(
            report["rejects_key"],
            "curated/2026-12-24/run-1/rejected/"
            "rejects-headline.superseding-1.txt")
        self.assertEqual(
            report["triage_report_key"],
            "curated-index/triage-reports/2026-12-24/"
            "run-1.superseding-1.json")
        keys = [o["key"] for o in writer.would_be]
        self.assertEqual(keys[:2], [report["rejects_key"],
                                    report["triage_report_key"]])
        self.assertNotIn(
            "curated/2026-12-24/run-1/rejected/"
            "rejects-headline.txt", keys)
        self.assertEqual(report["scrape"]["scraped"], 1)

    def seed_superseding_log(self, version, text):
        path = os.path.join(
            self.tmp.name,
            "curated/2026-12-24/run-1/rejected/"
            "rejects-headline.superseding-%d.txt" % version)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)

    def test_partial_supersede_log_ahead_completes(self):
        # Data nit on #373 (binding before first supersede
        # dispatch): log v1 Put landed, report v1 Put failed,
        # so report v0 + log v1 stand. Re-dispatching the same
        # sanctioned supersede must complete the pair (re-Put
        # the byte-identical log, land report v1), not refuse
        # decision_index_disagreement with no retry path.
        self.seed_existing_report()
        self.seed_existing_log()
        self.seed_superseding_log(
            1, build_headline_reject_log([record(A2)], [A2]))
        writer = NullWriter()
        report = self.dispatch(
            writer, reject_ids=[A2], survivor_ids=[A1],
            already_curated_ids=[A3],
            supersede_partition=True)
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(report["partition_version"], 1)
        self.assertEqual(
            report["superseded_partition_version"], 0)
        self.assertEqual(
            report["rejects_key"],
            "curated/2026-12-24/run-1/rejected/"
            "rejects-headline.superseding-1.txt")
        self.assertEqual(
            report["triage_report_key"],
            "curated-index/triage-reports/2026-12-24/"
            "run-1.superseding-1.json")
        keys = [o["key"] for o in writer.would_be]
        self.assertEqual(keys[:2], [report["rejects_key"],
                                    report["triage_report_key"]])

    def test_partial_supersede_log_ahead_mismatch_refused(self):
        # Log-ahead-by-one whose content is not the submitted
        # log is not this dispatch's partial landing: refuse
        # loud, never overwrite it to force the pair.
        self.seed_existing_report()
        self.seed_existing_log()
        self.seed_superseding_log(
            1, build_headline_reject_log([record(A3)], [A3]))
        writer = NullWriter()
        with self.assertRaises(TriageActionsError) as ctx:
            self.dispatch(
                writer, reject_ids=[A2], survivor_ids=[A1],
                already_curated_ids=[A3],
                supersede_partition=True)
        self.assertEqual(
            ctx.exception.reason,
            "decision_index_disagreement")
        self.assertEqual(writer.would_be, [])
        self.assertEqual(self.transport.calls, [])

    def test_identical_repair_with_log_ahead_refused(self):
        # Standing report v0 + log v1 (partial supersede of a
        # shifted partition): an identical-to-v0 repair must
        # not silently re-Put the v0 pair under the unpaired
        # v1 log; the sanctioned completion is re-dispatching
        # the shifted partition with the flag.
        self.seed_existing_report()
        self.seed_existing_log()
        self.seed_superseding_log(
            1, build_headline_reject_log([record(A2)], [A2]))
        writer = NullWriter()
        with self.assertRaises(TriageActionsError) as ctx:
            self.dispatch(writer)
        self.assertEqual(
            ctx.exception.reason,
            "decision_index_disagreement")
        self.assertEqual(writer.would_be, [])
        self.assertEqual(self.transport.calls, [])

    def test_supersede_flag_without_standing_report_refused(self):
        writer = NullWriter()
        with self.assertRaises(TriageActionsError) as ctx:
            self.dispatch(writer, supersede_partition=True)
        self.assertEqual(
            ctx.exception.reason,
            "supersede_without_standing_partition")
        self.assertEqual(writer.would_be, [])
        self.assertEqual(self.transport.calls, [])

    def test_identical_partition_existing_report_repair_proceeds(self):
        self.seed_existing_report()
        writer = NullWriter()
        report = self.dispatch(writer)
        self.assertEqual(report["outcome"], "success")
        keys = [o["key"] for o in writer.would_be]
        self.assertEqual(keys[:2], [
            "curated/2026-12-24/run-1/rejected/rejects-headline.txt",
            "curated-index/triage-reports/2026-12-24/run-1.json"])
        self.assertEqual(report["scrape"]["scraped"], 1)

    def test_corrupt_existing_report_fails_loud_no_put(self):
        path = os.path.join(
            self.tmp.name,
            "curated-index/triage-reports/2026-12-24/run-1.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(b"not json")
        writer = NullWriter()
        with self.assertRaises(TriageActionsError) as ctx:
            self.dispatch(writer)
        self.assertEqual(ctx.exception.reason,
                         "decision_index_corrupt")
        self.assertEqual(writer.would_be, [])
        self.assertEqual(self.transport.calls, [])

    def test_same_run_repair_idempotent_new_run_refused(self):
        bodies = []

        class CapturingWriter(NullWriter):
            def put(self, key, body, content_type=None):
                if key.startswith("curated-index/"):
                    bodies.append((key, body))
                return super().put(key, body,
                                   content_type=content_type)

        self.dispatch(CapturingWriter())
        self.dispatch(CapturingWriter())
        # Triage report + scrape results per dispatch
        # (dry-run writes nothing to the store, so the
        # second dispatch re-derives both byte-identically).
        self.assertEqual(len(bodies), 4)
        self.assertEqual(bodies[:2], bodies[2:])
        # A new run_id cannot name the same manifest, so its
        # decisions cannot double-count under a second run.
        with self.assertRaises(TriageActionsError) as ctx:
            self.dispatch(NullWriter(), run_id="run-2")
        self.assertEqual(ctx.exception.reason,
                         "manifest_not_found")


if __name__ == "__main__":
    unittest.main()
