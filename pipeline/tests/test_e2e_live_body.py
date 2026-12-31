"""Live body E2E layer (Ben ruling relayed by Primary,
#ben-action-items ts 1798684427.426229; QA folds it into the
E2E step-2 layer): fetch the current RSS/Atom output, fetch
the real article body behind its first link through the real
scraper, assert extraction produced a counted outcome, and
persist nothing.

Hermetic fixtures alone miss the body-fetch failure class, so
this layer is deliberately live -- and therefore deliberately
opt-in. It runs only when ``ALPACA_LIVE_BODY_E2E=1`` is set in
the environment; CI and the default suite skip it, so a
publisher outage or a robots change can never redden a merge
gate. Run it by hand (or from a scheduled job someone
explicitly wires later) with e.g.::

    ALPACA_LIVE_BODY_E2E=1 python3 -m unittest \
        pipeline.tests.test_e2e_live_body -v

``ALPACA_LIVE_BODY_SOURCES`` optionally narrows the run to a
comma-separated list of registry source ids; an unknown id,
or a value naming no id at all, fails loudly instead of
silently testing nothing.

Scope, exactly: enabled registry sources of kind ``rss`` /
``atom`` carrying a ``feed_url`` -- the sources whose body
arrives by scraping a publisher link. API-shaped sources
(Google News query, EDGAR, Alpaca, Finnhub) are out: their
bodies do not come through this path, and two of them need
keys this layer must never touch.

Nothing persists, by construction: the feed payload is parsed
in memory (never captured as a fixture -- fixtures are feed
payloads only, and even those need their per-source terms
check), and the body scrape runs ``dry_run=True`` against the
null writer, which refuses to be anything else. The test
asserts ``writes_attempted == 0`` on every scrape report.

What counts as passing: the feed fetches and parses to at
least one record with an http(s) link, and the scrape ends in
a *named* outcome -- ``scraped`` (extraction works) or
``failed`` with a counted reason (``robots_disallowed``,
paywall, throttle, ...). A named refusal is the scraper
working as designed, not breakage; an unnamed outcome, an
exception, or an empty feed is. The per-source outcome line
is printed so a reason shift between runs (scraped ->
paywall, say) is visible even though both pass.

Vantage matters: the scrape uses the no-follow transport
whose DNS-rebinding defence refuses non-public answers, so
from a vantage whose resolver returns non-public addresses
(QA's VM, verified 2026-12-30: ``198.18.x`` answers) every
source ends ``robots_unavailable`` by design. That outcome
proves the feed leg and the fail-closed robots leg, not
extraction; run from a public-resolver vantage (an Actions
runner) to exercise extraction itself. Never swap in a
redirect-following transport to make a vantage pass -- that
would skip the per-hop robots check the scraper requires.
"""
import hashlib
import os
import unittest

from pipeline.ingest.fetcher import (
    NoFollowTransport,
    UrllibTransport,
    fetch_feed,
)
from pipeline.ingest.registry import load_registry
from pipeline.ingest.rss import parse_outlet_atom, parse_rss
from pipeline.ingest.scraper import scrape_survivors

LIVE_ENV = "ALPACA_LIVE_BODY_E2E"
SOURCES_ENV = "ALPACA_LIVE_BODY_SOURCES"
LIVE_KINDS = ("rss", "atom")


def live_enabled(env):
    """Exactly ``1`` opts in; anything else stays hermetic."""
    return env.get(LIVE_ENV) == "1"


def live_sources(registry, only=None):
    """Enabled rss/atom sources with a feed_url, registry order.

    ``only`` (an iterable of source ids) narrows the list; an
    id that is not a live-eligible source raises, so a typo
    cannot turn a run into a silent no-op.
    """
    eligible = [entry for entry in registry["sources"]
                if entry.get("enabled")
                and entry.get("kind") in LIVE_KINDS
                and entry.get("feed_url")]
    if only is None:
        return eligible
    wanted = [source_id.strip() for source_id in only
              if source_id and source_id.strip()]
    if not wanted:
        raise ValueError(
            "%s names no source id (empty or punctuation-only); "
            "unset it to run every eligible source"
            % SOURCES_ENV)
    by_id = {entry["id"]: entry for entry in eligible}
    unknown = [source_id for source_id in wanted
               if source_id not in by_id]
    if unknown:
        raise ValueError(
            "%s names non-live-eligible source(s) %s; eligible: %s"
            % (SOURCES_ENV, unknown, sorted(by_id)))
    return [by_id[source_id] for source_id in wanted]


def parse_live_feed(entry, feed_bytes):
    """Parse with the parser the registry kind names."""
    if entry["kind"] == "atom":
        return parse_outlet_atom(feed_bytes, entry["id"])
    return parse_rss(feed_bytes, entry["id"])


def first_link_survivor(entry, parse_result):
    """Scraper-shaped survivor for the first http(s) link, or None.

    The article_id is a hash of the link, never the link
    itself: well-formed for ``body_key`` validation and free
    of publisher URL material.
    """
    for record in parse_result.records:
        link = (record.link or "").strip()
        if link.startswith(("http://", "https://")):
            digest = hashlib.sha256(link.encode("utf-8")).hexdigest()
            return {
                "article_id": "live" + digest[:24],
                "canonical_url": link,
                "outlet_name": entry.get("outlet_name")
                or entry["id"],
            }
    return None


def check_live_source(entry, feed_transport=None,
                      scrape_transport=None):
    """One source end to end; returns the outcome dict.

    Raises AssertionError on breakage (unparseable/empty feed,
    no link, unnamed scrape outcome, any write attempt); an
    unfetchable feed propagates fetch_feed's FetchError. A
    named scrape refusal returns normally.
    """
    fetched = fetch_feed(entry["feed_url"],
                         feed_transport or UrllibTransport())
    parsed = parse_live_feed(entry, fetched.body)
    if not parsed.records:
        raise AssertionError(
            "%s: live feed parsed to zero records (failures=%r)"
            % (entry["id"], parsed.failures))
    survivor = first_link_survivor(entry, parsed)
    if survivor is None:
        raise AssertionError(
            "%s: %d live records, none with an http(s) link"
            % (entry["id"], len(parsed.records)))
    report = scrape_survivors(
        [survivor], scrape_transport or NoFollowTransport(),
        dry_run=True)
    if report["writes_attempted"] != 0:
        raise AssertionError(
            "%s: live check attempted %d writes; it must "
            "persist nothing"
            % (entry["id"], report["writes_attempted"]))
    if len(report["results"]) != 1:
        raise AssertionError(
            "%s: scrape report carries %d results for one "
            "survivor" % (entry["id"], len(report["results"])))
    result = report["results"][0]
    status, reason = result.get("status"), result.get("reason")
    if status == "scraped":
        pass
    elif status == "failed" and reason:
        pass
    else:
        raise AssertionError(
            "%s: unnamed scrape outcome status=%r reason=%r"
            % (entry["id"], status, reason))
    return {"source_id": entry["id"],
            "records": len(parsed.records),
            "status": status, "reason": reason,
            "writes_attempted": report["writes_attempted"]}


class LiveGateTest(unittest.TestCase):
    """Offline pins: the gate and the selection stay honest."""

    def test_only_exact_1_opts_in(self):
        self.assertFalse(live_enabled({}))
        self.assertFalse(live_enabled({LIVE_ENV: ""}))
        self.assertFalse(live_enabled({LIVE_ENV: "true"}))
        self.assertFalse(live_enabled({LIVE_ENV: "0"}))
        self.assertTrue(live_enabled({LIVE_ENV: "1"}))

    def test_selection_is_enabled_feed_url_rss_atom_only(self):
        registry = {"sources": [
            {"id": "a-rss", "enabled": True, "kind": "rss",
             "feed_url": "https://a.example/feed"},
            {"id": "b-atom", "enabled": True, "kind": "atom",
             "feed_url": "https://b.example/feed"},
            {"id": "c-off", "enabled": False, "kind": "rss",
             "feed_url": "https://c.example/feed"},
            {"id": "d-api", "enabled": True, "kind": "alpaca-json",
             "feed_url": "https://d.example/feed"},
            {"id": "e-nourl", "enabled": True, "kind": "rss"},
        ]}
        self.assertEqual(
            [entry["id"] for entry in live_sources(registry)],
            ["a-rss", "b-atom"])
        self.assertEqual(
            [entry["id"] for entry in
             live_sources(registry, only=["b-atom"])],
            ["b-atom"])
        with self.assertRaises(ValueError):
            live_sources(registry, only=["c-off"])
        with self.assertRaises(ValueError):
            live_sources(registry, only=["nope"])
        # Empty / punctuation-only narrowing must not pass
        # vacuously by selecting nothing (Data #402 nit 1).
        for only in ([], [""], [" ", ","], ",,,".split(",")):
            with self.assertRaises(ValueError):
                live_sources(registry, only=only)

    def test_registry_selection_matches_enabled_feed_sources(self):
        # Against the real registry: every selected source is
        # enabled with a feed_url, and no enabled rss/atom
        # source with a feed_url is left out.
        registry = load_registry()
        selected = live_sources(registry)
        self.assertTrue(selected)
        for entry in selected:
            self.assertTrue(entry["enabled"])
            self.assertIn(entry["kind"], LIVE_KINDS)
            self.assertTrue(entry["feed_url"])
        expected = [entry["id"] for entry in registry["sources"]
                    if entry.get("enabled")
                    and entry.get("kind") in LIVE_KINDS
                    and entry.get("feed_url")]
        self.assertEqual([entry["id"] for entry in selected],
                         expected)

    def test_first_link_survivor_shape(self):
        entry = {"id": "a-rss", "kind": "rss",
                 "outlet_name": "A Outlet"}
        parsed = parse_live_feed(entry, (
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<rss version="2.0"><channel>'
            b'<item><title>One</title>'
            b'<link>https://a.example/story-1</link></item>'
            b'</channel></rss>'))
        survivor = first_link_survivor(entry, parsed)
        self.assertEqual(survivor["canonical_url"],
                         "https://a.example/story-1")
        self.assertEqual(survivor["outlet_name"], "A Outlet")
        self.assertTrue(survivor["article_id"].startswith("live"))
        self.assertNotIn("a.example", survivor["article_id"])


@unittest.skipUnless(
    live_enabled(os.environ),
    "live body E2E is opt-in: set %s=1 (persists nothing)"
    % LIVE_ENV)
class LiveBodyE2ETest(unittest.TestCase):
    def test_live_feed_to_body_extraction(self):
        only = None
        raw = os.environ.get(SOURCES_ENV, "")
        if raw.strip():
            only = raw.split(",")
        for entry in live_sources(load_registry(), only=only):
            with self.subTest(source=entry["id"]):
                outcome = check_live_source(entry)
                print("live-body %(source_id)s: records=%(records)d "
                      "status=%(status)s reason=%(reason)s "
                      "writes_attempted=%(writes_attempted)d"
                      % outcome)


if __name__ == "__main__":
    unittest.main()
