"""RSS 2.0 parsing to raw observation records.

A malformed feed fails the whole parse (FeedParseError). A malformed
item is a terminal failure with a reason, recorded in the result —
never silently dropped. The raw published-at string is kept verbatim;
its precision (date-only vs timestamped) is preserved, never upgraded.
"""
import html
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from html.parser import HTMLParser

DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# Minimum extracted-text length for a feed description to be
# stamped as full text (Data nit on #380, Dec 30, 2026): the
# stamp skips the publisher fetch, so presence alone must not
# claim a body -- a teaser-length description would materialize
# as the article. Observed full text sits well above this
# (Benzinga ~1.6k+ chars incl. markup Dec 30, Zero Hedge
# 4.4k+, Business Insider Atom extracted text min ~2.4k
# Dec 29), observed summaries/teasers well below (~40-640
# chars); 1000 splits the two with margin on both sides. A
# short genuine item loses the stamp and falls back to the
# publisher fetch (counted if that fails) -- fail-closed. The
# same floor covers the Business Insider Atom stamp (Data nit
# on #389, Dec 30, 2026): presence of <content> alone no
# longer claims a body there either.
FEED_BODY_MIN_CHARS = 1000

# Families whose feed carries the full article text, stamped
# body_source=<family>-rss-full-text / -atom-full-text above
# the length floor (Data nit on #390, Dec 30, 2026): the one
# shared set the stamp paths below and run.py's shadow
# unstamped-rate counter both key on, so a family rename or
# a fourth feed-body family cannot silently drop the counter
# (or stamp a family the counter never counts). Benzinga and
# Zero Hedge stamp from the RSS description; TheStreet stamps
# from RSS <content:encoded> (its description is only a
# one-sentence summary, Jan 1, 2027 urgent slice: every
# article-page fetch from Actions IPs dies on a DataDome 403,
# while the feed itself carries the full text); the remaining
# feed-body families stamp from Atom <content> in
# parse_outlet_atom. The Atom set is derived from the shared
# tuple, never named again at the stamp site (Data nit on
# #392, Dec 30, 2026): renaming the Atom family in
# FEED_BODY_FAMILIES, or adding a fourth feed-body family
# outside the RSS set, moves the stamp and the counter
# together.
FEED_BODY_RSS_DESCRIPTION_FAMILIES = ("benzinga", "zero-hedge")
FEED_BODY_RSS_ENCODED_FAMILIES = ("thestreet",)
FEED_BODY_RSS_FAMILIES = (FEED_BODY_RSS_DESCRIPTION_FAMILIES
                          + FEED_BODY_RSS_ENCODED_FAMILIES)
FEED_BODY_FAMILIES = FEED_BODY_RSS_FAMILIES + ("business-insider",)
FEED_BODY_ATOM_FAMILIES = tuple(
    family for family in FEED_BODY_FAMILIES
    if family not in FEED_BODY_RSS_FAMILIES)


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
        # Dec 30, 2026 re-verification: the live description
        # is full article HTML (<p>/<h2> markup, ~1.6-10k
        # chars incl. markup on the first five items), so
        # extract it to text at ingest -- the snippet is what
        # triage materializes into bodies/ as text/plain, and
        # markup-only descriptions extract to blank and stamp
        # nothing. Other outlets' descriptions stay verbatim.
        # Zero Hedge (Dec 30, 2026 probe, Primary's slice of
        # Ben's noon shadow-source target): same shape -- no
        # content:encoded, description is the full article
        # HTML (4.4-19.5k chars, byline-terminated), stamped
        # zero-hedge-rss-full-text. The stamp is length-floored
        # (FEED_BODY_MIN_CHARS, Data nit on #380): a teaser- or
        # premium-preview-length description keeps its text as
        # the record snippet but stamps nothing, so triage
        # fetches the publisher instead of materializing a
        # teaser as the body.
        # TheStreet (Ben urgent Jan 1, 2027 via Primary
        # #pipeline ts 1798840607.388029): the description is
        # only a ~40-160 char summary, but <content:encoded>
        # carries the full article HTML (live feed re-read
        # Jan 1, 2027: full multi-paragraph bodies in-feed,
        # incl. the Salty Donut item cycle 40 lost to a
        # DataDome 403 on the article page). Extract it to
        # text and, above the same length floor, make it the
        # record description stamped thestreet-rss-full-text
        # so triage materializes it instead of scraping
        # thestreet.com. Below the floor (missing, teaser- or
        # markup-only encoded content) the summary stays the
        # snippet and nothing stamps: the unstamped counter
        # in run.py names the rate, and the survivor falls
        # back to the counted publisher fetch rather than
        # materializing a teaser as the body.
        body_source = ""
        if source_id in FEED_BODY_RSS_DESCRIPTION_FAMILIES:
            description = html_to_text(description)
            if len(description.strip()) >= FEED_BODY_MIN_CHARS:
                body_source = "%s-rss-full-text" % source_id
        elif source_id in FEED_BODY_RSS_ENCODED_FAMILIES:
            encoded_text = html_to_text(
                _child_text(item, "encoded"))
            if len(encoded_text.strip()) >= FEED_BODY_MIN_CHARS:
                description = encoded_text
                body_source = "%s-rss-full-text" % source_id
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


class _HtmlTextExtractor(HTMLParser):
    """Article HTML -> plain text, block structure as newlines.

    Figure/script/style subtrees are skipped whole: a caption is
    not article body, and script/style text is never prose.
    """

    _SKIP = ("script", "style", "figure", "noscript")
    # td/th are blocks too (Data nit on #380): without them
    # table cells concatenate ("Revenue$1.2B" for a label/value
    # row) in every extracted feed body.
    _BLOCK = ("p", "div", "li", "blockquote", "tr", "td", "th",
              "h1", "h2", "h3", "h4", "h5", "h6", "br")

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in self._SKIP:
            self._skip_depth += 1
        elif not self._skip_depth and tag in self._BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self._SKIP and self._skip_depth:
            self._skip_depth -= 1
        elif not self._skip_depth and tag in self._BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip_depth:
            self.parts.append(data)


def html_to_text(markup):
    """Extract readable text from article HTML (entities decoded)."""
    parser = _HtmlTextExtractor()
    parser.feed(markup or "")
    parser.close()
    lines = []
    for line in "".join(parser.parts).splitlines():
        line = re.sub(r"\s+", " ", line).strip()
        if line:
            lines.append(line)
    return "\n\n".join(lines)


def _entry_link(item):
    """Atom link href: rel=alternate or no rel, never self/next."""
    fallback = ""
    for child in item:
        if _localname(child.tag) != "link":
            continue
        href = (child.get("href") or "").strip()
        if not href:
            continue
        rel = (child.get("rel") or "").strip()
        if rel in ("", "alternate"):
            return href
        if not fallback and rel not in ("self", "next", "previous"):
            fallback = href
    return fallback


def parse_outlet_atom(feed_bytes, source_id):
    """Parse an outlet Atom feed (Business Insider) to observations.

    Shape probed live Dec 29, 2026 (bot UA, one fetch): Atom
    <feed> of 20 <entry> items, each with title, id (article URL),
    link href, published/updated, summary type=text, and content
    type=html carrying the full article (premium excluded by the
    feed itself). The extracted content text is the record
    description, stamped body_source=<family>-atom-full-text for
    Business Insider so triage materializes a bodies/ entry from
    the record instead of fetching the article (the Benzinga
    feed-body mechanism). The stamp is length-floored
    (FEED_BODY_MIN_CHARS extracted chars, Data nit on #389):
    teaser-length content keeps its text as the record snippet
    but stamps nothing, so triage fetches the publisher instead
    of materializing a teaser as the body. An entry with no
    usable content falls back to its summary and stamps
    nothing: no body in the record, no claim. Malformed entries
    are terminal failures with a reason, same contract as
    parse_rss.
    """
    try:
        root = ET.fromstring(feed_bytes)
    except ET.ParseError as exc:
        raise FeedParseError("feed is not well-formed XML: %s" % exc)
    if _localname(root.tag) != "feed":
        raise FeedParseError("feed root is %r, expected <feed>"
                             % _localname(root.tag))
    result = ParseResult()
    entries = [c for c in root if _localname(c.tag) == "entry"]
    for index, item in enumerate(entries):
        title = _child_text(item, "title")
        link = _entry_link(item)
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
        content_text = ""
        for child in item:
            if _localname(child.tag) != "content":
                continue
            ctype = (child.get("type") or "text").strip().lower()
            if ctype == "html":
                content_text = html_to_text(child.text or "")
            elif ctype == "xhtml":
                content_text = html_to_text(
                    ET.tostring(child, encoding="unicode"))
            else:
                content_text = html.unescape(
                    (child.text or "").strip())
            break
        summary = _child_text(item, "summary")
        if content_text.strip():
            description = content_text
            body_source = ("%s-atom-full-text" % source_id
                           if source_id in FEED_BODY_ATOM_FAMILIES
                           and len(content_text.strip())
                           >= FEED_BODY_MIN_CHARS else "")
        else:
            description = summary
            body_source = ""
        entry_id = _child_text(item, "id")
        result.records.append(RawObservation(
            source_native_id=entry_id or link,
            title=title,
            link=link,
            description=description,
            body_source=body_source,
            pub_date_raw=(_child_text(item, "published")
                          or _child_text(item, "updated")),
            guid=entry_id,
            source_name="",
            source_url="",
        ))
    return result
