"""Parser/scraper core: body fetch for headline survivors only.

Headline-first design record (Dec 23, 2026, Ben direction via
Primary; scraper build released, R2 writes still Ben-gated) section
5: the scraper is invoked each run on headline survivors only, is
universal (every article whose feed/API does not ship the body, any
news site, no per-outlet allowlist), complies with robots.txt, does
no paywall or bot-wall circumvention, and counts failures with a
reason per outlet -- never silently, so coverage bias toward
scrape-friendly sites is measured, not hidden. Extracted bodies are
stored with provenance (source URL, fetched-at, extractor version)
at ``bodies/<date>/<article_id>.txt`` where <date> is the UTC fetch
date. Short retention and the deletion lifecycle bound the posture;
the funnel must not be load-bearing on scraped bodies alone.

This module is the core only: no workflow, no registry change, no
real R2 writer. The transport is injected and must NOT follow
redirects itself -- it returns ``(status, headers, body)`` for the
exact URL requested, and this module follows at most
``MAX_REDIRECTS`` hops manually, re-checking robots.txt for every
hop's origin before requesting it. (The feed fetcher's
UrllibTransport follows redirects inside urllib, so the Actions
wiring PR must supply a no-follow transport; feeding a following
transport here would skip the per-hop robots check.) Tests use
fakes; nothing here touches the network by itself.

Dormancy: ``dry_run`` defaults to True and holds by construction,
not by writer choice: a dry run refuses any writer that is not the
null writer (or a recording subclass of it) before any fetch, and
refuses a writer declaring itself real even then. The null writer
records would-be bodies and writes nothing (``writes_attempted``
stays 0). ``dry_run=False`` fails closed unless the writer
explicitly declares itself a real R2 writer (writer.R2Writer,
constructed only behind both write gates), so a wiring mistake
cannot turn this core into a live writer.

SSRF floor: literal loopback/private/link-local/reserved/multicast
IPs, localhost (including trailing-dot and subdomain forms),
dotless/internal-suffix hostnames, and all-numeric host forms that
are not canonical IPs (``2130706433``, ``0177.0.0.1``,
``0x7f000001``, ``127.1``) are rejected for the initial URL, every
redirect hop, and robots.txt redirects. That is only the literal
floor: DNS-resolution/rebinding defence (resolve, reject non-public
answers, and connect to the checked address) and a response-size
limit are duties of the wiring transport, which must also keep the
no-follow contract above so this module re-validates every hop.

Caps arithmetic (design section 5: batching must be shown). A body
is one object at ``bodies/<date>/<article_id>.txt`` -- the deletion
lifecycle deletes per article, so bodies cannot be batched into a
shared object without breaking that contract. One scraped body is
therefore exactly one Put attempt (and one Class A attempt, one
bytes charge) through the writer's reserve-before-request caps.
100 survivors would need 100 Puts, over the settled 80 Put/run
cap, so the scrape budget is derived from the caps counter before
any fetch: at most ``min(Put remaining, Class A remaining)``
bodies are stored, and survivors beyond the budget are reported
``deferred_cap`` unfetched -- never fetched-then-dropped, and never
silently skipped. Only a stored body charges the budget: a counted
failure (robots, paywall, throttle) uses no Put, so it does not
consume one either. Robots.txt and article GETs are not R2 operations
and charge no Class A/B; they are counted separately in the report
so host load is visible.

Google News decode (Dec 24, 2026; Ben's explicit terms ruling
via Primary, which supersedes the direct-outlet-RSS ruling and
the earlier #306 mechanism guesses -- CBMi decode and
interstitial parse, both BLOCKed by Data after live probes).
A ``news.google.com`` survivor URL is decoded FIRST, before any
robots check, with the vendored batchexecute decoder in
``gnews_decoder.py`` (upstream SSujitX/google-news-url-decoder
v0.2.2, MIT). Decode requests are not robots-gated -- they fetch
Google's own splash page for the signature the RPC needs -- and
the robots check then runs against the resolved publisher URL,
exactly as for a direct publisher link. A decode failure is a
counted reason (``signature_missing`` / ``rpc_shape_changed`` /
``decode_429`` / ``decode_failed``), never relabelled
``robots_disallowed``. Provenance records both URLs: the stored
body carries ``source_url`` (the Google token URL) and
``decoded_url`` (the resolved publisher URL). The report carries
a ``decode`` section -- attempted / resolved / failed by reason
over survivors only -- and a cycle where resolution collapses
(0 resolved) is a named ``decode_collapse`` breakage signal with
the dominant reason, not a buried count. Decode pacing is
sequential with 429 backoff (5s, then 10s) and a 5s floor
between successive survivors' decode starts; decoder requests
are not paced by any publisher's robots Crawl-delay, which
applies only at the resolved publisher origin, after decode.

Feed-body survivors (Ben ruling Dec 27, 2026, via Data
#pipeline ts 1798393795.969899, uniformity confirmed
ts 1798397172.615419): Benzinga RSS description (verified
full text, body_source=benzinga-rss-full-text) and Alpaca News
include_content (summary-depth, body_source=
alpaca-include-content) already carry the body in the ingest
record, and fetching either is wrong (Benzinga 12/12 bot-wall
403; Alpaca canonical URLs resolve to wrong pages). Triage
therefore materializes a bodies/<date>/<article_id>.txt entry
from the record for ranked-pool items only -- one Put per pool
item, zero publisher fetch, delete-on-reject uniform, brief
Body filepath points at a real bodies/ key. This supersedes
#331's never-Put body_in_record. Provenance depth survives
materialization: the stored header and the result carry
body_source + body_depth (full_text vs summary), so an Alpaca
summary never reads as full text because it has a bodies/ key.
Counters are split (Data nits 1-2 on #331, re-derived):
materialization is not a fetch attempt (never in attempted /
fetch_rate / throttle denominators), it consumes Put budget
(stored_so_far) and counts fetchable toward the wave target
(fetchable_so_far); the stop checks run before materializing,
so a feed body ranked after the target is
not_attempted_target_reached, never a free overshoot.
Idempotency (Data/QA pins): an existing bodies/ key whose
header content_hash matches the record's is
body_materialized_existing -- no Put, no Put-budget charge,
still fetchable; a changed content_hash re-materializes
(overwrite) rather than serving the stale body.

EDGAR filing-index survivors (Dec 25, 2026 cycle-1 blocker): an
EDGAR record's canonical URL is the SEC filing-index page, and
extracting it stored the index itself -- primary document and
EX-99.1 exhibit never read, EDGAR curation yield zero. A
survivor URL matching the filing-index shape
(``/Archives/edgar/data/<cik>/<accession>/<accession>-index.htm``)
therefore fetches the complete-submission ``.txt`` for the same
accession instead (one robots-checked fetch, same redirect
rules; sec.gov robots allows ``/Archives/edgar/data``) and
extracts the primary document (8-K/8-K/A/6-K/6-K/A, plus --
Dec 29, 2026, QA, dormant ahead of any Form 4/13D registration
-- Form 4/4/A and Schedule 13D/13D/A under both the current
``SCHEDULE 13D`` label and the pre-Dec-2024 ``SC 13D`` label;
Schedule 13G stays out of scope, matching the registry
``EDGAR_FORM_TYPES`` pin) plus the EX-99.1/EX-99 exhibit from
its SGML ``<DOCUMENT>`` sections. Form 4 and current Schedule
13D primaries are structured XML (``ownershipDocument`` /
beneficial-ownership XML), not HTML prose: an XML section is
rendered as ``path/to/leaf: value`` lines so field names
survive into the stored body -- tag-stripping would leave bare
values Data cannot attribute (which number is shares, which is
price). EX-24 powers of attorney and other exhibits are never
extracted. Nothing here registers/enables/polls a Form 4/13D
source; the named filing-body test and registration remain
gated as recorded in the README.
concatenated under per-document headers in one stored body.
XBRL/graphic/other exhibit sections are never extracted. A
submission with no primary/exhibit section is a counted
``edgar_no_primary_document`` failure -- the index page is
never stored as a body. SEC fair access requires a declared
contact: the caller threads ``user_agent_contact`` (the
USER_AGENT_CONTACT Actions secret, same value ingest uses),
sent only to sec.gov hosts and never stored in the body or
report; an EDGAR-index survivor without a usable contact
fails closed counted ``edgar_contact_missing`` before any
fetch, mirroring ingest. A direct sec.gov document URL (not
an index page) scrapes normally.
"""
import ipaddress
import json
import math
import re
import time
import urllib.parse
from datetime import datetime, timezone
from html.parser import HTMLParser

from .caps import CLASS_A_PER_RUN, PUT_PER_RUN, CapExceeded
from .gnews_decoder import (
    INTER_SURVIVOR_PACING_SECONDS, GoogleNewsDecoder,
    is_google_news_url)
from .writer import NullWriter, WritePathUnavailable

EXTRACTOR_VERSION = "body-extractor/v2"
FEED_BODY_MATERIALIZER_VERSION = "feed-body-materializer/v1"
# body_source -> provenance depth carried through
# materialization. Benzinga snippet is verified full text;
# Alpaca include_content is summary-depth only.
FEED_BODY_DEPTHS = {
    "benzinga-rss-full-text": "full_text",
    "zero-hedge-rss-full-text": "full_text",
    "thestreet-rss-full-text": "full_text",
    "business-insider-atom-full-text": "full_text",
    "alpaca-include-content": "summary",
}
USER_AGENT = "alpaca-paper-trading-news-ingest/1.0"
# The product token robots.txt groups are matched against.
ROBOTS_TOKEN = "alpaca-paper-trading-news-ingest"
MAX_REDIRECTS = 3
# Below this many extracted characters a page is a snippet, a
# paywall teaser, or a JS shell -- not a body Data can full-read.
MIN_BODY_CHARS = 200
# A declared Crawl-delay above this defers the article unfetched
# (counted crawl_delay_exceeded) rather than stalling the run or
# fetching earlier than the host declared.
MAX_CRAWL_DELAY_SECONDS = 60

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


class ScraperError(Exception):
    """The survivor list itself is malformed (not a per-article
    failure): duplicates or unusable IDs fail loudly, zero fetches,
    mirroring headline triage -- a body must never land under a
    guessed or duplicated article_id."""

# Transport-error detail (Primary assignment #pipeline ts
# 1798769158.791019): a transport_error persists the bounded,
# sanitized exception class + truncated message so timeout vs
# connection-reset vs masked status is distinguishable from
# scrape-results/v2. No headers, no credentials: credential-
# shaped values and URL userinfo are redacted before the
# message is truncated, control characters collapse to spaces.
TRANSPORT_ERROR_MESSAGE_MAX = 300
# Credential shapes pinned by Data/QA BLOCK on PR #416
# (#prs ts 1798789568.629289 / 1798790202.087389): the
# Authorization branch consumes scheme + credential (Basic,
# not only Bearer), quoted keys/values match (headers-dict
# repr), and Cookie consumes every name=value pair, not
# just the first. A quoted value is consumed whole.
_TRANSPORT_AUTH_RE = re.compile(
    r"(?i)(['\"]?authorization['\"]?\s*[:=]\s*)"
    r"(?:'[^']*'|\"[^\"]*\"|"
    r"(?:[A-Za-z][A-Za-z0-9_-]*\s+)?[^\s'\"]+)")
_TRANSPORT_COOKIE_RE = re.compile(
    r"(?i)(['\"]?(?:set-)?cookie['\"]?\s*[:=]\s*)"
    r"(?:'[^']*'|\"[^\"]*\"|"
    r"[^\s;,'\"]+(?:\s*;\s*[^\s;,'\"=]+=[^\s;,'\"]*)*)")
_TRANSPORT_SECRET_RE = re.compile(
    r"(?i)(['\"]?(?:api[_-]?key|access[_-]?token|token|"
    r"secret|password)['\"]?\s*[:=]\s*)"
    r"(?:'[^']*'|\"[^\"]*\"|[^\s'\"]+)")
_TRANSPORT_BEARER_RE = re.compile(r"(?i)\bbearer\s+\S+")
_TRANSPORT_USERINFO_RE = re.compile(
    r"(https?://)[^/@\s]+@")
_TRANSPORT_CLASS_RE = re.compile(r"[^A-Za-z0-9_.]")


def transport_error_detail(exc):
    """(class, message-or-None) for a transport exception."""
    cls = type(exc)
    name = "%s.%s" % (cls.__module__, cls.__qualname__)
    # Truncation must not end on a dot: the scrape-results
    # validator rejects a trailing-dot class name.
    name = _TRANSPORT_CLASS_RE.sub("", name)[:100] \
        .rstrip(".") or "UnknownTransportError"
    try:
        message = str(exc)
    except Exception:
        message = ""
    message = _TRANSPORT_AUTH_RE.sub(
        r"\1[redacted]", message)
    message = _TRANSPORT_COOKIE_RE.sub(
        r"\1[redacted]", message)
    message = _TRANSPORT_SECRET_RE.sub(
        r"\1[redacted]", message)
    message = _TRANSPORT_BEARER_RE.sub(
        "Bearer [redacted]", message)
    message = _TRANSPORT_USERINFO_RE.sub(r"\1[redacted]@",
                                         message)
    message = " ".join(message.split())
    message = "".join(
        ch if ch.isprintable() else " " for ch in message)
    message = " ".join(message.split())
    return name, (message[:TRANSPORT_ERROR_MESSAGE_MAX]
                  or None)



def body_key(date_str, article_id):
    """bodies/<YYYY-MM-DD>/<article_id>.txt, validated not sanitised."""
    try:
        datetime.strptime(date_str, "%Y-%m-%d")
    except (TypeError, ValueError):
        raise ScraperError("date %r is not YYYY-MM-DD" % (date_str,))
    if not isinstance(article_id, str) or not _ID_RE.match(article_id) \
            or ".." in article_id:
        raise ScraperError(
            "article_id %r is not well-formed; refusing rather than "
            "sanitising it into a different ID" % (article_id,))
    return "bodies/%s/%s.txt" % (date_str, article_id)


# --- EDGAR filing-index resolution ----------------------------------
#
# Shape probed live Dec 25, 2026 against a real accession's
# complete submission: <SEC-DOCUMENT> header, then per-document
# <DOCUMENT> sections carrying <TYPE>, <SEQUENCE>, <FILENAME>,
# optional <DESCRIPTION>, and <TEXT>...</TEXT> (HTML, often
# XBRL-wrapped, or plain text). Document TYPE is authoritative
# for primary vs exhibit -- filename heuristics are not.

_EDGAR_INDEX_RE = re.compile(
    r"^/Archives/edgar/data/\d+/\d+/"
    r"(\d{10}-\d{2}-\d{6})-index\.html?$")
_EDGAR_PRIMARY_TYPES = frozenset({
    "8-K", "8-K/A", "6-K", "6-K/A",
    # Dormant ahead of Form 4/13D registration (Dec 29, 2026):
    # current SCHEDULE 13D label + legacy SC 13D label, never 13G.
    "4", "4/A",
    "SCHEDULE 13D", "SCHEDULE 13D/A", "SC 13D", "SC 13D/A",
})
_EDGAR_EXHIBIT_TYPES = frozenset({"EX-99.1", "EX-99"})
_EDGAR_DOCUMENT_RE = re.compile(
    r"<DOCUMENT>\s*"
    r"<TYPE>([^<\n]+)\n"
    r"(?:<SEQUENCE>[^<\n]*\n)?"
    r"(?:<FILENAME>([^<\n]*)\n)?"
    r"(?:<DESCRIPTION>[^<\n]*\n)?"
    r"<TEXT>(.*?)</TEXT>\s*</DOCUMENT>",
    re.IGNORECASE | re.DOTALL)


def edgar_submission_url(url):
    """Complete-submission .txt URL for a filing-index URL, else
    None. Pure URL-shape match on sec.gov hosts only; the
    accession in the filename must be the one the directory
    names, so a lookalike path never rewrites."""
    try:
        parts = urllib.parse.urlparse(url)
    except (TypeError, ValueError):
        return None
    if parts.hostname not in ("www.sec.gov", "sec.gov"):
        return None
    match = _EDGAR_INDEX_RE.match(parts.path or "")
    if not match:
        return None
    accession = match.group(1)
    directory = parts.path.rsplit("/", 1)[0]
    if directory.rsplit("/", 1)[-1] != accession.replace("-", ""):
        return None
    return urllib.parse.urlunparse(
        (parts.scheme, parts.netloc,
         "%s/%s.txt" % (directory, accession), "", "", ""))


# Real Form 4 / Schedule 13D schemas nest well under this; the
# bound exists so pathologically nested XML (which ElementTree
# parses happily at any depth) cannot raise RecursionError out
# of the walk or expand into unbounded path prefixes. Exceeding
# it returns None, i.e. the same plain-text fallback as
# unparseable XML -- never a partial render that looks complete.
# The bound counts rendered element levels including the root:
# exactly _EDGAR_XML_MAX_DEPTH levels render, one more falls
# back. Every fallback is stamped with its reason on the
# document (xml_fallback) and counted in the scrape result
# (edgar_xml_fallbacks), so the fallback rate is measurable
# downstream instead of indistinguishable from a clean render
# except by content shape (Data #365 nit, Dec 29 2026).
_EDGAR_XML_MAX_DEPTH = 64


def _edgar_xml_render(text):
    """Render a structured-XML primary (Form 4 ownershipDocument,
    Schedule 13D beneficial-ownership XML) as field lines.

    Leaf elements become ``path/to/leaf: value`` in document
    order, repeats kept (each transaction/footnote is its own
    line set), namespaces stripped. Attributes render as
    ``path/to/leaf@attr: value`` lines ahead of the element's
    own value, so footnote linkage survives at both ends
    (``footnote@id: F1`` and the empty ``footnoteId@id: F1``
    reference, which has no text value of its own). Returns
    None when the payload is not parseable XML or nests past
    ``_EDGAR_XML_MAX_DEPTH``, so the caller falls back to the
    plain-text path rather than dropping the section or
    storing a truncated render.

    Returns (rendered_or_None, fallback_reason_or_None) where
    the reason is ``xml_unparseable``, ``xml_depth_exceeded``
    or ``xml_empty`` (parsed but rendered no field lines)."""
    import xml.etree.ElementTree as ET
    payload = text.strip()
    # Complete submissions wrap the XML in <XML>...</XML>.
    if payload[:5].upper() == "<XML>":
        payload = payload[5:]
        if payload[-6:].upper() == "</XML>":
            payload = payload[:-6]
    try:
        root = ET.fromstring(payload.strip())
    except ET.ParseError:
        return None, "xml_unparseable"
    except RecursionError:
        return None, "xml_depth_exceeded"
    lines = []

    def tag_name(tag):
        return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""

    def walk(element, path):
        # path is the parent chain; this element renders at
        # level len(path) + 1, so the bound trips past 64.
        if len(path) >= _EDGAR_XML_MAX_DEPTH:
            raise RecursionError("edgar xml nesting past bound")
        name = tag_name(element.tag)
        here = path + [name] if name else path
        prefix = "/".join(here)
        for attr, attr_value in element.attrib.items():
            attr_name = tag_name(attr)
            value = " ".join((attr_value or "").split())
            if attr_name and value:
                lines.append("%s@%s: %s" % (prefix, attr_name, value))
        children = list(element)
        value = " ".join((element.text or "").split())
        if not children:
            if value:
                lines.append("%s: %s" % (prefix, value))
            return
        if value:
            lines.append("%s: %s" % (prefix, value))
        for child in children:
            walk(child, here)
            tail = " ".join((child.tail or "").split())
            if tail:
                lines.append("%s: %s" % (prefix, tail))

    try:
        walk(root, [])
    except RecursionError:
        return None, "xml_depth_exceeded"
    rendered = "\n".join(lines)
    if not rendered:
        return None, "xml_empty"
    return rendered, None


def _edgar_xml_text(text):
    """Rendered field lines or None (see _edgar_xml_render)."""
    return _edgar_xml_render(text)[0]


def _edgar_section_text(raw):
    """(extracted text, xml_fallback_reason_or_None) of one
    DOCUMENT section's <TEXT> payload: structured XML (Form 4 /
    Schedule 13D primaries) as field lines, HTML (incl.
    XBRL-wrapped) through the normal extractor, plain text
    as-is with SGML tags dropped. The reason is set only when
    an XML-looking payload fell back to a non-XML path."""
    text = (raw or "").strip()
    lowered_head = text[:200].lower()
    if lowered_head.startswith("<xml>") \
            or lowered_head.startswith("<?xml") \
            or "<ownershipdocument" in lowered_head:
        rendered, fallback = _edgar_xml_render(text)
        if rendered:
            return rendered, None
    else:
        fallback = None
    lowered = text.lower()
    if "<html" in lowered or "<body" in lowered \
            or "<div" in lowered or "<p>" in lowered \
            or "<p " in lowered or "<table" in lowered:
        extracted, _method, _free = _extract(text)
        return extracted, fallback
    text = re.sub(r"</?[A-Za-z][^>]*>", " ", text)
    lines = [re.sub(r"\s+", " ", line).strip()
             for line in text.splitlines()]
    return "\n\n".join(line for line in lines if line), fallback


def parse_edgar_submission(text):
    """Primary + EX-99.1/EX-99 sections of a complete submission.

    Returns [{type, filename, text, xml_fallback?, empty?}] in
    filing order (primary first as filed, exhibit after),
    extracted; ``xml_fallback`` carries the fallback reason
    only when an XML-looking section took a non-XML path.
    A section whose extraction is empty is dropped unless it
    carries a fallback stamp: a stamped empty section is kept
    with ``text == ""`` and ``empty: True`` so the fallback
    stays visible/counted even when another section remains
    (Data #367 nit, Dec 29 2026) -- the caller excludes empty
    sections from the stored body and fails
    ``edgar_no_primary_document`` when none is usable. Other
    document types (XBRL EX-101.*, graphics, other exhibits)
    are never returned."""
    documents = []
    for match in _EDGAR_DOCUMENT_RE.finditer(text or ""):
        doc_type = match.group(1).strip().upper()
        if doc_type not in _EDGAR_PRIMARY_TYPES \
                and doc_type not in _EDGAR_EXHIBIT_TYPES:
            continue
        filename = (match.group(2) or "").strip()
        extracted, fallback = _edgar_section_text(match.group(3))
        if not extracted and not fallback:
            continue
        document = {"type": doc_type, "filename": filename,
                    "text": extracted}
        if fallback:
            document["xml_fallback"] = fallback
        if not extracted:
            document["empty"] = True
        documents.append(document)
    return documents


def _edgar_document_entries(documents):
    """Result/provenance entries for parsed EDGAR sections,
    stamped empty fallbacks included."""
    entries = []
    for doc in documents:
        entry = {"type": doc["type"],
                 "filename": doc["filename"]}
        if doc.get("xml_fallback"):
            entry["xml_fallback"] = doc["xml_fallback"]
        if doc.get("empty"):
            entry["empty"] = True
        entries.append(entry)
    return entries


def _edgar_fallback_counts(entries):
    fallbacks = {}
    for entry in entries:
        reason = entry.get("xml_fallback")
        if reason:
            fallbacks[reason] = fallbacks.get(reason, 0) + 1
    return fallbacks


# --- robots.txt -----------------------------------------------------
# RFC 9309 subset: groups of User-agent lines followed by Allow /
# Disallow rules and Crawl-delay. The most specific matching group
# wins (exact token beats "*"); within it the longest matching rule
# wins and Allow wins a tie. "*" and "$" pattern metacharacters are
# honoured. Anything unparseable is ignored line by line -- a broken
# robots.txt must not crash the run, and the fetch-status rules in
# _robots_for decide the fail-closed cases (401/403, 5xx).

class RobotsRules:
    def __init__(self, groups, fetch_status=None,
                 robots_url=None):
        # groups: list of (agents set, [(allow_bool, pattern)],
        # delay, invalid_delay). fetch_status is the HTTP status
        # the robots.txt fetch itself returned (None when parsed
        # from text directly), so a rule denial can be told apart
        # from a refused rules fetch in the scrape report.
        # robots_url is the final robots.txt URL fetched (after
        # redirects): with the matched user-agent group it shows
        # which file/group produced a denial (QA Reuters edge,
        # #pipeline ts 1798718157.926739).
        self._groups = groups
        self.fetch_status = fetch_status
        self.robots_url = robots_url

    def _group_for(self, token):
        """(rules, delay, invalid_delay) for token.

        Groups naming the same agent combine (RFC 9309); the exact
        token's rules beat "*". Crawl-delay is the most restrictive
        declared value among the exact groups, falling back to the
        "*" groups' delay when the exact groups declare none -- a
        specific Allow group must not silently drop a site-wide
        pacing declaration. An invalid declared delay in the
        governing groups is reported, never silently ignored.
        """
        token = token.lower()
        exact = {"found": False, "rules": [], "delay": None,
                 "invalid": False}
        star = {"found": False, "rules": [], "delay": None,
                "invalid": False}
        for agents, rules, delay, invalid in self._groups:
            bucket = exact if token in agents else \
                star if "*" in agents else None
            if bucket is None:
                continue
            bucket["found"] = True
            bucket["rules"].extend(rules)
            if delay is not None:
                bucket["delay"] = delay if bucket["delay"] is None \
                    else max(bucket["delay"], delay)
            bucket["invalid"] = bucket["invalid"] or invalid
        if exact["found"]:
            if exact["delay"] is not None or exact["invalid"]:
                return exact["rules"], exact["delay"], \
                    exact["invalid"], token
            return exact["rules"], star["delay"], \
                star["invalid"], token
        return star["rules"], star["delay"], star["invalid"], \
            ("*" if star["found"] else None)

    def matched_rule(self, url, token=ROBOTS_TOKEN):
        """(allow_bool, pattern) of the governing rule, or None
        when no rule matches (allowed by default). Longest match
        wins, Allow wins a tie (RFC 9309). The pattern rides the
        scrape report on a denial, so rule-denied is never
        inferred from a bare reason."""
        parsed = urllib.parse.urlparse(url)
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        rules, _, _, _group = self._group_for(token)
        best_len, best = -1, None
        for allow, pattern in rules:
            if not pattern:
                continue
            if _robots_pattern_matches(pattern, path):
                if len(pattern) > best_len or (
                        len(pattern) == best_len and allow):
                    best_len, best = len(pattern), (allow, pattern)
        return best

    def allowed(self, url, token=ROBOTS_TOKEN):
        matched = self.matched_rule(url, token)
        return matched is None or matched[0]

    def matched_group(self, url, token=None):
        """User-agent group governing url: our token, "*", or
        None when no group applies. Persisted with a denial so
        the record shows the rule legitimately applies to us,
        not merely that some group in the file disallows it."""
        return self._group_for(
            ROBOTS_TOKEN if token is None else token)[3]

    def crawl_delay(self, token=ROBOTS_TOKEN):
        return self._group_for(token)[1]

    def crawl_delay_group(self, token=ROBOTS_TOKEN):
        """Group that declared the governing crawl-delay.

        Distinct from matched_group when an exact-token group
        exists but declares no delay and the delay is inherited
        from "*": the delay outcome must name "*", not our
        token (Data nit Dec 31, 2026). None when no group
        applies at all.
        """
        exact_found = exact_declares = False
        star_declares = False
        for agents, _rules, delay, invalid in self._groups:
            declares = delay is not None or invalid
            if token in agents:
                exact_found = True
                exact_declares = exact_declares or declares
            elif "*" in agents:
                star_declares = star_declares or declares
        if exact_declares:
            return token
        if star_declares:
            return "*"
        return token if exact_found else None

    def crawl_delay_invalid(self, token=ROBOTS_TOKEN):
        return self._group_for(token)[2]


def _robots_pattern_matches(pattern, path):
    regex = ""
    for char in pattern:
        if char == "*":
            regex += ".*"
        elif char == "$":
            regex += "$"
        else:
            regex += re.escape(char)
    return re.match(regex, path) is not None


def parse_robots(text, fetch_status=None, robots_url=None):
    groups = []
    agents, rules, delay, invalid_delay = [], [], None, False
    seen_rule = False

    def flush():
        if agents:
            groups.append((set(agents), list(rules), delay,
                           invalid_delay))

    for raw in (text or "").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        field, value = line.split(":", 1)
        field, value = field.strip().lower(), value.strip()
        if field == "user-agent":
            if seen_rule:
                flush()
                agents, rules, delay = [], [], None
                invalid_delay, seen_rule = False, False
            agents.append(value.lower())
        elif field in ("allow", "disallow") and agents:
            seen_rule = True
            rules.append((field == "allow", value))
        elif field == "crawl-delay" and agents:
            seen_rule = True
            try:
                parsed_delay = float(value)
            except ValueError:
                parsed_delay = None
            if parsed_delay is None or parsed_delay < 0 \
                    or not math.isfinite(parsed_delay):
                # A declared delay we cannot honour as written
                # (inf/nan/negative/unparseable) is rejected and
                # reported; the caller defers unfetched rather
                # than guessing a shorter wait than declared.
                invalid_delay = True
            else:
                delay = parsed_delay if delay is None else \
                    max(delay, parsed_delay)
    flush()
    return RobotsRules(groups, fetch_status=fetch_status,
                       robots_url=robots_url)


# --- extraction -----------------------------------------------------
# Stdlib HTML parsing only: no new dependency, deterministic output.
# Preference order: JSON-LD articleBody when it is at least as long
# as the DOM extraction (many outlets ship the full text there),
# else the <article> element, else <main>, else the whole body --
# collecting paragraph/heading/list/quote/div/table-cell text
# and skipping
# script/style/nav/header/footer/aside/form furniture.

_SKIP_TAGS = frozenset(
    {"script", "style", "nav", "header", "footer", "aside", "form",
     "noscript", "svg", "button", "select", "textarea"})
# div/td/th are blocks too (v2): real earnings releases -- the
# Micron Q1 FY2027 Exhibit 99.1 fixture is the proof -- lay text
# out in divs and table cells with no p/h/li at all, and a
# paragraph-only extractor silently returned an empty body for
# them. Nested divs/cells segment like nested blocks above, so
# text is kept exactly once; nav/header/footer/aside furniture
# is still skipped whole via _SKIP_TAGS.
_BLOCK_TAGS = frozenset(
    {"p", "h1", "h2", "h3", "h4", "li", "blockquote", "pre",
     "div", "td", "th"})


class _BodyParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._scope_depth = {"article": 0, "main": 0}
        self._in_jsonld = False
        self._jsonld_chunks = []
        self.jsonld_bodies = []
        self.accessible_for_free = None
        # blocks -> [(scope, text)] in document order; scope is the
        # innermost of article/main/body the block appeared in.
        # Nested blocks (blockquote>p, li>p) flush as separate
        # segments so parent text before/after the child is kept
        # exactly once, never duplicated or dropped.
        self.blocks = []
        self._block_stack = []
        self._current_scope = None
        self._current_chunks = None

    def _scope(self):
        return "article" if self._scope_depth["article"] else \
            "main" if self._scope_depth["main"] else "body"

    def _flush_block(self):
        if self._current_chunks is not None:
            text = " ".join("".join(self._current_chunks).split())
            if text:
                self.blocks.append((self._current_scope, text))
        self._current_scope = None
        self._current_chunks = None

    def _start_segment(self):
        self._current_scope = self._scope()
        self._current_chunks = []

    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        if tag in _SKIP_TAGS:
            if tag == "script" and \
                    attr.get("type") == "application/ld+json" \
                    and self._skip_depth == 0:
                self._in_jsonld = True
                self._jsonld_chunks = []
            else:
                self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if tag in self._scope_depth:
            self._scope_depth[tag] += 1
        if tag == "br" and self._current_chunks is not None:
            self._current_chunks.append(" ")
        if tag in _BLOCK_TAGS:
            self._flush_block()
            self._block_stack.append(tag)
            self._start_segment()

    def handle_endtag(self, tag):
        if tag == "script" and self._in_jsonld:
            self._in_jsonld = False
            self._read_jsonld("".join(self._jsonld_chunks))
            return
        if tag in _SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth:
            return
        if tag in _BLOCK_TAGS and tag in self._block_stack:
            self._flush_block()
            # Pop through the matching tag: unclosed inner blocks
            # end with their parent instead of leaking.
            while self._block_stack:
                if self._block_stack.pop() == tag:
                    break
            if self._block_stack:
                # Parent block text after the nested child is a
                # fresh segment in the parent's scope.
                self._start_segment()
        if tag in self._scope_depth:
            self._scope_depth[tag] = max(
                0, self._scope_depth[tag] - 1)

    def handle_data(self, data):
        if self._in_jsonld:
            self._jsonld_chunks.append(data)
        elif self._current_chunks is not None \
                and self._skip_depth == 0:
            self._current_chunks.append(data)

    def close(self):
        super().close()
        # An unclosed final block still holds its text.
        self._flush_block()

    def _read_jsonld(self, text):
        try:
            payload = json.loads(text)
        except (ValueError, RecursionError):
            return
        stack = [payload]
        visited = 0
        while stack and visited < 10000:
            node = stack.pop()
            visited += 1
            if isinstance(node, list):
                stack.extend(node)
            elif isinstance(node, dict):
                body = node.get("articleBody")
                if isinstance(body, str) and body.strip():
                    self.jsonld_bodies.append(body.strip())
                free = node.get("isAccessibleForFree")
                if free is False or free == "False":
                    self.accessible_for_free = False
                stack.extend(node.values())


def extract_body(html_text):
    """Extract article text; returns (text, method).

    method is "json_ld", "article", "main", or "body". Text is
    blank-line-separated blocks, whitespace-collapsed. An empty
    string means nothing extractable was found -- the caller turns
    that into a counted failure, never a stored empty body.
    """
    text, method, _free = _extract(html_text)
    return text, method


def _extract(html_text):
    parser = _BodyParser()
    try:
        parser.feed(html_text or "")
        parser.close()
    except RecursionError:
        # Hostile nesting is a counted extraction failure upstream,
        # never a batch crash.
        return "", "body", parser.accessible_for_free
    # Hierarchical candidates: main includes article blocks, body
    # includes both, in document order. Prefer the narrowest scope
    # that clears the body floor -- a teaser <article> falls
    # through to a full <main> instead of short-circuiting -- and
    # otherwise take the longest candidate so the caller's
    # too-short count reflects everything extractable.
    candidates = []
    for scope, included in (("article", {"article"}),
                            ("main", {"article", "main"}),
                            ("body", {"article", "main", "body"})):
        candidates.append((scope, "\n\n".join(
            text for block_scope, text in parser.blocks
            if block_scope in included)))
    dom_method, dom_text = next(
        ((scope, text) for scope, text in candidates
         if len(text) >= MIN_BODY_CHARS),
        max(candidates, key=lambda item: len(item[1])))
    jsonld = max(parser.jsonld_bodies, key=len, default="")
    if jsonld and len(jsonld) >= len(dom_text):
        return jsonld, "json_ld", parser.accessible_for_free
    return dom_text, dom_method, parser.accessible_for_free


def _paywall_marked(html_text, parser_free):
    if parser_free is False:
        return True
    lowered = (html_text or "").lower()
    return "isaccessibleforfree" in lowered.replace(" ", "") \
        and '"false"' in lowered


# --- scrape run -----------------------------------------------------

def _origin(url):
    parsed = urllib.parse.urlparse(url)
    return "%s://%s" % (parsed.scheme, parsed.netloc)


_INTERNAL_SUFFIXES = (".local", ".internal", ".home", ".corp",
                      ".lan", ".intranet")


def _valid_http_url(url):
    """http(s) URL safe to fetch, SSRF literal floor included.

    Rejects credentials, whitespace/control/backslash parser
    differentials, localhost forms, dotless and internal-suffix
    hostnames, non-global literal IPs (loopback/private/link-local/
    reserved/multicast/unspecified, IPv4-mapped forms unwrapped),
    and all-numeric host forms that are not canonical IPs. DNS
    resolution/rebinding defence remains the wiring transport's
    duty (module docstring).
    """
    if not isinstance(url, str) or not url:
        return False
    if any(ord(char) <= 32 or ord(char) == 127 for char in url) \
            or "\\" in url:
        return False
    try:
        parsed = urllib.parse.urlparse(url)
        port = parsed.port
        hostname = parsed.hostname
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https") or not hostname \
            or parsed.username or parsed.password or port == 0:
        return False
    host = hostname.lower().rstrip(".")
    if not host or "_" in host or "%" in host \
            or host.startswith(".") or ".." in host:
        return False
    if host == "localhost" or host.endswith(".localhost") \
            or host == "localhost.localdomain" \
            or host.endswith(_INTERNAL_SUFFIXES):
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        labels = host.split(".")
        if len(labels) < 2:
            return False
        # 2130706433 / 0177.0.0.1 / 0x7f000001 / 127.1: numeric
        # forms some resolvers read as IPs this parser does not.
        if all(re.fullmatch(r"0x[0-9a-f]+|[0-9]+", label)
               for label in labels):
            return False
        return True
    if isinstance(ip, ipaddress.IPv6Address) \
            and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast \
        and not ip.is_unspecified and not ip.is_reserved


def _sanitize_outlet(value, fallback=None):
    """One-line outlet label; newlines can never forge provenance
    header lines or split report fields."""
    if isinstance(value, str):
        cleaned = " ".join(value.split())[:200].strip()
        if cleaned:
            return cleaned
    return fallback or "unknown"


def _response_body_bytes(body):
    if isinstance(body, bytes):
        return body
    if isinstance(body, (bytearray, memoryview)):
        return bytes(body)
    if isinstance(body, str):
        return body.encode("utf-8")
    return None


def scrape_budget(caps):
    """Bodies fetchable under the settled caps, from current usage.

    One body = one Put + one Class A attempt (module docstring), so
    the budget is the smaller remaining headroom. A fresh counter
    gives min(80, 100) = 80: 100 survivors cannot all be scraped in
    one run, by design of the caps, and the excess is deferred.
    """
    usage = caps.usage()
    return max(0, min(PUT_PER_RUN - usage["put_attempts"],
                      CLASS_A_PER_RUN - usage["class_a_attempts"]))


_HEADLINE_STOPWORDS = frozenset(
    "the a an and or of to in on for with at by from as is are "
    "was were be its it this that after before over under new "
    "says said will has have had not but more than into out up "
    "down per via inc corp co ltd plc shares stock stocks".split())


def _headline_token_overlap(title, text, outlet=None):
    """(distinctive headline tokens, how many appear in text).

    Distinctive = alphanumeric tokens of length >= 3, not purely
    numeric, not stopwords/generic market words, and not the
    outlet's own name tokens (a Google News title suffix naming
    the outlet must not save a wrong body). Missing/short titles
    check zero tokens and never block a scrape.
    """
    if not isinstance(title, str):
        return 0, 0
    outlet_tokens = set(re.findall(
        r"[a-z0-9]+", (outlet or "").lower()))
    headline = {
        token for token in re.findall(r"[a-z0-9]+", title.lower())
        if len(token) >= 3 and not token.isdigit()
        and token not in _HEADLINE_STOPWORDS
        and token not in outlet_tokens}
    if not headline:
        return 0, 0
    body = set(re.findall(r"[a-z0-9]+", text.lower()))
    return len(headline), len(headline & body)


class _Scraper:
    def __init__(self, transport, writer, *, now, timeout,
                 sleep=time.sleep, clock=time.monotonic,
                 user_agent_contact=None):
        contact = (user_agent_contact or "").strip() \
            if isinstance(user_agent_contact, str) else ""
        # A contact with CR/LF could inject headers; treat it as
        # absent so EDGAR survivors fail closed counted, exactly
        # like ingest's missing-contact refusal.
        self.user_agent_contact = contact \
            if contact and "\r" not in contact \
            and "\n" not in contact else None
        self.transport = transport
        self.writer = writer
        self.now = now
        self.timeout = timeout
        self.sleep = sleep
        self.clock = clock
        self.robots_cache = {}  # origin -> RobotsRules | (reason, status)
        self.robots_fetches = 0
        self.article_fetches = 0
        self.decode_attempted = 0
        self.decode_resolved = 0
        self.decode_failures_by_reason = {}
        self.decoder = GoogleNewsDecoder(
            transport, timeout=timeout, sleep=sleep,
            user_agent=USER_AGENT)
        self._last_request_at = {}  # origin -> monotonic time
        self._last_decode_started_at = None  # monotonic time

    def _get(self, url):
        user_agent = USER_AGENT
        host = urllib.parse.urlparse(url).hostname or ""
        if self.user_agent_contact and (
                host == "sec.gov" or host.endswith(".sec.gov")):
            # SEC fair access: declared contact, sec.gov only,
            # never stored in a body or report.
            user_agent = "%s %s" % (USER_AGENT,
                                    self.user_agent_contact)
        headers = {"User-Agent": user_agent,
                   "Accept": "text/html,application/xhtml+xml"}
        return self.transport.get(url, headers, self.timeout)

    def _robots_for(self, url):
        """RobotsRules for url's origin, or
        (reason, fetch_status, robots_txt_url).

        2xx: parse. 401/403: fail closed as
        robots_fetch_forbidden (RFC 9309 disallow-everything --
        the host is refusing even the rules file), named apart
        from a parsed Disallow rule: the Dec 31 Reuters case
        (4/4 robots_disallowed, articles never fetched) could
        not be told apart from rule-denied in the log. Other 4xx
        (incl. 404): no restrictions. 5xx / transport error /
        redirect loop: fail closed as robots_unavailable; the
        article is not fetched on a guess. fetch_status is the
        robots fetch's own HTTP status, or None when no response
        was received.
        """
        origin = _origin(url)
        if origin in self.robots_cache:
            return self.robots_cache[origin]
        current = origin + "/robots.txt"
        result = ("robots_unavailable", None, current)
        for _ in range(MAX_REDIRECTS + 1):
            self.robots_fetches += 1
            try:
                status, headers, body = self._get(current)
            except Exception:
                break
            if not isinstance(status, int) \
                    or isinstance(status, bool):
                break
            if status in (301, 302, 303, 307, 308):
                location = _header(headers, "location")
                if not location:
                    break
                try:
                    current = urllib.parse.urljoin(current, location)
                except (TypeError, ValueError):
                    break
                if not _valid_http_url(current):
                    break
                continue
            if 200 <= status < 300:
                body_bytes = _response_body_bytes(body)
                if body_bytes is None:
                    result = ("robots_unavailable", status,
                              current)
                    break
                result = parse_robots(
                    body_bytes.decode("utf-8", errors="replace"),
                    fetch_status=status, robots_url=current)
            elif status in (401, 403):
                result = ("robots_fetch_forbidden", status,
                          current)
            elif 400 <= status < 500:
                result = parse_robots(
                    "", fetch_status=status,
                    robots_url=current)
            else:
                result = ("robots_unavailable", status,
                          current)
            break
        self.robots_cache[origin] = result
        return result

    def _pace_decode(self):
        """Enforce the inter-survivor decode pacing floor.

        Successive survivors' decode starts are at least
        INTER_SURVIVOR_PACING_SECONDS apart; time already spent
        on the previous survivor (article fetch, backoff)
        counts toward the floor, so a slow previous survivor
        adds no wait. The first decode never waits. This is
        the decoder's own pacing against news.google.com --
        not a publisher's robots Crawl-delay, which is
        honoured separately at the resolved origin.
        """
        now = self.clock()
        last = self._last_decode_started_at
        if last is not None:
            wait = INTER_SURVIVOR_PACING_SECONDS - (now - last)
            if wait > 0:
                self.sleep(wait)
                now = self.clock()
        self._last_decode_started_at = now

    def scrape_one(self, survivor):
        """Returns a per-article result dict; failures carry a reason
        and never raise (one bad outlet must not kill the batch)."""
        article_id = survivor["article_id"]
        url = survivor.get("canonical_url") or survivor.get("url") \
            or survivor.get("link")
        # Validate before touching urlparse().hostname: a malformed
        # survivor URL is a counted invalid_url, never a batch
        # crash on untrusted input.
        valid = _valid_http_url(url)
        fallback = urllib.parse.urlparse(url).hostname if valid \
            else None
        outlet = _sanitize_outlet(survivor.get("outlet_name"),
                                  fallback)
        result = {"article_id": article_id, "outlet": outlet,
                  "source_url": url if valid else None,
                  "final_url": None, "status": "failed",
                  "reason": None}
        if not valid:
            # Includes userinfo URLs: credentials in a link are never
            # fetched with, echoed, or stored.
            result["reason"] = "invalid_url"
            return result
        current = url
        if is_google_news_url(url):
            # Decode before any robots check: news.google.com
            # disallows our token, so robots-checking the Google
            # URL first would block every survivor before the
            # publisher is even known (the Dec 24 canary failure,
            # 0/16 bodies). A decode failure ends here with its
            # own counted reason, never robots_disallowed.
            self._pace_decode()
            resolved, decode_reason = self.decoder.decode(url)
            self.decode_attempted += 1
            if resolved is None:
                self.decode_failures_by_reason[decode_reason] = \
                    self.decode_failures_by_reason.get(
                        decode_reason, 0) + 1
                result["decoded_url"] = None
                result["decode_reason"] = decode_reason
                result["reason"] = decode_reason
                return result
            self.decode_resolved += 1
            result["decoded_url"] = resolved
            result["decode_reason"] = None
            current = resolved
        submission_url = edgar_submission_url(current)
        if submission_url is not None:
            if not self.user_agent_contact:
                result["reason"] = "edgar_contact_missing"
                return result
            # Fetch the complete submission, never the index
            # page; _finish extracts primary + EX-99.1 sections.
            result["edgar_submission_url"] = submission_url
            current = submission_url
        for _hop in range(MAX_REDIRECTS + 1):
            result["final_url"] = current
            rules = self._robots_for(current)
            if isinstance(rules, tuple):
                (result["reason"], status,
                 result["robots_txt_url"]) = rules
                result["robots_fetch_status"] = status
                return result
            if not rules.allowed(current):
                result["reason"] = "robots_disallowed"
                matched = rules.matched_rule(current)
                result["robots_matched_rule"] = (
                    matched[1] if matched else None)
                result["robots_matched_user_agent_group"] = \
                    rules.matched_group(current)
                result["robots_txt_url"] = rules.robots_url
                result["robots_fetch_status"] = rules.fetch_status
                return result
            if rules.crawl_delay_invalid():
                result["reason"] = "crawl_delay_invalid"
                result["robots_matched_user_agent_group"] = \
                    rules.crawl_delay_group()
                result["robots_txt_url"] = rules.robots_url
                result["robots_fetch_status"] = rules.fetch_status
                return result
            delay = rules.crawl_delay()
            if delay is not None \
                    and delay > MAX_CRAWL_DELAY_SECONDS:
                # Defer unfetched, distinct from deferred_cap:
                # never stall the run, never fetch earlier than
                # the host declared.
                result["reason"] = "crawl_delay_exceeded"
                result["robots_matched_user_agent_group"] = \
                    rules.crawl_delay_group()
                result["robots_txt_url"] = rules.robots_url
                result["robots_fetch_status"] = rules.fetch_status
                return result
            self._respect_crawl_delay(current, rules)
            self.article_fetches += 1
            try:
                status, headers, body = self._get(current)
            except Exception as exc:
                result["reason"] = "transport_error"
                (result["transport_error_class"],
                 result["transport_error_message"]) = \
                    transport_error_detail(exc)
                return result
            if not isinstance(status, int) \
                    or isinstance(status, bool):
                result["reason"] = "transport_error"
                result["transport_error_class"] = \
                    "pipeline.NonIntegerStatus"
                result["transport_error_message"] = \
                    "transport returned status of type %s" \
                    % type(status).__name__
                return result
            if status in (301, 302, 303, 307, 308):
                location = _header(headers, "location")
                if not location:
                    result["reason"] = "redirect_without_location"
                    return result
                try:
                    target = urllib.parse.urljoin(current, location)
                except (TypeError, ValueError):
                    result["reason"] = "invalid_url"
                    return result
                if not _valid_http_url(target):
                    result["reason"] = "invalid_url"
                    return result
                current = target
                continue
            return self._finish(result, current, status, headers,
                                body, title=survivor.get("title"))
        result["reason"] = "too_many_redirects"
        return result

    def _respect_crawl_delay(self, url, rules):
        """Wait out the origin's robots Crawl-delay between article
        requests. The first request to an origin never waits; the
        delay is a floor between requests, honoured exactly as
        declared. Delays above MAX_CRAWL_DELAY_SECONDS and invalid
        declared delays never reach here: scrape_one defers those
        articles unfetched instead of sleeping less than declared."""
        delay = rules.crawl_delay()
        origin = _origin(url)
        last = self._last_request_at.get(origin)
        if delay and last is not None:
            wait = delay - (self.clock() - last)
            if wait > 0:
                self.sleep(wait)
        self._last_request_at[origin] = self.clock()

    def _finish(self, result, final_url, status, headers, body,
                title=None):
        result["final_url"] = final_url
        if status in (429, 503):
            # Host throttling is counted, never retried in-run and
            # never routed around (same posture as throttled_skip).
            result["reason"] = "throttled_http_%d" % status
            return result
        if status in (402, 451):
            result["reason"] = "paywalled_http_%d" % status
            return result
        if status in (401, 403):
            result["reason"] = "bot_wall_or_forbidden_http_%d" % status
            return result
        if status in (404, 410):
            result["reason"] = "gone_http_%d" % status
            return result
        if not 200 <= status < 300:
            result["reason"] = "http_%d" % status
            return result
        content_type = (_header(headers, "content-type") or "") \
            .split(";")[0].strip().lower()
        if content_type and content_type not in (
                "text/html", "application/xhtml+xml", "text/plain") \
                and not result.get("edgar_submission_url"):
            result["reason"] = "unsupported_content_type"
            result["content_type"] = content_type
            return result
        body_bytes = _response_body_bytes(body)
        if body_bytes is None:
            result["reason"] = "invalid_response_body"
            return result
        charset = "utf-8"
        raw_type = _header(headers, "content-type") or ""
        match = re.search(r'charset\s*=\s*"?([\w.-]+)"?', raw_type,
                          re.IGNORECASE)
        if match:
            charset = match.group(1)
        try:
            html_text = body_bytes.decode(charset, errors="replace")
        except LookupError:
            html_text = body_bytes.decode("utf-8", errors="replace")
        edgar_documents = None
        if result.get("edgar_submission_url"):
            documents = parse_edgar_submission(html_text)
            edgar_documents = _edgar_document_entries(documents)
            usable = [doc for doc in documents if doc["text"]]
            if not usable:
                # Stamped empty fallbacks ride the failure so
                # the fallback rate stays measurable even when
                # no section is usable.
                result["reason"] = "edgar_no_primary_document"
                if edgar_documents:
                    result["edgar_documents"] = edgar_documents
                    fallbacks = _edgar_fallback_counts(
                        edgar_documents)
                    if fallbacks:
                        result["edgar_xml_fallbacks"] = fallbacks
                return result
            text = "\n\n".join(
                "[%s %s]\n%s" % (doc["type"],
                                  doc["filename"] or "(unnamed)",
                                  doc["text"])
                for doc in usable)
            method = "edgar_submission"
            paywalled = False
        elif content_type == "text/plain":
            text, method = html_text.strip(), "plain_text"
            paywalled = False
        else:
            text, method, parser_free = _extract(html_text)
            paywalled = _paywall_marked(html_text, parser_free)
        if len(text) < MIN_BODY_CHARS:
            result["reason"] = "paywalled_snippet" if paywalled \
                else "extraction_too_short"
            result["extracted_chars"] = len(text)
            return result
        if not result.get("edgar_submission_url"):
            # Wrong-content guard (PENN headline, Pluang body,
            # Dec 31 curation cycle 1): a fetched page whose
            # extracted text shares no distinctive headline token
            # is a named failure, never stored under the wrong
            # article_id for Data to discover by reading. EDGAR
            # submissions are exempt: the filing text need not
            # repeat the feed headline's wording.
            checked, matched = _headline_token_overlap(
                title, text, outlet=result.get("outlet"))
            if checked >= 3 and matched == 0:
                result["reason"] = "headline_body_mismatch"
                result["headline_tokens_checked"] = checked
                result["headline_tokens_matched"] = matched
                result["extracted_chars"] = len(text)
                return result
        fetched_at = self.now.strftime("%Y-%m-%dT%H:%M:%SZ")
        key = body_key(self.now.strftime("%Y-%m-%d"),
                       result["article_id"])
        edgar_line = ""
        if edgar_documents:
            def _edgar_doc_label(doc):
                marks = []
                if doc.get("xml_fallback"):
                    marks.append(
                        "xml_fallback=%s" % doc["xml_fallback"])
                if doc.get("empty"):
                    marks.append("empty")
                return "%s %s%s" % (
                    doc["type"], doc["filename"] or "(unnamed)",
                    " (%s)" % ", ".join(marks) if marks else "")
            edgar_line = "edgar_documents: %s\n" % "; ".join(
                _edgar_doc_label(doc)
                for doc in edgar_documents)
        decoded_line = ""
        if result.get("decoded_url"):
            # Provenance carries both URLs: source_url is the
            # Google token URL, decoded_url the resolved publisher.
            decoded_line = "decoded_url: %s\n" % result["decoded_url"]
        template = (
            "article_id: %s\n"
            "source_url: %s\n"
            + decoded_line + edgar_line +
            "final_url: %s\n"
            "outlet: %s\n"
            "fetched_at: %s\n"
            "extractor: %s (%s)\n"
            "---\n%s\n")
        stored = template % (
            result["article_id"], result["source_url"], final_url,
            result["outlet"], fetched_at, EXTRACTOR_VERSION,
            method, text)
        try:
            put = self.writer.put(key, stored,
                                  content_type="text/plain")
        except CapExceeded:
            result["reason"] = "cap_exceeded"
            return result
        result.update(status="scraped", reason=None, key=key,
                      size=put["size"], extracted_chars=len(text),
                      extraction=method, fetched_at=fetched_at,
                      extractor=EXTRACTOR_VERSION)
        if edgar_documents:
            result["edgar_documents"] = edgar_documents
            fallbacks = _edgar_fallback_counts(edgar_documents)
            if fallbacks:
                result["edgar_xml_fallbacks"] = fallbacks
        return result


def _header(headers, name):
    try:
        items = (headers or {}).items()
    except AttributeError:
        return None
    for key, value in items:
        if isinstance(key, str) and key.lower() == name \
                and isinstance(value, str):
            return value
    return None


def _materialize_feed_body(survivor, writer, *, now,
                           existing_body_lookup,
                           caps_exhausted, stored_so_far,
                           budget):
    """Materialize a bodies/ entry from the ingest record.

    No publisher fetch. Idempotent on record+content_hash via
    ``existing_body_lookup(article_id) -> content_hash|None``
    (the triage dispatch charges the Class B read; absent /
    unparseable header returns None and re-materializes).
    """
    url = survivor.get("canonical_url") or survivor.get("url") \
        or survivor.get("link")
    valid = _valid_http_url(url)
    body_source = survivor.get("body_source")
    depth = FEED_BODY_DEPTHS[body_source]
    text = survivor["feed_body_text"].strip()
    entry = {
        "article_id": survivor["article_id"],
        "outlet": _sanitize_outlet(
            survivor.get("outlet_name"),
            urllib.parse.urlparse(url).hostname if valid else None),
        "source_url": url if valid else None,
        "final_url": None,
        "status": "failed",
        "reason": None,
        "body_source": body_source,
        "body_depth": depth,
        "content_hash": survivor.get("content_hash"),
        "extracted_chars": len(text),
    }
    if len(text) < MIN_BODY_CHARS:
        # A feed body too short to full-read is a counted
        # failure, never fetched instead (fetching is the
        # bot-wall / wrong-page path this exists to avoid)
        # and never stored as if it were a body.
        entry["reason"] = "feed_body_too_short"
        return entry
    key = body_key(now.strftime("%Y-%m-%d"),
                   survivor["article_id"])
    entry["key"] = key
    existing_hash = None
    if existing_body_lookup is not None:
        existing_hash = existing_body_lookup(
            survivor["article_id"])
        if existing_hash is not None and not isinstance(
                existing_hash, str):
            raise ScraperError(
                "existing_body_lookup returned %r, expected "
                "content_hash string or None" % (existing_hash,))
    if existing_hash and survivor.get("content_hash") \
            and existing_hash == survivor["content_hash"]:
        entry.update(status="body_materialized_existing",
                     reason="already_stored_same_content_hash")
        return entry
    if caps_exhausted or stored_so_far >= budget:
        entry.update(status="deferred_cap",
                     reason="deferred_cap")
        return entry
    materialized_at = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    depth_line = ("full_text" if depth == "full_text"
                  else "summary (not full text)")
    stored = (
        "article_id: %s\n"
        "source_url: %s\n"
        "final_url: \n"
        "outlet: %s\n"
        "fetched_at: %s\n"
        "extractor: %s (%s)\n"
        "body_source: %s\n"
        "body_depth: %s\n"
        "content_hash: %s\n"
        "---\n%s\n") % (
        survivor["article_id"],
        entry["source_url"] or "",
        entry["outlet"], materialized_at,
        FEED_BODY_MATERIALIZER_VERSION, body_source,
        body_source, depth_line,
        survivor.get("content_hash") or "", text)
    try:
        put = writer.put(key, stored, content_type="text/plain")
    except CapExceeded:
        entry.update(status="deferred_cap",
                     reason="cap_exceeded")
        return entry
    entry.update(status="body_materialized", reason=None,
                 size=put["size"], fetched_at=materialized_at,
                 extractor=FEED_BODY_MATERIALIZER_VERSION)
    return entry


def scrape_survivors(survivors, transport, writer=None, *,
                     dry_run=True, now=None, timeout=10,
                     sleep=time.sleep, clock=time.monotonic,
                     user_agent_contact=None,
                     target_scraped=None, tranche_sizes=None,
                     time_budget_seconds=None,
                     existing_body_lookup=None,
                     reserved_puts=0):
    """Scrape headline survivors; return the counted report.

    ``survivors`` are normalized-record-shaped dicts (article_id or
    record_id, canonical_url/url/link, outlet_name), in rank
    order when they are a ranked pool. Duplicates or malformed
    IDs raise ScraperError before any fetch.

    Legacy mode (no ``target_scraped``): every survivor ends
    exactly one of scraped / body_materialized /
    body_materialized_existing / failed (with reason) /
    deferred_cap, so the counts foot by construction. A
    survivor carrying ``feed_body_text`` + a known
    ``body_source`` (Benzinga full text / Alpaca summary, see
    module docstring) is never fetched; it materializes a
    bodies/ entry (one Put) unless ``existing_body_lookup``
    proves the same record+content_hash already stored.
    ``body_in_record`` in the report is a deprecated alias for
    materialized + materialized_existing.

    Maximize-passes wave mode (Primary ruling #curation
    ts 1798301316.074459): scrape in rank order in tranches
    (``tranche_sizes``, e.g. 10/7/7) inside this one call,
    stopping checked *inside* a tranche -- once fetchable
    (scraped/stored) bodies reach ``target_scraped`` the
    remainder is ``not_attempted_target_reached``, never
    scraped just to finish the tranche. Stop reasons are
    distinguished, never conflated: ``target_reached`` vs
    ``deferred_cap`` (Put/Class-A budget) vs ``time_budget``
    (``time_budget_seconds`` elapsed, checked before each
    attempt) vs ``pool_exhausted``. Per-tranche attempted /
    stored / failed-by-reason / deferred_cap / not-attempted
    and fetch rate are reported; that yield data sizes the
    pool. Unattempted pool members are undecided: no body, no
    decision, they resurface through normal dedupe.
    """
    if not isinstance(dry_run, bool):
        raise WritePathUnavailable(
            "dry_run must be a bool, got %r; refusing rather than "
            "guessing at the Ben-gated write boundary" % (dry_run,))
    writer = writer if writer is not None else NullWriter()
    if dry_run and (not isinstance(writer, NullWriter)
                    or getattr(writer, "is_real_r2_writer", False)):
        # Fail fast as a config error, before any fetch: dry-run
        # dormancy holds by construction, not by trusting the
        # caller to pair the flag with a non-writing writer.
        raise WritePathUnavailable(
            "dry_run=True with a writing writer; refusing before "
            "any fetch rather than writing under a dry-run flag")
    if not dry_run and not getattr(writer, "is_real_r2_writer", False):
        raise WritePathUnavailable(
            "dry_run=False but no real R2 writer was supplied; "
            "enabling writes is Ben's Phase 3 go-ahead, refusing "
            "rather than writing")
    for label, value in (("target_scraped", target_scraped),
                         ("time_budget_seconds",
                          time_budget_seconds)):
        if value is not None and (
                not isinstance(value, (int, float))
                or isinstance(value, bool) or value <= 0):
            raise ScraperError(
                "%s must be a positive number or None, got %r"
                % (label, value))
    if tranche_sizes is not None:
        if isinstance(tranche_sizes, (str, bytes, dict)) \
                or not tranche_sizes or any(
                    not isinstance(t, int)
                    or isinstance(t, bool) or t <= 0
                    for t in tranche_sizes):
            raise ScraperError(
                "tranche_sizes must be positive ints, got %r"
                % (tranche_sizes,))
        tranche_sizes = tuple(tranche_sizes)
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ScraperError(
            "now must be timezone-aware; body keys are UTC-dated")
    now = now.astimezone(timezone.utc)

    prepared, seen = [], set()
    for survivor in survivors:
        if not isinstance(survivor, dict):
            raise ScraperError("survivor %r is not a record dict"
                               % (survivor,))
        article_id = survivor.get("article_id") \
            or survivor.get("record_id")
        body_key("2000-01-01", article_id)  # ID validation, loud
        if article_id in seen:
            raise ScraperError(
                "duplicate article_id %r in survivor list"
                % article_id)
        seen.add(article_id)
        prepared.append(dict(survivor, article_id=article_id))

    if isinstance(reserved_puts, bool) \
            or not isinstance(reserved_puts, int) \
            or reserved_puts < 0:
        raise ScraperError(
            "reserved_puts must be a non-negative int, got %r"
            % (reserved_puts,))
    # reserved_puts: Puts the caller still owes after scrape
    # (the triage dispatch's scrape-results object) come out
    # of the body budget up front, so cap exhaustion
    # mid-scrape can never strand them unpersisted.
    budget = max(0, scrape_budget(writer.caps) - reserved_puts)
    scraper = _Scraper(transport, writer, now=now, timeout=timeout,
                       sleep=sleep, clock=clock,
                       user_agent_contact=user_agent_contact)
    # Tranche boundaries by rank position; a pool smaller than
    # the tranche plan simply has short/empty later tranches,
    # and any pool past the plan is one final tranche (the
    # triage dispatch caps the pool at the plan sum, 24).
    if tranche_sizes is None:
        tranche_sizes = (len(prepared),) if prepared else ()
    bounds = []
    start = 0
    for size in tranche_sizes:
        bounds.append((min(start, len(prepared)),
                       min(start + size, len(prepared))))
        start += size
    if start < len(prepared):
        bounds.append((start, len(prepared)))
    tranche_of = {}
    for index, (lo, hi) in enumerate(bounds):
        for position in range(lo, hi):
            tranche_of[position] = index
    results = []
    # Split counters (Data nits 1-2 on #331): fetchable counts
    # toward the wave target; stored counts Puts against the
    # caps budget. A materialized feed body is both; an
    # already-stored one is fetchable only; a scraped body is
    # both. Neither materialization is a fetch attempt.
    fetchable_so_far = 0
    stored_so_far = 0
    caps_exhausted = False
    started_at = clock()
    stop_reason = None
    for position, survivor in enumerate(prepared):
        feed_body = survivor.get("feed_body_text")
        is_feed_body = isinstance(feed_body, str) \
            and bool(feed_body.strip()) \
            and survivor.get("body_source") in FEED_BODY_DEPTHS
        # Stop checks before each attempt/materialization, in
        # precedence order: target reached (success) first,
        # then the elapsed-time budget, then the caps budget
        # -- so a success stop is never reported as a cap
        # bind, and a feed body ranked after the target does
        # not overshoot it for free (nit 2). The caps check
        # is deferred for feed bodies until the existing-body
        # lookup: an already-stored body needs no Put.
        not_attempted = None
        if target_scraped is not None \
                and fetchable_so_far >= target_scraped:
            not_attempted = "not_attempted_target_reached"
        elif time_budget_seconds is not None and \
                clock() - started_at >= time_budget_seconds:
            not_attempted = "not_attempted_time_budget"
        elif not is_feed_body and (
                caps_exhausted or stored_so_far >= budget):
            not_attempted = "deferred_cap"
        if not_attempted is None and is_feed_body:
            entry = _materialize_feed_body(
                survivor, writer, now=now,
                existing_body_lookup=existing_body_lookup,
                caps_exhausted=caps_exhausted,
                stored_so_far=stored_so_far, budget=budget)
            entry["rank"] = position + 1
            entry["tranche"] = tranche_of[position] + 1
            if entry["status"] in (
                    "body_materialized",
                    "body_materialized_existing"):
                fetchable_so_far += 1
            if entry["status"] == "body_materialized":
                stored_so_far += 1
            if entry.get("reason") == "cap_exceeded":
                caps_exhausted = True
            if entry["status"] == "deferred_cap" \
                    and stop_reason is None:
                stop_reason = "deferred_cap"
            results.append(entry)
            continue
        if not_attempted is not None:
            if stop_reason is None:
                stop_reason = {
                    "not_attempted_target_reached":
                        "target_reached",
                    "not_attempted_time_budget": "time_budget",
                    "deferred_cap": "deferred_cap",
                }[not_attempted]
            url = survivor.get("canonical_url") \
                or survivor.get("url") or survivor.get("link")
            valid = _valid_http_url(url)
            results.append({
                "article_id": survivor["article_id"],
                "outlet": _sanitize_outlet(
                    survivor.get("outlet_name"),
                    urllib.parse.urlparse(url).hostname
                    if valid else None),
                "source_url": url if valid else None,
                "final_url": None,
                "status": not_attempted,
                "reason": not_attempted,
                "rank": position + 1,
                "tranche": tranche_of[position] + 1})
            continue
        entry = scraper.scrape_one(survivor)
        entry["rank"] = position + 1
        entry["tranche"] = tranche_of[position] + 1
        if entry["status"] == "scraped":
            fetchable_so_far += 1
            stored_so_far += 1
        if entry["reason"] == "cap_exceeded":
            # The writer's caps are exhausted (e.g. bytes): defer
            # the rest unfetched instead of fetch-then-fail
            # repeatedly into the same exhausted cap.
            caps_exhausted = True
        results.append(entry)
    if stop_reason is None:
        stop_reason = "pool_exhausted"
    tranches = []
    for index, (lo, hi) in enumerate(bounds):
        rows = results[lo:hi]
        attempted_rows = [r for r in rows if r["status"] in
                          ("scraped", "failed")
                          and r.get("reason")
                          != "feed_body_too_short"]
        scraped_rows = sum(
            1 for r in rows if r["status"] == "scraped")
        materialized_rows = sum(
            1 for r in rows
            if r["status"] == "body_materialized")
        existing_rows = sum(
            1 for r in rows
            if r["status"] == "body_materialized_existing")
        # stored = Puts this run; fetchable also counts the
        # already-stored bodies. attempted/fetch_rate are
        # fetch-only: materialization never enters them.
        stored = scraped_rows + materialized_rows
        failed_rows = [r for r in rows if r["status"] == "failed"]
        by_reason = {}
        for row in failed_rows:
            by_reason[row["reason"]] = \
                by_reason.get(row["reason"], 0) + 1
        tranches.append({
            "tranche": index + 1,
            "rank_from": lo + 1,
            "rank_to": hi,
            "pool": hi - lo,
            "attempted": len(attempted_rows),
            "stored": stored,
            "failed": len(failed_rows),
            "failed_by_reason": by_reason,
            "deferred_cap": sum(
                1 for r in rows if r["status"] == "deferred_cap"),
            "not_attempted_target_reached": sum(
                1 for r in rows
                if r["status"] == "not_attempted_target_reached"),
            "not_attempted_time_budget": sum(
                1 for r in rows
                if r["status"] == "not_attempted_time_budget"),
            "scraped": scraped_rows,
            "body_materialized": materialized_rows,
            "body_materialized_existing": existing_rows,
            "body_in_record": materialized_rows + existing_rows,
            "fetchable": stored + existing_rows,
            "fetch_rate": (
                round(scraped_rows / len(attempted_rows), 4)
                if attempted_rows else None),
        })
    failures_by_outlet, failures_by_reason = {}, {}
    for entry in results:
        if entry["status"] == "failed":
            failures_by_outlet[entry["outlet"]] = \
                failures_by_outlet.get(entry["outlet"], 0) + 1
            failures_by_reason[entry["reason"]] = \
                failures_by_reason.get(entry["reason"], 0) + 1
    scraped = sum(1 for r in results if r["status"] == "scraped")
    materialized = sum(
        1 for r in results
        if r["status"] == "body_materialized")
    materialized_existing = sum(
        1 for r in results
        if r["status"] == "body_materialized_existing")
    body_in_record = materialized + materialized_existing
    failed = sum(1 for r in results if r["status"] == "failed")
    deferred = sum(1 for r in results
                   if r["status"] == "deferred_cap")
    not_target = sum(
        1 for r in results
        if r["status"] == "not_attempted_target_reached")
    not_time = sum(
        1 for r in results
        if r["status"] == "not_attempted_time_budget")
    decode_attempted = scraper.decode_attempted
    decode_resolved = scraper.decode_resolved
    decode_failures = scraper.decode_failures_by_reason
    decode_breakage = None
    if decode_attempted and decode_resolved == 0:
        # Resolution collapsed: every Google survivor failed to
        # decode. Named here so the cycle report surfaces it as
        # breakage (most plausibly Google changed the page -- the
        # signature_missing-dominant case) instead of burying it
        # in per-reason counts.
        dominant = max(decode_failures,
                       key=lambda reason: decode_failures[reason])
        decode_breakage = {"signal": "decode_collapse",
                           "dominant_reason": dominant,
                           "failed": decode_attempted}
    return {
        "dry_run": dry_run,
        "extractor": EXTRACTOR_VERSION,
        "survivors": len(results),
        "scraped": scraped,
        "body_materialized": materialized,
        "body_materialized_existing": materialized_existing,
        "body_in_record": body_in_record,
        "bodies_stored": scraped + materialized,
        "fetchable_bodies": scraped + body_in_record,
        "failed": failed,
        "deferred_cap": deferred,
        # Fetch attempts only; a feed-body failure is counted
        # in failed/failures_by_reason, never as a fetch.
        "attempted": scraped + sum(
            1 for r in results if r["status"] == "failed"
            and r.get("reason") != "feed_body_too_short"),
        "not_attempted_target_reached": not_target,
        "not_attempted_time_budget": not_time,
        "target_scraped": target_scraped,
        "stop_reason": stop_reason,
        "pool_exhausted": stop_reason == "pool_exhausted",
        "target_reached": (
            target_scraped is not None
            and scraped + body_in_record >= target_scraped),
        "tranches": tranches,
        "complete": len(results) == scraped + body_in_record
        + failed + deferred + not_target + not_time,
        "scrape_budget": budget,
        "robots_fetches": scraper.robots_fetches,
        "article_fetches": scraper.article_fetches,
        "decode": {
            "attempted": decode_attempted,
            "resolved": decode_resolved,
            "failed": decode_attempted - decode_resolved,
            "failures_by_reason": decode_failures,
            "breakage": decode_breakage,
        },
        "failures_by_outlet": failures_by_outlet,
        "failures_by_reason": failures_by_reason,
        "cap_usage": writer.caps.usage(),
        "writes_attempted": writer.writes_attempted,
        "results": results,
    }
