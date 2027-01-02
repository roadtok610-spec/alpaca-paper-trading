"""Per-item scrape-result persistence (Data ruling option A).

#pipeline ts 1798717546.934369 (Data ruling), QA edges
ts 1798718157.926739, Primary assignment ts 1798718784.887839:
separate versioned scrape-results/v1 object Put after scrape,
triage-report/v5 naming scrape_results_key, final_url only
with explicit null, matched robots user-agent group +
robots.txt URL persisted, skip-if-valid repair with body
listing accepting bodies-rejected/ equivalents, close fails
loud on missing/invalid named object, legacy v1-v3
not_recorded_legacy_schema, attempted-0 still Puts.
Offline only.
"""
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone

from pipeline.ingest.caps import CapCounter
from pipeline.ingest.close_actions import (
    CloseActionsError, run_close_dispatch)
from pipeline.ingest.decision_index import (
    DecisionIndexError, build_scrape_results,
    build_triage_report, parse_scrape_results,
    parse_triage_report, scrape_results_key,
    serialize_scrape_results, serialize_triage_report,
    triage_report_key)
from pipeline.ingest.scraper import scrape_survivors
from pipeline.ingest.triage_actions import (
    LocalDirectoryStore, TriageActionsError,
    run_triage_dispatch)
from pipeline.ingest.writer import NullWriter
from pipeline.tests.test_ingest_close_actions import (
    DATE as CLOSE_DATE, NOW as CLOSE_NOW, RUN as CLOSE_RUN,
    seed as close_seed)
from pipeline.tests.test_ingest_scraper import (
    FakeTransport as ScraperTransport, ok_routes, survivor)
from pipeline.tests.test_ingest_triage_actions import (
    A1, A2, A3, NOW, FakeTransport, seed_store)

DATE = "2026-12-31"
RUN = "20261231T113115Z-cfe268d8"
MANIFEST_KEY = "manifests/20261231T113115Z-%s.json" % RUN


def rid(n):
    return "%064x" % n


def report(pool=(2, 3), version=0):
    return build_triage_report(
        run_id=RUN, date_str=DATE, manifest_key=MANIFEST_KEY,
        reject_ids=[rid(1)],
        ranked_pool_ids=[rid(i) for i in pool],
        rank_tie_break="merit", partition_version=version)


def scrape_dict(results, stop="pool_exhausted"):
    return {"target_scraped": 12, "stop_reason": stop,
            "results": results}


def scraped_entry(n, rank):
    return {
        "article_id": rid(n), "rank": rank, "tranche": 1,
        "status": "scraped", "reason": None,
        "outlet": "Outlet",
        "source_url": "https://news.google.com/token",
        "decoded_url": "https://example.com/decoded",
        "final_url": "https://example.com/a%d" % n,
        "key": "bodies/%s/%s.txt" % (DATE, rid(n)),
        "size": 100, "extracted_chars": 500,
        "fetched_at": "2026-12-31T11:00:00Z",
        "extractor": "test",
    }


class CoreTestCase(unittest.TestCase):
    def test_v5_report_names_results_key_by_partition(self):
        base = report()
        self.assertEqual(base["schema"], "triage-report/v9")
        self.assertEqual(
            base["scrape_results_key"],
            "curated-index/scrape-results/%s/%s.json"
            % (DATE, RUN))
        self.assertEqual(base["scrape_results_status"],
                         "recorded")
        self.assertEqual(base["partition_version"], 0)
        superseding = report(version=1)
        self.assertEqual(
            superseding["scrape_results_key"],
            scrape_results_key(DATE, RUN, 1))
        self.assertTrue(
            superseding["scrape_results_key"].endswith(
                ".v1.json"))
        parsed = parse_triage_report(
            serialize_triage_report(superseding))
        self.assertEqual(parsed, superseding)

    def test_legacy_v3_parses_not_recorded(self):
        stored = json.loads(serialize_triage_report(report()))
        for key in ("scrape_results_key",
                    "unfetchable_domain_list_version",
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
        stored["schema"] = "triage-report/v3"
        parsed = parse_triage_report(stored)
        self.assertEqual(parsed["schema"], "triage-report/v3")
        self.assertIsNone(parsed["scrape_results_key"])
        self.assertEqual(parsed["scrape_results_status"],
                         "not_recorded_legacy_schema")
        # Re-serializing never upgrades it to v5.
        reserialized = json.loads(
            serialize_triage_report(parsed))
        self.assertEqual(reserialized["schema"],
                         "triage-report/v3")
        self.assertNotIn("scrape_results_key", reserialized)

    def test_tampered_results_key_is_corrupt(self):
        stored = json.loads(serialize_triage_report(report()))
        stored["scrape_results_key"] = scrape_results_key(
            DATE, RUN, 2)
        # A v2-partition key is well-formed in isolation...
        self.assertEqual(
            parse_triage_report(stored)["partition_version"], 2)
        stored["scrape_results_key"] = (
            "curated-index/scrape-results/%s/other.json" % DATE)
        with self.assertRaises(DecisionIndexError):
            parse_triage_report(stored)

    def test_build_whitelists_and_explicit_nulls(self):
        materialized = {
            "article_id": rid(3), "rank": 2, "tranche": 1,
            "status": "body_materialized", "reason": None,
            "outlet": "Benzinga", "final_url": None,
            "key": "bodies/%s/%s.txt" % (DATE, rid(3)),
            "body_source": "benzinga-rss-full-text",
            "body_depth": "full_text", "size": 90,
            "extracted_chars": 400,
            "fetched_at": "2026-12-31T11:00:00Z",
            "extractor": "feed-body-materializer/1",
        }
        obj = build_scrape_results(
            run_id=RUN, date_str=DATE,
            manifest_key=MANIFEST_KEY, partition_version=0,
            triage_report_key=triage_report_key(DATE, RUN),
            scrape=scrape_dict(
                [scraped_entry(2, 1), materialized]))
        self.assertEqual(obj["schema"], "scrape-results/v2")
        first, second = obj["results"]
        # final_url only: decoded/source URLs never persist.
        self.assertNotIn("decoded_url", first)
        self.assertNotIn("source_url", first)
        self.assertEqual(first["final_url"],
                         "https://example.com/a2")
        self.assertEqual(first["body_key"],
                         "bodies/%s/%s.txt" % (DATE, rid(2)))
        self.assertIsNone(first["robots_matched_rule"])
        self.assertIsNone(first["robots_txt_url"])
        # Feed-body materialized: explicit null final_url.
        self.assertIn("final_url", second)
        self.assertIsNone(second["final_url"])
        self.assertEqual(obj["summary"]["attempted"], 1)
        self.assertEqual(obj["summary"]["fetchable_bodies"], 2)
        parsed = parse_scrape_results(
            serialize_scrape_results(obj),
            triage_report=report(),
            expected_triage_report_key=triage_report_key(
                DATE, RUN))
        self.assertEqual(parsed, obj)

    def test_attempted_zero_still_builds(self):
        remainder = {
            "article_id": rid(2), "rank": 1, "tranche": 1,
            "status": "not_attempted_target_reached",
            "reason": "not_attempted_target_reached",
            "outlet": "Outlet", "final_url": None,
        }
        obj = build_scrape_results(
            run_id=RUN, date_str=DATE,
            manifest_key=MANIFEST_KEY, partition_version=0,
            triage_report_key=triage_report_key(DATE, RUN),
            scrape=scrape_dict([remainder],
                               stop="target_reached"))
        self.assertEqual(obj["summary"]["attempted"], 0)
        self.assertEqual(
            obj["summary"]["not_attempted_target_reached"], 1)
        self.assertIsNone(obj["results"][0]["body_key"])
        empty = build_scrape_results(
            run_id=RUN, date_str=DATE,
            manifest_key=MANIFEST_KEY, partition_version=0,
            triage_report_key=triage_report_key(DATE, RUN),
            scrape=scrape_dict([]))
        self.assertEqual(empty["results"], [])
        self.assertEqual(empty["summary"]["attempted"], 0)

    def test_summary_tamper_and_pool_mismatch_corrupt(self):
        obj = build_scrape_results(
            run_id=RUN, date_str=DATE,
            manifest_key=MANIFEST_KEY, partition_version=0,
            triage_report_key=triage_report_key(DATE, RUN),
            scrape=scrape_dict(
                [scraped_entry(2, 1), scraped_entry(3, 2)]))
        tampered = json.loads(serialize_scrape_results(obj))
        tampered["summary"]["scraped"] = 1
        with self.assertRaises(DecisionIndexError):
            parse_scrape_results(tampered)
        with self.assertRaises(DecisionIndexError):
            parse_scrape_results(
                obj, ranked_pool_ids=[rid(3), rid(2)])
        with self.assertRaises(DecisionIndexError):
            parse_scrape_results(
                obj, triage_report=report(pool=(2,)))

    def test_robots_disallowed_needs_group_and_url(self):
        entry = {
            "article_id": rid(2), "rank": 1, "tranche": 1,
            "status": "failed", "reason": "robots_disallowed",
            "outlet": "Reuters",
            "final_url": "https://example.com/story",
            "robots_fetch_status": 200,
            "robots_matched_rule": "/",
            # group + robots.txt URL missing: the record
            # cannot show the rule applies to us.
        }
        with self.assertRaises(DecisionIndexError):
            build_scrape_results(
                run_id=RUN, date_str=DATE,
                manifest_key=MANIFEST_KEY, partition_version=0,
                triage_report_key=triage_report_key(DATE, RUN),
                scrape=scrape_dict([entry]))
        entry["robots_matched_user_agent_group"] = "*"
        entry["robots_txt_url"] = \
            "https://example.com/robots.txt"
        obj = build_scrape_results(
            run_id=RUN, date_str=DATE,
            manifest_key=MANIFEST_KEY, partition_version=0,
            triage_report_key=triage_report_key(DATE, RUN),
            scrape=scrape_dict([entry]))
        self.assertEqual(
            obj["results"][0]
            ["robots_matched_user_agent_group"], "*")
        self.assertEqual(obj["summary"]["failed_by_reason"],
                         {"robots_disallowed": 1})


class RobotsDiagnosticTestCase(unittest.TestCase):
    def scrape_one(self, routes):
        transport = ScraperTransport(routes)
        result = scrape_survivors(
            [survivor()], transport, NullWriter(),
            now=datetime(2026, 12, 31, 9, 0,
                         tzinfo=timezone.utc))
        return result["results"][0], transport

    def test_star_group_denial_names_group_and_url(self):
        entry, _ = self.scrape_one(ok_routes(
            robots="User-agent: *\nDisallow: /\n"))
        self.assertEqual(entry["reason"], "robots_disallowed")
        self.assertEqual(entry["robots_matched_rule"], "/")
        self.assertEqual(
            entry["robots_matched_user_agent_group"], "*")
        self.assertEqual(entry["robots_txt_url"],
                         "https://example.com/robots.txt")
        self.assertEqual(entry["robots_fetch_status"], 200)

    def test_exact_token_group_denial_names_token(self):
        entry, _ = self.scrape_one(ok_routes(robots=(
            "User-agent: *\nAllow: /\n\n"
            "User-agent: alpaca-paper-trading-news-ingest\n"
            "Disallow: /story\n")))
        self.assertEqual(entry["reason"], "robots_disallowed")
        self.assertEqual(
            entry["robots_matched_user_agent_group"],
            "alpaca-paper-trading-news-ingest")

    def test_named_bot_only_file_does_not_block_us(self):
        # Reuters shape QA probed: no * group, no group for
        # our token, named-bot groups only -- we are allowed.
        entry, transport = self.scrape_one(ok_routes(robots=(
            "User-agent: SomeOtherBot\nDisallow: /\n")))
        self.assertEqual(entry["status"], "scraped")
        self.assertIn("https://example.com/story",
                      transport.requested)

    def test_fetch_forbidden_names_robots_url(self):
        routes = ok_routes()
        routes["https://example.com/robots.txt"] = (403, {}, "")
        entry, _ = self.scrape_one(routes)
        self.assertEqual(entry["reason"],
                         "robots_fetch_forbidden")
        self.assertEqual(entry["robots_txt_url"],
                         "https://example.com/robots.txt")
        self.assertEqual(entry["robots_fetch_status"], 403)


class LocalRealWriter:
    """Real-writer shape writing Puts into the local store."""
    is_real_r2_writer = True

    def __init__(self, root, fail_keys=()):
        self.root = root
        self.caps = CapCounter()
        self.writes_attempted = 0
        self.fail_keys = set(fail_keys)
        self.puts = []

    def put(self, key, body, content_type=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.caps.reserve(class_a=1, put=1, bytes_=len(body))
        self.writes_attempted += 1
        self.puts.append(key)
        if key in self.fail_keys:
            raise RuntimeError("injected Put failure")
        path = os.path.join(self.root, key)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(body)
        return {"key": key, "size": len(body)}


class TriageDispatchTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        seed_store(self.tmp.name)
        self.store = LocalDirectoryStore(self.tmp.name)
        self.transport = FakeTransport()

    def dispatch(self, writer=None, **overrides):
        kwargs = dict(
            run_id="run-1", date_str="2026-12-24",
            reject_ids=[A1], survivor_ids=[A2, A3],
            writer=writer or LocalRealWriter(self.tmp.name),
            dry_run=False, now=NOW)
        kwargs.update(overrides)
        return run_triage_dispatch(
            self.store, self.transport, **kwargs)

    def test_results_put_after_scrape_and_skip_if_valid(self):
        first = self.dispatch()
        self.assertEqual(first["scrape_results_status"],
                         "put_after_scrape")
        results_key = first["scrape_results_key"]
        self.assertEqual(
            results_key,
            "curated-index/scrape-results/2026-12-24/"
            "run-1.json")
        with open(os.path.join(self.tmp.name, results_key),
                  "rb") as fh:
            stored = parse_scrape_results(
                fh.read(), triage_report=first["triage_report"],
                expected_triage_report_key=
                first["triage_report_key"])
        self.assertEqual(
            [e["status"] for e in stored["results"]],
            ["scraped", "scraped"])
        calls = list(self.transport.calls)
        self.assertTrue(calls)
        # Identical-partition repair: skip-if-valid, no
        # duplicate publisher fetches.
        second = self.dispatch()
        self.assertEqual(second["scrape_results_status"],
                         "standing_valid_skip_rescrape")
        self.assertEqual(self.transport.calls, calls)
        self.assertEqual(second["scrape"]["scraped"], 2)
        self.assertTrue(second["scrape"][
            "reconstructed_from_scrape_results"])
        # Post-deletion-move repair: bodies-rejected/
        # equivalent accepted, still no re-scrape.
        body = os.path.join(
            self.tmp.name, "bodies/2026-12-24/%s.txt" % A2)
        moved = os.path.join(
            self.tmp.name,
            "bodies-rejected/2026-12-24/%s.txt" % A2)
        os.makedirs(os.path.dirname(moved), exist_ok=True)
        os.rename(body, moved)
        third = self.dispatch()
        self.assertEqual(third["scrape_results_status"],
                         "standing_valid_skip_rescrape")
        self.assertEqual(self.transport.calls, calls)

    def test_missing_body_fails_loud_force_rescrapes(self):
        self.dispatch()
        os.remove(os.path.join(
            self.tmp.name, "bodies/2026-12-24/%s.txt" % A3))
        with self.assertRaises(TriageActionsError) as ctx:
            self.dispatch()
        self.assertEqual(ctx.exception.reason,
                         "scrape_results_body_missing")
        forced = self.dispatch(force_window=True)
        self.assertEqual(
            forced["scrape_results_status"],
            "force_rescrape_standing_results_kept")
        self.assertTrue(os.path.exists(os.path.join(
            self.tmp.name, "bodies/2026-12-24/%s.txt" % A3)))

    def test_results_put_failure_loud_then_repair(self):
        results_key = ("curated-index/scrape-results/"
                       "2026-12-24/run-1.json")
        writer = LocalRealWriter(
            self.tmp.name, fail_keys={results_key})
        with self.assertRaises(TriageActionsError) as ctx:
            self.dispatch(writer=writer)
        self.assertEqual(ctx.exception.reason,
                         "scrape_results_put_failed")
        # Report landed pre-scrape; repair completes results.
        repaired = self.dispatch()
        self.assertEqual(repaired["scrape_results_status"],
                         "put_after_scrape")
        self.assertTrue(os.path.exists(
            os.path.join(self.tmp.name, results_key)))

    def test_supersede_lands_versioned_results_pair(self):
        self.dispatch()
        second = self.dispatch(
            reject_ids=[A2], survivor_ids=[A3],
            below_pool_ids=[A1], supersede_partition=True)
        self.assertEqual(second["partition_version"], 1)
        self.assertTrue(second["scrape_results_key"].endswith(
            "run-1.v1.json"))
        self.assertEqual(second["scrape_results_status"],
                         "put_after_scrape")
        self.assertTrue(os.path.exists(os.path.join(
            self.tmp.name, second["scrape_results_key"])))
        # Original version preserved beside it.
        self.assertTrue(os.path.exists(os.path.join(
            self.tmp.name,
            "curated-index/scrape-results/2026-12-24/"
            "run-1.json")))

    def test_attempted_zero_pool_still_puts_results(self):
        report = self.dispatch(
            reject_ids=[A1], survivor_ids=[],
            below_pool_ids=[A2, A3])
        self.assertEqual(report["scrape"]["attempted"], 0)
        self.assertEqual(report["scrape_results"]["results"],
                         [])
        self.assertTrue(os.path.exists(os.path.join(
            self.tmp.name, report["scrape_results_key"])))


class CloseStrictnessTestCase(unittest.TestCase):
    def close(self, store):
        return run_close_dispatch(
            store, writer=NullWriter(), run_id=CLOSE_RUN,
            date_str=CLOSE_DATE, dry_run=True, now=CLOSE_NOW)

    def test_missing_named_results_fails_loud(self):
        store = close_seed()
        del store.objects[
            "curated-index/scrape-results/%s/%s.json"
            % (CLOSE_DATE, CLOSE_RUN)]
        with self.assertRaises(CloseActionsError) as ctx:
            self.close(store)
        self.assertEqual(ctx.exception.reason,
                         "scrape_results_missing")

    def test_invalid_named_results_fails_loud(self):
        store = close_seed()
        key = ("curated-index/scrape-results/%s/%s.json"
               % (CLOSE_DATE, CLOSE_RUN))
        store.objects[key] = b"{}"
        with self.assertRaises(CloseActionsError) as ctx:
            self.close(store)
        self.assertEqual(ctx.exception.reason,
                         "decision_index_corrupt")

    def test_legacy_v3_report_closes_not_recorded(self):
        store = close_seed()
        report_key = triage_report_key(CLOSE_DATE, CLOSE_RUN)
        stored = json.loads(store.objects[report_key])
        for key in ("scrape_results_key",
                    "unfetchable_domain_list_version",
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
        stored["schema"] = "triage-report/v3"
        store.objects[report_key] = json.dumps(stored).encode()
        del store.objects[
            "curated-index/scrape-results/%s/%s.json"
            % (CLOSE_DATE, CLOSE_RUN)]
        report = self.close(store)
        self.assertEqual(report["outcome"], "created")
        self.assertIsNone(report["scrape_results_key"])
        self.assertEqual(report["scrape_results_status"],
                         "not_recorded_legacy_schema")

    def test_v5_close_reports_results_summary(self):
        report = self.close(close_seed())
        self.assertEqual(report["scrape_results_status"],
                         "recorded")
        self.assertEqual(
            report["scrape_results_summary"]["scraped"], 2)


if __name__ == "__main__":
    unittest.main()
