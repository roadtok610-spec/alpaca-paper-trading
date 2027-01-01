"""Move-since-publication input persistence tests.

Primary ruling #pipeline ts 1798761986.024289 (Dec 31, 2026):
option (a) -- Data-supplied labelled price at decision time, no
new market-data dependency. Data conditions ts 1798760751.662529:
persist price + source + as-of timestamp + publication
timestamp, labelled outside research; missing recorded missing,
no imputation, no later backfill. QA addition
ts 1798761368.500889: persist the computed move beside its two
input timestamps so the second-check is arithmetic on stored
inputs, not a re-fetch.

Placement: decision time is body stage, after the pre-scrape
triage report is persisted, so inputs ride the close dispatch
and persist as their own object
(move-since-publication/v1). Absent input = not_submitted, no
behaviour change; a standing object with different bytes fails
loud (no overwrite, no backfill). Offline only.
"""
import json
import unittest
from datetime import datetime, timedelta, timezone

from pipeline.ingest.close_actions import (
    CloseActionsError,
    run_close_dispatch,
)
from pipeline.ingest.decision_index import (
    MOVE_INPUTS_SCHEMA,
    DecisionIndexError,
    build_move_inputs,
    build_triage_report,
    index_key,
    move_inputs_key,
    parse_index,
    parse_move_inputs,
    build_scrape_results,
    scrape_results_key,
    serialize_move_inputs,
    serialize_scrape_results,
    serialize_triage_report,
    triage_report_key,
)
from pipeline.ingest.caps import CapCounter
from pipeline.ingest.writer import NullWriter, StoreObjectAbsent

DATE = "2026-12-25"
NOW = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
RUN = "20261225T114500Z-6bbb35e3"
MANIFEST_KEY = "manifests/20261225T114500Z-%s.json" % RUN
POOL = ["%064x" % 3, "%064x" % 4]


def rid(n):
    return "%064x" % n


def recorded(record_id=3, **over):
    entry = {
        "record_id": rid(record_id),
        "ticker": "ACME",
        "status": "recorded",
        "publication_timestamp": "2026-12-25T11:00:00Z",
        "reference_price": 100.0,
        "reference_price_as_of": "2026-12-25T11:00:00Z",
        "decision_price": 105.0,
        "decision_price_as_of": "2026-12-25T11:50:00Z",
        "price_source": "outside research quote page",
    }
    entry.update(over)
    return entry


def missing(record_id=4, **over):
    entry = {
        "record_id": rid(record_id),
        "ticker": "BETA",
        "status": "missing",
        "publication_timestamp": "2026-12-25T11:05:00Z",
        "missing_reason": "no reliable price found",
    }
    entry.update(over)
    return entry


def build(entries, pool=POOL):
    return build_move_inputs(
        run_id=RUN, date_str=DATE, manifest_key=MANIFEST_KEY,
        triage_report_key=triage_report_key(DATE, RUN),
        ranked_pool_ids=pool, entries=entries)


class MoveInputsCoreTestCase(unittest.TestCase):
    def test_recorded_and_missing_round_trip(self):
        obj = build([missing(), recorded()])  # input order free
        self.assertEqual(obj["schema"], MOVE_INPUTS_SCHEMA)
        self.assertEqual(obj["counts"], {
            "entries": 2, "recorded": 1, "missing": 1})
        # Pool rank order persisted, computed move beside its
        # two input timestamps, labelled outside research.
        first, second = obj["entries"]
        self.assertEqual(first["record_id"], rid(3))
        self.assertEqual(first["pool_rank"], 1)
        self.assertEqual(first["computed_move_pct"], 5.0)
        self.assertEqual(first["source_label"],
                         "outside_research")
        self.assertEqual(first["reference_price_as_of"],
                         "2026-12-25T11:00:00Z")
        self.assertEqual(first["decision_price_as_of"],
                         "2026-12-25T11:50:00Z")
        self.assertEqual(second["status"], "missing")
        self.assertIsNone(second["computed_move_pct"])
        self.assertIsNone(second["decision_price"])
        parsed = parse_move_inputs(serialize_move_inputs(obj))
        self.assertEqual(parsed, obj)

    def test_move_arithmetic_is_code_derived_not_supplied(self):
        with self.assertRaises(DecisionIndexError):
            build([recorded(computed_move_pct=99.0)])
        obj = build([recorded(reference_price=33.33,
                              decision_price=33.0)])
        self.assertEqual(obj["entries"][0]["computed_move_pct"],
                         round((33.0 - 33.33) / 33.33 * 100, 4))
        # A stored object whose move does not foot is corrupt.
        stored = json.loads(serialize_move_inputs(obj))
        stored["entries"][0]["computed_move_pct"] = 1.0
        with self.assertRaises(DecisionIndexError):
            parse_move_inputs(json.dumps(stored))

    def test_missing_never_carries_a_price(self):
        for over in ({"decision_price": 10.0},
                     {"reference_price": 10.0},
                     {"price_source": "x"},
                     {"missing_reason": ""},
                     {"missing_reason": None}):
            with self.assertRaises(DecisionIndexError, msg=over):
                build([missing(**over)])

    def test_recorded_requires_labelled_inputs(self):
        for over in ({"reference_price": 0},
                     {"decision_price": -1},
                     {"decision_price": True},
                     {"price_source": ""},
                     {"ticker": ""},
                     {"publication_timestamp": "2026-12-25"},
                     {"decision_price_as_of":
                      "2026-12-25T10:00:00Z"},  # before ref
                     {"reference_price_as_of":
                      "2026-12-25T10:00:00Z"}):  # before pub
            with self.assertRaises(DecisionIndexError, msg=over):
                build([recorded(**over)])

    def test_future_timestamps_refused_at_build(self):
        # Data/QA #415 secondary: no submitted timestamp after
        # close now (strict, no skew). decision >= reference
        # >= publication, so future decision and future
        # missing-publication pin the bound.
        def build_now(entries):
            return build_move_inputs(
                run_id=RUN, date_str=DATE,
                manifest_key=MANIFEST_KEY,
                triage_report_key=triage_report_key(DATE, RUN),
                ranked_pool_ids=POOL, entries=entries, now=NOW)
        with self.assertRaises(DecisionIndexError):
            build_now([recorded(
                decision_price_as_of="2026-12-25T12:00:01Z")])
        with self.assertRaises(DecisionIndexError):
            build_now([missing(
                publication_timestamp="2026-12-25T12:00:01Z")])
        # Exactly at close now is allowed; stored parsing
        # without now stays timeless.
        obj = build_now([recorded(
            decision_price_as_of="2026-12-25T12:00:00Z")])
        self.assertEqual(parse_move_inputs(
            serialize_move_inputs(obj)), obj)

    def test_entries_must_be_pool_items_once(self):
        with self.assertRaises(DecisionIndexError):
            build([recorded(9)])  # not in pool
        with self.assertRaises(DecisionIndexError):
            build([recorded(), recorded()])  # duplicate
        with self.assertRaises(DecisionIndexError):
            build([])  # empty submission is not a record


class FakeStore:
    def __init__(self, objects):
        self.objects = dict(objects)

    def list_page(self, prefix, continuation_token=None):
        keys = sorted(k for k in self.objects
                      if k.startswith(prefix))
        return {"objects": [
            {"key": k, "size": len(self.objects[k]),
             "last_modified": NOW - timedelta(minutes=10)}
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


def seed(extra=None):
    objects = {
        MANIFEST_KEY: json.dumps({
            "run_id": RUN, "outcome": "success",
            "started_at": "2026-12-25T11:45:00Z",
            "sources": [{
                "source": "google-news-earnings-guidance",
                "record_ids": [rid(i) for i in range(1, 7)],
                "content_hashes": [
                    "sha256:%064x" % (1000 + i)
                    for i in range(1, 7)],
            }],
        }).encode(),
        triage_report_key(DATE, RUN): serialize_triage_report(
            build_triage_report(
                run_id=RUN, date_str=DATE,
                manifest_key=MANIFEST_KEY,
                reject_ids=[rid(1), rid(2)],
                survivor_ids=[rid(3), rid(4)],
                already_curated_ids=[rid(5), rid(6)])),
        scrape_results_key(DATE, RUN): serialize_scrape_results(
            build_scrape_results(
                run_id=RUN, date_str=DATE,
                manifest_key=MANIFEST_KEY, partition_version=0,
                triage_report_key=triage_report_key(DATE, RUN),
                scrape={"target_scraped": 12,
                        "stop_reason": "pool_exhausted",
                        "results": [{
                            "article_id": rid(i), "rank": i - 2,
                            "tranche": 1, "status": "scraped",
                            "reason": None, "outlet": "Outlet",
                            "final_url": "https://example.com/a",
                            "key": "bodies/%s/%s.txt" % (DATE, rid(i)),
                            "size": 100,
                            "fetched_at": "2026-12-25T11:00:00Z",
                            "extractor": "test",
                            "extracted_chars": 500,
                        } for i in (3, 4)]})),
        "curated/%s/%s/rejected/rejects-headline.txt"
        % (DATE, RUN): "".join(
            "%s | Headline %d | Outlet | 2026-12-25T11:00:00Z"
            " | REJECT-HEADLINE\n" % (rid(i), i)
            for i in (1, 2)).encode(),
        "curated/%s/%s/accepted/%s.txt" % (DATE, RUN, rid(3)):
            b"brief",
        "curated/%s/%s/rejected/%s.reject.txt"
        % (DATE, RUN, rid(4)): b"reject",
    }
    objects.update(extra or {})
    return FakeStore(objects)


class MoveInputsCloseTestCase(unittest.TestCase):
    def close(self, store, writer=None, dry_run=True,
              move_inputs=None):
        return run_close_dispatch(
            store, writer=writer or NullWriter(), run_id=RUN,
            date_str=DATE, dry_run=dry_run, now=NOW,
            move_inputs=move_inputs)

    def test_absent_input_is_not_submitted_no_change(self):
        report = self.close(seed())
        self.assertEqual(report["move_inputs_status"],
                         "not_submitted")
        self.assertIsNone(report["move_inputs_key"])
        self.assertEqual(
            [o["key"] for o in report["would_be_objects"]],
            [index_key(DATE)])

    def test_submitted_inputs_persist_beside_index(self):
        writer = FakeRealWriter()
        report = self.close(
            seed(), writer=writer, dry_run=False,
            move_inputs=[recorded(), missing()])
        self.assertEqual(report["move_inputs_status"],
                         "recorded")
        self.assertEqual(report["move_inputs_key"],
                         move_inputs_key(DATE, RUN))
        self.assertEqual(report["move_inputs_counts"], {
            "entries": 2, "recorded": 1, "missing": 1})
        keys = [k for k, _b in writer.puts]
        self.assertEqual(keys, [move_inputs_key(DATE, RUN),
                                index_key(DATE)])
        parsed = parse_move_inputs(writer.puts[0][1])
        self.assertEqual(
            parsed["entries"][0]["computed_move_pct"], 5.0)
        parse_index(writer.puts[1][1], expected_date=DATE)

    def test_identical_resubmission_is_noop(self):
        writer = FakeRealWriter()
        first = self.close(seed(), writer=writer, dry_run=False,
                           move_inputs=[recorded(), missing()])
        self.assertEqual(first["outcome"], "created")
        extra = {k: b for k, b in writer.puts}
        writer2 = FakeRealWriter()
        report = self.close(seed(extra), writer=writer2,
                            dry_run=False,
                            move_inputs=[recorded(), missing()])
        self.assertEqual(report["move_inputs_status"],
                         "already_recorded")
        self.assertEqual(writer2.puts, [])

    def test_different_resubmission_fails_loud_no_backfill(self):
        writer = FakeRealWriter()
        self.close(seed(), writer=writer, dry_run=False,
                   move_inputs=[recorded(), missing()])
        extra = {k: b for k, b in writer.puts}
        with self.assertRaises(CloseActionsError) as ctx:
            self.close(seed(extra), writer=FakeRealWriter(),
                       dry_run=False,
                       move_inputs=[recorded(decision_price=106.0),
                                    missing()])
        self.assertEqual(ctx.exception.reason,
                         "move_inputs_conflict")

    def test_absent_then_submitted_is_late_submission(self):
        # Data/QA #415 BLOCK: first close absent (index lands),
        # re-close with inputs must refuse, zero Puts.
        writer = FakeRealWriter()
        first = self.close(seed(), writer=writer,
                           dry_run=False)
        self.assertEqual(first["move_inputs_status"],
                         "not_submitted")
        extra = {k: b for k, b in writer.puts}
        writer2 = FakeRealWriter()
        with self.assertRaises(CloseActionsError) as ctx:
            self.close(seed(extra), writer=writer2,
                       dry_run=False,
                       move_inputs=[recorded(), missing()])
        self.assertEqual(ctx.exception.reason,
                         "move_inputs_late_submission")
        self.assertEqual(writer2.puts, [])

    def test_move_standing_index_absent_recovers(self):
        # Move Put landed, index Put failed: re-close with
        # identical inputs is already_recorded and the index
        # lands -- the recovery path the guard must preserve.
        writer = FakeRealWriter()
        self.close(seed(), writer=writer, dry_run=False,
                   move_inputs=[recorded(), missing()])
        move_only = {k: b for k, b in writer.puts
                     if k == move_inputs_key(DATE, RUN)}
        writer2 = FakeRealWriter()
        report = self.close(seed(move_only), writer=writer2,
                            dry_run=False,
                            move_inputs=[recorded(), missing()])
        self.assertEqual(report["move_inputs_status"],
                         "already_recorded")
        self.assertEqual([k for k, _b in writer2.puts],
                         [index_key(DATE)])

    def test_dry_run_absent_then_write_with_inputs(self):
        # A dry run indexes nothing, so write-with-inputs
        # after it is a first close, not a late submission.
        self.close(seed())
        writer = FakeRealWriter()
        report = self.close(seed(), writer=writer,
                            dry_run=False,
                            move_inputs=[recorded(), missing()])
        self.assertEqual(report["move_inputs_status"],
                         "recorded")
        self.assertEqual(len(writer.puts), 2)

    def test_future_decision_as_of_fails_before_any_put(self):
        writer = FakeRealWriter()
        with self.assertRaises(CloseActionsError) as ctx:
            self.close(seed(), writer=writer, dry_run=False,
                       move_inputs=[recorded(
                           decision_price_as_of=
                           "2026-12-25T12:00:01Z")])
        self.assertEqual(ctx.exception.reason,
                         "invalid_move_inputs")
        self.assertEqual(writer.puts, [])

    def test_non_pool_entry_fails_before_any_put(self):
        writer = FakeRealWriter()
        with self.assertRaises(CloseActionsError):
            self.close(seed(), writer=writer, dry_run=False,
                       move_inputs=[recorded(9)])
        self.assertEqual(writer.puts, [])


if __name__ == "__main__":
    unittest.main()
