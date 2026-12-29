"""Bounded pagination tests (EDGAR + Alpaca News).

Spec: Ben directive relayed by Data #pipeline
ts 1798512798.342199 / 1798512806.650809, Primary sequencing
ruling ts 1798513727.664059 (max_pages=4, boundary =
last_successful_fetch_ts tick time, host budget/deadline
truncates counted, truncated=true never an invented count, auth
any page = whole-tick failure, prior_missing single page),
Pipeline build notes ts 1798514776.475819 and Data review
criteria ts 1798515980.164419 (late-arrival count rendered,
deadline/host_budget distinct from page_cap, cross-page dedupe
before first_seen, shifting-window fixture, Alpaca 200-item
include_content payload/runtime measured).

Fixture-only: fake transports, no live fetch.
"""
import copy
import json
import os
import sys
import unittest
import urllib.parse
from datetime import datetime, timedelta, timezone
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest.alpaca_news import parse_alpaca_news  # noqa: E402
from pipeline.ingest.canonical import (  # noqa: E402
    canonicalize_url,
    record_id,
)
from pipeline.ingest.pagination import (  # noqa: E402
    PaginationTracker,
    decide_next_page,
    parse_item_ts,
    write_cap_headroom_ok,
)
from pipeline.ingest.registry import (  # noqa: E402
    RegistryError,
    feed_url,
    load_registry,
    validate_registry,
)
from pipeline.ingest.rss import ParseResult, RawObservation  # noqa: E402
from pipeline.ingest.run import run_ingest  # noqa: E402
from pipeline.ingest.seen_set import (  # noqa: E402
    build_tick_state,
    headline_hash,
    url_hash,
)
from pipeline.ingest.step_summary import render_summary  # noqa: E402

NOW = datetime(2026, 12, 28, 18, 15, tzinfo=timezone.utc)
PRIOR_TICK = "2026-12-28T18:00:00Z"
CREDS = {"TEST_ALPACA_KEY_ID": "fake-key-id",
         "TEST_ALPACA_SECRET": "fake-secret"}
CONTACT = {"USER_AGENT_CONTACT": "qa@example.invalid"}


def _prior_report(source_id, record_ids):
    if isinstance(source_id, (list, tuple)):
        sources = []
        for name in source_id:
            sources.append({
                "source": name,
                "attempt_outcome": "success",
                "record_ids": [],
                "canonical_url_hashes": [],
                "headline_hashes": [],
            })
        seen_set, fresh_new = build_tick_state(
            sources, tick_ts=PRIOR_TICK, prior_report=None,
            prior_missing_reason="seed")
        return {
            "outcome": "success", "mode": "dry-run",
            "started_at": PRIOR_TICK,
            "identity": {"github_run_id": 100,
                         "github_run_attempt": 1,
                         "tick_ts": PRIOR_TICK},
            "sources": sources, "seen_set": seen_set,
            "fresh_new": fresh_new,
        }
    sources = [{
        "source": source_id,
        "attempt_outcome": "success",
        "record_ids": list(record_ids),
        "canonical_url_hashes": [
            url_hash("https://example.invalid/%s" % rid)
            for rid in record_ids],
        "headline_hashes": [
            headline_hash("Headline %s" % rid)
            for rid in record_ids],
    }]
    seen_set, fresh_new = build_tick_state(
        sources, tick_ts=PRIOR_TICK, prior_report=None,
        prior_missing_reason="seed")
    return {
        "outcome": "success",
        "mode": "dry-run",
        "started_at": PRIOR_TICK,
        "identity": {"github_run_id": 100,
                     "github_run_attempt": 1,
                     "tick_ts": PRIOR_TICK},
        "sources": sources,
        "seen_set": seen_set,
        "fresh_new": fresh_new,
    }


def _registry_only(source_ids, **overrides):
    registry = copy.deepcopy(load_registry())
    for source in registry["sources"]:
        source["enabled"] = source["id"] in source_ids
        if source["id"] in source_ids:
            source.update(overrides)
    return registry


def _alpaca_registry(**overrides):
    registry = _registry_only({"alpaca-news"}, **overrides)
    for source in registry["sources"]:
        if source["id"] == "alpaca-news":
            source["api_key_secret_name"] = "TEST_ALPACA_KEY_ID"
            source["api_secret_secret_name"] = \
                "TEST_ALPACA_SECRET"
    return registry


class _Transport:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def get(self, url, headers, timeout):
        self.calls.append(url)
        status, body = self.handler(url)
        return status, {}, body


def _article(article_id, created_at, content="Body text."):
    return {
        "id": article_id,
        "headline": "Headline %d" % article_id,
        "url": "https://example.invalid/a/%d" % article_id,
        "created_at": created_at,
        "summary": "Summary %d" % article_id,
        "content": content,
        "source": "Fixture Wire",
        "symbols": ["ACME"],
    }


def _alpaca_page(articles, token=None):
    return json.dumps(
        {"news": articles, "next_page_token": token}).encode()


def _alpaca_transport(pages):
    """pages: page_token ('' for page 1) -> (status, body)."""
    def handler(url):
        query = urllib.parse.parse_qs(
            urllib.parse.urlparse(url).query)
        token = query.get("page_token", [""])[0]
        return pages[token]
    return _Transport(handler)


def _run_alpaca(transport, prior=None, registry=None, **kwargs):
    kwargs.setdefault("sleep", lambda _s: None)
    return run_ingest(
        registry=registry or _alpaca_registry(limit=2),
        transport=transport, now=NOW, run_id="pagination-test",
        environ=dict(CREDS), prior_report=prior,
        prior_missing_reason=None if prior else "no_prior_run",
        **kwargs)


def _accession(number):
    return "0000000001-26-%06d" % number


def _edgar_page(entries):
    """entries: (number, updated_iso) newest first."""
    items = []
    for number, updated in entries:
        accession = _accession(number)
        items.append(
            "<entry><title>8-K - ACME CORP (0000000001) "
            "(Filer)</title>"
            "<link href=\"https://www.sec.gov/Archives/edgar/"
            "data/1/%s.htm\"/>"
            "<id>urn:tag:sec.gov,2026:accession-number=%s</id>"
            "<updated>%s</updated>"
            "<summary>Item 8.01 other events</summary></entry>"
            % (accession, accession, updated))
    return ("<?xml version=\"1.0\" encoding=\"UTF-8\"?>"
            "<feed xmlns=\"http://www.w3.org/2005/Atom\">"
            + "".join(items) + "</feed>").encode()


def _edgar_transport(pages):
    """pages: (form_type, start) -> (status, body)."""
    def handler(url):
        query = urllib.parse.parse_qs(
            urllib.parse.urlparse(url).query)
        form = query.get("type", [""])[0]
        start = int(query.get("start", ["0"])[0])
        return pages[(form, start)]
    return _Transport(handler)


def _run_edgar(transport, prior=None, registry=None, **kwargs):
    kwargs.setdefault("sleep", lambda _s: None)
    return run_ingest(
        registry=registry or _registry_only(
            {"edgar-8k"}, count=2),
        transport=transport, now=NOW, run_id="pagination-test",
        environ=dict(CONTACT), prior_report=prior,
        prior_missing_reason=None if prior else "no_prior_run",
        **kwargs)


class TrackerUnitTests(unittest.TestCase):
    def _obs(self, native_id, stamp):
        return RawObservation(
            source_native_id=native_id, title="T%s" % native_id,
            link="https://example.invalid/%s" % native_id,
            pub_date_raw=stamp)

    def test_shifting_window_dedupe_and_boundary(self):
        boundary = parse_item_ts(PRIOR_TICK)
        tracker = PaginationTracker(max_pages=4, boundary=boundary)
        page1 = ParseResult(records=[
            self._obs("3", "2026-12-28T18:10:00Z"),
            self._obs("2", "2026-12-28T18:09:00Z")])
        self.assertFalse(tracker.add_page(page1, payload_bytes=10))
        # Window shifted: item 2 repeats on page 2, item 1 is
        # the boundary overlap.
        page2 = ParseResult(records=[
            self._obs("2", "2026-12-28T18:09:00Z"),
            self._obs("1", "2026-12-28T17:59:00Z")])
        self.assertTrue(tracker.add_page(page2, payload_bytes=12))
        self.assertEqual(
            [r.source_native_id for r in tracker.records],
            ["3", "2", "1"])
        self.assertEqual(tracker.duplicates_across_pages, 1)
        self.assertEqual(tracker.items_beyond_boundary, 1)
        block = tracker.block(stop_reason="reached_boundary",
                              late_arrivals=1)
        self.assertFalse(block["truncated"])
        self.assertEqual(block["payload_bytes"], 22)
        self.assertEqual(block["boundary_ts"], PRIOR_TICK)

    def test_ordering_violation_never_early_stops(self):
        boundary = parse_item_ts(PRIOR_TICK)
        tracker = PaginationTracker(max_pages=4, boundary=boundary)
        page = ParseResult(records=[
            self._obs("1", "2026-12-28T17:59:00Z"),
            self._obs("2", "2026-12-28T18:10:00Z")])
        self.assertFalse(tracker.add_page(page))
        self.assertEqual(tracker.ordering_violations, 1)

    def test_decide_stop_reasons_distinct(self):
        base = dict(pages_fetched=1, max_pages=4,
                    reached_boundary=False, has_next_page=True)
        self.assertEqual(
            decide_next_page(**base, remaining_seconds=20),
            "deadline")
        self.assertEqual(
            decide_next_page(**base, remaining_seconds=40,
                             required_sleep_seconds=15),
            "host_budget")
        self.assertEqual(
            decide_next_page(**dict(base, pages_fetched=4)),
            "page_cap")
        self.assertEqual(
            decide_next_page(**dict(base, pages_fetched=4),
                             ordering_violations=1),
            "ordering_violation_cap")
        self.assertEqual(
            decide_next_page(**base, cap_headroom_ok=False),
            "cap_headroom")
        self.assertIsNone(decide_next_page(
            **base, remaining_seconds=100,
            required_sleep_seconds=15))

    def test_write_cap_headroom_upper_bound(self):
        usage = {"class_a_attempts": 97, "put_attempts": 97}
        self.assertFalse(write_cap_headroom_ok(
            usage=usage, existing_records=0, source_records=50,
            page_size=50, class_a_cap=100, put_cap=80))
        self.assertTrue(write_cap_headroom_ok(
            usage={"class_a_attempts": 0, "put_attempts": 0},
            existing_records=0, source_records=150,
            page_size=50, class_a_cap=100, put_cap=80))

    def test_parse_item_ts_naive_is_none(self):
        self.assertIsNone(parse_item_ts("2026-12-28T18:00:00"))
        self.assertIsNone(parse_item_ts("not a date"))
        self.assertIsNotNone(parse_item_ts(PRIOR_TICK))


class RegistryPaginationTests(unittest.TestCase):
    def test_shipped_registry_max_pages(self):
        registry = load_registry()
        by_id = {s["id"]: s for s in registry["sources"]}
        for source_id in ("edgar-8k", "edgar-6k", "alpaca-news"):
            self.assertEqual(by_id[source_id]["max_pages"], 4)
        self.assertEqual(
            sum(1 for s in registry["sources"]
                if "max_pages" in s), 3)

    def test_max_pages_family_and_bounds(self):
        registry = copy.deepcopy(load_registry())
        for source in registry["sources"]:
            if source["family"] == "google-news":
                source["max_pages"] = 2
        with self.assertRaises(RegistryError):
            validate_registry(registry)
        registry = copy.deepcopy(load_registry())
        for source in registry["sources"]:
            if source["id"] == "alpaca-news":
                source["max_pages"] = 5
        with self.assertRaises(RegistryError):
            validate_registry(registry)

    def test_edgar_count_bounds(self):
        registry = copy.deepcopy(load_registry())
        for source in registry["sources"]:
            if source["id"] == "edgar-8k":
                source["count"] = 101
        with self.assertRaises(RegistryError):
            validate_registry(registry)

    def test_feed_url_page_params_page1_unchanged(self):
        registry = load_registry()
        by_id = {s["id"]: s for s in registry["sources"]}
        self.assertNotIn("start=", feed_url(by_id["edgar-8k"]))
        self.assertIn(
            "start=100",
            feed_url(by_id["edgar-8k"], start=100))
        self.assertNotIn(
            "page_token=", feed_url(by_id["alpaca-news"]))
        self.assertIn(
            "page_token=tok",
            feed_url(by_id["alpaca-news"], page_token="tok"))

    def test_alpaca_token_retained_and_invalid_present(self):
        parsed = parse_alpaca_news(_alpaca_page(
            [_article(1, "2026-12-28T18:10:00Z")], token="tok-1"))
        self.assertTrue(parsed.next_page_token_present)
        self.assertEqual(parsed.next_page_token, "tok-1")
        parsed = parse_alpaca_news(json.dumps(
            {"news": [], "next_page_token": 123}).encode())
        self.assertTrue(parsed.next_page_token_present)
        self.assertEqual(parsed.next_page_token, "")


class AlpacaPaginationTests(unittest.TestCase):
    def test_reached_boundary_late_arrivals_first_seen(self):
        # Prior seen-set already carries article 1 (the overlap
        # item); article 0 at/before the boundary was not in it
        # (late arrival). Page 2 repeats article 2 (shift).
        prior_id = record_id(
            "alpaca-news", "1",
            canonicalize_url("https://example.invalid/a/1"))
        prior = _prior_report("alpaca-news", [prior_id])
        transport = _alpaca_transport({
            "": (200, _alpaca_page([
                _article(3, "2026-12-28T18:10:00Z"),
                _article(2, "2026-12-28T18:09:00Z")], token="t1")),
            "t1": (200, _alpaca_page([
                _article(2, "2026-12-28T18:09:00Z"),
                _article(1, "2026-12-28T17:59:00Z"),
                _article(0 + 4, "2026-12-28T17:58:00Z")],
                token="t2")),
        })
        # Article 4 stands in for a late-indexed older item.
        report = _run_alpaca(transport, prior=prior)
        self.assertEqual(report["outcome"], "success")
        source = report["sources"][0]
        block = source["pagination"]
        self.assertEqual(block["pages_fetched"], 2)
        self.assertEqual(block["stop_reason"], "reached_boundary")
        self.assertFalse(block["truncated"])
        self.assertEqual(block["duplicates_across_pages"], 1)
        self.assertEqual(block["items_beyond_boundary"], 2)
        self.assertEqual(block["late_arrivals"], 1)
        self.assertGreater(block["payload_bytes"], 0)
        self.assertIsNotNone(block["fetch_seconds"])
        # Cross-page duplicate dropped before first_seen: ids
        # 3,2,4 are new against the prior seen-set, 1 is not.
        self.assertEqual(source["records"], 4)
        self.assertEqual(source["duplicates"], 1)
        self.assertEqual(source["items_seen"], 5)
        self.assertEqual(
            report["fresh_new"]["per_source"]["alpaca-news"]
            ["first_seen"], 3)
        # The token never enters the report.
        self.assertNotIn("t1", json.dumps(report))
        summary = render_summary(report, "ingest")
        self.assertIn("stop_reason=reached_boundary", summary)
        self.assertIn("late_arrivals=1", summary)
        self.assertIn("- pagination: sources=1 pages_fetched=2",
                      summary)

    def test_prior_missing_single_page_truncated(self):
        transport = _alpaca_transport({
            "": (200, _alpaca_page([
                _article(3, "2026-12-28T18:10:00Z"),
                _article(2, "2026-12-28T18:09:00Z")], token="t1")),
        })
        report = _run_alpaca(transport, prior=None)
        source = report["sources"][0]
        block = source["pagination"]
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(block["pages_fetched"], 1)
        self.assertEqual(block["stop_reason"],
                         "prior_missing_single_page")
        self.assertTrue(block["truncated"])
        self.assertIsNone(block["late_arrivals"])
        self.assertTrue(source["next_page_token_present"])

    def test_page_cap_truncated_no_invented_count(self):
        prior = _prior_report("alpaca-news", [])
        transport = _alpaca_transport({
            "": (200, _alpaca_page([
                _article(5, "2026-12-28T18:12:00Z"),
                _article(4, "2026-12-28T18:11:00Z")], token="t1")),
            "t1": (200, _alpaca_page([
                _article(3, "2026-12-28T18:10:00Z"),
                _article(2, "2026-12-28T18:09:00Z")], token="t2")),
        })
        report = _run_alpaca(
            transport, prior=prior,
            registry=_alpaca_registry(limit=2, max_pages=2))
        block = report["sources"][0]["pagination"]
        self.assertEqual(block["stop_reason"], "page_cap")
        self.assertTrue(block["page_cap_hit"])
        self.assertTrue(block["truncated"])
        self.assertEqual(block["pages_fetched"], 2)
        self.assertNotIn("truncated_count", block)

    def test_auth_failure_page2_contained_token_redacted(self):
        prior = _prior_report("alpaca-news", [])
        transport = _alpaca_transport({
            "": (200, _alpaca_page([
                _article(3, "2026-12-28T18:10:00Z"),
                _article(2, "2026-12-28T18:09:00Z")],
                token="secret-token-xyz")),
            "secret-token-xyz": (401, b"unauthorized"),
        })
        report = _run_alpaca(transport, prior=prior)
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["auth_failed_sources"],
                         ["alpaca-news"])
        source = report["sources"][0]
        self.assertTrue(source["auth_failed"])
        self.assertEqual(source["records"], 0)
        self.assertEqual(source["pagination"]["stop_reason"],
                         "auth_failed")
        self.assertEqual(source["pagination"]["pages_fetched"], 1)
        self.assertNotIn("secret-token-xyz", json.dumps(report))

    def test_throttle_page2_discards_partial_pages(self):
        prior = _prior_report("alpaca-news", [])
        transport = _alpaca_transport({
            "": (200, _alpaca_page([
                _article(3, "2026-12-28T18:10:00Z"),
                _article(2, "2026-12-28T18:09:00Z")], token="t1")),
            "t1": (429, b"slow down"),
        })
        report = _run_alpaca(transport, prior=prior)
        source = report["sources"][0]
        self.assertTrue(source["throttled_skip"])
        self.assertEqual(source["records"], 0)
        self.assertEqual(source["pagination"]["stop_reason"],
                         "throttled")
        self.assertEqual(source["pagination"]["pages_fetched"], 1)
        self.assertIsNone(
            report["fresh_new"]["per_source"]["alpaca-news"]
            ["first_seen"])

    def test_invalid_and_repeated_token_truncate(self):
        prior = _prior_report("alpaca-news", [])
        transport = _alpaca_transport({
            "": (200, json.dumps({"news": [
                _article(3, "2026-12-28T18:10:00Z")],
                "next_page_token": 123}).encode()),
        })
        report = _run_alpaca(transport, prior=prior)
        block = report["sources"][0]["pagination"]
        self.assertEqual(block["stop_reason"],
                         "invalid_page_token")
        self.assertTrue(block["truncated"])
        self.assertEqual(report["sources"][0]["records"], 1)

        transport = _alpaca_transport({
            "": (200, _alpaca_page([
                _article(3, "2026-12-28T18:10:00Z")], token="t1")),
            "t1": (200, _alpaca_page([
                _article(2, "2026-12-28T18:09:00Z")], token="t1")),
        })
        report = _run_alpaca(transport, prior=prior)
        block = report["sources"][0]["pagination"]
        self.assertEqual(block["stop_reason"],
                         "repeated_page_token")
        self.assertTrue(block["truncated"])
        self.assertEqual(block["pages_fetched"], 2)

    def test_host_budget_and_deadline_distinct(self):
        prior = _prior_report("alpaca-news", [])
        pages = {
            "": (200, _alpaca_page([
                _article(3, "2026-12-28T18:10:00Z"),
                _article(2, "2026-12-28T18:09:00Z")], token="t1")),
            "t1": (200, _alpaca_page([
                _article(1, "2026-12-28T17:59:00Z")])),
        }
        # 15s host spacing cannot fit in 40s guard minus the
        # 30s reserve: host_budget, page 2 never fetched.
        report = _run_alpaca(_alpaca_transport(pages),
                             prior=prior, deadline_seconds=40)
        block = report["sources"][0]["pagination"]
        self.assertEqual(block["stop_reason"], "host_budget")
        self.assertTrue(block["truncated"])
        self.assertEqual(block["pages_fetched"], 1)
        # Guard already inside the reserve: deadline.
        report = _run_alpaca(_alpaca_transport(pages),
                             prior=prior, deadline_seconds=20)
        block = report["sources"][0]["pagination"]
        self.assertEqual(block["stop_reason"], "deadline")
        self.assertTrue(block["truncated"])

    def test_ordering_violation_continues_past_boundary_item(self):
        prior = _prior_report("alpaca-news", [])
        transport = _alpaca_transport({
            "": (200, _alpaca_page([
                _article(1, "2026-12-28T17:59:00Z"),
                _article(3, "2026-12-28T18:10:00Z")], token="t1")),
            "t1": (200, _alpaca_page([
                _article(2, "2026-12-28T18:09:00Z")])),
        })
        report = _run_alpaca(transport, prior=prior)
        block = report["sources"][0]["pagination"]
        self.assertEqual(block["pages_fetched"], 2)
        self.assertEqual(block["ordering_violations"], 1)
        self.assertEqual(block["stop_reason"], "no_next_page")

    def test_200_item_include_content_payload_measured(self):
        # Binding nit (Data ts 1798515980.164419): payload and
        # runtime at max pages with include_content bodies.
        prior = _prior_report("alpaca-news", [])
        content = "x" * 600

        def handler(url):
            query = urllib.parse.parse_qs(
                urllib.parse.urlparse(url).query)
            token = query.get("page_token", [""])[0]
            page = int(token[1:]) if token else 0
            base = datetime(2026, 12, 28, 18, 14,
                            tzinfo=timezone.utc)
            articles = [
                _article(
                    page * 50 + index + 1,
                    (base - timedelta(
                        seconds=page * 50 + index)).strftime(
                            "%Y-%m-%dT%H:%M:%SZ"),
                    content=content)
                for index in range(50)]
            next_token = "t%d" % (page + 1) if page < 3 else "t4"
            return 200, _alpaca_page(articles, token=next_token)

        report = _run_alpaca(
            _Transport(handler), prior=prior,
            registry=_alpaca_registry(limit=50, max_pages=4))
        source = report["sources"][0]
        block = source["pagination"]
        self.assertEqual(block["pages_fetched"], 4)
        self.assertEqual(block["stop_reason"], "page_cap")
        self.assertEqual(source["records"], 200)
        # 200 x ~600-char bodies plus JSON overhead.
        self.assertGreater(block["payload_bytes"], 120000)
        self.assertIsNotNone(block["fetch_seconds"])

    def test_conditional_state_applied_only_after_sequence(self):
        # Data supplement on #351 (#prs ts 1798519731.554029):
        # page-1 ETag must not land in conditional_state when a
        # later page fails/throttles and partials are discarded,
        # or a persisted state could 304-skip unrecorded items.
        prior = _prior_report("alpaca-news", [])

        class _EtagTransport:
            def __init__(self, pages):
                self.pages = pages
                self.calls = []

            def get(self, url, headers, timeout):
                self.calls.append(url)
                query = urllib.parse.parse_qs(
                    urllib.parse.urlparse(url).query)
                token = query.get("page_token", [""])[0]
                status, body = self.pages[token]
                return status, {"ETag": '"v1"'}, body

        page1 = (200, _alpaca_page([
            _article(3, "2026-12-28T18:10:00Z"),
            _article(2, "2026-12-28T18:09:00Z")], token="t1"))
        for status, body in ((401, b"unauthorized"),
                             (429, b"slow down")):
            state = {}
            report = _run_alpaca(
                _EtagTransport({"": page1,
                                "t1": (status, body)}),
                prior=prior, conditional_state=state)
            self.assertEqual(state, {})
            self.assertEqual(
                report["sources"][0]["records"], 0)
        # Success path: state lands once the sequence completes.
        state = {}
        report = _run_alpaca(
            _EtagTransport({
                "": page1,
                "t1": (200, _alpaca_page([
                    _article(1, "2026-12-28T17:59:00Z")]))}),
            prior=prior, conditional_state=state)
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(list(state.values()), [('"v1"', None)])


class EdgarPaginationTests(unittest.TestCase):
    def test_offset_shifting_window_reached_boundary(self):
        prior_id = record_id(
            "edgar", _accession(3),
            canonicalize_url(
                "https://www.sec.gov/Archives/edgar/data/1/"
                "%s.htm" % _accession(3)))
        prior = _prior_report("edgar-8k", [prior_id])
        transport = _edgar_transport({
            ("8-K", 0): (200, _edgar_page([
                (3, "2026-12-28T18:10:00Z"),
                (2, "2026-12-28T18:09:00Z")])),
            # New filing between pages shifts the window:
            # accession 2 repeats, accession 1 is the overlap.
            ("8-K", 2): (200, _edgar_page([
                (2, "2026-12-28T18:09:00Z"),
                (1, "2026-12-28T17:59:00Z")])),
        })
        report = _run_edgar(transport, prior=prior)
        self.assertEqual(report["outcome"], "success")
        source = report["sources"][0]
        block = source["pagination"]
        self.assertEqual(block["pages_fetched"], 2)
        self.assertEqual(block["stop_reason"], "reached_boundary")
        self.assertFalse(block["truncated"])
        self.assertEqual(block["duplicates_across_pages"], 1)
        self.assertEqual(block["late_arrivals"], 1)
        self.assertEqual(source["records"], 3)
        self.assertEqual(source["items_seen"], 4)
        self.assertEqual(
            report["fresh_new"]["per_source"]["edgar-8k"]
            ["first_seen"], 2)
        self.assertIn("start=2", transport.calls[1])
        self.assertNotIn("start=", transport.calls[0])

    def test_full_pages_page_cap_and_prior_missing(self):
        prior = _prior_report("edgar-8k", [])
        pages = {
            ("8-K", 0): (200, _edgar_page([
                (4, "2026-12-28T18:12:00Z"),
                (3, "2026-12-28T18:11:00Z")])),
            ("8-K", 2): (200, _edgar_page([
                (2, "2026-12-28T18:10:00Z"),
                (1, "2026-12-28T18:09:00Z")])),
        }
        report = _run_edgar(
            _edgar_transport(pages), prior=prior,
            registry=_registry_only(
                {"edgar-8k"}, count=2, max_pages=2))
        block = report["sources"][0]["pagination"]
        self.assertEqual(block["stop_reason"], "page_cap")
        self.assertTrue(block["truncated"])
        self.assertEqual(report["sources"][0]["records"], 4)

        report = _run_edgar(_edgar_transport(pages), prior=None)
        block = report["sources"][0]["pagination"]
        self.assertEqual(block["pages_fetched"], 1)
        self.assertEqual(block["stop_reason"],
                         "prior_missing_single_page")
        self.assertTrue(block["truncated"])

    def test_short_page_no_next_page(self):
        prior = _prior_report("edgar-8k", [])
        transport = _edgar_transport({
            ("8-K", 0): (200, _edgar_page([
                (1, "2026-12-28T18:10:00Z")])),
        })
        report = _run_edgar(transport, prior=prior)
        block = report["sources"][0]["pagination"]
        self.assertEqual(block["stop_reason"], "no_next_page")
        self.assertFalse(block["truncated"])
        self.assertEqual(len(transport.calls), 1)

    def test_both_forms_host_budget_counted_registry_order(self):
        # Allocation: registry order 8-K before 6-K under the
        # shared host spacing + deadline reserve; truncation
        # for the second form is counted, never silent.
        prior = _prior_report(["edgar-8k", "edgar-6k"], [])
        pages = {}
        for form in ("8-K", "6-K"):
            pages[(form, 0)] = (200, _edgar_page([
                (2, "2026-12-28T18:10:00Z"),
                (1, "2026-12-28T18:09:00Z")]))
        report = _run_edgar(
            _edgar_transport(pages), prior=prior,
            registry=_registry_only(
                {"edgar-8k", "edgar-6k"}, count=2),
            deadline_seconds=40)
        self.assertEqual(
            [s["source"] for s in report["sources"]],
            ["edgar-8k", "edgar-6k"])
        for source in report["sources"]:
            block = source["pagination"]
            self.assertEqual(block["pages_fetched"], 1)
            self.assertEqual(block["stop_reason"], "host_budget")
            self.assertTrue(block["truncated"])

    def test_late_arrivals_excludes_dropped_stale(self):
        # Data nit on #351 (#prs ts 1798519569.249399):
        # late_arrivals is post-lookback. Item 1 is at/before
        # the boundary and absent from the prior seen-set, but
        # older than the 72h lookback, so it counts in
        # dropped_stale only; item 2 is the one late arrival.
        prior = _prior_report("edgar-8k", [])
        transport = _edgar_transport({
            ("8-K", 0): (200, _edgar_page([
                (3, "2026-12-28T18:10:00Z"),
                (2, "2026-12-28T17:59:00Z"),
                (1, "2026-12-24T18:10:00Z")])),
        })
        report = _run_edgar(
            transport, prior=prior,
            registry=_registry_only({"edgar-8k"}, count=3))
        source = report["sources"][0]
        block = source["pagination"]
        self.assertEqual(block["stop_reason"], "reached_boundary")
        self.assertEqual(source["dropped_stale"], 1)
        self.assertEqual(block["late_arrivals"], 1)
        self.assertEqual(source["records"], 2)
        self.assertEqual(source["items_seen"], 3)

    def test_asymmetric_8k_deep_6k_host_budget(self):
        # Data supplement on #351 (#prs ts 1798519731.554029):
        # the asymmetric allocation case -- 8-K pages deep to
        # the boundary while 6-K truncates host_budget after
        # page 1 under the shared spacing + reserve. Fake
        # monotonic clock advanced only by the sleep fake:
        # 8-K fetches at t=0/15/30 (reached_boundary page 3),
        # 6-K page 1 at t=45, then its page-2 spacing (15s)
        # no longer fits the 85s guard minus the 30s reserve.
        prior = _prior_report(["edgar-8k", "edgar-6k"], [])
        pages = {
            ("8-K", 0): (200, _edgar_page([
                (6, "2026-12-28T18:13:00Z"),
                (5, "2026-12-28T18:12:00Z")])),
            ("8-K", 2): (200, _edgar_page([
                (4, "2026-12-28T18:11:00Z"),
                (3, "2026-12-28T18:10:00Z")])),
            ("8-K", 4): (200, _edgar_page([
                (2, "2026-12-28T18:09:00Z"),
                (1, "2026-12-28T17:59:00Z")])),
            ("6-K", 0): (200, _edgar_page([
                (2, "2026-12-28T18:10:00Z"),
                (1, "2026-12-28T18:09:00Z")])),
        }
        fake_now = [1000.0]

        def fake_sleep(seconds):
            fake_now[0] += seconds

        with mock.patch("time.monotonic",
                        lambda: fake_now[0]):
            report = _run_edgar(
                _edgar_transport(pages), prior=prior,
                registry=_registry_only(
                    {"edgar-8k", "edgar-6k"}, count=2),
                deadline_seconds=85, sleep=fake_sleep)
        self.assertEqual(
            [s["source"] for s in report["sources"]],
            ["edgar-8k", "edgar-6k"])
        block_8k = report["sources"][0]["pagination"]
        block_6k = report["sources"][1]["pagination"]
        self.assertEqual(block_8k["pages_fetched"], 3)
        self.assertEqual(
            block_8k["stop_reason"], "reached_boundary")
        self.assertFalse(block_8k["truncated"])
        self.assertEqual(block_6k["pages_fetched"], 1)
        self.assertEqual(block_6k["stop_reason"], "host_budget")
        self.assertTrue(block_6k["truncated"])


class ReadoutPaginationTests(unittest.TestCase):
    def test_aggregate_line_and_malformed_block(self):
        report = {
            "started_at": "2026-12-28T18:15:00Z",
            "records": 3,
            "sources": [
                {"source": "alpaca-news", "items_seen": 3,
                 "records": 3, "dropped_stale": 0,
                 "duplicates": 0, "published_at_raw": [],
                 "pagination": {
                     "pages_fetched": 4, "page_cap": 4,
                     "page_cap_hit": True,
                     "stop_reason": "page_cap",
                     "truncated": True, "late_arrivals": 2,
                     "duplicates_across_pages": 1,
                     "ordering_violations": 0,
                     "payload_bytes": 123456,
                     "fetch_seconds": 1.25}},
                {"source": "edgar-8k", "items_seen": 0,
                 "records": 0, "dropped_stale": 0,
                 "duplicates": 0, "published_at_raw": [],
                 "pagination": {"pages_fetched": "junk"}},
            ],
        }
        summary = render_summary(report, "ingest")
        self.assertIn(
            "pagination: pages_fetched=4/4 stop_reason=page_cap "
            "truncated=true late_arrivals=2", summary)
        self.assertIn("payload_bytes=123456", summary)
        self.assertIn("fetch_seconds=1.250", summary)
        self.assertIn(
            "- pagination: sources=2 pages_fetched=4 "
            "page_cap_hits=1 truncated_sources=1 "
            "late_arrivals=2 (partial: 1 source(s) null) "
            "stop_reasons: page_cap=1", summary)


if __name__ == "__main__":
    unittest.main()
