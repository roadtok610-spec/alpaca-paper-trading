"""Offline fixture tests for decision-index slice 3 (backfill).

Primary slicing ruling #pipeline ts 1798214721.744649, design
note section 5: one date per dispatch, re-derive that date's
index from the run folders (reject log R + manifest D + triage
report T per run, +1 existing-index read + guard read; 290 worst
at full q15, own caps ledger, projection refused over cap).
Every indexed folder passes the section-3 exact cover; a
pre-report folder indexes only when headline + brief +
body-reject exact-cover its manifest (already_curated proven
zero), else the date refuses loud
``decision_index_backfill_incomplete`` naming the run. Young
pending folders are excluded and named, staying pending; a
folder past the pending bound that does not exact-cover blocks
the write. Backfill never writes fewer runs than the existing
index and disagreement with existing entries fails loud.
Dormant: same CURATION_WRITES_ENABLED gate as close/triage;
dry-run holds no credentials and writes nothing.
"""
import json
import os
import re
import unittest
from datetime import datetime, timedelta, timezone

from pipeline.ingest.backfill_actions import (
    BackfillActionsError,
    run_backfill_dispatch,
)
from pipeline.ingest.caps import CapCounter
from pipeline.ingest.decision_index import (
    build_closed_run,
    build_index,
    build_triage_report,
    index_key,
    parse_index,
    serialize_index,
    serialize_triage_report,
    triage_report_key,
)
from pipeline.ingest.writer import NullWriter, StoreObjectAbsent

DATE = "2026-12-25"
NOW = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
RUN_A = "20261225T090000Z-aaaa0001"
RUN_B = "20261225T091500Z-bbbb0002"
RUN_YOUNG = "20261225T114500Z-cccc0003"
REPO_ROOT = os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))))


def rid(n):
    return "%064x" % n


def chash(n):
    return "sha256:%064x" % (1000 + n)


def manifest_key(run_id):
    return "manifests/%s-%s.json" % (run_id[:16], run_id)


class FakeStore:
    """list_page/get_object over a dict, R2-adapter listing shape."""

    def __init__(self, objects, ages=None, page_size=None):
        self.objects = dict(objects)
        self.ages = ages or {}
        self.gets = []
        self.page_size = page_size

    def list_page(self, prefix, continuation_token=None):
        keys = sorted(k for k in self.objects
                      if k.startswith(prefix))
        start = int(continuation_token or 0)
        if self.page_size:
            page_keys = keys[start:start + self.page_size]
            next_token = (str(start + self.page_size)
                          if start + self.page_size < len(keys)
                          else None)
        else:
            page_keys, next_token = keys, None
        return {"objects": [
            {"key": k, "size": len(self.objects[k]),
             "last_modified": self.ages.get(
                 k, NOW - timedelta(hours=3))}
            for k in page_keys],
            "continuation_token": next_token}

    def get_object(self, key):
        self.gets.append(key)
        if key not in self.objects:
            raise StoreObjectAbsent(key)
        return self.objects[key]


class FakeRealWriter:
    is_real_r2_writer = True

    def __init__(self):
        self.caps = CapCounter()
        self.puts = []
        self.writes_attempted = 0

    def put(self, key, body, content_type=None):
        self.caps.reserve(class_a=1, put=1, bytes_=len(body))
        self.writes_attempted += 1
        self.puts.append((key, body))
        return {"key": key, "size": len(body)}


def seed_run(objects, ages, run_id, base, *, report=True,
             age_minutes=180, manifest_ids=None,
             reject_ids=None, survivor_ids=None, already_ids=None,
             brief_ids=None, body_ids=None, log_ids="same",
             ranked_pool_ids=None, below_pool_ids=None):
    """One run folder + manifest (+ triage report) in the store.

    Default partition of manifest ids base+1..base+6: headline
    rejects +1,+2; survivors +3 (brief), +4 (body reject);
    already_curated +5,+6.
    """
    ids = manifest_ids if manifest_ids is not None \
        else list(range(base + 1, base + 7))
    rejects = reject_ids if reject_ids is not None \
        else [base + 1, base + 2]
    survivors = survivor_ids if survivor_ids is not None \
        else [base + 3, base + 4]
    already = already_ids if already_ids is not None \
        else [base + 5, base + 6]
    briefs = brief_ids if brief_ids is not None else [base + 3]
    bodies = body_ids if body_ids is not None else [base + 4]
    started = "%s-%s-%sT%s:%s:%sZ" % (
        run_id[0:4], run_id[4:6], run_id[6:8],
        run_id[9:11], run_id[11:13], run_id[13:15])
    objects[manifest_key(run_id)] = json.dumps({
        "run_id": run_id, "outcome": "success",
        "started_at": started,
        "sources": [{
            "source": "google-news-earnings-guidance",
            "record_ids": [rid(i) for i in ids],
            "content_hashes": [chash(i) for i in ids],
        }],
    }).encode()
    if report:
        if ranked_pool_ids is not None:
            # triage-report/v2 with ranked pool + below-pool.
            report_obj = build_triage_report(
                run_id=run_id, date_str=DATE,
                manifest_key=manifest_key(run_id),
                reject_ids=[rid(i) for i in rejects],
                ranked_pool_ids=[rid(i)
                                 for i in ranked_pool_ids],
                below_pool_ids=[rid(i) for i in
                                (below_pool_ids or [])],
                already_curated_ids=[rid(i) for i in already],
                rank_tie_break="headline_merit_only")
        else:
            report_obj = build_triage_report(
                run_id=run_id, date_str=DATE,
                manifest_key=manifest_key(run_id),
                reject_ids=[rid(i) for i in rejects],
                survivor_ids=[rid(i) for i in survivors],
                already_curated_ids=[rid(i) for i in already])
        objects[triage_report_key(DATE, run_id)] = \
            serialize_triage_report(report_obj)
    folder = "curated/%s/%s" % (DATE, run_id)
    folder_keys = []
    logs = rejects if log_ids == "same" else log_ids
    if logs is not None:
        key = folder + "/rejected/rejects-headline.txt"
        objects[key] = "".join(
            "%s | Headline %d | Outlet | "
            "2026-12-25T08:00:00Z | REJECT-HEADLINE\n"
            % (rid(i), i) for i in logs).encode()
        folder_keys.append(key)
    for i in briefs:
        key = "%s/accepted/%s.txt" % (folder, rid(i))
        objects[key] = b"brief"
        folder_keys.append(key)
    for i in bodies:
        key = "%s/rejected/%s.reject.txt" % (folder, rid(i))
        objects[key] = b"reject"
        folder_keys.append(key)
    for key in folder_keys:
        ages[key] = NOW - timedelta(minutes=age_minutes)


def seed(runs, index=None):
    objects, ages = {}, {}
    for kwargs in runs:
        seed_run(objects, ages, **kwargs)
    if index is not None:
        objects[index_key(DATE)] = serialize_index(index)
    return FakeStore(objects, ages)


def existing_index_for(run_id, base, **overrides):
    entry = build_closed_run(
        run_id=run_id, manifest_key=manifest_key(run_id),
        manifest_records=[(rid(i), chash(i))
                          for i in range(base + 1, base + 7)],
        headline_reject_ids=[rid(base + 1), rid(base + 2)],
        brief_ids=[rid(base + 3)],
        body_reject_ids=[rid(base + 4)],
        already_curated_ids=[rid(base + 5), rid(base + 6)],
        ranked_pool_ids=[rid(base + 3), rid(base + 4)],
        date_str=DATE)
    entry.update(overrides)
    return build_index(date_str=DATE, generated_at=NOW,
                       runs=[entry])


def seed_v2_undecided():
    # v2 partition of manifest 1..8: rejects 1,2; ranked pool
    # 3(brief),4(body reject),5(undecided); below-pool 6;
    # already_curated 7,8. pool_undecided = 1.
    return seed([{"run_id": RUN_A, "base": 0,
                  "manifest_ids": [1, 2, 3, 4, 5, 6, 7, 8],
                  "reject_ids": [1, 2],
                  "ranked_pool_ids": [3, 4, 5],
                  "below_pool_ids": [6],
                  "already_ids": [7, 8],
                  "brief_ids": [3], "body_ids": [4]}])


def v2_close_written_index():
    entry = build_closed_run(
        run_id=RUN_A, manifest_key=manifest_key(RUN_A),
        manifest_records=[(rid(i), chash(i))
                          for i in range(1, 9)],
        headline_reject_ids=[rid(1), rid(2)],
        brief_ids=[rid(3)], body_reject_ids=[rid(4)],
        already_curated_ids=[rid(7), rid(8)],
        ranked_pool_ids=[rid(3), rid(4), rid(5)],
        below_pool_ids=[rid(6)], date_str=DATE)
    assert entry["pool_undecided_count"] == 1
    assert entry["below_pool_count"] == 1
    return build_index(date_str=DATE, generated_at=NOW,
                       runs=[entry])


def backfill(store, writer=None, dry_run=True, **kwargs):
    return run_backfill_dispatch(
        store, writer=writer or NullWriter(), date_str=DATE,
        dry_run=dry_run, now=NOW, **kwargs)



class BackfillDispatchTestCase(unittest.TestCase):
    def test_backfill_creates_index_from_old_folders_dry_run(self):
        store = seed([{"run_id": RUN_A, "base": 0},
                      {"run_id": RUN_B, "base": 100}])
        report = backfill(store)
        self.assertEqual(report["outcome"], "created")
        self.assertEqual(report["writes_attempted"], 0)
        self.assertEqual(report["runs_in_index"], 2)
        self.assertEqual(report["runs_backfilled"],
                         [RUN_A, RUN_B])
        self.assertEqual(report["pending_excluded_young"], [])
        self.assertEqual(
            [o["key"] for o in report["would_be_objects"]],
            [index_key(DATE)])
        # Own ledger: curated + triage-reports + manifests
        # listing pages + 1 Put Class A; index attempt + R/D/T
        # per run Class B (design section 5: 1 + 3N).
        self.assertEqual(report["projected_class_b_reads"], 7)
        self.assertEqual(report["cap_usage"]["class_b_attempts"], 7)
        self.assertEqual(report["cap_usage"]["class_a_attempts"], 4)
        self.assertEqual(report["cap_usage"]["put_attempts"], 1)

    def test_write_mode_single_put_round_trips(self):
        writer = FakeRealWriter()
        store = seed([{"run_id": RUN_A, "base": 0}])
        report = backfill(store, writer=writer, dry_run=False)
        self.assertEqual(report["writes_attempted"], 1)
        self.assertEqual(len(writer.puts), 1)
        key, body = writer.puts[0]
        self.assertEqual(key, index_key(DATE))
        parsed = parse_index(body, expected_date=DATE)
        self.assertEqual([r["run_id"] for r in parsed["runs"]],
                         [RUN_A])
        entries = parsed["runs"][0]["entries"]
        self.assertEqual(
            {(e[0], e[2]) for e in entries},
            {(rid(1), "headline_reject"),
             (rid(2), "headline_reject"),
             (rid(3), "brief"), (rid(4), "body_reject")})
        # already_curated never re-indexed.
        self.assertNotIn(rid(5), {e[0] for e in entries})

    def test_pre_report_folder_exact_cover_indexed(self):
        # No triage report: headline + brief + body-reject cover
        # the whole manifest, proving already_curated was zero.
        store = seed([{"run_id": RUN_A, "base": 0,
                       "report": False,
                       "manifest_ids": [1, 2, 3, 4]}])
        report = backfill(store)
        self.assertEqual(report["outcome"], "created")
        self.assertEqual(report["pre_report_runs"], [RUN_A])
        self.assertEqual(report["entries"], 4)

    def test_pre_report_incomplete_refuses_date_loud(self):
        # Remainder in the manifest could be already_curated;
        # indexing would guess. Refuse, naming the run, no Put.
        writer = FakeRealWriter()
        store = seed([{"run_id": RUN_A, "base": 0,
                       "report": False}])
        with self.assertRaises(BackfillActionsError) as ctx:
            backfill(store, writer=writer, dry_run=False)
        self.assertEqual(ctx.exception.reason,
                         "decision_index_backfill_incomplete")
        self.assertIn(RUN_A, ctx.exception.detail)
        self.assertEqual(writer.puts, [])

    def test_young_pending_excluded_and_named(self):
        store = seed([{"run_id": RUN_A, "base": 0},
                      {"run_id": RUN_YOUNG, "base": 200,
                       "age_minutes": 30}])
        report = backfill(store)
        self.assertEqual(report["outcome"], "created")
        self.assertEqual(report["runs_backfilled"], [RUN_A])
        self.assertEqual(report["pending_excluded_young"],
                         [RUN_YOUNG])
        # The young folder's report/manifest/log are not read.
        self.assertNotIn(manifest_key(RUN_YOUNG), store.gets)
        self.assertNotIn(triage_report_key(DATE, RUN_YOUNG),
                         store.gets)

    def test_old_incomplete_folder_blocks_write(self):
        # Report buckets cover 5 of 6 manifest records: past the
        # pending bound and not exact-cover, so the whole date
        # refuses -- backfill never papers over an abandoned run.
        writer = FakeRealWriter()
        store = seed([{"run_id": RUN_A, "base": 0,
                       "already_ids": [5]}])
        with self.assertRaises(BackfillActionsError) as ctx:
            backfill(store, writer=writer, dry_run=False)
        self.assertEqual(ctx.exception.reason,
                         "decision_index_backfill_incomplete")
        self.assertIn(RUN_A, ctx.exception.detail)
        self.assertEqual(writer.puts, [])

    def test_existing_index_preserved_never_fewer(self):
        store = seed([{"run_id": RUN_A, "base": 0},
                      {"run_id": RUN_B, "base": 100}],
                     index=existing_index_for(RUN_A, 0))
        report = backfill(store)
        self.assertEqual(report["outcome"], "backfilled")
        self.assertEqual(report["runs_in_index"], 2)
        self.assertEqual(report["runs_already_indexed"], [RUN_A])
        self.assertEqual(report["runs_backfilled"], [RUN_B])

    def test_existing_disagreement_fails_loud(self):
        # Existing entry claims rid(3) was a body reject; the
        # folder says brief. Never overwrite indexed decisions.
        index = existing_index_for(RUN_A, 0)
        run = index["runs"][0]
        run["entries"] = [
            [e[0], e[1],
             "body_reject" if e[0] == rid(3) else e[2]]
            for e in run["entries"]]
        run["counts"] = {"headline_reject": 2, "brief": 0,
                         "body_reject": 2}
        writer = FakeRealWriter()
        store = seed([{"run_id": RUN_A, "base": 0}], index=index)
        with self.assertRaises(BackfillActionsError) as ctx:
            backfill(store, writer=writer, dry_run=False)
        self.assertEqual(ctx.exception.reason,
                         "decision_index_disagreement")
        self.assertEqual(writer.puts, [])

    def test_existing_run_folder_missing_fails_loud(self):
        store = seed([{"run_id": RUN_B, "base": 100}],
                     index=existing_index_for(RUN_A, 0))
        with self.assertRaises(BackfillActionsError) as ctx:
            backfill(store)
        self.assertEqual(ctx.exception.reason,
                         "decision_index_disagreement")
        self.assertIn(RUN_A, ctx.exception.detail)

    def test_report_without_folder_fails_loud(self):
        # A triage report with no run folder is an anomaly (the
        # report and the headline log are written together);
        # ignoring it could shrink the decided set silently.
        store = seed([{"run_id": RUN_A, "base": 0}])
        store.objects[triage_report_key(DATE, RUN_B)] = \
            serialize_triage_report(build_triage_report(
                run_id=RUN_B, date_str=DATE,
                manifest_key=manifest_key(RUN_B),
                reject_ids=[rid(101)], survivor_ids=[],
                already_curated_ids=[]))
        with self.assertRaises(BackfillActionsError) as ctx:
            backfill(store)
        self.assertEqual(ctx.exception.reason,
                         "decision_index_disagreement")
        self.assertIn(RUN_B, ctx.exception.detail)

    def test_idempotent_when_index_already_matches(self):
        writer = FakeRealWriter()
        store = seed([{"run_id": RUN_A, "base": 0}],
                     index=existing_index_for(RUN_A, 0))
        report = backfill(store, writer=writer, dry_run=False)
        self.assertEqual(report["outcome"], "idempotent_noop")
        self.assertEqual(report["writes_attempted"], 0)
        self.assertEqual(writer.puts, [])

    def test_nothing_to_backfill_young_only(self):
        store = seed([{"run_id": RUN_YOUNG, "base": 200,
                       "age_minutes": 30}])
        report = backfill(store)
        self.assertEqual(report["outcome"], "nothing_to_backfill")
        self.assertEqual(report["writes_attempted"], 0)
        self.assertEqual(report["pending_excluded_young"],
                         [RUN_YOUNG])
        self.assertEqual(report["would_be_objects"], [])

    def test_cap_projection_refused_before_reads(self):
        # 167 folders project 1 + 3*167 = 502 Class B > 500 cap:
        # refused on projection, before any object read. One
        # date per dispatch is what keeps a real q15 date at 290.
        objects = {}
        for n in range(167):
            run_id = "20261225T%02d%02d00Z-r%04d" % (
                n // 60, n % 60, n)
            objects["curated/%s/%s/rejected/"
                    "rejects-headline.txt" % (DATE, run_id)] = b""
        store = FakeStore(objects)
        with self.assertRaises(BackfillActionsError) as ctx:
            backfill(store)
        self.assertEqual(
            ctx.exception.reason,
            "decision_index_backfill_cap_projection")
        self.assertEqual(store.gets, [])

    def test_absent_log_with_rejects_fails_loud(self):
        store = seed([{"run_id": RUN_A, "base": 0,
                       "log_ids": None}])
        with self.assertRaises(BackfillActionsError) as ctx:
            backfill(store)
        self.assertEqual(ctx.exception.reason, "missing_reject_log")

    def test_log_disagreeing_with_report_fails_loud(self):
        store = seed([{"run_id": RUN_A, "base": 0,
                       "log_ids": [1]}])
        with self.assertRaises(BackfillActionsError) as ctx:
            backfill(store)
        self.assertEqual(ctx.exception.reason,
                         "decision_index_disagreement")

    def test_age_missing_fails_loud_never_default_young(self):
        store = seed([{"run_id": RUN_A, "base": 0}])
        for key in list(store.ages):
            store.ages[key] = None
        with self.assertRaises(BackfillActionsError) as ctx:
            backfill(store)
        self.assertEqual(ctx.exception.reason,
                         "decision_index_pending_age_missing")

    def test_dry_run_with_real_writer_refused(self):
        with self.assertRaises(Exception):
            backfill(seed([{"run_id": RUN_A, "base": 0}]),
                     writer=FakeRealWriter(), dry_run=True)

    def test_write_without_real_writer_refused(self):
        with self.assertRaises(Exception):
            backfill(seed([{"run_id": RUN_A, "base": 0}]),
                     writer=NullWriter(), dry_run=False)

    # --- #341 nit 1/2: pool_undecided attestation + v2 fixture
    def test_v2_pool_undecided_excluded_and_named(self):
        # Backfill carries no attestation decisions are
        # complete: a v2 folder with pool_undecided>0 not in
        # the index is excluded-and-named, never indexed as
        # final (a later same-folder completion must not brick
        # against a premature entry).
        writer = FakeRealWriter()
        report = backfill(seed_v2_undecided(), writer=writer,
                          dry_run=False)
        self.assertEqual(report["outcome"], "nothing_to_backfill")
        self.assertEqual(
            report["pending_excluded_pool_undecided"], [RUN_A])
        self.assertEqual(report["runs_backfilled"], [])
        self.assertEqual(writer.puts, [])

    def test_v2_pool_undecided_excluded_others_backfill(self):
        store = seed_v2_undecided()
        objects, ages = {}, {}
        seed_run(objects, ages, RUN_B, 100)
        store.objects.update(objects)
        store.ages.update(ages)
        report = backfill(store)
        self.assertEqual(report["outcome"], "created")
        self.assertEqual(report["runs_backfilled"], [RUN_B])
        self.assertEqual(
            report["pending_excluded_pool_undecided"], [RUN_A])

    def test_v2_below_pool_no_undecided_indexed(self):
        # Below-pool alone needs no attestation: pool fully
        # decided, below-pool count-only, never entries.
        store = seed([{"run_id": RUN_A, "base": 0,
                       "manifest_ids": [1, 2, 3, 4, 5, 6, 7],
                       "reject_ids": [1, 2],
                       "ranked_pool_ids": [3, 4],
                       "below_pool_ids": [5],
                       "already_ids": [6, 7],
                       "brief_ids": [3], "body_ids": [4]}])
        writer = FakeRealWriter()
        report = backfill(store, writer=writer, dry_run=False)
        self.assertEqual(report["outcome"], "created")
        self.assertEqual(
            report["pending_excluded_pool_undecided"], [])
        parsed = parse_index(writer.puts[0][1],
                             expected_date=DATE)
        run = parsed["runs"][0]
        self.assertEqual(run["below_pool_count"], 1)
        self.assertEqual(run["pool_undecided_count"], 0)
        self.assertNotIn(rid(5),
                         {e[0] for e in run["entries"]})

    def test_v2_undecided_close_written_idempotent(self):
        # Nit 2: below-pool+undecided folder already indexed
        # by Data's close (the attestation) re-derives
        # byte-identical: idempotent no-op, no Put, not
        # excluded.
        store = seed_v2_undecided()
        store.objects[index_key(DATE)] = serialize_index(
            v2_close_written_index())
        writer = FakeRealWriter()
        report = backfill(store, writer=writer, dry_run=False)
        self.assertEqual(report["outcome"], "idempotent_noop")
        self.assertEqual(report["runs_already_indexed"], [RUN_A])
        self.assertEqual(
            report["pending_excluded_pool_undecided"], [])
        self.assertEqual(writer.puts, [])

    # --- #341 nit 3: projection accounting
    def test_projection_includes_kill_switch_guard_read(self):
        writer = FakeRealWriter()

        class Guard:
            is_real_r2_guard = True

            def kill_switch_tripped(self):
                # Real guard reserves its Class B read on the
                # shared ledger before the request.
                writer.caps.reserve(class_b=1)
                return False

        store = seed([{"run_id": RUN_A, "base": 0}])
        report = backfill(store, writer=writer, dry_run=False,
                          kill_switch_guard=Guard())
        # guard 1 + index 1 + R/D/T 3 = 5, and actual spend
        # matches the projection exactly (no double count).
        self.assertEqual(report["projected_class_b_reads"], 5)
        self.assertEqual(
            report["cap_usage"]["class_b_attempts"], 5)
        self.assertEqual(report["listing_class_a_pages"], 3)

    def test_multi_page_listing_pages_counted(self):
        # Fixtures were single-page; a paginated listing spends
        # one Class A per page and the report names the total.
        store = seed([{"run_id": RUN_A, "base": 0},
                      {"run_id": RUN_B, "base": 100}])
        store.page_size = 2
        report = backfill(store)
        self.assertEqual(report["outcome"], "created")
        # curated 6 objects/2 = 3 pages; reports 2/2 = 1;
        # manifests 2/2 = 1.
        self.assertEqual(report["listing_class_a_pages"], 5)
        # + 1 Put Class A.
        self.assertEqual(
            report["cap_usage"]["class_a_attempts"], 6)

    # --- #341 noted-only gaps: named failure fixtures
    def test_manifest_ambiguous_fails_loud(self):
        store = seed([{"run_id": RUN_A, "base": 0,
                       "report": False,
                       "manifest_ids": [1, 2, 3, 4]}])
        store.objects["manifests/20261225T080000Z-%s.json"
                      % RUN_A] = store.objects[
                          manifest_key(RUN_A)]
        with self.assertRaises(BackfillActionsError) as ctx:
            backfill(store)
        self.assertEqual(ctx.exception.reason,
                         "manifest_ambiguous")
        self.assertIn(RUN_A, ctx.exception.detail)

    def test_pre_report_manifest_not_found_fails_loud(self):
        store = seed([{"run_id": RUN_A, "base": 0,
                       "report": False,
                       "manifest_ids": [1, 2, 3, 4]}])
        del store.objects[manifest_key(RUN_A)]
        with self.assertRaises(BackfillActionsError) as ctx:
            backfill(store)
        self.assertEqual(ctx.exception.reason,
                         "manifest_not_found")

    def test_listed_report_reading_absent_fails_loud(self):
        store = seed([{"run_id": RUN_A, "base": 0}])
        key = triage_report_key(DATE, RUN_A)
        body = store.objects.pop(key)

        class VanishingStore(FakeStore):
            def list_page(self, prefix,
                          continuation_token=None):
                page = super().list_page(
                    prefix, continuation_token)
                if prefix.startswith("curated-index/"):
                    page["objects"].append(
                        {"key": key, "size": len(body),
                         "last_modified":
                             NOW - timedelta(hours=3)})
                return page

        store = VanishingStore(store.objects, store.ages)
        with self.assertRaises(BackfillActionsError) as ctx:
            backfill(store)
        self.assertEqual(ctx.exception.reason,
                         "triage_report_missing")


class BackfillWorkflowDormancyTestCase(unittest.TestCase):
    def read(self):
        path = os.path.join(REPO_ROOT, ".github", "workflows",
                            "pipeline-backfill.yml")
        with open(path, encoding="utf-8") as fh:
            return fh.read()

    def test_dispatch_only_shared_concurrency(self):
        text = self.read()
        self.assertIn("workflow_dispatch:", text)
        for line in text.splitlines():
            self.assertIsNone(
                re.match(r"\s*(schedule|push)\s*:", line),
                "trigger found: %r" % line)
        # Same per-date group as close: both read-modify-write
        # curated-index/<date>.json, so they serialize together.
        self.assertIn("group: pipeline-close-${{ inputs.date }}",
                      text)
        self.assertIn('default: "dry-run"', text)
        self.assertNotIn("vars.PIPELINE_WRITES_ENABLED", text)
        secret_lines = [line for line in text.splitlines()
                        if "secrets." in line]
        self.assertEqual(len(secret_lines), 3)
        for line in secret_lines:
            self.assertIn("inputs.mode == 'write'", line)
            self.assertIn("vars.CURATION_WRITES_ENABLED", line)
        run_block = text.split("run: |", 1)[1]
        self.assertNotIn("${{ inputs.", run_block)


if __name__ == "__main__":
    unittest.main()
