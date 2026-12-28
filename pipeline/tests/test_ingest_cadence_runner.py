"""Dormant cadence runner tests (corrected plan, Primary ruling
#pipeline ts 1798394896.202829).

Pins: config defaults None / merging enables nothing; pinned
schedule validation (6/4/2, one market quad per weekday,
pairwise overlap incl. replacements, expiry derived, q15
terms gate, named blind-harvest owner); concurrent both-feed
offset-q30 planning with gap control polling (never
suppression); in-loop safety-stop state machine with named
clean-fetch source and Primary-authorized resume; blind
per-quad harvest (hashes only, no fresh totals); audited
gap/warm-up seeding and section 9 eligibility in assembly;
correlated-invalidity table; run-loop integration.
"""
import copy
import unittest
from datetime import datetime, timezone

from pipeline.ingest import cadence_experiment as ce
from pipeline.ingest import cadence_runner as cr
from pipeline.ingest.fetcher import Transport
from pipeline.ingest.registry import load_registry
from pipeline.ingest.run import run_ingest
from pipeline.mock_r2 import MockR2


def pinned_config(**overrides):
    quads = []
    # Market: 6 weekdays, 09:30 ET = 14:30Z (EST).
    for i, day in enumerate((4, 5, 6, 7, 8, 11)):
        quads.append({"quad_id": "m%d" % (i + 1),
                      "stratum": "market",
                      "start_at": "2027-01-%02dT14:30:00Z" % day})
    # Weekday off-hours: 16:00 ET = 21:00Z, Mon-Thu.
    for i, day in enumerate((4, 5, 6, 7)):
        quads.append({"quad_id": "o%d" % (i + 1),
                      "stratum": "weekday_off_hours",
                      "start_at": "2027-01-%02dT21:00:00Z" % day})
    # Weekend: Sat/Sun 12:00 ET = 17:00Z.
    for i, day in enumerate((9, 10)):
        quads.append({"quad_id": "w%d" % (i + 1),
                      "stratum": "weekend",
                      "start_at": "2027-01-%02dT17:00:00Z" % day})
    config = {
        "feeds": ["cnbc-finance", "benzinga-top-stories"],
        "variant": "offset-q30",
        "primary_go": "#pipeline ts test",
        "harvest_owner": "pipeline_engineer_mus",
        "warmup_seed_at": "2027-01-04T13:30:00Z",
        "quads": quads,
    }
    config.update(overrides)
    return config


def at(text):
    return datetime.strptime(
        text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


class ConfigValidationTest(unittest.TestCase):
    def test_default_none_no_experiment(self):
        self.assertIsNone(ce.DEFAULT_CONFIG)
        self.assertEqual(cr.validate_runner_config(None),
                         {"enabled": False})
        self.assertIsNone(cr.plan_tick(
            {"enabled": False}, "cnbc-finance",
            at("2027-01-04T14:30:00Z")))

    def test_valid_pinned_schedule_expiry_derived(self):
        config = cr.validate_runner_config(pinned_config())
        self.assertTrue(config["enabled"])
        self.assertEqual(config["expires_at"],
                         "2027-01-11T18:30:00Z")
        self.assertEqual(config["clean_fetch_source"],
                         "gap_control_polling")

    def test_draft_overlapping_market_quads_rejected(self):
        # The draft plan's Mon 09:30 + 12:00 ET market quads
        # overlap same-feed; one market quad per weekday.
        config = pinned_config()
        config["quads"][1] = {
            "quad_id": "m2", "stratum": "market",
            "start_at": "2027-01-04T17:00:00Z"}  # 12:00 ET Mon
        with self.assertRaises(ce.CadenceExperimentError):
            cr.validate_runner_config(config)

    def test_replacement_overlap_and_budget_rejected(self):
        config = pinned_config()
        config["quads"].append({
            "quad_id": "r1", "stratum": "weekday_off_hours",
            "start_at": "2027-01-12T21:00:00Z",
            "replacement": True,
            "counted_pair_positions": [1]})
        cr.validate_runner_config(config)  # pinned, no overlap
        config["quads"].append({
            "quad_id": "r2", "stratum": "weekday_off_hours",
            "start_at": "2027-01-12T22:00:00Z",
            "replacement": True,
            "counted_pair_positions": [2]})
        with self.assertRaises(ce.CadenceExperimentError):
            cr.validate_runner_config(config)  # overlaps r1

    def test_allocation_terms_owner_expiry_gates(self):
        config = pinned_config()
        config["quads"] = config["quads"][:-1]
        with self.assertRaises(ce.CadenceExperimentError):
            cr.validate_runner_config(config)
        with self.assertRaises(ce.CadenceExperimentError):
            cr.validate_runner_config(
                pinned_config(variant="q15"))
        ok = cr.validate_runner_config(pinned_config(
            variant="q15",
            terms_records={
                "cnbc-finance": "sub-30 cleared, evidence",
                "benzinga-top-stories":
                    "sub-30 cleared, evidence"}))
        self.assertTrue(ok["enabled"])
        with self.assertRaises(ce.CadenceExperimentError):
            cr.validate_runner_config(
                pinned_config(harvest_owner=""))
        with self.assertRaises(ce.CadenceExperimentError):
            cr.validate_runner_config(pinned_config(
                expires_at="2027-02-01T00:00:00Z"))
        with self.assertRaises(ce.CadenceExperimentError):
            cr.validate_runner_config(pinned_config(
                warmup_seed_at="2027-01-04T14:15:00Z"))


class PlanTickTest(unittest.TestCase):
    def setUp(self):
        self.config = cr.validate_runner_config(pinned_config())

    def test_block_arms_and_phases(self):
        control = cr.plan_tick(self.config, "cnbc-finance",
                               at("2027-01-04T14:30:00Z"))
        self.assertEqual(
            (control["kind"], control["arm"],
             control["phase_offset_minutes"],
             control["scheduled_attempt_at"]),
            ("block", "control", 0, "2027-01-04T14:30:00Z"))
        # Variant block 15:30-16:30Z polls :45/:15 windows.
        variant = cr.plan_tick(self.config, "benzinga-top-stories",
                               at("2027-01-04T15:45:00Z"))
        self.assertEqual(
            (variant["kind"], variant["arm"],
             variant["phase_offset_minutes"],
             variant["scheduled_attempt_at"], variant["poll_due"]),
            ("block", "variant", 15, "2027-01-04T15:45:00Z",
             True))
        off_phase = cr.plan_tick(self.config, "cnbc-finance",
                                 at("2027-01-04T15:30:00Z"))
        self.assertFalse(off_phase["poll_due"])

    def test_gap_warmup_expired_never_suppressed(self):
        warmup = cr.plan_tick(self.config, "cnbc-finance",
                              at("2027-01-04T13:30:00Z"))
        self.assertEqual(warmup["kind"], "warmup_seed")
        gap = cr.plan_tick(self.config, "cnbc-finance",
                           at("2027-01-04T19:00:00Z"))
        self.assertEqual(
            (gap["kind"], gap["arm"],
             gap["phase_offset_minutes"], gap["poll_due"]),
            ("gap_control", "control", 0, True))
        expired = cr.plan_tick(self.config, "cnbc-finance",
                               at("2027-01-12T14:30:00Z"))
        self.assertEqual(expired["kind"], "expired")
        self.assertEqual(expired["phase_offset_minutes"], 0)

    def test_safety_stopped_polls_control_only(self):
        state = cr.new_safety_state()
        state["stopped"] = True
        plan = cr.plan_tick(self.config, "cnbc-finance",
                            at("2027-01-04T15:45:00Z"),
                            safety_state=state)
        self.assertEqual(plan["kind"], "safety_stopped_control")
        self.assertEqual(plan["arm"], "control")
        self.assertEqual(plan["stopped_arm"], "variant")
        self.assertEqual(plan["clean_fetch_source"],
                         "gap_control_polling")


class SafetyStateMachineTest(unittest.TestCase):
    def apply(self, state, outcome, arm="variant",
              control_phase=False, dispatched=True):
        return cr.apply_safety_attempt(
            state, outcome=outcome, arm=arm,
            at="2027-01-04T15:45:00Z", dispatched=dispatched,
            control_phase=control_phase)

    def test_three_throttle_variant_failed_no_resume(self):
        state = cr.new_safety_state()
        for outcome in ("http_429", "http_503", "http_429"):
            self.apply(state, outcome)
        self.assertTrue(state["stopped"])
        self.assertTrue(state["variant_failed"])
        state["resume_authorization"] = "primary ts"
        for _ in range(5):
            self.apply(state, "success", arm="control",
                       control_phase=True)
        self.assertTrue(state["stopped"])  # never resumes

    def test_spanning_streak_feed_event_resume_clean_four(self):
        state = cr.new_safety_state()
        self.apply(state, "http_429", arm="control",
                   control_phase=True)
        self.apply(state, "http_503", arm="control",
                   control_phase=True)
        self.apply(state, "http_429", arm="variant")
        self.assertTrue(state["stopped"])
        self.assertFalse(state["variant_failed"])
        # Clean fetches alone do not self-resume.
        for _ in range(4):
            self.apply(state, "success", arm="control",
                       control_phase=True)
        self.assertTrue(state["stopped"])
        state["resume_authorization"] = "primary ts"
        # Never-dispatched neither counts nor breaks.
        self.apply(state, "cap_exceeded", arm="control",
                   dispatched=False)
        self.assertEqual(state["clean_streak"], 4)
        self.apply(state, "success", arm="control",
                   control_phase=True)
        self.assertFalse(state["stopped"])
        self.assertIsNotNone(state["resumed_at"])

    def test_403_repeat_and_clean_break(self):
        state = cr.new_safety_state()
        self.apply(state, "http_403")
        self.apply(state, "success", arm="control",
                   control_phase=True)
        self.assertFalse(state["stopped"])
        self.apply(state, "http_403")
        self.apply(state, "http_403")
        self.assertTrue(state["stopped"])
        self.assertTrue(state["variant_failed"])


def tick_report(run_id, scheduled, kind, records, outcome="success",
                block=None, arm="control", offset=0):
    annotation = {
        "kind": kind, "arm": arm,
        "scheduled_attempt_at": scheduled,
        "phase_offset_minutes": offset,
        "poll_interval_minutes": 30,
    }
    if block:
        annotation["block_id"] = block
    source = {
        "source": "cnbc-finance",
        "record_ids": [r[0] for r in records],
        "content_hashes": [r[1] for r in records],
        "published_at_raw": [r[2] for r in records],
        "failures": ([] if outcome == "success" else
                     [{"reason": outcome}]),
        "cadence_experiment": annotation,
    }
    if outcome in ("http_429", "http_503"):
        source["throttled_skip"] = True
        source["throttle_reason"] = outcome
        source["failures"] = []
    return {"run_id": run_id, "started_at": scheduled,
            "sources": [source]}


class HarvestAndAssemblyTest(unittest.TestCase):
    def setUp(self):
        self.config = cr.validate_runner_config(pinned_config())

    def test_harvest_blind_hashes_only(self):
        reports = [tick_report(
            "r1", "2027-01-04T14:30:00Z", "block",
            [("a", "h1", "Mon, 04 Jan 2027 14:00:00 GMT")],
            block="m1-b1")]
        manifest = cr.harvest_manifest(
            self.config, "m1", reports, "2027-01-04T19:00:00Z")
        self.assertTrue(manifest["blind"])
        self.assertEqual(manifest["harvest_owner"],
                         "pipeline_engineer_mus")
        text = str(manifest)
        self.assertNotIn("first_seen", text)
        self.assertNotIn("record_ids", text)
        self.assertEqual(len(manifest["reports"][0]["sha256"]), 64)

    def test_gap_seeding_eligibility_missing_attempt(self):
        reports = [
            tick_report("warm", "2027-01-04T13:30:00Z",
                        "warmup_seed",
                        [("seed", "h0",
                          "Mon, 04 Jan 2027 13:00:00 GMT")]),
            tick_report("b1a", "2027-01-04T14:30:00Z", "block",
                        [("seed", "h0",
                          "Mon, 04 Jan 2027 13:00:00 GMT"),
                         ("fresh", "h1",
                          "Mon, 04 Jan 2027 14:10:00 GMT"),
                         ("old", "h2",
                          "Mon, 04 Jan 2027 12:00:00 GMT"),
                         ("dateless", "h3", "not a date")],
                        block="m1-b1"),
            # Second scheduled attempt of m1-b1 missing entirely.
            tick_report("gap", "2027-01-04T19:00:00Z",
                        "gap_control",
                        [("gapitem", "h4",
                          "Mon, 04 Jan 2027 18:50:00 GMT")]),
        ]
        assembled = cr.assemble_feed_blocks(
            self.config, "cnbc-finance", reports)
        block = assembled["blocks"][0]
        self.assertEqual(block["block_id"], "m1-b1")
        self.assertEqual(block["first_seen"], 1)
        self.assertEqual(block["already_seen"], 1)
        self.assertEqual(block["excluded_pre_experiment"], 1)
        self.assertEqual(block["excluded_unparseable_date"], 1)
        self.assertEqual(block["never_dispatched_reasons"],
                         ["missing_tick_report"])
        self.assertEqual(
            assembled["gap_attempts"][0]["seeded_first_seen"], 1)
        # Gap attempts never enter section 7 denominators.
        summary = ce.summarize_blocks(assembled["blocks"],
                                      "offset-q30")
        self.assertEqual(
            summary["arms"]["control"]["dispatched_attempts"], 1)
        self.assertEqual(summary["decision"],
                         "inconclusive_keep_control")

    def test_correlated_invalidity_table(self):
        def block(block_id):
            return {"block_id": block_id, "pair_id": "p",
                    "arm": "control", "stratum": "market",
                    "scheduled_attempts": 2,
                    "attempt_outcomes": ["success"],
                    "never_dispatched_reasons": ["cap_exceeded"],
                    "first_seen": 0, "cap_truncated": True}
        table = cr.correlated_invalidity({
            "cnbc-finance": [block("m1-b1")],
            "benzinga-top-stories": [block("m1-b1"),
                                     block("m1-b2")]})
        by_id = {row["block_id"]: row for row in table}
        self.assertTrue(by_id["m1-b1"]["correlated"])
        self.assertFalse(by_id["m1-b2"]["correlated"])
        self.assertIn("cap_truncated",
                      by_id["m1-b1"]["invalid_by_feed"]
                      ["cnbc-finance"])


RSS = b"""<?xml version="1.0"?>
<rss version="2.0"><channel><title>t</title>
<item><title>Story one</title><link>https://example.com/1</link>
<guid>g1</guid><description>d1</description>
<pubDate>Mon, 04 Jan 2027 14:10:00 GMT</pubDate></item>
</channel></rss>"""


class RssTransport(Transport):
    def __init__(self):
        self.calls = []

    def get(self, url, headers, timeout):
        self.calls.append(url)
        return 200, {}, RSS


def outlets_only_registry():
    registry = copy.deepcopy(load_registry())
    for source in registry["sources"]:
        source["enabled"] = source["id"] in ce.FEEDS
    return registry


class RunLoopIntegrationTest(unittest.TestCase):
    def run_tick(self, now, **kwargs):
        kwargs.setdefault("registry", outlets_only_registry())
        kwargs.setdefault("transport", RssTransport())
        kwargs.setdefault("store", MockR2())
        kwargs.setdefault("now", now)
        kwargs.setdefault("run_id", "cadence-test")
        return run_ingest(**kwargs)

    def test_default_no_experiment_published_raw_present(self):
        report = self.run_tick(at("2027-01-04T14:30:00Z"))
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(report["cadence_experiment"],
                         {"enabled": False})
        for source in report["sources"]:
            self.assertEqual(len(source["published_at_raw"]),
                             len(source["record_ids"]))
            self.assertNotIn("cadence_experiment", source)

    def test_variant_block_offset_both_feeds(self):
        config = pinned_config()
        # Variant block m1-b2 15:30-16:30Z: :30 tick off-phase.
        off = self.run_tick(at("2027-01-04T15:30:00Z"),
                            cadence_config=config)
        for source in off["sources"]:
            self.assertTrue(source["skipped_cadence"])
            self.assertEqual(
                source["cadence_experiment"]["arm"], "variant")
        on = self.run_tick(at("2027-01-04T15:45:00Z"),
                           cadence_config=config)
        self.assertEqual(on["outcome"], "success")
        self.assertTrue(on["cadence_experiment"]["enabled"])
        for source in on["sources"]:
            annotation = source["cadence_experiment"]
            self.assertEqual(
                (annotation["kind"], annotation["arm"],
                 annotation["phase_offset_minutes"],
                 annotation["block_id"]),
                ("block", "variant", 15, "m1-b2"))
            self.assertEqual(source["published_at_raw"],
                             ["Mon, 04 Jan 2027 14:10:00 GMT"])
        safety = on["cadence_experiment"]["safety_state"]
        self.assertEqual(
            safety["cnbc-finance"]["clean_streak"], 0)

    def test_gap_tick_control_polling_annotated(self):
        report = self.run_tick(at("2027-01-04T19:00:00Z"),
                               cadence_config=pinned_config())
        for source in report["sources"]:
            self.assertEqual(
                source["cadence_experiment"]["kind"],
                "gap_control")
            self.assertFalse(source.get("skipped_cadence"))

    def test_invalid_config_fails_closed_zero_fetches(self):
        transport = RssTransport()
        report = self.run_tick(
            at("2027-01-04T14:30:00Z"), transport=transport,
            cadence_config=pinned_config(variant="q15"))
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"],
                         "cadence_config_invalid")
        self.assertEqual(transport.calls, [])


BAD_ITEM_RSS = b"""<?xml version="1.0"?>
<rss version="2.0"><channel><title>t</title>
<item><title>Story one</title><link>https://example.com/1</link>
<guid>g1</guid><description>d1</description>
<pubDate>Mon, 04 Jan 2027 14:10:00 GMT</pubDate></item>
<item><link>https://example.com/2</link><guid>g2</guid>
<pubDate>Mon, 04 Jan 2027 14:11:00 GMT</pubDate></item>
<item><title>Bad link</title><link>not a url</link>
<guid>g3</guid><description>d3</description>
<pubDate>Mon, 04 Jan 2027 14:12:00 GMT</pubDate></item>
</channel></rss>"""


class BadItemTransport(Transport):
    def get(self, url, headers, timeout):
        return 200, {}, BAD_ITEM_RSS


class FixRoundTest(unittest.TestCase):
    """Data BLOCK fix round (ts 1798422303.581059 /
    1798422636.787629): off-phase ticks are not scheduled
    attempts; item-level failures are not attempt outcomes;
    pre-warm-up / both-feeds / cap nits folded."""

    def setUp(self):
        self.config = cr.validate_runner_config(pinned_config())

    def run_tick(self, now, **kwargs):
        kwargs.setdefault("registry", outlets_only_registry())
        kwargs.setdefault("transport", RssTransport())
        kwargs.setdefault("store", MockR2())
        kwargs.setdefault("now", now)
        kwargs.setdefault("run_id", "cadence-fix-test")
        kwargs.setdefault("cadence_config", pinned_config())
        return run_ingest(**kwargs)

    def test_both_feeds_pinned_single_feed_rejected(self):
        with self.assertRaises(ce.CadenceExperimentError):
            cr.validate_runner_config(
                pinned_config(feeds=["cnbc-finance"]))
        config = pinned_config()
        del config["feeds"]
        config["feed"] = "cnbc-finance"
        with self.assertRaises(ce.CadenceExperimentError):
            cr.validate_runner_config(config)

    def test_prewarmup_unannotated_window_bounded_gap_kept(self):
        # Before warmup_seed_at: no annotation at all, so the
        # tick cannot seed as gap_control.
        self.assertIsNone(cr.plan_tick(
            self.config, "cnbc-finance",
            at("2027-01-04T12:00:00Z")))
        # Warm-up window bounded above: >2h before quad 1
        # refuses (prereg section 4 is one seed fetch).
        with self.assertRaises(ce.CadenceExperimentError):
            cr.validate_runner_config(pinned_config(
                warmup_seed_at="2027-01-04T11:30:00Z"))
        # Gap control between blocks still works as designed.
        gap = cr.plan_tick(self.config, "cnbc-finance",
                           at("2027-01-04T19:00:00Z"))
        self.assertEqual(gap["kind"], "gap_control")

    def test_off_phase_ticks_have_no_scheduled_attempt(self):
        for stamp in ("2027-01-04T14:45:00Z",   # control block
                      "2027-01-04T15:30:00Z",   # variant block
                      "2027-01-04T13:45:00Z",   # warm-up
                      "2027-01-04T19:15:00Z"):  # gap
            plan = cr.plan_tick(self.config, "cnbc-finance",
                                at(stamp))
            self.assertFalse(plan["poll_due"], stamp)
            self.assertIsNone(plan["scheduled_attempt_at"],
                              stamp)

    def test_assembly_excludes_off_phase_and_duplicates(self):
        # Harvested-report shape from before the fix: off-phase
        # annotations carry poll_due=False and a floored
        # scheduled_attempt_at duplicating the real attempt.
        def report(run_id, scheduled, kind, block=None,
                   arm="control", offset=0, poll_due=True):
            rep = tick_report(run_id, scheduled, kind, [],
                              block=block, arm=arm, offset=offset)
            rep["sources"][0]["cadence_experiment"][
                "poll_due"] = poll_due
            return rep
        reports = [
            report("w1", "2027-01-04T13:30:00Z", "warmup_seed"),
            report("w1dup", "2027-01-04T13:30:00Z",
                   "warmup_seed"),
            report("b1a", "2027-01-04T14:30:00Z", "block",
                   block="m1-b1"),
            report("b1off", "2027-01-04T14:30:00Z", "block",
                   block="m1-b1", poll_due=False),
            report("b1b", "2027-01-04T15:00:00Z", "block",
                   block="m1-b1"),
            report("g1", "2027-01-04T19:00:00Z", "gap_control"),
            report("g1dup", "2027-01-04T19:00:00Z",
                   "gap_control"),
            report("goff", "2027-01-04T19:00:00Z", "gap_control",
                   poll_due=False),
        ]
        assembled = cr.assemble_feed_blocks(
            self.config, "cnbc-finance", reports)
        block = assembled["blocks"][0]
        self.assertEqual(block["scheduled_attempts"], 2)
        self.assertEqual(block["attempt_outcomes"],
                         ["success", "success"])
        self.assertEqual(block["never_dispatched_reasons"], [])
        self.assertFalse(block["wrong_phase"])
        self.assertEqual(len(assembled["warmup_attempts"]), 1)
        self.assertEqual(len(assembled["gap_attempts"]), 1)
        # Safety sequence: due attempts only, no duplicates.
        stamps = [e["scheduled_attempt_at"]
                  for e in assembled["safety_sequence"]]
        self.assertEqual(stamps, sorted(set(stamps)))
        self.assertEqual(len(stamps), 4)

    def test_joined_run_loop_quad_assembles_both_feeds(self):
        # Every q15 tick across quad m1 (14:30-18:30Z), both
        # arms, off-phase ticks included, assembled per feed.
        reports = []
        for hour in (14, 15, 16, 17, 18):
            for minute in (0, 15, 30, 45):
                if (hour, minute) < (14, 30) or \
                        (hour, minute) >= (18, 30):
                    continue
                reports.append(self.run_tick(at(
                    "2027-01-04T%02d:%02d:00Z" % (hour, minute))))
        self.assertEqual(len(reports), 16)
        for feed in ce.FEEDS:
            assembled = cr.assemble_feed_blocks(
                self.config, feed, reports)
            for block in assembled["blocks"][:4]:
                self.assertEqual(block["scheduled_attempts"], 2,
                                 (feed, block["block_id"]))
                self.assertEqual(
                    len(block["attempt_outcomes"])
                    + len(block["never_dispatched_reasons"]),
                    block["scheduled_attempts"],
                    (feed, block["block_id"]))
                self.assertEqual(block["attempt_outcomes"],
                                 ["success", "success"],
                                 (feed, block["block_id"]))
                self.assertEqual(
                    block["never_dispatched_reasons"], [],
                    (feed, block["block_id"]))
                self.assertFalse(block["wrong_phase"],
                                 (feed, block["block_id"]))

    def test_item_level_failures_stay_success_clean(self):
        # 2xx parseable RSS, one missing-field item and one
        # malformed-link item alongside a valid item: the
        # attempt outcome is success, not a section 7 failure,
        # and the section 8 clean streak is not broken.
        safety = {feed: cr.new_safety_state()
                  for feed in ce.FEEDS}
        report = self.run_tick(
            at("2027-01-04T19:00:00Z"),  # gap control phase
            transport=BadItemTransport(),
            cadence_safety_state=safety)
        for source in report["sources"]:
            self.assertEqual(
                sorted(f["reason"] for f in source["failures"]),
                ["malformed_link", "missing_required_field"])
            self.assertEqual(source["attempt_outcome"],
                             "success")
            self.assertEqual(len(source["record_ids"]), 1)
        for feed in ce.FEEDS:
            self.assertEqual(safety[feed]["clean_streak"], 1)
        # Assembly of a block tick with the same feed body
        # records a success outcome.
        block_report = self.run_tick(
            at("2027-01-04T14:30:00Z"),
            transport=BadItemTransport())
        assembled = cr.assemble_feed_blocks(
            self.config, "cnbc-finance", [block_report])
        self.assertEqual(
            assembled["blocks"][0]["attempt_outcomes"],
            ["success"])

    def test_legacy_unstamped_item_failures_success_genuine_kept(
            self):
        # Harvested older reports carry no attempt_outcome
        # stamp: item-level-only failures still read success,
        # a genuine HTTP failure still reads as that failure.
        legacy = tick_report("old", "2027-01-04T14:30:00Z",
                             "block", [], block="m1-b1")
        legacy["sources"][0]["failures"] = [
            {"reason": "missing_required_field"},
            {"reason": "malformed_link"}]
        genuine = tick_report("gen", "2027-01-04T15:00:00Z",
                              "block", [], outcome="http_403",
                              block="m1-b1")
        assembled = cr.assemble_feed_blocks(
            self.config, "cnbc-finance", [legacy, genuine])
        self.assertEqual(
            assembled["blocks"][0]["attempt_outcomes"],
            ["success", "http_403"])

    def test_cap_truncation_without_source_entry_surfaces(self):
        # Cap hit before this feed's source entry exists: the
        # block still records cap_truncated and the
        # never-dispatched reason is cap_exceeded, so
        # correlated_invalidity sees the cap reason.
        reports = [{"run_id": "cap", "started_at":
                    "2027-01-04T14:30:00Z",
                    "reason": "cap_exceeded", "sources": []}]
        assembled = cr.assemble_feed_blocks(
            self.config, "cnbc-finance", reports)
        block = assembled["blocks"][0]
        self.assertTrue(block["cap_truncated"])
        self.assertIn("cap_exceeded",
                      block["never_dispatched_reasons"])
        self.assertNotIn("missing_tick_report",
                         block["never_dispatched_reasons"][:1])
        table = cr.correlated_invalidity(
            {"cnbc-finance": assembled["blocks"]})
        reasons = table[0]["invalid_by_feed"]["cnbc-finance"]
        self.assertIn("cap_truncated", reasons)


if __name__ == "__main__":
    unittest.main()
