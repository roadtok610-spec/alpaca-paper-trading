"""Canonical-URL validation flag tests (log-only).

Primary ruling #pipeline ts 1798761986.024289 (Dec 31, 2026):
canonical-URL validation first, log-only, no reject-behaviour
change; Data sole review, QA second-check. QA audit
ts 1798751424.123349: 5/63 accepts carried wrong/generic
canonical URLs (all aggregator feed; e.g. a wire newsroom
homepage), briefs copying them unchecked. The flag is
deterministic URL-shape only -- it cannot prove a URL is the
wrong article, so it names the shapes that are provably not
an article page and leaves judgement to Data. Offline only.
"""
import json
import unittest

from pipeline.ingest.decision_index import (
    CANONICAL_URL_VALIDATION_VERSION,
    DecisionIndexError,
    build_triage_report,
    derive_canonical_url_flags,
    parse_triage_report,
    serialize_triage_report,
)

DATE = "2026-12-31"
RUN = "20261231T233100Z-510bdb35"
MANIFEST_KEY = "manifests/20261231T233100Z-%s.json" % RUN


def rid(n):
    return "%064x" % n


def record(record_id, canonical_url, outlet_url="",
           source="alpaca-news"):
    return {
        "record_id": record_id,
        "source": source,
        "canonical_url": canonical_url,
        "title": "Headline %s" % record_id,
        "provenance": {
            "outlet_name": "Wire",
            "outlet_url": outlet_url,
        },
    }


class DeriveFlagsTestCase(unittest.TestCase):
    def test_generic_shapes_flagged_article_urls_not(self):
        pool = [rid(i) for i in range(1, 9)]
        below = [rid(30)]
        records = {
            # Wire newsroom homepage (QA audit live example).
            rid(1): record(rid(1),
                           "https://www.businesswire.com/newsroom"),
            # Article page: not flagged.
            rid(2): record(
                rid(2),
                "https://www.businesswire.com/news/home/"
                "20261231000001/en/Acme-Reports"),
            # Google News token URL: not a publisher page.
            rid(3): record(
                rid(3),
                "https://news.google.com/rss/articles/CBMiX",
                source="google-news"),
            # Missing / malformed.
            rid(4): record(rid(4), ""),
            rid(5): record(rid(5), "not-a-url"),
            # Canonical is the outlet homepage itself.
            rid(6): record(rid(6), "https://example.com/",
                           outlet_url="https://example.com"),
            # EDGAR filing-index URL is legitimate (QA audit).
            rid(7): record(
                rid(7),
                "https://www.sec.gov/Archives/edgar/data/123/"
                "0001/0001-index.htm",
                source="edgar"),
            # Root path with an article query is not generic.
            rid(8): record(rid(8),
                           "https://example.com/?p=12345"),
            rid(30): record(rid(30), "https://example.com/news"),
        }
        flags = derive_canonical_url_flags(records, pool, below)
        by_id = {f["record_id"]: f for f in flags}
        self.assertEqual(
            [f["record_id"] for f in flags],
            [rid(1), rid(3), rid(4), rid(5), rid(6), rid(30)])
        self.assertEqual(by_id[rid(1)]["reason"],
                         "generic_landing_url")
        self.assertEqual(by_id[rid(1)]["canonical_url_host"],
                         "www.businesswire.com")
        self.assertEqual(by_id[rid(1)]["source_family"],
                         "alpaca-news")
        self.assertEqual(by_id[rid(1)]["pool_rank"], 1)
        self.assertEqual(by_id[rid(3)]["reason"],
                         "aggregator_token_url")
        self.assertEqual(by_id[rid(4)]["reason"],
                         "missing_canonical_url")
        self.assertIsNone(by_id[rid(4)]["canonical_url_host"])
        self.assertEqual(by_id[rid(5)]["reason"],
                         "malformed_canonical_url")
        self.assertEqual(by_id[rid(6)]["reason"],
                         "outlet_homepage_url")
        self.assertEqual(by_id[rid(30)]["bucket"],
                         "not_selected_below_pool")
        self.assertIsNone(by_id[rid(30)]["pool_rank"])

    def test_shared_canonical_across_records_flagged(self):
        # Two distinct records carrying one canonical URL: at
        # most one of them is that article.
        pool = [rid(1), rid(2), rid(3)]
        records = {
            rid(1): record(rid(1),
                           "https://example.com/markets/index"),
            rid(2): record(rid(2),
                           "https://example.com/markets/index"),
            rid(3): record(rid(3),
                           "https://example.com/acme-story"),
        }
        flags = derive_canonical_url_flags(records, pool, [])
        self.assertEqual(
            [(f["record_id"], f["reason"]) for f in flags],
            [(rid(1), "shared_canonical_url"),
             (rid(2), "shared_canonical_url")])

    def test_bare_question_mark_is_not_a_query(self):
        # Data nit on #414 (APPROVE WITH NITS @b1f78f2), bound
        # as follow-up by Primary ts 1798769158.264909: a bare
        # "?" carries no article identity, so /news? is still a
        # generic landing; /news?p=1 keeps the query exemption.
        pool = [rid(1), rid(2)]
        records = {
            rid(1): record(rid(1), "https://example.com/news?"),
            rid(2): record(rid(2),
                           "https://example.com/news?p=1"),
        }
        flags = derive_canonical_url_flags(records, pool, [])
        self.assertEqual(
            [(f["record_id"], f["reason"]) for f in flags],
            [(rid(1), "generic_landing_url")])

    def test_below_pool_flags_sorted_bucket_order(self):
        # Cycle 33 (Jan 1): triage failed closed 4x because
        # derive emitted below-pool flags in submitted order
        # while build_triage_report sorts non-pool buckets by
        # record_id (_check_id_bucket) and the validator pins
        # flag order to that sorted bucket. Submitted order
        # must not matter: flags come out pool rank order,
        # then below-pool in sorted record_id order, and the
        # report builds without the operator pre-sorting
        # below_pool_ids.
        pool = [rid(1)]
        below = [rid(32), rid(10), rid(24), rid(6)]
        records = {
            rid(1): record(rid(1), "https://example.com/news"),
        }
        for r in below:
            records[r] = record(r, "https://example.com/news")
        flags = derive_canonical_url_flags(records, pool, below)
        self.assertEqual(
            [f["record_id"] for f in flags],
            [rid(1), rid(6), rid(10), rid(24), rid(32)])
        report = build_triage_report(
            run_id=RUN, date_str=DATE,
            manifest_key=MANIFEST_KEY,
            reject_ids=[rid(9)],
            ranked_pool_ids=pool,
            below_pool_ids=below,
            rank_tie_break="merit_only",
            canonical_url_flags=flags)
        self.assertEqual(
            report["not_selected_below_pool_ids"],
            [rid(6), rid(10), rid(24), rid(32)])
        self.assertEqual(report["canonical_url_flags"], flags)

    def test_missing_record_is_missing_canonical(self):
        flags = derive_canonical_url_flags({}, [rid(1)], [])
        self.assertEqual(len(flags), 1)
        self.assertEqual(flags[0]["reason"],
                         "missing_canonical_url")
        self.assertIsNone(flags[0]["source_family"])


class ReportSchemaTestCase(unittest.TestCase):
    def build(self, **over):
        kwargs = dict(
            run_id=RUN, date_str=DATE,
            manifest_key=MANIFEST_KEY,
            reject_ids=[rid(9)],
            ranked_pool_ids=[rid(1), rid(2)],
            below_pool_ids=[rid(30)],
            rank_tie_break="merit_only",
            canonical_url_flags=[{
                "record_id": rid(2),
                "bucket": "ranked_pool",
                "pool_rank": 2,
                "reason": "generic_landing_url",
                "canonical_url_host": "www.businesswire.com",
                "source_family": "alpaca-news",
            }])
        kwargs.update(over)
        return build_triage_report(**kwargs)

    def test_v6_round_trip(self):
        report = self.build()
        self.assertEqual(report["schema"], "triage-report/v9")
        self.assertEqual(
            report["canonical_url_validation_version"],
            CANONICAL_URL_VALIDATION_VERSION)
        parsed = parse_triage_report(
            serialize_triage_report(report),
            expected_date=DATE, expected_run_id=RUN)
        self.assertEqual(parsed["canonical_url_flags"],
                         report["canonical_url_flags"])

    def test_flag_must_foot_to_buckets(self):
        bad = [{
            "record_id": rid(2), "bucket": "ranked_pool",
            "pool_rank": 1, "reason": "generic_landing_url",
            "canonical_url_host": "example.com",
            "source_family": "alpaca-news",
        }]
        with self.assertRaises(DecisionIndexError):
            self.build(canonical_url_flags=bad)
        bad[0]["pool_rank"] = 2
        bad[0]["reason"] = "looks_wrong_to_me"
        with self.assertRaises(DecisionIndexError):
            self.build(canonical_url_flags=bad)

    def test_legacy_v5_named_not_upgraded(self):
        report = self.build()
        stored = json.loads(serialize_triage_report(report))
        del stored["stale_drop_ids"]
        del stored["edgar_selection"]
        del stored["failure_decided_ids"]
        del stored["edgar_outcomes"]
        del stored["counts"]["stale_drop"]
        del stored["counts"]["failure_decided"]
        stored["schema"] = "triage-report/v5"
        del stored["canonical_url_validation_version"]
        del stored["canonical_url_flags"]
        del stored["event_candidates"]
        del stored["event_candidate_summary"]
        parsed = parse_triage_report(
            json.dumps(stored).encode("utf-8"),
            expected_date=DATE, expected_run_id=RUN)
        self.assertEqual(parsed["schema"], "triage-report/v5")
        self.assertEqual(
            parsed["canonical_url_validation_version"],
            "not_recorded_legacy_schema")
        self.assertEqual(parsed["canonical_url_flags"], [])


if __name__ == "__main__":
    unittest.main()
