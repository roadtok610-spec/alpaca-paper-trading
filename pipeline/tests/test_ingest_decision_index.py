"""Offline fixture tests for the decision-index core (slice 1).

Primary slicing ruling #pipeline ts 1798214721.744649 (Data
ts 1798213561.825079, QA ts 1798214150.999339): pure core only,
dormant -- schema v1, exact-cover + already_curated_count footing,
kind conflict on the combined index+pending set, pending/missing/
disagreement classification, 2h bound, missing last_modified as a
named whole-tick fail against the R2-adapter listing contract,
deterministic probabilistic sampling (seed recorded, not
guaranteed rotation), cap numbers 37/40/53/56 incl. nit
(a)'s +1 triage-report read, and KEPT_LONG_PREFIXES cover before any
gated write under curated-index/ (2a).
"""
import ast
import copy
import os
import unittest
from datetime import datetime, timedelta, timezone

from pipeline.ingest.decision_index import (
    AGE_PROVENANCE,
    INDEX_PREFIX,
    PENDING_AGE_BOUND_SECONDS,
    SCHEMA,
    DecisionIndexError,
    build_closed_run,
    build_index,
    build_run_entry,
    cap_projection_scenarios,
    classify_index_date,
    combine_decision_triples,
    index_key,
    merge_run,
    parse_index,
    pending_run_age_seconds,
    probabilistic_sample_runs,
    project_class_b_reads,
    serialize_index,
    build_triage_report,
    parse_triage_report,
    serialize_triage_report,
    triage_report_key,
    validate_exact_cover,
)
from pipeline.ingest.retention import KEPT_LONG_PREFIXES, plan_retention

DATE = "2026-12-25"
NOW = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
RUN_A = "20261225T114500Z-6bbb35e3"
RUN_B = "20261225T120000Z-aaaa1111"


def rid(n):
    return "%064x" % n


def chash(n):
    return "sha256:%064x" % (1000 + n)


def manifest_key(run_id, compact="20261225T114500Z"):
    return "manifests/%s-%s.json" % (compact, run_id)


def run_a():
    return build_closed_run(
        run_id=RUN_A, manifest_key=manifest_key(RUN_A),
        manifest_records=[(rid(i), chash(i)) for i in range(1, 7)],
        headline_reject_ids=[rid(1), rid(2)],
        brief_ids=[rid(3)],
        body_reject_ids=[rid(4)],
        already_curated_ids=[rid(5), rid(6)],
        date_str=DATE)


def index_a():
    return build_index(date_str=DATE, generated_at=NOW, runs=[run_a()])


def folder(run_id, *, age_seconds=600, brief_ids=(),
           body_reject_ids=(), objects=None):
    if objects is None:
        objects = [{
            "key": "curated/%s/%s/rejects-headline.txt"
                   % (DATE, run_id),
            "size": 10,
            "last_modified": NOW - timedelta(seconds=age_seconds),
        }]
    return {"run_id": run_id, "objects": objects,
            "brief_ids": list(brief_ids),
            "body_reject_ids": list(body_reject_ids)}


class SchemaTestCase(unittest.TestCase):
    def test_key_shapes(self):
        self.assertEqual(index_key(DATE), "curated-index/2026-12-25.json")
        self.assertEqual(
            triage_report_key(DATE, RUN_A),
            "curated-index/triage-reports/2026-12-25/%s.json" % RUN_A)
        with self.assertRaises(DecisionIndexError):
            index_key("2026-02-30")

    def test_build_parse_serialize_roundtrip(self):
        index = index_a()
        self.assertEqual(index["schema"], SCHEMA)
        self.assertEqual(index["generated_at"], "2026-12-25T12:00:00Z")
        payload = serialize_index(index)
        self.assertEqual(parse_index(payload, expected_date=DATE), index)
        # Deterministic: re-serializing is byte-identical.
        self.assertEqual(serialize_index(parse_index(payload)), payload)

    def test_already_curated_count_only_never_reindexed(self):
        run = run_a()
        self.assertEqual(run["already_curated_count"], 2)
        self.assertEqual(len(run["entries"]), 4)
        entry_ids = {e[0] for e in run["entries"]}
        self.assertNotIn(rid(5), entry_ids)
        self.assertNotIn(rid(6), entry_ids)
        # Foots: entries + already_curated_count = manifest count.
        self.assertEqual(
            len(run["entries"]) + run["already_curated_count"], 6)
        self.assertEqual(run["counts"], {
            "headline_reject": 2, "brief": 1, "body_reject": 1, "stale_drop": 0, "failure_decided": 0})

    def test_corrupt_index_fails_loud_named(self):
        good = index_a()
        cases = []
        bad = copy.deepcopy(good); bad["schema"] = "decision-index/v2"
        cases.append(bad)
        bad = copy.deepcopy(good); bad["extra"] = 1
        cases.append(bad)
        bad = copy.deepcopy(good)
        bad["runs"][0]["counts"]["brief"] = 99
        cases.append(bad)
        bad = copy.deepcopy(good)
        bad["runs"][0]["entries"][0][0] = "not-a-record-id"
        cases.append(bad)
        bad = copy.deepcopy(good)
        bad["runs"][0]["entries"][0][1] = "sha256:xyz"
        cases.append(bad)
        bad = copy.deepcopy(good)
        bad["runs"][0]["entries"][0][2] = "survivor"
        cases.append(bad)
        bad = copy.deepcopy(good)
        bad["runs"].append(copy.deepcopy(bad["runs"][0]))
        cases.append(bad)
        bad = copy.deepcopy(good)
        bad["runs"][0]["manifest_key"] = manifest_key(RUN_B)
        cases.append(bad)
        bad = copy.deepcopy(good)
        bad["runs"][0]["already_curated_count"] = True
        cases.append(bad)
        for payload in cases:
            with self.assertRaises(DecisionIndexError) as ctx:
                parse_index(payload)
            self.assertEqual(ctx.exception.reason,
                             "decision_index_corrupt")
        with self.assertRaises(DecisionIndexError):
            parse_index(b"{not json")
        with self.assertRaises(DecisionIndexError) as ctx:
            parse_index(good, expected_date="2026-12-24")
        self.assertEqual(ctx.exception.reason, "decision_index_corrupt")

    def test_manifest_footing_mismatch_fails(self):
        with self.assertRaises(DecisionIndexError):
            build_run_entry(
                run_id=RUN_A, manifest_key=manifest_key(RUN_A),
                entries=[[rid(1), chash(1), "brief"]],
                already_curated_count=1, manifest_record_count=3,
                date_str=DATE)


class ExactCoverTestCase(unittest.TestCase):
    def test_exact_cover_counts(self):
        report = validate_exact_cover(
            manifest_record_ids=[rid(1), rid(2), rid(3)],
            headline_reject_ids=[rid(1)], brief_ids=[rid(2)],
            body_reject_ids=[], already_curated_ids=[rid(3)])
        self.assertTrue(report["complete"])
        self.assertEqual(report["already_curated"], 1)

    def test_overlap_missing_unknown_fail_named(self):
        base = dict(manifest_record_ids=[rid(1), rid(2)],
                    headline_reject_ids=[rid(1)], brief_ids=[],
                    body_reject_ids=[], already_curated_ids=[rid(2)])
        for change in ({"brief_ids": [rid(1)]},
                       {"already_curated_ids": []},
                       {"brief_ids": [rid(9)]}):
            kwargs = dict(base); kwargs.update(change)
            with self.assertRaises(DecisionIndexError) as ctx:
                validate_exact_cover(**kwargs)
            self.assertEqual(
                ctx.exception.reason,
                "decision_index_exact_cover_mismatch")


class MergeAndCombineTestCase(unittest.TestCase):
    def run_b(self, entries=None):
        return build_run_entry(
            run_id=RUN_B,
            manifest_key=manifest_key(RUN_B, "20261225T120000Z"),
            entries=entries if entries is not None
            else [[rid(7), chash(7), "brief"]],
            already_curated_count=0, manifest_record_count=1,
            date_str=DATE)

    def test_merge_create_append_idempotent(self):
        created, report = merge_run(
            None, date_str=DATE, generated_at=NOW, run=run_a())
        self.assertEqual(report["outcome"], "created")
        appended, report = merge_run(
            created, date_str=DATE, generated_at=NOW, run=self.run_b())
        self.assertEqual(report["outcome"], "appended")
        self.assertEqual(len(appended["runs"]), 2)
        again, report = merge_run(
            appended, date_str=DATE,
            generated_at=NOW + timedelta(hours=1), run=run_a())
        self.assertEqual(report["outcome"], "idempotent_noop")
        self.assertEqual(again, appended)

    def test_merge_same_run_different_entries_disagreement(self):
        different = build_run_entry(
            run_id=RUN_A, manifest_key=manifest_key(RUN_A),
            entries=[[rid(1), chash(1), "brief"]],
            already_curated_count=0, date_str=DATE)
        with self.assertRaises(DecisionIndexError) as ctx:
            merge_run(index_a(), date_str=DATE, generated_at=NOW,
                      run=different)
        self.assertEqual(ctx.exception.reason,
                         "decision_index_disagreement")

    def test_kind_conflict_across_indexed_runs(self):
        # rid(3) is a brief in run A; run B deciding the same pair
        # as a body reject falsifies kind attribution: fail loud.
        conflict = self.run_b(
            entries=[[rid(3), chash(3), "body_reject"]])
        with self.assertRaises(DecisionIndexError) as ctx:
            merge_run(index_a(), date_str=DATE, generated_at=NOW,
                      run=conflict)
        self.assertEqual(ctx.exception.reason,
                         "decision_index_kind_conflict")

    def test_kind_conflict_combined_index_plus_pending(self):
        # Nit (d): the pending set is validated together with the
        # index, not separately.
        with self.assertRaises(DecisionIndexError) as ctx:
            combine_decision_triples(
                index_a(),
                pending_triples=[[rid(1), chash(1), "brief"]])
        self.assertEqual(ctx.exception.reason,
                         "decision_index_kind_conflict")

    def test_duplicate_pairs_collapse_and_count(self):
        combined = combine_decision_triples(
            index_a(),
            pending_triples=[[rid(1), chash(1), "headline_reject"],
                             [rid(8), chash(8), "brief"]])
        self.assertEqual(combined["duplicate_pairs_collapsed"], 1)
        self.assertEqual(len(combined["triples"]), 5)
        self.assertEqual(combined["counts_by_kind"], {
            "headline_reject": 2, "brief": 2, "body_reject": 1, "stale_drop": 0, "failure_decided": 0})
        self.assertIn([rid(8), chash(8)], combined["pairs"])


class PendingAgeTestCase(unittest.TestCase):
    def test_age_from_earliest_listing_object(self):
        objects = [
            {"key": "curated/%s/%s/a.txt" % (DATE, RUN_A),
             "last_modified": NOW - timedelta(minutes=10)},
            {"key": "curated/%s/%s/rejects-headline.txt" % (DATE, RUN_A),
             "last_modified": NOW - timedelta(minutes=40)},
        ]
        self.assertEqual(
            pending_run_age_seconds(objects, now=NOW, run_id=RUN_A),
            40 * 60)

    def test_missing_last_modified_named_fail_never_young(self):
        # The read-api listing shape (key/size/etag/uploaded, no
        # last_modified) against the pinned contract: named fail
        # of the whole tick, not a default-young pending folder.
        self.assertEqual(AGE_PROVENANCE,
                         "r2_adapter_listing_last_modified")
        objects = [{
            "key": "curated/%s/%s/rejects-headline.txt" % (DATE, RUN_A),
            "size": 10, "etag": "abc",
            "uploaded": "2026-12-25T11:50:00.000Z",
        }]
        with self.assertRaises(DecisionIndexError) as ctx:
            pending_run_age_seconds(objects, now=NOW, run_id=RUN_A)
        self.assertEqual(ctx.exception.reason,
                         "decision_index_pending_age_missing")
        with self.assertRaises(DecisionIndexError) as ctx:
            pending_run_age_seconds([], now=NOW, run_id=RUN_A)
        self.assertEqual(ctx.exception.reason,
                         "decision_index_pending_age_missing")

    def test_naive_or_future_last_modified_invalid(self):
        for modified in (datetime(2026, 12, 25, 11, 0),
                         NOW + timedelta(minutes=5),
                         "2026-12-25T11:00:00Z"):
            objects = [{"key": "curated/%s/%s/x.txt" % (DATE, RUN_A),
                        "last_modified": modified}]
            with self.assertRaises(DecisionIndexError) as ctx:
                pending_run_age_seconds(objects, now=NOW, run_id=RUN_A)
            self.assertEqual(ctx.exception.reason,
                             "decision_index_pending_age_invalid")


class ClassifyTestCase(unittest.TestCase):
    def test_empty_and_indexed(self):
        report = classify_index_date(
            date_str=DATE, index=None, listed_runs=[], now=NOW)
        self.assertEqual(report["state"], "empty")
        report = classify_index_date(
            date_str=DATE, index=index_a(),
            listed_runs=[folder(RUN_A, brief_ids=[rid(3)],
                                body_reject_ids=[rid(4)])],
            now=NOW)
        self.assertEqual(report["state"], "indexed")
        self.assertEqual(report["indexed_run_ids"], [RUN_A])
        self.assertEqual(report["pending_runs"], [])

    def test_pending_young_with_and_without_index(self):
        # Absent index + only young folders is pending, not
        # missing: the first-run-of-date window.
        report = classify_index_date(
            date_str=DATE, index=None,
            listed_runs=[folder(RUN_B, age_seconds=1800)], now=NOW)
        self.assertEqual(report["state"], "decision_index_pending")
        self.assertEqual(report["pending_runs"][0]["age_seconds"], 1800)
        self.assertTrue(report["pending_runs"][0]["within_bound"])
        report = classify_index_date(
            date_str=DATE, index=index_a(),
            listed_runs=[
                folder(RUN_A, brief_ids=[rid(3)],
                       body_reject_ids=[rid(4)]),
                folder(RUN_B, age_seconds=PENDING_AGE_BOUND_SECONDS),
            ], now=NOW)
        self.assertEqual(report["state"], "decision_index_pending")

    def test_pending_expired_vs_missing_distinct(self):
        old = PENDING_AGE_BOUND_SECONDS + 1
        with self.assertRaises(DecisionIndexError) as ctx:
            classify_index_date(
                date_str=DATE, index=index_a(),
                listed_runs=[
                    folder(RUN_A, brief_ids=[rid(3)],
                           body_reject_ids=[rid(4)]),
                    folder(RUN_B, age_seconds=old)], now=NOW)
        self.assertEqual(ctx.exception.reason,
                         "decision_index_pending_expired")
        with self.assertRaises(DecisionIndexError) as ctx:
            classify_index_date(
                date_str=DATE, index=None,
                listed_runs=[folder(RUN_B, age_seconds=old)], now=NOW)
        self.assertEqual(ctx.exception.reason, "decision_index_missing")

    def test_disagreement_indexed_not_listed_and_kind_keys(self):
        with self.assertRaises(DecisionIndexError) as ctx:
            classify_index_date(
                date_str=DATE, index=index_a(), listed_runs=[], now=NOW)
        self.assertEqual(ctx.exception.reason,
                         "decision_index_disagreement")
        with self.assertRaises(DecisionIndexError) as ctx:
            classify_index_date(
                date_str=DATE, index=index_a(),
                listed_runs=[folder(RUN_A, brief_ids=[],
                                    body_reject_ids=[rid(4)])],
                now=NOW)
        self.assertEqual(ctx.exception.reason,
                         "decision_index_disagreement")

    def test_tolerant_expired_and_missing_become_gap_runs(self):
        # Ben Dec 30, 2026: missing/malformed indexes adapt --
        # the gapped run is dropped loud+counted, survivors
        # still classify. Strict mode above still raises.
        old = PENDING_AGE_BOUND_SECONDS + 1
        report = classify_index_date(
            date_str=DATE, index=index_a(),
            listed_runs=[
                folder(RUN_A, brief_ids=[rid(3)],
                       body_reject_ids=[rid(4)]),
                folder(RUN_B, age_seconds=old)],
            now=NOW, tolerant=True)
        self.assertEqual(report["indexed_run_ids"], [RUN_A])
        self.assertEqual(report["pending_runs"], [])
        self.assertEqual(
            [(g["run_id"], g["reason"])
             for g in report["gap_runs"]],
            [(RUN_B, "decision_index_pending_expired")])
        report = classify_index_date(
            date_str=DATE, index=None,
            listed_runs=[folder(RUN_B, age_seconds=old)],
            now=NOW, tolerant=True)
        self.assertEqual(report["indexed_run_ids"], [])
        self.assertEqual(report["state"], "decision_index_gap")
        self.assertEqual(
            [(g["run_id"], g["reason"])
             for g in report["gap_runs"]],
            [(RUN_B, "decision_index_missing")])

    def test_tolerant_disagreement_and_age_become_gap_runs(self):
        report = classify_index_date(
            date_str=DATE, index=index_a(), listed_runs=[],
            now=NOW, tolerant=True)
        self.assertEqual(report["indexed_run_ids"], [])
        self.assertEqual(
            [(g["run_id"], g["reason"])
             for g in report["gap_runs"]],
            [(RUN_A, "decision_index_disagreement")])
        objects = [{"key": "curated/%s/%s/rejects-headline.txt"
                           % (DATE, RUN_B), "size": 3}]
        report = classify_index_date(
            date_str=DATE, index=None,
            listed_runs=[folder(RUN_B, objects=objects)],
            now=NOW, tolerant=True)
        self.assertEqual(
            [(g["run_id"], g["reason"])
             for g in report["gap_runs"]],
            [(RUN_B, "decision_index_pending_age_missing")])

    def test_missing_age_fails_whole_classification(self):
        objects = [{"key": "curated/%s/%s/rejects-headline.txt"
                           % (DATE, RUN_B), "size": 3}]
        with self.assertRaises(DecisionIndexError) as ctx:
            classify_index_date(
                date_str=DATE, index=None,
                listed_runs=[folder(RUN_B, objects=objects)], now=NOW)
        self.assertEqual(ctx.exception.reason,
                         "decision_index_pending_age_missing")


class SamplingTestCase(unittest.TestCase):
    RUNS = ["run-%02d" % i for i in range(20)]

    def test_deterministic_seed_recorded_probabilistic(self):
        first = probabilistic_sample_runs(
            date_str=DATE, dispatch_id="12345", run_ids=self.RUNS)
        second = probabilistic_sample_runs(
            date_str=DATE, dispatch_id=12345,
            run_ids=list(reversed(self.RUNS)))
        self.assertEqual(first, second)
        self.assertEqual(len(first["sampled_run_ids"]), 4)
        self.assertEqual(first["sampling"], "probabilistic")
        self.assertFalse(first["guaranteed_rotation"])
        self.assertEqual(len(first["seed"]), 64)
        other = probabilistic_sample_runs(
            date_str=DATE, dispatch_id="67890", run_ids=self.RUNS)
        self.assertNotEqual(first["seed"], other["seed"])

    def test_fewer_runs_than_sample_and_validation(self):
        report = probabilistic_sample_runs(
            date_str=DATE, dispatch_id="1", run_ids=["run-a", "run-b"])
        self.assertEqual(report["sampled_run_ids"], ["run-a", "run-b"])
        with self.assertRaises(DecisionIndexError):
            probabilistic_sample_runs(
                date_str=DATE, dispatch_id="", run_ids=self.RUNS)
        with self.assertRaises(DecisionIndexError):
            probabilistic_sample_runs(
                date_str=DATE, dispatch_id="1",
                run_ids=["run-a", "run-a"])


class CapProjectionTestCase(unittest.TestCase):
    def test_pinned_numbers_37_40_53_56(self):
        self.assertEqual(cap_projection_scenarios(), {
            "steady_state": 37,
            "one_pending_worst": 40,
            "sampled_worst": 53,
            # #344 nit 2: one absent-log pending run coinciding
            # with the sampled worst case.
            "combined_worst": 56,
        })
        steady = project_class_b_reads()
        self.assertEqual(steady["index_reads"], 4)
        self.assertEqual(steady["sampled_reconciliation_reads"], 32)
        self.assertEqual(steady["total_class_b_reads"], 37)
        one_pending = project_class_b_reads(
            pending_runs=1, pending_absent_log_report_reads=1)
        self.assertEqual(one_pending["pending_reads"], 2)
        self.assertEqual(
            one_pending["pending_absent_log_report_reads"], 1)
        self.assertEqual(one_pending["total_class_b_reads"], 40)
        sampled_worst = project_class_b_reads(
            sampled_absent_log_report_reads=16)
        self.assertEqual(sampled_worst["total_class_b_reads"], 53)
        combined_worst = project_class_b_reads(
            pending_runs=1, pending_absent_log_report_reads=1,
            sampled_absent_log_report_reads=16)
        self.assertEqual(
            combined_worst["total_class_b_reads"], 56)

    def test_report_reads_bounded_by_their_runs(self):
        with self.assertRaises(DecisionIndexError):
            project_class_b_reads(pending_absent_log_report_reads=1)
        with self.assertRaises(DecisionIndexError):
            project_class_b_reads(sampled_absent_log_report_reads=17)
        with self.assertRaises(DecisionIndexError):
            project_class_b_reads(pending_runs=-1)


class RetentionCoverTestCase(unittest.TestCase):
    def test_curated_index_kept_long_before_first_write(self):
        # Ruling item 1: retention cover lands in slice 1, before
        # 2a writes the first triage report under the prefix.
        self.assertIn(INDEX_PREFIX, KEPT_LONG_PREFIXES)
        plan = plan_retention(
            [{"key": index_key(DATE), "size": 10},
             {"key": triage_report_key(DATE, RUN_A), "size": 10}],
            now=NOW)
        for action in plan["actions"]:
            self.assertEqual(action["action"], "keep")
            self.assertEqual(action["reason"], "kept_long")


class PurityTestCase(unittest.TestCase):
    def test_core_imports_stdlib_only(self):
        path = os.path.join(
            os.path.dirname(os.path.dirname(
                os.path.abspath(__file__))),
            "ingest", "decision_index.py")
        with open(path, encoding="utf-8") as fh:
            tree = ast.parse(fh.read())
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(a.name.split(".")[0]
                                for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(
                    node.level, 0,
                    "core must not import sibling ingest modules "
                    "(no R2/workflow surface by construction)")
                imported.add((node.module or "").split(".")[0])
        self.assertLessEqual(
            imported, {"hashlib", "json", "re", "datetime"})


class TriageReportTestCase(unittest.TestCase):
    """Slice 2a report schema: strict, deterministic, loud."""

    def build(self, **overrides):
        kwargs = dict(
            run_id=RUN_A, date_str=DATE,
            manifest_key=manifest_key(RUN_A),
            reject_ids=[rid(1)], survivor_ids=[rid(2)],
            already_curated_ids=[rid(3)])
        kwargs.update(overrides)
        return build_triage_report(**kwargs)

    def test_round_trip_and_deterministic_bytes(self):
        report = self.build()
        body = serialize_triage_report(report)
        self.assertEqual(body, serialize_triage_report(report))
        parsed = parse_triage_report(
            body, expected_date=DATE, expected_run_id=RUN_A)
        self.assertEqual(parsed, report)
        self.assertEqual(report["counts"], {
            "items_seen": 3, "headline_rejects": 1,
            "ranked_pool": 1, "survivors": 1,
            "not_selected_below_pool": 0,
            "already_curated": 1, "stale_drop": 0, "failure_decided": 0})
        self.assertEqual(
            triage_report_key(DATE, RUN_A),
            "curated-index/triage-reports/%s/%s.json"
            % (DATE, RUN_A))

    def test_permuted_buckets_serialize_byte_identical(self):
        # Data/QA nit on #312: byte-identical same-run_id repair
        # must be order-independent for the sorted buckets.
        # Maximize-passes amendment: ranked_pool order = rank
        # is semantic and preserved verbatim, so permuting the
        # pool is a different (shifted) partition, not a repair.
        ordered = self.build(
            reject_ids=[rid(1), rid(4)],
            survivor_ids=[rid(2), rid(5)],
            already_curated_ids=[rid(3), rid(6)])
        permuted = self.build(
            reject_ids=[rid(4), rid(1)],
            survivor_ids=[rid(2), rid(5)],
            already_curated_ids=[rid(6), rid(3)])
        self.assertEqual(permuted, ordered)
        self.assertEqual(serialize_triage_report(permuted),
                         serialize_triage_report(ordered))
        reranked = self.build(
            reject_ids=[rid(1), rid(4)],
            survivor_ids=[rid(5), rid(2)],
            already_curated_ids=[rid(3), rid(6)])
        self.assertNotEqual(reranked, ordered)
        self.assertEqual(reranked["ranked_pool_ids"],
                         [rid(5), rid(2)])
        # A stored report with permuted sorted buckets also
        # parses to the canonical sorted form.
        stored = copy.deepcopy(ordered)
        stored["reject_ids"] = [rid(4), rid(1)]
        self.assertEqual(parse_triage_report(stored), ordered)

    def test_corrupt_reports_fail_loud_named(self):
        good = self.build()
        variants = []
        bad = copy.deepcopy(good); bad["schema"] = "v0"
        variants.append(bad)
        bad = copy.deepcopy(good)
        bad["counts"]["already_curated"] = 0
        variants.append(bad)
        bad = copy.deepcopy(good)
        bad["survivor_ids"] = [rid(1)]  # overlaps rejects
        variants.append(bad)
        bad = copy.deepcopy(good)
        bad["already_curated_ids"] = ["not-a-record-id"]
        variants.append(bad)
        bad = copy.deepcopy(good); del bad["manifest_key"]
        variants.append(bad)
        bad = copy.deepcopy(good)
        bad["manifest_key"] = manifest_key(RUN_B)
        variants.append(bad)
        for variant in variants:
            with self.assertRaises(DecisionIndexError) as ctx:
                parse_triage_report(variant)
            self.assertEqual(ctx.exception.reason,
                             "decision_index_corrupt")
        with self.assertRaises(DecisionIndexError):
            parse_triage_report(good, expected_run_id=RUN_B)
        with self.assertRaises(DecisionIndexError):
            parse_triage_report(b"not json")


if __name__ == "__main__":
    unittest.main()
