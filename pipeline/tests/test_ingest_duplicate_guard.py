"""Duplicate-dispatch guard tests (Primary ruling Dec 26, 2026,
#curation thread ts 1798319121.941199; Data/QA pins adopted).

Offline only: fake stores/transports, no network, no credentials.
"""
import json
import os
import tempfile
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest.caps import CapCounter  # noqa: E402
from pipeline.ingest.duplicate_guard import (  # noqa: E402
    DuplicateGuardError,
    check_and_claim,
    check_claims_read_only,
    claim_key,
    derive_window_key,
    validate_window_key,
    window_key_from_run_id,
)
from pipeline.ingest.fetcher import Transport  # noqa: E402
from pipeline.ingest.run import run_ingest  # noqa: E402
from pipeline.ingest.step_summary import render_summary  # noqa: E402
from pipeline.ingest.writer import NullWriter  # noqa: E402
from pipeline.tests.helpers import google_only_registry  # noqa: E402

NOW = datetime(2026, 12, 26, 20, 7, 0, tzinfo=timezone.utc)
WINDOW = "20261226T2000Z"
FAKE_ENV = {
    "CLOUDFLARE_ACCOUNT_ID": "0123456789abcdef0123456789abcdef",
    "R2_ACCESS_KEY_ID": "fake-access-key-for-tests",
    "R2_SECRET_ACCESS_KEY": "fake-secret-key-for-tests-only",
}
FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "fixtures")


class FakeStore:
    def __init__(self, objects=None):
        self.objects = dict(objects or {})

    def list_page(self, prefix, continuation_token=None):
        keys = sorted(k for k in self.objects
                      if k.startswith(prefix))
        return {"objects": [{"key": k} for k in keys],
                "continuation_token": None}

    def get_object(self, key):
        return self.objects[key]


class RecordingWriter(NullWriter):
    is_real_r2_writer = True

    def __init__(self, store=None, caps=None):
        super().__init__(caps=caps)
        self.store = store
        self.attempts = 0

    @property
    def writes_attempted(self):
        return self.attempts

    def put(self, key, body, content_type=None):
        result = super().put(key, body, content_type=content_type)
        self.attempts += 1
        if self.store is not None:
            self.store.objects[key] = (
                body.encode("utf-8") if isinstance(body, str)
                else body)
        return result


def claim(store, writer, caps, **overrides):
    kwargs = dict(workflow="ingest", window_key=WINDOW,
                  run_id="20261226T200512Z-b39a6640",
                  force=False, dry_run=False,
                  claimed_at="2026-12-26T20:05:12Z")
    kwargs.update(overrides)
    return check_and_claim(store, writer, caps, **kwargs)


class WindowKeyTestCase(unittest.TestCase):
    def test_canonical_window_key(self):
        self.assertEqual(validate_window_key(WINDOW), WINDOW)
        self.assertEqual(derive_window_key(NOW), WINDOW)
        self.assertEqual(
            window_key_from_run_id("20261226T200707Z-dbfa29ff"),
            WINDOW)

    def test_noncanonical_window_keys_rejected(self):
        for bad in ("20261226T2007Z", "20261226t2000z",
                    "2026-12-26T20:00Z", "../20261226T2000Z",
                    "20261326T2000Z", "20261226T2400Z", "", None,
                    "cycle-5"):
            with self.assertRaises(DuplicateGuardError,
                                   msg=repr(bad)) as ctx:
                validate_window_key(bad)
            self.assertEqual(ctx.exception.reason,
                             "invalid_window_key")

    def test_derive_window_key_converts_to_utc_before_flooring(self):
        # #322 nit 3: minute-offset zones. 01:37+05:30 is
        # 20:07 UTC, in the 20:00 slot -- flooring the local
        # minute first would wrongly give 20:30.
        ist = timezone(timedelta(hours=5, minutes=30))
        self.assertEqual(
            derive_window_key(
                datetime(2026, 12, 27, 1, 37, tzinfo=ist)),
            WINDOW)
        nst = timezone(timedelta(hours=-3, minutes=-30))
        self.assertEqual(
            derive_window_key(
                datetime(2026, 12, 26, 16, 37, tzinfo=nst)),
            WINDOW)

    def test_non_timestamp_run_id_has_no_derived_window(self):
        self.assertIsNone(window_key_from_run_id("run-1"))


class ClaimTestCase(unittest.TestCase):
    def test_first_claim_lands_and_reserves_caps(self):
        store, caps = FakeStore(), CapCounter()
        writer = RecordingWriter(store, caps)
        guard = claim(store, writer, caps)
        self.assertEqual(guard["status"], "claimed")
        self.assertEqual(guard["window_key"], WINDOW)
        key = claim_key("ingest", WINDOW,
                        "20261226T200512Z-b39a6640")
        self.assertEqual(guard["claim_key"], key)
        body = json.loads(store.objects[key])
        self.assertEqual(body["window_key"], WINDOW)
        self.assertEqual(body["workflow"], "ingest")
        self.assertFalse(body["force"])
        # Listing page + claim Put, both Class A, reserved
        # before their requests; claim is one Put.
        self.assertEqual(caps.usage()["class_a_attempts"], 2)
        self.assertEqual(caps.usage()["put_attempts"], 1)

    def test_duplicate_window_blocked_zero_puts(self):
        store, caps = FakeStore(), CapCounter()
        writer = RecordingWriter(store, caps)
        claim(store, writer, caps)
        caps2 = CapCounter()
        writer2 = RecordingWriter(store, caps2)
        with self.assertRaises(DuplicateGuardError) as ctx:
            claim(store, writer2, caps2,
                  run_id="20261226T200707Z-dbfa29ff")
        self.assertEqual(ctx.exception.reason, "duplicate_window")
        self.assertEqual(writer2.attempts, 0)
        self.assertEqual(caps2.usage()["put_attempts"], 0)

    def test_crashed_claim_without_manifest_blocked(self):
        # A claim with no manifest after it is the crashed /
        # partial first run: same fail-loud, retry only by force.
        key = claim_key("ingest", WINDOW,
                        "20261226T200512Z-b39a6640")
        store = FakeStore({key: b"{}"})
        writer = RecordingWriter(store, CapCounter())
        with self.assertRaises(DuplicateGuardError) as ctx:
            claim(store, writer, writer.caps,
                  run_id="20261226T200707Z-dbfa29ff")
        self.assertEqual(ctx.exception.reason, "duplicate_window")
        self.assertIn("force", ctx.exception.detail)
        self.assertEqual(writer.attempts, 0)

    def test_force_retry_preserves_superseded_claim(self):
        store, caps = FakeStore(), CapCounter()
        writer = RecordingWriter(store, caps)
        first = claim(store, writer, caps)
        guard = claim(store, writer, caps,
                      run_id="20261226T200707Z-dbfa29ff",
                      force=True)
        self.assertEqual(guard["status"], "forced")
        self.assertTrue(guard["force"])
        self.assertEqual(guard["superseded_claim_keys"],
                         [first["claim_key"]])
        # Superseded claim preserved under its own key, not
        # overwritten in place; new claim names it.
        self.assertIn(first["claim_key"], store.objects)
        body = json.loads(store.objects[guard["claim_key"]])
        self.assertEqual(body["superseded_claim_keys"],
                         [first["claim_key"]])
        self.assertTrue(body["force"])

    def test_force_same_run_id_still_blocked(self):
        store, caps = FakeStore(), CapCounter()
        writer = RecordingWriter(store, caps)
        claim(store, writer, caps)
        with self.assertRaises(DuplicateGuardError) as ctx:
            claim(store, writer, caps, force=True)
        self.assertEqual(ctx.exception.reason,
                         "duplicate_window_same_run_id")

    def test_workflow_namespaces_do_not_collide(self):
        store, caps = FakeStore(), CapCounter()
        writer = RecordingWriter(store, caps)
        claim(store, writer, caps)
        guard = claim(store, writer, caps, workflow="triage")
        self.assertEqual(guard["status"], "claimed")

    def test_dry_run_reports_existing_claim_and_writes_none(self):
        store, caps = FakeStore(), CapCounter()
        writer = RecordingWriter(store, caps)
        claim(store, writer, caps)
        caps2 = CapCounter()
        writer2 = RecordingWriter(store, caps2)
        guard = claim(store, writer2, caps2, dry_run=True,
                      run_id="20261226T200707Z-dbfa29ff")
        self.assertEqual(guard["status"],
                         "existing_claim_dry_run")
        self.assertEqual(writer2.attempts, 0)
        self.assertEqual(caps2.usage()["put_attempts"], 0)
        # Read-only shape (dedupe): same reporting, no writer.
        guard = check_claims_read_only(
            store, CapCounter(), workflow="ingest",
            window_key=WINDOW)
        self.assertEqual(guard["status"],
                         "existing_claim_read_only")
        self.assertEqual(len(guard["existing_claim_keys"]), 1)

    def test_incomplete_listing_fails_loud_zero_puts(self):
        class MalformedStore:
            def list_page(self, prefix, continuation_token=None):
                return {"objects": [{"key": "elsewhere/x.json"}],
                        "continuation_token": None}

        caps = CapCounter()
        writer = RecordingWriter(None, caps)
        with self.assertRaises(DuplicateGuardError) as ctx:
            claim(MalformedStore(), writer, caps)
        self.assertEqual(
            ctx.exception.reason,
            "duplicate_guard_listing_incomplete")
        self.assertEqual(writer.attempts, 0)
        self.assertEqual(caps.usage()["class_a_attempts"], 1)

    def test_repeating_token_listing_fails_loud(self):
        class LoopingStore:
            def list_page(self, prefix, continuation_token=None):
                return {"objects": [],
                        "continuation_token": "again"}

        writer = RecordingWriter(None, CapCounter())
        with self.assertRaises(DuplicateGuardError) as ctx:
            claim(LoopingStore(), writer, writer.caps)
        self.assertEqual(
            ctx.exception.reason,
            "duplicate_guard_listing_incomplete")
        self.assertEqual(writer.attempts, 0)


class FixtureTransport(Transport):
    def __init__(self):
        with open(os.path.join(FIXTURES, "google-news-basic.xml"),
                  "rb") as fh:
            self.body = fh.read()
        self.calls = []

    def get(self, url, headers, timeout):
        self.calls.append(url)
        return 200, {}, self.body


class FakeR2Transport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append({"method": method, "url": url,
                           "body": body})
        return self.responses.pop(0)

    @property
    def methods(self):
        return [c["method"] for c in self.calls]


def list_xml(keys=()):
    contents = "".join(
        "<Contents><Key>%s</Key><Size>2</Size></Contents>" % k
        for k in keys)
    return ("<ListBucketResult><IsTruncated>false</IsTruncated>"
            + contents + "</ListBucketResult>").encode()


class IngestWiringTestCase(unittest.TestCase):
    def run_write(self, r2, **overrides):
        feed = FixtureTransport()
        kwargs = dict(
            registry=google_only_registry(), transport=feed,
            now=NOW, run_id="20261226T200512Z-b39a6640",
            mode="write", writes_enabled=True,
            environ=dict(FAKE_ENV), r2_transport=r2,
            r2_clock=lambda: NOW, sleep=lambda s: None)
        kwargs.update(overrides)
        return run_ingest(**kwargs), feed

    def test_write_claim_before_fetch_manifest_carries_window(self):
        r2 = FakeR2Transport([
            (404, {}, b"<Error><Code>NoSuchKey</Code></Error>"),
            (200, {}, list_xml()),
            (200, {}, b""),
            # Prior-manifest delta read: today + yesterday
            # listings, both empty (manifest_delta.py).
            (200, {}, list_xml()), (200, {}, list_xml()),
            (200, {}, b""), (200, {}, b""), (200, {}, b""),
        ])
        report, feed = self.run_write(r2)
        self.assertEqual(report["outcome"], "success", report)
        self.assertEqual(report["window_key"], WINDOW)
        self.assertEqual(report["duplicate_guard"]["status"],
                         "claimed")
        self.assertEqual(report["manifest"]["window_key"], WINDOW)
        # Kill-switch GET, claim listing GET, claim Put,
        # prior-manifest listing GETs, then raw + normalized +
        # manifest Puts.
        self.assertEqual(r2.methods,
                         ["GET", "GET", "PUT", "GET", "GET",
                          "PUT", "PUT", "PUT"])
        self.assertEqual(
            report["manifest"]["prior_manifest"]["status"],
            "no_prior_manifest")
        self.assertIn("claims/ingest/%s/" % WINDOW,
                      r2.calls[2]["url"])
        self.assertEqual(report["writes_attempted"], 4)
        self.assertEqual(
            report["manifest"]["cap_usage"],
            report["cap_usage"])

    def test_duplicate_write_blocked_before_fetch_zero_puts(self):
        existing = claim_key("ingest", WINDOW,
                             "20261226T200512Z-b39a6640")
        r2 = FakeR2Transport([
            (404, {}, b"<Error><Code>NoSuchKey</Code></Error>"),
            (200, {}, list_xml([existing])),
        ])
        report, feed = self.run_write(
            r2, run_id="20261226T200707Z-dbfa29ff")
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"], "duplicate_window")
        self.assertEqual(feed.calls, [])
        self.assertEqual(r2.methods, ["GET", "GET"])
        self.assertEqual(report["writes_attempted"], 0)

    def test_invalid_window_key_fails_before_fetch(self):
        r2 = FakeR2Transport([])
        report, feed = self.run_write(r2, window_key="cycle-5")
        self.assertEqual(report["reason"], "invalid_window_key")
        self.assertEqual(feed.calls, [])
        self.assertEqual(r2.calls, [])


    def test_explicit_other_window_without_force_fails_prefetch(self):
        # #322 nit 1: an explicit window_key differing from
        # the now-slot is a bypass unless force_window=true
        # records it.
        r2 = FakeR2Transport([])
        report, feed = self.run_write(
            r2, window_key="20261226T1945Z")
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"],
                         "window_key_force_required")
        self.assertEqual(feed.calls, [])
        self.assertEqual(r2.calls, [])

    def test_explicit_other_window_with_force_is_recorded(self):
        r2 = FakeR2Transport([
            (404, {}, b"<Error><Code>NoSuchKey</Code></Error>"),
            (200, {}, list_xml()),
            (200, {}, b""),
            # Prior-manifest delta read: today + yesterday
            # listings, both empty (manifest_delta.py).
            (200, {}, list_xml()), (200, {}, list_xml()),
            (200, {}, b""), (200, {}, b""), (200, {}, b""),
        ])
        report, feed = self.run_write(
            r2, window_key="20261226T1945Z", force_window=True)
        self.assertEqual(report["outcome"], "success", report)
        self.assertEqual(report["window_key"], "20261226T1945Z")
        self.assertTrue(report["duplicate_guard"]["force"])
        self.assertIn("claims/ingest/20261226T1945Z/",
                      r2.calls[2]["url"])


class TriageWiringTestCase(unittest.TestCase):
    """Crashed triage claim (claim, no report): blocked, then
    force retry with the same run_id supersedes it."""

    def seed(self, root, claim_stamp="20261224T110500Z"):
        a1, a2 = "a1" * 32, "a2" * 32
        manifest = {
            "run_id": "20261224T110000Z-run1",
            "outcome": "success",
            "started_at": "2026-12-24T11:00:00Z",
            "sources": [{"source": "google-news-earnings-guidance",
                         "record_ids": [a1, a2]}],
            "objects": [{
                "key": "normalized/2026-12-24/"
                       "20261224T110000Z-run1/batch-0001.json",
                "layer": "normalized", "records": 2}],
        }
        records = [{
            "record_id": i,
            "canonical_url": "https://example.com/%s" % i,
            "title": "Headline %s" % i,
            "published_at_raw": "Thu, 24 Dec 2026 11:00:00 GMT",
            "provenance": {"outlet_name": "Example Wire"},
        } for i in (a1, a2)]
        files = {
            "manifests/20261224T110000Z-20261224T110000Z-run1.json":
                manifest,
            "normalized/2026-12-24/20261224T110000Z-run1/"
            "batch-0001.json": {"records": records},
            # Crashed first triage dispatch: claim, no report.
            "claims/triage/20261224T1100Z/"
            "20261224T110000Z-run1-%s.json" % claim_stamp:
                {"window_key": "20261224T1100Z"},
        }
        for key, payload in files.items():
            path = os.path.join(root, key)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(payload, fh)
        return a1, a2

    def dispatch(self, root, force):
        from pipeline.ingest.triage_actions import (
            LocalDirectoryStore, run_triage_dispatch)
        a1, a2 = "a1" * 32, "a2" * 32
        writer = RecordingWriter(None, CapCounter())
        return run_triage_dispatch(
            LocalDirectoryStore(root), FixtureTransport(),
            run_id="20261224T110000Z-run1",
            date_str="2026-12-24", reject_ids=[a1, a2],
            survivor_ids=[], writer=writer, dry_run=False,
            now=datetime(2026, 12, 24, 11, 10,
                         tzinfo=timezone.utc),
            force_window=force), writer

    def test_crashed_claim_blocked_then_force_supersedes(self):
        with tempfile.TemporaryDirectory() as root:
            self.seed(root)
            with self.assertRaises(DuplicateGuardError) as ctx:
                self.dispatch(root, force=False)
            self.assertEqual(ctx.exception.reason,
                             "duplicate_window")
            report, writer = self.dispatch(root, force=True)
            self.assertEqual(report["outcome"], "success")
            guard = report["duplicate_guard"]
            self.assertEqual(guard["status"], "forced")
            self.assertEqual(len(guard["superseded_claim_keys"]),
                             1)
            self.assertNotEqual(
                guard["claim_key"],
                guard["superseded_claim_keys"][0])

    def test_same_second_force_retry_claim_id_unique(self):
        # #322 nit 2: crashed claim stamped in the same
        # second as the force retry (dispatch now 11:10:00)
        # must not collide with the retry's own claim key.
        with tempfile.TemporaryDirectory() as root:
            self.seed(root, claim_stamp="20261224T111000Z")
            report, writer = self.dispatch(root, force=True)
            self.assertEqual(report["outcome"], "success")
            guard = report["duplicate_guard"]
            self.assertEqual(guard["status"], "forced")
            self.assertNotEqual(
                guard["claim_key"],
                guard["superseded_claim_keys"][0])


class SummaryAndWorkflowTestCase(unittest.TestCase):
    def test_step_summary_names_force_and_superseded(self):
        text = render_summary({
            "outcome": "success", "window_key": WINDOW,
            "duplicate_guard": {
                "status": "forced", "force": True,
                "claim_key": "claims/ingest/%s/x.json" % WINDOW,
                "superseded_claim_keys": [
                    "claims/ingest/%s/y.json" % WINDOW]},
            "writes_attempted": 4,
        }, "Pipeline ingest")
        self.assertIn(WINDOW, text)
        self.assertIn("forced", text)
        self.assertIn("superseded", text)

    def test_workflows_carry_window_and_force_inputs(self):
        root = os.path.dirname(os.path.dirname(
            os.path.dirname(os.path.abspath(__file__))))
        for name in ("pipeline-ingest.yml",
                     "pipeline-triage.yml",
                     "pipeline-dedupe.yml"):
            with open(os.path.join(
                    root, ".github", "workflows", name),
                    encoding="utf-8") as fh:
                text = fh.read()
            self.assertIn("window_key:", text, name)
            self.assertIn("force_window:", text, name)
            # Inputs via env, never shell interpolation.
            self.assertNotIn("${{ inputs.window_key }}",
                             text.split("run:")[-1], name)


if __name__ == "__main__":
    unittest.main()
