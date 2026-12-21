"""Structural normalization: raw observations -> normalized records.

Structural only — identity, provenance, timestamps with precision
preserved, source/registry/code versions. No AI and no semantic
judgement at ingest. A version edit is a new linked version with its
own timestamp, never a silent refresh inheriting the original
published-at.
"""
from .canonical import (
    CANONICALIZER_VERSION,
    CONTENT_HASH_VERSION,
    canonicalize_url,
    content_hash,
    record_id,
)
from .rss import pub_date_precision

SCHEMA_VERSION = "normalized/v1"
CODE_VERSION = "ingest/v1"


def build_raw_observation(observation, *, source, feed_url, fetched_at):
    """The raw layer keeps the observation verbatim (plus identity)."""
    canonical_url = canonicalize_url(observation.link)
    return {
        "record_id": record_id(source, observation.source_native_id,
                               canonical_url),
        "source": source,
        "source_native_id": observation.source_native_id,
        "feed_url": feed_url,
        "fetched_at": fetched_at,
        "title": observation.title,
        "link": observation.link,
        "description": observation.description,
        "pub_date_raw": observation.pub_date_raw,
        "guid": observation.guid,
    }


def build_normalized_record(observation, *, source, feed_url, fetched_at,
                            registry_version, version=1,
                            previous_version=None):
    """Build one normalized record (schema normalized/v1)."""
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
        "tickers": [],
        "provenance": {
            "feed_url": feed_url,
            "feed_item_guid": observation.guid,
        },
    }
