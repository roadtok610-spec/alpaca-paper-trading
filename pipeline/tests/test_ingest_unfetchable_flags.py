"""Mechanical proven-unfetchable-domain flag tests.

Primary assignment #curation ts 1798747578.422909, Data
acceptance ts 1798746335.474579: triage-report/v5 flags every
proven-unfetchable-domain item wherever it lands (ranked pool
incl. remainder, or below-pool) with domain-list version,
pool rank, and rank before/after the tie-break prior, so
carry tracking fires from the artifact instead of memory
(the cycle-13 copper-Reuters miss). Offline only.
"""
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone

from pipeline.ingest.decision_index import (
    UNFETCHABLE_DOMAIN_LIST_VERSION,
    DecisionIndexError,
    build_triage_report,
    derive_unfetchable_domain_flags,
    parse_triage_report,
    serialize_triage_report,
)
from pipeline.ingest.triage_actions import (
    LocalDirectoryStore,
    TriageActionsError,
    run_triage_dispatch,
)
from pipeline.ingest.writer import NullWriter

DATE = "2026-12-31"
RUN = "20261231T193100Z-510bdb35"
MANIFEST_KEY = "manifests/20261231T193100Z-%s.json" % RUN
NOW = datetime(2026, 12, 31, 20, 0, tzinfo=timezone.utc)


def rid(n):
    return "%064x" % n


def record(record_id, canonical_url, outlet_url=""):
    return {
        "record_id": record_id,
        "canonical_url": canonical_url,
        "title": "Headline %s" % record_id,
        "published_at_raw": "Thu, 31 Dec 2026 19:00:00 GMT",
        "provenance": {
            "outlet_name": "Wire",
            "outlet_url": outlet_url,
        },
    }


class DeriveFlagsTestCase(unittest.TestCase):
    def test_pool_remainder_and_below_pool_flagged(self):
        # Rank 12 in the pool is remainder territory (fetch
        # target 12, waves stop in-tranche): the exact
        # cycle-13/14 copper-Reuters landing spot.
        pool = [rid(i) for i in range(1, 25)]
        below = [rid(30), rid(31)]
        records = {r: record(r, "https://example.com/%s" % r)
                   for r in pool + below}
        records[rid(12)] = record(
            rid(12), "https://www.reuters.com/markets/copper")
        records[rid(30)] = record(
            rid(30), "https://news.google.com/rss/articles/x",
            outlet_url="https://www.reuters.com")
        pre = list(pool)
        pre.remove(rid(12))
        pre.insert(4, rid(12))  # before-rank 5, after-rank 12
        flags = derive_unfetchable_domain_flags(
            records, pool, below, pre)
        self.assertEqual(len(flags), 2)
        self.assertEqual(flags[0], {
            "record_id": rid(12),
            "domain": "reuters.com",
            "matched_by": "canonical_url_host",
            "bucket": "ranked_pool",
            "pool_rank": 12,
            "rank_before_tie_break": 5,
            "rank_after_tie_break": 12,
        })
        self.assertEqual(flags[1]["record_id"], rid(30))
        self.assertEqual(flags[1]["matched_by"],
                         "outlet_url_host")
        self.assertEqual(flags[1]["bucket"],
                         "not_selected_below_pool")
        self.assertIsNone(flags[1]["pool_rank"])
        self.assertIsNone(flags[1]["rank_before_tie_break"])
        self.assertIsNone(flags[1]["rank_after_tie_break"])

    def test_below_pool_flags_sorted_bucket_order(self):
        # Same ordering contract as canonical_url_flags
        # (cycle 33): below-pool flags in sorted record_id
        # bucket order regardless of submitted order, so
        # build_triage_report never fails closed on an
        # unsorted below_pool submission.
        pool = [rid(1)]
        below = [rid(32), rid(10), rid(24)]
        records = {rid(1): record(
            rid(1), "https://example.com/one")}
        for r in below:
            records[r] = record(
                r, "https://www.reuters.com/markets/%s" % r)
        flags = derive_unfetchable_domain_flags(
            records, pool, below, list(pool))
        self.assertEqual(
            [f["record_id"] for f in flags],
            [rid(10), rid(24), rid(32)])
        report = build_triage_report(
            run_id=RUN, date_str=DATE,
            manifest_key=MANIFEST_KEY,
            reject_ids=[rid(9)],
            ranked_pool_ids=pool,
            below_pool_ids=below,
            rank_tie_break="merit_only",
            unfetchable_domain_flags=flags)
        self.assertEqual(
            report["unfetchable_domain_flags"], flags)

    def test_publisher_domain_only_no_lookalikes(self):
        pool = [rid(1), rid(2), rid(3), rid(4)]
        records = {
            rid(1): record(rid(1),
                           "https://evilreuters.com/x"),
            rid(2): record(
                rid(2), "https://reuters.com.evil.example/x"),
            rid(3): record(
                rid(3), "https://finnhub.io/api/news?id=1"),
            rid(4): record(
                rid(4), "https://uk.reuters.com/world/x"),
        }
        flags = derive_unfetchable_domain_flags(
            records, pool, [], list(pool))
        self.assertEqual(
            [f["record_id"] for f in flags], [rid(4)])


class ReportSchemaTestCase(unittest.TestCase):
    def build(self, **over):
        pool = [rid(1), rid(2)]
        kwargs = dict(
            run_id=RUN, date_str=DATE,
            manifest_key=MANIFEST_KEY,
            reject_ids=[rid(9)],
            ranked_pool_ids=pool,
            below_pool_ids=[rid(30)],
            rank_tie_break="merit_then_unfetchable_tiebreak",
            unfetchable_domain_flags=[{
                "record_id": rid(2),
                "domain": "reuters.com",
                "matched_by": "canonical_url_host",
                "bucket": "ranked_pool",
                "pool_rank": 2,
                "rank_before_tie_break": 1,
                "rank_after_tie_break": 2,
            }],
            pre_tie_break_ranked_pool_ids=[rid(2), rid(1)])
        kwargs.update(over)
        return build_triage_report(**kwargs)

    def test_v5_round_trip(self):
        report = self.build()
        self.assertEqual(report["schema"],
                         "triage-report/v9")
        self.assertEqual(
            report["unfetchable_domain_list_version"],
            UNFETCHABLE_DOMAIN_LIST_VERSION)
        parsed = parse_triage_report(
            serialize_triage_report(report),
            expected_date=DATE, expected_run_id=RUN)
        self.assertEqual(parsed, report)

    def test_pool_flag_without_pre_prior_order_refused(self):
        with self.assertRaises(DecisionIndexError):
            self.build(pre_tie_break_ranked_pool_ids=None)

    def test_pre_prior_order_must_be_same_pool_set(self):
        with self.assertRaises(DecisionIndexError):
            self.build(pre_tie_break_ranked_pool_ids=[
                rid(2), rid(3)])

    def test_tampered_before_rank_is_corrupt(self):
        stored = json.loads(
            serialize_triage_report(self.build()))
        stored["unfetchable_domain_flags"][0][
            "rank_before_tie_break"] = 2
        with self.assertRaises(DecisionIndexError):
            parse_triage_report(stored)

    def test_legacy_v4_parses_named_not_recorded(self):
        stored = json.loads(
            serialize_triage_report(self.build()))
        for key in ("unfetchable_domain_list_version",
                    "unfetchable_domain_flags",
                    "pre_tie_break_ranked_pool_ids",
                    "canonical_url_validation_version",
                    "canonical_url_flags",
                    "event_candidates",
                    "event_candidate_summary"):
            del stored[key]
        del stored["stale_drop_ids"]
        del stored["edgar_selection"]
        del stored["failure_decided_ids"]
        del stored["edgar_outcomes"]
        del stored["counts"]["stale_drop"]
        del stored["counts"]["failure_decided"]
        stored["schema"] = "triage-report/v4"
        parsed = parse_triage_report(stored)
        self.assertEqual(parsed["schema"],
                         "triage-report/v4")
        self.assertEqual(
            parsed["unfetchable_domain_list_version"],
            "not_recorded_legacy_schema")
        self.assertEqual(
            parsed["unfetchable_domain_flags"], [])
        self.assertIsNone(
            parsed["pre_tie_break_ranked_pool_ids"])
        reserialized = json.loads(
            serialize_triage_report(parsed))
        self.assertEqual(reserialized["schema"],
                         "triage-report/v4")
        self.assertNotIn("unfetchable_domain_flags",
                         reserialized)


class DispatchTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.pool = [rid(1), rid(2)]
        records = [
            record(rid(9), "https://example.com/reject"),
            record(rid(1), "https://example.com/one"),
            record(rid(2),
                   "https://www.reuters.com/markets/copper"),
        ]
        manifest = {
            "run_id": "run-1",
            "outcome": "success",
            "started_at": "2026-12-31T19:31:00Z",
            "sources": [{
                "source": "finnhub-general",
                "record_ids": [rid(9), rid(1), rid(2)],
            }],
            "objects": [{
                "key": "normalized/2026-12-31/run-1/"
                       "batch-0001.json",
                "layer": "normalized", "records": 3,
            }],
        }
        files = {
            "manifests/20261231T193100Z-run-1.json": manifest,
            "normalized/2026-12-31/run-1/batch-0001.json": {
                "records": records},
        }
        for key, payload in files.items():
            path = os.path.join(self.tmp.name, key)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(payload, fh)
        self.store = LocalDirectoryStore(self.tmp.name)

    class Transport:
        def __init__(self):
            self.calls = []

        def get(self, url, headers, timeout):
            self.calls.append(url)
            if url.endswith("/robots.txt"):
                return 404, {}, b""
            body = ("<html><body><article>"
                    + "<p>" + "word " * 80
                    + "</p></article></body></html>")
            return 200, {"Content-Type": "text/html"}, \
                body.encode("utf-8")

    def dispatch(self, **over):
        kwargs = dict(
            run_id="run-1", date_str=DATE,
            reject_ids=[rid(9)],
            ranked_pool_ids=list(self.pool),
            rank_tie_break="merit_then_unfetchable_tiebreak",
            now=NOW)
        kwargs.update(over)
        return run_triage_dispatch(
            self.store, self.Transport(), **kwargs)

    def test_flagged_pool_without_pre_prior_fails_closed(self):
        writer = NullWriter()
        with self.assertRaises(TriageActionsError) as ctx:
            self.dispatch(writer=writer)
        self.assertEqual(
            ctx.exception.reason,
            "rank_before_tie_break_required")
        self.assertEqual(writer.would_be, [])

    def test_flagged_pool_with_pre_prior_logs_ranks(self):
        report = self.dispatch(
            pre_tie_break_ranked_pool_ids=[rid(2), rid(1)])
        self.assertEqual(report["outcome"], "success")
        flags = report["unfetchable_domain_flags"]
        self.assertEqual(len(flags), 1)
        self.assertEqual(flags[0]["pool_rank"], 2)
        self.assertEqual(flags[0]["rank_before_tie_break"], 1)
        self.assertEqual(flags[0]["rank_after_tie_break"], 2)
        self.assertEqual(
            report["triage_report"]["schema"],
            "triage-report/v9")
        self.assertEqual(
            report["triage_report"][
                "pre_tie_break_ranked_pool_ids"],
            [rid(2), rid(1)])

    def test_pre_prior_mismatch_named(self):
        with self.assertRaises(TriageActionsError) as ctx:
            self.dispatch(
                pre_tie_break_ranked_pool_ids=[rid(2), rid(3)])
        self.assertEqual(ctx.exception.reason,
                         "pre_tie_break_pool_mismatch")


if __name__ == "__main__":
    unittest.main()
