"""Offline tests for the EDGAR sizing measurement dispatch.

No network: fetch/sleep/clock are injected fakes. The contact
is a fake string; the real one lives only in the Actions
secret and must never appear in the report.
"""
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from pipeline.ingest import edgar_sizing_actions as actions

FETCHED = datetime(2026, 12, 29, 18, 0, tzinfo=timezone.utc)
CONTACT = "fake-contact@example.invalid"


def atom(entries):
    """entries: list of (form, updated-or-None)."""
    body = []
    for i, (form, updated) in enumerate(entries):
        stamp = ("<updated>%s</updated>" % updated) if updated else ""
        body.append(
            "<entry><title>%s - Example Co (0000000001) (Filer)"
            "</title><link href=\"https://www.sec.gov/x/%d\"/>"
            "<id>urn:tag:sec.gov,2026:accession-number="
            "0000000001-26-%06d</id>"
            "<category term=\"%s\"/>%s"
            "<summary>Accession Number: 0000000001-26-%06d"
            "</summary></entry>" % (form, i, i, form, stamp, i))
    return ("<?xml version=\"1.0\"?>"
            "<feed xmlns=\"http://www.w3.org/2005/Atom\">"
            + "".join(body) + "</feed>").encode()


def iso(minutes_ago):
    return (FETCHED - timedelta(minutes=minutes_ago)).isoformat()


class MeasureTests(unittest.TestCase):
    def run_measure(self, sample="daytime", feeds=None, environ=None):
        feeds = feeds or {}
        calls = []
        sleeps = []

        def fetch(url, headers):
            calls.append((url, headers))
            for form, body in feeds.items():
                if ("type=" + form.replace(" ", "+")) in url:
                    return 200, body
            return 200, atom([(sample_form(url), iso(1))])

        def sample_form(url):
            for form in ("SCHEDULE 13D", "8-K", "6-K", "4"):
                if ("type=" + form.replace(" ", "+")) in url:
                    return form
            raise AssertionError(url)

        report = actions.measure(
            sample,
            environ={"USER_AGENT_CONTACT": CONTACT}
            if environ is None else environ,
            fetch=fetch, sleep=sleeps.append,
            clock=lambda: FETCHED, dispatch_id="123")
        return report, calls, sleeps

    def test_daytime_measures_four_forms_with_raw_stamps(self):
        feeds = {"4": atom([("4", iso(2)), ("424B2", iso(3)),
                            ("4", None)])}
        report, calls, sleeps = self.run_measure(feeds=feeds)
        self.assertTrue(report["ok"])
        self.assertEqual(report["writes_attempted"], 0)
        self.assertEqual([f["form_type"] for f in report["forms"]],
                         ["8-K", "6-K", "4", "SCHEDULE 13D"])
        self.assertEqual(sleeps, [15.0, 15.0, 15.0])
        form4 = report["forms"][2]
        self.assertEqual(form4["entries"], 3)
        # Spill occupies a page slot: its stamp is in the raw
        # list, and it is counted filtered, never a record.
        self.assertEqual(len(form4["entry_timestamps_sorted"]), 3)
        self.assertIn(iso(3), form4["entry_timestamps_sorted"])
        self.assertEqual(form4["exact_form_records"], 2)
        self.assertEqual(form4["filtered_form_mismatch"], 1)
        self.assertEqual(form4["summary"]["unparseable_timestamps"], 1)
        self.assertFalse(form4["summary"]["fresh_per_window_exact"])
        for url, headers in calls:
            self.assertIn("count=100", url)
            self.assertIn(CONTACT, headers["User-Agent"])
        self.assertNotIn(CONTACT, json.dumps(report))

    def test_role_pair_accessions_recorded_paired(self):
        # Two entries, one filing (13D role-pair shape): the
        # atom() helper mints a distinct accession per entry,
        # so build the paired feed by hand.
        entry = (
            "<entry><title>SCHEDULE 13D - Example Co "
            "(0000000001) (%s)</title>"
            "<link href=\"https://www.sec.gov/x/1\"/>"
            "<id>urn:tag:sec.gov,2026:accession-number="
            "0000000001-26-000007</id>"
            "<category term=\"SCHEDULE 13D\"/>"
            "<updated>%s</updated>"
            "<summary>Accession Number: "
            "0000000001-26-000007</summary></entry>")
        feed = ("<?xml version=\"1.0\"?>"
                "<feed xmlns=\"http://www.w3.org/2005/Atom\">"
                + entry % ("Filer", iso(2))
                + entry % ("Subject", iso(2))
                + "</feed>").encode()
        report, calls, sleeps = self.run_measure(
            feeds={"SCHEDULE 13D": feed})
        form = report["forms"][3]
        self.assertEqual(form["entries"], 2)
        self.assertEqual(form["entries_recorded"], [
            {"updated": iso(2),
             "accession": "0000000001-26-000007"},
            {"updated": iso(2),
             "accession": "0000000001-26-000007"}])
        summary = form["summary"]
        self.assertEqual(summary["unique_accessions"], 1)
        self.assertEqual(
            summary["entries_per_unique_accession"], 2.0)
        self.assertEqual(
            summary["unique_accessions_in_window"], 1)

    def test_entry_accessions_link_rel_rule_matches_parser(self):
        # Data #370 nit 2: the link fallback must use
        # parse_atom's rel rule (absent/alternate only), not
        # first href. Entry 1: rel=self carries a different
        # accession than rel=alternate; the alternate wins.
        # Entry 2: only a rel=self link, no id/summary
        # accession -- identity is missing, never the self
        # href's accession.
        def entry(links):
            return ("<entry><title>4 - Example Co</title>" + links
                    + "<id>urn:tag:sec.gov,2026:no-accession</id>"
                    "<category term=\"4\"/>"
                    "<updated>%s</updated>"
                    "<summary>no accession here</summary>"
                    "</entry>" % iso(1))
        feed = ("<?xml version=\"1.0\"?>"
                "<feed xmlns=\"http://www.w3.org/2005/Atom\">"
                + entry(
                    "<link rel=\"self\" href=\"https://www.sec.gov/"
                    "Archives/0000000001-26-000099-index.htm\"/>"
                    "<link rel=\"alternate\" href=\"https://www."
                    "sec.gov/Archives/0000000001-26-000007-"
                    "index.htm\"/>")
                + entry(
                    "<link rel=\"self\" href=\"https://www.sec.gov/"
                    "Archives/0000000001-26-000098-index.htm\"/>")
                + "</feed>").encode()
        self.assertEqual(actions.entry_accessions(feed),
                         ["0000000001-26-000007", None])

    def test_post_close_sample_is_form4_only_no_sleep(self):
        report, calls, sleeps = self.run_measure(
            sample="post_close_form4")
        self.assertTrue(report["ok"])
        self.assertEqual([f["form_type"] for f in report["forms"]],
                         ["4"])
        self.assertEqual(sleeps, [])

    def test_missing_contact_refuses_before_any_fetch(self):
        calls = []
        with self.assertRaises(actions.MeasurementError):
            actions.measure(
                "daytime", environ={},
                fetch=lambda u, h: calls.append(u),
                sleep=lambda s: None, clock=lambda: FETCHED)
        self.assertEqual(calls, [])

    def test_unknown_sample_refused(self):
        with self.assertRaises(actions.MeasurementError):
            actions.measure(
                "everything",
                environ={"USER_AGENT_CONTACT": CONTACT},
                fetch=lambda u, h: (200, b""),
                sleep=lambda s: None, clock=lambda: FETCHED)

    def test_per_form_failure_named_others_still_measure(self):
        def fetch(url, headers):
            if "type=6-K" in url:
                raise actions.MeasurementError("http_403")
            form = "8-K" if "8-K" in url else (
                "SCHEDULE 13D" if "13D" in url else "4")
            return 200, atom([(form, iso(1))])

        report = actions.measure(
            "daytime", environ={"USER_AGENT_CONTACT": CONTACT},
            fetch=fetch, sleep=lambda s: None,
            clock=lambda: FETCHED)
        self.assertFalse(report["ok"])
        by_form = {f["form_type"]: f for f in report["forms"]}
        self.assertEqual(by_form["6-K"]["error"], "http_403")
        self.assertTrue(by_form["8-K"]["ok"])
        self.assertTrue(by_form["SCHEDULE 13D"]["ok"])

    def test_cli_writes_report_and_exit_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "report.json")
            old = os.environ.pop("USER_AGENT_CONTACT", None)
            try:
                code = actions.main(
                    ["--sample", "daytime", "--report", path])
            finally:
                if old is not None:
                    os.environ["USER_AGENT_CONTACT"] = old
            self.assertEqual(code, 1)
            with open(path) as fh:
                report = json.load(fh)
            self.assertFalse(report["ok"])
            self.assertIn("missing_user_agent_contact",
                          report["error"])


if __name__ == "__main__":
    unittest.main()
