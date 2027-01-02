"""E2E step 3: fault injection on the fake store.

Primary ordering (#pipeline ts 1798650407.341049): the
fault-injection set -- partial supersede landing, shifted
partition with/without the flag, malformed log name -- on
the fake store, closing Data's two #386 nits first
(captured source="none" check; weak/list ETag
conditionals, #prs thread ts 1798649006.516689) since they
bind before conditional-writer reliance. No captured
fixtures: that stays Ben-gated on the fixture-bodies
question, so the scenario replays the synthetic
google-news-basic.xml only.

Unlike the dict-store unit tests for the same guards
(test_ingest_triage_actions / test_ingest_superseding_
partition), these run the real writer/store/transport
stack over shared fake state, and the partial landing is
stranded by an injected transport 500 on the superseding
report Put -- log v1 landed, report v1 absent -- then
recovered by re-dispatch, exactly the Dec 27 repair shape
(#373 guard, #378 log-ahead completion) rehearsed end to
end. Test-layer only; merging enables/schedules/writes
nothing.
"""
import os
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest.caps import CapCounter  # noqa: E402
from pipeline.ingest.close_actions import (  # noqa: E402
    run_close_dispatch,
)
from pipeline.ingest.cross_tick_dedupe import (  # noqa: E402
    superseding_headline_log_name,
)
from pipeline.ingest.decision_index import (  # noqa: E402
    superseding_triage_report_key,
    triage_report_key,
)
from pipeline.ingest.headline_triage import (  # noqa: E402
    curated_accepted_key,
    curated_rejects_key,
)
from pipeline.ingest.run import run_ingest  # noqa: E402
from pipeline.ingest.triage_actions import (  # noqa: E402
    TriageActionsError,
    run_triage_dispatch,
)
from pipeline.tests.e2e_harness import (  # noqa: E402
    FAKE_ENV,
    ArticleTransport,
    FakeR2Transport,
    FakeStore,
    FixtureFeedTransport,
    validate_provenance_stamp,
)
from pipeline.tests.helpers import google_only_registry  # noqa: E402

TICK = datetime(2026, 12, 30, 15, 0, tzinfo=timezone.utc)
RUN = "20261230T150000Z-e2e00001"
DATE = "2026-12-30"


class FaultInjectionTestCase(unittest.TestCase):
    """Ingest + triage v0 over shared fake state per test.

    V0 partition: reject a, ranked pool b (scraped), below
    pool c. The shifted partition moves c below-pool ->
    pool and b pool -> below-pool, reject a unchanged --
    the Dec 27 shape (a valid second pass deciding outside
    the standing partition) at three-item scale.
    """

    def setUp(self):
        self.fake = FakeStore(TICK)
        report = run_ingest(
            registry=google_only_registry(),
            transport=FixtureFeedTransport(
                "google-news-basic.xml"),
            now=TICK, run_id=RUN, mode="write",
            writes_enabled=True, environ=dict(FAKE_ENV),
            r2_transport=self.fake.transport,
            r2_clock=lambda: self.fake.now,
            sleep=lambda seconds: None)
        self.assertEqual(report["outcome"], "success", report)
        self.a, self.b, self.c = \
            report["manifest"]["sources"][0]["record_ids"]
        self.article = ArticleTransport()
        triage = self.triage(
            reject_ids=[self.a], ranked_pool_ids=[self.b],
            below_pool_ids=[self.c])
        self.assertEqual(triage["partition_version"], 0)
        self.log_v0 = curated_rejects_key(DATE, RUN)
        self.report_v0 = triage_report_key(DATE, RUN)
        self.log_v1 = "%s/%s" % (
            self.log_v0.rsplit("/", 1)[0],
            superseding_headline_log_name(1))
        self.report_v1 = superseding_triage_report_key(
            DATE, RUN, 1)
        self.originals = {
            key: self.fake.transport.objects[key][0]
            for key in (self.log_v0, self.report_v0)}

    def triage(self, **kwargs):
        caps = CapCounter()
        kwargs.setdefault("rank_tie_break", "e2e-fault")
        kwargs.setdefault("audit_sample_size", 1)
        return run_triage_dispatch(
            self.fake.store(caps), self.article,
            run_id=RUN, date_str=DATE,
            writer=self.fake.writer(caps), dry_run=False,
            now=TICK, **kwargs)

    def shifted(self, **kwargs):
        return self.triage(
            reject_ids=[self.a], ranked_pool_ids=[self.c],
            below_pool_ids=[self.b], **kwargs)

    def snapshot(self):
        return {key: body for key, (body, _modified)
                in self.fake.transport.objects.items()}

    def assert_originals_preserved(self):
        for key, body in self.originals.items():
            self.assertEqual(
                self.fake.transport.objects[key][0], body, key)

    def test_shifted_partition_without_flag_fails_closed(self):
        before = self.snapshot()
        fetches = len(self.article.calls)
        with self.assertRaises(TriageActionsError) as ctx:
            self.shifted()
        self.assertEqual(ctx.exception.reason,
                         "shifted_partition_requires_supersede")
        # Fail closed means no Put and no scrape: the
        # standing partition is byte-identical and no
        # superseding object exists to decide against.
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(len(self.article.calls), fetches)
        self.assertNotIn(self.log_v1, self.fake.keys())
        self.assertNotIn(self.report_v1, self.fake.keys())

    def test_shifted_partition_with_flag_lands_v1_pair(self):
        report = self.shifted(supersede_partition=True)
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(report["partition_version"], 1)
        self.assertEqual(report["superseded_partition_version"], 0)
        self.assertEqual(report["rejects_key"], self.log_v1)
        self.assertEqual(report["triage_report_key"],
                         self.report_v1)
        self.assertIn(self.log_v1, self.fake.keys())
        self.assertIn(self.report_v1, self.fake.keys())
        self.assert_originals_preserved()
        # The shifted pool survivor is scraped under v1.
        self.assertIn("bodies/%s/%s.txt" % (DATE, self.c),
                      self.fake.keys())
        # Readers select the v1 pair: brief the v1 pool
        # survivor and close -- exact cover against v1
        # (b below-pool undecided, never indexed), where
        # v0 would leave b pool-undecided and c unaccounted
        # as a brief.
        caps = CapCounter()
        self.fake.writer(caps).put(
            curated_accepted_key(DATE, RUN, self.c),
            b"fault brief\n")
        close = run_close_dispatch(
            self.fake.store(caps), run_id=RUN, date_str=DATE,
            writer=self.fake.writer(caps), dry_run=False,
            now=TICK)
        self.assertEqual(close["counts"], {
            "headline_reject": 1, "brief": 1, "body_reject": 0, "stale_drop": 0, "failure_decided": 0})
        self.assertEqual(close["below_pool_count"], 1)
        self.assertEqual(close["pool_undecided_count"], 0)

    def test_partial_supersede_landing_recovers(self):
        # Inject the strand: log v1 Put lands, report v1
        # Put 500s. The dispatch aborts before scrape, so
        # the shifted pool survivor has no body yet.
        self.fake.transport.fail_next_put(self.report_v1)
        with self.assertRaises(TriageActionsError) as ctx:
            self.shifted(supersede_partition=True)
        self.assertEqual(ctx.exception.reason,
                         "triage_report_put_failed")
        self.assertIn(self.log_v1, self.fake.keys())
        self.assertNotIn(self.report_v1, self.fake.keys())
        self.assertNotIn("bodies/%s/%s.txt" % (DATE, self.c),
                         self.fake.keys())
        self.assert_originals_preserved()
        stranded_log = self.fake.transport.objects[
            self.log_v1][0]
        # An identical-partition (v0) repair must not paper
        # over the log-ahead pair.
        with self.assertRaises(TriageActionsError) as ctx:
            self.triage(reject_ids=[self.a],
                        ranked_pool_ids=[self.b],
                        below_pool_ids=[self.c])
        self.assertEqual(ctx.exception.reason,
                         "decision_index_disagreement")
        self.assertNotIn(self.report_v1, self.fake.keys())
        # Re-dispatching the same sanctioned supersede
        # completes the pair: standing log verified
        # byte-identical to the submitted log, report lands
        # beside it, scrape proceeds.
        report = self.shifted(supersede_partition=True)
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(report["partition_version"], 1)
        self.assertIn(self.report_v1, self.fake.keys())
        self.assertEqual(
            self.fake.transport.objects[self.log_v1][0],
            stranded_log)
        self.assertIn("bodies/%s/%s.txt" % (DATE, self.c),
                      self.fake.keys())
        self.assert_originals_preserved()

    def test_partial_supersede_differing_log_ahead_refused(self):
        # A log-ahead whose content is not this dispatch's
        # log is another partition's landing: refuse loud,
        # never overwrite it to force a pair.
        self.fake.writer().put(self.log_v1, b"not our log\n")
        before = self.snapshot()
        with self.assertRaises(TriageActionsError) as ctx:
            self.shifted(supersede_partition=True)
        self.assertEqual(ctx.exception.reason,
                         "decision_index_disagreement")
        self.assertEqual(self.snapshot(), before)
        self.assertNotIn(self.report_v1, self.fake.keys())

    def test_malformed_log_name_refused_no_writes(self):
        malformed = "%s/rejects-headline.superseding-x.txt" % (
            self.log_v0.rsplit("/", 1)[0])
        self.fake.writer().put(malformed, b"junk\n")
        before = self.snapshot()
        fetches = len(self.article.calls)
        # Both entry paths that select the standing log --
        # identical-partition repair and sanctioned
        # supersede -- refuse the malformed name by name,
        # before any Put or scrape.
        for dispatch in (
                lambda: self.triage(
                    reject_ids=[self.a],
                    ranked_pool_ids=[self.b],
                    below_pool_ids=[self.c]),
                lambda: self.shifted(supersede_partition=True)):
            with self.assertRaises(TriageActionsError) as ctx:
                dispatch()
            self.assertEqual(ctx.exception.reason,
                             "decision_index_disagreement")
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(len(self.article.calls), fetches)


class HarnessNitTestCase(unittest.TestCase):
    """Data's two #386 nits, closed before reliance."""

    def test_captured_source_none_refused(self):
        captured = {
            "kind": "captured", "source": "example feed",
            "capture_date": "2026-12-30",
            "capture_vantage": "Actions runner",
            "terms_reading": "paper use reading recorded",
        }
        validate_provenance_stamp("x.xml", captured)
        for source in ("none", "None -- not recorded",
                       "  none"):
            with self.assertRaises(AssertionError, msg=source):
                validate_provenance_stamp(
                    "x.xml", dict(captured, source=source))

    def test_weak_and_list_etag_conditionals(self):
        transport = FakeR2Transport(TICK)
        url = "https://r2.example.test/bucket/key.txt"
        status, headers, _ = transport(
            "PUT", url, {}, b"one", 5)
        self.assertEqual(status, 200)
        etag = headers["ETag"]
        weak = "W/" + etag
        # If-None-Match weak-compares over a list: the weak
        # form of the stored tag anywhere in the list
        # refuses, object untouched.
        status, _, _ = transport(
            "PUT", url,
            {"if-none-match": '"stale", %s' % weak}, b"two", 5)
        self.assertEqual(status, 412)
        # A list with no matching tag lands.
        status, headers, _ = transport(
            "PUT", url,
            {"if-none-match": '"stale", W/"also-stale"'},
            b"two", 5)
        self.assertEqual(status, 200)
        etag = headers["ETag"]
        weak = "W/" + etag
        # If-Match strong-compares: the weak form never
        # matches, even alone or in a list.
        for value in (weak, '"stale", %s' % weak):
            status, _, _ = transport(
                "PUT", url, {"if-match": value}, b"three", 5)
            self.assertEqual(status, 412, value)
        # A strong match anywhere in the list lands.
        status, _, _ = transport(
            "PUT", url, {"if-match": '"stale", %s' % etag},
            b"three", 5)
        self.assertEqual(status, 200)
        status, _, body = transport("GET", url, {}, None, 5)
        self.assertEqual((status, body), (200, b"three"))
        # Malformed conditionals refuse 400, never land.
        for headers_in in ({"if-none-match": "not-an-etag"},
                           {"if-match": '"unterminated'}):
            status, _, _ = transport(
                "PUT", url, headers_in, b"four", 5)
            self.assertEqual(status, 400, headers_in)
        status, _, body = transport("GET", url, {}, None, 5)
        self.assertEqual((status, body), (200, b"three"))
        # HEAD absent: 404 with no body; GET absent keeps
        # the S3 error body.
        absent = "https://r2.example.test/bucket/absent"
        status, _, body = transport("HEAD", absent, {}, None, 5)
        self.assertEqual((status, body), (404, b""))
        status, _, body = transport("GET", absent, {}, None, 5)
        self.assertEqual(status, 404)
        self.assertIn(b"NoSuchKey", body)


if __name__ == "__main__":
    unittest.main()
