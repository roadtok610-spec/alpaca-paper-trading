"""Maximize-passes tests (Primary ruling #curation
ts 1798301316.074459; assignment #prs ts 1798387779.071829).

Fourth bucket + triage-report/v2, waves 10/7/7 inside one
dispatch with in-tranche stopping at target_fetchable=12,
pool 24, ID-level disjoint/exhaustive partition, below-pool
absent from decision index and reject stats, stop reasons
distinguished, resurface + yield reporting, and the close
exact-cover amendment to the new partition. Offline only.
"""
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from pipeline.ingest.caps import CapCounter
from pipeline.ingest.close_actions import run_close_dispatch
from pipeline.ingest.decision_index import (
    DecisionIndexError,
    build_closed_run,
    build_index,
    build_scrape_results,
    build_triage_report,
    index_key,
    parse_index,
    parse_triage_report,
    scrape_results_key,
    serialize_index,
    serialize_scrape_results,
    serialize_triage_report,
    triage_report_key,
    validate_exact_cover,
)
from pipeline.ingest.headline_triage import TriageError, validate_triage
from pipeline.ingest.scraper import scrape_survivors
from pipeline.ingest.triage_actions import (
    LocalDirectoryStore,
    run_triage_dispatch,
)
from pipeline.ingest.writer import NullWriter, StoreObjectAbsent

NOW = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
DATE = "2026-12-27"
RUN = "20261227T114500Z-6bbb35e3"
MANIFEST_KEY = "manifests/20261227T114500Z-%s.json" % RUN
BODY = ("<html><body><article>" + "<p>" + "word " * 80
        + "</p></article></body></html>")


def rid(n):
    return "%064x" % n


def chash(n):
    return "sha256:%064x" % (1000 + n)


def manifest(ids):
    return {"sources": [{"source": "s", "record_ids": list(ids)}]}


class PartitionTestCase(unittest.TestCase):
    def test_four_buckets_disjoint_exhaustive(self):
        ids = [rid(i) for i in range(1, 8)]
        report = validate_triage(
            manifest(ids), reject_ids=[rid(1)],
            ranked_pool_ids=[rid(3), rid(2)],
            below_pool_ids=[rid(5), rid(4)],
            already_curated_ids=[rid(6), rid(7)])
        self.assertEqual(report["items_seen"], 7)
        self.assertEqual(report["headline_rejects"], 1)
        self.assertEqual(report["ranked_pool"], 2)
        self.assertEqual(report["not_selected_below_pool"], 2)
        self.assertEqual(report["already_curated"], 2)
        self.assertTrue(report["complete"])

    def test_below_pool_overlap_and_limbo_fail(self):
        ids = [rid(i) for i in range(1, 5)]
        with self.assertRaises(TriageError):
            validate_triage(
                manifest(ids), reject_ids=[rid(1)],
                ranked_pool_ids=[rid(2)],
                below_pool_ids=[rid(2), rid(3), rid(4)])
        with self.assertRaises(TriageError):
            validate_triage(
                manifest(ids), reject_ids=[rid(1)],
                ranked_pool_ids=[rid(2)],
                below_pool_ids=[rid(3)])

    def test_pool_over_24_refused(self):
        ids = [rid(i) for i in range(1, 27)]
        with self.assertRaises(TriageError):
            validate_triage(
                manifest(ids), reject_ids=[],
                ranked_pool_ids=ids[:25],
                below_pool_ids=ids[25:])


class TriageReportV2TestCase(unittest.TestCase):
    def build(self, **over):
        kwargs = dict(
            run_id=RUN, date_str=DATE, manifest_key=MANIFEST_KEY,
            reject_ids=[rid(1)],
            ranked_pool_ids=[rid(3), rid(2)],
            below_pool_ids=[rid(5), rid(4)],
            already_curated_ids=[rid(6)],
            rank_tie_break="headline_merit_then_priors_tiebreak_only")
        kwargs.update(over)
        return build_triage_report(**kwargs)

    def test_v2_rank_preserved_verbatim(self):
        report = self.build()
        self.assertEqual(report["schema"], "triage-report/v9")
        # Rank order, NOT sorted: rid(3) outranks rid(2).
        self.assertEqual(report["ranked_pool_ids"],
                         [rid(3), rid(2)])
        self.assertEqual(report["not_selected_below_pool_ids"],
                         [rid(4), rid(5)])
        self.assertEqual(
            report["rank_tie_break"],
            "headline_merit_then_priors_tiebreak_only")
        self.assertEqual(report["counts"], {
            "items_seen": 6, "headline_rejects": 1,
            "ranked_pool": 2, "survivors": 2,
            "not_selected_below_pool": 2,
            "already_curated": 1, "stale_drop": 0, "failure_decided": 0})
        parsed = parse_triage_report(
            serialize_triage_report(report),
            expected_date=DATE, expected_run_id=RUN)
        self.assertEqual(parsed, report)

    def test_v2_overlap_is_corrupt(self):
        report = self.build()
        report["not_selected_below_pool_ids"] = [rid(2)]
        with self.assertRaises(DecisionIndexError):
            parse_triage_report(report)

    def test_v1_report_still_parses_normalized(self):
        v1 = {
            "schema": "triage-report/v1", "run_id": RUN,
            "date": DATE, "manifest_key": MANIFEST_KEY,
            "reject_ids": [rid(1)], "survivor_ids": [rid(2)],
            "already_curated_ids": [rid(3)],
            "counts": {"items_seen": 3, "headline_rejects": 1,
                       "survivors": 1, "already_curated": 1}}
        parsed = parse_triage_report(json.dumps(v1))
        self.assertEqual(parsed["schema"], "triage-report/v1")
        self.assertEqual(parsed["ranked_pool_ids"], [rid(2)])
        self.assertEqual(parsed["not_selected_below_pool_ids"], [])


class FakeTransport:
    def __init__(self, fail_urls=()):
        self.calls = []
        self.fail_urls = set(fail_urls)

    def get(self, url, headers, timeout):
        self.calls.append(url)
        if url.endswith("/robots.txt"):
            return 404, {}, b""
        if url in self.fail_urls:
            return 403, {}, b"no"
        return 200, {"Content-Type": "text/html"}, BODY.encode()


def pool(n):
    return [{"article_id": rid(i),
             "canonical_url": "https://example.com/%d" % i,
             "outlet_name": "Example"} for i in range(1, n + 1)]


class WaveTestCase(unittest.TestCase):
    def waves(self, survivors, transport=None, writer=None, **kw):
        kwargs = dict(target_scraped=12, tranche_sizes=(10, 7, 7),
                      now=NOW, sleep=lambda s: None)
        kwargs.update(kw)
        return scrape_survivors(
            survivors, transport or FakeTransport(),
            writer=writer or NullWriter(), **kwargs)

    def test_in_tranche_stop_at_target(self):
        report = self.waves(pool(24))
        self.assertEqual(report["scraped"], 12)
        self.assertEqual(report["attempted"], 12)
        self.assertEqual(report["stop_reason"], "target_reached")
        self.assertEqual(report["not_attempted_target_reached"], 12)
        self.assertEqual(report["deferred_cap"], 0)
        self.assertEqual(
            [t["attempted"] for t in report["tranches"]],
            [10, 2, 0])
        self.assertEqual(
            [t["stored"] for t in report["tranches"]], [10, 2, 0])
        self.assertEqual(report["tranches"][1]["fetch_rate"], 1.0)
        self.assertTrue(report["complete"])

    def test_pool_exhausted_with_failures(self):
        transport = FakeTransport(
            fail_urls={"https://example.com/%d" % i
                       for i in range(1, 25)})
        report = self.waves(pool(24), transport=transport)
        self.assertEqual(report["scraped"], 0)
        self.assertEqual(report["failed"], 24)
        self.assertEqual(report["stop_reason"], "pool_exhausted")
        self.assertEqual(
            [t["attempted"] for t in report["tranches"]],
            [10, 7, 7])
        self.assertEqual(report["tranches"][0]["fetch_rate"], 0.0)

    def test_deferred_cap_distinguished(self):
        caps = CapCounter()
        caps.reserve(class_a=97, put=77)  # budget = 3 bodies
        writer = NullWriter(caps=caps)
        report = self.waves(pool(24), writer=writer)
        self.assertEqual(report["scraped"], 3)
        self.assertEqual(report["stop_reason"], "deferred_cap")
        self.assertEqual(report["deferred_cap"], 21)
        self.assertEqual(report["not_attempted_target_reached"], 0)

    def test_time_budget_distinguished(self):
        ticks = iter([0.0] + [1000.0] * 50)
        report = self.waves(
            pool(24), time_budget_seconds=60,
            clock=lambda: next(ticks))
        self.assertEqual(report["stop_reason"], "time_budget")
        self.assertGreater(report["not_attempted_time_budget"], 0)
        self.assertEqual(report["deferred_cap"], 0)


class DispatchTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ids = [rid(i) for i in range(1, 31)]
        manifest_obj = {
            "run_id": "run-1", "outcome": "success",
            "started_at": DATE + "T11:00:00Z",
            "sources": [{"source": "s", "record_ids": self.ids}],
            "objects": [{
                "key": "normalized/%s/run-1/batch-0001.json" % DATE,
                "layer": "normalized", "records": len(self.ids)}]}
        files = {
            "manifests/20261227T110000Z-run-1.json": manifest_obj,
            "normalized/%s/run-1/batch-0001.json" % DATE: {
                "records": [{
                    "record_id": i,
                    "canonical_url": "https://example.com/%s" % i,
                    "title": "H %s" % i,
                    "published_at_raw": "Sun, 27 Dec 2026",
                    "provenance": {"outlet_name": "Example"},
                } for i in self.ids]}}
        for key, payload in files.items():
            path = os.path.join(self.tmp.name, key)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(payload, fh)
        self.store = LocalDirectoryStore(self.tmp.name)
        self.transport = FakeTransport()

    def test_dispatch_below_pool_unscraped_and_yield(self):
        report = run_triage_dispatch(
            self.store, self.transport, run_id="run-1",
            date_str=DATE, reject_ids=[rid(1)],
            ranked_pool_ids=[rid(i) for i in range(2, 26)],
            below_pool_ids=[rid(i) for i in range(26, 30)],
            already_curated_ids=[rid(30)],
            rank_tie_break="merit_then_priors_tiebreak_only",
            prior_undecided_ids=[rid(26), rid(2), rid(99)],
            audit_sample_size=2, now=NOW)
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(report["scrape"]["scraped"], 12)
        self.assertEqual(report["scrape"]["stop_reason"],
                         "target_reached")
        # Below-pool never fetched, never in reject log stats.
        fetched = " ".join(self.transport.calls)
        for i in range(26, 30):
            self.assertNotIn(rid(i), fetched)
        self.assertEqual(report["reject_log_lines"], 1)
        self.assertEqual(
            report["triage_report"]["schema"], "triage-report/v9")
        self.assertEqual(
            report["false_negative_sampling"]["denominators"],
            {"headline_rejects": 1,
             "not_selected_below_pool": 4})
        self.assertEqual(
            len(report["audit_sample_below_pool_ids"]), 2)
        self.assertEqual(report["resurface_count"], 2)
        self.assertEqual(report["yield"]["fetchable_bodies"], 12)
        self.assertEqual(
            report["yield"]["fetchable_per_100_headlines"], 40.0)
        self.assertFalse(report["yield"]["pool_exhausted"])
        self.assertTrue(report["yield"]["target_reached"])


class CloseCoverTestCase(unittest.TestCase):
    def test_cover_below_and_undecided_not_indexed(self):
        pairs = [(rid(i), chash(i)) for i in range(1, 9)]
        entry = build_closed_run(
            run_id=RUN, manifest_key=MANIFEST_KEY,
            manifest_records=pairs,
            headline_reject_ids=[rid(1)],
            brief_ids=[rid(2)], body_reject_ids=[rid(3)],
            already_curated_ids=[rid(8)],
            ranked_pool_ids=[rid(2), rid(3), rid(4), rid(5)],
            below_pool_ids=[rid(6), rid(7)], date_str=DATE)
        indexed = {e[0] for e in entry["entries"]}
        self.assertEqual(indexed, {rid(1), rid(2), rid(3)})
        self.assertEqual(entry["below_pool_count"], 2)
        self.assertEqual(entry["pool_undecided_count"], 2)
        self.assertEqual(
            len(entry["entries"]) + entry["already_curated_count"]
            + entry["below_pool_count"]
            + entry["pool_undecided_count"], 8)

    def test_brief_outside_pool_fails_id_level(self):
        # Count-equal swap: brief names a below-pool ID while a
        # pool ID goes undecided -- counts foot, IDs do not.
        with self.assertRaises(DecisionIndexError):
            validate_exact_cover(
                manifest_record_ids=[rid(i) for i in range(1, 6)],
                headline_reject_ids=[rid(1)],
                brief_ids=[rid(4)], body_reject_ids=[],
                already_curated_ids=[],
                ranked_pool_ids=[rid(2), rid(3)],
                below_pool_ids=[rid(4), rid(5)])

    def test_old_index_run_without_new_counts_parses(self):
        entry = build_closed_run(
            run_id=RUN, manifest_key=MANIFEST_KEY,
            manifest_records=[(rid(1), chash(1))],
            headline_reject_ids=[rid(1)], brief_ids=[],
            body_reject_ids=[], already_curated_ids=[],
            date_str=DATE)
        index = build_index(
            date_str=DATE, generated_at="2026-12-27T12:00:00Z",
            runs=[entry])
        raw = json.loads(serialize_index(index))
        del raw["runs"][0]["below_pool_count"]
        del raw["runs"][0]["pool_undecided_count"]
        parsed = parse_index(json.dumps(raw), expected_date=DATE)
        self.assertEqual(parsed["runs"][0]["below_pool_count"], 0)



def scrape_results_object(pool_ids, *, version=0,
                          report_key=None):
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
                    "fetched_at": "2026-12-27T11:00:00Z",
                    "extractor": "test",
                    "extracted_chars": 500,
                } for rank, article_id in enumerate(
                    pool_ids, start=1)]}))

class FakeStore:
    def __init__(self, objects):
        self.objects = dict(objects)

    def list_page(self, prefix, continuation_token=None):
        keys = sorted(k for k in self.objects
                      if k.startswith(prefix))
        return {"objects": [
            {"key": k, "size": len(self.objects[k]),
             "last_modified": NOW - timedelta(minutes=10)}
            for k in keys], "continuation_token": None}

    def get_object(self, key):
        if key not in self.objects:
            raise StoreObjectAbsent(key)
        return self.objects[key]


class CloseDispatchTestCase(unittest.TestCase):
    def seed(self, *, with_index=False, other_folder=False):
        objects = {
            MANIFEST_KEY: json.dumps({
                "run_id": RUN, "outcome": "success",
                "started_at": "2026-12-27T11:45:00Z",
                "sources": [{
                    "source": "s",
                    "record_ids": [rid(i) for i in range(1, 9)],
                    "content_hashes": [chash(i)
                                       for i in range(1, 9)]}],
            }).encode(),
            triage_report_key(DATE, RUN):
                serialize_triage_report(build_triage_report(
                    run_id=RUN, date_str=DATE,
                    manifest_key=MANIFEST_KEY,
                    reject_ids=[rid(1)],
                    ranked_pool_ids=[rid(2), rid(3), rid(4)],
                    below_pool_ids=[rid(5), rid(6)],
                    already_curated_ids=[rid(7), rid(8)],
                    rank_tie_break="merit")),
            scrape_results_key(DATE, RUN):
                scrape_results_object(
                    [rid(2), rid(3), rid(4)]),
        }
        folder = "curated/%s/%s" % (DATE, RUN)
        objects[folder + "/rejected/rejects-headline.txt"] = (
            "%s | H | O | 2026-12-27 | REJECT-HEADLINE\n"
            % rid(1)).encode()
        objects[folder + "/accepted/%s.txt" % rid(2)] = b"brief"
        objects[folder + "/rejected/%s.reject.txt" % rid(3)] = \
            b"reject"
        if other_folder:
            other = "20261227T113000Z-aaaa1111"
            objects["curated/%s/%s/rejected/rejects-headline.txt"
                    % (DATE, other)] = b""
        if with_index:
            objects[index_key(DATE)] = serialize_index(build_index(
                date_str=DATE,
                generated_at="2026-12-27T11:00:00Z", runs=[]))
        return FakeStore(objects)

    def test_close_v2_cover_and_yield(self):
        report = run_close_dispatch(
            self.seed(), writer=NullWriter(), run_id=RUN,
            date_str=DATE, dry_run=True, now=NOW)
        self.assertEqual(report["below_pool_count"], 2)
        self.assertEqual(report["pool_undecided_count"], 1)
        self.assertEqual(report["entries"], 3)
        self.assertEqual(
            report["yield"]["briefs_per_100_headlines"], 12.5)
        self.assertEqual(
            report["false_negative_sampling"]["denominators"],
            {"headline_rejects": 1,
             "not_selected_below_pool": 2})

    def test_pending_other_runs_existing_index_branch(self):
        # Data #329 nit 1: populated in both branches.
        report = run_close_dispatch(
            self.seed(with_index=True, other_folder=True),
            writer=NullWriter(), run_id=RUN, date_str=DATE,
            dry_run=True, now=NOW)
        self.assertEqual(report["pending_other_runs"],
                         ["20261227T113000Z-aaaa1111"])


if __name__ == "__main__":
    unittest.main()
