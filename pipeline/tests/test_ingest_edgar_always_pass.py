"""EDGAR always-pass triage (Ben Jan 1, 2027; Primary pins
#pipeline ts 1798841157.180999): cap 5, EX-99.1 > oldest
carry > fresh, stale_drop >3 trading days as its own
decision kind, bounded transport retry, exhibit=unknown
counted. Offline fixtures only."""
import json
import os
import sys
import tempfile
import unittest
from datetime import date, datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest.cross_tick_dedupe import (  # noqa: E402
    parse_headline_reject_log,
)
from pipeline.ingest.decision_index import (  # noqa: E402
    build_closed_run,
    build_triage_report,
    parse_index,
    parse_triage_report,
    serialize_triage_report,
)
from pipeline.ingest.edgar_triage import (  # noqa: E402
    EdgarTriageError,
    edgar_scrape_outcomes,
    enforce_edgar_plan,
    exhibit_tag,
    plan_edgar_cycle,
    trading_days_between,
)
from pipeline.ingest.headline_triage import (  # noqa: E402
    build_headline_reject_log,
)
from pipeline.ingest.triage_actions import (  # noqa: E402
    LocalDirectoryStore,
    TriageActionsError,
    run_triage_dispatch,
)

CYCLE = date(2027, 1, 2)  # Saturday


def rid(n):
    return "%064x" % n


def edgar(n, published, exhibit=None, url=None):
    record = {
        "record_id": rid(n),
        "source": "edgar",
        "title": "8-K - Filer %d (123) (Filer)" % n,
        "canonical_url": url or (
            "https://www.sec.gov/Archives/edgar/data/%d.htm" % n),
        "published_at_raw": published,
        "provenance": {"source_id": "edgar-8k",
                       "outlet_name": "SEC EDGAR"},
    }
    if exhibit is not None:
        record["exhibit_type"] = exhibit
    return record


class PlanTestCase(unittest.TestCase):
    def test_priority_cap_and_unknown_counted(self):
        records = {}
        # 1: fresh EX-99.1; 2: carry unknown; 3-7: fresh
        # unknown/non-exhibit. Cap 5: exhibit, carry, then
        # fresh oldest-first.
        records[rid(1)] = edgar(1, "2027-01-01T10:00:00Z",
                                exhibit="EX-99.1")
        records[rid(2)] = edgar(2, "2026-12-31T10:00:00Z")
        for n in range(3, 8):
            records[rid(n)] = edgar(
                n, "2027-01-01T0%d:00:00Z" % n,
                exhibit="EX-10.1" if n == 3 else None)
        plan = plan_edgar_cycle(
            records, new_ids=list(records), cycle_date=CYCLE,
            carry_ids=[rid(2)])
        self.assertEqual(plan["selected_ids"],
                         [rid(1), rid(2), rid(3), rid(4), rid(5)])
        self.assertEqual(plan["overflow_carry_ids"],
                         [rid(6), rid(7)])
        self.assertEqual(plan["exhibit_counts"],
                         {"ex_99_1": 1, "non_exhibit": 1,
                          "unknown": 5})
        self.assertTrue(plan["carry_known"])

    def test_no_url_shape_guessing(self):
        record = edgar(
            1, "2027-01-01T10:00:00Z",
            url="https://www.sec.gov/x/ex-99.1.htm")
        self.assertEqual(exhibit_tag(record), "unknown")

    def test_stale_drop_over_three_trading_days(self):
        # Filed Mon Dec 28; weekdays after: 29, 30, 31,
        # Jan 1 = 4 trading days by Sat Jan 2 -> stale.
        # Filed Wed Dec 30 -> 2 -> live.
        records = {
            rid(1): edgar(1, "2026-12-28T10:00:00Z",
                          exhibit="EX-99.1"),
            rid(2): edgar(2, "2026-12-30T10:00:00Z"),
        }
        plan = plan_edgar_cycle(
            records, new_ids=list(records), cycle_date=CYCLE,
            carry_ids=[])
        self.assertEqual(plan["stale_drop_ids"], [rid(1)])
        self.assertEqual(plan["selected_ids"], [rid(2)])
        item = [i for i in plan["items"]
                if i["record_id"] == rid(1)][0]
        self.assertEqual(item["age_trading_days"], 4)
        self.assertEqual(item["disposition"], "stale_drop")

    def test_trading_days_weekend_and_holiday_param(self):
        self.assertEqual(trading_days_between(
            date(2027, 1, 1), date(2027, 1, 4)), 1)
        self.assertEqual(trading_days_between(
            date(2026, 12, 31), date(2027, 1, 4),
            holidays=[date(2027, 1, 1)]), 1)
        self.assertEqual(trading_days_between(
            date(2027, 1, 4), date(2027, 1, 1)), 0)

    def test_unparseable_date_never_stale(self):
        records = {rid(1): edgar(1, "not a date")}
        plan = plan_edgar_cycle(
            records, new_ids=[rid(1)], cycle_date=CYCLE)
        self.assertEqual(plan["stale_drop_ids"], [])
        self.assertEqual(plan["selected_ids"], [rid(1)])
        self.assertFalse(plan["carry_known"])

    def test_enforce_reject_forbidden_and_misplaced(self):
        records = {rid(1): edgar(1, "2027-01-01T10:00:00Z")}
        plan = plan_edgar_cycle(
            records, new_ids=[rid(1)], cycle_date=CYCLE,
            carry_ids=[])
        with self.assertRaises(EdgarTriageError) as ctx:
            enforce_edgar_plan(
                plan, reject_ids=[rid(1)], ranked_pool_ids=[],
                below_pool_ids=[])
        self.assertEqual(
            ctx.exception.reason,
            "edgar_headline_reject_forbidden")
        with self.assertRaises(EdgarTriageError) as ctx:
            enforce_edgar_plan(
                plan, reject_ids=[], ranked_pool_ids=[],
                below_pool_ids=[rid(1)])
        self.assertEqual(ctx.exception.reason,
                         "edgar_selection_mismatch")
        enforce_edgar_plan(
            plan, reject_ids=[], ranked_pool_ids=[rid(1)],
            below_pool_ids=[])


class OutcomeTestCase(unittest.TestCase):
    def plan(self):
        records = {rid(n): edgar(n, "2027-01-01T10:00:00Z")
                   for n in (1, 2, 3, 4)}
        return plan_edgar_cycle(
            records, new_ids=list(records), cycle_date=CYCLE,
            carry_ids=[])

    def test_bounded_transport_retry_and_permanent(self):
        outcomes = edgar_scrape_outcomes(
            self.plan(),
            [{"article_id": rid(1), "status": "scraped",
              "reason": None},
             {"article_id": rid(2), "status": "failed",
              "reason": "transport_error"},
             {"article_id": rid(3), "status": "failed",
              "reason": "transport_error"},
             {"article_id": rid(4), "status": "failed",
              "reason": "robots_disallowed"}],
            prior_transport_failure_ids=[rid(3)])
        by_id = {o["record_id"]: o["outcome"]
                 for o in outcomes["outcomes"]}
        self.assertEqual(by_id[rid(1)], "body_stored")
        self.assertEqual(by_id[rid(2)],
                         "transport_failure_carry")
        self.assertEqual(by_id[rid(3)],
                         "transport_failure_decided")
        self.assertEqual(by_id[rid(4)],
                         "permanent_failure_decided")
        self.assertEqual(outcomes["slots_consumed"], 4)
        self.assertEqual(outcomes["carry_ids"], [rid(2)])
        self.assertEqual(
            outcomes["failure_decided_ids"], [rid(3), rid(4)])


class LogAndIndexTestCase(unittest.TestCase):
    def test_stale_drop_log_line_parses_own_kind(self):
        records = [edgar(1, "2026-12-28T10:00:00Z"),
                   {"record_id": rid(2), "title": "News",
                    "published_at_raw": "2027-01-01",
                    "provenance": {"outlet_name": "Wire"}}]
        text = build_headline_reject_log(
            records, [rid(2)], stale_drop_ids=[rid(1)])
        entries = parse_headline_reject_log(
            text, run_id="run-1")
        kinds = {e["record_id"]: e["kind"] for e in entries}
        self.assertEqual(kinds[rid(1)], "stale_drop")
        self.assertEqual(kinds[rid(2)], "headline_reject")

    def test_closed_run_indexes_stale_drop_kind(self):
        pairs = [(rid(1), "sha256:" + "a" * 64),
                 (rid(2), "sha256:" + "b" * 64)]
        run = build_closed_run(
            run_id="abc",
            manifest_key=("manifests/"
                          "20270102T110000Z-abc.json"),
            manifest_records=pairs,
            headline_reject_ids=[], brief_ids=[],
            body_reject_ids=[], already_curated_ids=[],
            ranked_pool_ids=[rid(2)], below_pool_ids=[],
            stale_drop_ids=[rid(1)], date_str="2027-01-02")
        self.assertEqual(run["counts"]["stale_drop"], 1)
        self.assertIn([rid(1), "sha256:" + "a" * 64,
                       "stale_drop"], run["entries"])

    def test_legacy_index_counts_parse_stale_zero(self):
        index = {
            "schema": "decision-index/v1",
            "date": "2027-01-02",
            "generated_at": "2027-01-02T12:00:00Z",
            "runs": [{
                "run_id": "abc",
                "manifest_key": ("manifests/"
                                 "20270102T110000Z-abc.json"),
                "counts": {"headline_reject": 0, "brief": 0,
                           "body_reject": 0},
                "already_curated_count": 0,
                "below_pool_count": 0,
                "pool_undecided_count": 0,
                "entries": [],
            }],
        }
        parsed = parse_index(json.dumps(index),
                             expected_date="2027-01-02")
        self.assertEqual(
            parsed["runs"][0]["counts"]["stale_drop"], 0)

    def test_report_v8_round_trip_and_legacy_named(self):
        report = build_triage_report(
            run_id="abc", date_str="2027-01-02",
            manifest_key="manifests/20270102T110000Z-abc.json",
            reject_ids=[], ranked_pool_ids=[rid(2)],
            below_pool_ids=[], already_curated_ids=[],
            rank_tie_break="headline_merit",
            stale_drop_ids=[rid(1)],
            edgar_selection={
                "rule_version": "edgar-always-pass/v1",
                "cap": 5, "stale_trading_days": 3,
                "carry_known": True, "new_edgar": 2,
                "exhibit_counts": {"ex_99_1": 0,
                                   "non_exhibit": 0,
                                   "unknown": 2},
                "selected_ids": [rid(2)],
                "overflow_carry_ids": [],
                "stale_drop_ids": [rid(1)],
                "items": [
                    {"record_id": rid(1), "exhibit": "unknown",
                     "carry": True,
                     "published_date": "2026-12-28",
                     "age_trading_days": 4,
                     "disposition": "stale_drop"},
                    {"record_id": rid(2), "exhibit": "unknown",
                     "carry": False,
                     "published_date": "2027-01-01",
                     "age_trading_days": 0,
                     "disposition": "selected"},
                ],
            })
        self.assertEqual(report["schema"], "triage-report/v8")
        parsed = parse_triage_report(
            serialize_triage_report(report))
        self.assertEqual(parsed["stale_drop_ids"], [rid(1)])
        self.assertEqual(
            parsed["edgar_selection"]["exhibit_counts"]
            ["unknown"], 2)


BODY = ("<html><body><article>" + "<p>" + "word " * 80
        + "</p></article></body></html>")


class FakeTransport:
    def get(self, url, headers, timeout):
        if url.endswith("/robots.txt"):
            return 404, {}, b""
        return 200, {"Content-Type": "text/html"}, \
            BODY.encode("utf-8")


class DispatchTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.records = [
            edgar(1, "2026-12-28T10:00:00Z"),   # stale
            edgar(2, "2027-01-01T10:00:00Z"),   # selected
            {"record_id": rid(3), "source": "google-news",
             "title": "Headline", "canonical_url":
             "https://example.com/x",
             "published_at_raw": "2027-01-01T10:00:00Z",
             "provenance": {"source_id": "google-news-x",
                            "outlet_name": "Wire"}},
        ]
        for record in self.records:
            record.setdefault("content_hash",
                              "sha256:" + "c" * 64)
            record.setdefault("snippet", "")
        ids = [r["record_id"] for r in self.records]
        manifest = {
            "run_id": "run-1", "outcome": "success",
            "started_at": "2027-01-02T11:00:00Z",
            "sources": [{"source": "edgar",
                         "record_ids": ids}],
            "objects": [{
                "key": ("normalized/2027-01-02/run-1/"
                        "batch-0001.json"),
                "layer": "normalized", "records": len(ids)}],
        }
        files = {
            "manifests/20270102T110000Z-run-1.json": manifest,
            "normalized/2027-01-02/run-1/batch-0001.json":
                {"records": self.records},
        }
        for key, payload in files.items():
            path = os.path.join(self.tmp.name, key)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(payload, fh)
        self.store = LocalDirectoryStore(self.tmp.name)

    def dispatch(self, **over):
        kwargs = dict(
            run_id="run-1", date_str="2027-01-02",
            reject_ids=[rid(3)], ranked_pool_ids=[rid(2)],
            below_pool_ids=[rid(1)],
            rank_tie_break="headline_merit",
            prior_undecided_ids=[rid(1)],
            now=datetime(2027, 1, 2, 12, 0,
                         tzinfo=timezone.utc))
        kwargs.update(over)
        return run_triage_dispatch(
            self.store, FakeTransport(), **kwargs)

    def test_dispatch_reclassifies_stale_and_names_unknown(self):
        report = self.dispatch()
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(report["stale_drop_ids"], [rid(1)])
        self.assertEqual(
            report["completeness"]["stale_drop"], 1)
        self.assertEqual(
            report["completeness"]["not_selected_below_pool"],
            0)
        selection = report["edgar_selection"]
        self.assertEqual(selection["selected_ids"], [rid(2)])
        self.assertEqual(
            selection["exhibit_counts"]["unknown"], 2)
        self.assertEqual(
            report["triage_report"]["stale_drop_ids"],
            [rid(1)])
        self.assertEqual(
            report["edgar_outcomes"]["counts_by_outcome"],
            {"body_stored": 1})
        self.assertEqual(report["reject_log_lines"], 2)

    def test_dispatch_refuses_edgar_headline_reject(self):
        with self.assertRaises(TriageActionsError) as ctx:
            self.dispatch(reject_ids=[rid(2), rid(3)],
                          ranked_pool_ids=[])
        self.assertEqual(
            ctx.exception.reason,
            "edgar_headline_reject_forbidden")


if __name__ == "__main__":
    unittest.main()
