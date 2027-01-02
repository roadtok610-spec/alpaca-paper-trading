"""Tests for Alpaca News wiring + enablement (source expansion, Dec 26).

Ben ruled Dec 26, 2026 (via Primary #pipeline ts 1798299938.826369)
to add ingest sources, Alpaca News q15 first, shadow/dry-run first.
#320 wired the two repo-secret names with the source DISABLED
(flipping before the secrets existed would fail every q15 tick
closed, missing_credentials). The flip PR enables it
(enabled + terms_status verified together) after Ben confirmed
the secrets are set (Primary #pipeline ts 1798349011.057719;
names/dates verified via API, values never in code/registry).
Scheduled ticks stay dry-run; no write dispatch includes Alpaca
News records until storing them is explicitly accepted, and
Phase 4/recurring writes stay Ben-gated. The run still fails
closed before any fetch if the named environment variables are
absent. Fixture is synthetic, never captured live.
"""
import copy
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest.alpaca_news import parse_alpaca_news  # noqa: E402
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


class AlpacaNewsRegistryTestCase(unittest.TestCase):
    def setUp(self):
        self.registry = load_registry()
        self.alpaca = [s for s in self.registry["sources"]
                       if s["family"] == "alpaca-news"]

    def test_registered_enabled_shadow(self):
        self.assertEqual([s["id"] for s in self.alpaca], ["alpaca-news"])
        source = self.alpaca[0]
        self.assertTrue(source["enabled"])
        self.assertEqual(source["kind"], "alpaca-json")
        self.assertEqual(source["host"], "data.alpaca.markets")
        self.assertEqual(source["terms_status"], "verified")
        # Secret NAMES pinned (Dec 26 wiring #320, flip after Ben
        # set the secrets); values are Ben's Actions secrets,
        # never in the registry.
        self.assertEqual(source["api_key_secret_name"],
                         "ALPACA_NEWS_API_KEY_ID")
        self.assertEqual(source["api_secret_secret_name"],
                         "ALPACA_NEWS_API_SECRET_KEY")
        self.assertNotIn("api_key", source)
        self.assertNotIn("api_secret", source)
        self.assertEqual(source["poll_interval_minutes"], 15)
        self.assertEqual(source["limit"], 50)
        enabled = enabled_sources(self.registry)
        # EDGAR enabled Dec 25, 2026 shadow-first; Alpaca News
        # enabled Dec 26, 2026 shadow-first q15 (flip PR).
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

    def test_feed_url(self):
        self.assertEqual(
            feed_url(self.alpaca[0]),
            "https://data.alpaca.markets/v1beta1/news"
            "?limit=50&sort=desc&include_content=true")

    def test_enabling_without_secret_names_rejected(self):
        bad = copy.deepcopy(self.registry)
        for source in bad["sources"]:
            if source["id"] == "alpaca-news":
                source["enabled"] = True
                source["terms_status"] = "verified"
                del source["api_key_secret_name"]
                del source["api_secret_secret_name"]
        with self.assertRaises(RegistryError):
            validate_registry(bad)

    def test_enabling_before_terms_verified_rejected(self):
        # Names alone do not enable: terms must be recorded
        # verified, mirroring EDGAR/outlet RSS (the flip set both
        # together; either alone still rejects).
        bad = copy.deepcopy(self.registry)
        for source in bad["sources"]:
            if source["id"] == "alpaca-news":
                source["enabled"] = True
                source["terms_status"] = "pending-credential-wiring"
        with self.assertRaises(RegistryError):
            validate_registry(bad)

    def test_secret_name_trailing_junk_rejected(self):
        # Fullmatch, not prefix match (#279 carried nit): a name
        # with trailing lowercase/punctuation is a pasted value
        # shape and must not validate, enabled or not.
        for field, value in (
                ("api_key_secret_name", "ALPACA_NEWS_API_KEY_IDx"),
                ("api_secret_secret_name", "ALPACA_NEWS_API_SECRET_KEY-1")):
            bad = copy.deepcopy(self.registry)
            for source in bad["sources"]:
                if source["id"] == "alpaca-news":
                    source[field] = value
            with self.assertRaises(RegistryError, msg=value):
                validate_registry(bad)

    def test_non_string_secret_name_rejected(self):
        # Data noted-only nit on #320 (rides the flip): a
        # non-string secret name must raise RegistryError, not
        # TypeError from the fullmatch. Same guard on the EDGAR
        # contact name (same pattern).
        for field in ("api_key_secret_name",
                      "api_secret_secret_name"):
            bad = copy.deepcopy(self.registry)
            for source in bad["sources"]:
                if source["id"] == "alpaca-news":
                    source[field] = 12345
            with self.assertRaises(RegistryError, msg=field):
                validate_registry(bad)
        bad = copy.deepcopy(self.registry)
        for source in bad["sources"]:
            if source["family"] == "edgar":
                source["user_agent_contact_secret_name"] = 12345
        with self.assertRaises(RegistryError):
            validate_registry(bad)

    def test_literal_credential_fields_rejected(self):
        for field in ("api_key", "api_secret"):
            bad = copy.deepcopy(self.registry)
            for source in bad["sources"]:
                if source["id"] == "alpaca-news":
                    source[field] = "pasted-value"
            with self.assertRaises(RegistryError, msg=field):
                validate_registry(bad)

    def test_host_kind_cadence_pinned(self):
        for field, value in (("host", "example.invalid"),
                             ("kind", "rss"),
                             ("poll_interval_minutes", 5)):
            bad = copy.deepcopy(self.registry)
            for source in bad["sources"]:
                if source["id"] == "alpaca-news":
                    source[field] = value
            with self.assertRaises(RegistryError, msg=field):
                validate_registry(bad)

    def test_workflow_maps_named_secrets(self):
        # The workflow env names must match the registry names
        # exactly, or Ben sets secrets nothing reads. Mapped in
        # every mode (shadow dry-run ticks fetch once enabled);
        # unset secrets map empty and the disabled source never
        # reads them.
        path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(
                os.path.abspath(__file__)))),
            ".github", "workflows", "pipeline-ingest.yml")
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn(
            "ALPACA_NEWS_API_KEY_ID: "
            "${{ secrets.ALPACA_NEWS_API_KEY_ID }}", text)
        self.assertIn(
            "ALPACA_NEWS_API_SECRET_KEY: "
            "${{ secrets.ALPACA_NEWS_API_SECRET_KEY }}", text)

    def test_secret_value_instead_of_name_rejected(self):
        # A pasted credential value must not validate as a "name":
        # names are env-var shaped (upper snake case) only.
        bad = copy.deepcopy(self.registry)
        for source in bad["sources"]:
            if source["id"] == "alpaca-news":
                source["enabled"] = True
                source["terms_status"] = "verified"
                source["api_key_secret_name"] = "PKnot-a-name"
                source["api_secret_secret_name"] = "ALPACA_SECRET"
        with self.assertRaises(RegistryError):
            validate_registry(bad)

    def test_limit_above_api_page_size_rejected(self):
        bad = copy.deepcopy(self.registry)
        for source in bad["sources"]:
            if source["id"] == "alpaca-news":
                source["limit"] = 500
        with self.assertRaises(RegistryError):
            validate_registry(bad)


class ParseAlpacaNewsTestCase(unittest.TestCase):
    def test_fixture_golden(self):
        result = parse_alpaca_news(fixture_bytes("alpaca-news.json"))
        self.assertEqual(len(result.records), 2)
        first = result.records[0]
        # Alpaca article id is the source-native identity.
        self.assertEqual(first.source_native_id, "900000001")
        self.assertEqual(first.guid, "900000001")
        self.assertEqual(first.title,
                         "Acme Corp raises full-year guidance")
        self.assertEqual(first.source_name, "example-wire")
        self.assertEqual(first.pub_date_raw, "2026-12-22T06:15:00Z")
        self.assertEqual(first.tickers, ("ACME", "BETA"))
        # Non-string / blank symbols are filtered, order preserved.
        self.assertEqual(result.records[1].tickers, ("BETA",))
        # Pagination truncation is surfaced, never silent (#252 lesson
        # from the old pipeline): presence only, token not retained.
        self.assertTrue(result.next_page_token_present)
        # include_content body wins over summary (Dec 27, 2026
        # Ben ruling); summary-only record falls back, named.
        self.assertEqual(first.body_source,
                         "alpaca-include-content")
        self.assertIn("guiding revenue", first.description)
        self.assertEqual(result.records[1].body_source,
                         "alpaca-summary")

    def test_content_html_stripped_and_blank_falls_back(self):
        body = json.dumps({"news": [
            {"id": 1, "headline": "H1",
             "url": "https://example.invalid/1",
             "created_at": "2026-12-27T00:00:00Z",
             "summary": "short",
             "content": "<p>Body &amp; numbers</p><p>second</p>"},
            {"id": 2, "headline": "H2",
             "url": "https://example.invalid/2",
             "created_at": "2026-12-27T00:00:00Z",
             "summary": "fallback summary", "content": "  "},
            {"id": 3, "headline": "H3",
             "url": "https://example.invalid/3",
             "created_at": "2026-12-27T00:00:00Z",
             "summary": "s3", "content": 42},
        ]}).encode()
        records = parse_alpaca_news(body).records
        self.assertEqual(records[0].description,
                         "Body & numbers second")
        self.assertEqual(records[0].body_source,
                         "alpaca-include-content")
        self.assertEqual(
            [(r.description, r.body_source) for r in records[1:]],
            [("fallback summary", "alpaca-summary"),
             ("s3", "alpaca-summary")])

    def test_content_plain_text_angle_brackets_not_markup(self):
        # Data nit 3 on #331: "guidance <$5B, >$4B" is plain
        # text, not tags; entities still unescape.
        body = json.dumps({"news": [{
            "id": 1, "headline": "H",
            "url": "https://example.invalid/1",
            "created_at": "2026-12-27T00:00:00Z",
            "summary": "short",
            "content": "guidance <$5B, >$4B &amp; rising",
        }]}).encode()
        record = parse_alpaca_news(body).records[0]
        self.assertEqual(record.description,
                         "guidance <$5B, >$4B & rising")

    def test_missing_url_is_terminal_failure_not_dropped(self):
        result = parse_alpaca_news(fixture_bytes("alpaca-news.json"))
        self.assertEqual(len(result.failures), 1)
        failure = result.failures[0]
        self.assertEqual(failure["item_index"], 2)
        self.assertEqual(failure["field"], "url")
        self.assertTrue(failure["terminal"])

    def test_broken_json_raises(self):
        with self.assertRaises(FeedParseError):
            parse_alpaca_news(b"{not json")

    def test_news_not_a_list_raises(self):
        with self.assertRaises(FeedParseError):
            parse_alpaca_news(b'{"news": {"id": 1}}')

    def test_missing_id_is_terminal_failure(self):
        body = json.dumps({"news": [{
            "headline": "No id", "url": "https://example.invalid/x",
        }]}).encode()
        result = parse_alpaca_news(body)
        self.assertEqual(result.records, [])
        self.assertEqual(result.failures[0]["field"], "id")

    def test_nonpositive_id_is_terminal_failure(self):
        # #279 carried nit: negative/zero ids are not identities.
        for bad_id in (-5, 0, "0"):
            body = json.dumps({"news": [{
                "id": bad_id, "headline": "Bad id",
                "url": "https://example.invalid/x",
                "created_at": "2026-12-22T06:15:00Z",
            }]}).encode()
            result = parse_alpaca_news(body)
            self.assertEqual(result.records, [], msg=repr(bad_id))
            self.assertEqual(result.failures[0]["field"], "id")

    def test_missing_created_at_is_terminal_failure(self):
        # #279 carried nit: no timestamp, no record -- a dateless
        # article cannot be freshness-ranked or deduped by window.
        body = json.dumps({"news": [{
            "id": 123, "headline": "No date",
            "url": "https://example.invalid/x",
        }]}).encode()
        result = parse_alpaca_news(body)
        self.assertEqual(result.records, [])
        self.assertEqual(result.failures[0]["field"], "created_at")
        self.assertTrue(result.failures[0]["terminal"])

    def test_tickers_reach_normalized_record(self):
        parsed = parse_alpaca_news(fixture_bytes("alpaca-news.json"))
        records, dupes, _h, _f = apply_observations(
            {}, parsed.records, source="alpaca-news",
            feed_url="https://data.alpaca.markets/v1beta1/news",
            fetched_at="2026-12-22T07:04:33Z",
            registry_version="registry/v1", source_id="alpaca-news")
        self.assertEqual((len(records), dupes), (2, 0))
        self.assertEqual(records[0]["tickers"], ["ACME", "BETA"])
        self.assertEqual(records[0]["source_native_id"], "900000001")
        # Snippet is the include_content body, depth named in
        # provenance for brief source quality.
        self.assertIn("guiding revenue", records[0]["snippet"])
        self.assertEqual(
            records[0]["provenance"]["body_source"],
            "alpaca-include-content")


class _FixtureTransport:
    def __init__(self, body):
        self.body = body
        self.calls = []

    def get(self, url, headers, timeout):
        self.calls.append((url, dict(headers)))
        return 200, {}, self.body


def _enabled_registry():
    registry = copy.deepcopy(load_registry())
    for source in registry["sources"]:
        source["enabled"] = source["id"] == "alpaca-news"
        if source["id"] == "alpaca-news":
            source["terms_status"] = "verified"
            source["api_key_secret_name"] = "TEST_ALPACA_KEY_ID"
            source["api_secret_secret_name"] = "TEST_ALPACA_SECRET"
    validate_registry(registry)
    return registry


class AlpacaNewsRunDispatchTestCase(unittest.TestCase):
    def test_run_dispatches_json_and_threads_auth_headers(self):
        transport = _FixtureTransport(fixture_bytes("alpaca-news.json"))
        report = run_ingest(
            registry=_enabled_registry(), transport=transport,
            sleep=lambda _s: None,
            environ={"TEST_ALPACA_KEY_ID": "fake-key-id",
                     "TEST_ALPACA_SECRET": "fake-secret-value"})
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(report["writes_attempted"], 0)
        self.assertEqual(report["sources"][0]["records"], 2)
        self.assertTrue(
            report["sources"][0]["next_page_token_present"])
        self.assertEqual(len(transport.calls), 1)
        _url, headers = transport.calls[0]
        self.assertEqual(headers["APCA-API-KEY-ID"], "fake-key-id")
        self.assertEqual(headers["APCA-API-SECRET-KEY"],
                         "fake-secret-value")
        # Credential values never reach the report/manifest.
        self.assertNotIn("fake-secret-value", json.dumps(report))
        self.assertNotIn("fake-key-id", json.dumps(report))

    def test_missing_env_fails_closed_before_fetch(self):
        transport = _FixtureTransport(fixture_bytes("alpaca-news.json"))
        report = run_ingest(
            registry=_enabled_registry(), transport=transport,
            sleep=lambda _s: None, environ={})
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"], "missing_credentials")
        self.assertEqual(transport.calls, [])


class _StatusTransport:
    """Per-host status; 200 serves the Google fixture."""

    def __init__(self, alpaca_status=200, google_status=200):
        self.alpaca_status = alpaca_status
        self.google_status = google_status
        self.calls = []

    def get(self, url, headers, timeout):
        self.calls.append((url, dict(headers)))
        if "data.alpaca.markets" in url:
            if self.alpaca_status != 200:
                return self.alpaca_status, {}, b""
            return 200, {}, fixture_bytes("alpaca-news.json")
        if self.google_status != 200:
            return self.google_status, {}, b""
        return 200, {}, fixture_bytes("google-news-basic.xml")


def _alpaca_plus_google_registry():
    registry = _enabled_registry()
    for source in registry["sources"]:
        if source["id"] == "google-news-earnings-guidance":
            source["enabled"] = True
    validate_registry(registry)
    return registry


_CREDS = {"TEST_ALPACA_KEY_ID": "fake-key-id",
          "TEST_ALPACA_SECRET": "fake-secret-value"}


class AlpacaNewsAuthFailureTestCase(unittest.TestCase):
    """Dec 27, 2026: first shadow ticks after the #325 flip all
    failed http_401 from data.alpaca.markets (runs 52067633234,
    52069192668, 52070756848), aborting the tick before CNBC/
    Benzinga and losing the report artifact. Credential values
    are Ben's secrets and unreadable here; the code-side fixes
    are stripping pasted whitespace and containing an auth
    rejection to this source in dry-run/shadow while the run
    still fails loud."""

    def test_credential_whitespace_stripped_before_header(self):
        transport = _FixtureTransport(fixture_bytes("alpaca-news.json"))
        report = run_ingest(
            registry=_enabled_registry(), transport=transport,
            sleep=lambda _s: None,
            environ={"TEST_ALPACA_KEY_ID": "  fake-key-id\n",
                     "TEST_ALPACA_SECRET": "\tfake-secret-value "})
        self.assertEqual(report["outcome"], "success")
        _url, headers = transport.calls[0]
        self.assertEqual(headers["APCA-API-KEY-ID"], "fake-key-id")
        self.assertEqual(headers["APCA-API-SECRET-KEY"],
                         "fake-secret-value")

    def test_internal_whitespace_credential_fails_closed(self):
        transport = _FixtureTransport(fixture_bytes("alpaca-news.json"))
        report = run_ingest(
            registry=_enabled_registry(), transport=transport,
            sleep=lambda _s: None,
            environ={"TEST_ALPACA_KEY_ID": "fake key id",
                     "TEST_ALPACA_SECRET": "fake-secret-value"})
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"], "missing_credentials")
        self.assertEqual(transport.calls, [])
        self.assertNotIn("fake key id", json.dumps(report))

    def test_401_contained_other_sources_complete_run_fails(self):
        transport = _StatusTransport(alpaca_status=401)
        report = run_ingest(
            registry=_alpaca_plus_google_registry(),
            transport=transport, sleep=lambda _s: None,
            environ=dict(_CREDS))
        # Still loud: auth rejection is a config failure, not a
        # throttled_skip-style non-failure.
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"], "http_401")
        self.assertEqual(report["auth_failed_sources"],
                         ["alpaca-news"])
        self.assertEqual(report["writes_attempted"], 0)
        by_id = {s["source"]: s for s in report["sources"]}
        self.assertTrue(by_id["alpaca-news"]["auth_failed"])
        self.assertEqual(by_id["alpaca-news"]["auth_reason"],
                         "http_401")
        self.assertEqual(by_id["alpaca-news"]["records"], 0)
        self.assertEqual(
            by_id["alpaca-news"]["failures"][0]["reason"],
            "http_401")
        # Google still fetched and counted.
        self.assertGreater(
            by_id["google-news-earnings-guidance"]["records"], 0)
        self.assertIn("http_401",
                      [f["reason"] for f in report["failures"]])
        manifest = report["manifest"]
        self.assertEqual(manifest["outcome"], "failed")
        self.assertEqual(manifest["reason"], "http_401")
        self.assertEqual(manifest["auth_failed_sources"],
                         ["alpaca-news"])
        self.assertNotIn("fake-secret-value", json.dumps(report))

    def test_403_contained_same_shape(self):
        transport = _StatusTransport(alpaca_status=403)
        report = run_ingest(
            registry=_alpaca_plus_google_registry(),
            transport=transport, sleep=lambda _s: None,
            environ=dict(_CREDS))
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"], "http_403")
        self.assertEqual(report["auth_failed_sources"],
                         ["alpaca-news"])

    def test_non_auth_http_error_isolated_not_auth_contained(self):
        # Superseded Dec 30, 2026 (Ben via Data #pipeline ts
        # 1798697041.816579): a non-auth fetch failure is now the
        # general per-source isolation outcome -- counted, named
        # in failed_sources, healthy sources proceed -- not a
        # whole-tick abort. It is still not auth containment:
        # auth_failed_sources stays empty and the entry is
        # source_failed, never auth_failed.
        transport = _StatusTransport(alpaca_status=404)
        report = run_ingest(
            registry=_alpaca_plus_google_registry(),
            transport=transport, sleep=lambda _s: None,
            environ=dict(_CREDS))
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(report["failed_sources"], ["alpaca-news"])
        self.assertEqual(report["auth_failed_sources"], [])
        by_id = {s["source"]: s for s in report["sources"]}
        self.assertTrue(by_id["alpaca-news"]["source_failed"])
        self.assertEqual(by_id["alpaca-news"]["failure_reason"],
                         "http_404")
        self.assertGreater(
            by_id["google-news-earnings-guidance"]["records"], 0)

    def test_google_401_isolated_not_auth_contained(self):
        # Same Dec 30 ruling: a non-Alpaca 401 is isolated as
        # source_failed (named, tick continues), never the
        # Alpaca/Finnhub auth containment, which stays specific
        # to credentialed families and still fails the run.
        transport = _StatusTransport(google_status=401)
        report = run_ingest(
            registry=_alpaca_plus_google_registry(),
            transport=transport, sleep=lambda _s: None,
            environ=dict(_CREDS))
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(report["failed_sources"],
                         ["google-news-earnings-guidance"])
        self.assertEqual(report["auth_failed_sources"], [])
        by_id = {s["source"]: s for s in report["sources"]}
        self.assertTrue(
            by_id["google-news-earnings-guidance"]["source_failed"])
        self.assertGreater(by_id["alpaca-news"]["records"], 0)


if __name__ == "__main__":
    unittest.main()
