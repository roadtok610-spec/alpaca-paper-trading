"""Dispatch-only press-release wire probe (Ben Jan 1, 2027 via
Primary #pipeline ts 1798864177.106869; Primary scoping
ts 1798866425.795949).

GlobeNewswire and PR Newswire were ranked the two viable
press-release wires by the Jan 1 probe report, but that read
went through a crawler fetch, which does not prove the
pipeline bot User-Agent from GitHub Actions gets the same
response, and the raw XML element names were never confirmed.
Data review (ts 1798865247.861649) and QA second-check
(ts 1798865901.900549) both put bot-UA-from-Actions + raw XML
first, before weekday volume and before any Ben storage ask.
This probe is that step: dispatch-only, hardcoded URLs (no
inputs -- an input would make it a general fetcher), ingest
User-Agent via fetcher's NoFollowTransport (DNS-pinned,
size-capped), no secrets, writes_attempted 0 by construction.

Per wire it fetches exactly three things: robots.txt, the
public RSS feed, and -- only when the feed's first item link
stays on the wire's own host under its article path prefix --
that one article, so body access is measured with the same
extractor the scraper uses. Every fetch after robots.txt is
gated on the robots verdict the probe just computed (Data
BLOCK, PR #430 review): a disallowed feed path, a bot-wall
or unavailable robots fetch, or a crawl-delay above the
scraper's 60s cap skips the fetch by name instead of
fetching the disallowed thing anyway; a 404 robots file
fetches, and each redirect hop is re-checked against the
rules. Redirects are followed a bounded
number of hops only while each hop stays https on the same
host; anything else is reported, not chased. The report
carries status/content-type/bytes/sha256 per fetch, the
robots verdict for the feed path and the article prefix
(scraper's own parser), and the feed's raw-XML shape: item
count, element inventory with namespaces, per-item element
presence, description / content:encoded length stats, guid
presence and uniqueness, pubDate span, category counts, and
link hosts. It stores no item text and no article body --
lengths, hashes and counts only, plus the channel title,
category names, and a bounded excerpt only on non-200
fetches -- because no wire is cleared for
body storage (two-tier Ben ruling still owed: headline/
excerpt metadata vs full body). QA second-checks the
dispatch report; nothing here registers or enables a source.
"""
import argparse
import collections
import hashlib
import json
import statistics
import time
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import timezone
from email.utils import parsedate_to_datetime

from .fetcher import FetchError, NoFollowTransport
from .scraper import (
    MAX_CRAWL_DELAY_SECONDS, USER_AGENT, extract_body,
    parse_robots)

WIRES = (
    {
        "wire": "globenewswire",
        "host": "www.globenewswire.com",
        "robots_url": "https://www.globenewswire.com/robots.txt",
        "feed_url": (
            "https://www.globenewswire.com/RssFeed/orgclass/1"
            "/feedTitle/GlobeNewswire%20-%20News%20About"
            "%20Public%20Companies"),
        "article_prefix": "/news-release/",
    },
    {
        "wire": "prnewswire",
        "host": "www.prnewswire.com",
        "robots_url": "https://www.prnewswire.com/robots.txt",
        "feed_url": (
            "https://www.prnewswire.com/rss"
            "/news-releases-list.rss"),
        "article_prefix": "/news-releases/",
    },
)
MAX_FEED_BYTES = 1048576
MAX_ROBOTS_BYTES = 262144
MAX_ARTICLE_BYTES = 2097152
TIMEOUT_SECONDS = 15
MAX_REDIRECTS = 3
BODY_EXCERPT_CHARS = 1000


def _fetch(url, max_bytes):
    transport = NoFollowTransport(max_bytes=max_bytes)
    return transport.get(
        url, {"User-Agent": USER_AGENT}, TIMEOUT_SECONDS)


def _same_host_refusal(url, host):
    try:
        parts = urllib.parse.urlparse(url)
        port = parts.port
    except ValueError:
        return "malformed_url"
    if parts.scheme != "https":
        return "not_https"
    if parts.username or parts.password:
        return "userinfo"
    if port is not None and port != 443:
        return "non_default_port"
    if (parts.hostname or "").lower() != host:
        return "out_of_scope_host"
    return None


def fetch_bounded(url, host, max_bytes, fetch=_fetch,
                  allowed=None):
    """One bounded fetch: same-host https redirects followed
    (chain printed), everything else reported. ``allowed``,
    when given, is a callable returning a refusal reason (or
    None) for a URL; it is checked before the first fetch
    and again before every redirect hop, so a hop the robots
    rules disallow is reported, never requested. Returns a
    report dict; body rides under "_body" for the caller and
    is stripped before the report is emitted."""
    report = {
        "url": url,
        "http_status": None,
        "content_type": None,
        "final_url": None,
        "redirect_chain": [],
        "redirect_refusal": None,
        "refused_url": None,
        "body_bytes": 0,
        "body_sha256": None,
        "body_excerpt": None,
        "transport_error": None,
        "transport_reason": None,
        "skipped": False,
        "skip_reason": None,
        "fetch_refusal": None,
        "_body": b"",
    }
    if allowed is not None:
        refusal = allowed(url)
        if refusal is not None:
            report["fetch_refusal"] = refusal
            report["refused_url"] = url
            report["final_url"] = url
            return report
    current, hops = url, 0
    while True:
        try:
            status, headers, body = fetch(current, max_bytes)
        except (FetchError, OSError, ValueError) as exc:
            report["final_url"] = current
            report["transport_error"] = "%s: %s" % (
                type(exc).__name__, str(exc)[:300])
            report["transport_reason"] = getattr(
                exc, "reason", None)
            return report
        lowered = {str(k).lower(): v
                   for k, v in (headers or {}).items()}
        location = lowered.get("location")
        report["redirect_chain"].append({
            "url": current, "status": status,
            "location": location})
        if not 300 <= status < 400:
            break
        if not location:
            report["redirect_refusal"] = "missing_location"
            break
        if hops >= MAX_REDIRECTS:
            report["redirect_refusal"] = "too_many_redirects"
            break
        target = urllib.parse.urljoin(current, location)
        refusal = _same_host_refusal(target, host)
        if refusal is not None:
            report["redirect_refusal"] = refusal
            report["refused_url"] = target
            break
        if allowed is not None:
            refusal = allowed(target)
            if refusal is not None:
                report["redirect_refusal"] = refusal
                report["refused_url"] = target
                break
        current, hops = target, hops + 1
    report["http_status"] = status
    report["content_type"] = lowered.get("content-type")
    report["final_url"] = current
    report["body_bytes"] = len(body)
    report["body_sha256"] = hashlib.sha256(body).hexdigest()
    if status != 200:
        report["body_excerpt"] = body.decode(
            "utf-8", "replace")[:BODY_EXCERPT_CHARS]
    report["_body"] = body
    return report


def _split_tag(tag):
    if tag.startswith("{"):
        namespace, _, local = tag[1:].partition("}")
        return namespace, local
    return None, tag


def _length_stats(lengths):
    if not lengths:
        return None
    return {
        "count": len(lengths),
        "min": min(lengths),
        "median": statistics.median(lengths),
        "max": max(lengths),
    }


def feed_shape(body):
    """Raw-XML shape of one RSS feed body. Counts, element
    names and lengths only -- no item text is retained."""
    shape = {
        "parse_error": None,
        "channel_title": None,
        "item_count": 0,
        "element_inventory": {},
        "item_element_presence": {},
        "description_chars": None,
        "content_encoded_chars": None,
        "guid_present": 0,
        "guid_unique": 0,
        "pubdate_parseable": 0,
        "pubdate_newest": None,
        "pubdate_oldest": None,
        "category_counts": {},
        "link_hosts": {},
        "first_item_link": None,
    }
    try:
        root = ET.fromstring(body)
    except ET.ParseError as exc:
        shape["parse_error"] = str(exc)[:300]
        return shape
    inventory = collections.Counter()
    for element in root.iter():
        namespace, local = _split_tag(element.tag)
        inventory["{%s}%s" % (namespace, local)
                  if namespace else local] += 1
    shape["element_inventory"] = dict(sorted(inventory.items()))
    channel = root.find("channel")
    if channel is None:
        shape["parse_error"] = "no channel element"
        return shape
    title = channel.findtext("title")
    shape["channel_title"] = title.strip() if title else None
    items = channel.findall("item")
    shape["item_count"] = len(items)
    presence = collections.Counter()
    description_lengths, encoded_lengths = [], []
    guids, pubdates = [], []
    categories, link_hosts = collections.Counter(), \
        collections.Counter()
    for item in items:
        seen = set()
        for child in item:
            namespace, local = _split_tag(child.tag)
            name = ("{%s}%s" % (namespace, local)
                    if namespace else local)
            if name not in seen:
                presence[name] += 1
                seen.add(name)
            text = (child.text or "").strip()
            if local == "description" and not namespace:
                # Full element text, nested markup included:
                # child.text alone undercounts a description
                # whose words sit inside <b>/<a> children.
                description_lengths.append(len(
                    "".join(child.itertext()).strip()))
            elif local == "encoded" and namespace and \
                    "content" in namespace:
                encoded_lengths.append(len(
                    "".join(child.itertext()).strip()))
            elif local == "guid" and text:
                guids.append(text)
            elif local == "pubDate" and text:
                try:
                    parsed = parsedate_to_datetime(text)
                except (TypeError, ValueError):
                    pass
                else:
                    if parsed.tzinfo is None:
                        # "-0000" parses naive while "GMT"
                        # parses aware; mixing the two raises
                        # TypeError on max/min, so a naive
                        # date is read as UTC.
                        parsed = parsed.replace(
                            tzinfo=timezone.utc)
                    pubdates.append((parsed, text))
            elif local == "category" and text:
                categories[text] += 1
            elif local == "link" and text:
                host = urllib.parse.urlparse(text).hostname
                link_hosts[host or "(none)"] += 1
    shape["item_element_presence"] = dict(
        sorted(presence.items()))
    shape["description_chars"] = _length_stats(
        description_lengths)
    shape["content_encoded_chars"] = _length_stats(
        encoded_lengths)
    shape["guid_present"] = len(guids)
    shape["guid_unique"] = len(set(guids))
    shape["pubdate_parseable"] = len(pubdates)
    if pubdates:
        shape["pubdate_newest"] = max(pubdates)[1]
        shape["pubdate_oldest"] = min(pubdates)[1]
    shape["category_counts"] = dict(
        categories.most_common(20))
    shape["link_hosts"] = dict(sorted(link_hosts.items()))
    if items:
        link = (items[0].findtext("link") or "").strip()
        shape["first_item_link"] = link or None
    return shape


def _robots_verdict(report, wire):
    """One dict for every robots-fetch outcome (Data nit:
    the old string-or-dict shape made the fetch verdict
    unreadable next to the per-path verdicts).
    ``fetch_verdict`` names the robots fetch itself --
    ``redirect_refused`` replaces the old misleading
    ``redirect_not_followed`` label -- while ``feed`` /
    ``article_prefix`` are None when no rules file was read
    (a 404 still fetches the feed; anything else skips it
    by name in _feed_gate)."""
    status = report["http_status"]
    verdict = {
        "fetch_verdict": None,
        "feed": None,
        "article_prefix": None,
        "crawl_delay_seconds": None,
        "crawl_delay_group": None,
        "crawl_delay_invalid": False,
    }
    if report["transport_error"] or status is None:
        verdict["fetch_verdict"] = "unavailable"
        return verdict
    if 300 <= status < 400:
        verdict["fetch_verdict"] = "redirect_refused"
        return verdict
    if status in (401, 403):
        verdict["fetch_verdict"] = "bot_wall_or_forbidden"
        return verdict
    if status == 404:
        verdict["fetch_verdict"] = "no_robots_file"
        return verdict
    if not 200 <= status < 300:
        verdict["fetch_verdict"] = "unavailable"
        return verdict
    verdict["fetch_verdict"] = "allowed"
    rules = parse_robots(
        report["_body"].decode("utf-8", "replace"),
        fetch_status=status,
        robots_url=report["final_url"])
    for label, url in (
            ("feed", wire["feed_url"]),
            ("article_prefix",
             "https://%s%s" % (wire["host"],
                                wire["article_prefix"]))):
        matched = rules.matched_rule(url)
        verdict[label] = {
            "allowed": rules.allowed(url),
            "matched_rule": (
                {"allow": matched[0], "pattern": matched[1]}
                if matched else None),
            "governing_group": rules.matched_group(url),
        }
    verdict["crawl_delay_seconds"] = rules.crawl_delay()
    verdict["crawl_delay_group"] = rules.crawl_delay_group()
    verdict["crawl_delay_invalid"] = \
        rules.crawl_delay_invalid()
    return verdict


def _robots_rules(report):
    """Parsed robots rules for a 200 robots fetch, else
    None (no rules file, no fetch, or a refused fetch
    yields no rules to gate on)."""
    if report["http_status"] != 200 \
            or report["transport_error"]:
        return None
    return parse_robots(
        report["_body"].decode("utf-8", "replace"),
        fetch_status=report["http_status"],
        robots_url=report["final_url"])


def _skipped_fetch(url, reason):
    """Report shape for a fetch the robots verdict
    forbids: the same keys fetch_bounded returns, nothing
    requested, the reason named."""
    return {
        "url": url,
        "http_status": None,
        "content_type": None,
        "final_url": None,
        "redirect_chain": [],
        "redirect_refusal": None,
        "refused_url": None,
        "body_bytes": 0,
        "body_sha256": None,
        "body_excerpt": None,
        "transport_error": None,
        "transport_reason": None,
        "skipped": True,
        "skip_reason": reason,
        "fetch_refusal": None,
    }


def _feed_gate(verdict, rules, wire):
    """(allowed, skip_reason): the robots verdict gates
    the feed fetch (Data BLOCK 1). A 404 robots file
    fetches; disallow / bot-wall / unavailable /
    redirect-refused skip by name; an invalid crawl-delay
    or one above the scraper's 60s cap skips instead of
    fetching early or stalling the run."""
    fetch_verdict = verdict["fetch_verdict"]
    if fetch_verdict == "no_robots_file":
        return True, None
    if fetch_verdict != "allowed":
        return False, "robots_" + fetch_verdict
    if not rules.allowed(wire["feed_url"]):
        return False, "robots_disallowed"
    if rules.crawl_delay_invalid():
        return False, "crawl_delay_invalid"
    delay = rules.crawl_delay()
    if delay is not None \
            and delay > MAX_CRAWL_DELAY_SECONDS:
        return False, "crawl_delay_exceeded"
    return True, None


def _pace(last_at, delay, sleep, clock):
    """Wait out the robots Crawl-delay since the last
    fetch to this host (scraper posture: the first
    request never waits, the delay is a floor between
    requests)."""
    if delay is None or last_at is None:
        return
    wait = delay - (clock() - last_at)
    if wait > 0:
        sleep(wait)


def probe_wire(wire, fetch=_fetch, sleep=time.sleep,
               clock=time.monotonic):
    robots = fetch_bounded(
        wire["robots_url"], wire["host"],
        MAX_ROBOTS_BYTES, fetch)
    robots["verdict"] = _robots_verdict(robots, wire)
    rules = _robots_rules(robots)
    verdict = robots["verdict"]
    delay = rules.crawl_delay() if rules is not None else None
    allowed = None
    if rules is not None:
        def allowed(url, _rules=rules):
            return None if _rules.allowed(url) \
                else "robots_disallowed"
    last_at = clock()
    feed_allowed, feed_skip = _feed_gate(
        verdict, rules, wire)
    if not feed_allowed:
        feed = _skipped_fetch(wire["feed_url"], feed_skip)
    else:
        _pace(last_at, delay, sleep, clock)
        feed = fetch_bounded(
            wire["feed_url"], wire["host"],
            MAX_FEED_BYTES, fetch, allowed=allowed)
        last_at = clock()
    shape = None
    if feed["http_status"] == 200:
        shape = feed_shape(feed["_body"])
    feed["shape"] = shape
    article = {"attempted": False, "refusal": None}
    if not feed_allowed:
        article["refusal"] = feed_skip
    else:
        link = (shape or {}).get("first_item_link")
        if link:
            refusal = _same_host_refusal(link, wire["host"])
            path = urllib.parse.urlparse(link).path or ""
            if refusal is None and not path.startswith(
                    wire["article_prefix"]):
                refusal = "outside_article_prefix"
            if refusal is None and rules is not None \
                    and not rules.allowed(link):
                refusal = "robots_disallowed"
            if refusal is not None:
                article["refusal"] = refusal
                article["link"] = link
            else:
                _pace(last_at, delay, sleep, clock)
                article = fetch_bounded(
                    link, wire["host"],
                    MAX_ARTICLE_BYTES, fetch, allowed=allowed)
                article["attempted"] = True
                article["refusal"] = None
                if article["http_status"] == 200:
                    text, method = extract_body(
                        article["_body"].decode(
                            "utf-8", "replace"))
                    article["extracted_chars"] = len(text)
                    article["extract_method"] = method
                else:
                    # Keys present on every attempted
                    # article (Data nit): a non-200 sample
                    # extracts nothing.
                    article["extracted_chars"] = None
                    article["extract_method"] = None
    for section in (robots, feed, article):
        section.pop("_body", None)
    return {
        "wire": wire["wire"],
        "robots": robots,
        "feed": feed,
        "article_sample": article,
    }


def probe(fetch=_fetch, sleep=time.sleep,
          clock=time.monotonic):
    return {
        "probe": "press-wire-bot-ua-raw-xml/v1",
        "user_agent": USER_AGENT,
        "wires": [probe_wire(wire, fetch, sleep, clock)
                  for wire in WIRES],
        "writes_attempted": 0,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Press-wire bot-UA/raw-XML probe "
                    "(read-only).")
    parser.add_argument("--report", default=None)
    args = parser.parse_args(argv)
    report = probe()
    text = json.dumps(report, indent=2, sort_keys=True)
    if args.report:
        with open(args.report, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
    print(text)
    # Exit 0 on every fetched verdict: the report is the
    # evidence QA second-checks, a red run would bury it.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
