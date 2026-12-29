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

Body: include_content=true (Ben ruling Dec 27, 2026, via Data
#pipeline ts 1798392009.375179). Cycle-6 evidence: every Alpaca
survivor's canonical URL resolved to a wrong page (profile/index/
unrelated), raw link == canonical_url, so the wrongness is
upstream, not the scraper; Data's live API probe returned the
exact article's content (summary-depth paragraph, 305-615 chars
on the six failed survivors, not full primary text). The content
is stored as the record description/snippet with
body_source="alpaca-include-content" so briefs name the depth,
and triage materializes a bodies/ entry from the record
(summary-depth stamp carried through) instead of fetching. Absent/
blank content falls back to summary with
body_source="alpaca-summary" (scraping not skipped on summary
alone). Fixture remains synthetic; the first dry-run tick after
merge is the live check on snippet lengths/body_source counts.

Pagination: bounded to the last tick (pagination.py; Primary
ruling #pipeline ts 1798513727.664059). The parser retains a
usable next_page_token on the parse result, in memory only, so
run.py can follow it within the same tick up to the registry
max_pages cap; the token never enters a report, manifest, or
log. next_page_token_present is final-page semantics only: it
records whether the last fetched page returned a token, which
is routinely true on a reached_boundary stop (an older page
exists beyond the overlap item), so it is NOT a truncation /
overflow signal — cite pagination.truncated / stop_reason for
truncation (Data nit on #351, #prs ts 1798519569.249399).
A present-but-unusable token (non-string/blank) sets
present without a followable token, so run.py counts it as
invalid_page_token truncation instead of guessing.
"""
import html
import json
import re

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

def _content_text(value):
    """include_content body as plain text, or '' if unusable.

    Content may arrive as a plain summary paragraph (Data's live
    probe) or HTML-wrapped; tags are stripped and entities
    unescaped only when markup is present, text otherwise
    verbatim. Whitespace is collapsed so the stored snippet and
    its content hash are stable across formatting noise.
    """
    if not isinstance(value, str) or not value.strip():
        return ""
    text = value.strip()
    # Tag-like opener required (Data nit 3 on #331): plain text
    # like "guidance <$5B, >$4B" is not markup and must not lose
    # the span between the angle brackets. Entities unescape in
    # both branches.
    if re.search(r"<[a-zA-Z/]", text):
        text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", text)
        text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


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
    raw_token = data.get("next_page_token")
    result = ParseResult(
        next_page_token_present=bool(raw_token),
        next_page_token=(raw_token.strip()
                         if isinstance(raw_token, str)
                         and raw_token.strip() else ""))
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
            content = _content_text(article.get("content"))
            if content:
                description, body_source = \
                    content, "alpaca-include-content"
            else:
                description = summary.strip() \
                    if isinstance(summary, str) else ""
                body_source = "alpaca-summary"
            result.records.append(RawObservation(
                source_native_id=article_id,
                title=headline,
                link=url,
                description=description,
                pub_date_raw=created,
                guid=article_id,
                source_name=source.strip()
                if isinstance(source, str) else "",
                source_url="",
                tickers=_clean_symbols(article.get("symbols")),
                body_source=body_source,
            ))
    return result
