"""Versioned source registry for the news ingestion pipeline.

One entry per feed/query with an enabled flag (default off), host,
cadence, rate limit, reconciliation class, and terms status. Google
News RSS is the only source family in PR 1; queries are enabled one
at a time. The registry file is the versioned config; changing it is
a reviewed change, not a silent tweak.
"""
import json
import os
import urllib.parse

REGISTRY_VERSION = "registry/v1"
DEFAULT_REGISTRY_PATH = os.path.join(os.path.dirname(
    os.path.abspath(__file__)), "registry.json")
GOOGLE_NEWS_BASE = "https://news.google.com/rss/search"

RECONCILIATION_CLASSES = (
    "deterministic",
    "enumerable",
    "statistical-only",
    "unreconcilable",
)

REQUIRED_FIELDS = (
    "id",
    "family",
    "kind",
    "enabled",
    "host",
    "poll_interval_minutes",
    "rate_limit_per_minute",
    "max_concurrent",
    "reconciliation",
    "terms_status",
)


class RegistryError(Exception):
    """The registry file is missing, malformed, or invalid."""


def validate_registry(data):
    """Raise RegistryError unless the registry is well formed."""
    if not isinstance(data, dict):
        raise RegistryError("registry must be a JSON object")
    if data.get("version") != REGISTRY_VERSION:
        raise RegistryError("unsupported registry version %r (expected %r)"
                            % (data.get("version"), REGISTRY_VERSION))
    sources = data.get("sources")
    if not isinstance(sources, list) or not sources:
        raise RegistryError("registry needs a non-empty 'sources' list")
    seen = set()
    for entry in sources:
        if not isinstance(entry, dict):
            raise RegistryError("each source must be an object")
        for field in REQUIRED_FIELDS:
            if field not in entry:
                raise RegistryError("source %r missing field %r"
                                    % (entry.get("id"), field))
        if entry["id"] in seen:
            raise RegistryError("duplicate source id %r" % entry["id"])
        seen.add(entry["id"])
        if entry["reconciliation"] not in RECONCILIATION_CLASSES:
            raise RegistryError(
                "source %r has unknown reconciliation class %r"
                % (entry["id"], entry["reconciliation"]))
        if not isinstance(entry["rate_limit_per_minute"], (int, float)) \
                or entry["rate_limit_per_minute"] <= 0:
            raise RegistryError(
                "source %r needs a positive rate_limit_per_minute"
                % entry["id"])
        if entry["enabled"] and not entry.get("query"):
            raise RegistryError(
                "enabled source %r needs a query" % entry["id"])
        if entry["family"] == "google-news" and not entry.get("query"):
            raise RegistryError(
                "google-news source %r needs a query" % entry["id"])


def load_registry(path=None):
    """Load and validate the registry (default: registry.json here)."""
    path = path or DEFAULT_REGISTRY_PATH
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise RegistryError("cannot load registry %r: %s" % (path, exc))
    validate_registry(data)
    return data


def enabled_sources(registry):
    """Sources with enabled=true, in registry order."""
    return [s for s in registry["sources"] if s.get("enabled")]


def feed_url(entry):
    """Build the feed URL for a registry entry (Google News RSS)."""
    if entry["family"] != "google-news":
        raise RegistryError("no feed URL builder for family %r"
                            % entry["family"])
    params = {
        "q": entry["query"],
        "hl": entry.get("hl", "en-US"),
        "gl": entry.get("gl", "US"),
        "ceid": entry.get("ceid", "US:en"),
    }
    return GOOGLE_NEWS_BASE + "?" + urllib.parse.urlencode(
        params, safe=":")
