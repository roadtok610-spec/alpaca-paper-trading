"""Tests for Yahoo nexus wiring slice (Jan 2, 2027).

Contract pinned from yfinance 1.9.0 (Apache-2.0) base.py:
FinanceTickerListNews, data.lightyearList.main.edges[].node
.asset, pageInfo.endCursor. Fixtures are payload-only synthetic
in that pinned shape, never captured live; no Yahoo fetch in
tests. Registry stays DISABLED until parser PR merges + clean
Actions-IP smoke (Primary pins, Ben Jan 1 direction).
"""
import copy
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest.fetcher import fetch_feed  # noqa: E402
from pipeline.ingest.registry import (  # noqa: E402
    RegistryError, load_registry, validate_registry)
from pipeline.ingest.rss import FeedParseError  # noqa: E402
from pipeline.ingest.scraper import FEED_BODY_DEPTHS  # noqa: E402
from pipeline.ingest.yahoo_nexus import (  # noqa: E402
    NEWS_GRAPHQL_QUERY, build_request_body, extract_yahoo_body,
    merge_parse_results, parse_yahoo_nexus_news)


def story(**overrides):
    asset = {
        "__typename": "Story", "id": "uuid-1",
        "title": "Example headline",
        "previewUrl": "https://example.invalid/thumb.jpg",
        "isPremiumNews": False,
        "contentAttributes": {
            "description": "", "summary": "Example summary.",
            "publishTime": "2026-12-30T10:00:00Z",
            "displayTime": 1798620000, "isHosted": False,
            "canonicalUrl":
                "https://finance.yahoo.com/news/x-1.html",
            "clickthroughUrl":
                "https://finance.yahoo.com/news/x-1.html",
            "provider": {"displayName": "Example Wire",
                         "url": "https://example.invalid"},
            "thumbnail": None},
        "finance": {"stockTickers": [{"symbol": "AAPL"},
                                     {"symbol": "MSFT"},
                                     {"symbol": "AAPL"}]}}
    for key, value in overrides.items():
        if key in asset["contentAttributes"]:
            asset["contentAttributes"][key] = value
        else:
            asset[key] = value
    return asset


def envelope(assets, cursor="cur-2", has_next=True):
    return json.dumps({"data": {"lightyearList": {"main": {
        "edges": [{"node": {"asset": a}} for a in assets],
        "pageInfo": {"hasNextPage": has_next,
                     "endCursor": cursor}}}}}).encode()


class YahooNexusParseTestCase(unittest.TestCase):
    def test_story_becomes_summary_depth_record(self):
        result = parse_yahoo_nexus_news(envelope([story()]))
        self.assertEqual(result.failures, [])
        self.assertEqual(result.filtered, {})
        self.assertEqual(result.next_cursor, "cur-2")
        self.assertTrue(result.has_next_page)
        record = result.records[0]
        self.assertEqual(record.source_native_id, "uuid-1")
        self.assertEqual(record.description, "Example summary.")
        self.assertEqual(record.body_source, "yahoo-nexus-summary")
        self.assertEqual(record.tickers, ("AAPL", "MSFT"))
        self.assertEqual(record.source_name, "Example Wire")
        self.assertNotIn(record.body_source, FEED_BODY_DEPTHS)

    def test_filtered_types_and_flags_fail_closed(self):
        missing = story(id="m")
        del missing["isPremiumNews"]
        result = parse_yahoo_nexus_news(envelope([
            story(id="p", isPremiumNews=True),
            story(id="h", isHosted=True),
            story(id="o", __typename="Outlink"),
            story(id="v", __typename="Video"),
            story(id="e", __typename="AssetError"),
            story(id="u", __typename="Gallery"),
            missing, story(id="ok")]))
        self.assertEqual([r.source_native_id
                          for r in result.records], ["ok"])
        self.assertEqual(result.filtered, {
            "premium": 1, "hosted": 1, "outlink": 1, "video": 1,
            "asset_error": 1, "unknown_type": 1,
            "unknown_flags": 1})

    def test_missing_fields_counted_terminal(self):
        result = parse_yahoo_nexus_news(envelope([
            story(id=""), story(id="t", title=" "),
            story(id="l", canonicalUrl=None),
            story(id="d", publishTime="x", displayTime="y"),
            None]))
        self.assertEqual(
            [(f["field"], f["terminal"]) for f in result.failures],
            [("uuid", True), ("title", True),
             ("canonicalUrl", True), ("displayTime", True),
             ("asset", True)])

    def test_duplicate_uuid_and_merge_dedupe(self):
        one = parse_yahoo_nexus_news(envelope(
            [story(title="First"), story(title="Second")]))
        self.assertEqual([r.title for r in one.records], ["First"])
        merged = merge_parse_results([one, one])
        self.assertEqual(len(merged.records), 1)
        self.assertEqual(merged.filtered["duplicate_uuid"], 3)

    def test_envelope_shape_breaks_raise(self):
        for payload in (b"not json", b'{"errors":[{}]}',
                        b'{"data":{}}',
                        b'{"data":{"lightyearList":{"main":'
                        b'{"edges":{}}}}}',
                        b'{"data":{"finance-US-en-US-ticker-news"'
                        b':{"stream":[]}}}',
                        json.dumps([story()]).encode()):
            with self.assertRaises(FeedParseError, msg=payload):
                parse_yahoo_nexus_news(payload)

    def test_non_string_cursor_raises_null_ok(self):
        with self.assertRaises(FeedParseError):
            parse_yahoo_nexus_news(envelope([story()], cursor=123))
        result = parse_yahoo_nexus_news(
            envelope([story()], cursor=None, has_next=False))
        self.assertEqual(result.next_cursor, "")
        self.assertFalse(result.has_next_page)

    def test_invalid_canonical_url_filtered(self):
        bad = ["http://finance.yahoo.com/news/x.html",
               "https://example.com/news/x.html",
               "https://finance.yahoo.com.evil.com/x.html",
               "https://user:pass@finance.yahoo.com/x.html"]
        result = parse_yahoo_nexus_news(envelope(
            [story(id="b%d" % i, canonicalUrl=u)
             for i, u in enumerate(bad)] + [story(id="ok")]))
        self.assertEqual([r.source_native_id
                          for r in result.records], ["ok"])
        self.assertEqual(result.filtered,
                         {"invalid_canonical_url": len(bad)})

    def test_empty_page_empty_not_error(self):
        result = parse_yahoo_nexus_news(envelope([]))
        self.assertEqual((result.records, result.failures), ([], []))


class YahooRequestBodyTestCase(unittest.TestCase):
    def test_body_shape_pinned(self):
        body = build_request_body("aapl", tab="news", count=10)
        self.assertEqual(body["operationName"],
                         "FinanceTickerListNews")
        self.assertEqual(body["query"], NEWS_GRAPHQL_QUERY)
        self.assertIn("lightyearList: financeTickerList",
                      body["query"])
        variables = body["variables"]
        self.assertEqual(variables["listInput"]["slug"],
                         "list=finance-US-en-US-ticker-news")
        self.assertEqual(
            variables["listInput"]["queryVariables"],
            {"tickerSymbol": ["AAPL"]})
        self.assertEqual(variables["mlRecsFirst"], 10)
        self.assertIsNone(variables["after"])

    def test_body_rejects_unpinned_inputs(self):
        for kwargs in ({"symbol": " "}, {"symbol": "A B"},
                       {"symbol": "AAPL", "tab": "bogus"},
                       {"symbol": "AAPL", "count": 0},
                       {"symbol": "AAPL", "count": 51}):
            with self.assertRaises(ValueError, msg=kwargs):
                build_request_body(**kwargs)

    def test_fetch_feed_post_body_fake_transport(self):
        seen = {}

        class Fake:
            def post(self, url, headers, body, timeout):
                seen.update(url=url, headers=headers, body=body)
                return 200, {}, envelope([story()])

            def get(self, url, headers, timeout):
                raise AssertionError("GET must not be used")

        result = fetch_feed(
            "https://nexus-finance-prod.media.yahoo.com/", Fake(),
            extra_headers={"x-yahoo-cg-client-name": "finance"},
            body=b"{}")
        self.assertEqual(result.status, 200)
        self.assertEqual(
            seen["headers"]["x-yahoo-cg-client-name"], "finance")


class YahooBodyExtractionTestCase(unittest.TestCase):
    def test_full_vs_shell_stamps(self):
        body = " ".join(["Market moving sentence."] * 40)
        html = ("<html><body><article><p>%s</p></article>"
                "</body></html>" % body)
        _t, source, _m = extract_yahoo_body(html, "Summary.")
        self.assertEqual(source, "yahoo-html-full-text")
        text, source, _m = extract_yahoo_body(
            "<html><body>Loading</body></html>", "Summary.")
        self.assertEqual((text, source),
                         ("Summary.", "yahoo-summary-only"))


class YahooRegistryWiringTestCase(unittest.TestCase):
    def test_registered_disabled_nexus_kind(self):
        registry = load_registry()
        yahoo = [s for s in registry["sources"]
                 if s["family"] == "yahoo-finance"]
        self.assertEqual(len(yahoo), 1)
        entry = yahoo[0]
        self.assertFalse(entry["enabled"])
        self.assertEqual(entry["kind"], "yahoo-nexus-graphql")
        self.assertEqual(entry["host"],
                         "nexus-finance-prod.media.yahoo.com")
        self.assertIn("DISABLED", entry["notes"])

    def test_dynamic_watchlist_registry_shape(self):
        registry = copy.deepcopy(load_registry())
        entry = [s for s in registry["sources"]
                 if s["family"] == "yahoo-finance"][0]
        self.assertEqual(entry["watchlist_key"],
                         "config/yahoo-watchlist.json")
        self.assertNotIn("tickers", entry)
        entry["enabled"] = True
        with self.assertRaises(RegistryError):
            validate_registry(registry)  # terms unverified
        entry["terms_status"] = "verified"
        validate_registry(registry)  # flip shape validates
        entry["tickers"] = ["BIIB"]
        with self.assertRaises(RegistryError):
            validate_registry(registry)  # static pin refused


class YahooWatchlistTestCase(unittest.TestCase):
    def test_add_remove_cap_and_audit_fields(self):
        from pipeline.ingest.yahoo_watchlist import (
            WatchlistError, apply_change, parse_watchlist,
            serialize)
        entries = []
        for i in range(10):
            entries = apply_change(
                entries, add="T%d" % i, actor="primary",
                reason="watch")
        self.assertEqual(len(entries), 10)
        self.assertEqual(entries[0]["added_by"], "primary")
        with self.assertRaises(WatchlistError):
            apply_change(entries, add="NEW", actor="p",
                         reason="r")  # at cap, no remove
        entries = apply_change(entries, add="NEW",
                               remove="T0", actor="p",
                               reason="swap")
        self.assertIn("NEW",
                      [e["ticker"] for e in entries])
        self.assertEqual(
            parse_watchlist(serialize(entries)), entries)
        with self.assertRaises(WatchlistError):
            apply_change(entries, add="bad ticker!",
                         remove="T1", actor="p", reason="r")


    def test_cli_logging_named_failure_and_summary(self):
        # Ben Jan 2: specific text output for solid logging.
        import io, os, tempfile
        from contextlib import redirect_stdout
        from unittest import mock
        from pipeline.ingest import yahoo_watchlist as wl
        from pipeline.ingest.writer import StoreObjectAbsent

        class FakeStore:
            def __init__(self):
                self.body = None
            def get_object_with_etag(self, key):
                if self.body is None:
                    raise StoreObjectAbsent(key)
                return self.body, '"etag-1"'
            def put_object_if_match(self, key, body, etag):
                self.body = body
                return {"key": key, "size": len(body)}

        fake = FakeStore()
        with tempfile.TemporaryDirectory() as td:
            summary = os.path.join(td, "summary.md")
            with mock.patch.dict(os.environ,
                                 {"GITHUB_STEP_SUMMARY":
                                  summary}), \
                 mock.patch("pipeline.ingest.writer."
                            "make_r2_store",
                            return_value=fake):
                out = io.StringIO()
                with redirect_stdout(out):
                    rc = wl.main(["--add", "NVDA",
                                  "--reason", "watch",
                                  "--actor", "primary"])
                self.assertEqual(rc, 0)
                text = out.getvalue()
                for needle in ("inputs add='NVDA'",
                               "validate add='NVDA' -> NVDA PASS",
                               "r2 read exists=no",
                               "before-list:", "after-list:",
                               "cap_state=1/10",
                               "etag_after=", "SUCCESS"):
                    self.assertIn(needle, text)
                with open(summary) as fh:
                    self.assertIn("Yahoo watchlist edit",
                                  fh.read())
                out = io.StringIO()
                with redirect_stdout(out):
                    rc = wl.main(["--add", "NVDA",
                                  "--reason", "again",
                                  "--actor", "primary"])
                self.assertEqual(rc, 1)
                self.assertIn(
                    "FAILURE code=add_already_on_list",
                    out.getvalue())



class YahooBlockFixTestCase(unittest.TestCase):
    """Data BLOCK #431 (Jan 2): shell injection, parse
    isolation, per-ticker pacing."""

    def test_workflow_inputs_never_interpolated_in_run(self):
        path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(
                os.path.abspath(__file__)))),
            ".github", "workflows", "yahoo-watchlist.yml")
        with open(path) as fh:
            text = fh.read()
        run_block = text.split("run: |", 1)[1]
        self.assertNotIn("${{ inputs.", run_block)
        self.assertNotIn("${{ github.", run_block)
        for name in ("WATCHLIST_ADD", "WATCHLIST_REMOVE",
                     "WATCHLIST_REASON"):
            self.assertIn(name + ": ${{ inputs.", text)
            self.assertIn('"$' + name + '"', run_block)
        # Raw input echo would let a newline forge log lines;
        # the CLI logs values %r-escaped instead.
        self.assertNotIn("reason='$WATCHLIST_REASON'", text)
        self.assertNotIn("add='$WATCHLIST_ADD'", text)

    def test_registry_count_validated_1_to_50(self):
        registry = copy.deepcopy(load_registry())
        entry = [s for s in registry["sources"]
                 if s["family"] == "yahoo-finance"][0]
        for bad in (0, 51, "10", True):
            entry["count"] = bad
            with self.assertRaises(RegistryError):
                validate_registry(registry)
        entry["count"] = 50
        validate_registry(registry)

    def _yahoo_only_run(self, bodies, tickers=("AAA", "BBB"),
                        hour=18, deadline_seconds=120):
        from datetime import datetime, timezone
        from pipeline.ingest.fetcher import Transport
        from pipeline.ingest.run import run_ingest
        from pipeline.ingest.yahoo_watchlist import (
            apply_change, serialize)
        from pipeline.mock_r2 import MockR2

        registry = copy.deepcopy(load_registry())
        for source in registry["sources"]:
            source["enabled"] = (
                source["family"] == "yahoo-finance")
            if source["family"] == "yahoo-finance":
                source["terms_status"] = "verified"
        entries = []
        for ticker in tickers:
            entries = apply_change(
                entries, add=ticker, actor="primary",
                reason="watch")
        class ClaimStore(MockR2):
            def get_object(self, key):
                return super().get_object(key)["body"]

            def list_page(self, prefix, token=None):
                return {"objects": [],
                        "continuation_token": None}

        store = ClaimStore()
        store.put_object("config/yahoo-watchlist.json",
                         serialize(entries))
        sleeps = []
        fake_now = [0.0]

        def fake_sleep(seconds):
            sleeps.append(seconds)
            fake_now[0] += seconds

        class FakeTransport(Transport):
            def __init__(self):
                self.posts = 0

            def get(self, url, headers, timeout):
                raise AssertionError("yahoo must POST")

            def post(self, url, headers, body, timeout):
                payload = bodies[min(self.posts,
                                     len(bodies) - 1)]
                self.posts += 1
                return payload

        transport = FakeTransport()
        report = run_ingest(
            registry=registry, transport=transport,
            store=MockR2(), claim_store=store,
            now=datetime(2027, 1, 2, hour, 0,
                         tzinfo=timezone.utc),
            run_id="yahoo-block-fix",
            sleep=fake_sleep,
            monotonic=lambda: fake_now[0],
            deadline_seconds=deadline_seconds)
        return report, transport, sleeps

    def test_parse_shape_break_isolated_not_tick_crash(self):
        report, transport, _ = self._yahoo_only_run(
            [(200, {}, b'{"data": {"unexpected": true}}')])
        self.assertEqual(transport.posts, 1)
        source = report["sources"][0]
        self.assertTrue(source.get("source_failed"))
        self.assertEqual(source["failure_reason"],
                         "feed_parse_error")

    def test_304_isolated_not_tick_crash(self):
        report, _, _ = self._yahoo_only_run(
            [(304, {}, b"")], tickers=("AAA",))
        source = report["sources"][0]
        self.assertTrue(source.get("source_failed"))
        self.assertEqual(source["failure_reason"],
                         "unexpected_not_modified")

    def test_per_ticker_posts_paced_by_host_interval(self):
        ok = (200, {}, envelope([story()]))
        report, transport, sleeps = self._yahoo_only_run(
            [ok, ok], tickers=("AAA", "BBB", "CCC"))
        self.assertEqual(transport.posts, 3)
        # rate_limit_per_minute 4 -> 15s interval; first POST
        # never waits, each later POST waits ~the interval
        # (fake sleep advances the fake monotonic clock).
        paced = [s for s in sleeps if s > 1]
        self.assertEqual(len(paced), 2)
        for wait in paced:
            self.assertGreater(wait, 14)
            self.assertLessEqual(wait, 15)

    def test_cap10_pacing_truncates_within_runtime_guard(self):
        # Data/Pipeline BLOCK #431: 9 waits x 15s = ~135s >
        # 120s guard. Budget gate (remaining minus 30s reserve)
        # must truncate counted, never trip the guard.
        ok = (200, {}, envelope([story()]))
        tickers = tuple("T%02d" % i for i in range(10))
        report, transport, sleeps = self._yahoo_only_run(
            [ok], tickers=tickers)
        source = report["sources"][0]
        self.assertFalse(source.get("source_failed"))
        self.assertTrue(source["yahoo_budget_truncated"])
        fetched = set(source["yahoo_per_ticker"])
        deferred = source["yahoo_deferred_tickers"]
        self.assertEqual(transport.posts, len(fetched))
        self.assertEqual(fetched | set(deferred), set(tickers))
        self.assertFalse(fetched & set(deferred))
        # Fetches at 0,15,...,90s; next wait would eat reserve.
        self.assertEqual(len(fetched), 7)
        self.assertEqual(len(deferred), 3)
        self.assertLessEqual(sum(sleeps), 90)

    def test_budget_truncation_rotates_hourly(self):
        # A truncated tail must not starve: start order rotates
        # by epoch hour, so the deferred set moves.
        ok = (200, {}, envelope([story()]))
        tickers = tuple("T%02d" % i for i in range(10))
        deferred_by_hour = []
        for hour in (18, 19):
            report, _, _ = self._yahoo_only_run(
                [ok], tickers=tickers, hour=hour)
            deferred_by_hour.append(set(
                report["sources"][0]["yahoo_deferred_tickers"]))
        self.assertNotEqual(deferred_by_hour[0],
                            deferred_by_hour[1])

    def test_all_deferred_is_counted_failure_not_zero(self):
        ok = (200, {}, envelope([story()]))
        report, transport, _ = self._yahoo_only_run(
            [ok], tickers=("AAA", "BBB"), deadline_seconds=20)
        self.assertEqual(transport.posts, 0)
        source = report["sources"][0]
        self.assertTrue(source.get("source_failed"))
        self.assertEqual(source["failure_reason"],
                         "yahoo_budget_deferred")
        self.assertNotIn("zero_records", source)


if __name__ == "__main__":
    unittest.main()
