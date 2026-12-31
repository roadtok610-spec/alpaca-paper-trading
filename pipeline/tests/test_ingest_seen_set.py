"""Seen-set / prior-artifact tests (Primary locked bars
Dec 28, 2026, #pipeline ts 1798499222.191639; amend ruling
ts 1798502848.750999). Fixture-only: no live artifact download
is needed to prove selection, identity, or prior_missing.
"""

import io
import json
import unittest
import urllib.request
import zipfile

from pipeline.ingest.seen_set import (
    MAX_ENTRIES,
    _NoAuthRedirect,
    build_tick_state,
    fetch_prior_report,
    headline_hash,
    select_prior_run,
    url_hash,
    validate_prior_report,
)

TICK = "2026-12-28T18:15:00Z"
PRIOR_TICK = "2026-12-28T18:00:00Z"


def _source(name, ids, outcome="success", **extra):
    entry = {
        "source": name,
        "attempt_outcome": outcome,
        "record_ids": list(ids),
        "canonical_url_hashes": [
            url_hash("https://example.invalid/%s" % rid)
            for rid in ids],
        "headline_hashes": [
            headline_hash("Headline %s" % rid) for rid in ids],
    }
    entry.update(extra)
    return entry


def _report(sources, tick=PRIOR_TICK, run_id=100, attempt=1,
            prior=None, prior_reason="seed"):
    seen_set, fresh_new = build_tick_state(
        sources, tick_ts=tick, prior_report=prior,
        prior_missing_reason=prior_reason)
    return {
        "outcome": "success",
        "mode": "dry-run",
        "started_at": tick,
        "identity": {"github_run_id": run_id,
                     "github_run_attempt": attempt,
                     "tick_ts": tick},
        "sources": sources,
        "seen_set": seen_set,
        "fresh_new": fresh_new,
    }


class SelectionTests(unittest.TestCase):
    def _run(self, run_id, branch="main", status="completed",
             conclusion="success", attempt=1):
        return {"id": run_id, "head_branch": branch,
                "status": status, "conclusion": conclusion,
                "run_attempt": attempt}

    def test_newest_completed_main_before_current(self):
        runs = [self._run(90), self._run(99), self._run(100),
                self._run(101, branch="pipeline/feature"),
                self._run(102, status="in_progress")]
        run, reason = select_prior_run(runs, current_run_id=100)
        self.assertIsNone(reason)
        self.assertEqual(run["id"], 99)

    def test_same_run_rerun_never_own_prior(self):
        runs = [self._run(100, attempt=2), self._run(98)]
        run, _ = select_prior_run(runs, current_run_id=100)
        self.assertEqual(run["id"], 98)

    def test_failed_newest_is_candidate_no_walkback(self):
        runs = [self._run(99, conclusion="failure"),
                self._run(98)]
        run, _ = select_prior_run(runs, current_run_id=100)
        self.assertEqual(run["id"], 99)
        self.assertEqual(run["conclusion"], "failure")

    def test_no_candidate_named(self):
        run, reason = select_prior_run(
            [self._run(100)], current_run_id=100)
        self.assertIsNone(run)
        self.assertEqual(reason, "no_prior_run")


class ValidatePriorTests(unittest.TestCase):
    def setUp(self):
        self.report = _report([_source("alpaca-news", ["a1"])])

    def test_valid_prior(self):
        ok, reason = validate_prior_report(
            self.report, expected_run_id=100,
            expected_attempt=1, current_tick_ts=TICK)
        self.assertTrue(ok, reason)

    def test_identity_mismatch_and_missing(self):
        ok, reason = validate_prior_report(
            self.report, expected_run_id=101)
        self.assertFalse(ok)
        self.assertEqual(reason, "prior_identity_run_mismatch")
        ok, reason = validate_prior_report(
            self.report, expected_attempt=2)
        self.assertEqual(
            reason, "prior_identity_attempt_mismatch")
        del self.report["identity"]
        ok, reason = validate_prior_report(self.report)
        self.assertEqual(reason, "prior_identity_missing")

    def test_tick_not_strictly_earlier(self):
        ok, reason = validate_prior_report(
            self.report, current_tick_ts=PRIOR_TICK)
        self.assertFalse(ok)
        self.assertEqual(
            reason, "prior_tick_not_strictly_earlier")

    def test_write_mode_and_failed_prior_rejected(self):
        self.report["mode"] = "write"
        ok, reason = validate_prior_report(self.report)
        self.assertIn("prior_tick_not_dry_run", reason)
        self.report["mode"] = "dry-run"
        self.report["outcome"] = "failed"
        ok, reason = validate_prior_report(self.report)
        self.assertIn("prior_tick_not_success", reason)

    def test_partial_source_ids_rejected_not_all_new(self):
        del self.report["sources"][0]["record_ids"]
        ok, reason = validate_prior_report(self.report)
        self.assertFalse(ok)
        self.assertIn("prior_source_ids_malformed", reason)

    def test_malformed_last_success_rejected_no_raise(self):
        # Data/QA #348 nit 3: non-dict last_successful_fetch_ts
        # must be prior_missing, never a raise in build_tick_state.
        self.report["seen_set"]["last_successful_fetch_ts"] = \
            "not-a-dict"
        ok, reason = validate_prior_report(self.report)
        self.assertFalse(ok)
        self.assertEqual(
            reason, "prior_seen_set_last_success_malformed")
        _, fresh = build_tick_state(
            [_source("alpaca-news", ["a1", "a2"])], tick_ts=TICK,
            prior_report=self.report)
        self.assertEqual(fresh["prior_status"], "prior_missing")
        self.assertEqual(fresh["prior_missing_reason"],
                         "prior_seen_set_last_success_malformed")
        self.assertIsNone(fresh["new_vs_previous_tick"])
        self.assertIsNone(fresh["first_seen"])
        self.report = _report([_source("alpaca-news", ["a1"])])
        self.report["seen_set"]["last_successful_fetch_ts"] = {
            "alpaca-news": "not-a-timestamp"}
        ok, reason = validate_prior_report(self.report)
        self.assertFalse(ok)
        self.assertEqual(
            reason, "prior_seen_set_last_success_malformed")

    def test_schema_and_hash_version_mismatch(self):
        self.report["seen_set"]["schema_version"] = "seen-set/v0"
        ok, reason = validate_prior_report(self.report)
        self.assertEqual(
            reason, "prior_seen_set_schema_mismatch")
        self.report = _report([_source("alpaca-news", ["a1"])])
        self.report["seen_set"][
            "hash_canonicalization_version"] = "seen-hash/v0"
        ok, reason = validate_prior_report(self.report)
        self.assertEqual(
            reason, "prior_seen_set_hash_version_mismatch")


class BuildTickStateTests(unittest.TestCase):
    def test_prior_missing_seeds_null_never_all_new(self):
        seen, fresh = build_tick_state(
            [_source("alpaca-news", ["a1", "a2"])], tick_ts=TICK,
            prior_missing_reason="no_prior_run")
        self.assertEqual(fresh["prior_status"], "prior_missing")
        self.assertIsNone(fresh["new_vs_previous_tick"])
        self.assertIsNone(fresh["first_seen"])
        self.assertEqual(seen["size"], 2)
        self.assertEqual(seen["seeded_at"], TICK)
        self.assertTrue(seen["window_truncated"])

    def test_new_and_first_seen_against_prior(self):
        prior = _report([_source("alpaca-news", ["a1", "a2"])])
        seen, fresh = build_tick_state(
            [_source("alpaca-news", ["a2", "a3"])], tick_ts=TICK,
            prior_report=prior)
        self.assertEqual(fresh["new_vs_previous_tick"], 1)
        self.assertEqual(fresh["first_seen"], 1)
        self.assertEqual(seen["size"], 3)
        self.assertEqual(
            seen["last_successful_fetch_ts"]["alpaca-news"],
            TICK)

    def test_throttled_source_carries_entries_null_new(self):
        prior = _report([
            _source("alpaca-news", ["a1"]),
            _source("google-news-earnings", ["g1"])])
        throttled = _source(
            "google-news-earnings", [], outcome="http_429",
            throttled_skip=True, throttle_reason="http_429")
        seen, fresh = build_tick_state(
            [_source("alpaca-news", ["a1", "a2"]), throttled],
            tick_ts=TICK, prior_report=prior)
        info = fresh["per_source"]["google-news-earnings"]
        self.assertIsNone(info["new_vs_previous"])
        self.assertEqual(info["null_reason"], "throttled:http_429")
        self.assertEqual(info["gap_seconds"], 900)
        carried = [e for e in seen["entries"]
                   if e["source"] == "google-news-earnings"]
        self.assertEqual([e["record_id"] for e in carried],
                         ["g1"])
        self.assertEqual(fresh["new_vs_previous_tick"], 1)
        self.assertEqual(fresh["null_sources"], 1)

    def test_prior_source_not_fetched_new_null_first_seen_ok(self):
        prior = _report([_source(
            "google-news-earnings", [], outcome="http_429",
            throttled_skip=True, throttle_reason="http_429")])
        # Seed g1 into the prior seen-set as an earlier tick
        # would have carried it.
        prior["seen_set"]["entries"] = [{
            "record_id": "g1", "source": "google-news-earnings",
            "url_hash": url_hash("https://example.invalid/g1"),
            "headline_hash": headline_hash("Headline g1"),
            "first_seen_at": "2026-12-28T17:45:00Z"}]
        prior["seen_set"]["size"] = 1
        _, fresh = build_tick_state(
            [_source("google-news-earnings", ["g1", "g2"])],
            tick_ts=TICK, prior_report=prior)
        info = fresh["per_source"]["google-news-earnings"]
        self.assertIsNone(info["new_vs_previous"])
        self.assertIn("prior_source_not_fetched",
                      info["null_reason"])
        self.assertEqual(info["first_seen"], 1)

    def test_unseeded_q30_source_first_seen_null_not_all_new(self):
        # Measured 2026-12-30: a failed tick makes the next tick
        # the prior_missing seed tick; a q30 source not due on
        # the seed tick has no carried entries and no
        # last_successful_fetch_ts, so its next due tick read
        # its whole window as first_seen (20/20, 15/15, 25/25,
        # 28/30 live). It must read null named, seed that tick,
        # and compute normally from the tick after.
        seed = _report([
            _source("alpaca-news", ["a1"]),
            _source("oilprice-main", [],
                    outcome="not_due_tick_phase",
                    skipped_cadence=True,
                    cadence_skip_reason="not_due_tick_phase")])
        seen, fresh = build_tick_state(
            [_source("alpaca-news", ["a1", "a2"]),
             _source("oilprice-main", ["o1", "o2", "o3"])],
            tick_ts=TICK, prior_report=seed)
        info = fresh["per_source"]["oilprice-main"]
        self.assertIsNone(info["first_seen"])
        self.assertIsNone(info["new_vs_previous"])
        self.assertTrue(info["null_reason"].startswith(
            "seen_set_unseeded_for_source:"))
        self.assertIn("not_due_tick_phase", info["null_reason"])
        # Headline first_seen counts only the seeded source,
        # and duplicate evidence excludes the unseeded one.
        self.assertEqual(fresh["first_seen"], 1)
        self.assertEqual(fresh["first_seen_computable_sources"], 1)
        self.assertEqual(fresh["first_seen_null_sources"], 1)
        self.assertEqual(
            fresh["duplicates_vs_seen"]["denominator"], 2)
        # That tick seeded oilprice: the next due tick diffs
        # against real coverage.
        current = _report(
            [_source("alpaca-news", ["a1", "a2"]),
             _source("oilprice-main", ["o1", "o2", "o3"])],
            tick=TICK, run_id=101, prior=seed)
        _, fresh = build_tick_state(
            [_source("alpaca-news", ["a2"]),
             _source("oilprice-main", ["o2", "o3", "o4"])],
            tick_ts="2026-12-28T18:30:00Z", prior_report=current)
        info = fresh["per_source"]["oilprice-main"]
        self.assertEqual(info["first_seen"], 1)
        self.assertEqual(info["new_vs_previous"], 1)
        self.assertIsNone(info["null_reason"])
        self.assertEqual(seen["size"], 5)

    def test_unseeded_throttled_source_first_seen_null(self):
        # Same seed-tick loss via throttling (Google read
        # first_seen 100/100 live after 429s on/after the seed
        # tick): null named, never the whole window.
        seed = _report([
            _source("alpaca-news", ["a1"]),
            _source("google-news-earnings", [],
                    outcome="http_429", throttled_skip=True,
                    throttle_reason="http_429")])
        _, fresh = build_tick_state(
            [_source("alpaca-news", ["a1"]),
             _source("google-news-earnings", ["g1", "g2"])],
            tick_ts=TICK, prior_report=seed)
        info = fresh["per_source"]["google-news-earnings"]
        self.assertIsNone(info["first_seen"])
        self.assertEqual(
            info["null_reason"],
            "seen_set_unseeded_for_source:throttled:http_429")
        self.assertEqual(fresh["first_seen"], 0)
        self.assertEqual(fresh["first_seen_computable_sources"], 1)

    def test_zero_computable_prior_ok_nulls_not_zero(self):
        # Data/QA #348 nit 1: all-throttled tick against a valid
        # prior is prior-ok with zero computable sources; both
        # headline counts are null, never a false 0.
        prior = _report([
            _source("alpaca-news", ["a1"]),
            _source("google-news-earnings", ["g1"])])
        current = [
            _source("alpaca-news", [], outcome="http_429",
                    throttled_skip=True,
                    throttle_reason="http_429"),
            _source("google-news-earnings", [],
                    outcome="http_429", throttled_skip=True,
                    throttle_reason="http_429")]
        _, fresh = build_tick_state(
            current, tick_ts=TICK, prior_report=prior)
        self.assertEqual(fresh["prior_status"], "ok")
        self.assertIsNone(fresh["new_vs_previous_tick"])
        self.assertIsNone(fresh["first_seen"])
        self.assertEqual(fresh["computable_sources"], 0)
        self.assertEqual(fresh["first_seen_computable_sources"], 0)
        self.assertEqual(fresh["first_seen_null_sources"], 2)

    def test_partial_first_seen_counts(self):
        # Data/QA #348 nit 2 (counts behind the headline
        # qualifier): one computable, one throttled-excluded.
        prior = _report([
            _source("alpaca-news", ["a1"]),
            _source("google-news-earnings", ["g1"])])
        _, fresh = build_tick_state(
            [_source("alpaca-news", ["a1", "a2"]),
             _source("google-news-earnings", [],
                     outcome="http_429", throttled_skip=True,
                     throttle_reason="http_429")],
            tick_ts=TICK, prior_report=prior)
        self.assertEqual(fresh["first_seen"], 1)
        self.assertEqual(fresh["first_seen_computable_sources"], 1)
        self.assertEqual(fresh["first_seen_null_sources"], 1)

    def test_source_absent_in_prior_null_and_seeded(self):
        prior = _report([_source("alpaca-news", ["a1"])])
        seen, fresh = build_tick_state(
            [_source("alpaca-news", ["a1"]),
             _source("nasdaq-stocks", ["n1", "n2"])],
            tick_ts=TICK, prior_report=prior)
        info = fresh["per_source"]["nasdaq-stocks"]
        self.assertIsNone(info["new_vs_previous"])
        self.assertEqual(info["null_reason"],
                         "source_absent_in_prior")
        self.assertEqual(seen["size"], 3)

    def test_duplicate_url_headline_union_separate(self):
        prior = _report([_source("alpaca-news", ["a1"])])
        current = _source("alpaca-news", ["b1", "b2", "b3"])
        # b1 same URL only, b2 same headline only, b3 neither.
        current["canonical_url_hashes"][0] = \
            prior["sources"][0]["canonical_url_hashes"][0]
        current["headline_hashes"][1] = \
            prior["sources"][0]["headline_hashes"][0]
        _, fresh = build_tick_state(
            [current], tick_ts=TICK, prior_report=prior)
        self.assertEqual(fresh["duplicates_vs_seen"], {
            "denominator": 3, "url_only": 1,
            "headline_only": 1, "union": 2})

    def test_window_prune_and_cap_bound(self):
        prior = _report([_source("alpaca-news", ["old"])],
                        tick="2026-12-26T18:00:00Z")
        seen, _ = build_tick_state(
            [_source("alpaca-news", ["a1"])], tick_ts=TICK,
            prior_report=prior)
        self.assertEqual(seen["pruned_window"], 1)
        self.assertEqual(seen["size"], 1)
        many = _source("alpaca-news",
                       ["r%05d" % i
                        for i in range(MAX_ENTRIES + 5)])
        seen, _ = build_tick_state(
            [many], tick_ts=TICK,
            prior_missing_reason="seed")
        self.assertEqual(seen["size"], MAX_ENTRIES)
        self.assertEqual(seen["pruned_cap"], 5)
        self.assertTrue(seen["window_truncated"])


class _FakeResponse:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self.body


class _FakeOpener:
    def __init__(self, runs, artifacts, report):
        self.runs = runs
        self.artifacts = artifacts
        self.report = report
        self.urls = []

    def open(self, request, timeout=None):
        url = request.full_url
        self.urls.append(url)
        if "/runs?" in url:
            return _FakeResponse(json.dumps(
                {"workflow_runs": self.runs}).encode())
        if "/artifacts?" in url:
            return _FakeResponse(json.dumps(
                {"artifacts": self.artifacts}).encode())
        if url.endswith("/zip"):
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w") as archive:
                archive.writestr(
                    "pipeline-ingest-report.json",
                    json.dumps(self.report))
            return _FakeResponse(buffer.getvalue())
        raise AssertionError(url)


class FetchPriorTests(unittest.TestCase):
    def _run(self, run_id, conclusion="success", attempt=1):
        return {"id": run_id, "head_branch": "main",
                "status": "completed",
                "conclusion": conclusion,
                "run_attempt": attempt}

    def test_fetch_ok_verifies_embedded_identity(self):
        report = _report([_source("alpaca-news", ["a1"])])
        opener = _FakeOpener(
            [self._run(100)],
            [{"id": 7, "name": "pipeline-ingest-report",
              "expired": False}],
            report)
        prior, reason = fetch_prior_report(
            repo="o/r", token="t", current_run_id=101,
            opener=opener)
        self.assertIsNone(reason)
        self.assertEqual(prior["identity"]["github_run_id"], 100)

    def test_failed_newest_no_walkback(self):
        opener = _FakeOpener(
            [self._run(100, conclusion="failure"),
             self._run(99)], [], {})
        prior, reason = fetch_prior_report(
            repo="o/r", token="t", current_run_id=101,
            opener=opener)
        self.assertIsNone(prior)
        self.assertIn("prior_tick_not_success", reason)
        self.assertEqual(len(opener.urls), 1)

    def test_expired_artifact_prior_missing(self):
        opener = _FakeOpener(
            [self._run(100)],
            [{"id": 7, "name": "pipeline-ingest-report",
              "expired": True}], {})
        prior, reason = fetch_prior_report(
            repo="o/r", token="t", current_run_id=101,
            opener=opener)
        self.assertIsNone(prior)
        self.assertEqual(reason, "prior_artifact_expired")

    def test_redirect_strips_authorization(self):
        handler = _NoAuthRedirect()
        request = urllib.request.Request(
            "https://api.github.com/x",
            headers={"Authorization": "Bearer secret"})
        redirected = handler.redirect_request(
            request, None, 302, "Found", {},
            "https://signed.example.invalid/artifact.zip")
        self.assertFalse(
            redirected.has_header("Authorization"))


if __name__ == "__main__":
    unittest.main()
