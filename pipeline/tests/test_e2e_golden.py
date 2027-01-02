"""E2E steps 1-2: fake-store harness + golden scenario.

Data's E2E report (#ops ts 1798613232.484769) step 1, with
QA's additions (ts 1798613802.957419) bound in: the golden
scenario asserts the unchosen pile (headline rejects,
below-pool, deterministic audit sample) footing and
reproducing across tick 2, not just briefs, and every
replayed fixture carries a provenance stamp. No body
fixture is captured or replayed (Ben-gated); the scenario
replays the synthetic google-news-basic.xml only.

The flow is the real code over shared fake state, two
sequential ticks: ingest (write) -> triage (reject / pool /
below-pool, survivor scraped) -> decide (brief Put) ->
re-ingest the same feed -> dedupe -> triage tick 2 with
the already_curated bucket. already_curated > 0 end-to-end
and the exact-cover partition footing on both ticks are
the assertions single-run unit tests structurally cannot
make.

Step 2 (QA, Primary queue call #pipeline
ts 1798643188.284169) closes Data's three #382 nits
(#prs thread ts 1798638268.001649): provenance stamp
contents are validated (a captured fixture cannot replay
with capture_date=None), decide runs the real close
dispatch over the fake store and prior_undecided is
derived from the persisted triage report + accepted/
listing instead of hand-fed, and the fake transport
honours conditional PUT / HEAD / delete-outcome semantics.
Still test-layer only; no body fixture is captured.
"""
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest.caps import CapCounter  # noqa: E402
from pipeline.ingest.close_actions import (  # noqa: E402
    run_close_dispatch,
)
from pipeline.ingest.decision_index import (  # noqa: E402
    parse_triage_report,
    triage_report_key,
)
from pipeline.ingest.headline_triage import (  # noqa: E402
    curated_accepted_key,
)
from pipeline.ingest.dedupe_actions import (  # noqa: E402
    run_dedupe_dispatch,
)
from pipeline.ingest.run import run_ingest  # noqa: E402
from pipeline.ingest.triage_actions import (  # noqa: E402
    run_triage_dispatch,
)
from pipeline.tests.e2e_harness import (  # noqa: E402
    FAKE_ENV,
    FIXTURE_PROVENANCE,
    ArticleTransport,
    FakeR2Transport,
    FakeStore,
    FixtureFeedTransport,
    validate_provenance_stamp,
)
from pipeline.tests.helpers import google_only_registry  # noqa: E402

TICK1 = datetime(2026, 12, 30, 15, 0, tzinfo=timezone.utc)
TICK2 = TICK1 + timedelta(minutes=15)
RUN1 = "20261230T150000Z-e2e00001"
RUN2 = "20261230T151500Z-e2e00002"
DATE = "2026-12-30"


class GoldenMultiRunTestCase(unittest.TestCase):
    def setUp(self):
        self.fake = FakeStore(TICK1)

    def ingest(self, now, run_id):
        self.fake.now = now
        return run_ingest(
            registry=google_only_registry(),
            transport=FixtureFeedTransport(
                "google-news-basic.xml"),
            now=now, run_id=run_id, mode="write",
            writes_enabled=True, environ=dict(FAKE_ENV),
            r2_transport=self.fake.transport,
            r2_clock=lambda: self.fake.now,
            sleep=lambda seconds: None)

    def triage(self, now, run_id, **kwargs):
        self.fake.now = now
        caps = CapCounter()
        kwargs.setdefault("audit_sample_size", 1)
        return run_triage_dispatch(
            self.fake.store(caps), ArticleTransport(),
            run_id=run_id, date_str=DATE,
            writer=self.fake.writer(caps), dry_run=False,
            now=now, **kwargs)

    def test_golden_two_tick_scenario(self):
        # Tick 1 ingest: 3 synthetic items land in fake R2
        # through the real writer (claim + raw + normalized
        # + manifest).
        report1 = self.ingest(TICK1, RUN1)
        self.assertEqual(report1["outcome"], "success", report1)
        self.assertEqual(report1["writes_attempted"], 4)
        ids = report1["manifest"]["sources"][0]["record_ids"]
        self.assertEqual(len(ids), 3)
        reject_id, pool_id, below_id = ids

        # Tick 1 triage: one headline reject, one ranked-pool
        # survivor (scraped to bodies/), one below-pool --
        # the unchosen pile is two of the three buckets.
        triage1 = self.triage(
            TICK1, RUN1, reject_ids=[reject_id],
            ranked_pool_ids=[pool_id],
            below_pool_ids=[below_id],
            rank_tie_break="e2e-golden")
        self.assertEqual(triage1["outcome"], "success")
        self.assertEqual(triage1["completeness"], {
            "items_seen": 3, "headline_rejects": 1,
            "ranked_pool": 1, "survivors": 1,
            "not_selected_below_pool": 1,
            "already_curated": 0, "stale_drop": 0, "complete": True})
        self.assertEqual(triage1["scrape"]["scraped"], 1)
        self.assertIn("bodies/%s/%s.txt" % (DATE, pool_id),
                      self.fake.keys())
        # Unchosen pile, tick 1: audit sample is the
        # deterministic pick from each stratum.
        self.assertEqual(triage1["audit_sample_ids"], [reject_id])
        self.assertEqual(
            triage1["audit_sample_below_pool_ids"], [below_id])
        self.assertEqual(
            triage1["false_negative_sampling"]["denominators"],
            {"headline_rejects": 1,
             "not_selected_below_pool": 1})

        # Decide (step 2, real curation write path): the
        # pool survivor is briefed under the production
        # accepted/ key, then the real close dispatch
        # exact-covers the folder against the persisted
        # triage report and indexes the run -- no simulated
        # decide. Below-pool stays undecided (count-only,
        # never indexed).
        self.fake.now = TICK1
        brief_key = curated_accepted_key(DATE, RUN1, pool_id)
        self.fake.writer().put(brief_key, b"golden brief\n")
        self.assertIn(brief_key, self.fake.keys("curated/"))
        close_caps = CapCounter()
        close = run_close_dispatch(
            self.fake.store(close_caps), run_id=RUN1,
            date_str=DATE, writer=self.fake.writer(close_caps),
            dry_run=False, now=TICK1)
        self.assertEqual(close["counts"], {
            "headline_reject": 1, "brief": 1, "body_reject": 0, "stale_drop": 0, "failure_decided": 0})
        self.assertEqual(close["below_pool_count"], 1)
        self.assertEqual(close["pool_undecided_count"], 0)
        self.assertEqual(close["entries"], 2)
        self.assertIn(close["index_key"], self.fake.keys())
        # Re-closing the identical run is an idempotent
        # no-op through the same real path (no second Put).
        reclose_caps = CapCounter()
        reclose = run_close_dispatch(
            self.fake.store(reclose_caps), run_id=RUN1,
            date_str=DATE,
            writer=self.fake.writer(reclose_caps),
            dry_run=False, now=TICK1)
        self.assertEqual(reclose["outcome"], "idempotent_noop")
        self.assertEqual(reclose["writes_attempted"], 0)

        # Resurface derivation (step 2): prior_undecided is
        # read back from the persisted triage report --
        # below-pool IDs plus ranked-pool IDs with no
        # accepted/ brief -- never hand-fed to tick 2.
        persisted = parse_triage_report(
            self.fake.read_store().get_object(
                triage_report_key(DATE, RUN1)),
            expected_date=DATE, expected_run_id=RUN1)
        briefed = {key.rsplit("/", 1)[-1][:-len(".txt")]
                   for key in self.fake.keys(
                       "curated/%s/%s/accepted/" % (DATE, RUN1))}
        prior_undecided = sorted(
            set(persisted["not_selected_below_pool_ids"])
            | (set(persisted["ranked_pool_ids"]) - briefed))
        self.assertEqual(prior_undecided, [below_id])

        # Tick 2: the same feed re-ingests to the same IDs.
        report2 = self.ingest(TICK2, RUN2)
        self.assertEqual(report2["outcome"], "success", report2)
        self.assertEqual(
            report2["manifest"]["sources"][0]["record_ids"], ids)
        self.assertEqual(
            report2["manifest"]["sources"][0]["content_hashes"],
            report1["manifest"]["sources"][0]["content_hashes"])

        # Dedupe over shared state: reject + brief are
        # already curated (> 0 end-to-end, the canary-only
        # discovery this harness exists to pin); below-pool
        # was never decided, so it resurfaces as new.
        self.fake.now = TICK2
        dedupe = run_dedupe_dispatch(
            self.fake.read_store(), run_id=RUN2, date_str=DATE,
            now=TICK2)
        self.assertEqual(dedupe["outcome"], "success")
        self.assertEqual(dedupe["already_curated"], 2)
        self.assertEqual(sorted(dedupe["already_curated_ids"]),
                         sorted([reject_id, pool_id]))
        self.assertEqual(dedupe["already_curated_by_kind"], {
            "headline_reject": 1, "brief": 1, "body_reject": 0, "stale_drop": 0, "failure_decided": 0})
        self.assertEqual(dedupe["new_ids"], [below_id])
        self.assertEqual(
            sorted(set(prior_undecided) & set(ids)),
            dedupe["new_ids"])
        self.assertEqual(dedupe["writes_attempted"], 0)
        self.assertTrue(dedupe["complete"])

        # Tick 2 triage: exact cover foots with the
        # already_curated bucket, and the unchosen pile
        # reproduces -- the below-pool ID is back, counted
        # as resurfaced, and the audit sample picks it again
        # deterministically.
        triage2 = self.triage(
            TICK2, RUN2, reject_ids=[], ranked_pool_ids=[],
            below_pool_ids=[below_id],
            already_curated_ids=dedupe["already_curated_ids"],
            prior_undecided_ids=prior_undecided)
        self.assertEqual(triage2["outcome"], "success")
        self.assertEqual(triage2["completeness"], {
            "items_seen": 3, "headline_rejects": 0,
            "ranked_pool": 0, "survivors": 0,
            "not_selected_below_pool": 1,
            "already_curated": 2, "stale_drop": 0, "complete": True})
        self.assertEqual(triage2["resurface_ids"], [below_id])
        self.assertEqual(triage2["resurface_count"], 1)
        self.assertEqual(
            triage2["audit_sample_below_pool_ids"],
            triage1["audit_sample_below_pool_ids"])
        self.assertEqual(triage2["audit_sample_ids"], [])

    def test_fixture_without_provenance_refused(self):
        with self.assertRaises(AssertionError):
            FixtureFeedTransport("google-news-duplicates.xml")
        stamp = FIXTURE_PROVENANCE["google-news-basic.xml"]
        self.assertEqual(
            sorted(stamp),
            ["capture_date", "capture_vantage", "kind",
             "source", "terms_reading"])
        validate_provenance_stamp("google-news-basic.xml", stamp)

    def test_provenance_stamp_contents_validated(self):
        # Data #382 nit 1: presence is not provenance. A
        # captured stamp must carry a real date and honest
        # vantage/terms; only synthetic may lack a date.
        captured = {
            "kind": "captured", "source": "example feed",
            "capture_date": "2026-12-30",
            "capture_vantage": "Actions runner",
            "terms_reading": "paper use reading recorded",
        }
        validate_provenance_stamp("x.xml", captured)
        bad = [
            dict(captured, capture_date=None),
            dict(captured, capture_date="30/12/2026"),
            dict(captured, capture_date="2026-2-3"),
            dict(captured, terms_reading="none relied on"),
            dict(captured, capture_vantage="  "),
            dict(captured, source=""),
            dict(captured, kind="synthetic"),
            dict(captured, kind="recorded"),
            {k: v for k, v in captured.items() if k != "kind"},
        ]
        for stamp in bad:
            with self.assertRaises(AssertionError, msg=repr(stamp)):
                validate_provenance_stamp("x.xml", stamp)

    def test_fake_transport_conditional_and_head_fidelity(self):
        # Data #382 nit 3: a future create-only writer must
        # not pass here while overwriting in R2.
        transport = FakeR2Transport(TICK1)
        url = "https://r2.example.test/bucket/key.txt"
        status, headers, _ = transport(
            "PUT", url, {"if-none-match": "*"}, b"one", 5)
        self.assertEqual(status, 200)
        etag = headers["ETag"]
        status, _, _ = transport(
            "PUT", url, {"if-none-match": "*"}, b"two", 5)
        self.assertEqual(status, 412)
        status, _, body = transport("GET", url, {}, None, 5)
        self.assertEqual((status, body), (200, b"one"))
        status, _, _ = transport(
            "PUT", url, {"if-match": '"stale"'}, b"two", 5)
        self.assertEqual(status, 412)
        status, headers, _ = transport(
            "PUT", url, {"if-match": etag}, b"two", 5)
        self.assertEqual(status, 200)
        self.assertNotEqual(headers["ETag"], etag)
        # HEAD: existence + metadata, no body; absent is 404.
        status, headers, body = transport("HEAD", url, {}, None, 5)
        self.assertEqual(status, 200)
        self.assertEqual(body, b"")
        self.assertEqual(headers["Content-Length"], "3")
        status, _, _ = transport(
            "HEAD", "https://r2.example.test/bucket/absent", {},
            None, 5)
        self.assertEqual(status, 404)
        # DELETE is S3-faithful 204 either way, but the
        # outcome distinguishes real from no-op.
        status, _, _ = transport("DELETE", url, {}, None, 5)
        self.assertEqual(status, 204)
        status, _, _ = transport("DELETE", url, {}, None, 5)
        self.assertEqual(status, 204)
        self.assertEqual(transport.delete_outcomes,
                         [("key.txt", True), ("key.txt", False)])

    def test_fake_transport_records_no_headers(self):
        self.ingest(TICK1, RUN1)
        for call in self.fake.transport.calls:
            self.assertEqual(len(call), 2, call)
            self.assertNotIn("Authorization", call[1])


if __name__ == "__main__":
    unittest.main()
