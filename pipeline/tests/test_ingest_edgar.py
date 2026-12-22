"""Tests for EDGAR dormant prep (plan Phase 5a, source protocol 1-3).

EDGAR 8-K/6-K are registered DISABLED with a fixture-first Atom
parser. Nothing polls SEC: enabling needs Ben's go-ahead plus a
declared User-Agent contact (SEC fair access), enforced in registry
validation. Fixture is synthetic, never captured live.
"""
import copy
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest.edgar import parse_atom  # noqa: E402
from pipeline.ingest.registry import (  # noqa: E402
    RegistryError,
    enabled_sources,
    feed_url,
    load_registry,
    validate_registry,
)
from pipeline.ingest.rss import FeedParseError  # noqa: E402
from pipeline.ingest.run import apply_observations, run_ingest  # noqa: E402

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "fixtures")


def fixture_bytes(name):
    with open(os.path.join(FIXTURES, name), "rb") as fh:
        return fh.read()


class EdgarRegistryTestCase(unittest.TestCase):
    def setUp(self):
        self.registry = load_registry()
        self.edgar = [s for s in self.registry["sources"]
                      if s["family"] == "edgar"]

    def test_edgar_registered_disabled(self):
        self.assertEqual(sorted(s["id"] for s in self.edgar),
                         ["edgar-6k", "edgar-8k"])
        for source in self.edgar:
            self.assertFalse(source["enabled"])
            self.assertEqual(source["kind"], "atom")
            self.assertEqual(source["host"], "www.sec.gov")
            # Far inside SEC fair access (<=10 req/s declared UA).
            self.assertLessEqual(source["rate_limit_per_minute"], 4)
            self.assertEqual(source["terms_status"],
                             "pending-user-agent-contact")
        enabled = enabled_sources(self.registry)
        self.assertEqual([s["id"] for s in enabled],
                         ["google-news-earnings-guidance"])

    def test_edgar_feed_url(self):
        entry = [s for s in self.edgar if s["id"] == "edgar-8k"][0]
        self.assertEqual(
            feed_url(entry),
            "https://www.sec.gov/cgi-bin/browse-edgar"
            "?action=getcurrent&type=8-K&owner=include"
            "&count=100&output=atom")

    def test_enabling_edgar_without_contact_rejected(self):
        bad = copy.deepcopy(self.registry)
        for source in bad["sources"]:
            if source["id"] == "edgar-8k":
                source["enabled"] = True
        with self.assertRaises(RegistryError):
            validate_registry(bad)

    def test_edgar_without_form_type_rejected(self):
        bad = copy.deepcopy(self.registry)
        for source in bad["sources"]:
            if source["id"] == "edgar-8k":
                del source["form_type"]
        with self.assertRaises(RegistryError):
            validate_registry(bad)


class ParseAtomTestCase(unittest.TestCase):
    def test_fixture_golden(self):
        result = parse_atom(fixture_bytes("edgar-8k-atom.xml"))
        self.assertEqual(len(result.records), 2)
        first = result.records[0]
        # Accession number is the source-native identity.
        self.assertEqual(first.source_native_id,
                         "0000000001-26-000001")
        self.assertEqual(first.guid,
                         "urn:tag:sec.gov,2008:accession-number="
                         "0000000001-26-000001")
        self.assertEqual(first.title,
                         "8-K - ACME CORP (0000000001) (Filer)")
        self.assertEqual(first.source_name, "ACME CORP")
        self.assertEqual(first.pub_date_raw,
                         "2026-12-21T22:01:00-05:00")
        self.assertIn("Item 2.02", first.description)
        self.assertNotIn("<b>", first.description)

    def test_missing_link_is_terminal_failure_not_dropped(self):
        result = parse_atom(fixture_bytes("edgar-8k-atom.xml"))
        self.assertEqual(len(result.failures), 1)
        failure = result.failures[0]
        self.assertEqual(failure["item_index"], 2)
        self.assertEqual(failure["field"], "link")
        self.assertTrue(failure["terminal"])

    def test_broken_xml_raises(self):
        with self.assertRaises(FeedParseError):
            parse_atom(b"<feed><entry>")

    def test_rss_root_rejected(self):
        with self.assertRaises(FeedParseError):
            parse_atom(fixture_bytes("google-news-basic.xml"))

    def test_accession_dedupe_and_blank_source_id(self):
        parsed = parse_atom(fixture_bytes("edgar-8k-atom.xml"))
        kwargs = dict(source="edgar", feed_url="https://www.sec.gov/x",
                      fetched_at="2026-12-22T03:04:33Z",
                      registry_version="registry/v1",
                      source_id="edgar-8k")
        records, dupes, _h, _f = apply_observations(
            {}, parsed.records, **kwargs)
        self.assertEqual((len(records), dupes), (2, 0))
        self.assertEqual(records[0]["source_native_id"],
                         "0000000001-26-000001")
        self.assertEqual(records[0]["provenance"]["source_id"],
                         "edgar-8k")
        # Data nit on PR #277: blank source_id must raise even when
        # there are no observations to stamp.
        with self.assertRaises(ValueError):
            apply_observations({}, [], **{**kwargs, "source_id": " "})


class _FixtureTransport:
    def __init__(self, body):
        self.body = body
        self.urls = []

    def get(self, url, headers, timeout):
        self.urls.append(url)
        return 200, {}, self.body


class EdgarRunDispatchTestCase(unittest.TestCase):
    def test_run_dispatches_atom_by_kind_dry_run(self):
        registry = copy.deepcopy(load_registry())
        for source in registry["sources"]:
            source["enabled"] = source["id"] == "edgar-8k"
            if source["id"] == "edgar-8k":
                source["user_agent_contact"] = "test@example.invalid"
        validate_registry(registry)
        transport = _FixtureTransport(
            fixture_bytes("edgar-8k-atom.xml"))
        report = run_ingest(registry=registry, transport=transport,
                            sleep=lambda _s: None)
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(report["writes_attempted"], 0)
        self.assertEqual(report["sources"][0]["records"], 2)
        self.assertEqual(len(transport.urls), 1)
        self.assertIn("type=8-K", transport.urls[0])


if __name__ == "__main__":
    unittest.main()
