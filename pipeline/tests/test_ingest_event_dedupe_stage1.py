"""Event-dedupe stage-1 tests (log-only, three signal classes).

Primary ruling #pipeline ts 1798826861.854229, confirmed
ts 1798830368.750919 / 1798833957.058659: amend the logging,
not the gate. Fixtures mirror the Dec 31 double-accepted
shapes from the replay (RTX paraphrase with the figure in the
second record's URL slug; STLA/PBR EDGAR generic filer titles
vs descriptive rewrites). Offline only.
"""
import json
import unittest

from pipeline.ingest.decision_index import (
    DecisionIndexError,
    build_triage_report,
    parse_triage_report,
    serialize_triage_report,
)
from pipeline.ingest.event_dedupe import (
    COMPARISON_SET_VERSION,
    EVENT_CANDIDATE_RULE_VERSION,
    STOPWORD_LIST_VERSION,
    derive_event_candidates,
)

DATE = "2026-12-31"
RUN = "20261231T173056Z-b88a757f"
MANIFEST_KEY = "manifests/20261231T173056Z-%s.json" % RUN


def rid(n):
    return "%064x" % n


def record(record_id, title, *, source="alpaca-news",
           canonical_url="https://example.com/story",
           outlet_name="Wire", tickers=(),
           published="2026-12-31T12:00:00Z"):
    return {
        "record_id": record_id,
        "source": source,
        "title": title,
        "canonical_url": canonical_url,
        "tickers": list(tickers),
        "published_at_raw": published,
        "published_at_precision": "second",
        "provenance": {"outlet_name": outlet_name,
                       "outlet_url": ""},
    }


def prior(rec, run_id="20261231T063101Z-b77bec37",
          date_str=DATE):
    return {"record": rec, "run_id": run_id, "date": date_str}


class SignalClassTestCase(unittest.TestCase):
    def derive(self, current, priors, bucket="ranked_pool"):
        pool = [current["record_id"]] \
            if bucket == "ranked_pool" else []
        below = [] if bucket == "ranked_pool" \
            else [current["record_id"]]
        return derive_event_candidates(
            {current["record_id"]: current}, pool, below, priors)

    def test_rtx_company_numeric_slug_headline_extension(self):
        # Dec 31 RTX: $548.5M in the prior title, only in the
        # current record's URL slug; current tickers [].
        current = record(
            rid(1),
            "RTX lands another massive defense contract from "
            "the US Navy",
            source="thestreet", outlet_name="TheStreet",
            canonical_url=(
                "https://www.thestreet.com/investing/stocks/"
                "rtx-rtx-corporation-wins-548-5-million-us-"
                "navy-contract-for-next-gen-jammer-shipsets"),
            published="Thu, 31 Dec 2026 12:37:00 GMT")
        old = record(
            rid(2), "RTX's Raytheon Wins $548.5 Million US "
            "Navy Contract",
            canonical_url=(
                "https://www.marketscreener.com/news/rtx-s-"
                "raytheon-wins-548-5-million-us-navy-contract"),
            outlet_name="fiscal.ai", tickers=["RTX"],
            published="2026-12-31T01:01:54Z")
        candidates, summary = self.derive(current, [prior(old)])
        classes = [c["signal_class"] for c in candidates]
        self.assertEqual(classes, ["company_numeric"])
        cand = candidates[0]
        self.assertIn("headline_extension", cand["tags"])
        self.assertEqual(cand["corroboration"], [])
        self.assertIsNone(cand["verdict"])
        matched = {m["token"]: m for m in cand["matched_tokens"]}
        self.assertEqual(matched["548.5"]["current_field"],
                         "url_slug")
        self.assertEqual(matched["548.5"]["prior_field"],
                         "title")
        self.assertIn("rtx", matched)
        self.assertEqual(summary["counts_by_class"], {
            "headline_jaccard": 0, "company_numeric": 1,
            "edgar_filer_name": 0})
        self.assertEqual(summary["rule_version"],
                         EVENT_CANDIDATE_RULE_VERSION)
        self.assertEqual(summary["comparison_set_version"],
                         COMPARISON_SET_VERSION)
        self.assertEqual(summary["stopword_list_version"],
                         STOPWORD_LIST_VERSION)

    def test_slug_numeric_never_corroborates_jaccard(self):
        # Near-identical headlines, but the only numeric match
        # needs a slug and hosts/tickers differ: class 1 must
        # not fire on headline-derived text.
        current = record(
            rid(1), "Acme wins big Navy contract award today",
            canonical_url="https://a.example.com/acme-548-5-"
                          "million-navy-contract")
        old = record(
            rid(2), "Acme wins big Navy contract award",
            canonical_url="https://b.example.com/acme-story",
            published="2026-12-31T11:00:00Z")
        candidates, _summary = self.derive(current, [prior(old)])
        self.assertNotIn(
            "headline_jaccard",
            [c["signal_class"] for c in candidates])

    def test_headline_jaccard_with_corroboration(self):
        current = record(
            rid(1), "Acme Corp raises full year guidance",
            canonical_url="https://wire.example.com/a1",
            tickers=["ACME"])
        old = record(
            rid(2), "Acme Corp raises full-year guidance",
            canonical_url="https://wire.example.com/a2",
            tickers=["ACME"],
            published="2026-12-31T10:00:00Z")
        candidates, _summary = self.derive(current, [prior(old)])
        jaccard = [c for c in candidates
                   if c["signal_class"] == "headline_jaccard"]
        self.assertEqual(len(jaccard), 1)
        self.assertIn("shared_ticker",
                      jaccard[0]["corroboration"])
        self.assertIn("shared_host", jaccard[0]["corroboration"])
        self.assertGreaterEqual(
            jaccard[0]["headline_jaccard"], 0.6)

    def test_aggregator_host_not_corroboration(self):
        current = record(
            rid(1), "Acme Corp raises full year guidance",
            canonical_url="https://news.google.com/rss/"
                          "articles/CBMiAAA")
        old = record(
            rid(2), "Acme Corp raises full-year guidance",
            canonical_url="https://news.google.com/rss/"
                          "articles/CBMiBBB",
            published="2026-12-31T10:00:00Z")
        candidates, _summary = self.derive(current, [prior(old)])
        self.assertEqual(candidates, [])

    def test_edgar_filer_name_current_filing(self):
        # STLA shape: current EDGAR generic title, prior
        # descriptive rewrite, tickers [] on both sides.
        current = record(
            rid(1), "6-K - Stellantis N.V. (0001605484) "
            "(Filer)",
            source="edgar", outlet_name="Stellantis N.V.",
            canonical_url=(
                "https://www.sec.gov/Archives/edgar/data/"
                "1605484/000160548426000114/"
                "0001605484-26-000114-index.htm"))
        old = record(
            rid(2), "Stellantis to sell US battery JV stake "
            "to Samsung SDI for $812 million - Reuters",
            source="finnhub", outlet_name="Reuters",
            published="2026-12-30T20:45:30Z")
        candidates, _summary = self.derive(current, [prior(old)])
        self.assertEqual(
            [c["signal_class"] for c in candidates],
            ["edgar_filer_name"])
        matched = candidates[0]["matched_tokens"]
        self.assertEqual([m["token"] for m in matched],
                         ["stellantis"])
        self.assertEqual(matched[0]["current_field"],
                         "outlet_name")
        self.assertEqual(matched[0]["prior_field"], "title")
        self.assertEqual(candidates[0]["tags"], [])

    def test_edgar_filer_name_prior_filing_and_cik_trap(self):
        # PBR shape: prior EDGAR filing (accession prefix
        # 0001292814 is NOT the filer CIK 1119639), current
        # rewrite. The accession number in a headline must not
        # match; the filer name must.
        current = record(
            rid(1), "Petrobras Concludes Acquisition of Stake "
            "in Jubarte Shared Reservoir",
            tickers=["PBR.A"], outlet_name="fiscal.ai")
        old = record(
            rid(2), "6-K - PETROBRAS - PETROLEO BRASILEIRO "
            "SA (0001119639) (Filer)",
            source="edgar",
            outlet_name="PETROBRAS - PETROLEO BRASILEIRO SA",
            canonical_url=(
                "https://www.sec.gov/Archives/edgar/data/"
                "1119639/000129281426005678/"
                "0001292814-26-005678-index.htm"),
            published="2026-12-30T16:59:51-05:00")
        candidates, _summary = self.derive(current, [prior(old)])
        filer = [c for c in candidates
                 if c["signal_class"] == "edgar_filer_name"]
        self.assertEqual(len(filer), 1)
        tokens = [m["token"] for m in filer[0]["matched_tokens"]]
        self.assertIn("petrobras", tokens)
        self.assertNotIn("1292814", tokens)
        self.assertNotIn("0001292814", tokens)

    def test_short_common_single_token_tagged(self):
        current = record(
            rid(1), "8-K - Acme Energy Group (0001234567) "
            "(Filer)",
            source="edgar", outlet_name="Acme Energy Group",
            canonical_url=(
                "https://www.sec.gov/Archives/edgar/data/"
                "1234567/000123456726000001/"
                "0001234567-26-000001-index.htm"))
        old = record(
            rid(2), "Energy prices climb on supply worries",
            published="2026-12-31T10:00:00Z")
        candidates, _summary = self.derive(current, [prior(old)])
        filer = [c for c in candidates
                 if c["signal_class"] == "edgar_filer_name"]
        self.assertEqual(len(filer), 1)
        self.assertIn("short_common_single_token",
                      filer[0]["tags"])

    def test_window_and_unparseable_and_zero_counts(self):
        current = record(
            rid(1), "Stellantis announces new chief executive",
            published="2026-12-31T12:00:00Z")
        stale = record(
            rid(2), "6-K - Stellantis N.V. (0001605484) "
            "(Filer)",
            source="edgar", outlet_name="Stellantis N.V.",
            published="2026-12-28T12:00:00Z")
        broken = record(
            rid(3), "6-K - Stellantis N.V. (0001605484) "
            "(Filer)",
            source="edgar", outlet_name="Stellantis N.V.",
            published="not-a-date")
        candidates, summary = self.derive(
            current, [prior(stale), prior(broken)])
        self.assertEqual(candidates, [])
        self.assertEqual(summary["counts_by_class"], {
            "headline_jaccard": 0, "company_numeric": 0,
            "edgar_filer_name": 0})
        self.assertEqual(
            summary["skipped_unparseable_published_pairs"], 1)
        self.assertEqual(summary["prior_accept_count"], 2)

    def test_below_pool_subject_sorted_footing(self):
        current = record(
            rid(9), "Stellantis announces new chief executive")
        old = record(
            rid(2), "6-K - Stellantis N.V. (0001605484) "
            "(Filer)",
            source="edgar", outlet_name="Stellantis N.V.",
            published="2026-12-31T10:00:00Z")
        candidates, _summary = self.derive(
            current, [prior(old)], bucket="below")
        self.assertEqual(candidates[0]["bucket"],
                         "not_selected_below_pool")
        self.assertIsNone(candidates[0]["pool_rank"])


class ReportSchemaTestCase(unittest.TestCase):
    def build(self, **over):
        current = record(
            rid(1), "Stellantis announces new chief executive")
        old = record(
            rid(2), "6-K - Stellantis N.V. (0001605484) "
            "(Filer)",
            source="edgar", outlet_name="Stellantis N.V.",
            published="2026-12-31T10:00:00Z")
        candidates, summary = derive_event_candidates(
            {rid(1): current}, [rid(1)], [], [prior(old)])
        summary["comparison_dates"] = [{
            "date": DATE, "status": "read",
            "briefs_loaded_count": 1,
            "run_gaps": []}]
        kwargs = dict(
            run_id=RUN, date_str=DATE,
            manifest_key=MANIFEST_KEY,
            reject_ids=[rid(9)],
            ranked_pool_ids=[rid(1)],
            below_pool_ids=[],
            rank_tie_break="merit_only",
            event_candidates=candidates,
            event_candidate_summary=summary)
        kwargs.update(over)
        return build_triage_report(**kwargs)

    def test_v7_round_trip(self):
        report = self.build()
        self.assertEqual(report["schema"], "triage-report/v9")
        parsed = parse_triage_report(
            serialize_triage_report(report),
            expected_date=DATE, expected_run_id=RUN)
        self.assertEqual(parsed["event_candidates"],
                         report["event_candidates"])
        self.assertEqual(parsed["event_candidate_summary"],
                         report["event_candidate_summary"])

    def test_counts_must_foot_including_zero(self):
        report = self.build()
        stored = json.loads(serialize_triage_report(report))
        stored["event_candidate_summary"]["counts_by_class"][
            "company_numeric"] = 1
        with self.assertRaises(DecisionIndexError):
            parse_triage_report(
                json.dumps(stored).encode("utf-8"),
                expected_date=DATE, expected_run_id=RUN)

    def test_verdict_vocabulary_per_class(self):
        report = self.build()
        stored = json.loads(serialize_triage_report(report))
        stored["event_candidates"][0]["verdict"] = \
            "same_filer_different_event"
        parsed = parse_triage_report(
            json.dumps(stored).encode("utf-8"),
            expected_date=DATE, expected_run_id=RUN)
        self.assertEqual(
            parsed["event_candidates"][0]["verdict"],
            "same_filer_different_event")
        stored["event_candidates"][0]["verdict"] = \
            "distinct_event"
        with self.assertRaises(DecisionIndexError):
            parse_triage_report(
                json.dumps(stored).encode("utf-8"),
                expected_date=DATE, expected_run_id=RUN)

    def test_legacy_v6_named_not_upgraded(self):
        report = self.build()
        stored = json.loads(serialize_triage_report(report))
        del stored["stale_drop_ids"]
        del stored["edgar_selection"]
        del stored["failure_decided_ids"]
        del stored["edgar_outcomes"]
        del stored["counts"]["stale_drop"]
        del stored["counts"]["failure_decided"]
        stored["schema"] = "triage-report/v6"
        del stored["event_candidates"]
        del stored["event_candidate_summary"]
        parsed = parse_triage_report(
            json.dumps(stored).encode("utf-8"),
            expected_date=DATE, expected_run_id=RUN)
        self.assertEqual(parsed["schema"], "triage-report/v6")
        self.assertEqual(parsed["event_candidates"], [])
        self.assertEqual(
            parsed["event_candidate_summary"],
            "not_recorded_legacy_schema")
        # Re-serializing a legacy report keeps v6 keys only.
        restored = json.loads(serialize_triage_report(parsed))
        self.assertEqual(restored["schema"],
                         "triage-report/v6")
        self.assertNotIn("event_candidates", restored)


if __name__ == "__main__":
    unittest.main()


class DispatchIntegrationTestCase(unittest.TestCase):
    """Prior accepts load from the decision index + prior run
    batches on the caps ledger; absent dates are named gaps."""

    def test_dispatch_derives_candidates_from_prior_brief(self):
        import os
        import tempfile
        from datetime import datetime, timezone

        from pipeline.ingest.decision_index import (
            build_index, build_run_entry, index_key,
            serialize_index)
        from pipeline.ingest.triage_actions import (
            LocalDirectoryStore, run_triage_dispatch)
        from pipeline.ingest.writer import NullWriter

        current = record(
            rid(1), "Stellantis announces new chief executive",
            canonical_url="https://example.com/current")
        old = record(
            rid(2), "6-K - Stellantis N.V. (0001605484) "
            "(Filer)",
            source="edgar", outlet_name="Stellantis N.V.",
            canonical_url=(
                "https://www.sec.gov/Archives/edgar/data/"
                "1605484/000160548426000114/"
                "0001605484-26-000114-index.htm"),
            published="2026-12-31T10:00:00Z")
        prior_run = "20261231T063101Z-b77bec37"
        files = {}
        for run_id, rec, started in (
                (RUN, current, "2026-12-31T17:30:56Z"),
                (prior_run, old, "2026-12-31T06:31:01Z")):
            manifest_key = "manifests/%s-%s.json" % (
                started.replace("-", "").replace(":", "")
                .replace("T", "T"), run_id)
            files[manifest_key] = {
                "run_id": run_id, "outcome": "success",
                "started_at": started,
                "sources": [{"source": rec["source"],
                             "record_ids":
                                 [rec["record_id"]]}],
                "objects": [{
                    "key": "normalized/%s/%s/batch-0001.json"
                           % (DATE, run_id),
                    "layer": "normalized", "records": 1}]}
            files["normalized/%s/%s/batch-0001.json"
                  % (DATE, run_id)] = {"records": [rec]}
            if run_id == prior_run:
                prior_manifest_key = manifest_key
        run_entry = build_run_entry(
            run_id=prior_run,
            manifest_key=prior_manifest_key,
            entries=[[rid(2), "sha256:" + "0" * 64, "brief"]],
            already_curated_count=0, date_str=DATE)
        index = build_index(
            date_str=DATE,
            generated_at="2026-12-31T12:00:00Z",
            runs=[run_entry])

        class Transport:
            def get(self, url, headers, timeout):
                return 404, {}, b""

        with tempfile.TemporaryDirectory() as root:
            for key, payload in files.items():
                path = os.path.join(root, key)
                os.makedirs(os.path.dirname(path),
                            exist_ok=True)
                with open(path, "w", encoding="utf-8") as fh:
                    json.dump(payload, fh)
            index_path = os.path.join(
                root, index_key(DATE))
            os.makedirs(os.path.dirname(index_path),
                        exist_ok=True)
            with open(index_path, "wb") as fh:
                fh.write(serialize_index(index))
            report = run_triage_dispatch(
                LocalDirectoryStore(root), Transport(),
                run_id=RUN, date_str=DATE,
                reject_ids=[], ranked_pool_ids=[rid(1)],
                below_pool_ids=[],
                rank_tie_break="merit_only",
                writer=NullWriter(), dry_run=True,
                now=datetime(2026, 12, 31, 18, 0,
                             tzinfo=timezone.utc))
        self.assertEqual(report["outcome"], "success")
        candidates = report["event_candidates"]
        self.assertEqual(
            [c["signal_class"] for c in candidates],
            ["edgar_filer_name"])
        self.assertEqual(candidates[0]["prior_run_id"],
                         prior_run)
        summary = report["event_candidate_summary"]
        self.assertEqual(summary["prior_accept_count"], 1)
        self.assertEqual(
            [(d["date"], d["status"])
             for d in summary["comparison_dates"]],
            [("2026-12-31", "read"),
             ("2026-12-30", "absent"),
             ("2026-12-29", "absent")])
        self.assertEqual(
            report["triage_report"]["schema"],
            "triage-report/v9")


class BlockFixTestCase(unittest.TestCase):
    """Data BLOCK @d9b9f88: named-gap guarantee + slug dates."""

    def derive(self, current, priors):
        return derive_event_candidates(
            {current["record_id"]: current},
            [current["record_id"]], [], priors)

    def test_dated_slug_urls_do_not_fire_company_numeric(self):
        current = record(
            rid(1), "RTX announces new chief executive",
            tickers=["RTX"],
            canonical_url=(
                "https://example.com/2027/01/02/"
                "rtx-announces-new-chief-executive"))
        old = record(
            rid(2), "RTX wins unrelated supply deal",
            tickers=["RTX"],
            canonical_url=(
                "https://example.com/2027/01/01/"
                "rtx-wins-unrelated-supply-deal"),
            published="2026-12-31T01:01:54Z")
        candidates, _summary = self.derive(
            current, [prior(old)])
        self.assertEqual(candidates, [])

    def test_hyphen_dated_slug_does_not_fire(self):
        current = record(
            rid(1), "RTX announces new chief executive",
            tickers=["RTX"],
            canonical_url=(
                "https://example.com/news/"
                "2027-01-02-rtx-announces-new-chief"))
        old = record(
            rid(2), "RTX wins unrelated supply deal",
            tickers=["RTX"],
            canonical_url=(
                "https://example.com/news/"
                "2027-01-01-rtx-wins-unrelated-deal"),
            published="2026-12-31T01:01:54Z")
        candidates, _summary = self.derive(
            current, [prior(old)])
        self.assertEqual(candidates, [])

    def test_slug_magnitude_figure_still_fires(self):
        current = record(
            rid(1), "RTX lands another defense contract",
            tickers=["RTX"],
            canonical_url=(
                "https://example.com/rtx-lands-45-million-"
                "defense-contract"))
        old = record(
            rid(2), "RTX Wins $45 Million Defense Contract",
            tickers=["RTX"],
            canonical_url="https://example.com/rtx-wins",
            published="2026-12-31T01:01:54Z")
        candidates, _summary = self.derive(
            current, [prior(old)])
        self.assertEqual(
            [c["signal_class"] for c in candidates],
            ["company_numeric"])

    def test_non_dict_provenance_does_not_crash_derive(self):
        current = record(
            rid(1), "Stellantis announces new chief executive")
        old = record(
            rid(2), "6-K - Stellantis N.V. (0001605484) "
            "(Filer)",
            source="edgar", outlet_name="Stellantis N.V.",
            published="2026-12-31T10:00:00Z")
        old["provenance"] = "not-a-dict"
        current["provenance"] = ["also", "not"]
        candidates, _summary = self.derive(
            current, [prior(old)])
        self.assertEqual(
            [c["signal_class"] for c in candidates],
            ["edgar_filer_name"])

    def _load(self, store):
        from pipeline.ingest.caps import CapCounter
        from pipeline.ingest.triage_actions import (
            _load_prior_accepts)
        return _load_prior_accepts(
            store, CapCounter(), date_str=DATE, run_id=RUN)

    def _index_store(self, manifest_body):
        from pipeline.ingest.decision_index import (
            build_index, build_run_entry, index_key,
            serialize_index)
        from pipeline.ingest.writer import (
            R2StoreError, StoreObjectAbsent)
        prior_run = "20261231T063101Z-b77bec37"
        manifest_key = ("manifests/20261231T063101Z-%s.json"
                        % prior_run)
        entry = build_run_entry(
            run_id=prior_run, manifest_key=manifest_key,
            entries=[[rid(2), "sha256:" + "0" * 64, "brief"]],
            already_curated_count=0, date_str=DATE)
        index = build_index(
            date_str=DATE,
            generated_at="2026-12-31T12:00:00Z", runs=[entry])
        bodies = {index_key(DATE): serialize_index(index)}

        class Store:
            def get_object(self, key):
                if key == manifest_key:
                    if isinstance(manifest_body, Exception):
                        raise manifest_body
                    return manifest_body
                if key in bodies:
                    return bodies[key]
                raise StoreObjectAbsent(key)

        return Store(), prior_run

    def test_store_error_on_index_is_named_gap(self):
        from pipeline.ingest.decision_index import index_key
        from pipeline.ingest.writer import (
            R2StoreError, StoreObjectAbsent)

        class Store:
            def get_object(self, key):
                if key == index_key(DATE):
                    raise R2StoreError("transient read failure")
                raise StoreObjectAbsent(key)

        accepts, states = self._load(Store())
        self.assertEqual(accepts, [])
        self.assertEqual(states[0]["status"], "unreadable_gap")
        self.assertTrue(any(
            "index_unreadable" in gap
            for gap in states[0]["run_gaps"]))

    def test_store_error_on_manifest_is_named_gap(self):
        from pipeline.ingest.writer import R2StoreError
        store, prior_run = self._index_store(
            R2StoreError("transient read failure"))
        accepts, states = self._load(store)
        self.assertEqual(accepts, [])
        self.assertTrue(any(
            gap == "%s:store_unreadable" % prior_run
            for gap in states[0]["run_gaps"]))

    def test_non_dict_manifest_is_named_gap(self):
        store, prior_run = self._index_store(b"[1, 2, 3]")
        accepts, states = self._load(store)
        self.assertEqual(accepts, [])
        self.assertTrue(any(
            gap == "%s:manifest_malformed" % prior_run
            for gap in states[0]["run_gaps"]))
