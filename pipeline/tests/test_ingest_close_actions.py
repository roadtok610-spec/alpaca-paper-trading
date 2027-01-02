"""Offline fixture tests for decision-index slice 2b (close).

Primary slicing ruling #pipeline ts 1798214721.744649: 2b is the
explicit Data-dispatched close (run_id + date) -- exact-cover
verification incl. the already_curated bucket (count only, never
re-indexed), absent-log zero rule, first-close/absent-index rule,
idempotent single-Put index update, own CapCounter, per-date
concurrency group in the workflow. Dormant: the Put rides the
existing CURATION_WRITES_ENABLED gate exactly like triage; dry-run
holds no credentials and writes nothing.
"""
import json
import os
import re
import unittest
from datetime import datetime, timedelta, timezone

from pipeline.ingest.caps import CapCounter
from pipeline.ingest.close_actions import (
    CloseActionsError,
    run_close_dispatch,
)
from pipeline.ingest.decision_index import (
    build_index,
    build_scrape_results,
    build_triage_report,
    index_key,
    parse_index,
    scrape_results_key,
    serialize_index,
    serialize_scrape_results,
    serialize_triage_report,
    triage_report_key,
)
from pipeline.ingest.writer import NullWriter, StoreObjectAbsent

DATE = "2026-12-25"
NOW = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
RUN = "20261225T114500Z-6bbb35e3"
OTHER = "20261225T113000Z-aaaa1111"
MANIFEST_KEY = "manifests/20261225T114500Z-%s.json" % RUN
REPO_ROOT = os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))))


def rid(n):
    return "%064x" % n


def chash(n):
    return "sha256:%064x" % (1000 + n)


class FakeStore:
    """list_page/get_object over a dict, R2-adapter listing shape."""

    def __init__(self, objects, ages=None):
        self.objects = dict(objects)
        self.ages = ages or {}

    def list_page(self, prefix, continuation_token=None):
        keys = sorted(k for k in self.objects
                      if k.startswith(prefix))
        return {"objects": [
            {"key": k, "size": len(self.objects[k]),
             "last_modified": self.ages.get(
                 k, NOW - timedelta(minutes=10))}
            for k in keys],
            "continuation_token": None}

    def get_object(self, key):
        if key not in self.objects:
            raise StoreObjectAbsent(key)
        return self.objects[key]


class FakeRealWriter:
    is_real_r2_writer = True

    def __init__(self):
        self.caps = CapCounter()
        self.puts = []
        self.writes_attempted = 0

    def put(self, key, body, content_type=None):
        self.caps.reserve(class_a=1, put=1, bytes_=len(body))
        self.writes_attempted += 1
        self.puts.append((key, body))
        return {"key": key, "size": len(body)}


def scrape_results_object(pool_ids, *, version=0,
                          report_key=None):
    """Persisted scrape-results for a seeded v4 report."""
    return serialize_scrape_results(build_scrape_results(
        run_id=RUN, date_str=DATE, manifest_key=MANIFEST_KEY,
        partition_version=version,
        triage_report_key=report_key or triage_report_key(
            DATE, RUN),
        scrape={"target_scraped": 12,
                "stop_reason": "pool_exhausted",
                "results": [{
                    "article_id": article_id,
                    "rank": rank, "tranche": 1,
                    "status": "scraped", "reason": None,
                    "outlet": "Outlet",
                    "final_url": "https://example.com/a",
                    "key": "bodies/%s/%s.txt"
                    % (DATE, article_id),
                    "size": 100,
                    "fetched_at": "2026-12-25T11:00:00Z",
                    "extractor": "test",
                    "extracted_chars": 500,
                } for rank, article_id in enumerate(
                    pool_ids, start=1)]}))


def seed(*, reject_ids=(1, 2), survivor_ids=(3, 4),
         already_ids=(5, 6), brief_ids=(3,), body_ids=(4,),
         log_ids=(1, 2), report=True, manifest=True,
         other_age_minutes=None, index=None):
    objects = {}
    if manifest:
        objects[MANIFEST_KEY] = json.dumps({
            "run_id": RUN, "outcome": "success",
            "started_at": "2026-12-25T11:45:00Z",
            "sources": [{
                "source": "google-news-earnings-guidance",
                "record_ids": [rid(i) for i in range(1, 7)],
                "content_hashes": [chash(i) for i in range(1, 7)],
            }],
        }).encode()
    if report:
        objects[triage_report_key(DATE, RUN)] = \
            serialize_triage_report(build_triage_report(
                run_id=RUN, date_str=DATE,
                manifest_key=MANIFEST_KEY,
                reject_ids=[rid(i) for i in reject_ids],
                survivor_ids=[rid(i) for i in survivor_ids],
                already_curated_ids=[rid(i) for i in already_ids]))
        objects[scrape_results_key(DATE, RUN)] = \
            scrape_results_object(
                [rid(i) for i in survivor_ids])
    folder = "curated/%s/%s" % (DATE, RUN)
    if log_ids is not None:
        objects[folder + "/rejected/rejects-headline.txt"] = (
            "".join("%s | Headline %d | Outlet | "
                    "2026-12-25T11:00:00Z | REJECT-HEADLINE\n"
                    % (rid(i), i) for i in log_ids)).encode()
    for i in brief_ids:
        objects["%s/accepted/%s.txt" % (folder, rid(i))] = b"brief"
    for i in body_ids:
        objects["%s/rejected/%s.reject.txt" % (folder, rid(i))] = \
            b"reject"
    ages = {}
    if other_age_minutes is not None:
        key = "curated/%s/%s/rejected/rejects-headline.txt" % (
            DATE, OTHER)
        objects[key] = b""
        ages[key] = NOW - timedelta(minutes=other_age_minutes)
    if index is not None:
        objects[index_key(DATE)] = serialize_index(index)
    return FakeStore(objects, ages)


def close(store, writer=None, dry_run=True):
    return run_close_dispatch(
        store, writer=writer or NullWriter(), run_id=RUN,
        date_str=DATE, dry_run=dry_run, now=NOW)


class CloseDispatchTestCase(unittest.TestCase):
    def test_first_close_creates_index_dry_run(self):
        report = close(seed())
        self.assertEqual(report["outcome"], "created")
        self.assertEqual(report["writes_attempted"], 0)
        self.assertEqual(report["counts"], {
            "headline_reject": 2, "brief": 1, "body_reject": 1, "stale_drop": 0, "failure_decided": 0})
        self.assertEqual(report["already_curated_count"], 2)
        self.assertEqual(report["entries"], 4)
        self.assertEqual(report["runs_in_index"], 1)
        self.assertEqual(
            [o["key"] for o in report["would_be_objects"]],
            [index_key(DATE)])
        # Own ledger: curated listing + triage-report listing
        # (standing-version selection) + 1 Put attempt Class A;
        # report + scrape-results + manifest + log +
        # index-attempt Class B.
        self.assertEqual(report["cap_usage"]["class_a_attempts"], 3)
        self.assertEqual(report["cap_usage"]["put_attempts"], 1)
        self.assertEqual(report["cap_usage"]["class_b_attempts"], 5)

    def test_write_mode_single_put_round_trips(self):
        writer = FakeRealWriter()
        report = close(seed(), writer=writer, dry_run=False)
        self.assertEqual(report["writes_attempted"], 1)
        self.assertEqual(len(writer.puts), 1)
        key, body = writer.puts[0]
        self.assertEqual(key, index_key(DATE))
        parsed = parse_index(body, expected_date=DATE)
        self.assertEqual([r["run_id"] for r in parsed["runs"]],
                         [RUN])
        entries = parsed["runs"][0]["entries"]
        self.assertEqual(
            {(e[0], e[2]) for e in entries},
            {(rid(1), "headline_reject"),
             (rid(2), "headline_reject"),
             (rid(3), "brief"), (rid(4), "body_reject")})
        # already_curated never re-indexed under the closing run.
        self.assertNotIn(rid(5), {e[0] for e in entries})

    def test_reclose_identical_is_noop_no_put(self):
        writer = FakeRealWriter()
        first = close(seed(), writer=writer, dry_run=False)
        self.assertEqual(first["outcome"], "created")
        store = seed(index=parse_index(writer.puts[0][1]))
        writer2 = FakeRealWriter()
        report = close(store, writer=writer2, dry_run=False)
        self.assertEqual(report["outcome"], "idempotent_noop")
        self.assertEqual(report["writes_attempted"], 0)
        self.assertEqual(writer2.puts, [])

    def test_append_to_existing_index(self):
        from pipeline.ingest.decision_index import build_closed_run
        other_run = build_closed_run(
            run_id=OTHER,
            manifest_key="manifests/20261225T113000Z-%s.json" % OTHER,
            manifest_records=[(rid(9), chash(9))],
            headline_reject_ids=[rid(9)], brief_ids=[],
            body_reject_ids=[], already_curated_ids=[],
            date_str=DATE)
        index = build_index(date_str=DATE, generated_at=NOW,
                            runs=[other_run])
        report = close(seed(index=index, other_age_minutes=30))
        self.assertEqual(report["outcome"], "appended")
        self.assertEqual(report["runs_in_index"], 2)

    def test_absent_log_zero_rejects_ok(self):
        report = close(seed(reject_ids=(), log_ids=None,
                            survivor_ids=(3, 4),
                            already_ids=(1, 2, 5, 6)))
        self.assertEqual(report["counts"]["headline_reject"], 0)
        # No log read spent (report + scrape-results +
        # manifest + index attempt).
        self.assertEqual(report["cap_usage"]["class_b_attempts"], 4)

    def test_absent_log_with_rejects_fails_loud(self):
        with self.assertRaises(CloseActionsError) as ctx:
            close(seed(log_ids=None))
        self.assertEqual(ctx.exception.reason, "missing_reject_log")

    def test_log_disagreeing_with_report_fails_loud(self):
        with self.assertRaises(CloseActionsError) as ctx:
            close(seed(log_ids=(1,)))
        self.assertEqual(ctx.exception.reason,
                         "decision_index_disagreement")

    def test_missing_triage_report_fails_loud(self):
        with self.assertRaises(CloseActionsError) as ctx:
            close(seed(report=False))
        self.assertEqual(ctx.exception.reason,
                         "triage_report_missing")

    def test_undecided_pool_member_is_pool_undecided(self):
        # Maximize-passes close amendment: an undecided pool
        # member (unscraped remainder / scrape failure) no
        # longer breaks the cover -- it is counted
        # pool_undecided, never indexed, and resurfaces.
        report = close(seed(body_ids=()))
        self.assertEqual(report["pool_undecided_count"], 1)
        self.assertEqual(report["entries"], 3)

    def test_first_close_old_other_folder_is_counted_gap(self):
        # Ben Dec 30, 2026 tolerant dedupe: close must not die
        # on a missing index either -- it creates the index
        # for this run and names the older folder as a loud,
        # counted gap (never a silent shrink: dedupe gaps
        # that folder until backfill re-derives the date).
        report = close(seed(other_age_minutes=180))
        self.assertEqual(report["outcome"], "created")
        self.assertEqual(report["pending_other_runs"], [OTHER])
        gap = report["index_gap"]
        self.assertEqual(gap["reason"],
                         "decision_index_missing")
        self.assertEqual(gap["run_ids"], [OTHER])

    def test_malformed_existing_index_is_counted_gap(self):
        store = seed()
        store.objects[index_key(DATE)] = b"not json"
        report = close(store)
        self.assertEqual(report["outcome"], "created")
        self.assertEqual(report["runs_in_index"], 1)
        gap = report["index_gap"]
        self.assertEqual(gap["reason"],
                         "decision_index_corrupt")
        self.assertIn("not readable JSON", gap["detail"])

    def test_first_close_ok_with_young_pending_other(self):
        report = close(seed(other_age_minutes=30))
        self.assertEqual(report["outcome"], "created")
        self.assertEqual(report["pending_other_runs"], [OTHER])

    def test_missing_run_folder_fails_loud(self):
        store = seed(brief_ids=(), body_ids=(), log_ids=None)
        with self.assertRaises(CloseActionsError) as ctx:
            close(store)
        self.assertEqual(ctx.exception.reason, "run_folder_missing")

    def test_dry_run_with_real_writer_refused(self):
        with self.assertRaises(Exception):
            close(seed(), writer=FakeRealWriter(), dry_run=True)

    def test_write_without_real_writer_refused(self):
        with self.assertRaises(Exception):
            close(seed(), writer=NullWriter(), dry_run=False)


class CloseWorkflowDormancyTestCase(unittest.TestCase):
    def read(self):
        path = os.path.join(REPO_ROOT, ".github", "workflows",
                            "pipeline-close.yml")
        with open(path, encoding="utf-8") as fh:
            return fh.read()

    def test_dispatch_only_per_date_concurrency(self):
        text = self.read()
        self.assertIn("workflow_dispatch:", text)
        for line in text.splitlines():
            self.assertIsNone(
                re.match(r"\s*(schedule|push)\s*:", line),
                "trigger found: %r" % line)
        # Closes serialize per date (design section 3 hygiene;
        # detection via dedupe cross-check is the guarantee).
        self.assertIn("group: pipeline-close-${{ inputs.date }}",
                      text)
        self.assertIn('default: "dry-run"', text)
        self.assertNotIn("vars.PIPELINE_WRITES_ENABLED", text)
        secret_lines = [line for line in text.splitlines()
                        if "secrets." in line]
        self.assertEqual(len(secret_lines), 3)
        for line in secret_lines:
            self.assertIn("inputs.mode == 'write'", line)
            self.assertIn("vars.CURATION_WRITES_ENABLED", line)
        run_block = text.split("run: |", 1)[1]
        self.assertNotIn("${{ inputs.", run_block)


if __name__ == "__main__":
    unittest.main()
