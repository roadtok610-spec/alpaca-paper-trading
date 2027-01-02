"""Dedupe wiring tests: decision-index slice 4 read path.

Primary slicing ruling #pipeline ts 1798214721.744649, design
note section 4: dedupe reads the per-date decision index,
cross-checks it against the curated/ listing, counts young
pending folders folder-by-folder, fails loud named on
missing/expired/disagreement, and sampled-reconciles 4
indexed runs per date (probabilistic, seed recorded).
Lookback = current UTC date partition + previous 3 UTC dates,
exact (record_id, content_hash) only. Credential shape is
Ben's final call Dec 25, 2026 (Primary #pipeline
ts 1798243610.958389): reuse the existing R2 key pair on
Actions through the list/get-only read interface, no new
secret; missing config fails closed read_surface_unavailable.
Offline: fake read-only store + local fixtures only.
"""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest.caps import CapCounter, CapExceeded  # noqa: E402
from pipeline.ingest.cross_tick_dedupe import DedupeError  # noqa: E402
from pipeline.ingest.decision_index import (  # noqa: E402
    DecisionIndexError,
    build_index,
    build_run_entry,
    build_triage_report,
    index_key,
    serialize_index,
    serialize_triage_report,
    triage_report_key,
)
from pipeline.ingest.dedupe_actions import (  # noqa: E402
    DedupeActionsError,
    lookback_dates,
    main,
    run_dedupe_dispatch,
)
from pipeline.ingest.headline_triage import TriageError  # noqa: E402
from pipeline.ingest.triage_actions import (  # noqa: E402
    LocalDirectoryStore,
    run_triage_dispatch,
)
from pipeline.ingest import writer as writer_module  # noqa: E402
from pipeline.ingest.writer import StoreObjectAbsent  # noqa: E402

REPO_ROOT = os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))))
NOW = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)


def rid(n):
    return "%064x" % n


def chash(n):
    return "sha256:%064x" % (1000 + n)


def manifest(run_id, date, pairs):
    return {
        "run_id": run_id,
        "outcome": "success",
        "started_at": date + "T11:00:00Z",
        "sources": [{
            "source": "google-news-earnings-guidance",
            "record_ids": [p[0] for p in pairs],
            "content_hashes": [p[1] for p in pairs],
        }],
        "objects": [],
    }


def manifest_key(date, run_id):
    return "manifests/%sT110000Z-%s.json" % (
        date.replace("-", ""), run_id)


class FakeReadOnlyStore:
    """list_page/get_object only: no put, no delete. If the
    wiring ever reaches for a write surface this store proves
    it by not having one. Listing objects carry the
    R2-adapter shape (last_modified aware datetime); ages
    maps key -> datetime, or None to omit the field."""

    def __init__(self, objects, page_size=1000, ages=None):
        self.objects = dict(objects)
        self.page_size = page_size
        self.ages = ages or {}
        self.list_calls = []
        self.get_calls = []

    def list_page(self, prefix, continuation_token=None):
        self.list_calls.append(prefix)
        keys = sorted(k for k in self.objects
                      if k.startswith(prefix))
        start = int(continuation_token) if continuation_token else 0
        page = keys[start:start + self.page_size]
        token = str(start + len(page)) \
            if start + len(page) < len(keys) else None
        objects = []
        for key in page:
            obj = {"key": key}
            age = self.ages.get(
                key, NOW - timedelta(minutes=10))
            if age is not None:
                obj["last_modified"] = age
            objects.append(obj)
        return {"objects": objects, "continuation_token": token}

    def get_object(self, key):
        self.get_calls.append(key)
        if key not in self.objects:
            raise StoreObjectAbsent(key)
        body = self.objects[key]
        if isinstance(body, (dict, list)):
            return json.dumps(body).encode("utf-8")
        if isinstance(body, str):
            return body.encode("utf-8")
        return body


def prior_index(entries=None, already_curated_count=0):
    if entries is None:
        entries = [[rid(1), chash(1), "headline_reject"],
                   [rid(2), chash(2), "brief"],
                   [rid(3), chash(3), "body_reject"]]
    return serialize_index(build_index(
        date_str="2026-12-24",
        generated_at="2026-12-24T12:00:00Z",
        runs=[build_run_entry(
            run_id="run-prior",
            manifest_key=manifest_key("2026-12-24", "run-prior"),
            entries=entries,
            already_curated_count=already_curated_count,
            date_str="2026-12-24")]))


def seed_objects():
    """Current run 2026-12-25: rid(1) headline-rejected
    yesterday, rid(2) briefed yesterday (same hash), rid(3)
    body-rejected yesterday but edited since (hash changed,
    resurfaces), rid(4) never curated. Yesterday's run is
    indexed (slice 4 read path) and sampled-reconciled."""
    return {
        manifest_key("2026-12-25", "run-now"): manifest(
            "run-now", "2026-12-25",
            [(rid(1), chash(1)), (rid(2), chash(2)),
             (rid(3), chash(103)), (rid(4), chash(4))]),
        manifest_key("2026-12-24", "run-prior"): manifest(
            "run-prior", "2026-12-24",
            [(rid(1), chash(1)), (rid(2), chash(2)),
             (rid(3), chash(3))]),
        "curated/2026-12-24/run-prior/rejects-headline.txt":
            "%s | Headline A | Example Wire | "
            "Thu, 24 Dec 2026 11:00:00 GMT | REJECT-HEADLINE\n"
            % rid(1),
        "curated/2026-12-24/run-prior/%s.txt" % rid(2):
            "brief body",
        "curated/2026-12-24/run-prior/%s.reject.txt" % rid(3):
            "reject",
        index_key("2026-12-24"): prior_index(),
    }


class LookbackTests(unittest.TestCase):
    def test_current_plus_previous_three_utc_dates(self):
        self.assertEqual(
            lookback_dates("2026-12-25"),
            ["2026-12-22", "2026-12-23", "2026-12-24",
             "2026-12-25"])

    def test_month_boundary(self):
        self.assertEqual(
            lookback_dates("2027-01-01"),
            ["2026-12-29", "2026-12-30", "2026-12-31",
             "2027-01-01"])

    def test_bad_date_fails_loudly(self):
        for bad in ("2026-13-01", "25-12-2026", "", None):
            with self.assertRaises((DedupeActionsError,
                                    TriageError), msg=repr(bad)):
                lookback_dates(bad)


class DedupeDispatchTests(unittest.TestCase):
    def dispatch(self, objects=None, ages=None, **overrides):
        store = FakeReadOnlyStore(
            seed_objects() if objects is None else objects,
            page_size=overrides.pop("page_size", 1000),
            ages=ages)
        kwargs = dict(run_id="run-now", date_str="2026-12-25",
                      now=NOW)
        kwargs.update(overrides)
        return store, run_dedupe_dispatch(store, **kwargs)

    def test_all_three_decision_kinds_count(self):
        _store, report = self.dispatch()
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(report["already_curated_ids"],
                         [rid(1), rid(2)])
        self.assertEqual(report["already_curated"], 2)
        self.assertEqual(report["new_ids"], [rid(3), rid(4)])
        # rid(3) was decided against the old hash: edited
        # version resurfaces, named, never filtered.
        self.assertEqual(report["resurfaced_ids"], [rid(3)])
        self.assertEqual(report["items_seen"], 4)
        self.assertTrue(report["complete"])
        self.assertEqual(report["decision_counts"], {
            "headline_reject": 1, "brief": 1, "body_reject": 1, "stale_drop": 0, "failure_decided": 0})
        self.assertEqual(report["writes_attempted"], 0)
        # Slice 4 state is named per date; the one indexed run
        # was sampled and reconciled, seed recorded.
        states = {d["date"]: d
                  for d in report["decision_index"]["dates"]}
        self.assertEqual(states["2026-12-24"]["state"],
                         "indexed")
        self.assertEqual(states["2026-12-24"]
                         ["sampled_run_ids"], ["run-prior"])
        self.assertTrue(states["2026-12-24"]["sample_seed"])
        self.assertEqual(states["2026-12-25"]["state"],
                         "empty")

    def test_read_count_arithmetic_index_plus_sample(self):
        store, report = self.dispatch(page_size=2)
        # Curated pages: 4 date prefixes; 2026-12-24 has 3
        # keys = 2 pages at page_size 2, the rest 1 each = 5.
        # Manifest-location pages: current run only (sampled
        # manifest reads by stored key, no listing) = 1.
        # Triage-report listing pages: 1 (sampled folder's
        # date, listed once for report/log pairing, Data
        # nit 1 on #371).
        self.assertEqual(report["enumeration"]["curated_pages"],
                         5)
        self.assertEqual(
            report["enumeration"]["manifest_listing_pages"], 1)
        self.assertEqual(
            report["enumeration"]
            ["triage_report_listing_pages"], 1)
        self.assertEqual(report["enumeration"]["pages_total"],
                         7)
        # Class B: 1 index (only the date with folders) +
        # sampled log + sampled manifest + current manifest.
        self.assertEqual(report["object_reads"], {
            "index_objects": 1, "reject_logs": 1,
            "decision_manifests": 1, "triage_reports": 0,
            "current_manifest": 1, "total": 4})
        # Class A = pages + 1 duplicate-guard claims listing.
        self.assertEqual(report["cap_usage"]["class_a_attempts"],
                         8)
        self.assertEqual(report["cap_usage"]["class_b_attempts"],
                         4)
        self.assertEqual(report["cap_usage"]["put_attempts"], 0)
        self.assertEqual(
            report["duplicate_guard"]["status"],
            "no_existing_claim")
        # The store saw exactly the counted requests.
        self.assertEqual(len(store.list_calls), 8)
        self.assertEqual(len(store.get_calls), 4)

    def test_decision_outside_lookback_not_enumerated(self):
        objects = seed_objects()
        objects["curated/2026-12-21/run-old/%s.txt" % rid(4)] = \
            "brief"
        store, report = self.dispatch(objects)
        self.assertIn(rid(4), report["new_ids"])
        self.assertNotIn("curated/2026-12-21/",
                         store.list_calls)

    def test_already_curated_breakdown_by_kind(self):
        _store, report = self.dispatch()
        self.assertEqual(report["already_curated_by_kind"], {
            "headline_reject": 1, "brief": 1, "body_reject": 0, "stale_drop": 0, "failure_decided": 0})
        self.assertEqual(report["enumeration"]["run_folders"],
                         1)

    def test_young_pending_folder_counts_without_index(self):
        # Absent index + only young pending folders is the
        # pending state, not missing: decisions count
        # folder-by-folder (log + manifest).
        objects = seed_objects()
        objects[manifest_key("2026-12-25", "run-pending")] = \
            manifest("run-pending", "2026-12-25",
                     [(rid(4), chash(4))])
        objects["curated/2026-12-25/run-pending/"
                "rejects-headline.txt"] = (
            "%s | Headline D | Example Wire | "
            "Fri, 25 Dec 2026 11:30:00 GMT | REJECT-HEADLINE\n"
            % rid(4))
        _store, report = self.dispatch(objects)
        self.assertIn(rid(4), report["already_curated_ids"])
        states = {d["date"]: d
                  for d in report["decision_index"]["dates"]}
        self.assertEqual(states["2026-12-25"]["state"],
                         "decision_index_pending")
        self.assertEqual(
            report["decision_index"]["pending_runs"],
            [{"date": "2026-12-25", "run_id": "run-pending"}])
        self.assertEqual(report["projection"]["pending_reads"],
                         2)

    def test_old_folder_without_index_is_counted_gap(self):
        # Ben Dec 30, 2026 tolerant dedupe: a missing index
        # drops that date's filtration loud+counted, never
        # fails the tick and never reads as already_curated.
        objects = seed_objects()
        del objects[index_key("2026-12-24")]
        ages = {key: NOW - timedelta(hours=3)
                for key in objects
                if key.startswith("curated/2026-12-24/")}
        store = FakeReadOnlyStore(objects, ages=ages)
        report = run_dedupe_dispatch(
            store, run_id="run-now", date_str="2026-12-25",
            now=NOW)
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(report["already_curated"], 0)
        self.assertEqual(report["new_ids"],
                         [rid(1), rid(2), rid(3), rid(4)])
        gaps = report["decision_index"]["index_gaps"]
        self.assertEqual(report["decision_index"]
                         ["index_gap_count"], 1)
        self.assertEqual(
            [(g["date"], g["run_id"], g["reason"])
             for g in gaps],
            [("2026-12-24", "run-prior",
              "decision_index_missing")])

    def test_old_pending_with_index_is_gap_survivors_filter(self):
        objects = seed_objects()
        key = ("curated/2026-12-24/run-stuck/"
               "rejects-headline.txt")
        objects[key] = ""
        store = FakeReadOnlyStore(
            objects, ages={key: NOW - timedelta(hours=3)})
        report = run_dedupe_dispatch(
            store, run_id="run-now", date_str="2026-12-25",
            now=NOW)
        # Indexed survivor still filters; expired run gapped.
        self.assertEqual(report["already_curated_ids"],
                         [rid(1), rid(2)])
        self.assertIs(report["degraded_zero_filtration"], False)
        self.assertGreater(report["decision_index"]
                           ["surviving_decision_triples"], 0)
        gaps = report["decision_index"]["index_gaps"]
        self.assertEqual(
            [(g["date"], g["run_id"], g["reason"])
             for g in gaps],
            [("2026-12-24", "run-stuck",
              "decision_index_pending_expired")])

    def test_pending_age_missing_is_gap_not_tick_failure(self):
        objects = seed_objects()
        key = ("curated/2026-12-25/run-pending/"
               "rejects-headline.txt")
        objects[key] = ""
        store = FakeReadOnlyStore(objects, ages={key: None})
        report = run_dedupe_dispatch(
            store, run_id="run-now", date_str="2026-12-25",
            now=NOW)
        self.assertEqual(report["already_curated_ids"],
                         [rid(1), rid(2)])
        gaps = report["decision_index"]["index_gaps"]
        self.assertEqual(
            [(g["date"], g["run_id"], g["reason"])
             for g in gaps],
            [("2026-12-25", "run-pending",
              "decision_index_pending_age_missing")])

    def test_listing_disagreement_gaps_run_dec29_shape(self):
        # Dec 29 shape: a decision file the index does not
        # know (outside-pool retry upload) -- that run drops
        # from filtration loud+counted, tick proceeds.
        objects = seed_objects()
        objects["curated/2026-12-24/run-prior/%s.txt"
                % rid(9)] = "brief"
        _store, report = self.dispatch(objects)
        self.assertEqual(report["already_curated"], 0)
        gaps = report["decision_index"]["index_gaps"]
        self.assertEqual(
            [(g["date"], g["run_id"], g["reason"])
             for g in gaps],
            [("2026-12-24", "run-prior",
              "decision_index_disagreement")])

    def test_sampled_reconciliation_disagreement_gaps_run(self):
        # Headline entries are the part the listing cannot
        # cross-check; the sample re-reads the log and a
        # mismatch against the index is disagreement.
        objects = seed_objects()
        objects[manifest_key("2026-12-24", "run-prior")] = \
            manifest("run-prior", "2026-12-24",
                     [(rid(1), chash(1)), (rid(2), chash(2)),
                      (rid(3), chash(3)), (rid(9), chash(9))])
        objects["curated/2026-12-24/run-prior/"
                "rejects-headline.txt"] = (
            "%s | Headline I | Example Wire | "
            "Thu, 24 Dec 2026 11:00:00 GMT | REJECT-HEADLINE\n"
            % rid(9))
        _store, report = self.dispatch(objects)
        # Sampled disagreement drops the whole run's triples:
        # an index that does not reconcile filters nothing.
        self.assertEqual(report["already_curated"], 0)
        gaps = report["decision_index"]["index_gaps"]
        self.assertEqual(
            [(g["date"], g["run_id"], g["reason"])
             for g in gaps],
            [("2026-12-24", "run-prior",
              "decision_index_disagreement")])

    def test_corrupt_index_is_date_gap_all_gapped_proceeds(self):
        # Malformed (agent-written) index: date gapped loud+
        # counted; with every index gapped the tick still
        # proceeds with zero filtration, never fail-closed.
        objects = seed_objects()
        objects[index_key("2026-12-24")] = b"not json"
        _store, report = self.dispatch(objects)
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(report["already_curated"], 0)
        self.assertEqual(report["new_ids"],
                         [rid(1), rid(2), rid(3), rid(4)])
        gaps = report["decision_index"]["index_gaps"]
        self.assertEqual(
            [(g["date"], g["run_id"], g["reason"])
             for g in gaps],
            [("2026-12-24", None, "decision_index_corrupt")])
        # All-gapped zero filtration is named for the watcher.
        self.assertIs(report["degraded_zero_filtration"], True)
        self.assertIs(report["decision_index"]
                      ["degraded_zero_filtration"], True)
        self.assertEqual(report["decision_index"]
                         ["surviving_decision_triples"], 0)
        states = {d["date"]: d
                  for d in report["decision_index"]["dates"]}
        self.assertEqual(states["2026-12-24"]["state"],
                         "decision_index_gap")

    def test_missing_reject_log_fails_loud(self):
        # Sampled run, log absent, no triage report proving
        # zero: absence is never zero.
        objects = seed_objects()
        del objects["curated/2026-12-24/run-prior/"
                    "rejects-headline.txt"]
        with self.assertRaises(DedupeActionsError) as ctx:
            self.dispatch(objects)
        self.assertEqual(ctx.exception.reason,
                         "missing_reject_log")

    def test_missing_reject_log_zero_declared_ok(self):
        # Index holds brief + body-reject only (rid(1) was
        # already_curated under the prior run, count-only);
        # log absent and the triage report positively declares
        # zero headline rejects (+1 report read).
        objects = seed_objects()
        del objects["curated/2026-12-24/run-prior/"
                    "rejects-headline.txt"]
        objects[index_key("2026-12-24")] = prior_index(
            entries=[[rid(2), chash(2), "brief"],
                     [rid(3), chash(3), "body_reject"]],
            already_curated_count=1)
        objects[triage_report_key("2026-12-24", "run-prior")] = \
            serialize_triage_report(build_triage_report(
                run_id="run-prior", date_str="2026-12-24",
                manifest_key=manifest_key("2026-12-24",
                                          "run-prior"),
                reject_ids=[],
                survivor_ids=[rid(2), rid(3)],
                already_curated_ids=[rid(1)]))
        _store, report = self.dispatch(objects)
        self.assertEqual(report["already_curated_ids"], [rid(2)])
        self.assertIn(rid(1), report["new_ids"])
        self.assertEqual(report["object_reads"]["triage_reports"],
                         1)
        self.assertEqual(
            report["projection"]["sampled_reconciliation_reads"],
            3)

    def test_projection_fails_loud_before_sampled_reads(self):
        caps = CapCounter()
        caps.reserve(class_b=497)
        store = FakeReadOnlyStore(seed_objects())
        with self.assertRaises(DedupeActionsError) as ctx:
            run_dedupe_dispatch(store, run_id="run-now",
                                date_str="2026-12-25", caps=caps,
                                now=NOW)
        self.assertEqual(ctx.exception.reason,
                         "dedupe_read_cap_exceeded")
        # Current manifest + index were read; no sampled
        # log/manifest reads were spent discovering the breach.
        self.assertEqual(len(store.get_calls), 2)

    def test_projection_carried_in_report(self):
        _store, report = self.dispatch()
        projection = report["projection"]
        self.assertEqual(projection["index_reads"], 1)
        self.assertEqual(projection["pending_reads"], 0)
        self.assertEqual(
            projection["sampled_reconciliation_reads"], 2)
        self.assertEqual(projection["projected_class_b_reads"],
                         4)
        self.assertEqual(projection["class_b_cap"], 500)

    def test_no_prior_decisions_everything_new(self):
        objects = {manifest_key("2026-12-25", "run-now"): manifest(
            "run-now", "2026-12-25", [(rid(1), chash(1))])}
        _store, report = self.dispatch(objects)
        self.assertEqual(report["new_ids"], [rid(1)])
        self.assertEqual(report["already_curated"], 0)
        # No folders anywhere: no index read spent.
        self.assertEqual(report["object_reads"]["total"], 1)
        self.assertEqual(report["object_reads"]["index_objects"],
                         0)
        # Empty first run is not degraded: no gaps.
        self.assertIs(report["degraded_zero_filtration"], False)
        self.assertEqual(report["decision_index"]
                         ["index_gap_count"], 0)

    def test_unrecognised_curated_key_fails_loud(self):
        objects = seed_objects()
        objects["curated/2026-12-24/run-prior/brief.v1.json"] = "{}"
        with self.assertRaises(DedupeError):
            self.dispatch(objects)

    def test_unreadable_reject_log_fails_loud(self):
        objects = seed_objects()
        objects["curated/2026-12-24/run-prior/"
                "rejects-headline.txt"] = b"\xff\xfe not utf-8"
        with self.assertRaises(DedupeActionsError) as ctx:
            self.dispatch(objects)
        self.assertEqual(ctx.exception.reason,
                         "store_object_unreadable")

    def test_malformed_reject_log_line_fails_loud(self):
        objects = seed_objects()
        objects["curated/2026-12-24/run-prior/"
                "rejects-headline.txt"] = "a1 | only two fields\n"
        with self.assertRaises(DedupeError):
            self.dispatch(objects)

    def test_decision_manifest_absent_fails_loud(self):
        objects = seed_objects()
        del objects[manifest_key("2026-12-24", "run-prior")]
        with self.assertRaises(DedupeActionsError) as ctx:
            self.dispatch(objects)
        self.assertEqual(ctx.exception.reason,
                         "manifest_not_found")

    def test_decision_absent_from_its_manifest_fails_loud(self):
        objects = seed_objects()
        objects[manifest_key("2026-12-24", "run-prior")] = manifest(
            "run-prior", "2026-12-24", [(rid(1), chash(1))])
        with self.assertRaises(DedupeError):
            self.dispatch(objects)

    def test_manifest_without_content_hashes_fails_loud(self):
        objects = seed_objects()
        broken = manifest("run-prior", "2026-12-24",
                          [(rid(1), chash(1))])
        del broken["sources"][0]["content_hashes"]
        objects[manifest_key("2026-12-24", "run-prior")] = broken
        with self.assertRaises(DedupeActionsError) as ctx:
            self.dispatch(objects)
        self.assertEqual(ctx.exception.reason,
                         "manifest_hashes_missing")

    def test_current_manifest_absent_fails_before_enumeration(self):
        objects = seed_objects()
        del objects[manifest_key("2026-12-25", "run-now")]
        store = FakeReadOnlyStore(objects)
        with self.assertRaises(DedupeActionsError):
            run_dedupe_dispatch(store, run_id="run-now",
                                date_str="2026-12-25", now=NOW)
        self.assertNotIn("curated/2026-12-25/", store.list_calls)

    def test_repeating_continuation_token_fails_loud(self):
        class LoopingStore(FakeReadOnlyStore):
            def list_page(self, prefix, continuation_token=None):
                self.list_calls.append(prefix)
                return {"objects": [{"key": prefix + "x.txt"}],
                        "continuation_token": "same-token"}
        store = LoopingStore(seed_objects())
        with self.assertRaises(DedupeActionsError) as ctx:
            run_dedupe_dispatch(store, run_id="run-now",
                                date_str="2026-12-25", now=NOW)
        self.assertEqual(ctx.exception.reason,
                         "store_listing_malformed")

    def test_duplicate_key_across_pages_fails_loud(self):
        class DupStore(FakeReadOnlyStore):
            def list_page(self, prefix, continuation_token=None):
                self.list_calls.append(prefix)
                if prefix.startswith(("manifests/", "claims/")):
                    return super().list_page(
                        prefix, continuation_token)
                key = prefix + "run-prior/%s.txt" % rid(2)
                if continuation_token is None:
                    return {"objects": [{"key": key}],
                            "continuation_token": "next"}
                return {"objects": [{"key": key}],
                        "continuation_token": None}
        store = DupStore(seed_objects())
        with self.assertRaises(DedupeActionsError):
            run_dedupe_dispatch(store, run_id="run-now",
                                date_str="2026-12-25", now=NOW)

    def test_class_b_cap_reserved_before_read(self):
        caps = CapCounter()
        caps.reserve(class_b=499)
        store = FakeReadOnlyStore(seed_objects())
        with self.assertRaises(CapExceeded):
            run_dedupe_dispatch(store, run_id="run-now",
                                date_str="2026-12-25", caps=caps,
                                now=NOW)
        # Current manifest read reserved the last slot; the
        # index read was refused before any request.
        self.assertEqual(len(store.get_calls), 1)


class CliTests(unittest.TestCase):
    def test_no_store_dir_no_config_fails_closed(self):
        # Ben's final call (Dec 25, 2026, Primary #pipeline
        # ts 1798243610.958389): dedupe reads reuse the
        # existing R2 key pair on Actions through the
        # list/get-only interface. With that config absent
        # the dispatch still fails closed, named, zero
        # reads/writes -- never a guessed empty enumeration.
        with tempfile.TemporaryDirectory() as tmp:
            report_path = os.path.join(tmp, "report.json")
            with mock.patch.dict(os.environ, {}, clear=True):
                code = main(["--run-id", "run-now",
                             "--date", "2026-12-25",
                             "--report", report_path])
            self.assertEqual(code, 1)
            with open(report_path, encoding="utf-8") as fh:
                report = json.load(fh)
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"],
                         "read_surface_unavailable")
        self.assertIn("R2_ACCESS_KEY_ID", report["detail"])
        self.assertEqual(report["writes_attempted"], 0)

    def test_no_store_dir_uses_read_only_r2_store(self):
        # The Actions path: no --store-dir, config from env,
        # enumeration through make_r2_read_store only.
        store = FakeReadOnlyStore(seed_objects())
        with tempfile.TemporaryDirectory() as tmp:
            report_path = os.path.join(tmp, "report.json")
            with mock.patch.object(
                    writer_module, "make_r2_read_store",
                    return_value=store) as factory:
                code = main(["--run-id", "run-now",
                             "--date", "2026-12-25",
                             "--report", report_path])
            self.assertEqual(code, 0)
            factory.assert_called_once_with()
            with open(report_path, encoding="utf-8") as fh:
                report = json.load(fh)
        self.assertEqual(report["new_ids"], [rid(3), rid(4)])
        self.assertEqual(report["already_curated_ids"],
                         [rid(1), rid(2)])
        self.assertEqual(report["writes_attempted"], 0)

    def test_local_store_dir_dispatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            for key, body in seed_objects().items():
                path = os.path.join(tmp, key)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                mode = "wb" if isinstance(body, bytes) else "w"
                with open(path, mode) as fh:
                    if isinstance(body, (dict, list)):
                        json.dump(body, fh)
                    else:
                        fh.write(body)
            report_path = os.path.join(tmp, "report.json")
            code = main(["--run-id", "run-now",
                         "--date", "2026-12-25",
                         "--store-dir", tmp,
                         "--report", report_path])
            self.assertEqual(code, 0)
            with open(report_path, encoding="utf-8") as fh:
                report = json.load(fh)
        self.assertEqual(report["new_ids"], [rid(3), rid(4)])
        self.assertEqual(report["already_curated_ids"],
                         [rid(1), rid(2)])


class TriageThreadingTests(unittest.TestCase):
    """already_curated threads through triage_actions: rejects
    + survivors + already_curated = items seen, disjoint."""

    # Real record_ids are 64-hex; the persisted triage
    # report (slice 2a) validates that shape strictly.
    A1, A2, A3 = "a1" * 32, "a2" * 32, "a3" * 32

    def seed(self, tmp):
        manifest_doc = {
            "run_id": "run-1", "outcome": "success",
            "started_at": "2026-12-24T11:00:00Z",
            "sources": [{"source": "google-news",
                         "record_ids": [self.A1, self.A2, self.A3]}],
            "objects": [{
                "key": "normalized/2026-12-24/run-1/batch-0001.json",
                "layer": "normalized", "records": 3}],
        }
        files = {
            "manifests/20261224T110000Z-run-1.json": manifest_doc,
            "normalized/2026-12-24/run-1/batch-0001.json": {
                "records": [
                    {"record_id": i,
                     "canonical_url": "https://example.com/" + i,
                     "title": "Headline " + i,
                     "published_at_raw": "Thu, 24 Dec 2026",
                     "provenance": {"outlet_name": "Example"}}
                    for i in (self.A1, self.A2, self.A3)]},
        }
        for key, payload in files.items():
            path = os.path.join(tmp, key)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(payload, fh)

    def test_already_curated_bucket_partitions(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.seed(tmp)
            report = run_triage_dispatch(
                LocalDirectoryStore(tmp), transport=None,
                run_id="run-1", date_str="2026-12-24",
                reject_ids=[self.A1], survivor_ids=[],
                already_curated_ids=[self.A2, self.A3])
        self.assertEqual(report["completeness"], {
            "items_seen": 3, "headline_rejects": 1,
            "ranked_pool": 0, "survivors": 0,
            "not_selected_below_pool": 0,
            "already_curated": 2, "stale_drop": 0, "complete": True})
        self.assertEqual(report["already_curated_ids"],
                         [self.A2, self.A3])

    def test_already_curated_overlap_fails_loud(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.seed(tmp)
            with self.assertRaises(TriageError):
                run_triage_dispatch(
                    LocalDirectoryStore(tmp), transport=None,
                    run_id="run-1", date_str="2026-12-24",
                    reject_ids=["a1"], survivor_ids=["a2"],
                    already_curated_ids=[self.A2, self.A3])


class WorkflowDormancyTests(unittest.TestCase):
    def workflow(self, name):
        with open(os.path.join(REPO_ROOT, ".github", "workflows",
                               name), encoding="utf-8") as fh:
            return fh.read()

    def test_dedupe_workflow_dispatch_only_read_secrets(self):
        text = self.workflow("pipeline-dedupe.yml")
        self.assertIn("workflow_dispatch", text)
        # Manual dispatch is the only trigger and the only
        # gate: no schedule/push, and no enable variable is
        # consulted (reads only; neither write variable
        # reaches this workflow, so a write window can never
        # widen or narrow dedupe).
        for forbidden in ("schedule:", "push:", "vars.",
                          "PIPELINE_WRITES_ENABLED",
                          "CURATION_WRITES_ENABLED",
                          "READ_TOKEN"):
            self.assertNotIn(forbidden, text)
        # Exactly the three existing R2 config secrets (Ben's
        # final call: reuse the pair already on Actions, no
        # new secret), mapped on the dedupe step only.
        secret_lines = [line.strip() for line in text.splitlines()
                        if "secrets." in line]
        self.assertEqual(secret_lines, [
            "CLOUDFLARE_ACCOUNT_ID: "
            "${{ secrets.CLOUDFLARE_ACCOUNT_ID }}",
            "R2_ACCESS_KEY_ID: "
            "${{ secrets.R2_ACCESS_KEY_ID }}",
            "R2_SECRET_ACCESS_KEY: "
            "${{ secrets.R2_SECRET_ACCESS_KEY }}",
        ])
        self.assertIn("contents: read", text)
        self.assertIn("pipeline-dedupe-report", text)
        self.assertIn("pipeline.ingest.dedupe_actions", text)
        run_block = text.split("run: |", 1)[1]
        self.assertNotIn("${{ inputs.", run_block)
        self.assertIn("DEDUPE_RUN_ID: ${{ inputs.run_id }}", text)
        # Sampled reconciliation seeds from the Actions run id
        # (env, never shell interpolation of inputs).
        self.assertIn("DEDUPE_DISPATCH_ID: ${{ github.run_id }}",
                      text)
        self.assertIn("--dispatch-id", text)

    def test_triage_workflow_already_curated_input(self):
        text = self.workflow("pipeline-triage.yml")
        self.assertIn("already_curated_ids", text)
        self.assertIn("TRIAGE_ALREADY_CURATED_IDS", text)
        self.assertIn("--already-curated-ids", text)


if __name__ == "__main__":
    unittest.main()
