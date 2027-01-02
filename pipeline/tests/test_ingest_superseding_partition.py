"""Superseding partition reader support (Dec 27, 2026 repair).

Two curation passes over one manifest landed valid decisions
outside the persisted pass-1 partition (run
20261227T171106Z-395da5ab; classification #pipeline
ts 1798597804.957399, Data pins ts 1798598783.906209, QA
concur ts 1798599469.903259). Repair shape: versioned
superseding triage report + headline log beside the
preserved originals; every reader (backfill, close, dedupe)
selects the highest version deterministically, requires the
full 0..n chain, and requires report/log versions to pair.
Dormant: this slice lands no objects; landing the Dec 27
superseding pair + backfill needs a Ben-authorized window.
"""
import json
import unittest
from datetime import datetime, timedelta, timezone

from pipeline.ingest.backfill_actions import (
    BackfillActionsError,
    run_backfill_dispatch,
)
from pipeline.ingest.close_actions import run_close_dispatch
from pipeline.ingest.cross_tick_dedupe import (
    DedupeError,
    classify_curated_key,
    select_headline_log,
    superseding_headline_log_name,
)
from pipeline.ingest.decision_index import (
    DecisionIndexError,
    build_scrape_results,
    build_triage_report,
    parse_triage_report_key,
    select_triage_report_key,
    scrape_results_key,
    serialize_scrape_results,
    serialize_triage_report,
    superseding_triage_report_key,
    triage_report_key,
)
from pipeline.ingest.caps import CapCounter
from pipeline.ingest.dedupe_actions import (
    DedupeActionsError,
    _headline_reject_ids,
)
from pipeline.ingest.writer import NullWriter, StoreObjectAbsent

DATE = "2026-12-27"
NOW = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)
RUN = "20261227T171106Z-395da5ab"
MANIFEST_KEY = "manifests/20261227T171106Z-%s.json" % RUN


def rid(n):
    return "%064x" % n


def chash(n):
    return "sha256:%064x" % (1000 + n)


class FakeStore:
    def __init__(self, objects):
        self.objects = dict(objects)

    def list_page(self, prefix, continuation_token=None):
        keys = sorted(k for k in self.objects
                      if k.startswith(prefix))
        return {"objects": [
            {"key": k, "size": len(self.objects[k]),
             "last_modified": NOW - timedelta(days=2)}
            for k in keys], "continuation_token": None}

    def get_object(self, key):
        if key not in self.objects:
            raise StoreObjectAbsent(key)
        return self.objects[key]


def log_body(ids):
    return "".join(
        "%s | Headline %d | Outlet | 2026-12-27T08:00:00Z | "
        "REJECT-HEADLINE\n" % (rid(i), i) for i in ids).encode()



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
                    "fetched_at": "2026-12-27T17:00:00Z",
                    "extractor": "test",
                    "extracted_chars": 500,
                } for rank, article_id in enumerate(
                    pool_ids, start=1)]}))

def two_pass_objects(*, superseding=True, log_version=1,
                     report_version=1):
    """Scaled Dec 27 shape: manifest 1..6.

    Pass 1 partition: headline {1,2,3}, pool {4}, already
    {5,6}; decision: body-reject 4. Retry pass decided 2
    (brief) -- outside the pass-1 pool, inside its headline
    bucket. Superseding partition: headline {1,3}, pool
    {2,4} both decided, already {5,6} -- exact cover.
    """
    objects = {MANIFEST_KEY: json.dumps({
        "run_id": RUN, "outcome": "success",
        "started_at": "2026-12-27T17:11:06Z",
        "sources": [{"source": "google-news-earnings-guidance",
                     "record_ids": [rid(i) for i in range(1, 7)],
                     "content_hashes": [chash(i)
                                        for i in range(1, 7)]}],
    }).encode()}
    objects[triage_report_key(DATE, RUN)] = serialize_triage_report(
        build_triage_report(
            run_id=RUN, date_str=DATE, manifest_key=MANIFEST_KEY,
            reject_ids=[rid(i) for i in (1, 2, 3)],
            ranked_pool_ids=[rid(4)],
            already_curated_ids=[rid(5), rid(6)],
            rank_tie_break="headline_merit_only"))
    objects[scrape_results_key(DATE, RUN)] = \
        scrape_results_object([rid(4)])
    folder = "curated/%s/%s" % (DATE, RUN)
    objects[folder + "/rejected/rejects-headline.txt"] = \
        log_body((1, 2, 3))
    objects["%s/rejected/%s.reject.txt" % (folder, rid(4))] = \
        b"reject"
    objects["%s/accepted/%s.txt" % (folder, rid(2))] = b"brief"
    if superseding:
        objects[superseding_triage_report_key(
            DATE, RUN, report_version)] = serialize_triage_report(
            build_triage_report(
                run_id=RUN, date_str=DATE,
                manifest_key=MANIFEST_KEY,
                reject_ids=[rid(1), rid(3)],
                ranked_pool_ids=[rid(2), rid(4)],
                already_curated_ids=[rid(5), rid(6)],
                rank_tie_break="headline_merit_only",
                partition_version=report_version))
        objects[scrape_results_key(
            DATE, RUN, report_version)] = \
            scrape_results_object(
                [rid(2), rid(4)], version=report_version,
                report_key=superseding_triage_report_key(
                    DATE, RUN, report_version))
        objects["%s/rejected/%s" % (
            folder, superseding_headline_log_name(log_version))] \
            = log_body((1, 3))
    return objects


class SelectionTestCase(unittest.TestCase):
    def test_parse_and_select_highest_with_chain(self):
        keys = [triage_report_key(DATE, RUN),
                superseding_triage_report_key(DATE, RUN, 1),
                superseding_triage_report_key(DATE, RUN, 2)]
        key, version = select_triage_report_key(
            keys, date_str=DATE, run_id=RUN)
        self.assertEqual(version, 2)
        self.assertEqual(key, keys[2])
        self.assertEqual(
            parse_triage_report_key(keys[0], date_str=DATE),
            (RUN, 0))

    def test_gap_in_chain_refused(self):
        keys = [superseding_triage_report_key(DATE, RUN, 1)]
        with self.assertRaises(DecisionIndexError):
            select_triage_report_key(
                keys, date_str=DATE, run_id=RUN)

    def test_malformed_key_refused_not_ignored(self):
        with self.assertRaises(DecisionIndexError):
            parse_triage_report_key(
                "curated-index/triage-reports/%s/%s.superseding-0"
                ".json" % (DATE, RUN), date_str=DATE)

    def test_malformed_superseding_log_name_refused(self):
        # Data nit 2 on #371: malformed superseding log names
        # are refused by classify itself, not indirectly as a
        # brief record with a nonsense article_id.
        folder = "curated/%s/%s/rejected/" % (DATE, RUN)
        for name in ("rejects-headline.superseding-0.txt",
                     "rejects-headline.superseding-x.txt",
                     "rejects-headline.superseding-1.json",
                     "rejects-headline2.txt"):
            with self.assertRaises(DedupeError, msg=name):
                classify_curated_key(folder + name)

    def test_log_classify_and_select(self):
        folder = "curated/%s/%s/rejected/" % (DATE, RUN)
        base = classify_curated_key(
            folder + "rejects-headline.txt")
        sup = classify_curated_key(
            folder + superseding_headline_log_name(1))
        self.assertEqual((base["version"], sup["version"]), (0, 1))
        self.assertIs(select_headline_log([base, sup]), sup)
        with self.assertRaises(DedupeError):
            select_headline_log([sup])


class ReaderTestCase(unittest.TestCase):
    def test_backfill_refuses_two_pass_without_superseding(self):
        store = FakeStore(two_pass_objects(superseding=False))
        with self.assertRaises(BackfillActionsError) as ctx:
            run_backfill_dispatch(
                store, writer=NullWriter(), date_str=DATE,
                dry_run=True, now=NOW)
        self.assertEqual(ctx.exception.reason,
                         "decision_index_backfill_incomplete")

    def test_backfill_exact_covers_with_superseding_pair(self):
        store = FakeStore(two_pass_objects())
        report = run_backfill_dispatch(
            store, writer=NullWriter(), date_str=DATE,
            dry_run=True, now=NOW)
        self.assertEqual(report["outcome"], "created")
        self.assertEqual(report["runs_in_index"], 1)
        self.assertEqual(report["writes_attempted"], 0)

    def test_backfill_refuses_unpaired_versions(self):
        store = FakeStore(two_pass_objects(log_version=2))
        with self.assertRaises(BackfillActionsError) as ctx:
            run_backfill_dispatch(
                store, writer=NullWriter(), date_str=DATE,
                dry_run=True, now=NOW)
        self.assertEqual(ctx.exception.reason,
                         "decision_index_disagreement")

    def test_close_selects_superseding_pair(self):
        store = FakeStore(two_pass_objects())
        report = run_close_dispatch(
            store, writer=NullWriter(), run_id=RUN,
            date_str=DATE, dry_run=True, now=NOW)
        self.assertEqual(report["counts"], {
            "headline_reject": 2, "brief": 1, "body_reject": 1, "stale_drop": 0, "failure_decided": 0})
        self.assertEqual(report["writes_attempted"], 0)


class DedupePairingTestCase(unittest.TestCase):
    """Data nit 1 on #371: dedupe enforces report/log pairing.

    Present-log path must compare the standing log version
    against the standing triage-report version and refuse
    unpaired versions, like backfill/close already do.
    """

    def headline_ids(self, objects, log_version):
        folder_name = "curated/%s/%s/rejected/" % (DATE, RUN)
        log_name = ("rejects-headline.txt" if log_version == 0
                    else superseding_headline_log_name(log_version))
        folder = {"run_id": RUN,
                  "log_key": folder_name + log_name,
                  "log_version": log_version,
                  "layouts": {"split"}}
        counts = {"reject_logs": 0, "triage_reports": 0}
        entries = _headline_reject_ids(
            FakeStore(objects), CapCounter(), DATE, folder,
            counts)
        return [e["record_id"] for e in entries]

    def test_paired_superseding_versions_stand(self):
        self.assertEqual(
            self.headline_ids(two_pass_objects(), 1),
            [rid(1), rid(3)])

    def test_report_v1_log_v0_refused(self):
        with self.assertRaises(DedupeActionsError) as ctx:
            self.headline_ids(two_pass_objects(), 0)
        self.assertEqual(ctx.exception.reason,
                         "decision_index_disagreement")

    def test_log_v1_report_v0_refused(self):
        objects = two_pass_objects(superseding=False)
        folder = "curated/%s/%s/rejected/" % (DATE, RUN)
        objects[folder + superseding_headline_log_name(1)] = \
            log_body((1, 3))
        with self.assertRaises(DedupeActionsError) as ctx:
            self.headline_ids(objects, 1)
        self.assertEqual(ctx.exception.reason,
                         "decision_index_disagreement")


if __name__ == "__main__":
    unittest.main()
