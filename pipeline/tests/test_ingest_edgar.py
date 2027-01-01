"""Tests for EDGAR (plan Phase 5a; enabled Dec 25, 2026).

EDGAR 8-K/6-K landed registered DISABLED with a fixture-first Atom
parser (PR #278), then enabled shadow-first once Ben supplied the
USER_AGENT_CONTACT Actions secret (Primary #pipeline
ts 1798243826.253749 + 1798247255.480029): dry-run ticks fetch and
count, writes stay behind PIPELINE_WRITES_ENABLED. The contact
value lives only in the secret/env -- registry carries the secret
NAME, missing/blank env fails closed before any fetch, and the
value never enters the report. Fixture is synthetic, never
captured live; no test makes a live SEC fetch.
"""
import copy
import json
import os
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest.edgar import (  # noqa: E402
    apply_lookback,
    canonical_form_type,
    form_matches,
    parse_atom,
    parse_entry_title,
)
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

    def test_edgar_registered_enabled_shadow_first(self):
        self.assertEqual(sorted(s["id"] for s in self.edgar),
                         ["edgar-6k", "edgar-8k"])
        for source in self.edgar:
            self.assertTrue(source["enabled"])
            self.assertEqual(source["kind"], "atom")
            self.assertEqual(source["host"], "www.sec.gov")
            # Approved q15 cadence; far inside SEC fair access
            # (<=10 req/s declared UA) at 4/minute.
            self.assertEqual(source["poll_interval_minutes"], 15)
            self.assertLessEqual(source["rate_limit_per_minute"], 4)
            self.assertEqual(source["terms_status"], "verified")
            # Secret NAME only; the contact value is never in
            # the (public) registry.
            self.assertEqual(
                source["user_agent_contact_secret_name"],
                "USER_AGENT_CONTACT")
            self.assertNotIn("user_agent_contact", source)
            # First-fetch flood bound (pre-registration):
            # 72h lookback stated in the registry.
            self.assertEqual(source["lookback_minutes"], 4320)
        enabled = enabled_sources(self.registry)
        self.assertEqual([s["id"] for s in enabled],
                         ["google-news-earnings-guidance",
                          "edgar-8k", "edgar-6k",
                          "alpaca-news", "cnbc-finance",
                          "benzinga-top-stories",
                          "business-insider-all",
                          "finnhub-general",
                          "federal-reserve-press-releases",
                          "oilprice-main",
                          "thestreet-full",
                          "zero-hedge-feed",
                          "cnbc-top-news",
                          "bbc-business"])

    def test_edgar_feed_url(self):
        # Exact URLs pinned (Data packet nit: pin the EDGAR URL
        # in the enablement PR, not just the host).
        for source_id, form in (("edgar-8k", "8-K"),
                                ("edgar-6k", "6-K")):
            entry = [s for s in self.edgar
                     if s["id"] == source_id][0]
            self.assertEqual(
                feed_url(entry),
                "https://www.sec.gov/cgi-bin/browse-edgar"
                "?action=getcurrent&type=%s&owner=include"
                "&count=100&output=atom" % form)

    def _mutated(self, **changes):
        bad = copy.deepcopy(self.registry)
        for source in bad["sources"]:
            if source["id"] == "edgar-8k":
                for key, value in changes.items():
                    if value is None:
                        source.pop(key, None)
                    else:
                        source[key] = value
        return bad

    def test_enabling_edgar_without_secret_name_rejected(self):
        with self.assertRaises(RegistryError):
            validate_registry(self._mutated(
                user_agent_contact_secret_name=None))

    def test_literal_contact_value_rejected(self):
        # A pasted contact must never validate, in either field:
        # the registry is public, the value is Ben's secret.
        with self.assertRaises(RegistryError):
            validate_registry(self._mutated(
                user_agent_contact="Test test@example.invalid"))
        with self.assertRaises(RegistryError):
            validate_registry(self._mutated(
                user_agent_contact_secret_name=
                "Test test@example.invalid"))

    def test_enabling_edgar_without_terms_verified_rejected(self):
        with self.assertRaises(RegistryError):
            validate_registry(self._mutated(
                terms_status="pending-user-agent-contact"))

    def test_edgar_fair_access_and_cadence_bounds(self):
        # >10 req/s or faster than the approved q15 cadence must
        # not validate, however the registry is edited.
        with self.assertRaises(RegistryError):
            validate_registry(self._mutated(
                rate_limit_per_minute=601))
        with self.assertRaises(RegistryError):
            validate_registry(self._mutated(
                poll_interval_minutes=5))
        with self.assertRaises(RegistryError):
            validate_registry(self._mutated(host="example.com"))

    def test_enabling_edgar_without_lookback_rejected(self):
        # Binding pre-registration (Primary ts
        # 1798232828.449209): enabled EDGAR without a positive
        # lookback must not validate.
        for changes in ({"lookback_minutes": None},
                        {"lookback_minutes": 0},
                        {"lookback_minutes": -60},
                        {"lookback_minutes": True}):
            with self.assertRaises(RegistryError, msg=changes):
                validate_registry(self._mutated(**changes))

    def test_edgar_without_form_type_rejected(self):
        bad = copy.deepcopy(self.registry)
        for source in bad["sources"]:
            if source["id"] == "edgar-8k":
                del source["form_type"]
        with self.assertRaises(RegistryError):
            validate_registry(bad)

    def test_edgar_form_type_pinned_allowlist(self):
        # Dec 29, 2026 parser slice: only the pinned forms may
        # register. Legacy/typo labels, amendments as their own
        # source, and Schedule 13G (out of scope) must not
        # validate; the pinned Form 4 / Schedule 13D labels do
        # (validating registers/enables nothing by itself).
        for form in ("SC 13D", "13D", "SCHEDULE 13D/A", "4/A",
                     "SCHEDULE 13G", "8-k", "10-K"):
            with self.assertRaises(RegistryError, msg=form):
                validate_registry(self._mutated(form_type=form))
        for form in ("8-K", "6-K", "4", "SCHEDULE 13D"):
            validate_registry(self._mutated(form_type=form))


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
        self.headers = []

    def get(self, url, headers, timeout):
        self.urls.append(url)
        self.headers.append(dict(headers))
        return 200, {}, self.body


CONTACT = "Test Operator test@example.invalid"
# Fixture filings are Dec 21, 2026; pin tick start inside the
# 72h lookback so dispatch tests are not wall-clock dependent.
NOW = datetime(2026, 12, 22, 3, 4, 33, tzinfo=timezone.utc)


class EdgarRunDispatchTestCase(unittest.TestCase):
    def _edgar_only(self):
        registry = copy.deepcopy(load_registry())
        for source in registry["sources"]:
            source["enabled"] = source["id"] == "edgar-8k"
        validate_registry(registry)
        return registry

    def test_run_dispatches_atom_and_threads_user_agent(self):
        transport = _FixtureTransport(
            fixture_bytes("edgar-8k-atom.xml"))
        report = run_ingest(
            registry=self._edgar_only(), transport=transport,
            sleep=lambda _s: None, now=NOW,
            environ={"USER_AGENT_CONTACT": CONTACT})
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(report["writes_attempted"], 0)
        self.assertEqual(report["sources"][0]["records"], 2)
        self.assertEqual(report["sources"][0]["items_seen"], 3)
        self.assertEqual(report["sources"][0]["dropped_stale"], 0)
        self.assertEqual(
            report["sources"][0]["dropped_unparseable_date"], 0)
        self.assertEqual(len(transport.urls), 1)
        self.assertIn("type=8-K", transport.urls[0])
        # Carried nit from PR #278: the contact is threaded into
        # the actual fetch User-Agent header, asserted here.
        self.assertIn(CONTACT,
                      transport.headers[0]["User-Agent"])
        # ...and nowhere in the report/manifest.
        self.assertNotIn(CONTACT, json.dumps(report))

    def test_missing_contact_fails_closed_before_any_fetch(self):
        # Shipped registry (Google first, then EDGAR): unset,
        # blank, or CRLF contact fails the whole run with ZERO
        # fetches -- never a Google-only tick that looks like
        # EDGAR coverage, never a header-injection vector.
        for environ in ({}, {"USER_AGENT_CONTACT": "  "},
                        {"USER_AGENT_CONTACT": "x\r\nInjected: y"}):
            transport = _FixtureTransport(
                fixture_bytes("edgar-8k-atom.xml"))
            report = run_ingest(
                registry=load_registry(), transport=transport,
                sleep=lambda _s: None, environ=environ)
            self.assertEqual(report["outcome"], "failed", environ)
            self.assertEqual(report["reason"],
                             "missing_user_agent_contact", environ)
            self.assertEqual(transport.urls, [], environ)
            self.assertEqual(report["writes_attempted"], 0)

    def test_per_host_spacing_between_edgar_fetches(self):
        # Google -> EDGAR 8-K: different hosts, no sleep. EDGAR
        # 8-K -> 6-K: same host, full 15s interval at 4/minute
        # (far inside SEC fair access). Sleep is recorded, not
        # actually waited.
        class RoutingTransport:
            def __init__(self):
                self.urls = []

            def get(self, url, headers, timeout):
                self.urls.append(url)
                if "sec.gov" in url:
                    return 200, {}, fixture_bytes(
                        "edgar-8k-atom.xml")
                if "data.alpaca.markets" in url:
                    return 200, {}, fixture_bytes(
                        "alpaca-news.json")
                if "finnhub.io" in url:
                    return 200, {}, fixture_bytes(
                        "finnhub-news.json")
                return 200, {}, fixture_bytes(
                    "google-news-basic.xml")

        sleeps = []
        transport = RoutingTransport()
        report = run_ingest(
            registry=load_registry(), transport=transport,
            sleep=sleeps.append, now=NOW,
            environ={"USER_AGENT_CONTACT": CONTACT,
                     "ALPACA_NEWS_API_KEY_ID": "test-key-id",
                     "ALPACA_NEWS_API_SECRET_KEY": "test-secret",
                     "FINNHUB_API_KEY": "test-key"})
        self.assertEqual(report["outcome"], "success")
        # Google + EDGAR x2 + Alpaca News (q15 shadow) +
        # CNBC/Benzinga (q30 tick-phase, NOW is in-window) +
        # Finnhub general (q15 shadow Dec 29, 2026) + Federal
        # Reserve press releases (q15 shadow Dec 29, 2026) +
        # TheStreet (q30 tick-phase offset 0 shadow Dec 30,
        # 2026, in-window at NOW; Business Insider/OilPrice
        # offset 15 are out of window) + BBC Business (q30
        # tick-phase offset 0 enabled Jan 1, 2027, in-window
        # at NOW; fixture RSS serves the outlets too).
        self.assertEqual(len(transport.urls), 10)
        self.assertEqual(len(sleeps), 1)
        self.assertGreater(sleeps[0], 14)
        self.assertLessEqual(sleeps[0], 15)

    def test_lookback_drops_stale_counted(self):
        # Fixture filings are Dec 21; a tick 10 days later drops
        # both parsed filings as stale, counted, and items_seen
        # stays the pre-filter count (2 kept-parse + 1 failure)
        # so the source report foots.
        transport = _FixtureTransport(
            fixture_bytes("edgar-8k-atom.xml"))
        report = run_ingest(
            registry=self._edgar_only(), transport=transport,
            sleep=lambda _s: None,
            now=datetime(2027, 1, 1, tzinfo=timezone.utc),
            environ={"USER_AGENT_CONTACT": CONTACT})
        self.assertEqual(report["outcome"], "success")
        source = report["sources"][0]
        self.assertEqual(source["records"], 0)
        self.assertEqual(source["dropped_stale"], 2)
        self.assertEqual(source["dropped_unparseable_date"], 0)
        self.assertEqual(source["items_seen"], 3)
        self.assertEqual(report["writes_attempted"], 0)

    def test_apply_lookback_unparseable_counted_separately(self):
        parsed = parse_atom(fixture_bytes("edgar-8k-atom.xml"))
        parsed.records[0].pub_date_raw = "not-a-date"
        parsed.records[1].pub_date_raw = "2026-12-21T21:58:00"
        kept, stale, unparseable = apply_lookback(
            parsed.records, NOW, 4320)
        # Unparseable and naive stamps cannot prove they are
        # inside the window: own count, never waved through.
        self.assertEqual((len(kept), stale, unparseable), (0, 0, 2))

    def test_amendment_own_accession_is_new_item(self):
        # Identity pin (Data BLOCK fold-in): an 8-K/A carries its
        # own accession, so it is a new item, not a version of
        # the original 8-K -- distinct source_native_id, no
        # dedupe collapse against the original.
        body = fixture_bytes("edgar-8k-atom.xml").replace(
            b"8-K - BETA", b"8-K/A - BETA").replace(
            b"0000000002-26-000002", b"0000000002-26-000099")
        parsed = parse_atom(body)
        self.assertEqual(
            [r.source_native_id for r in parsed.records],
            ["0000000001-26-000001", "0000000002-26-000099"])
        records, dupes, _h, _f = apply_observations(
            {}, parsed.records, source="edgar",
            feed_url="https://www.sec.gov/x",
            fetched_at="2026-12-22T03:04:33Z",
            registry_version="registry/v1", source_id="edgar-8k")
        self.assertEqual((len(records), dupes), (2, 0))
        self.assertNotEqual(records[0]["record_id"],
                            records[1]["record_id"])

    def test_workflow_maps_contact_secret_not_variable(self):
        path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(
                os.path.abspath(__file__)))),
            ".github", "workflows", "pipeline-ingest.yml")
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn(
            "USER_AGENT_CONTACT: "
            "${{ secrets.USER_AGENT_CONTACT }}", text)
        self.assertNotIn("vars.USER_AGENT_CONTACT", text)


def _atom(entries):
    """Synthetic Atom feed from (title, category_term, accession)
    triples; category_term None omits the category element."""
    body = []
    for title, term, accession in entries:
        category = ('<category label="form type" term="%s"/>' % term
                    if term else "")
        body.append(
            "<entry><title>%s</title>"
            '<link rel="alternate" href="https://www.sec.gov/'
            'Archives/edgar/data/1/%s/%s-index.htm"/>'
            "<summary>Filed: 2026-12-29 AccNo: %s</summary>"
            "<updated>2026-12-29T10:00:00-05:00</updated>%s"
            "<id>urn:tag:sec.gov,2008:accession-number=%s</id>"
            "</entry>" % (title, accession.replace("-", ""),
                          accession, accession, category,
                          accession))
    return ('<feed xmlns="http://www.w3.org/2005/Atom">'
            + "".join(body) + "</feed>").encode()


class FormPinningTestCase(unittest.TestCase):
    """Dec 29, 2026 QA parser slice (Tier-1 Form 4/13D verdict):
    exact-form re-filter against SEC prefix-match spill, counted
    filtered_form_mismatch, multi-word/role title parsing. No
    source is registered by these tests; fixtures are synthetic
    and no live SEC fetch is made."""

    def test_canonical_and_form_matches(self):
        self.assertEqual(canonical_form_type(" sc  13d/a "),
                         "SCHEDULE 13D/A")
        self.assertEqual(canonical_form_type("8-k"), "8-K")
        # Exact + own amendment pass, for every pinned form.
        for expected, actual in (("8-K", "8-K"), ("8-K", "8-K/A"),
                                 ("4", "4"), ("4", "4/A"),
                                 ("SCHEDULE 13D", "SCHEDULE 13D"),
                                 ("SCHEDULE 13D", "SC 13D/A"),
                                 ("8-K/A", "8-K/A")):
            self.assertTrue(form_matches(expected, actual),
                            (expected, actual))
        # Prefix spill and out-of-scope forms never pass.
        for expected, actual in (("4", "424B2"), ("4", "425"),
                                 ("4", "40-APP"), ("4", "3"),
                                 ("SCHEDULE 13D", "SCHEDULE 13G"),
                                 ("SCHEDULE 13D", "SCHEDULE 13G/A"),
                                 ("8-K", "8-K12B"),
                                 ("SCHEDULE 13D/A", "SCHEDULE 13D"),
                                 # A requested amendment accepts
                                 # only itself, never a double /A.
                                 ("8-K/A", "8-K/A/A"),
                                 ("4/A", "4/A/A"),
                                 ("4", ""), ("", "4")):
            self.assertFalse(form_matches(expected, actual),
                             (expected, actual))

    def test_parse_entry_title_roles_and_multiword_forms(self):
        self.assertEqual(
            parse_entry_title(
                "SCHEDULE 13D/A - ACME CORP (0000000001) (Subject)"),
            {"form_type": "SCHEDULE 13D/A", "name": "ACME CORP",
             "cik": "0000000001", "role": "Subject"})
        self.assertEqual(
            parse_entry_title(
                "4 - DOE JANE (0000000002) (Reporting)")["name"],
            "DOE JANE")
        # A name containing " - " keeps everything up to the CIK.
        self.assertEqual(
            parse_entry_title(
                "8-K - ACME - BETA INC (0000000003) (Filer)")["name"],
            "ACME - BETA INC")
        self.assertIsNone(parse_entry_title("no shape here"))
        self.assertIsNone(parse_entry_title(""))

    def test_prefix_spill_filtered_and_counted(self):
        body = _atom([
            ("4 - DOE JANE (0000000002) (Reporting)", "4",
             "0000000002-26-000010"),
            ("424B2 - ACME CORP (0000000001) (Filer)", "424B2",
             "0000000001-26-000011"),
            ("425 - BETA INC (0000000003) (Filer)", "425",
             "0000000003-26-000012"),
            ("4/A - DOE JANE (0000000002) (Reporting)", "4/A",
             "0000000002-26-000013"),
        ])
        result = parse_atom(body, "edgar", expected_form_type="4")
        self.assertEqual(
            [r.source_native_id for r in result.records],
            ["0000000002-26-000010", "0000000002-26-000013"])
        self.assertEqual(result.filtered_form_mismatch, 2)
        self.assertEqual(result.failures, [])
        # Source name comes from the title whatever the role.
        self.assertEqual(result.records[0].source_name, "DOE JANE")
        # Without an expected form, parsing stays form-agnostic.
        unfiltered = parse_atom(body, "edgar")
        self.assertEqual(len(unfiltered.records), 4)
        self.assertEqual(unfiltered.filtered_form_mismatch, 0)

    def test_13d_scope_13g_filtered_legacy_label_accepted(self):
        body = _atom([
            ("SCHEDULE 13D - ACME CORP (0000000001) (Subject)",
             "SCHEDULE 13D", "0000000001-26-000020"),
            ("SCHEDULE 13G - BETA INC (0000000003) (Subject)",
             "SCHEDULE 13G", "0000000003-26-000021"),
            # No category: title fallback, legacy SC label.
            ("SC 13D/A - GAMMA INC (0000000004) (Subject)", None,
             "0000000004-26-000022"),
            # Neither category nor parseable title: form cannot
            # be proven, so it filters counted, never waved in.
            ("mystery entry", None, "0000000005-26-000023"),
        ])
        result = parse_atom(body, "edgar",
                            expected_form_type="SCHEDULE 13D")
        self.assertEqual(
            [r.source_native_id for r in result.records],
            ["0000000001-26-000020", "0000000004-26-000022"])
        self.assertEqual(result.filtered_form_mismatch, 2)
        self.assertEqual(result.records[0].source_name, "ACME CORP")

    def test_labelled_form_type_category_wins(self):
        # An earlier unlabelled/other-labelled category must not
        # be misread as the form: the category explicitly
        # labelled "form type" decides, wherever it sits.
        def entry(title, accession, categories):
            return (
                "<entry><title>%s</title>"
                '<link rel="alternate" href="https://www.sec.gov/'
                'Archives/edgar/data/1/%s/%s-index.htm"/>'
                "<summary>Filed: 2026-12-29 AccNo: %s</summary>"
                "<updated>2026-12-29T10:00:00-05:00</updated>%s"
                "<id>urn:tag:sec.gov,2008:accession-number=%s</id>"
                "</entry>" % (title, accession.replace("-", ""),
                              accession, accession, categories,
                              accession))

        body = ('<feed xmlns="http://www.w3.org/2005/Atom">'
                # Other-labelled tag first, real form second:
                # passes as the 8-K it is.
                + entry("8-K - ACME CORP (0000000001) (Filer)",
                        "0000000001-26-000040",
                        '<category label="industry" term="BANK"/>'
                        '<category label="form type" term="8-K"/>')
                # Unlabelled term matches, labelled form does
                # not: filtered and counted, never waved in on
                # the unlabelled term.
                + entry("8-K - BETA INC (0000000003) (Filer)",
                        "0000000003-26-000041",
                        '<category term="8-K"/>'
                        '<category label="form type" term="424B2"/>')
                # Blank labelled term proves nothing: falls back
                # to the first category term.
                + entry("8-K/A - GAMMA INC (0000000004) (Filer)",
                        "0000000004-26-000042",
                        '<category label="form type" term=""/>'
                        '<category term="8-K/A"/>')
                + "</feed>").encode()
        result = parse_atom(body, "edgar", expected_form_type="8-K")
        self.assertEqual(
            [r.source_native_id for r in result.records],
            ["0000000001-26-000040", "0000000004-26-000042"])
        self.assertEqual(result.filtered_form_mismatch, 1)
        self.assertEqual(result.failures, [])

    def test_run_footing_counts_filtered_spill(self):
        # End to end through run_ingest on the shipped edgar-8k
        # source: one 8-K, one 8-K/A, one prefix-spill entry.
        # items_seen must foot records + filtered, and the spill
        # must not become a record or a failure.
        body = _atom([
            ("8-K - ACME CORP (0000000001) (Filer)", "8-K",
             "0000000001-26-000030"),
            ("8-K/A - ACME CORP (0000000001) (Filer)", "8-K/A",
             "0000000001-26-000031"),
            ("8-K12B - BETA INC (0000000003) (Filer)", "8-K12B",
             "0000000003-26-000032"),
        ])
        registry = copy.deepcopy(load_registry())
        for source in registry["sources"]:
            source["enabled"] = source["id"] == "edgar-8k"
        validate_registry(registry)
        transport = _FixtureTransport(body)
        report = run_ingest(
            registry=registry, transport=transport,
            sleep=lambda _s: None,
            now=datetime(2026, 12, 29, 15, 0, tzinfo=timezone.utc),
            environ={"USER_AGENT_CONTACT": CONTACT})
        self.assertEqual(report["outcome"], "success")
        source = report["sources"][0]
        self.assertEqual(source["records"], 2)
        self.assertEqual(source["filtered_form_mismatch"], 1)
        self.assertEqual(source["items_seen"], 3)
        self.assertEqual(source["failures"], [])
        self.assertEqual(
            source["pagination"]["filtered_form_mismatch"], 1)


if __name__ == "__main__":
    unittest.main()
