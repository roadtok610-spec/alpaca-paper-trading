"""Dedupe wiring tests: pre-triage enumeration + report, dormant.

Primary ruling Dec 25, 2026 (#pipeline ts 1798186043.025209):
lookback = current UTC date partition + previous 3 UTC dates
under curated/<date>/, exact (record_id, content_hash) only,
incomplete enumeration fails loud pre-triage, pre-triage
report/artifact (new-ID list + already_curated count +
enumeration page count) for Data, already_curated threaded
through triage_actions validation, enumeration on a read-only
surface only (never the CURATION_WRITES_ENABLED write keys;
flag Ben if a new read secret is needed, code dormant against
the interface + fixtures meanwhile).

Encoding answers folded in (Data questions #pipeline
ts 1798188373.577139, QA author answer ts 1798188975.025279):
headline rejects count as already_curated (their IDs live in
rejects-headline.txt, one read per run folder); content_hash
joins from the decision run's own manifest (record_ids +
content_hashes), one manifest read per decision run; read
counts P (listing pages, Class A) + R (reject-log reads) + D
(decision-manifest reads) + 1 (current manifest) reserved
against the caps, unreadable log/manifest fails loud.
Offline: fake read-only store + local fixtures only.
"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest.caps import CapCounter, CapExceeded  # noqa: E402
from pipeline.ingest.cross_tick_dedupe import DedupeError  # noqa: E402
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
from pipeline.ingest.writer import StoreObjectAbsent  # noqa: E402

REPO_ROOT = os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))))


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
    it by not having one."""

    def __init__(self, objects, page_size=1000):
        self.objects = dict(objects)
        self.page_size = page_size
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
        return {"objects": [{"key": k} for k in page],
                "continuation_token": token}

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


def seed_objects():
    """Current run 2026-12-25: a1 headline-rejected yesterday,
    b2 briefed yesterday (same hash), c3 body-rejected
    yesterday but edited since (hash changed, resurfaces),
    d4 never curated."""
    objects = {
        manifest_key("2026-12-25", "run-now"): manifest(
            "run-now", "2026-12-25",
            [("a1", "hash-a"), ("b2", "hash-b"),
             ("c3", "hash-c-new"), ("d4", "hash-d")]),
        manifest_key("2026-12-24", "run-prior"): manifest(
            "run-prior", "2026-12-24",
            [("a1", "hash-a"), ("b2", "hash-b"),
             ("c3", "hash-c-old")]),
        "curated/2026-12-24/run-prior/rejects-headline.txt":
            "a1 | Headline A | Example Wire | "
            "Thu, 24 Dec 2026 11:00:00 GMT | REJECT-HEADLINE\n",
        "curated/2026-12-24/run-prior/b2.txt": "brief body",
        "curated/2026-12-24/run-prior/c3.reject.txt": "reject",
    }
    return objects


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
    def dispatch(self, objects=None, **overrides):
        store = FakeReadOnlyStore(
            seed_objects() if objects is None else objects,
            page_size=overrides.pop("page_size", 1000))
        kwargs = dict(run_id="run-now", date_str="2026-12-25")
        kwargs.update(overrides)
        return store, run_dedupe_dispatch(store, **kwargs)

    def test_all_three_decision_kinds_count(self):
        _store, report = self.dispatch()
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(report["already_curated_ids"],
                         ["a1", "b2"])
        self.assertEqual(report["already_curated"], 2)
        self.assertEqual(report["new_ids"], ["c3", "d4"])
        # c3 was decided against the old hash: edited version
        # resurfaces, named, never filtered.
        self.assertEqual(report["resurfaced_ids"], ["c3"])
        self.assertEqual(report["items_seen"], 4)
        self.assertTrue(report["complete"])
        self.assertEqual(report["decision_counts"], {
            "headline_reject": 1, "brief": 1, "body_reject": 1})
        self.assertEqual(report["writes_attempted"], 0)

    def test_read_count_arithmetic_p_plus_r_plus_d_plus_1(self):
        store, report = self.dispatch(page_size=2)
        # P: curated pages (4 date prefixes; 2026-12-24 has 3
        # keys = 2 pages at page_size 2, the rest 1 each = 5)
        # + manifest-location listing pages (2026-12-25 current
        # + 2026-12-24 decision = 2). Class A reserves = P.
        self.assertEqual(report["enumeration"]["curated_pages"], 5)
        self.assertEqual(
            report["enumeration"]["manifest_listing_pages"], 2)
        self.assertEqual(report["enumeration"]["pages_total"], 7)
        # R=1 reject log, D=1 decision manifest, +1 current.
        self.assertEqual(report["object_reads"], {
            "reject_logs": 1, "decision_manifests": 1,
            "current_manifest": 1, "total": 3})
        self.assertEqual(report["cap_usage"]["class_a_attempts"], 7)
        self.assertEqual(report["cap_usage"]["class_b_attempts"], 3)
        self.assertEqual(report["cap_usage"]["put_attempts"], 0)
        # The store saw exactly the counted requests.
        self.assertEqual(len(store.list_calls), 7)
        self.assertEqual(len(store.get_calls), 3)

    def test_decision_outside_lookback_not_enumerated(self):
        objects = seed_objects()
        # 2026-12-21 is one day beyond the 4-date window: its
        # d4 brief must not filter d4, and its manifest is
        # never read (hash would not join anyway).
        objects["curated/2026-12-21/run-old/d4.txt"] = "brief"
        store, report = self.dispatch(objects)
        self.assertIn("d4", report["new_ids"])
        self.assertNotIn("curated/2026-12-21/",
                         store.list_calls)


    def test_already_curated_breakdown_by_kind(self):
        # Data consumer addition (#pipeline ts 1798191982.411089):
        # breakdown by kind alongside the total, so the
        # all-three-kinds check is arithmetic, not inference.
        _store, report = self.dispatch()
        self.assertEqual(report["already_curated_by_kind"], {
            "headline_reject": 1, "brief": 1, "body_reject": 0})
        self.assertEqual(report["enumeration"]["run_folders"], 1)

    def test_missing_reject_log_fails_loud(self):
        # Pipeline edge, Data-endorsed (ts 1798190687.945679 /
        # 1798191982.411089): a decision run folder with no
        # rejects-headline.txt is fail-loud unless its manifest
        # positively declares zero headline rejects -- absence
        # vs zero must not be conflated.
        objects = seed_objects()
        del objects["curated/2026-12-24/run-prior/"
                    "rejects-headline.txt"]
        with self.assertRaises(DedupeActionsError) as ctx:
            self.dispatch(objects)
        self.assertEqual(ctx.exception.reason,
                         "missing_reject_log")

    def test_missing_reject_log_zero_declared_ok(self):
        objects = seed_objects()
        del objects["curated/2026-12-24/run-prior/"
                    "rejects-headline.txt"]
        declared = manifest("run-prior", "2026-12-24",
                            [("a1", "hash-a"), ("b2", "hash-b"),
                             ("c3", "hash-c-old")])
        declared["headline_rejects"] = 0
        objects[manifest_key("2026-12-24", "run-prior")] = declared
        _store, report = self.dispatch(objects)
        # a1 was only headline-rejected; with the log absent
        # and zero declared, a1 is new again, b2 still briefed.
        self.assertEqual(report["already_curated_ids"], ["b2"])
        self.assertIn("a1", report["new_ids"])

    def test_projection_fails_loud_before_log_reads(self):
        # Projection after enumeration, before triage reads:
        # if R+D+1 does not fit the remaining Class B cap,
        # fail loud named, before spending log/manifest reads.
        caps = CapCounter()
        caps.reserve(class_b=498)
        store = FakeReadOnlyStore(seed_objects())
        with self.assertRaises(DedupeActionsError) as ctx:
            run_dedupe_dispatch(store, run_id="run-now",
                                date_str="2026-12-25", caps=caps)
        self.assertEqual(ctx.exception.reason,
                         "dedupe_read_cap_exceeded")
        # Only the current manifest was read; no log/decision
        # manifest reads were spent discovering the breach.
        self.assertEqual(len(store.get_calls), 1)

    def test_projection_carried_in_report(self):
        _store, report = self.dispatch()
        projection = report["projection"]
        self.assertEqual(projection["reject_log_reads_r"], 1)
        self.assertEqual(
            projection["decision_manifest_reads_d"], 1)
        self.assertEqual(projection["projected_class_b_reads"], 3)
        self.assertEqual(projection["class_b_cap"], 500)

    def test_no_prior_decisions_everything_new(self):
        objects = {manifest_key("2026-12-25", "run-now"): manifest(
            "run-now", "2026-12-25", [("a1", "hash-a")])}
        _store, report = self.dispatch(objects)
        self.assertEqual(report["new_ids"], ["a1"])
        self.assertEqual(report["already_curated"], 0)
        self.assertEqual(report["object_reads"]["total"], 1)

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
            "run-prior", "2026-12-24", [("a1", "hash-a")])
        with self.assertRaises(DedupeError):
            self.dispatch(objects)

    def test_manifest_without_content_hashes_fails_loud(self):
        objects = seed_objects()
        broken = manifest("run-prior", "2026-12-24",
                          [("a1", "hash-a")])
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
                                date_str="2026-12-25")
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
                                date_str="2026-12-25")
        self.assertEqual(ctx.exception.reason,
                         "store_listing_malformed")

    def test_duplicate_key_across_pages_fails_loud(self):
        class DupStore(FakeReadOnlyStore):
            def list_page(self, prefix, continuation_token=None):
                self.list_calls.append(prefix)
                if prefix.startswith("manifests/"):
                    return super().list_page(
                        prefix, continuation_token)
                key = prefix + "run-prior/b2.txt"
                if continuation_token is None:
                    return {"objects": [{"key": key}],
                            "continuation_token": "next"}
                return {"objects": [{"key": key}],
                        "continuation_token": None}
        store = DupStore(seed_objects())
        with self.assertRaises(DedupeActionsError):
            run_dedupe_dispatch(store, run_id="run-now",
                                date_str="2026-12-25")

    def test_class_b_cap_reserved_before_read(self):
        caps = CapCounter()
        caps.reserve(class_b=499)
        store = FakeReadOnlyStore(seed_objects())
        with self.assertRaises(DedupeActionsError):
            run_dedupe_dispatch(store, run_id="run-now",
                                date_str="2026-12-25", caps=caps)
        # Current manifest read reserved the last slot; the
        # reject-log read was refused before any request.
        self.assertEqual(len(store.get_calls), 1)


class CliTests(unittest.TestCase):
    def test_no_store_dir_fails_closed_read_surface(self):
        # Dormant: no read credential is wired into Actions
        # yet (Ben secret decision), and the CURATION write
        # keys are never used for enumeration. The dispatch
        # fails closed with a named reason, zero reads/writes.
        with tempfile.TemporaryDirectory() as tmp:
            report_path = os.path.join(tmp, "report.json")
            code = main(["--run-id", "run-now",
                         "--date", "2026-12-25",
                         "--report", report_path])
            self.assertEqual(code, 1)
            with open(report_path, encoding="utf-8") as fh:
                report = json.load(fh)
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"],
                         "read_surface_unavailable")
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
        self.assertEqual(report["new_ids"], ["c3", "d4"])
        self.assertEqual(report["already_curated_ids"],
                         ["a1", "b2"])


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
            "survivors": 0, "already_curated": 2,
            "complete": True})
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

    def test_dedupe_workflow_dispatch_only_no_secrets(self):
        text = self.workflow("pipeline-dedupe.yml")
        self.assertIn("workflow_dispatch", text)
        # No secret or repo-variable reference reaches this
        # workflow (naming the write variable in a comment to
        # say it is never used here is documentation, not
        # wiring; vars./secrets. references are the wiring).
        for forbidden in ("schedule:", "push:", "secrets.",
                          "vars."):
            self.assertNotIn(forbidden, text)
        self.assertIn("pipeline-dedupe-report", text)
        self.assertIn("pipeline.ingest.dedupe_actions", text)

    def test_triage_workflow_already_curated_input(self):
        text = self.workflow("pipeline-triage.yml")
        self.assertIn("already_curated_ids", text)
        self.assertIn("TRIAGE_ALREADY_CURATED_IDS", text)
        self.assertIn("--already-curated-ids", text)


if __name__ == "__main__":
    unittest.main()
