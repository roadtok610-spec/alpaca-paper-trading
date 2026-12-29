"""Finnhub market-news JSON parsing (shadow enablement Dec 29, 2026).

Ben added FINNHUB_API_KEY to Actions secrets (Dec 29, 2026
09:57 MST via Primary #pipeline ts 1798563459.890349) and
Primary assigned the shadow slice: terms/body check, dry-run
counts, Data sole review. The value lives only in that secret;
the registry carries the NAME, the workflow maps it to env,
run.py reads it from the environment and fails closed before
any fetch if it is absent. Auth rides the X-Finnhub-Token
header, never the documented ?token= query form, so the key
cannot enter a recorded feed_url, report, manifest, or log.

Shape (swagger MarketNews at finnhub.io/static/swagger.json,
read firsthand Dec 29, 2026; unauthenticated probe answered
401 {"error": "Please use an API key."}): GET /api/v1/news?
category=general returns a top-level JSON array of
{category, datetime (epoch seconds), headline, id, image,
related (comma-separated tickers), source, summary, url}.
Fixture is synthetic in that sample shape -- the key is not
readable here, so no live payload was captured; the first
shadow tick is the live count/shape check and a shape break
surfaces as feed_parse_error or counted item failures, never
silent zero records.

Identity: the Finnhub article id is the source-native ID.
Body: summary-depth only, stamped body_source=finnhub-summary
so briefs name the depth; it is not in scraper
FEED_BODY_DEPTHS, so scraping the publisher URL (robots
checked per origin) is never skipped on a summary alone --
same contract as alpaca-summary. Terms as written: every
self-serve plan is personal use only, no redistribution of
data or derived results without written approval, all data
deleted when the subscription ends; this personal paper
project fits the personal-use reading, revisit before any
real-money move, and no write dispatch may include Finnhub
records until Ben explicitly accepts storing them. Free tier
is 60 calls/minute; q15 single-category polling is 1 call
per tick. minId incremental fetching exists upstream but is
not wired: no cross-run state to carry it, and the shadow
measures the plain latest-window yield first.
"""
import json
from datetime import datetime, timezone

from .rss import FeedParseError, ParseResult, RawObservation


def _article_id(value):
    """Article id as a string, or '' if absent/unusable. Bools
    are rejected explicitly (bool is an int subclass);
    non-positive ids are not identities."""
    if isinstance(value, bool):
        return ""
    if isinstance(value, int):
        return str(value) if value > 0 else ""
    if isinstance(value, str) and value.strip().isdigit() \
            and int(value.strip()) > 0:
        return value.strip()
    return ""


def _published_iso(value):
    """Epoch seconds -> ISO-Z timestamp, or '' if unusable.

    A dateless article cannot be freshness-ranked or
    window-deduped, so an unusable stamp is a counted
    terminal failure upstream, not an empty pub_date_raw.
    """
    if isinstance(value, bool) \
            or not isinstance(value, (int, float)) \
            or value <= 0:
        return ""
    try:
        moment = datetime.fromtimestamp(value, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return ""
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _related_tickers(value):
    """Comma-separated related field -> ticker tuple, order
    preserved, duplicates removed. Non-string is noise."""
    if not isinstance(value, str):
        return ()
    seen = []
    for symbol in value.split(","):
        symbol = symbol.strip()
        if symbol and symbol not in seen:
            seen.append(symbol)
    return tuple(seen)


def parse_finnhub_news(body_bytes):
    """Parse a Finnhub market-news response into observations
    + counted terminal failures."""
    try:
        data = json.loads(body_bytes)
    except (ValueError, UnicodeDecodeError) as exc:
        raise FeedParseError("response is not valid JSON: %s" % exc)
    if not isinstance(data, list):
        raise FeedParseError(
            "response is not a news list (type: %s)"
            % type(data).__name__)
    result = ParseResult()
    for index, article in enumerate(data):
        if not isinstance(article, dict):
            result.failures.append({
                "item_index": index,
                "reason": "malformed_item",
                "field": "article",
                "terminal": True,
            })
            continue
        article_id = _article_id(article.get("id"))
        headline = article["headline"].strip() \
            if isinstance(article.get("headline"), str) else ""
        url = article["url"].strip() \
            if isinstance(article.get("url"), str) else ""
        published = _published_iso(article.get("datetime"))
        for field_name, value in (("id", article_id),
                                  ("headline", headline),
                                  ("url", url),
                                  ("datetime", published)):
            if not value:
                result.failures.append({
                    "item_index": index,
                    "reason": "missing_required_field",
                    "field": field_name,
                    "terminal": True,
                })
                break
        else:
            summary = article.get("summary")
            source = article.get("source")
            result.records.append(RawObservation(
                source_native_id=article_id,
                title=headline,
                link=url,
                description=summary.strip()
                if isinstance(summary, str) else "",
                pub_date_raw=published,
                guid=article_id,
                source_name=source.strip()
                if isinstance(source, str) else "",
                source_url="",
                tickers=_related_tickers(article.get("related")),
                body_source="finnhub-summary",
            ))
    return result
