"""EDGAR always-pass triage (Ben Jan 1, 2027; Primary pins
#pipeline ts 1798841157.180999): cap 5, EX-99.1 > oldest
carry > fresh, stale_drop >3 trading days as its own
decision kind, bounded transport retry, exhibit=unknown
counted. Failure-decided indexing + persisted outcomes +
explicit transient/permanent classification per the Data
BLOCK on PR #429. Offline fixtures only."""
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
    triage_report_key,
)
from pipeline.ingest.backfill_actions import (  # noqa: E402
    run_backfill_dispatch,
)
from pipeline.ingest.caps import CapCounter  # noqa: E402
from pipeline.ingest.close_actions import (  # noqa: E402
    CloseActionsError,
    run_close_dispatch,
)
from pipeline.ingest.dedupe_actions import (  # noqa: E402
    run_dedupe_dispatch,
)
from pipeline.ingest.edgar_triage import (  # noqa: E402
    PERMANENT_FAILURE_REASONS,
    TRANSIENT_FAILURE_REASONS,
    EdgarTriageError,
    classify_scrape_failure,
    edgar_scrape_outcomes,
    enforce_edgar_plan,
    exhibit_tag,
    pending_edgar_outcomes,
    plan_edgar_cycle,
    trading_days_between,
)
from pipeline.ingest.writer import (  # noqa: E402
    StoreObjectAbsent,
)
from pipeline.ingest.headline_triage import (  # noqa: E402
    build_headline_reject_log,
    curated_rejects_key,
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
        self.assertEqual(outcomes["status"], "final")
        self.assertEqual(
            outcomes["prior_transport_failure_ids"], [rid(3)])
        classes = {o["record_id"]: o["classification"]
                   for o in outcomes["outcomes"]}
        self.assertEqual(classes[rid(2)], "transient")
        self.assertEqual(classes[rid(4)], "permanent")
        self.assertIsNone(classes[rid(1)])

    def test_classification_pinned_explicit(self):
        # Every enumerated reason classifies as named; the
        # BLOCK examples never fall through to permanent.
        for reason in TRANSIENT_FAILURE_REASONS:
            self.assertEqual(
                classify_scrape_failure(reason), "transient",
                reason)
        for reason in PERMANENT_FAILURE_REASONS:
            self.assertEqual(
                classify_scrape_failure(reason), "permanent",
                reason)
        for reason in ("throttled_http_429",
                       "throttled_http_503", "http_500",
                       "http_502", "http_504", "http_408",
                       "http_429", "robots_unavailable",
                       "transport_error", "decode_429"):
            self.assertEqual(
                classify_scrape_failure(reason), "transient",
                reason)
        for reason in ("bot_wall_or_forbidden_http_403",
                       "bot_wall_or_forbidden_http_401",
                       "robots_disallowed",
                       "robots_fetch_forbidden",
                       "gone_http_404", "gone_http_410",
                       "paywalled_http_402", "http_400",
                       "http_405", "extraction_too_short",
                       "invalid_url",
                       "edgar_no_primary_document"):
            self.assertEqual(
                classify_scrape_failure(reason), "permanent",
                reason)
        for reason in ("edgar_contact_missing",
                       "cap_exceeded"):
            self.assertEqual(
                classify_scrape_failure(reason),
                "operator_side_carry", reason)
        # Unknown: named transient default, never permanent
        # by fall-through.
        for reason in ("some_future_reason", None, "", 503):
            self.assertEqual(
                classify_scrape_failure(reason),
                "unknown_default_transient", repr(reason))

    def test_transient_classes_carry_once_then_decided(self):
        # Throttled / 5xx / robots_unavailable / unknown:
        # first failure carries, second (prior named) is
        # failure-decided; unknown counted by name.
        plan = self.plan()
        results = [
            {"article_id": rid(1), "status": "failed",
             "reason": "throttled_http_429"},
            {"article_id": rid(2), "status": "failed",
             "reason": "http_503"},
            {"article_id": rid(3), "status": "failed",
             "reason": "robots_unavailable"},
            {"article_id": rid(4), "status": "failed",
             "reason": "some_future_reason"},
        ]
        first = edgar_scrape_outcomes(plan, results)
        self.assertEqual(
            first["counts_by_outcome"],
            {"transport_failure_carry": 4})
        self.assertEqual(first["failure_decided_ids"], [])
        self.assertEqual(first["unknown_failure_reasons"],
                         {"some_future_reason": 1})
        second = edgar_scrape_outcomes(
            plan, results,
            prior_transport_failure_ids=[
                rid(1), rid(2), rid(3), rid(4)])
        self.assertEqual(
            second["counts_by_outcome"],
            {"transport_failure_decided": 4})
        self.assertEqual(
            sorted(second["failure_decided_ids"]),
            [rid(1), rid(2), rid(3), rid(4)])

    def test_operator_side_failure_carries_undecided(self):
        outcomes = edgar_scrape_outcomes(
            self.plan(),
            [{"article_id": rid(1), "status": "failed",
              "reason": "edgar_contact_missing"},
             {"article_id": rid(2), "status": "failed",
              "reason": "cap_exceeded"}],
            prior_transport_failure_ids=[rid(1), rid(2)])
        by_id = {o["record_id"]: o["outcome"]
                 for o in outcomes["outcomes"]}
        self.assertEqual(by_id[rid(1)], "not_attempted_carry")
        self.assertEqual(by_id[rid(2)], "not_attempted_carry")
        self.assertEqual(outcomes["failure_decided_ids"], [])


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

    def test_failure_decided_log_line_parses_own_kind(self):
        records = [edgar(1, "2027-01-01T10:00:00Z"),
                   edgar(2, "2026-12-28T10:00:00Z"),
                   {"record_id": rid(3), "title": "News",
                    "published_at_raw": "2027-01-01",
                    "provenance": {"outlet_name": "Wire"}}]
        text = build_headline_reject_log(
            records, [rid(3)], stale_drop_ids=[rid(2)],
            failure_decided_ids=[rid(1)])
        self.assertIn("FAILURE-DECIDED", text)
        entries = parse_headline_reject_log(
            text, run_id="run-1")
        kinds = {e["record_id"]: e["kind"] for e in entries}
        self.assertEqual(kinds[rid(1)], "failure_decided")
        self.assertEqual(kinds[rid(2)], "stale_drop")
        self.assertEqual(kinds[rid(3)], "headline_reject")

    def test_closed_run_indexes_failure_decided_kind(self):
        # Pool subset: rid(1) was pooled, its read failed
        # terminally; close indexes it failure_decided and
        # pool_undecided excludes it -- no brief/body record
        # required, partition foots.
        pairs = [(rid(1), "sha256:" + "a" * 64),
                 (rid(2), "sha256:" + "b" * 64),
                 (rid(3), "sha256:" + "c" * 64)]
        run = build_closed_run(
            run_id="abc",
            manifest_key=("manifests/"
                          "20270102T110000Z-abc.json"),
            manifest_records=pairs,
            headline_reject_ids=[], brief_ids=[rid(2)],
            body_reject_ids=[], already_curated_ids=[],
            ranked_pool_ids=[rid(1), rid(2), rid(3)],
            below_pool_ids=[],
            failure_decided_ids=[rid(1)],
            date_str="2027-01-02")
        self.assertEqual(run["counts"]["failure_decided"], 1)
        self.assertIn([rid(1), "sha256:" + "a" * 64,
                       "failure_decided"], run["entries"])
        self.assertEqual(run["pool_undecided_count"], 1)
        # A brief for a failure-decided item overlaps loud.
        with self.assertRaises(Exception):
            build_closed_run(
                run_id="abc",
                manifest_key=("manifests/"
                              "20270102T110000Z-abc.json"),
                manifest_records=pairs,
                headline_reject_ids=[],
                brief_ids=[rid(1), rid(2)],
                body_reject_ids=[], already_curated_ids=[],
                ranked_pool_ids=[rid(1), rid(2), rid(3)],
                below_pool_ids=[],
                failure_decided_ids=[rid(1)],
                date_str="2027-01-02")
        # Failure-decided outside the pool refuses.
        with self.assertRaises(Exception):
            build_closed_run(
                run_id="abc",
                manifest_key=("manifests/"
                              "20270102T110000Z-abc.json"),
                manifest_records=pairs,
                headline_reject_ids=[], brief_ids=[],
                body_reject_ids=[], already_curated_ids=[],
                ranked_pool_ids=[rid(2), rid(3)],
                below_pool_ids=[rid(1)],
                failure_decided_ids=[rid(1)],
                date_str="2027-01-02")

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
        self.assertEqual(
            parsed["runs"][0]["counts"]["failure_decided"], 0)
        # Four-kind (v8-era) counts parse the same way.
        index["runs"][0]["counts"]["stale_drop"] = 0
        parsed = parse_index(json.dumps(index),
                             expected_date="2027-01-02")
        self.assertEqual(
            parsed["runs"][0]["counts"]["failure_decided"], 0)

    def test_report_v9_round_trip_and_legacy_named(self):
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
            },
            edgar_outcomes=pending_edgar_outcomes(
                {"selected_ids": [rid(2)]},
                prior_transport_failure_ids=[rid(9)]))
        self.assertEqual(report["schema"], "triage-report/v9")
        parsed = parse_triage_report(
            serialize_triage_report(report))
        self.assertEqual(parsed["stale_drop_ids"], [rid(1)])
        self.assertEqual(
            parsed["edgar_selection"]["exhibit_counts"]
            ["unknown"], 2)
        self.assertEqual(parsed["failure_decided_ids"], [])
        self.assertEqual(
            parsed["edgar_outcomes"]["status"],
            "pending_scrape")
        self.assertEqual(
            parsed["edgar_outcomes"]
            ["prior_transport_failure_ids"], [rid(9)])
        self.assertEqual(
            parsed["counts"]["failure_decided"], 0)
        self.assertEqual(parsed["counts"]["items_seen"], 2)
        # Legacy v8 shape parses: failure [] / outcomes
        # not recorded, never fabricated.
        stored = json.loads(serialize_triage_report(report))
        del stored["failure_decided_ids"]
        del stored["edgar_outcomes"]
        del stored["counts"]["failure_decided"]
        stored["schema"] = "triage-report/v8"
        legacy = parse_triage_report(stored)
        self.assertEqual(legacy["schema"], "triage-report/v8")
        self.assertEqual(legacy["failure_decided_ids"], [])
        self.assertEqual(
            legacy["edgar_outcomes"],
            "not_recorded_legacy_schema")
        self.assertEqual(
            legacy["counts"]["failure_decided"], 0)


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


class DictStore:
    """list_page/get_object over a dict (R2-adapter shape)."""

    def __init__(self, objects):
        self.objects = dict(objects)

    def list_page(self, prefix, continuation_token=None):
        keys = sorted(k for k in self.objects
                      if k.startswith(prefix))
        return {"objects": [
            {"key": k, "size": len(self.objects[k]),
             "last_modified": datetime(
                 2027, 1, 2, 12, 0, tzinfo=timezone.utc)}
            for k in keys],
            "continuation_token": None}

    def get_object(self, key):
        if key not in self.objects:
            raise StoreObjectAbsent(key)
        return self.objects[key]


class DictWriter:
    is_real_r2_writer = True

    def __init__(self, store):
        self.store = store
        self.caps = CapCounter()
        self.puts = []
        self.would_be = []
        self.writes_attempted = 0

    def put(self, key, body, content_type=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.caps.reserve(class_a=1, put=1, bytes_=len(body))
        self.writes_attempted += 1
        self.puts.append(key)
        self.store.objects[key] = body
        return {"key": key, "size": len(body)}


class FailureTransport:
    """rid1 permanent 403, rid2/rid3 transport, rid4 body."""

    def get(self, url, headers, timeout):
        if url.endswith("/robots.txt"):
            return 404, {}, b""
        if "/data/1.htm" in url:
            return 403, {"Content-Type": "text/html"}, \
                b"forbidden"
        if "/data/2.htm" in url or "/data/3.htm" in url:
            raise ConnectionError("boom")
        return 200, {"Content-Type": "text/html"}, \
            BODY.encode("utf-8")


class FailureDecidedIntegrationTestCase(unittest.TestCase):
    def test_failure_decided_same_cycle_and_next_cycle(self):
        records = [edgar(n, "2027-01-01T10:00:00Z")
                   for n in (1, 2, 3, 4)]
        for record in records:
            n = int(record["record_id"], 16)
            record["content_hash"] = "sha256:%064x" % (100 + n)
            record["snippet"] = ""
        ids = [r["record_id"] for r in records]
        hashes = [r["content_hash"] for r in records]

        def manifest(run_id, started):
            return json.dumps({
                "run_id": run_id, "outcome": "success",
                "started_at": started,
                "sources": [{"source": "edgar",
                             "record_ids": ids,
                             "content_hashes": hashes}],
                "objects": [{
                    "key": ("normalized/2027-01-02/%s/"
                            "batch-0001.json" % run_id),
                    "layer": "normalized",
                    "records": len(ids)}],
            }).encode()

        store = DictStore({
            "manifests/20270102T110000Z-run-1.json":
                manifest("run-1", "2027-01-02T11:00:00Z"),
            "normalized/2027-01-02/run-1/batch-0001.json":
                json.dumps({"records": records}).encode(),
        })
        now = datetime(2027, 1, 2, 12, 0,
                       tzinfo=timezone.utc)

        def triage(**over):
            kwargs = dict(
                run_id="run-1", date_str="2027-01-02",
                reject_ids=[], ranked_pool_ids=list(ids),
                below_pool_ids=[],
                rank_tie_break="headline_merit",
                prior_undecided_ids=[],
                edgar_prior_transport_failure_ids=[rid(3)],
                writer=DictWriter(store), dry_run=False,
                now=now)
            kwargs.update(over)
            return run_triage_dispatch(
                store, FailureTransport(), **kwargs)

        report = triage()
        self.assertEqual(report["outcome"], "success")
        # Permanent (1) + second transient (3) decided;
        # first transient (2) carries once; body (4) stored.
        self.assertEqual(report["failure_decided_ids"],
                         [rid(1), rid(3)])
        self.assertEqual(report["edgar_outcomes"]["carry_ids"],
                         [rid(2)])
        self.assertEqual(
            report["edgar_outcomes"]
            ["prior_transport_failure_ids"], [rid(3)])
        self.assertEqual(report["reject_log_lines"], 2)
        stored_report = parse_triage_report(store.objects[
            triage_report_key("2027-01-02", "run-1")])
        self.assertEqual(stored_report["schema"],
                         "triage-report/v9")
        self.assertEqual(
            stored_report["edgar_outcomes"]["status"], "final")
        self.assertEqual(stored_report["failure_decided_ids"],
                         [rid(1), rid(3)])
        self.assertEqual(
            stored_report["counts"]["failure_decided"], 2)
        self.assertEqual(stored_report["counts"]["items_seen"],
                         4)
        log_text = store.objects[
            curated_rejects_key("2027-01-02", "run-1")].decode()
        self.assertEqual(log_text.count("FAILURE-DECIDED"), 2)

        # Repair with a conflicting prior set refuses, no
        # writes; repair forgetting the input adopts the
        # persisted IDs (retry bound cannot reset silently).
        conflict_writer = DictWriter(store)
        with self.assertRaises(TriageActionsError) as ctx:
            triage(writer=conflict_writer,
                   edgar_prior_transport_failure_ids=[rid(2)])
        self.assertEqual(
            ctx.exception.reason,
            "edgar_prior_transport_failure_conflict")
        self.assertEqual(conflict_writer.puts, [])
        repaired = triage(
            edgar_prior_transport_failure_ids=())
        self.assertEqual(
            repaired["edgar_prior_transport_failure_source"],
            "standing_report_adopted")
        self.assertEqual(repaired["failure_decided_ids"],
                         [rid(1), rid(3)])

        # Pending (pre-close) dedupe already counts the
        # failure-decided items: they do not re-enter the
        # next selection; the first-transient carry does.
        store.objects["manifests/20270102T130000Z-run-2.json"] \
            = manifest("run-2", "2027-01-02T13:00:00Z")
        dedupe = run_dedupe_dispatch(
            store, run_id="run-2", date_str="2027-01-02",
            now=datetime(2027, 1, 2, 13, 5,
                         tzinfo=timezone.utc))
        self.assertEqual(sorted(dedupe["already_curated_ids"]),
                         [rid(1), rid(3)])
        self.assertEqual(sorted(dedupe["new_ids"]),
                         [rid(2), rid(4)])
        self.assertEqual(
            dedupe["already_curated_by_kind"]
            ["failure_decided"], 2)
        plan = plan_edgar_cycle(
            {r["record_id"]: r for r in records},
            new_ids=dedupe["new_ids"], cycle_date=CYCLE,
            carry_ids=report["edgar_outcomes"]["carry_ids"])
        self.assertIn(rid(2), plan["selected_ids"])
        self.assertNotIn(rid(1), plan["selected_ids"])
        self.assertNotIn(rid(3), plan["selected_ids"])

        # A still-pending report refuses close by name.
        report_key = triage_report_key("2027-01-02", "run-1")
        final_bytes = store.objects[report_key]
        pending = json.loads(final_bytes)
        pending["edgar_outcomes"] = pending_edgar_outcomes(
            {"selected_ids": ids},
            prior_transport_failure_ids=[rid(3)])
        pending["failure_decided_ids"] = []
        pending["counts"]["failure_decided"] = 0
        store.objects[report_key] = json.dumps(
            pending).encode()
        with self.assertRaises(CloseActionsError) as ctx:
            run_close_dispatch(
                store, run_id="run-1", date_str="2027-01-02",
                writer=DictWriter(store), dry_run=False,
                now=now)
        self.assertEqual(ctx.exception.reason,
                         "edgar_outcomes_pending")
        store.objects[report_key] = final_bytes

        # Backfill derives the exact cover (failure bucket
        # included) but excludes the run while pool items
        # remain undecided -- close is the attestation.
        backfill = run_backfill_dispatch(
            store, date_str="2027-01-02",
            writer=DictWriter(store), dry_run=False,
            now=datetime(2027, 1, 2, 15, 0,
                         tzinfo=timezone.utc))
        self.assertEqual(
            backfill["pending_excluded_pool_undecided"],
            ["run-1"])

        # Close indexes failure_decided same cycle, exact
        # cover footing with pool_undecided = carry + body.
        close = run_close_dispatch(
            store, run_id="run-1", date_str="2027-01-02",
            writer=DictWriter(store), dry_run=False, now=now)
        self.assertEqual(close["counts"]["failure_decided"], 2)
        self.assertEqual(close["pool_undecided_count"], 2)
        self.assertEqual(close["entries"], 2)
        self.assertEqual(
            close["exact_cover"]["actual_bucket_counts"]
            ["failure_decided"], 2)

        # Indexed dedupe agrees: failure-decided excluded,
        # first-transient carry still new.
        dedupe2 = run_dedupe_dispatch(
            store, run_id="run-2", date_str="2027-01-02",
            now=datetime(2027, 1, 2, 13, 10,
                         tzinfo=timezone.utc))
        self.assertEqual(sorted(dedupe2["already_curated_ids"]),
                         [rid(1), rid(3)])
        self.assertEqual(sorted(dedupe2["new_ids"]),
                         [rid(2), rid(4)])
        self.assertEqual(
            dedupe2["already_curated_by_kind"]
            ["failure_decided"], 2)

if __name__ == "__main__":
    unittest.main()
