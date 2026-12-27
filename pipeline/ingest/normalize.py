"""Structural normalization: raw observations -> normalized records.

Structural only — identity, provenance, timestamps with precision
preserved, source/registry/code versions. No AI and no semantic
judgement at ingest. A version edit is a new linked version with its
own timestamp, never a silent refresh inheriting the original
published-at.

Identity vs attribution: `source` is the source family and record_id
is family-level (the same story via two queries of one family is one
record); the registry `source_id` that fetched the item and the
outlet name/url from the feed's <source> element are stamped in
provenance (normalized) and as fields (raw), because publisher
identity is load-bearing for the semantic handoff.
"""
from .canonical import (
    CANONICALIZER_VERSION,
    CONTENT_HASH_VERSION,
    InvalidUrlError,
    canonicalize_url,
    content_hash,
    record_id,
)
from .rss import pub_date_precision

SCHEMA_VERSION = "normalized/v1"
CODE_VERSION = "ingest/v1"


def require_source_id(source_id):
    if not source_id or not source_id.strip():
        raise ValueError(
            "source_id is required: registry attribution must never "
            "be blank")
    return source_id


def build_raw_observation(observation, *, source, feed_url, fetched_at,
                          source_id):
    """The raw layer keeps the observation verbatim (plus identity).

    A malformed link is retained verbatim with record_id=None and
    malformed_link=True (PR 2, Data nit on PR #276): raw is the
    replayable record, so a later canonicalizer fix can recover the
    item instead of it existing only inside a failure detail string.
    The normalized layer still excludes it as a terminal failure.
    """
    require_source_id(source_id)
    try:
        canonical_url = canonicalize_url(observation.link)
    except InvalidUrlError:
        rid, malformed = None, True
    else:
        rid = record_id(source, observation.source_native_id,
                        canonical_url)
        malformed = False
    return {
        "record_id": rid,
        "malformed_link": malformed,
        "source": source,
        "source_id": source_id,
        "outlet_name": observation.source_name,
        "outlet_url": observation.source_url,
        "source_native_id": observation.source_native_id,
        "feed_url": feed_url,
        "fetched_at": fetched_at,
        "title": observation.title,
        "link": observation.link,
        "description": observation.description,
        "pub_date_raw": observation.pub_date_raw,
        "guid": observation.guid,
        "tickers": list(observation.tickers),
        "body_source": observation.body_source,
    }


def build_normalized_record(observation, *, source, feed_url, fetched_at,
                            registry_version, source_id, version=1,
                            previous_version=None):
    """Build one normalized record (schema normalized/v1)."""
    require_source_id(source_id)
    canonical_url = canonicalize_url(observation.link)
    digest = content_hash(observation.title, observation.description)
    return {
        "record_id": record_id(source, observation.source_native_id,
                               canonical_url),
        "schema_version": SCHEMA_VERSION,
        "source": source,
        "source_native_id": observation.source_native_id,
        "canonical_url": canonical_url,
        "content_hash": digest,
        "content_hash_version": CONTENT_HASH_VERSION,
        "canonicalizer_version": CANONICALIZER_VERSION,
        "title": observation.title,
        "snippet": observation.description,
        "published_at_raw": observation.pub_date_raw,
        "published_at_precision": pub_date_precision(
            observation.pub_date_raw),
        "fetched_at": fetched_at,
        "version": version,
        "previous_version": previous_version,
        "registry_version": registry_version,
        "code_version": CODE_VERSION,
        "tickers": list(observation.tickers),
        "provenance": {
            "source_id": source_id,
            "outlet_name": observation.source_name,
            "outlet_url": observation.source_url,
            "feed_url": feed_url,
            "feed_item_guid": observation.guid,
            # Summary-depth vs full-text provenance (Alpaca News
            # include_content, Dec 27, 2026); empty when the
            # feed carries no such distinction.
            "body_source": observation.body_source,
        },
    }
