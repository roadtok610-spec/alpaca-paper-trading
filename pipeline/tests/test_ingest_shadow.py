"""Phase 2 (PR S) shadow-schedule guard tests.

Ben's Dec 21 23:30 MST go-ahead: scheduled dry runs for ONE shadow
day, null writer only, no R2 writes, EDGAR/Alpaca News disabled.
The guard is what keeps that from becoming standing shadow mode:
a scheduled tick fetches only inside the pinned UTC window; every
other scheduled tick exits before any fetch with an explicit
outside_shadow_date evidence record. Manual dispatch is unaffected.
"""
import os
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest.shadow import (  # noqa: E402
    evaluate_shadow_guard,
    regime_for,
    scheduled_tick_floor,
)

SHADOW_DATE = "2026-12-22"
NOT_BEFORE = "14:15"


def at(text):
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=timezone.utc)


class ShadowGuardTestCase(unittest.TestCase):
    def guard(self, moment):
        return evaluate_shadow_guard(
            moment, shadow_date=SHADOW_DATE, not_before=NOT_BEFORE)

    def test_tick_inside_window_fetches(self):
        result = self.guard(at("2026-12-22T14:15:20Z"))
        self.assertTrue(result["fetch_allowed"])
        self.assertIsNone(result["reason"])

    def test_last_tick_of_shadow_date_fetches(self):
        self.assertTrue(
            self.guard(at("2026-12-22T23:45:05Z"))["fetch_allowed"])

    def test_tick_before_window_on_shadow_date_exits(self):
        result = self.guard(at("2026-12-22T14:00:10Z"))
        self.assertFalse(result["fetch_allowed"])
        self.assertEqual(result["reason"], "outside_shadow_date")

    def test_tick_day_after_exits(self):
        result = self.guard(at("2026-12-23T00:00:10Z"))
        self.assertFalse(result["fetch_allowed"])
        self.assertEqual(result["reason"], "outside_shadow_date")

    def test_tick_day_before_exits(self):
        self.assertFalse(
            self.guard(at("2026-12-21T20:00:10Z"))["fetch_allowed"])

    def test_full_day_window_when_not_before_midnight(self):
        # The Dec 23 clean-96 alternative is the same guard with
        # not_before=00:00; no code change, two workflow env lines.
        result = evaluate_shadow_guard(
            at("2026-12-23T00:00:10Z"), shadow_date="2026-12-23",
            not_before="00:00")
        self.assertTrue(result["fetch_allowed"])

    def test_naive_datetime_rejected(self):
        with self.assertRaises(ValueError):
            self.guard(datetime(2026, 12, 22, 15, 0))

    def test_malformed_shadow_date_rejected(self):
        with self.assertRaises(ValueError):
            evaluate_shadow_guard(
                at("2026-12-22T15:00:00Z"), shadow_date="Dec 22",
                not_before=NOT_BEFORE)

    def test_malformed_not_before_rejected(self):
        with self.assertRaises(ValueError):
            evaluate_shadow_guard(
                at("2026-12-22T15:00:00Z"), shadow_date=SHADOW_DATE,
                not_before="2:15pm")

    def test_trailing_newline_rejected(self):
        # fullmatch, not match-with-$: $ also matches before a
        # trailing newline, so "14:15\n" used to parse as valid.
        with self.assertRaises(ValueError):
            evaluate_shadow_guard(
                at("2026-12-22T15:00:00Z"), shadow_date=SHADOW_DATE,
                not_before="14:15\n")
        with self.assertRaises(ValueError):
            evaluate_shadow_guard(
                at("2026-12-22T15:00:00Z"),
                shadow_date="2026-12-22\n", not_before=NOT_BEFORE)

    def test_evidence_fields_present(self):
        result = self.guard(at("2026-12-23T00:00:42Z"))
        self.assertEqual(result["shadow_date"], SHADOW_DATE)
        self.assertEqual(result["not_before_utc"], NOT_BEFORE)
        self.assertEqual(result["actual_start_utc"],
                         "2026-12-23T00:00:42Z")
        self.assertEqual(result["scheduled_tick_utc"],
                         "2026-12-23T00:00:00Z")
        self.assertEqual(result["schedule_lag_seconds"], 42)


class ScheduledTickFloorTestCase(unittest.TestCase):
    def test_floors_to_quarter_hour(self):
        tick = scheduled_tick_floor(at("2026-12-22T14:17:59Z"))
        self.assertEqual(tick, at("2026-12-22T14:15:00Z"))

    def test_exact_tick_unchanged(self):
        tick = scheduled_tick_floor(at("2026-12-22T14:30:00Z"))
        self.assertEqual(tick, at("2026-12-22T14:30:00Z"))


class RegimeTestCase(unittest.TestCase):
    """Data's readout pin: bucket ticks by market regime before any
    daily extrapolation (39-tick and 96-tick days mix regimes)."""

    def test_buckets(self):
        cases = {
            "2026-12-23T03:00:00Z": "overnight",
            "2026-12-22T14:15:00Z": "pre_open",
            "2026-12-22T14:30:00Z": "session",
            "2026-12-22T21:00:00Z": "session",
            "2026-12-22T21:15:00Z": "post_close",
        }
        for text, expected in cases.items():
            self.assertEqual(regime_for(at(text)), expected, text)


class ScheduledCliTestCase(unittest.TestCase):
    """CLI wiring: guard exit fetches nothing; a scheduled tick
    inside the window still cannot write."""

    def _run_cli(self, argv):
        import io
        import json
        import tempfile
        from contextlib import redirect_stdout

        from pipeline.ingest.main import main

        with tempfile.NamedTemporaryFile(
                suffix=".json", delete=False) as fh:
            report_path = fh.name
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(argv + ["--report", report_path])
        with open(report_path, encoding="utf-8") as fh:
            return code, json.load(fh)

    def _assert_cli_ok(self, code, report):
        # Surface the report's outcome/reason in the failure
        # message: a bare "1 != 0" from a full-registry CLI run
        # is not diagnosable from CI alone (QA note on PR #368,
        # Dec 29, 2026).
        self.assertEqual(
            code, 0,
            "CLI exit %r: outcome=%r reason=%r detail=%r" % (
                code, report.get("outcome"), report.get("reason"),
                report.get("detail")))

    def test_guard_exit_report(self):
        code, report = self._run_cli([
            "--event-name", "schedule",
            "--shadow-date", "2020-01-01",
            "--shadow-not-before-utc", "00:00"])
        self.assertEqual(code, 0)
        self.assertEqual(report["outcome"], "guard_exit")
        self.assertEqual(report["reason"], "outside_shadow_date")
        self.assertFalse(report["fetch_attempted"])
        self.assertEqual(report["writes_attempted"], 0)

    def test_scheduled_tick_forces_dry_run(self):
        import os
        from datetime import datetime, timezone
        from unittest import mock

        fixture = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "fixtures",
            "google-news-basic.xml")
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        # EDGAR (Dec 25, 2026) + Alpaca News (Dec 26, 2026) are
        # enabled: the fixture CLI run needs contact/credential
        # env or it correctly fails closed; the fixture transport
        # serves EDGAR an empty Atom feed and Alpaca an empty
        # news page.
        with mock.patch.dict(os.environ,
                             {"PIPELINE_WRITES_ENABLED": "true",
                              "ALPACA_NEWS_API_KEY_ID": "test-key-id",
                              "ALPACA_NEWS_API_SECRET_KEY":
                                  "test-secret",
                              "USER_AGENT_CONTACT":
                                  "Test test@example.invalid",
                              "FINNHUB_API_KEY": "test-key"}), \
                mock.patch("time.sleep", lambda _s: None):
            code, report = self._run_cli([
                "--event-name", "schedule",
                "--shadow-date", today,
                "--shadow-not-before-utc", "00:00",
                "--mode", "write",
                "--fixture", fixture])
        self._assert_cli_ok(code, report)
        self.assertEqual(report["mode"], "dry-run")
        self.assertEqual(report["writes_attempted"], 0)
        self.assertTrue(report["fetch_attempted"])
        self.assertIn("regime", report["shadow"])


    def test_manual_dispatch_report_has_fetch_attempted(self):
        # fetch_attempted is unconditional evidence (Phase 2
        # readout pin): a fetched tick says so whether it was a
        # scheduled shadow tick or a staffed manual dispatch, so
        # coverage denominators never depend on event type.
        fixture = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "fixtures",
            "google-news-basic.xml")
        from unittest import mock
        with mock.patch.dict(
                os.environ,
                {"ALPACA_NEWS_API_KEY_ID": "test-key-id",
                 "ALPACA_NEWS_API_SECRET_KEY": "test-secret",
                 "USER_AGENT_CONTACT": "Test test@example.invalid",
                 "FINNHUB_API_KEY": "test-key"}), \
                mock.patch("time.sleep", lambda _s: None):
            code, report = self._run_cli(["--fixture", fixture])
        self._assert_cli_ok(code, report)
        self.assertTrue(report["fetch_attempted"])
        self.assertEqual(report["writes_attempted"], 0)


class FixtureTransportShapeTestCase(unittest.TestCase):
    """Every enabled source gets a fixture body its parser can
    read, at any tick.

    Regression pin for PR #368 CI (Dec 29, 2026): Business
    Insider (Atom, q30 phase-offset 15) was enabled Dec 29 but
    the fixture transport served it the Google News RSS fixture,
    so the full-registry CLI tests above passed on :00/:30
    ticks and failed with feed_parse_error on :15/:45 ticks.
    This check is tick-independent: enabling a source whose
    host/kind the fixture transport does not shape correctly
    fails here immediately.
    """

    def test_enabled_sources_get_parseable_fixture_shape(self):
        import json
        import xml.etree.ElementTree as ET

        from pipeline.ingest.main import _FixtureTransport
        from pipeline.ingest.registry import (
            enabled_sources, load_registry)

        fixture = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "fixtures",
            "google-news-basic.xml")
        transport = _FixtureTransport(fixture)
        for entry in enabled_sources(load_registry()):
            url = "https://%s/" % entry["host"]
            status, _headers, body = transport.get(url, {}, 5)
            self.assertEqual(status, 200, entry["id"])
            kind = entry["kind"]
            if kind.endswith("-json"):
                json.loads(body.decode("utf-8"))
            else:
                root = ET.fromstring(body)
                local = root.tag.rsplit("}", 1)[-1]
                expected = "feed" if kind == "atom" else "rss"
                self.assertEqual(
                    local, expected,
                    "%s (kind %r, host %r): fixture root %r, "
                    "expected %r -- teach _FixtureTransport this "
                    "host" % (entry["id"], kind, entry["host"],
                              local, expected))


if __name__ == "__main__":
    unittest.main()
