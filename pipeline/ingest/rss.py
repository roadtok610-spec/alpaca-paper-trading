"""RSS 2.0 parsing to raw observation records.

A malformed feed fails the whole parse (FeedParseError). A malformed
item is a terminal failure with a reason, recorded in the result —
never silently dropped. The raw published-at string is kept verbatim;
its precision (date-only vs timestamped) is preserved, never upgraded.
"""
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class FeedParseError(Exception):
    """The feed itself is not parseable XML/RSS."""


@dataclass
class RawObservation:
    """One feed item, as observed — before canonicalization."""
    source_native_id: str
    title: str
    link: str
    description: str = ""
    pub_date_raw: str = ""
    guid: str = ""
    source_name: str = ""
    source_url: str = ""
    # Tickers/entities when structurally present in the payload
    # (Alpaca News symbols); empty for feeds that carry none.
    tickers: tuple = ()
    # Where description/body text came from when that is
    # load-bearing for brief source quality (Alpaca News
    # include_content vs summary); empty for ordinary feeds.
    body_source: str = ""


@dataclass
class ParseResult:
    records: list = field(default_factory=list)
    failures: list = field(default_factory=list)
    # Entries the parser deliberately filtered out before record
    # creation (EDGAR prefix-match spill: the SEC type= filter
    # matches by prefix, so a type=4 page can carry 424B2/425
    # entries). Counted, never silent, so items_seen footing and
    # pagination page-full detection stay exact. Zero for RSS.
    filtered_form_mismatch: int = 0
    # The last fetched page of a paginated API returned a
    # next-page token. Final-page semantics only: routinely true
    # on a reached_boundary stop, so never cite it as a
    # truncation/overflow signal — pagination.truncated /
    # stop_reason carry truncation (Data nit on #351).
    next_page_token_present: bool = False
    # The token itself, retained in memory only so run.py can
    # fetch the next bounded page within the same tick. It must
    # never enter a report, manifest, or log; run.py redacts it
    # from failure details. Empty when absent or unusable (a
    # present-but-unusable token still sets
    # next_page_token_present, so truncation stays visible).
    next_page_token: str = ""


def _localname(tag):
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _child_text(item, name):
    for child in item:
        if _localname(child.tag) == name:
            return (child.text or "").strip()
    return ""


def pub_date_precision(raw):
    """Precision of a raw published-at string: date/timestamp/unknown."""
    if not raw:
        return "unknown"
    raw = raw.strip()
    if DATE_ONLY_RE.match(raw):
        return "date"
    # RFC 2822 / ISO timestamps carry a time component.
    if re.search(r"\d{1,2}:\d{2}(:\d{2})?", raw) or "T" in raw:
        return "timestamp"
    return "unknown"


def parse_rss(feed_bytes, source_id):
    """Parse an RSS 2.0 feed into raw observations + terminal failures."""
    try:
        root = ET.fromstring(feed_bytes)
    except ET.ParseError as exc:
        raise FeedParseError("feed is not well-formed XML: %s" % exc)
    if _localname(root.tag) != "rss":
        raise FeedParseError("feed root is %r, expected <rss>"
                             % _localname(root.tag))
    channel = None
    for child in root:
        if _localname(child.tag) == "channel":
            channel = child
            break
    if channel is None:
        raise FeedParseError("feed has no <channel>")
    result = ParseResult()
    for index, item in enumerate(
            [c for c in channel if _localname(c.tag) == "item"]):
        title = _child_text(item, "title")
        link = _child_text(item, "link")
        guid = _child_text(item, "guid")
        if not title:
            result.failures.append({
                "item_index": index,
                "reason": "missing_required_field",
                "field": "title",
                "terminal": True,
            })
            continue
        if not link:
            result.failures.append({
                "item_index": index,
                "reason": "missing_required_field",
                "field": "link",
                "terminal": True,
            })
            continue
        description = _child_text(item, "description")
        # Benzinga feed-body (Ben ruling Dec 27, 2026, via Data
        # #pipeline ts 1798393643.285189 / 1798393795.969899):
        # the RSS description is verified full text (1.7-5k
        # chars, first/last paragraphs and subheadings matching
        # the live article; content:encoded is still neither
        # parsed nor stored). Stamp it so triage materializes a
        # bodies/ entry from the record instead of fetching
        # Benzinga (12/12 bot_wall_or_forbidden_http_403 in the
        # fresh curation test). Blank description stamps
        # nothing: no body in the record, no claim.
        body_source = ("benzinga-rss-full-text"
                       if source_id == "benzinga"
                       and description.strip() else "")
        result.records.append(RawObservation(
            source_native_id=guid or link,
            title=title,
            link=link,
            description=description,
            body_source=body_source,
            pub_date_raw=_child_text(item, "pubDate"),
            guid=guid,
            source_name=_child_text(item, "source"),
            source_url="",
        ))
        # The <source url="..."> attribute, when present, is provenance.
        for child in item:
            if _localname(child.tag) == "source":
                result.records[-1].source_url = \
                    child.get("url", "") or ""
    return result
