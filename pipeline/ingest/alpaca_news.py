"""Alpaca News API JSON parsing (Phase 5b; wiring Dec 26, 2026).

Registered disabled in registry.json with the secret NAMES Ben will
set (ALPACA_NEWS_API_KEY_ID / ALPACA_NEWS_API_SECRET_KEY); nothing
polls data.alpaca.markets until Ben confirms the secrets are set
and the flip PR enables it (values never live in code, the
registry, logs, or reports — the run reads them from the
environment and fails closed before any fetch if they are absent).
Fixture-first per the source-introduction protocol: parser +
synthetic fixture land before any live poll; shadow-counting comes
later in dry runs. The live trading path (news_ingest.py) is
untouched; this is the parallel ingest the plan calls for.

Identity: the Alpaca article id is the source-native ID, same
contract as news_store.json in the old pipeline. Symbols are
structurally present tickers, carried through to the normalized
record. Known coverage gaps stay documented, not papered over: no
crypto news, partial analyst-action coverage (DATA.md).

Pagination: one page per poll (limit 50). If the API returns a
next_page_token, that truncation is surfaced as
next_page_token_present on the parse result and in the run report —
never silently recorded as a complete fetch (the old pipeline's
#252 lesson). The token itself is not retained.
"""
import json

from .rss import FeedParseError, ParseResult, RawObservation


def _clean_symbols(value):
    """Symbols list -> tuple of non-blank strings, order preserved,
    duplicates removed. Non-list / non-string entries are metadata
    noise, filtered rather than failing the article."""
    if not isinstance(value, list):
        return ()
    seen = []
    for symbol in value:
        if isinstance(symbol, str) and symbol.strip() \
                and symbol.strip() not in seen:
            seen.append(symbol.strip())
    return tuple(seen)


def _article_id(value):
    """Article id as a string, or '' if absent/unusable. Bools are
    rejected explicitly (bool is an int subclass); non-positive
    ids are not identities (#279 carried nit)."""
    if isinstance(value, bool):
        return ""
    if isinstance(value, int):
        return str(value) if value > 0 else ""
    if isinstance(value, str) and value.strip().isdigit() \
            and int(value.strip()) > 0:
        return value.strip()
    return ""


def parse_alpaca_news(body_bytes):
    """Parse an Alpaca News response into observations + failures."""
    try:
        data = json.loads(body_bytes)
    except (ValueError, UnicodeDecodeError) as exc:
        raise FeedParseError("response is not valid JSON: %s" % exc)
    if not isinstance(data, dict) \
            or not isinstance(data.get("news"), list):
        raise FeedParseError(
            "response has no 'news' list (keys: %s)"
            % (sorted(data) if isinstance(data, dict) else type(data)))
    result = ParseResult(
        next_page_token_present=bool(data.get("next_page_token")))
    for index, article in enumerate(data["news"]):
        if not isinstance(article, dict):
            result.failures.append({
                "item_index": index,
                "reason": "malformed_item",
                "field": "article",
                "terminal": True,
            })
            continue
        article_id = _article_id(article.get("id"))
        headline = (article.get("headline") or "").strip() \
            if isinstance(article.get("headline"), str) else ""
        url = (article.get("url") or "").strip() \
            if isinstance(article.get("url"), str) else ""
        created_raw = article.get("created_at")
        created = created_raw.strip() \
            if isinstance(created_raw, str) else ""
        # created_at is required (#279 carried nit): a dateless
        # article cannot be freshness-ranked or window-deduped,
        # so it is a counted terminal failure, not a record with
        # an empty pub_date_raw.
        for field_name, value in (("id", article_id),
                                  ("headline", headline),
                                  ("url", url),
                                  ("created_at", created)):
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
                pub_date_raw=created,
                guid=article_id,
                source_name=source.strip()
                if isinstance(source, str) else "",
                source_url="",
                tickers=_clean_symbols(article.get("symbols")),
            ))
    return result
