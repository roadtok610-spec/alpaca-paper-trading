"""Yahoo Finance nexus news list (wiring slice, Jan 2, 2027).

Ben directed Yahoo in (Jan 1, 2027, via Primary; QA owns wiring,
Data sole review, Pipeline second-check). Primary pins: verbatim
query/asset pinning and payload-only fixtures before any smoke;
smoke scope holdings + last-5-trading-day brief tickers, cap 10
requests/tick hourly; flip enabled+storage_accepted only after
this parser PR merges and a clean Actions-IP smoke. This module
therefore wires the kind into run.py/registry DISABLED by
default; nothing here fetches on import and no smoke/probe is
part of this slice. Robots/terms flag stays on record: Yahoo
terms bar automated collection, feed host robots disallow-all;
revisit before real money.

Contract pinned Jan 2, 2027 from yfinance 1.9.0 (Apache-2.0,
base.py _NEWS_GRAPHQL_QUERY_/_parse_news_asset, retrieved from
the PyPI sdist/wheel, no Yahoo fetch made): POST
https://nexus-finance-prod.media.yahoo.com/ operation
FinanceTickerListNews, header x-yahoo-cg-client-name: finance,
slug list=finance-US-en-US-ticker-{news|all|pressReleases},
per-ticker variables (tickerSymbol: [symbol]; no general feed),
envelope data.lightyearList.main.{edges[].node.asset,
pageInfo{hasNextPage,endCursor}}. Asset fields: __typename
(Story|Video|Outlink|AssetError), id (uuid), title (Outlink:
headline aliased to title), previewUrl, isPremiumNews (Story
only), contentAttributes{description,summary,publishTime,
displayTime,isHosted,canonicalUrl,clickthroughUrl,
provider{displayName,url},thumbnail}, finance.stockTickers[]
{symbol}. The Dec 30 alias-envelope locator contradicted this
envelope and is replaced; a shape break raises FeedParseError,
never silent zero records.

Filtering is fail-closed before any body fetch: only
__typename=Story with isPremiumNews exactly False and
contentAttributes.isHosted exactly False becomes a record.
Premium/hosted/outlink/video/AssetError/unknown items are
counted in ``filtered`` by reason. Duplicate uuids keep first.
canonicalUrl must be https on yahoo.com/*.yahoo.com with no
credentials, else counted invalid_canonical_url. Body depth:
list summary is summary-depth (yahoo-nexus-summary, not in
scraper FEED_BODY_DEPTHS); extract_yahoo_body() stamps
yahoo-html-full-text at/above the scraper floor, else
yahoo-summary-only.
"""
import json
from dataclasses import dataclass, field
from urllib.parse import urlparse
from datetime import datetime, timezone

from .rss import FeedParseError, RawObservation
from .scraper import MIN_BODY_CHARS, extract_body

NEXUS_HOST = "nexus-finance-prod.media.yahoo.com"
NEXUS_URL = "https://" + NEXUS_HOST + "/"
NEXUS_CLIENT_HEADER = ("x-yahoo-cg-client-name", "finance")
ALIAS_PREFIX = "finance-US-en-US-ticker-"
ALIAS_TABS = ("news", "all", "pressReleases")
MAX_TICKERS_PER_TICK = 10
MAX_COUNT_PER_TICKER = 50

# Verbatim from yfinance 1.9.0 base.py _NEWS_GRAPHQL_QUERY_
# (Apache-2.0). Do not edit fields without re-pinning against
# upstream: assets only resolve when a field takes
# $clientContext (previewUrl/clickthroughUrl), otherwise Yahoo
# returns AssetError for every item (upstream comment).
NEWS_GRAPHQL_QUERY = '''
query FinanceTickerListNews($listInput: LightyearListInput!, $clientContext: ClientContext!, $mlRecsInput: MLRecsInput!, $gqlContext: [GqlContext] = [], $imageResize: [ImageResizeInput!]! = [], $mlRecsFirst: Int, $after: String) {
  lightyearList: financeTickerList(list_input: $listInput, cc: $clientContext) {
    main: mlRecsStream(mlRecsInput: $mlRecsInput, first: $mlRecsFirst, after: $after) {
      edges { node { asset(gqlContext: $gqlContext) {
        __typename
        ... on Story { id: uuid title previewUrl(cc: $clientContext) isPremiumNews contentAttributes { ...Attrs } finance { ...Tickers } }
        ... on Video { id: uuid title previewUrl(cc: $clientContext) contentAttributes { ...Attrs } finance { ...Tickers } }
        ... on Outlink { id: uuid title: headline description displayTime url provider { displayName url } contentAttributes { thumbnail { ...Image } } }
      } } }
      pageInfo { hasNextPage endCursor }
    }
  }
}
fragment Image on Image { url height width resized(resizeInput: $imageResize) { url height width transformLabel } }
fragment Attrs on ContentAttributes {
  description summary publishTime displayTime isHosted canonicalUrl clickthroughUrl(cc: $clientContext)
  provider { displayName url } thumbnail { ...Image }
}
fragment Tickers on Finance { stockTickers { symbol } }
'''


def build_request_body(symbol, tab="news", count=10, after=None):
    """GraphQL POST body for one ticker (yfinance 1.9.0 shape).

    aboutnessWeight 0 ranks purely by recency (upstream choice;
    the website uses 0.05 mixing relevance). Raises ValueError
    on an unpinned tab/symbol/count -- wiring must never guess.
    """
    symbol = symbol.strip().upper() if isinstance(symbol, str) else ""
    if not symbol or any(c.isspace() for c in symbol):
        raise ValueError("yahoo ticker symbol must be non-blank")
    if tab not in ALIAS_TABS:
        raise ValueError("yahoo tab must be one of %r" % (ALIAS_TABS,))
    if not isinstance(count, int) or isinstance(count, bool) \
            or not 1 <= count <= MAX_COUNT_PER_TICKER:
        raise ValueError("yahoo count must be 1..%d"
                         % MAX_COUNT_PER_TICKER)
    slug = "list=" + ALIAS_PREFIX + tab
    return {
        "operationName": "FinanceTickerListNews",
        "query": NEWS_GRAPHQL_QUERY,
        "variables": {
            "clientContext": {"device": "desktop", "lang": "en-US",
                              "region": "US", "site": "finance"},
            "gqlContext": [{"listAlias": slug}],
            "imageResize": [{
                "operations": ["resizefill_w170_h128"],
                "transformLabel": "170x128"}],
            "listInput": {
                "disableDedupe": False,
                "enableBlockedContent": False,
                "enableQueryTimeLicenseCheck": True,
                "filterClientContext": False,
                "getFullList": True,
                "queryVariables": {"tickerSymbol": [symbol]},
                "slug": slug,
            },
            "mlRecsInput": {
                "count": 200,
                "instance": "FINANCE",
                "rankInput": {"financeQuoteNewsV2": {
                    "aboutnessWeight": 0,
                    "boostDurationHours": 16,
                    "halfLifeHours": 24,
                    "recencyWeight": 1,
                    "tickerSymbol": [symbol],
                }},
            },
            "mlRecsFirst": count,
            "after": after,
        },
    }


@dataclass
class YahooParseResult:
    records: list = field(default_factory=list)
    failures: list = field(default_factory=list)
    filtered: dict = field(default_factory=dict)
    next_cursor: str = ""
    has_next_page: bool = False
    # run.py common-path attrs (single-page, non-paginated).
    filtered_form_mismatch: int = 0
    next_page_token_present: bool = False
    next_page_token: str = ""

    def _filter(self, reason):
        self.filtered[reason] = self.filtered.get(reason, 0) + 1

    @property
    def filtered_total(self):
        return sum(self.filtered.values())


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _published_iso(value):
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


def _tickers(asset):
    finance = asset.get("finance")
    entries = finance.get("stockTickers") \
        if isinstance(finance, dict) else None
    if not isinstance(entries, list):
        return ()
    seen = []
    for entry in entries:
        symbol = _text(entry.get("symbol")) \
            if isinstance(entry, dict) else _text(entry)
        if symbol and symbol not in seen:
            seen.append(symbol)
    return tuple(seen)


def _locate_assets(data):
    """(asset list, endCursor, hasNextPage) or FeedParseError."""
    if not isinstance(data, dict):
        raise FeedParseError(
            "response is not a nexus envelope (type: %s)"
            % type(data).__name__)
    if data.get("errors"):
        raise FeedParseError("nexus GraphQL errors present")
    payload = data.get("data")
    stream = payload.get("lightyearList") \
        if isinstance(payload, dict) else None
    main = stream.get("main") if isinstance(stream, dict) else None
    if not isinstance(main, dict):
        raise FeedParseError(
            "nexus envelope has no data.lightyearList.main object")
    edges = main.get("edges")
    if not isinstance(edges, list):
        raise FeedParseError("nexus main.edges is not a list")
    page_info = main.get("pageInfo")
    if page_info is None:
        page_info = {}
    if not isinstance(page_info, dict):
        raise FeedParseError("nexus pageInfo is not an object")
    cursor = page_info.get("endCursor")
    if cursor is not None and not isinstance(cursor, str):
        raise FeedParseError(
            "nexus endCursor is not a string (type: %s)"
            % type(cursor).__name__)
    has_next = page_info.get("hasNextPage")
    if has_next is not None and not isinstance(has_next, bool):
        raise FeedParseError("nexus hasNextPage is not a bool")
    assets = []
    for edge in edges:
        node = edge.get("node") if isinstance(edge, dict) else None
        assets.append(node.get("asset")
                      if isinstance(node, dict) else None)
    return assets, (cursor or "").strip(), bool(has_next)


def _valid_canonical_url(link):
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
    """Parse one FinanceTickerListNews page (payload-only)."""
    try:
        data = json.loads(body_bytes)
    except (ValueError, UnicodeDecodeError) as exc:
        raise FeedParseError("response is not valid JSON: %s" % exc)
    assets, cursor, has_next = _locate_assets(data)
    result = YahooParseResult(next_cursor=cursor,
                              has_next_page=has_next)
    seen_uuids = set()
    for index, asset in enumerate(assets):
        if not isinstance(asset, dict):
            result.failures.append({
                "item_index": index, "reason": "malformed_item",
                "field": "asset", "terminal": True})
            continue
        typename = _text(asset.get("__typename"))
        if typename == "AssetError":
            result._filter("asset_error")
            continue
        if typename == "Video":
            result._filter("video")
            continue
        if typename == "Outlink":
            result._filter("outlink")
            continue
        if typename != "Story":
            result._filter("unknown_type")
            continue
        attrs = asset.get("contentAttributes")
        if not isinstance(attrs, dict):
            attrs = {}
        premium = asset.get("isPremiumNews")
        hosted = attrs.get("isHosted")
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
        uuid = _text(asset.get("id"))
        title = _text(asset.get("title"))
        link = _text(attrs.get("canonicalUrl"))
        published = _published_iso(attrs.get("publishTime")) \
            or _published_iso(attrs.get("displayTime"))
        for field_name, value in (("uuid", uuid), ("title", title),
                                  ("canonicalUrl", link),
                                  ("displayTime", published)):
            if not value:
                result.failures.append({
                    "item_index": index,
                    "reason": "missing_required_field",
                    "field": field_name, "terminal": True})
                break
        else:
            if not _valid_canonical_url(link):
                result._filter("invalid_canonical_url")
                continue
            if uuid in seen_uuids:
                result._filter("duplicate_uuid")
                continue
            seen_uuids.add(uuid)
            description = _text(attrs.get("summary")) or \
                _text(attrs.get("description"))
            provider = attrs.get("provider")
            result.records.append(RawObservation(
                source_native_id=uuid, title=title, link=link,
                description=description, pub_date_raw=published,
                guid=uuid,
                source_name=_text(provider.get("displayName"))
                if isinstance(provider, dict) else "",
                source_url="", tickers=_tickers(asset),
                body_source="yahoo-nexus-summary"
                if description else ""))
    return result


def merge_parse_results(results):
    """Aggregate per-ticker pages; uuid dedupe across tickers."""
    merged = YahooParseResult()
    seen = set()
    for result in results:
        merged.failures.extend(result.failures)
        for reason, count in result.filtered.items():
            merged.filtered[reason] = \
                merged.filtered.get(reason, 0) + count
        for record in result.records:
            if record.source_native_id in seen:
                merged._filter("duplicate_uuid")
                continue
            seen.add(record.source_native_id)
            merged.records.append(record)
    return merged


def extract_yahoo_body(html_text, summary=""):
    text, method = extract_body(html_text or "")
    if len(text) >= MIN_BODY_CHARS:
        return text, "yahoo-html-full-text", method
    return _text(summary), "yahoo-summary-only", method
