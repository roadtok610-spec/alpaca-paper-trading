"""Dedupe-into-ingest tests (option B).

QA proposal #pipeline ts 1798734561.530319, Primary accept
ts 1798736834.173989, Data's four consumption conditions
ts 1798735626.842979: pinned run_id binding fail-loud,
index generation named so a close between dedupe and
triage fails loud, enumeration_complete + gaps named with
manual pipeline-dedupe.yml recovery, workflow-defined
curation-bound tick with named fallback. Ingest success +
dedupe failure = degraded flag, no block, ingest tick not
taken down. Offline: fake read-only store, recording
writer, local triage store fixtures.
"""
import hashlib
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest.caps import CapCounter  # noqa: E402
from pipeline.ingest.decision_index import (  # noqa: E402
    build_index,
    build_run_entry,
    index_key,
    serialize_index,
)
from pipeline.ingest.dedupe_block import (  # noqa: E402
    DedupeBlockError,
    dedupe_block_key,
    is_curation_bound_tick,
    main,
    run_dedupe_into_ingest,
    skip_reason,
    validate_block,
)
from pipeline.ingest.step_summary import render_summary  # noqa: E402
from pipeline.ingest.triage_actions import (  # noqa: E402
    LocalDirectoryStore,
    TriageActionsError,
    run_triage_dispatch,
)
from pipeline.ingest.writer import StoreObjectAbsent  # noqa: E402

NOW = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
A1, A2, A3 = "a1" * 32, "a2" * 32, "a3" * 32


def rid(n):
    return "%064x" % n


def chash(n):
    return "sha256:%064x" % (1000 + n)


class FakeReadOnlyStore:
    """list_page/get_object only, R2-adapter listing shape."""

    def __init__(self, objects):
        self.objects = dict(objects)

    def list_page(self, prefix, continuation_token=None):
        keys = sorted(k for k in self.objects
                      if k.startswith(prefix))
        return {"objects": [
            {"key": k,
             "last_modified": NOW - timedelta(minutes=10)}
            for k in keys],
            "continuation_token": None}

    def get_object(self, key):
        if key not in self.objects:
            raise StoreObjectAbsent(key)
        body = self.objects[key]
        if isinstance(body, (dict, list)):
            return json.dumps(body).encode("utf-8")
        if isinstance(body, str):
            return body.encode("utf-8")
        return body


class RecordingWriter:
    is_real_r2_writer = True

    def __init__(self, caps=None, fail=False):
        self.caps = caps or CapCounter()
        self.puts = []
        self.fail = fail

    @property
    def writes_attempted(self):
        return len(self.puts)

    def put(self, key, body, content_type=None):
        if self.fail:
            raise RuntimeError("put exploded")
        self.caps.reserve(class_a=1, put=1, bytes_=len(body))
        self.puts.append((key, body))
        return {"key": key, "size": len(body)}


class Guard:
    def __init__(self, tripped=False):
        self.tripped = tripped

    def kill_switch_tripped(self):
        return self.tripped


def manifest(run_id, date, pairs, hhmm="1130"):
    return {
        "run_id": run_id,
        "outcome": "success",
        "started_at": "%sT%s:%s:00Z" % (date, hhmm[:2],
                                        hhmm[2:]),
        "sources": [{
            "source": "google-news-earnings-guidance",
            "record_ids": [p[0] for p in pairs],
            "content_hashes": [p[1] for p in pairs],
        }],
        "objects": [],
    }


def mkey(date, run_id, hhmm="1130"):
    return "manifests/%sT%s00Z-%s.json" % (
        date.replace("-", ""), hhmm, run_id)


def seed_objects():
    index_body = serialize_index(build_index(
        date_str="2026-12-24",
        generated_at="2026-12-24T12:00:00Z",
        runs=[build_run_entry(
            run_id="run-prior",
            manifest_key=mkey("2026-12-24", "run-prior"),
            entries=[[rid(1), chash(1), "headline_reject"],
                     [rid(2), chash(2), "brief"],
                     [rid(3), chash(3), "body_reject"]],
            already_curated_count=0,
            date_str="2026-12-24")]))
    return {
        mkey("2026-12-25", "run-now"): manifest(
            "run-now", "2026-12-25",
            [(rid(1), chash(1)), (rid(2), chash(2)),
             (rid(3), chash(103)), (rid(4), chash(4))]),
        mkey("2026-12-24", "run-prior"): manifest(
            "run-prior", "2026-12-24",
            [(rid(1), chash(1)), (rid(2), chash(2)),
             (rid(3), chash(3))]),
        "curated/2026-12-24/run-prior/rejects-headline.txt":
            "%s | Headline A | Example Wire | "
            "Thu, 24 Dec 2026 11:00:00 GMT | REJECT-HEADLINE\n"
            % rid(1),
        "curated/2026-12-24/run-prior/%s.txt" % rid(2): "brief",
        "curated/2026-12-24/run-prior/%s.reject.txt" % rid(3):
            "reject",
        index_key("2026-12-24"): index_body,
    }, index_body


def ingest_report(**overrides):
    report = {
        "outcome": "success",
        "mode": "write",
        "writes_enabled": True,
        "run_id": "run-now",
        "started_at": "2026-12-25T11:31:02Z",
        "window_key": "20261225T1130Z",
        "manifest_key": mkey("2026-12-25", "run-now"),
        "cap_usage": {"class_a_attempts": 10,
                      "put_attempts": 5,
                      "class_b_attempts": 20,
                      "bytes_written": 1234},
    }
    report.update(overrides)
    return report


class BoundTickTests(unittest.TestCase):
    def test_bound_tick_is_configured_slot_minute(self):
        self.assertTrue(is_curation_bound_tick(
            "20261231T1630Z", 30))
        for window in ("20261231T1600Z", "20261231T1615Z",
                       "20261231T1645Z"):
            self.assertFalse(is_curation_bound_tick(window, 30))
        self.assertFalse(is_curation_bound_tick("junk", 30))
        self.assertFalse(is_curation_bound_tick(None, 30))

    def test_invalid_bound_minute_refused(self):
        with self.assertRaises(DedupeBlockError):
            skip_reason(ingest_report(), 31)

    def test_skip_reasons_named(self):
        self.assertIsNone(skip_reason(ingest_report(), 30))
        self.assertEqual(
            skip_reason(ingest_report(
                window_key="20261225T1115Z"), 30),
            "not_curation_bound_tick")
        self.assertEqual(
            skip_reason(ingest_report(mode="dry-run"), 30),
            "ingest_not_write_mode")
        self.assertEqual(
            skip_reason(ingest_report(
                writes_enabled=False), 30),
            "ingest_not_write_mode")
        self.assertEqual(
            skip_reason(ingest_report(outcome="failed"), 30),
            "ingest_not_successful")
        self.assertEqual(skip_reason(None, 30),
                         "ingest_report_unavailable")

    def test_skipped_tick_touches_no_store(self):
        report = run_dedupe_into_ingest(
            ingest_report(window_key="20261225T1115Z"))
        self.assertEqual(report["outcome"], "skipped")
        self.assertEqual(report["reason"],
                         "not_curation_bound_tick")
        self.assertEqual(report["writes_attempted"], 0)
        self.assertIn("pipeline-dedupe.yml",
                      report["curation_bound"]["named_fallback"])


class IngestTailTests(unittest.TestCase):
    def run_tail(self, objects=None, writer=None, guard=None,
                 report=None):
        if objects is None:
            objects, _index = seed_objects()
        caps = CapCounter()
        writer = writer or RecordingWriter(caps=caps)
        return run_dedupe_into_ingest(
            report or ingest_report(),
            read_store=FakeReadOnlyStore(objects),
            writer=writer,
            kill_switch_guard=guard or Guard(),
            dispatch_id="test-dispatch", now=NOW, caps=caps), writer

    def test_bound_tick_lands_pinned_block(self):
        objects, index_body = seed_objects()
        report, writer = self.run_tail(objects)
        self.assertEqual(report["outcome"], "success")
        self.assertTrue(report["curation_bound_tick"])
        self.assertEqual(report["dedupe_block_key"],
                         "dedupe-blocks/2026-12-25/run-now.json")
        self.assertEqual(report["writes_attempted"], 1)
        self.assertEqual(len(writer.puts), 1)
        key, body = writer.puts[0]
        self.assertEqual(key, report["dedupe_block_key"])
        block = json.loads(body)
        self.assertEqual(block["schema"], "dedupe-block/v1")
        self.assertEqual(block["run_id"], "run-now")
        self.assertEqual(block["manifest_key"],
                         mkey("2026-12-25", "run-now"))
        self.assertEqual(block["window_key"], "20261225T1130Z")
        self.assertTrue(block["enumeration_complete"])
        self.assertEqual(block["already_curated_ids"],
                         [rid(1), rid(2)])
        self.assertEqual(block["new_ids"], [rid(3), rid(4)])
        self.assertEqual(block["resurfaced_ids"], [rid(3)])
        self.assertEqual(block["already_curated_by_kind"], {
            "headline_reject": 1, "brief": 1, "body_reject": 0, "stale_drop": 0, "failure_decided": 0})
        generation = {e["date"]: e
                      for e in block["index_generation"]}
        self.assertEqual(sorted(generation), [
            "2026-12-22", "2026-12-23", "2026-12-24",
            "2026-12-25"])
        prior = generation["2026-12-24"]
        self.assertTrue(prior["index_present"])
        self.assertEqual(prior["generated_at"],
                         "2026-12-24T12:00:00Z")
        self.assertEqual(prior["run_count"], 1)
        self.assertEqual(
            prior["index_sha256"],
            hashlib.sha256(index_body).hexdigest())
        empty = generation["2026-12-25"]
        self.assertFalse(empty["index_present"])
        self.assertEqual(empty["run_count"], 0)
        self.assertIn("no_curated_folders", empty["basis"])
        # Combined caps ledger: seeded from the ingest
        # report, seed/tail/combined named apart (Data
        # BLOCK on PR #411).
        seed = {"class_a_attempts": 10, "put_attempts": 5,
                "class_b_attempts": 20, "bytes_written": 1234}
        self.assertEqual(block["cap_usage_ingest_seed"], seed)
        self.assertEqual(report["cap_usage_ingest_seed"], seed)
        for field, value in seed.items():
            self.assertEqual(
                block["cap_usage_combined"][field],
                value + block["cap_usage_dedupe_tail"][field])
            self.assertEqual(
                report["cap_usage_combined"][field],
                value + report["cap_usage_dedupe_tail"][field])
        # Report combined includes the block Put itself.
        self.assertEqual(
            report["cap_usage_dedupe_tail"]["put_attempts"], 1)
        self.assertEqual(report["cap_usage"],
                         report["cap_usage_combined"])

    def test_dedupe_failure_degraded_no_block(self):
        report, writer = self.run_tail(objects={})
        self.assertEqual(report["outcome"], "degraded")
        self.assertTrue(report["degraded"])
        self.assertEqual(report["reason"], "manifest_not_found")
        self.assertEqual(writer.puts, [])
        self.assertIn("pipeline-dedupe.yml", report["recovery"])

    def test_block_put_failure_degraded(self):
        writer = RecordingWriter(fail=True)
        report, _writer = self.run_tail(writer=writer)
        self.assertEqual(report["outcome"], "degraded")
        self.assertEqual(writer.puts, [])

    def test_kill_switch_refuses_block_put(self):
        report, writer = self.run_tail(guard=Guard(tripped=True))
        self.assertEqual(report["outcome"], "degraded")
        self.assertEqual(report["reason"], "kill_switch_tripped")
        self.assertEqual(writer.puts, [])

    def test_near_cap_ingest_tail_degrades_no_block(self):
        # Ingest already at the Put cap: the block Put
        # would breach combined <=80, so the tail degrades
        # by name, lands no block, ingest stands.
        report, writer = self.run_tail(report=ingest_report(
            cap_usage={"class_a_attempts": 80,
                       "put_attempts": 80,
                       "class_b_attempts": 20,
                       "bytes_written": 1234}))
        self.assertEqual(report["outcome"], "degraded")
        self.assertEqual(report["reason"],
                         "combined_caps_exceeded")
        self.assertEqual(writer.puts, [])
        self.assertEqual(
            report["cap_usage_combined"]["put_attempts"], 80)
        self.assertEqual(
            report["cap_usage_dedupe_tail"]["put_attempts"], 0)
        self.assertEqual(
            report["cap_usage_ingest_seed"]["put_attempts"], 80)

    def test_missing_ingest_cap_usage_degrades_unseeded(self):
        report, writer = self.run_tail(
            report=ingest_report(cap_usage=None))
        self.assertEqual(report["outcome"], "degraded")
        self.assertEqual(report["reason"],
                         "ingest_cap_usage_unavailable")
        self.assertEqual(writer.puts, [])

    def test_cli_skip_and_missing_credentials_exit_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            ingest_path = os.path.join(tmp, "ingest.json")
            report_path = os.path.join(tmp, "dedupe.json")
            with open(ingest_path, "w", encoding="utf-8") as fh:
                json.dump(ingest_report(mode="dry-run"), fh)
            self.assertEqual(main([
                "--ingest-report", ingest_path,
                "--report", report_path]), 0)
            with open(report_path, encoding="utf-8") as fh:
                self.assertEqual(json.load(fh)["outcome"],
                                 "skipped")
            with open(ingest_path, "w", encoding="utf-8") as fh:
                json.dump(ingest_report(), fh)
            with mock.patch.dict(os.environ, {}, clear=True):
                self.assertEqual(main([
                    "--ingest-report", ingest_path,
                    "--report", report_path]), 0)
            with open(report_path, encoding="utf-8") as fh:
                report = json.load(fh)
            self.assertEqual(report["outcome"], "degraded")
            self.assertEqual(report["reason"],
                             "read_surface_unavailable")


def triage_block(**overrides):
    index_body = b'{"standing": "index"}'
    block = {
        "schema": "dedupe-block/v1",
        "run_id": "run-1",
        "date": "2026-12-24",
        "window_key": "20261224T1100Z",
        "manifest_key":
            "manifests/20261224T110000Z-run-1.json",
        "enumeration_complete": True,
        "index_gaps": [],
        "index_gap_count": 0,
        "degraded_zero_filtration": False,
        "items_seen": 3,
        "new_ids": [A1, A2],
        "already_curated_ids": [A3],
        "resurfaced_ids": [],
        "already_curated_by_kind": {
            "headline_reject": 1, "brief": 0, "body_reject": 0},
        "lookback_dates": ["2026-12-21", "2026-12-22",
                           "2026-12-23", "2026-12-24"],
        "index_generation": [
            {"date": "2026-12-21", "index_present": False,
             "generated_at": None, "run_count": 0,
             "index_sha256": None,
             "basis": "no_curated_folders_listed_no_index_read"},
            {"date": "2026-12-22", "index_present": False,
             "generated_at": None, "run_count": 0,
             "index_sha256": None,
             "basis": "no_curated_folders_listed_no_index_read"},
            {"date": "2026-12-23", "index_present": True,
             "generated_at": "2026-12-23T12:00:00Z",
             "run_count": 2,
             "index_sha256":
                 hashlib.sha256(index_body).hexdigest(),
             "basis": "index_read"},
            {"date": "2026-12-24", "index_present": False,
             "generated_at": None, "run_count": 0,
             "index_sha256": None,
             "basis": "no_curated_folders_listed_no_index_read"},
        ],
    }
    block.update(overrides)
    return block, index_body


class FakeTransport:
    def __init__(self):
        self.calls = []

    def get(self, url, headers, timeout):
        self.calls.append(url)
        if url.endswith("/robots.txt"):
            return 404, {}, b""
        body = ("<html><body><article>" + "<p>" + "word " * 80
                + "</p></article></body></html>")
        return 200, {"Content-Type": "text/html"}, \
            body.encode("utf-8")


class TriageConsumptionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.transport = FakeTransport()

    def seed(self, block=None, index_body=None):
        files = {
            "manifests/20261224T110000Z-run-1.json": {
                "run_id": "run-1", "outcome": "success",
                "started_at": "2026-12-24T11:00:00Z",
                "sources": [{
                    "source": "google-news-earnings-guidance",
                    "record_ids": [A1, A2, A3]}],
                "objects": [{
                    "key": "normalized/2026-12-24/run-1/"
                           "batch-0001.json",
                    "layer": "normalized", "records": 3}],
            },
            "normalized/2026-12-24/run-1/batch-0001.json": {
                "records": [
                    {"record_id": i,
                     "canonical_url":
                         "https://example.com/%s" % i,
                     "title": "Headline %s" % i,
                     "published_at_raw":
                         "Thu, 24 Dec 2026 11:00:00 GMT",
                     "provenance": {
                         "outlet_name": "Example Wire"}}
                    for i in (A1, A2, A3)]},
        }
        if block is not None:
            files[dedupe_block_key("2026-12-24", "run-1")] = block
        if index_body is not None:
            files[index_key("2026-12-23")] = index_body
        for key, payload in files.items():
            path = os.path.join(self.tmp.name, key)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            mode = "wb" if isinstance(payload, bytes) else "w"
            with open(path, mode) as fh:
                if isinstance(payload, bytes):
                    fh.write(payload)
                else:
                    json.dump(payload, fh)
        return LocalDirectoryStore(self.tmp.name)

    def dispatch(self, store, **overrides):
        kwargs = dict(
            run_id="run-1", date_str="2026-12-24",
            reject_ids=[A1], ranked_pool_ids=[A2],
            rank_tie_break="headline_merit_only",
            use_dedupe_block=True,
            now=datetime(2026, 12, 24, 12, 0,
                         tzinfo=timezone.utc))
        kwargs.update(overrides)
        return run_triage_dispatch(store, self.transport,
                                   **kwargs)

    def test_block_bucket_consumed_and_named(self):
        block, index_body = triage_block()
        report = self.dispatch(self.seed(block, index_body))
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(report["dedupe_source"], "dedupe_block")
        self.assertEqual(report["already_curated_ids"], [A3])
        self.assertEqual(
            report["completeness"]["already_curated"], 1)
        self.assertEqual(report["dedupe_block"]["key"],
                         "dedupe-blocks/2026-12-24/run-1.json")
        self.assertTrue(
            report["dedupe_block"]["enumeration_complete"])

    def test_missing_block_fails_loud_with_recovery(self):
        with self.assertRaises(TriageActionsError) as ctx:
            self.dispatch(self.seed())
        self.assertEqual(ctx.exception.reason,
                         "dedupe_block_missing")
        self.assertIn("pipeline-dedupe.yml",
                      ctx.exception.detail)
        self.assertEqual(self.transport.calls, [])

    def test_run_mismatch_fails_loud(self):
        block, index_body = triage_block(run_id="run-other")
        with self.assertRaises(TriageActionsError) as ctx:
            self.dispatch(self.seed(block, index_body))
        self.assertEqual(ctx.exception.reason,
                         "dedupe_block_run_mismatch")

    def test_enumeration_incomplete_fails_loud(self):
        block, index_body = triage_block(
            enumeration_complete=False,
            index_gaps=[{"date": "2026-12-24",
                         "run_id": None,
                         "reason": "store_listing_malformed",
                         "detail": "x"}],
            index_gap_count=1)
        with self.assertRaises(TriageActionsError) as ctx:
            self.dispatch(self.seed(block, index_body))
        self.assertEqual(ctx.exception.reason,
                         "dedupe_enumeration_incomplete")

    def test_close_between_dedupe_and_triage_fails_loud(self):
        block, _index_body = triage_block()
        changed = b'{"standing": "index", "close": "landed"}'
        with self.assertRaises(TriageActionsError) as ctx:
            self.dispatch(self.seed(block, changed))
        self.assertEqual(ctx.exception.reason,
                         "dedupe_index_generation_changed")
        self.assertIn("2026-12-23", ctx.exception.detail)

    def test_footing_mismatch_fails_loud(self):
        block, index_body = triage_block(new_ids=[A1])
        with self.assertRaises(TriageActionsError) as ctx:
            self.dispatch(self.seed(block, index_body))
        self.assertEqual(ctx.exception.reason,
                         "dedupe_block_footing_mismatch")

    def test_truncated_index_generation_fails_loud(self):
        # Omitting a lookback date must not skip that
        # date's close-check silently (Data BLOCK #411).
        block, index_body = triage_block()
        block["index_generation"] = \
            block["index_generation"][:3]
        with self.assertRaises(TriageActionsError) as ctx:
            self.dispatch(self.seed(block, index_body))
        self.assertEqual(ctx.exception.reason,
                         "dedupe_block_malformed")
        self.assertIn("2026-12-24", ctx.exception.detail)

    def test_both_sources_refused(self):
        block, index_body = triage_block()
        with self.assertRaises(TriageActionsError) as ctx:
            self.dispatch(self.seed(block, index_body),
                          already_curated_ids=[A3])
        self.assertEqual(ctx.exception.reason,
                         "ambiguous_dedupe_source")


class ValidateAndSummaryTests(unittest.TestCase):
    def test_validate_block_reasons(self):
        block, _index = triage_block()
        validated = validate_block(
            json.dumps(block), run_id="run-1",
            date_str="2026-12-24",
            manifest_key=block["manifest_key"],
            window_key=block["window_key"])
        self.assertEqual(validated["run_id"], "run-1")
        with self.assertRaises(DedupeBlockError) as ctx:
            validate_block(
                block, run_id="run-2", date_str="2026-12-24",
                manifest_key=block["manifest_key"],
                window_key=block["window_key"])
        self.assertEqual(ctx.exception.reason,
                         "dedupe_block_run_mismatch")
        with self.assertRaises(DedupeBlockError) as ctx:
            validate_block(
                b"not json", run_id="run-1",
                date_str="2026-12-24",
                manifest_key=block["manifest_key"],
                window_key=block["window_key"])
        self.assertEqual(ctx.exception.reason,
                         "dedupe_block_malformed")

    def test_step_summary_renders_counts_not_ids(self):
        text = render_summary({
            "outcome": "success", "run_id": "run-now",
            "curation_bound_tick": True,
            "enumeration_complete": True,
            "dedupe_block_key":
                "dedupe-blocks/2026-12-25/run-now.json",
            "items_seen": 4, "new": 2, "already_curated": 2,
            "resurfaced": 1,
            "already_curated_ids": [rid(1), rid(2)],
            "decision_index": {"index_gap_count": 0,
                               "index_gaps": []},
        }, "Pipeline dedupe")
        self.assertIn("enumeration_complete: true", text)
        self.assertIn("already_curated: 2", text)
        self.assertIn("dedupe-blocks/2026-12-25/run-now.json",
                      text)
        self.assertNotIn(rid(1), text)


if __name__ == "__main__":
    unittest.main()
