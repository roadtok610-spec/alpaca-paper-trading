"""Cadence enforcement tests (Primary ruling on PR #292, Data nits
1-3): poll_interval_minutes is enforced in the run loop, keyed off
last *attempt* (attempts-counting, same philosophy as the R2 caps),
with failure backoff that treats 401/403 (auth / free-plan
ineligible) differently from 429 (quota). A dry-run fetch counts
against cadence exactly like a write-mode fetch, because it counts
against the source's quota either way.

Persistence while R2 writes stay dormant/Ben-gated: there is no
durable cross-run store wired into the workflow, so a source slower
than the 15-minute tick fails closed (skipped, never silent) unless
the caller supplies cadence state explicitly. Missing state (no
file, no entry) is never "never attempted": first seeding is an
explicit operator action recorded as an operator-seeded entry.
State is carried in the run report and manifest labelled
non-authoritative-across-runs so a later, Ben-gated wiring can
reconstruct it from the latest manifest without mistaking a
shadow/manual report for proof cadence held across runs. An
unexpected exception after a fetch starts records
outcome_unknown, and the CLI writes state back in a finally.
"""
import copy
import json
import os
import sys
import math
import tempfile
import unittest
from unittest import mock
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest import main as cli_module  # noqa: E402
from pipeline.ingest import run as run_module  # noqa: E402
from pipeline.ingest.batcher import batch_records  # noqa: E402
from pipeline.ingest.cadence import seed_entry, skip_reason  # noqa: E402
from pipeline.ingest.fetcher import Transport  # noqa: E402
from pipeline.ingest.main import main as cli_main  # noqa: E402
from pipeline.ingest.registry import (  # noqa: E402
    RegistryError,
    load_registry,
    validate_registry,
)
from pipeline.ingest.run import run_ingest  # noqa: E402
from pipeline.mock_r2 import MockR2  # noqa: E402
from pipeline.tests.helpers import google_only_registry  # noqa: E402

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "fixtures")
PIPELINE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NOW = datetime(2026, 12, 23, 12, 0, 0, tzinfo=timezone.utc)
SOURCE_ID = "google-news-earnings-guidance"


def read_fixture(name):
    with open(os.path.join(FIXTURES, name), "rb") as fh:
        return fh.read()


class StatusTransport(Transport):
    def __init__(self, status=200):
        self.status = status
        self.calls = []

    def get(self, url, headers, timeout):
        self.calls.append(url)
        if self.status == 200:
            return 200, {}, read_fixture("google-news-basic.xml")
        return self.status, {}, b""


def slow_registry(interval_minutes=1440):
    registry = google_only_registry()
    for entry in registry["sources"]:
        if entry["id"] == SOURCE_ID:
            entry["poll_interval_minutes"] = interval_minutes
    return registry


def seeded_state(now=NOW):
    # Explicit operator seeding: the only legitimate first-poll
    # record for a slow source (missing entry fails closed).
    return {SOURCE_ID: seed_entry(now)}


def run(registry=None, transport=None, now=NOW, **kwargs):
    kwargs.setdefault("store", MockR2())
    kwargs.setdefault("run_id", "cadence-test")
    kwargs.setdefault("sleep", lambda seconds: None)
    return run_ingest(registry=registry or slow_registry(),
                      transport=transport or StatusTransport(),
                      now=now, **kwargs)


class CadenceEnforcementTestCase(unittest.TestCase):
    def test_slow_source_without_state_fails_closed_skipped(self):
        # No cadence state supplied (the workflow today): a daily
        # source must never fetch on the q15 tick just because
        # cross-run state was lost. Skipped, recorded, not silent.
        transport = StatusTransport()
        report = run(transport=transport)
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(transport.calls, [])
        source = report["sources"][0]
        self.assertEqual(source["source"], SOURCE_ID)
        self.assertTrue(source["skipped_cadence"])
        self.assertEqual(source["cadence_skip_reason"],
                         "cadence_state_unavailable")
        self.assertEqual(source["items_seen"], 0)
        self.assertIsNone(report["cadence_state"])

    def test_slow_source_missing_entry_fails_closed(self):
        # Supplied state with no entry for an enabled slow source:
        # missing is never "never attempted, first poll due" — a
        # lost/deleted entry must not silently re-seed and poll.
        transport = StatusTransport()
        report = run(transport=transport, cadence_state={})
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(transport.calls, [])
        source = report["sources"][0]
        self.assertTrue(source["skipped_cadence"])
        self.assertEqual(source["cadence_skip_reason"],
                         "cadence_state_unavailable")

    def test_slow_source_with_seeded_state_fetches_and_records(self):
        transport = StatusTransport()
        state = seeded_state()
        report = run(transport=transport, cadence_state=state)
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(len(transport.calls), 1)
        entry = report["cadence_state"][SOURCE_ID]
        self.assertEqual(entry["last_attempt_at"],
                         "2026-12-23T12:00:00Z")
        self.assertEqual(entry["last_outcome"], "success")
        self.assertEqual(entry["next_eligible_at"],
                         "2026-12-24T12:00:00Z")
        self.assertEqual(entry["consecutive_failures"], 0)
        # The caller's dict is updated in place and the manifest
        # carries the same state for later reconstruction.
        self.assertEqual(state[SOURCE_ID], entry)
        self.assertEqual(report["manifest"]["cadence_state"],
                         report["cadence_state"])
        # Seeding provenance stays distinguishable after the first
        # attempt overwrites the seed-only entry.
        self.assertTrue(entry["operator_seeded"])
        self.assertEqual(entry["seeded_at"], "2026-12-23T12:00:00Z")
        # Report and manifest label the state
        # non-authoritative-across-runs: a shadow/manual report is
        # not proof cadence held across runs.
        self.assertEqual(report["cadence_state_authority"],
                         "non-authoritative-across-runs")
        self.assertEqual(
            report["manifest"]["cadence_state_authority"],
            "non-authoritative-across-runs")

    def test_not_due_source_skips_without_fetching(self):
        state = {SOURCE_ID: {
            "last_attempt_at": "2026-12-23T11:45:00Z",
            "last_outcome": "success",
            "next_eligible_at": "2026-12-24T11:45:00Z",
            "consecutive_failures": 0,
        }}
        transport = StatusTransport()
        report = run(transport=transport, cadence_state=state)
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(transport.calls, [])
        source = report["sources"][0]
        self.assertTrue(source["skipped_cadence"])
        self.assertEqual(source["cadence_skip_reason"], "not_due")
        self.assertEqual(source["next_eligible_at"],
                         "2026-12-24T11:45:00Z")
        self.assertEqual(source["last_attempt_at"],
                         "2026-12-23T11:45:00Z")

    def test_due_exactly_at_next_eligible_fetches(self):
        state = {SOURCE_ID: {
            "last_attempt_at": "2026-12-22T12:00:00Z",
            "last_outcome": "success",
            "next_eligible_at": "2026-12-23T12:00:00Z",
            "consecutive_failures": 0,
        }}
        transport = StatusTransport()
        report = run(transport=transport, cadence_state=state)
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(len(transport.calls), 1)

    def test_dry_run_attempt_counts_against_cadence(self):
        state = seeded_state()
        report = run(cadence_state=state, mode="dry-run")
        self.assertEqual(report["mode"], "dry-run")
        self.assertEqual(report["writes_attempted"], 0)
        self.assertIn(SOURCE_ID, report["cadence_state"])
        # The very next q15 tick with that state skips.
        transport = StatusTransport()
        followup = run(transport=transport,
                       now=NOW + timedelta(minutes=15),
                       cadence_state=state)
        self.assertEqual(transport.calls, [])
        self.assertTrue(followup["sources"][0]["skipped_cadence"])

    def test_auth_failure_backs_off_a_week_and_stops_burning(self):
        for status in (401, 403):
            with self.subTest(status=status):
                state = seeded_state()
                transport = StatusTransport(status=status)
                report = run(transport=transport, cadence_state=state)
                self.assertEqual(report["outcome"], "failed")
                entry = report["cadence_state"][SOURCE_ID]
                self.assertEqual(entry["last_outcome"],
                                 "http_%d" % status)
                self.assertEqual(entry["consecutive_failures"], 1)
                # 401/403 = bad key or free-plan ineligible: retrying
                # tomorrow cannot fix it, so back off a week (an
                # operator fixing the key resets state explicitly).
                self.assertEqual(entry["next_eligible_at"],
                                 "2026-12-30T12:00:00Z")
                # Next q15 tick: skipped, no quota burn, run succeeds
                # instead of failing every quarter hour.
                transport2 = StatusTransport(status=status)
                followup = run(transport=transport2,
                               now=NOW + timedelta(minutes=15),
                               cadence_state=state)
                self.assertEqual(followup["outcome"], "success")
                self.assertEqual(transport2.calls, [])

    def test_quota_failure_backs_off_a_day(self):
        # Interval is hourly here so the 429 rule (a full day, quota
        # resets daily) is distinguishable from plain interval.
        state = seeded_state()
        report = run(registry=slow_registry(60),
                     transport=StatusTransport(status=429),
                     cadence_state=state)
        # Throttled = counted non-failure tick (Dec 23 ruling);
        # the cadence backoff below is unchanged.
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(report["reason"], "throttled")
        entry = report["cadence_state"][SOURCE_ID]
        self.assertEqual(entry["last_outcome"], "http_429")
        self.assertEqual(entry["next_eligible_at"],
                         "2026-12-24T12:00:00Z")

    def test_transient_failure_single_attempt_then_interval_backoff(self):
        # Slow sources get exactly one transport attempt per poll:
        # in-run retries would each count against the source quota,
        # so cadence itself is the retry mechanism.
        state = seeded_state()
        transport = StatusTransport(status=500)
        report = run(transport=transport, cadence_state=state)
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(len(transport.calls), 1)
        entry = report["cadence_state"][SOURCE_ID]
        self.assertEqual(entry["last_outcome"], "http_500")
        self.assertEqual(entry["next_eligible_at"],
                         "2026-12-24T12:00:00Z")
        # A second consecutive transient failure doubles the wait.
        transport2 = StatusTransport(status=500)
        report2 = run(transport=transport2,
                      now=NOW + timedelta(days=1),
                      cadence_state=state)
        self.assertEqual(report2["outcome"], "failed")
        self.assertEqual(
            report2["cadence_state"][SOURCE_ID]["next_eligible_at"],
            "2026-12-26T12:00:00Z")
        self.assertEqual(
            report2["cadence_state"][SOURCE_ID]
            ["consecutive_failures"], 2)

    def test_invalid_cadence_state_fails_closed_before_fetch(self):
        for bad in ("not-a-dict",
                    {SOURCE_ID: "not-a-dict"},
                    {SOURCE_ID: {"last_attempt_at": "soon",
                                 "next_eligible_at": "later"}},
                    {SOURCE_ID: {
                        "last_attempt_at": "2026-12-23T12:00:00Z",
                        "next_eligible_at": "2026-12-22T12:00:00Z"}},
                    # No attempt and not operator-seeded: malformed,
                    # never "never attempted, poll now".
                    {SOURCE_ID: {
                        "last_attempt_at": None,
                        "next_eligible_at": "2026-12-23T12:00:00Z"}},
                    # Operator-seeded without a seeded_at record.
                    {SOURCE_ID: {
                        "operator_seeded": True,
                        "last_attempt_at": None,
                        "next_eligible_at": "2026-12-23T12:00:00Z"}}):
            with self.subTest(bad=repr(bad)[:40]):
                transport = StatusTransport()
                report = run(transport=transport, cadence_state=bad)
                self.assertEqual(report["outcome"], "failed")
                self.assertEqual(report["reason"],
                                 "cadence_state_invalid")
                self.assertEqual(transport.calls, [])

    def test_fast_source_without_state_fetches_as_before(self):
        # The one enabled source polls at the tick cadence (15 min);
        # with no state supplied its behaviour is unchanged.
        transport = StatusTransport()
        report = run(registry=google_only_registry(),
                     transport=transport)
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(len(transport.calls), 1)
        self.assertNotIn("skipped_cadence", report["sources"][0])

    def test_unexpected_exception_records_outcome_unknown(self):
        # A parser bug (unexpected exception after the fetch
        # starts) must still record the attempt: otherwise a crash
        # loop re-polls every q15 tick and resets eligibility.
        state = seeded_state()
        transport = StatusTransport()
        with mock.patch.object(run_module, "parse_rss",
                               side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                run(transport=transport, cadence_state=state)
        self.assertEqual(len(transport.calls), 1)
        entry = state[SOURCE_ID]
        self.assertEqual(entry["last_outcome"], "outcome_unknown")
        self.assertEqual(entry["last_attempt_at"],
                         "2026-12-23T12:00:00Z")
        self.assertEqual(entry["consecutive_failures"], 1)
        self.assertEqual(entry["next_eligible_at"],
                         "2026-12-24T12:00:00Z")
        # Next q15 tick with that state: skipped, no quota burn.
        transport2 = StatusTransport()
        followup = run(transport=transport2,
                       now=NOW + timedelta(minutes=15),
                       cadence_state=state)
        self.assertEqual(followup["outcome"], "success")
        self.assertEqual(transport2.calls, [])


class RegistryCadenceValidationTestCase(unittest.TestCase):
    def test_poll_interval_must_be_positive_number(self):
        # NaN/inf included: NaN > 15 is False, so a NaN daily
        # source would read as fast and poll every tick.
        for bad in (0, -15, "15", True, None,
                    math.nan, math.inf, -math.inf):
            with self.subTest(bad=bad):
                registry = copy.deepcopy(load_registry())
                registry["sources"][0]["poll_interval_minutes"] = bad
                with self.assertRaises(RegistryError):
                    validate_registry(registry)


class BatchingArithmeticTestCase(unittest.TestCase):
    def test_fmp_roster_records_fit_one_batch_per_layer(self):
        # Data nit 2 on #292: 20 symbols x 10 records = 200 records.
        # Records batch across sources (500 records / 1 MiB per
        # batch), so the FMP roster lands in at most one extra raw
        # batch + one extra normalized batch + the manifest: 3 Put
        # attempts worst case on its own, far under the 80/run cap.
        records = [{"record_id": "fmp-%03d" % i, "symbol": "TEST"}
                   for i in range(200)]
        self.assertEqual(len(batch_records(records)), 1)

    def test_design_note_arithmetic_and_batching_stated(self):
        with open(os.path.join(PIPELINE_DIR, "docs",
                               "fmp-grades-design.md"),
                  encoding="utf-8") as fh:
            note = fh.read()
        self.assertIn("192/250", note)
        self.assertIn("77%", note)
        self.assertIn("records-per-Put", note)
        self.assertIn("last *attempt*", note)


class CliCadenceStateTestCase(unittest.TestCase):
    def _argv(self, tmp, *extra):
        registry_path = os.path.join(tmp, "registry.json")
        with open(registry_path, "w", encoding="utf-8") as fh:
            json.dump(slow_registry(), fh)
        return (["--registry", registry_path,
                 "--fixture",
                 os.path.join(FIXTURES, "google-news-basic.xml"),
                 "--cadence-state",
                 os.path.join(tmp, "cadence-state.json"),
                 "--report", os.path.join(tmp, "report.json")]
                + list(extra))

    def test_missing_state_file_fails_closed_without_seeding(self):
        # Missing file is never auto-seeded to {}: no fetch, no
        # file created, explicit seeding is the operator action.
        with tempfile.TemporaryDirectory() as tmp:
            argv = self._argv(tmp)
            self.assertEqual(cli_main(argv), 1)
            self.assertFalse(os.path.exists(
                os.path.join(tmp, "cadence-state.json")))

    def test_explicit_seeding_then_skips(self):
        with tempfile.TemporaryDirectory() as tmp:
            argv = self._argv(tmp)
            state_path = os.path.join(tmp, "cadence-state.json")
            report_path = os.path.join(tmp, "report.json")
            self.assertEqual(
                cli_main(argv + ["--seed-cadence-state"]), 0)
            with open(state_path, encoding="utf-8") as fh:
                state = json.load(fh)
            self.assertIn(SOURCE_ID, state)
            # Seeding is distinguishable in the record.
            self.assertTrue(state[SOURCE_ID]["operator_seeded"])
            self.assertIn("seeded_at", state[SOURCE_ID])
            with open(report_path, encoding="utf-8") as fh:
                report = json.load(fh)
            self.assertEqual(report["cadence_state_authority"],
                             "non-authoritative-across-runs")
            self.assertEqual(
                report["manifest"]["cadence_state_authority"],
                "non-authoritative-across-runs")
            # Second invocation inside the interval, no seed flag:
            # skipped, state file still records the first attempt.
            self.assertEqual(cli_main(argv), 0)
            with open(report_path, encoding="utf-8") as fh:
                report = json.load(fh)
            self.assertTrue(report["sources"][0]["skipped_cadence"])
            with open(state_path, encoding="utf-8") as fh:
                self.assertEqual(json.load(fh), state)

    def test_existing_empty_state_file_skips_slow_source(self):
        # An existing {} file with no entry for the enabled slow
        # source fails closed (skipped, recorded), never polls.
        with tempfile.TemporaryDirectory() as tmp:
            argv = self._argv(tmp)
            with open(os.path.join(tmp, "cadence-state.json"),
                      "w", encoding="utf-8") as fh:
                json.dump({}, fh)
            self.assertEqual(cli_main(argv), 0)
            with open(os.path.join(tmp, "report.json"),
                      encoding="utf-8") as fh:
                report = json.load(fh)
            source = report["sources"][0]
            self.assertTrue(source["skipped_cadence"])
            self.assertEqual(source["cadence_skip_reason"],
                             "cadence_state_unavailable")

    def test_state_written_back_when_run_raises(self):
        # Write-back is in a finally: an unexpected exception out
        # of run_ingest still persists recorded attempts (incl.
        # outcome_unknown), so a crash loop cannot reset
        # eligibility by losing the state file update.
        with tempfile.TemporaryDirectory() as tmp:
            argv = self._argv(tmp)
            state_path = os.path.join(tmp, "cadence-state.json")
            with open(state_path, "w", encoding="utf-8") as fh:
                json.dump(seeded_state(), fh)

            def crashing_run(**kwargs):
                kwargs["cadence_state"][SOURCE_ID] = {
                    "last_attempt_at": "2026-12-23T12:00:00Z",
                    "last_outcome": "outcome_unknown",
                    "next_eligible_at": "2026-12-24T12:00:00Z",
                    "consecutive_failures": 1,
                }
                raise RuntimeError("boom")

            with mock.patch.object(cli_module, "run_ingest",
                                   side_effect=crashing_run):
                with self.assertRaises(RuntimeError):
                    cli_main(argv)
            with open(state_path, encoding="utf-8") as fh:
                state = json.load(fh)
            self.assertEqual(state[SOURCE_ID]["last_outcome"],
                             "outcome_unknown")



class TickPhaseCadenceTestCase(unittest.TestCase):
    """Outlet tick-phase (Dec 26, 2026): q30 polls only in the
    :00/:30 tick windows, no cross-run state; other slow sources
    keep failing closed without state."""

    def entry(self, interval=30):
        return {"id": "cnbc-finance", "family": "cnbc",
                "poll_interval_minutes": interval,
                "cadence_mode": "tick-phase"}

    def at(self, minute, hour=12):
        return datetime(2026, 12, 26, hour, minute,
                        tzinfo=timezone.utc)

    def test_q30_due_only_in_phase_windows(self):
        for minute in (0, 7, 14, 30, 44):
            self.assertIsNone(
                skip_reason(self.entry(), None, self.at(minute)),
                minute)
        for minute in (15, 29, 45, 59):
            self.assertEqual(
                skip_reason(self.entry(), None, self.at(minute)),
                "not_due_tick_phase", minute)

    def test_q60_due_only_on_the_hour_window(self):
        self.assertIsNone(skip_reason(self.entry(60), None,
                                      self.at(0)))
        self.assertEqual(skip_reason(self.entry(60), None,
                                     self.at(30)),
                         "not_due_tick_phase")

    def test_supplied_state_still_governs_tick_phase(self):
        state = {"cnbc-finance": {
            "last_attempt_at": "2026-12-26T12:00:00Z",
            "next_eligible_at": "2026-12-26T13:00:00Z",
            "consecutive_failures": 1}}
        self.assertEqual(skip_reason(self.entry(), state,
                                     self.at(30)), "not_due")

    def test_non_tick_phase_slow_source_still_fails_closed(self):
        entry = self.entry()
        del entry["cadence_mode"]
        self.assertEqual(skip_reason(entry, None, self.at(0)),
                         "cadence_state_unavailable")


if __name__ == "__main__":
    unittest.main()
