"""Canonicalizer v1: versioned URL canonicalization + content hashing.

Dedupe keys (design §6): source item ID, canonical URL, and a
versioned content hash (SHA-256 of normalized title+body). The content
hash is a dedupe key, not literal identity; the canonical URL and
source item ID are stored alongside, never as sole keys. Version bumps
are prospective and segment all derived statistics.
"""
import hashlib
import re
import unicodedata
import urllib.parse

CANONICALIZER_VERSION = "canonicalizer/v1"
CONTENT_HASH_VERSION = "content-hash/v1"

# Query parameters that carry tracking, not identity. Stripped so the
# same story arriving through different campaigns canonicalizes alike.
class InvalidUrlError(ValueError):
    """A link cannot be canonicalized (malformed port/host/scheme).

    Callers turn this into a terminal per-item failure with a reason;
    it must never kill a whole run.
    """


TRACKING_PARAMS = frozenset({
    "utm_source", "utm_medium", "utm_campaign", "utm_term",
    "utm_content", "utm_id", "gclid", "gclsrc", "fbclid", "msclkid",
    "mc_cid", "mc_eid", "_ga", "_gl", "vero_id", "yclid", "dclid",
})


def canonicalize_url(url):
    """Canonical form of a URL under canonicalizer v1.

    Lowercase scheme/host, drop the default port, strip userinfo, the
    fragment, and tracking parameters, sort the remaining query
    parameters, and drop a trailing slash (except on the root path).
    Raises InvalidUrlError on a malformed link (bad port, bad/missing
    host, unsupported scheme) so callers can record a terminal
    per-item failure instead of dying.
    """
    try:
        parsed = urllib.parse.urlparse(url.strip())
        # .port raises ValueError on a malformed/out-of-range port;
        # .hostname raises on a malformed bracketed host.
        port = parsed.port
        host = parsed.hostname.lower() if parsed.hostname else ""
    except ValueError as exc:
        raise InvalidUrlError("malformed link %r: %s" % (url, exc))
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https") or not host:
        raise InvalidUrlError(
            "malformed link %r: scheme/host missing or unsupported"
            % (url,))
    if (scheme == "https" and port == 443) or \
            (scheme == "http" and port == 80):
        port = None
    # Userinfo is never identity and never kept: credentials embedded
    # in a feed link must not survive into stored records.
    # IPv6 literals keep their brackets.
    netloc = "[%s]" % host if ":" in host else host
    if port is not None:
        netloc = "%s:%d" % (netloc, port)
    path = parsed.path or "/"
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")
    query = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    kept = sorted((k, v) for k, v in query
                  if k not in TRACKING_PARAMS
                  and not k.startswith("utm_"))
    query_string = urllib.parse.urlencode(kept)
    return urllib.parse.urlunparse(
        (scheme, netloc, path, "", query_string, ""))


def _normalize_text(text):
    """Whitespace-collapsed, NFC-normalized text for hashing."""
    if text is None:
        return ""
    text = unicodedata.normalize("NFC", text)
    return re.sub(r"\s+", " ", text).strip()


def content_hash(title, body):
    """Versioned content hash: sha256 of normalized title + body."""
    normalized = _normalize_text(title) + "\n" + _normalize_text(body)
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    return "sha256:" + digest


def record_id(source, source_native_id, canonical_url):
    """Stable observation identity for a source item.

    Identity is separate from the dedupe keys: the same record_id
    with a changed content hash is a new linked version, never a
    silent refresh. `source` is the source FAMILY (e.g. "google-news"),
    deliberately: record identity is family-level, so the same story
    arriving via two queries of one family is one record. The registry
    source_id that actually fetched it is stamped in provenance, so
    query attribution never needs a manifest join.
    """
    material = "\x00".join((source, source_native_id, canonical_url))
    return hashlib.sha256(material.encode("utf-8")).hexdigest()
