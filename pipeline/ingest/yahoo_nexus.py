"""Yahoo Finance nexus news list parsing (dormant, Dec 30, 2026).

Ben directed Yahoo article-body extraction via the open-source
scraper technique (relayed by Primary, #pipeline ts
1798603775.643479; assigned to QA ts 1798603792.581179), with the
robots/terms flag on record: the /caas/ path is robots-disallowed
and Yahoo terms bar automated collection -- revisit before real
money. Primary's sequencing ruling (#pipeline ts
1798618220.712739, option (b)) pins what this slice may build:
the nexus GraphQL FinanceTickerListNews list shape cited by the
OSS scan (POST nexus-finance-prod.media.yahoo.com, header
x-yahoo-cg-client-name: finance, alias
finance-US-en-US-ticker-{news|all|pressReleases}, cursor paging,
no crumb; fields uuid/title/summary/description/publisher/
canonicalUrl/previewUrl/displayTime/tickers/type
(Story|Video|Outlink)/isPremiumNews/isHosted), NOT caas-by-uuid
storyBody, whose upstream params are unverified in paid wrappers
only. Do not probe /caas/ to reverse-engineer it.

This module is the dormant pure core only. Nothing here fetches,
nothing is wired into run.py, and the registry entry stays
DISABLED until an Actions-IP smoke proves HTML extraction
(Data review bar, #pipeline ts 1798620361.085659). The envelope
locator below accepts only the cited alias envelope, with the
story list directly under the alias or under a
stream/items/stories/news container, because the exact container
nesting is not in the cited shape; the smoke must pin the real
nesting and narrow this locator further before any enablement.
A bare top-level list is not the cited shape and raises, as does
a present-but-non-string cursor (null means no next page) --
neither is silently reinterpreted. A shape break raises
FeedParseError, never silent zero records.

Filtering is fail-closed before any body fetch: only type=Story
with isPremiumNews exactly False and isHosted exactly False
becomes a record. Premium, hosted, outlink, and video items --
and any item whose type or flags are missing or non-boolean, so
their status is unknown -- are counted in ``filtered`` by reason
and never reach a body fetch. Duplicate uuids within one page
keep the first occurrence and count the rest. canonicalUrl is
validated in the pure core too: only an https URL on yahoo.com
or a *.yahoo.com host, with no embedded credentials, becomes a
record link; anything else (http, off-host, lookalike host,
credentialed) is counted ``invalid_canonical_url`` and filtered,
so wiring can never be handed an arbitrary fetch target by a
mislabelled story. That closes the scheme/host half of Data's
#379 nit (2) before wiring exists; the robots-check of the
canonical host remains a fetch-time wiring duty, since nothing
here fetches.

Body depth is stamped honestly. The list summary/description is
summary-depth (body_source=yahoo-nexus-summary, deliberately not
in scraper FEED_BODY_DEPTHS, so it never skips scraping).
extract_yahoo_body() runs the existing HTML extractor over a
Yahoo-hosted article page: at or above the scraper body floor it
returns yahoo-html-full-text; below the floor (JS shell, teaser,
paywall stub) it returns the list summary stamped
yahoo-summary-only, so briefs never mistake a shell for a body.
"""
import json
from dataclasses import dataclass, field
from urllib.parse import urlparse
from datetime import datetime, timezone

from .rss import FeedParseError, RawObservation
from .scraper import MIN_BODY_CHARS, extract_body

NEXUS_HOST = "nexus-finance-prod.media.yahoo.com"
NEXUS_CLIENT_HEADER = ("x-yahoo-cg-client-name", "finance")
ALIAS_PREFIX = "finance-US-en-US-ticker-"
ALIAS_TABS = ("news", "all", "pressReleases")
_CONTAINER_KEYS = ("stream", "items", "stories", "news")
_CURSOR_KEYS = ("cursor", "nextCursor", "next_cursor")


@dataclass
class YahooParseResult:
    records: list = field(default_factory=list)
    failures: list = field(default_factory=list)
    # Items deliberately filtered before record creation, counted
    # by reason (premium/hosted/outlink/video/unknown_type/
    # unknown_flags/duplicate_uuid/invalid_canonical_url),
    # never silent.
    filtered: dict = field(default_factory=dict)
    next_cursor: str = ""

    def _filter(self, reason):
        self.filtered[reason] = self.filtered.get(reason, 0) + 1


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _published_iso(value):
    """displayTime -> ISO-Z, or '' if unusable.

    Accepts epoch seconds/milliseconds (number or digit string)
    and ISO-8601 strings; anything else is unusable and the item
    is a counted terminal failure, not a dateless record.
    """
    if isinstance(value, bool):
        return ""
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())
    if isinstance(value, (int, float)):
        if value <= 0:
            return ""
        seconds = value / 1000.0 if value >= 10 ** 12 else value
        try:
            moment = datetime.fromtimestamp(seconds,
                                            tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return ""
        return moment.strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(value, str) and value.strip():
        raw = value.strip()
        try:
            moment = datetime.fromisoformat(
                raw.replace("Z", "+00:00"))
        except ValueError:
            return ""
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.astimezone(timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ")
    return ""


def _tickers(value):
    """tickers field -> symbol tuple, order preserved, deduped.

    Entries may be symbol strings or objects carrying a symbol;
    anything else is noise, not an identity.
    """
    if not isinstance(value, list):
        return ()
    seen = []
    for entry in value:
        symbol = _text(entry) or (
            _text(entry.get("symbol"))
            if isinstance(entry, dict) else "")
        if symbol and symbol not in seen:
            seen.append(symbol)
    return tuple(seen)


def _publisher(value):
    if isinstance(value, dict):
        return _text(value.get("name")) or \
            _text(value.get("displayName"))
    return _text(value)


def _locate_stories(data):
    """(story list, next_cursor) from a nexus GraphQL envelope.

    Raises FeedParseError on any shape outside the cited alias
    form -- a renamed alias or container must surface as a parse
    failure at smoke time, not as an empty tick.
    """
    if not isinstance(data, dict):
        raise FeedParseError(
            "response is not a nexus envelope (type: %s)"
            % type(data).__name__)
    errors = data.get("errors")
    if errors:
        raise FeedParseError("nexus GraphQL errors present")
    payload = data.get("data")
    if not isinstance(payload, dict):
        raise FeedParseError("nexus envelope has no data object")
    aliases = [key for key in payload
               if isinstance(key, str)
               and key.startswith(ALIAS_PREFIX)
               and key[len(ALIAS_PREFIX):] in ALIAS_TABS]
    if len(aliases) != 1:
        raise FeedParseError(
            "nexus envelope alias count is %d, expected 1"
            % len(aliases))
    node = payload[aliases[0]]
    cursor = ""
    if isinstance(node, dict):
        for key in _CURSOR_KEYS:
            if key not in node or node[key] is None:
                continue
            if not isinstance(node[key], str):
                raise FeedParseError(
                    "nexus cursor %r is not a string (type: %s); "
                    "pin the cursor type at smoke, do not drop "
                    "it silently" % (key, type(node[key]).__name__))
            cursor = node[key].strip()
            if cursor:
                break
        for key in _CONTAINER_KEYS:
            if isinstance(node.get(key), list):
                return node[key], cursor
        raise FeedParseError(
            "nexus alias object has no story list container")
    if isinstance(node, list):
        return node, cursor
    raise FeedParseError("nexus alias value is not a list/object")


def _valid_canonical_url(link):
    """True only for https on yahoo.com / *.yahoo.com, no creds.

    A Story with isHosted exactly False claims a Yahoo-hosted
    article, so its canonicalUrl must be one. Off-host or
    non-https links are a mislabelled item, not a fetch target
    wiring should ever follow.
    """
    if not link or any(ch.isspace() for ch in link):
        return False
    try:
        parsed = urlparse(link)
        host = (parsed.hostname or "").lower()
        port = parsed.port
    except ValueError:
        return False
    if parsed.scheme != "https" or parsed.username \
            or parsed.password or port not in (None, 443):
        return False
    return host == "yahoo.com" or host.endswith(".yahoo.com")


def parse_yahoo_nexus_news(body_bytes):
    """Parse one FinanceTickerListNews page into observations,
    counted terminal failures, and counted fail-closed filters."""
    try:
        data = json.loads(body_bytes)
    except (ValueError, UnicodeDecodeError) as exc:
        raise FeedParseError("response is not valid JSON: %s" % exc)
    stories, cursor = _locate_stories(data)
    result = YahooParseResult(next_cursor=cursor)
    seen_uuids = set()
    for index, story in enumerate(stories):
        if not isinstance(story, dict):
            result.failures.append({
                "item_index": index,
                "reason": "malformed_item",
                "field": "story",
                "terminal": True,
            })
            continue
        # Fail-closed classification before any body fetch.
        story_type = _text(story.get("type"))
        if story_type == "Video":
            result._filter("video")
            continue
        if story_type == "Outlink":
            result._filter("outlink")
            continue
        if story_type != "Story":
            result._filter("unknown_type")
            continue
        premium = story.get("isPremiumNews")
        hosted = story.get("isHosted")
        if not isinstance(premium, bool) \
                or not isinstance(hosted, bool):
            result._filter("unknown_flags")
            continue
        if premium:
            result._filter("premium")
            continue
        if hosted:
            result._filter("hosted")
            continue
        uuid = _text(story.get("uuid"))
        title = _text(story.get("title"))
        # canonicalUrl is the article link; previewUrl is a
        # preview/thumbnail and is never substituted for it.
        link = _text(story.get("canonicalUrl"))
        published = _published_iso(story.get("displayTime"))
        for field_name, value in (("uuid", uuid),
                                  ("title", title),
                                  ("canonicalUrl", link),
                                  ("displayTime", published)):
            if not value:
                result.failures.append({
                    "item_index": index,
                    "reason": "missing_required_field",
                    "field": field_name,
                    "terminal": True,
                })
                break
        else:
            if not _valid_canonical_url(link):
                result._filter("invalid_canonical_url")
                continue
            if uuid in seen_uuids:
                result._filter("duplicate_uuid")
                continue
            seen_uuids.add(uuid)
            description = _text(story.get("summary")) or \
                _text(story.get("description"))
            result.records.append(RawObservation(
                source_native_id=uuid,
                title=title,
                link=link,
                description=description,
                pub_date_raw=published,
                guid=uuid,
                source_name=_publisher(story.get("publisher")),
                source_url="",
                tickers=_tickers(story.get("tickers")),
                body_source="yahoo-nexus-summary"
                if description else "",
            ))
    return result


def extract_yahoo_body(html_text, summary=""):
    """(text, body_source, method) for a Yahoo article page.

    At/above the scraper body floor the extracted text is a body
    (yahoo-html-full-text). Below it the page is a shell/teaser,
    so the list summary is returned stamped yahoo-summary-only --
    honest depth, never a shell dressed as full text. With no
    summary either, text is empty and the caller counts it.
    """
    text, method = extract_body(html_text or "")
    if len(text) >= MIN_BODY_CHARS:
        return text, "yahoo-html-full-text", method
    return _text(summary), "yahoo-summary-only", method
