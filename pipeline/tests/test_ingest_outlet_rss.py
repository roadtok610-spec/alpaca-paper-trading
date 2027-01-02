"""Tests for outlet RSS (plan Phases 6a/6b, protocol 1-3).

CNBC + Benzinga enabled Dec 26, 2026 shadow-first q30 tick-phase
(Ben source-expansion ruling via Primary); MarketWatch /
Investing.com / Seeking Alpha stay registered DISABLED. Federal
Reserve press releases enabled Dec 29, 2026 shadow-first q15 (Ben
assigned it to Primary; FOMC latency, public domain, no robots
restrictions -- see registry notes). TheStreet enabled Dec 30, 2026
shadow-first q30 tick-phase offset 0 (Ben assignment via Primary;
official full feed, robots * allows /.rss/ and article paths,
sampled non-Pro article full text no paywall; homepage was
DataDome-blocked in the probe browser and terms bar scraping with
no RSS carve-out -- both recorded in registry notes, first shadow
ticks are the bot-tolerance smoke). Yahoo Finance
was registered DISABLED Dec 29, 2026 after Ben's directed recheck
(feed-host robots disallow-all, terms bar automated collection,
sampled bodies premium teasers -- see registry notes); Zacks
(also 6b in the plan) is deliberately NOT registered: no clear
public Zacks feed URL was found -- a guessed URL would be fake
coverage. CNBC Top News enabled Dec 30, 2026 shadow-first q30
tick-phase offset 15 (Ben-queued feed check via Data:
cnbc-finance is a slow curated section feed, Top News churns,
Business News is slow curated too and stays unregistered;
storage not covered by Ben's Dec 29 ruling, shadow-only).
BBC Business registered DISABLED Dec 30, 2026 (Ben option (a)
terms ruling via Primary; both QA's and Pipeline's permitted
probe routes refused BBC URLs, non-evidence about the BBC),
then ENABLED Jan 1, 2027 on Ben's direct ruling via Primary
(#pipeline ts 1798842655.379009): flip enabled +
storage_accepted, first ticks are the feed/body verification,
disable again on bot-wall/robots evidence. terms_status
"verified" records Ben's paper/non-commercial reading (the
Business Insider pattern), NOT a firsthand feed/robots/body
probe, which remains UNVERIFIED until those ticks. Nothing polls
the disabled outlets: enabling requires terms/host-tolerance verification recorded as
terms_status="verified" (protocol step 2), enforced in registry
validation, plus Ben's enablement go-ahead. Fixture is synthetic,
never captured live. Each outlet is its own family so record_id is
outlet-level (guid collisions across outlets cannot merge records).
"""
import copy
import os
import sys
import unittest
from datetime import datetime, timezone
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest.registry import (  # noqa: E402
    OUTLET_FAMILIES,
    RegistryError,
    enabled_sources,
    feed_url,
    load_registry,
    validate_registry,
)
from pipeline.ingest import rss as rss_module  # noqa: E402
from pipeline.ingest.rss import (  # noqa: E402
    FEED_BODY_ATOM_FAMILIES,
    FEED_BODY_FAMILIES,
    FEED_BODY_MIN_CHARS,
    FEED_BODY_RSS_FAMILIES,
    FeedParseError,
    html_to_text,
    parse_outlet_atom,
    parse_rss,
)
from pipeline.ingest.run import (  # noqa: E402
    run_ingest,
    stamp_outlet_provenance,
)

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "fixtures")

EXPECTED = {
    "cnbc-finance": (
        "cnbc", "www.cnbc.com",
        "https://www.cnbc.com/id/10000664/device/rss/rss.html"),
    "marketwatch-top-stories": (
        "marketwatch", "feeds.content.dowjones.io",
        "https://feeds.content.dowjones.io/public/rss/mw_topstories"),
    "benzinga-top-stories": (
        "benzinga", "www.benzinga.com",
        "https://www.benzinga.com/feed"),
    "nasdaq-stocks": (
        "nasdaq", "www.nasdaq.com",
        "https://www.nasdaq.com/feed/rssoutbound?category=Stocks"),
    "investing-stock-market": (
        "investing", "www.investing.com",
        "https://www.investing.com/rss/news_25.rss"),
    "seeking-alpha-market-currents": (
        "seeking-alpha", "seekingalpha.com",
        "https://seekingalpha.com/market_currents.xml"),
    "business-insider-all": (
        "business-insider", "feeds.businessinsider.com",
        "https://feeds.businessinsider.com/custom/all"),
    "yahoo-finance-headline": (
        "yahoo-finance", "nexus-finance-prod.media.yahoo.com",
        "https://nexus-finance-prod.media.yahoo.com/"),
    "federal-reserve-press-releases": (
        "federal-reserve", "www.federalreserve.gov",
        "https://www.federalreserve.gov/feeds/press_all.xml"),
    "oilprice-main": (
        "oilprice", "oilprice.com",
        "https://oilprice.com/rss/main"),
    "thestreet-full": (
        "thestreet", "www.thestreet.com",
        "https://www.thestreet.com/.rss/full/"),
    "zero-hedge-feed": (
        "zero-hedge", "feeds.feedburner.com",
        "https://feeds.feedburner.com/zerohedge/feed"),
    "cnbc-top-news": (
        "cnbc", "www.cnbc.com",
        "https://www.cnbc.com/id/100003114/device/rss/rss.html"),
    "bbc-business": (
        "bbc", "feeds.bbci.co.uk",
        "https://feeds.bbci.co.uk/news/business/rss.xml"),
}


def fixture_bytes(name):
    with open(os.path.join(FIXTURES, name), "rb") as fh:
        return fh.read()


class OutletRegistryTestCase(unittest.TestCase):
    def setUp(self):
        self.registry = load_registry()
        self.outlets = [s for s in self.registry["sources"]
                        if s["family"] in OUTLET_FAMILIES]

    def test_outlets_registered_cnbc_benzinga_enabled_q30(self):
        self.assertEqual(sorted(s["id"] for s in self.outlets),
                         sorted(EXPECTED))
        for source in self.outlets:
            family, host, url = EXPECTED[source["id"]]
            live = source["id"] in ("cnbc-finance",
                                    "benzinga-top-stories",
                                    "business-insider-all",
                                    "federal-reserve-press-releases",
                                    "oilprice-main",
                                    "thestreet-full",
                                    "zero-hedge-feed",
                                    "cnbc-top-news",
                                    "bbc-business")
            self.assertEqual(source["enabled"], live, source["id"])
            if live and source["id"] == \
                    "federal-reserve-press-releases":
                # q15, not tick-phase: FOMC statement latency
                # is the value; polls every tick like the
                # other q15 sources.
                self.assertEqual(source["poll_interval_minutes"], 15)
                self.assertNotIn("cadence_mode", source)
            elif live:
                self.assertEqual(source["poll_interval_minutes"], 30)
                self.assertEqual(source["cadence_mode"],
                                 "tick-phase")
            self.assertEqual(source["family"], family)
            # Business Insider Atom, Yahoo nexus GraphQL
            # (Jan 2, 2027 wiring, disabled); other outlets RSS.
            self.assertEqual(
                source["kind"],
                "atom" if source["id"] == "business-insider-all"
                else "yahoo-nexus-graphql"
                if source["id"] == "yahoo-finance-headline"
                else "rss")
            self.assertEqual(source["host"], host)
            self.assertEqual(source["feed_url"], url)
            self.assertEqual(feed_url(source), url)
            self.assertEqual(source["reconciliation"],
                             "statistical-only")
            # Nasdaq's terms reading was verified Dec 28,
            # 2026 and stays recorded after its Dec 29
            # removal; every other disabled outlet is still
            # pending verification.
            self.assertEqual(
                source["terms_status"],
                "verified" if live or
                source["id"] == "nasdaq-stocks"
                else "pending-verification")
            self.assertTrue(source["outlet_name"].strip())
            self.assertTrue(source["outlet_url"].startswith("https://"))
        enabled = enabled_sources(self.registry)
        # EDGAR Dec 25 + CNBC/Benzinga Dec 26 + Nasdaq Dec 28
        # + Business Insider Dec 29, shadow-first.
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

    def test_nasdaq_removed_registered_disabled(self):
        # Ben ruling Dec 29, 2026 via Primary (#pipeline
        # ts 1798603696.481699): remove Nasdaq from sources
        # (tarpit from our hosts + canary body-fetch 403s).
        # The entry stays registered disabled for provenance
        # of records already ingested; nothing polls it.
        nasdaq = [s for s in self.outlets
                  if s["id"] == "nasdaq-stocks"]
        self.assertEqual(len(nasdaq), 1)
        self.assertFalse(nasdaq[0]["enabled"])
        self.assertIn("1798603696.481699", nasdaq[0]["notes"])
        self.assertNotIn(
            "nasdaq-stocks",
            [s["id"] for s in enabled_sources(self.registry)])

    def test_cnbc_top_news_added_finance_kept_business_skipped(self):
        # Ben-queued CNBC feed check (Data #pipeline
        # ts 1798581128.078689), probed firsthand Dec 30,
        # 2026: Top News 30 items / 11 dated that day vs
        # Finance 0 that day (newest Dec 29) and Business
        # News 1 that day (oldest Dec 15). Top News is added,
        # Finance kept (family-level record_id dedupes the
        # overlap), Business News deliberately not registered.
        by_id = {s["id"]: s for s in self.outlets}
        self.assertNotIn("cnbc-business-news", by_id)
        top = by_id["cnbc-top-news"]
        finance = by_id["cnbc-finance"]
        self.assertTrue(top["enabled"] and finance["enabled"])
        self.assertEqual(top["family"], finance["family"])
        # Same host, opposite tick-phase offsets: www.cnbc.com
        # is hit at most once per tick window.
        self.assertEqual(top["host"], finance["host"])
        self.assertEqual(
            (finance["phase_offset_minutes"],
             top["phase_offset_minutes"]), (0, 15))
        # Storage is NOT covered by Ben's Dec 29, 2026 ruling
        # (then-current sources + Finnhub/Yahoo): shadow-only
        # until he explicitly accepts this feed.
        self.assertIn("STORAGE NOT COVERED", top["notes"])
        self.assertIn("1798581128.078689", top["notes"])

    def test_bbc_business_enabled_ben_ruling_first_ticks_probe(self):
        # Registered DISABLED Dec 30, 2026 (Ben option (a) via
        # Primary, #pipeline ts 1798644500.087259; neither
        # QA's nor Pipeline's probe route could load a BBC
        # URL, non-evidence about the BBC). ENABLED Jan 1,
        # 2027 on Ben's direct ruling via Primary (#pipeline
        # ts 1798842655.379009): enabled + storage_accepted,
        # q30 tick-phase offset 0 (balances the offset-0 /
        # offset-15 outlet split 4/4), first ticks are the
        # feed/body verification, disable again on
        # bot-wall/robots evidence. terms_status "verified"
        # records Ben's paper/non-commercial reading (the
        # Business Insider pattern), not a firsthand probe:
        # the notes must keep saying UNVERIFIED until the
        # first ticks land, so nobody reads the flip as
        # probe evidence it does not have.
        by_id = {s["id"]: s for s in self.outlets}
        bbc = by_id["bbc-business"]
        self.assertTrue(bbc["enabled"])
        self.assertTrue(bbc["storage_accepted"])
        self.assertEqual(bbc["terms_status"], "verified")
        self.assertEqual(bbc["poll_interval_minutes"], 30)
        self.assertEqual(bbc["cadence_mode"], "tick-phase")
        self.assertEqual(bbc["phase_offset_minutes"], 0)
        self.assertIn("1798644500.087259", bbc["notes"])
        self.assertIn("1798842655.379009", bbc["notes"])
        self.assertIn("UNVERIFIED", bbc["notes"])
        self.assertIn(
            "bbc-business",
            [s["id"] for s in enabled_sources(self.registry)])

    def test_enabling_without_terms_verification_rejected(self):
        # Every outlet, 6a and 6b alike: no terms verification,
        # no polling. Checked per-outlet so a family accidentally
        # left out of OUTLET_FAMILIES cannot slip through.
        for outlet_id in EXPECTED:
            bad = copy.deepcopy(self.registry)
            for source in bad["sources"]:
                if source["id"] == outlet_id:
                    source["enabled"] = True
                    source["terms_status"] = "pending-verification"
            with self.assertRaises(RegistryError, msg=outlet_id):
                validate_registry(bad)

    def test_zacks_not_registered_yahoo_disabled(self):
        # Plan 6b names Zacks, but it has no registrable feed
        # yet (see module docstring); pinning its absence keeps
        # a guessed/dead URL from being added silently. Yahoo
        # registered DISABLED Dec 29, 2026 on the recheck
        # record: enabling it without terms verification is
        # rejected per-outlet above, and its hourly floor is
        # pinned in registry validation.
        ids = [s["id"] for s in self.registry["sources"]]
        families = [s["family"] for s in self.registry["sources"]]
        self.assertNotIn("zacks", families)
        self.assertFalse(any("zacks" in i for i in ids))
        yahoo = [s for s in self.registry["sources"]
                 if s["family"] == "yahoo-finance"]
        self.assertEqual(len(yahoo), 1)
        self.assertFalse(yahoo[0]["enabled"])
        self.assertEqual(yahoo[0]["terms_status"],
                         "pending-verification")
        self.assertEqual(yahoo[0]["poll_interval_minutes"], 60)

    def test_enabling_with_terms_verified_passes(self):
        ok = copy.deepcopy(self.registry)
        for source in ok["sources"]:
            if source["id"] == "cnbc-finance":
                source["enabled"] = True
                source["terms_status"] = "verified"
        validate_registry(ok)  # no raise

    def test_feed_url_host_mismatch_rejected(self):
        bad = copy.deepcopy(self.registry)
        for source in bad["sources"]:
            if source["id"] == "benzinga-top-stories":
                source["feed_url"] = "https://evil.example/feed"
        with self.assertRaises(RegistryError):
            validate_registry(bad)

    def test_non_https_or_credentialed_feed_url_rejected(self):
        for url in ("http://www.benzinga.com/feed",
                    "https://user:pass@www.benzinga.com/feed",
                    "https://www.benzinga.com/feed#frag"):
            bad = copy.deepcopy(self.registry)
            for source in bad["sources"]:
                if source["id"] == "benzinga-top-stories":
                    source["feed_url"] = url
            with self.assertRaises(RegistryError, msg=url):
                validate_registry(bad)

    def test_missing_feed_url_or_outlet_name_rejected(self):
        for field in ("feed_url", "outlet_name", "outlet_url"):
            bad = copy.deepcopy(self.registry)
            for source in bad["sources"]:
                if source["id"] == "marketwatch-top-stories":
                    del source[field]
            with self.assertRaises(RegistryError, msg=field):
                validate_registry(bad)

    def test_outlet_kind_must_be_rss(self):
        bad = copy.deepcopy(self.registry)
        for source in bad["sources"]:
            if source["id"] == "cnbc-finance":
                source["kind"] = "atom"
        with self.assertRaises(RegistryError):
            validate_registry(bad)

    def test_business_insider_kind_must_be_atom(self):
        # The custom/all feed is Atom; an rss flip would
        # dispatch the RSS parser and fail every tick.
        bad = copy.deepcopy(self.registry)
        for source in bad["sources"]:
            if source["id"] == "business-insider-all":
                source["kind"] = "rss"
        with self.assertRaises(RegistryError):
            validate_registry(bad)


    def test_faster_than_approved_cadence_rejected(self):
        for outlet_id, interval in (("cnbc-finance", 15),
                                    ("benzinga-top-stories", 15),
                                    ("marketwatch-top-stories", 30),
                                    ("nasdaq-stocks", 15),
                                    ("business-insider-all", 15),
                                    ("federal-reserve-press-releases",
                                     10),
                                    ("oilprice-main", 15),
                                    ("thestreet-full", 15),
                                    ("zero-hedge-feed", 15),
                                    ("cnbc-top-news", 15),
                                    ("bbc-business", 15)):
            bad = copy.deepcopy(self.registry)
            for source in bad["sources"]:
                if source["id"] == outlet_id:
                    source["poll_interval_minutes"] = interval
            with self.assertRaises(RegistryError, msg=outlet_id):
                validate_registry(bad)

    def test_enabled_slow_outlet_needs_tick_phase(self):
        bad = copy.deepcopy(self.registry)
        for source in bad["sources"]:
            if source["id"] == "cnbc-finance":
                del source["cadence_mode"]
        with self.assertRaises(RegistryError):
            validate_registry(bad)

    def test_tick_phase_interval_must_be_tick_multiple(self):
        for interval in (15, 20, 45.5):
            bad = copy.deepcopy(self.registry)
            for source in bad["sources"]:
                if source["id"] == "cnbc-finance":
                    source["poll_interval_minutes"] = interval
            with self.assertRaises(RegistryError, msg=str(interval)):
                validate_registry(bad)


class OutletParseTestCase(unittest.TestCase):
    def test_fixture_golden(self):
        result = parse_rss(fixture_bytes("outlet-rss.xml"), "cnbc")
        self.assertEqual(len(result.records), 2)
        first, second = result.records
        self.assertEqual(first.source_native_id, "outlet-0001-acme")
        self.assertEqual(first.title,
                         "Acme shares climb after guidance raise")
        # Permalink guid is the identity when that is what feed gives.
        self.assertEqual(second.source_native_id, second.link)
        # Outlet items carry no <source>; provenance is stamped from
        # the registry at run time (see dispatch test), not invented
        # by the parser.
        self.assertEqual(first.source_name, "")
        self.assertEqual(first.body_source, "")
        self.assertEqual(len(result.failures), 1)
        self.assertEqual(result.failures[0]["field"], "link")
        self.assertTrue(result.failures[0]["terminal"])

    def test_benzinga_description_stamped_full_text(self):
        # Ben ruling Dec 27, 2026: Benzinga RSS description is
        # verified full text; stamp it for triage
        # materialization. Other outlets stamp nothing, and a
        # blank Benzinga description claims no body.
        body = ("full text here " * 80).strip().encode()
        assert len(body) >= FEED_BODY_MIN_CHARS
        feed = (b"<rss><channel>"
                b"<item><title>T</title>"
                b"<link>https://www.benzinga.com/x</link>"
                b"<description>" + body + b"</description>"
                b"</item>"
                b"<item><title>T2</title>"
                b"<link>https://www.benzinga.com/y</link>"
                b"<description> </description></item>"
                b"</channel></rss>")
        records = parse_rss(feed, "benzinga").records
        self.assertEqual(records[0].body_source,
                         "benzinga-rss-full-text")
        self.assertEqual(records[1].body_source, "")
        self.assertEqual(
            parse_rss(feed, "cnbc").records[0].body_source, "")

    def test_benzinga_html_description_extracted_to_text(self):
        # Dec 30, 2026 re-verification: the live /feed
        # description is full article HTML (<p>/<h2> markup,
        # ~1.6-10k chars incl. markup on the first five
        # items), not plain text. The record snippet is what
        # triage materializes into bodies/ as text/plain, so
        # markup must be extracted at ingest, the same way
        # the Business Insider Atom content is. A markup-only
        # description extracts to nothing and stamps nothing:
        # no body in the record, no claim. Other outlets'
        # descriptions are untouched (summary-depth, no
        # stamp, hash stability).
        filler = ("Filler sentence for the length floor. "
                  * 30).strip()
        feed = (b"<rss><channel>"
                b"<item><title>T</title>"
                b"<link>https://www.benzinga.com/x</link>"
                b"<description><![CDATA[<p>First para &amp; "
                b"more.</p><h2>Subhead</h2><p>Second para. "
                + filler.encode() +
                b"</p>]]></description></item>"
                b"<item><title>T2</title>"
                b"<link>https://www.benzinga.com/y</link>"
                b"<description><![CDATA[<p> </p>"
                b"<figure><img src=\"x\"/></figure>]]>"
                b"</description></item>"
                b"</channel></rss>")
        records = parse_rss(feed, "benzinga").records
        self.assertEqual(
            records[0].description,
            "First para & more.\n\nSubhead\n\nSecond para. "
            + filler)
        self.assertEqual(records[0].body_source,
                         "benzinga-rss-full-text")
        self.assertEqual(records[1].description, "")
        self.assertEqual(records[1].body_source, "")
        cnbc = parse_rss(feed, "cnbc").records
        self.assertIn("<p>", cnbc[0].description)
        self.assertEqual(cnbc[0].body_source, "")

    def test_zero_hedge_html_description_extracted_and_stamped(self):
        # Dec 30, 2026 probe (Primary's slice of Ben's noon
        # shadow-source target): the FeedBurner feed carries
        # no content:encoded; the description is the full
        # article HTML (4.4-19.5k chars, byline-terminated),
        # guid isPermaLink=false numeric. Same extraction +
        # stamp as Benzinga; markup-only stamps nothing.
        filler = ("Filler sentence for the length floor. "
                  * 30).strip()
        feed = (b"<rss><channel>"
                b"<item><title>T</title>"
                b"<link>https://www.zerohedge.com/markets/x</link>"
                b"<guid isPermaLink=\"false\">1138030 at "
                b"https://www.zerohedge.com</guid>"
                b"<description><![CDATA[<p>Body para. "
                + filler.encode() +
                b"</p><p>Tyler Durden Wed, 12/30/2026 - 04:20"
                b"</p>]]>"
                b"</description></item>"
                b"<item><title>T2</title>"
                b"<link>https://www.zerohedge.com/markets/y</link>"
                b"<description><![CDATA[<p> </p>]]>"
                b"</description></item>"
                b"</channel></rss>")
        records = parse_rss(feed, "zero-hedge").records
        self.assertEqual(
            records[0].description,
            "Body para. " + filler
            + "\n\nTyler Durden Wed, 12/30/2026 - 04:20")
        self.assertEqual(records[0].body_source,
                         "zero-hedge-rss-full-text")
        self.assertEqual(records[1].description, "")
        self.assertEqual(records[1].body_source, "")

    def test_teaser_length_description_stamps_nothing(self):
        # Data nit on #380: the full-text stamp skips the
        # publisher fetch, so a teaser-length description must
        # not claim a body on presence alone. The text stays as
        # the record snippet; only the stamp is withheld, so
        # triage fetches the publisher (counted if that fails).
        # Boundary: exactly FEED_BODY_MIN_CHARS stamps, one
        # char under does not. Same floor on the shared Zero
        # Hedge stamp path.
        teaser = ("Acme shares rose after earnings. "
                  "Read more on Benzinga Pro.")
        at_floor = "x" * FEED_BODY_MIN_CHARS
        under_floor = "x" * (FEED_BODY_MIN_CHARS - 1)
        feed = (b"<rss><channel>"
                b"<item><title>T</title>"
                b"<link>https://www.benzinga.com/x</link>"
                b"<description><![CDATA[<p>"
                + teaser.encode() +
                b"</p>]]></description></item>"
                b"<item><title>T2</title>"
                b"<link>https://www.benzinga.com/y</link>"
                b"<description>" + at_floor.encode() +
                b"</description></item>"
                b"<item><title>T3</title>"
                b"<link>https://www.benzinga.com/z</link>"
                b"<description>" + under_floor.encode() +
                b"</description></item>"
                b"</channel></rss>")
        records = parse_rss(feed, "benzinga").records
        self.assertEqual(records[0].description, teaser)
        self.assertEqual(records[0].body_source, "")
        self.assertEqual(records[1].body_source,
                         "benzinga-rss-full-text")
        self.assertEqual(records[2].body_source, "")
        zh = parse_rss(feed, "zero-hedge").records
        self.assertEqual(zh[0].body_source, "")
        self.assertEqual(zh[1].body_source,
                         "zero-hedge-rss-full-text")

    def test_html_to_text_separates_table_cells(self):
        # Data nit on #380: td/th were not block tags, so a
        # label/value row concatenated ("Revenue$1.2B") in
        # extracted feed bodies.
        markup = ("<p>Intro.</p><table>"
                  "<tr><th>Metric</th><th>Value</th></tr>"
                  "<tr><td>Revenue</td><td>$1.2B</td></tr>"
                  "<tr><td>EPS</td><td>$0.42</td></tr>"
                  "</table><p>Outro.</p>")
        self.assertEqual(
            html_to_text(markup),
            "Intro.\n\nMetric\n\nValue\n\nRevenue\n\n$1.2B"
            "\n\nEPS\n\n$0.42\n\nOutro.")


class _FixtureTransport:
    def __init__(self, body):
        self.body = body
        self.urls = []

    def get(self, url, headers, timeout):
        self.urls.append(url)
        return 200, {}, self.body


class OutletRunDispatchTestCase(unittest.TestCase):
    def test_run_dispatches_outlet_rss_dry_run(self):
        registry = copy.deepcopy(load_registry())
        for source in registry["sources"]:
            source["enabled"] = source["id"] == "cnbc-finance"
            if source["id"] == "cnbc-finance":
                source["terms_status"] = "verified"
        validate_registry(registry)
        transport = _FixtureTransport(fixture_bytes("outlet-rss.xml"))
        report = run_ingest(
            registry=registry, transport=transport,
            now=datetime(2026, 12, 26, 12, 0,
                         tzinfo=timezone.utc),
            sleep=lambda _s: None)
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(report["writes_attempted"], 0)
        self.assertEqual(report["sources"][0]["source"],
                         "cnbc-finance")
        self.assertEqual(report["sources"][0]["records"], 2)
        self.assertEqual(transport.urls, [EXPECTED["cnbc-finance"][2]])
        self.assertEqual(report["manifest"]["sources"][0]["family"],
                         "cnbc")
        # No feed-body stamp on this family, so no counter:
        # the keys exist only where the stamp can be withheld.
        self.assertNotIn("feed_body_stamped",
                         report["sources"][0])
        self.assertNotIn("feed_body_unstamped",
                         report["sources"][0])

    def test_registry_outlet_identity_stamped_when_no_source_element(self):
        entry = [s for s in load_registry()["sources"]
                 if s["id"] == "cnbc-finance"][0]
        parsed = parse_rss(fixture_bytes("outlet-rss.xml"), "cnbc")
        stamp_outlet_provenance(parsed.records, entry)
        for record in parsed.records:
            self.assertEqual(record.source_name, entry["outlet_name"])
            self.assertEqual(record.source_url, entry["outlet_url"])
        # An item-level <source> (Google News shape) is never
        # overwritten by a registry fallback.
        parsed.records[0].source_name = "Item Outlet"
        stamp_outlet_provenance(parsed.records, entry)
        self.assertEqual(parsed.records[0].source_name, "Item Outlet")
        # Entries without outlet identity (Google News) stamp nothing.
        google = enabled_sources(load_registry())[0]
        parsed.records[1].source_name = ""
        stamp_outlet_provenance(parsed.records, google)
        self.assertEqual(parsed.records[1].source_name, "")


# Synthetic Atom in the live-probed Business Insider shape
# (Dec 29, 2026: entry title/id/link href/published/summary
# type=text/content type=html; content invented, never captured).
# The full-text entry is padded past FEED_BODY_MIN_CHARS, the
# length floor its stamp now requires (Data nit on #389).
_BI_FILLER = ("Filler sentence for the length floor. "
              * 30).strip()
BI_ATOM = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
<title>All Content from Business Insider</title>
<id>https://www.businessinsider.com</id>
<entry>
<title>Acme beats &amp; raises</title>
<updated>2026-12-29T17:04:18Z</updated>
<id>https://www.businessinsider.com/acme-beats-2026-12</id>
<content type="html">&lt;figure&gt;&lt;img src="x"&gt;
&lt;figcaption&gt;caption not body&lt;/figcaption&gt;&lt;/figure&gt;
&lt;p&gt;First &amp;amp; foremost.&lt;/p&gt;&lt;p&gt;Second para.&lt;/p&gt;
&lt;p&gt;__BI_FILLER__&lt;/p&gt;
&lt;script&gt;var x=1;&lt;/script&gt;</content>
<published>2026-12-29T17:04:18Z</published>
<summary type="text">One-line summary.</summary>
<link rel="self" href="https://feeds.businessinsider.com/self"/>
<link href="https://www.businessinsider.com/acme-beats-2026-12"/>
</entry>
<entry>
<title>Summary only</title>
<id>https://www.businessinsider.com/summary-only-2026-12</id>
<published>2026-12-29T16:00:00Z</published>
<summary type="text">Just the summary.</summary>
<link href="https://www.businessinsider.com/summary-only-2026-12"/>
</entry>
<entry>
<title>No link entry</title>
<id>https://www.businessinsider.com/no-link</id>
</entry>
</feed>""".replace(b"__BI_FILLER__", _BI_FILLER.encode())


class BusinessInsiderAtomParseTestCase(unittest.TestCase):
    def test_full_text_content_extracted_and_stamped(self):
        result = parse_outlet_atom(BI_ATOM, "business-insider")
        self.assertEqual(len(result.records), 2)
        first = result.records[0]
        self.assertEqual(first.title, "Acme beats & raises")
        self.assertEqual(
            first.link,
            "https://www.businessinsider.com/acme-beats-2026-12")
        self.assertEqual(first.source_native_id, first.link)
        self.assertEqual(first.pub_date_raw,
                         "2026-12-29T17:04:18Z")
        # Figure caption and script are not body; entities decode.
        self.assertEqual(first.description,
                         "First & foremost.\n\nSecond para.\n\n"
                         + _BI_FILLER)
        self.assertEqual(first.body_source,
                         "business-insider-atom-full-text")
        # No content: summary fallback stamps nothing.
        second = result.records[1]
        self.assertEqual(second.description, "Just the summary.")
        self.assertEqual(second.body_source, "")
        # Missing link is a counted terminal failure, not a drop.
        self.assertEqual(len(result.failures), 1)
        self.assertEqual(result.failures[0]["field"], "link")
        self.assertTrue(result.failures[0]["terminal"])

    def test_teaser_length_content_stamps_nothing(self):
        # Data nit on #389: the Atom stamp skips the publisher
        # fetch, so teaser-length <content> must not claim a
        # body on presence alone -- same FEED_BODY_MIN_CHARS
        # floor as Benzinga/Zero Hedge. The text stays as the
        # record snippet; only the stamp is withheld. Boundary:
        # exactly FEED_BODY_MIN_CHARS stamps, one char under
        # does not.
        teaser = ("Acme shares rose after earnings. "
                  "Read more on Business Insider.")
        at_floor = "x" * FEED_BODY_MIN_CHARS
        under_floor = "x" * (FEED_BODY_MIN_CHARS - 1)
        feed = (
            b'<feed xmlns="http://www.w3.org/2005/Atom">'
            b"<entry><title>T</title>"
            b"<id>https://www.businessinsider.com/t</id>"
            b'<link href="https://www.businessinsider.com/t"/>'
            b'<content type="html">&lt;p&gt;'
            + teaser.encode()
            + b"&lt;/p&gt;</content>"
            b"<summary type=\"text\">Summary.</summary></entry>"
            b"<entry><title>T2</title>"
            b"<id>https://www.businessinsider.com/u</id>"
            b'<link href="https://www.businessinsider.com/u"/>'
            b'<content type="html">'
            + at_floor.encode()
            + b"</content></entry>"
            b"<entry><title>T3</title>"
            b"<id>https://www.businessinsider.com/v</id>"
            b'<link href="https://www.businessinsider.com/v"/>'
            b'<content type="html">'
            + under_floor.encode()
            + b"</content></entry></feed>")
        records = parse_outlet_atom(
            feed, "business-insider").records
        self.assertEqual(records[0].description, teaser)
        self.assertEqual(records[0].body_source, "")
        self.assertEqual(records[1].body_source,
                         "business-insider-atom-full-text")
        self.assertEqual(records[2].body_source, "")

    def test_atom_stamp_derives_from_feed_body_families(self):
        # Data nit on #392: the Atom stamp hardcoded the
        # business-insider literal, so the shared-tuple claim
        # overclaimed for Atom -- a rename in
        # FEED_BODY_FAMILIES would have moved the counter but
        # not the stamp. The Atom set is now derived (feed-
        # body families outside the RSS pair) and the stamp
        # string is built from the family name. Pin both:
        # the derived contents, and that patching the derived
        # set moves the stamp (the old literal stamps nothing
        # once it leaves the set).
        self.assertEqual(FEED_BODY_ATOM_FAMILIES,
                         ("business-insider",))
        self.assertEqual(
            FEED_BODY_ATOM_FAMILIES,
            tuple(family for family in FEED_BODY_FAMILIES
                  if family not in FEED_BODY_RSS_FAMILIES))
        with mock.patch.object(rss_module,
                               "FEED_BODY_ATOM_FAMILIES",
                               ("renamed-insider",)):
            renamed = parse_outlet_atom(
                BI_ATOM, "renamed-insider").records
            self.assertEqual(
                renamed[0].body_source,
                "renamed-insider-atom-full-text")
            stale = parse_outlet_atom(
                BI_ATOM, "business-insider").records
            self.assertEqual(stale[0].body_source, "")

    def test_rss_root_rejected(self):
        with self.assertRaises(FeedParseError):
            parse_outlet_atom(b"<rss><channel/></rss>",
                              "business-insider")

    def test_run_dispatches_business_insider_atom_dry_run(self):
        registry = copy.deepcopy(load_registry())
        for source in registry["sources"]:
            source["enabled"] = \
                source["id"] == "business-insider-all"
        validate_registry(registry)
        transport = _FixtureTransport(BI_ATOM)
        report = run_ingest(
            registry=registry, transport=transport,
            now=datetime(2026, 12, 29, 19, 15,
                         tzinfo=timezone.utc),
            sleep=lambda _s: None)
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(report["writes_attempted"], 0)
        self.assertEqual(report["sources"][0]["source"],
                         "business-insider-all")
        self.assertEqual(report["sources"][0]["records"], 2)
        self.assertEqual(transport.urls,
                         [EXPECTED["business-insider-all"][2]])
        self.assertEqual(
            report["manifest"]["sources"][0]["family"],
            "business-insider")
        # Shadow unstamped-rate counter (Data nit on #389):
        # one stamped full-text entry, one unstamped
        # summary-fallback entry, over parsed records.
        self.assertEqual(
            report["sources"][0]["feed_body_stamped"], 1)
        self.assertEqual(
            report["sources"][0]["feed_body_unstamped"], 1)


    def test_feed_body_counter_keys_pinned_per_family(self):
        # Data nit on #390: only the Business Insider counter
        # path was dispatch-pinned, so a family rename could
        # silently drop the Benzinga/Zero Hedge counter. The
        # stamp set and the counter set are now the one shared
        # FEED_BODY_FAMILIES tuple; pin its contents and the
        # counter keys in a dispatch for each RSS family (the
        # BI dispatch above pins the Atom family).
        self.assertEqual(
            FEED_BODY_FAMILIES,
            ("benzinga", "zero-hedge", "thestreet",
             "business-insider"))
        long_text = "Full article text. " * 80
        feed = (
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b"<rss version=\"2.0\"><channel><title>F</title>"
            b"<item><title>Long</title>"
            b"<link>https://example.com/long</link>"
            b"<guid>long</guid><description>"
            + long_text.encode()
            + b"</description></item>"
            b"<item><title>Teaser</title>"
            b"<link>https://example.com/teaser</link>"
            b"<guid>teaser</guid>"
            b"<description>Short teaser.</description></item>"
            b"</channel></rss>")
        for source_id, minute in (("benzinga-top-stories", 0),
                                  ("zero-hedge-feed", 15)):
            with self.subTest(source=source_id):
                registry = copy.deepcopy(load_registry())
                for source in registry["sources"]:
                    source["enabled"] = source["id"] == source_id
                validate_registry(registry)
                transport = _FixtureTransport(feed)
                report = run_ingest(
                    registry=registry, transport=transport,
                    now=datetime(2026, 12, 30, 12, minute,
                                 tzinfo=timezone.utc),
                    sleep=lambda _s: None)
                self.assertEqual(report["outcome"], "success")
                entry = report["sources"][0]
                self.assertEqual(entry["source"], source_id)
                self.assertEqual(entry["records"], 2)
                self.assertEqual(entry["feed_body_stamped"], 1)
                self.assertEqual(entry["feed_body_unstamped"], 1)

# Synthetic RSS in the live-probed Federal Reserve shape
# (Dec 29, 2026: BOM, CDATA title/link/guid/description,
# description repeating the title, category, GMT pubDate;
# content invented, never captured).
FED_RSS = b"""\xef\xbb\xbf<?xml version="1.0" encoding="utf-8" ?>
<rss version="2.0">
    <channel>
        <title>FRB: Press Release - All Releases</title>
        <link><![CDATA[https://www.federalreserve.gov/feeds/feeds.htm]]></link>
        <description><![CDATA[All recent press releases]]></description>
        <language>en</language>
        <item>
            <title>Federal Reserve issues FOMC statement</title>
            <link><![CDATA[https://www.federalreserve.gov/newsevents/pressreleases/monetary20261229a.htm]]></link>
            <guid><![CDATA[https://www.federalreserve.gov/newsevents/pressreleases/monetary20261229a.htm]]></guid>
            <description><![CDATA[Federal Reserve issues FOMC statement]]></description>
            <category>Monetary Policy</category>
            <pubDate><![CDATA[Tue, 29 Dec 2026 19:00:00 GMT]]></pubDate>
        </item>
        <item>
            <title>Board issues enforcement action with Example Bank</title>
            <link><![CDATA[https://www.federalreserve.gov/newsevents/pressreleases/enforcement20261229a.htm]]></link>
            <guid><![CDATA[https://www.federalreserve.gov/newsevents/pressreleases/enforcement20261229a.htm]]></guid>
            <description><![CDATA[Board issues enforcement action with Example Bank]]></description>
            <category>Enforcement Actions</category>
            <pubDate><![CDATA[Tue, 29 Dec 2026 16:00:00 GMT]]></pubDate>
        </item>
        <item>
            <title>No link release</title>
            <guid><![CDATA[https://www.federalreserve.gov/newsevents/pressreleases/other20261229a.htm]]></guid>
        </item>
    </channel>
</rss>"""


class FederalReserveParseTestCase(unittest.TestCase):
    def test_probed_shape_parses_no_body_claim(self):
        result = parse_rss(FED_RSS, "federal-reserve")
        self.assertEqual(len(result.records), 2)
        first = result.records[0]
        self.assertEqual(first.title,
                         "Federal Reserve issues FOMC statement")
        self.assertEqual(first.source_native_id, first.link)
        self.assertEqual(first.pub_date_raw,
                         "Tue, 29 Dec 2026 19:00:00 GMT")
        # Description repeats the title: no summary, no body
        # in the feed, so nothing is stamped and triage
        # scrapes the article like any other outlet.
        self.assertEqual(first.description, first.title)
        self.assertEqual(first.body_source, "")
        self.assertEqual(first.source_name, "")
        # Missing link is a counted terminal failure.
        self.assertEqual(len(result.failures), 1)
        self.assertEqual(result.failures[0]["field"], "link")
        self.assertTrue(result.failures[0]["terminal"])

    def test_run_dispatches_federal_reserve_dry_run(self):
        registry = copy.deepcopy(load_registry())
        for source in registry["sources"]:
            source["enabled"] = \
                source["id"] == "federal-reserve-press-releases"
        validate_registry(registry)
        transport = _FixtureTransport(FED_RSS)
        report = run_ingest(
            registry=registry, transport=transport,
            now=datetime(2026, 12, 29, 19, 15,
                         tzinfo=timezone.utc),
            sleep=lambda _s: None)
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(report["writes_attempted"], 0)
        self.assertEqual(report["sources"][0]["source"],
                         "federal-reserve-press-releases")
        self.assertEqual(report["sources"][0]["records"], 2)
        self.assertEqual(
            transport.urls,
            [EXPECTED["federal-reserve-press-releases"][2]])
        self.assertEqual(
            report["manifest"]["sources"][0]["family"],
            "federal-reserve")


# Synthetic RSS in the live-probed OilPrice shape (Dec 29, 2026:
# item title/link/guid isPermaLink=false in the oilprice-news-<n>
# and oilprice-article-<n> classes, ~550-char summary description,
# pubDate with a -0600 offset, lastmod and dc:creator present;
# content invented, never captured).
OILPRICE_RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"
 xmlns:atom="http://www.w3.org/2005/Atom"
 xmlns:dc="http://purl.org/dc/elements/1.1/">
  <channel>
    <title>Oilprice.com</title>
    <link>https://oilprice.com/rss/main</link>
    <description>The latest news and headlines</description>
    <item>
      <title>Crude slips as inventories build</title>
      <link>https://oilprice.com/Latest-Energy-News/World-News/Crude-Slips.html</link>
      <guid isPermaLink="false">oilprice-news-100</guid>
      <description>Invented summary of the crude move, long enough to read as a summary and not a body.</description>
      <pubDate>Tue, 29 Dec 2026 18:00:00 -0600</pubDate>
      <lastmod>Tue, 29 Dec 2026 18:07:37 -0600</lastmod>
      <dc:creator>Invented Author</dc:creator>
    </item>
    <item>
      <title>Pipeline talks resume</title>
      <link>https://oilprice.com/Geopolitics/International/Pipeline-Talks.html</link>
      <guid isPermaLink="false">oilprice-article-100</guid>
      <description>Invented summary of the pipeline talks.</description>
      <pubDate>Tue, 29 Dec 2026 17:00:00 -0600</pubDate>
      <dc:creator>Invented Author</dc:creator>
    </item>
    <item>
      <title>No link item</title>
      <guid isPermaLink="false">oilprice-news-99</guid>
    </item>
  </channel>
</rss>"""


class OilPriceParseTestCase(unittest.TestCase):
    def test_probed_shape_parses_no_body_claim(self):
        result = parse_rss(OILPRICE_RSS, "oilprice")
        self.assertEqual(len(result.records), 2)
        first, second = result.records
        # The two guid classes stay distinct identities even
        # when the numeric suffix repeats across them.
        self.assertEqual(first.source_native_id,
                         "oilprice-news-100")
        self.assertEqual(second.source_native_id,
                         "oilprice-article-100")
        self.assertEqual(first.pub_date_raw,
                         "Tue, 29 Dec 2026 18:00:00 -0600")
        # Description is a summary, not full text: nothing is
        # stamped and triage scrapes the article like any
        # other outlet.
        self.assertTrue(first.description.startswith(
            "Invented summary"))
        self.assertEqual(first.body_source, "")
        self.assertEqual(first.source_name, "")
        # Missing link is a counted terminal failure.
        self.assertEqual(len(result.failures), 1)
        self.assertEqual(result.failures[0]["field"], "link")
        self.assertTrue(result.failures[0]["terminal"])

    def test_run_dispatches_oilprice_dry_run(self):
        registry = copy.deepcopy(load_registry())
        for source in registry["sources"]:
            source["enabled"] = source["id"] == "oilprice-main"
        validate_registry(registry)
        transport = _FixtureTransport(OILPRICE_RSS)
        report = run_ingest(
            registry=registry, transport=transport,
            now=datetime(2026, 12, 30, 0, 15,
                         tzinfo=timezone.utc),
            sleep=lambda _s: None)
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(report["writes_attempted"], 0)
        self.assertEqual(report["sources"][0]["source"],
                         "oilprice-main")
        self.assertEqual(report["sources"][0]["records"], 2)
        self.assertEqual(transport.urls,
                         [EXPECTED["oilprice-main"][2]])
        self.assertEqual(
            report["manifest"]["sources"][0]["family"],
            "oilprice")


# Synthetic RSS in the live-probed TheStreet shape (Dec 30, 2026,
# re-read Jan 1, 2027: item title/link/guid isPermaLink=false
# UUID, ~40-160 char one-sentence description, pubDate RFC 822
# GMT, dc:creator and category present, content:encoded CDATA
# HTML carrying the full article; content invented, never
# captured). First item's encoded body clears
# FEED_BODY_MIN_CHARS extracted; second item's is teaser-length.
_THESTREET_ENCODED = (
    "<p>Invented full body sentence for the feed-body test, "
    "with enough detail to read as an article paragraph.</p>"
    * 20).encode()
THESTREET_RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"
 xmlns:content="http://purl.org/rss/1.0/modules/content/"
 xmlns:dc="http://purl.org/dc/elements/1.1/">
  <channel>
    <title>TST (Full) - (Official Feed)</title>
    <link>https://www.thestreet.com/</link>
    <item>
      <title>Stocks steady ahead of the open</title>
      <link>https://www.thestreet.com/stocks/steady-open</link>
      <guid isPermaLink="false">11111111-2222-4333-8444-555555555555</guid>
      <description>Invented one-sentence summary of the move.</description>
      <pubDate>Wed, 30 Dec 2026 06:00:00 GMT</pubDate>
      <dc:creator>Invented Author</dc:creator>
      <category>Stocks</category>
      <content:encoded><![CDATA[""" + _THESTREET_ENCODED + b"""]]></content:encoded>
    </item>
    <item>
      <title>Retail deal roundup</title>
      <link>https://www.thestreet.com/retail/deal-roundup</link>
      <guid isPermaLink="false">aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee</guid>
      <description>Invented deals summary.</description>
      <pubDate>Wed, 30 Dec 2026 05:00:00 GMT</pubDate>
      <dc:creator>Invented Author</dc:creator>
      <category>Retail</category>
      <content:encoded><![CDATA[<p>Invented teaser only.</p>]]></content:encoded>
    </item>
    <item>
      <title>No link item</title>
      <guid isPermaLink="false">99999999-8888-4777-8666-555555555555</guid>
    </item>
  </channel>
</rss>"""


class TheStreetParseTestCase(unittest.TestCase):
    def test_encoded_body_stamps_summary_does_not(self):
        result = parse_rss(THESTREET_RSS, "thestreet")
        self.assertEqual(len(result.records), 2)
        first, second = result.records
        # UUID guids are the identity, not the article URL.
        self.assertEqual(
            first.source_native_id,
            "11111111-2222-4333-8444-555555555555")
        self.assertEqual(first.pub_date_raw,
                         "Wed, 30 Dec 2026 06:00:00 GMT")
        # Jan 1, 2027 urgent slice: content:encoded is the
        # body, extracted to text and stamped so triage
        # materializes it instead of scraping thestreet.com
        # (DataDome 403 from Actions IPs). The one-sentence
        # description is replaced, not kept as the snippet.
        self.assertEqual(first.body_source,
                         "thestreet-rss-full-text")
        self.assertIn("Invented full body sentence",
                      first.description)
        self.assertNotIn("one-sentence summary",
                         first.description)
        self.assertNotIn("<p>", first.description)
        self.assertGreaterEqual(len(first.description),
                                FEED_BODY_MIN_CHARS)
        # Teaser-length encoded content stamps nothing and
        # the summary stays the snippet: no body claim on
        # presence alone (same floor as Benzinga).
        self.assertEqual(second.body_source, "")
        self.assertEqual(second.description,
                         "Invented deals summary.")
        self.assertEqual(first.source_name, "")
        self.assertEqual(len(result.failures), 1)
        self.assertEqual(result.failures[0]["field"], "link")
        self.assertTrue(result.failures[0]["terminal"])

    def test_encoded_body_floor_boundary(self):
        # Exactly FEED_BODY_MIN_CHARS extracted stamps, one
        # char under does not and keeps the summary.
        def feed(encoded):
            return (
                b'<?xml version="1.0" encoding="UTF-8"?>'
                b'<rss version="2.0" xmlns:content='
                b'"http://purl.org/rss/1.0/modules/content/">'
                b"<channel><title>F</title><item><title>T</title>"
                b"<link>https://www.thestreet.com/x</link>"
                b"<description>Summary.</description>"
                b"<content:encoded><![CDATA[<p>"
                + encoded.encode()
                + b"</p>]]></content:encoded>"
                b"</item></channel></rss>")
        at_floor = parse_rss(
            feed("x" * FEED_BODY_MIN_CHARS),
            "thestreet").records[0]
        self.assertEqual(at_floor.body_source,
                         "thestreet-rss-full-text")
        under = parse_rss(
            feed("x" * (FEED_BODY_MIN_CHARS - 1)),
            "thestreet").records[0]
        self.assertEqual(under.body_source, "")
        self.assertEqual(under.description, "Summary.")
        # Another family never stamps from encoded content.
        other = parse_rss(THESTREET_RSS, "cnbc").records[0]
        self.assertEqual(other.body_source, "")
        self.assertTrue(other.description.startswith(
            "Invented one-sentence"))

    def test_run_dispatches_thestreet_dry_run(self):
        registry = copy.deepcopy(load_registry())
        for source in registry["sources"]:
            source["enabled"] = source["id"] == "thestreet-full"
        validate_registry(registry)
        transport = _FixtureTransport(THESTREET_RSS)
        report = run_ingest(
            registry=registry, transport=transport,
            now=datetime(2026, 12, 30, 8, 0,
                         tzinfo=timezone.utc),
            sleep=lambda _s: None)
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(report["writes_attempted"], 0)
        self.assertEqual(report["sources"][0]["source"],
                         "thestreet-full")
        self.assertEqual(report["sources"][0]["records"], 2)
        self.assertEqual(transport.urls,
                         [EXPECTED["thestreet-full"][2]])
        self.assertEqual(
            report["manifest"]["sources"][0]["family"],
            "thestreet")
        # Feed-body counter covers thestreet now that it is
        # in FEED_BODY_FAMILIES: one stamped encoded body,
        # one unstamped teaser, over parsed records.
        self.assertEqual(
            report["sources"][0]["feed_body_stamped"], 1)
        self.assertEqual(
            report["sources"][0]["feed_body_unstamped"], 1)


if __name__ == "__main__":
    unittest.main()
