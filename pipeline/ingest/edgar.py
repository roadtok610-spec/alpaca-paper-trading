"""SEC EDGAR latest-filings Atom parsing (dormant prep, Phase 5a).

Registered disabled in registry.json; nothing polls SEC until Ben
enables it and a declared User-Agent contact exists (SEC fair
access: name + contact email, at most 10 requests/second — our
registry rate is far below that). Fixture-first per the source
introduction protocol: parser + synthetic fixture land before any
live poll, shadow-counting comes later in dry runs.

Identity: the accession number is the source-native ID — a filing
is unique by accession, so dedupe/version linking key on it, not on
the index-page URL. Malformed entries are terminal failures with a
reason, never silently dropped, same contract as rss.py.
"""
import html
import re
import xml.etree.ElementTree as ET

from .rss import FeedParseError, ParseResult, RawObservation

ACCESSION_RE = re.compile(r"\b\d{10}-\d{2}-\d{6}\b")
# "8-K - ACME CORP (0000000001) (Filer)" -> filer name.
TITLE_FILER_RE = re.compile(r"^\S+\s+-\s+(.+?)\s+\(\d+\)\s+\(Filer\)$")
TAG_RE = re.compile(r"<[^>]+>")


def _localname(tag):
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _child_text(entry, name):
    for child in entry:
        if _localname(child.tag) == name:
            return (child.text or "").strip()
    return ""


def _entry_link(entry):
    for child in entry:
        if _localname(child.tag) == "link" and child.get("href"):
            if child.get("rel") in (None, "alternate"):
                return child.get("href").strip()
    return ""


def _summary_text(raw):
    """Atom summary is HTML-escaped markup; keep the text, drop tags."""
    text = TAG_RE.sub(" ", html.unescape(raw or ""))
    return re.sub(r"\s+", " ", text).strip()


def parse_atom(feed_bytes, source_id=None):
    """Parse an EDGAR Atom feed into raw observations + failures."""
    try:
        root = ET.fromstring(feed_bytes)
    except ET.ParseError as exc:
        raise FeedParseError("feed is not well-formed XML: %s" % exc)
    if _localname(root.tag) != "feed":
        raise FeedParseError("feed root is %r, expected <feed>"
                             % _localname(root.tag))
    result = ParseResult()
    entries = [c for c in root if _localname(c.tag) == "entry"]
    for index, entry in enumerate(entries):
        title = _child_text(entry, "title")
        link = _entry_link(entry)
        entry_id = _child_text(entry, "id")
        summary = _summary_text(_child_text(entry, "summary"))
        accession_match = (ACCESSION_RE.search(entry_id)
                           or ACCESSION_RE.search(summary)
                           or ACCESSION_RE.search(link))
        for field_name, value in (("title", title), ("link", link),
                                  ("accession_number",
                                   accession_match)):
            if not value:
                result.failures.append({
                    "item_index": index,
                    "reason": "missing_required_field",
                    "field": field_name,
                    "terminal": True,
                })
                break
        else:
            filer_match = TITLE_FILER_RE.match(title)
            result.records.append(RawObservation(
                source_native_id=accession_match.group(0),
                title=title,
                link=link,
                description=summary,
                pub_date_raw=_child_text(entry, "updated"),
                guid=entry_id,
                source_name=(filer_match.group(1)
                             if filer_match else "SEC EDGAR"),
                source_url="https://www.sec.gov/",
            ))
    return result
