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
extractor the scraper uses. Redirects are followed a bounded
number of hops only while each hop stays https on the same
host; anything else is reported, not chased. The report
carries status/content-type/bytes/sha256 per fetch, the
robots verdict for the feed path and the article prefix
(scraper's own parser), and the feed's raw-XML shape: item
count, element inventory with namespaces, per-item element
presence, description / content:encoded length stats, guid
presence and uniqueness, pubDate span, category counts, and
link hosts. It stores no article text and no feed body --
lengths and hashes only -- because no wire is cleared for
body storage (two-tier Ben ruling still owed: headline/
excerpt metadata vs full body). QA second-checks the
dispatch report; nothing here registers or enables a source.
"""
import argparse
import collections
import hashlib
import json
import statistics
import urllib.parse
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

from .fetcher import FetchError, NoFollowTransport
from .scraper import USER_AGENT, extract_body, parse_robots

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


def fetch_bounded(url, host, max_bytes, fetch=_fetch):
    """One bounded fetch: same-host https redirects followed
    (chain printed), everything else reported. Returns a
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
        "_body": b"",
    }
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
                description_lengths.append(len(text))
            elif local == "encoded" and namespace and \
                    "content" in namespace:
                encoded_lengths.append(len(text))
            elif local == "guid" and text:
                guids.append(text)
            elif local == "pubDate" and text:
                try:
                    pubdates.append(
                        (parsedate_to_datetime(text), text))
                except (TypeError, ValueError):
                    pass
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
    status = report["http_status"]
    if report["transport_error"] or status is None:
        return "unavailable"
    if 300 <= status < 400:
        return "redirect_not_followed"
    if status in (401, 403):
        return "bot_wall_or_forbidden"
    if status == 404:
        return "no_robots_file"
    if not 200 <= status < 300:
        return "unavailable"
    rules = parse_robots(
        report["_body"].decode("utf-8", "replace"),
        fetch_status=status,
        robots_url=report["final_url"])
    verdict = {}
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


def probe_wire(wire, fetch=_fetch):
    robots = fetch_bounded(
        wire["robots_url"], wire["host"],
        MAX_ROBOTS_BYTES, fetch)
    robots["verdict"] = _robots_verdict(robots, wire)
    feed = fetch_bounded(
        wire["feed_url"], wire["host"],
        MAX_FEED_BYTES, fetch)
    shape = None
    if feed["http_status"] == 200:
        shape = feed_shape(feed["_body"])
    feed["shape"] = shape
    article = {"attempted": False, "refusal": None}
    link = (shape or {}).get("first_item_link")
    if link:
        refusal = _same_host_refusal(link, wire["host"])
        path = urllib.parse.urlparse(link).path or ""
        if refusal is None and not path.startswith(
                wire["article_prefix"]):
            refusal = "outside_article_prefix"
        if refusal is not None:
            article["refusal"] = refusal
            article["link"] = link
        else:
            article = fetch_bounded(
                link, wire["host"],
                MAX_ARTICLE_BYTES, fetch)
            article["attempted"] = True
            article["refusal"] = None
            if article["http_status"] == 200:
                text, method = extract_body(
                    article["_body"].decode(
                        "utf-8", "replace"))
                article["extracted_chars"] = len(text)
                article["extract_method"] = method
    for section in (robots, feed, article):
        section.pop("_body", None)
    return {
        "wire": wire["wire"],
        "robots": robots,
        "feed": feed,
        "article_sample": article,
    }


def probe(fetch=_fetch):
    return {
        "probe": "press-wire-bot-ua-raw-xml/v1",
        "user_agent": USER_AGENT,
        "wires": [probe_wire(wire, fetch) for wire in WIRES],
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
