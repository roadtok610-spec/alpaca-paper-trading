"""SEC EDGAR latest-filings Atom parsing (Phase 5a).

Enabled in registry.json Dec 25, 2026, shadow-first: Ben supplied
the USER_AGENT_CONTACT Actions secret and Primary ruled EDGAR
enablement first (ts 1798243826.253749 + 1798247255.480029), so
dry-run ticks at the approved q15 cadence fetch and count EDGAR
8-K/6-K while writes stay behind the separate
PIPELINE_WRITES_ENABLED gate. SEC fair access: declared User-Agent
contact (threaded by run.py from the environment under the
registry secret name; missing/blank fails closed before any
fetch), at most 10 requests/second — the registry rate
(4/minute, per-host spacing) is far below that. The parser and
synthetic fixture landed dormant in PR #278 before any live poll.

Identity: the accession number is the source-native ID — a filing
is unique by accession, so dedupe/version linking key on it, not on
the index-page URL. An amendment (8-K/A, 6-K/A) carries its own
accession number, so it is a new item, not a version of the
original. Malformed entries are terminal failures with a reason,
never silently dropped, same contract as rss.py.

Form-type pinning (Dec 29, 2026, QA parser slice for the Tier-1
Form 4 / Schedule 13D verdict in docs/tier1-body-verification.md;
no new source is registered by this code): the SEC ``type=``
filter matches by PREFIX (search-index evidence, labelled as
such in the Tier-1 record — no live SEC fetch was made from the
QA seat, which does not hold the declared contact), so a future
``type=4`` page can carry 424B2/425 entries and a
``type=SCHEDULE 13D`` page its own amendments. parse_atom
therefore re-filters on the exact form (category term first,
title second) when the caller states the expected form: exact
match or the requested form's ``/A`` amendment passes, everything
else is counted in ``filtered_form_mismatch``, never silently
dropped and never a terminal failure (prefix spill is expected
feed behaviour, not a malformed filing). Scope pinned here:
Form 4 (``4``/``4/A``) and Schedule 13D (``SCHEDULE 13D`` /
``SCHEDULE 13D/A``; legacy ``SC 13D`` titles canonicalize to the
same) are the forms this slice prepares for; Schedule 13G is
out of scope and filters out as a mismatch. Registration,
volume/fresh-per-15 measurement, headline-triage treatment, and
the named filing-body test remain owed before any Form 4/13D
source is enabled; enablement/storage stay Ben's gates.
"""
import html
import re
import xml.etree.ElementTree as ET
from datetime import timedelta, timezone

from .rss import FeedParseError, ParseResult, RawObservation

ACCESSION_RE = re.compile(r"\b\d{10}-\d{2}-\d{6}\b")
# "<FORM> - <NAME> (<CIK>) (<ROLE>)": the form may be multi-word
# ("SCHEDULE 13D/A - ... (Subject)"), the name may itself contain
# " - ", and the role is not always (Filer) — Form 4 entries are
# listed per filer role (e.g. (Reporting)), 13D per subject/filer.
# The role is preserved verbatim; only the name is extracted.
TITLE_RE = re.compile(
    r"^(.+?)\s+-\s+(.+)\s+\((\d{1,10})\)\s+\(([^()]+)\)$")
TAG_RE = re.compile(r"<[^>]+>")

# Legacy EDGAR labels for the beneficial-ownership schedules.
# Current SEC filing-index pages label the form SCHEDULE 13D[/A]
# (search-index evidence, Dec 29, 2026); older material uses
# SC 13D[/A]. Canonicalize both spellings to one form so the
# exact-match filter cannot split one schedule into two.
_FORM_ALIASES = {
    "SC 13D": "SCHEDULE 13D",
    "SC 13D/A": "SCHEDULE 13D/A",
    "SC 13G": "SCHEDULE 13G",
    "SC 13G/A": "SCHEDULE 13G/A",
}


def canonical_form_type(form_type):
    """Normalize a form label for exact comparison.

    Uppercase, collapse internal whitespace, resolve the legacy
    SC 13D/13G aliases. Anything else is returned as normalized
    (never guessed into a different form)."""
    normalized = re.sub(r"\s+", " ", (form_type or "").strip().upper())
    return _FORM_ALIASES.get(normalized, normalized)


def form_matches(expected_form_type, actual_form_type):
    """True iff an entry belongs to the requested form's feed.

    Exact canonical match, or the requested form's own amendment
    (``8-K`` accepts ``8-K/A``; ``4`` accepts ``4/A``;
    ``SCHEDULE 13D`` accepts ``SCHEDULE 13D/A``). Prefix spill
    never matches: ``4`` rejects ``424B2``/``425``/``40-APP`` and
    ``SCHEDULE 13D`` rejects ``SCHEDULE 13G`` (13G is out of the
    pinned scope). A requested amendment (``.../A``) accepts only
    itself. Blank on either side never matches: an entry whose
    form cannot be proven is filtered and counted, not waved
    through."""
    expected = canonical_form_type(expected_form_type)
    actual = canonical_form_type(actual_form_type)
    if not expected or not actual:
        return False
    if expected.endswith("/A"):
        # A requested amendment accepts only itself — never a
        # double amendment ("8-K/A" rejects "8-K/A/A"). The
        # registry allowlist makes this unreachable today; pin
        # the semantics anyway so docstring and code agree.
        return actual == expected
    return actual == expected or actual == expected + "/A"


def parse_entry_title(title):
    """Split an Atom entry title into form/name/cik/role.

    Returns a dict, or None when the title does not carry the
    ``<FORM> - <NAME> (<CIK>) (<ROLE>)`` shape. The form is
    canonicalized; name and role are verbatim (stripped)."""
    match = TITLE_RE.match((title or "").strip())
    if not match:
        return None
    return {
        "form_type": canonical_form_type(match.group(1)),
        "name": match.group(2).strip(),
        "cik": match.group(3),
        "role": match.group(4).strip(),
    }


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


def _entry_form_type(entry, title):
    """The entry's form: labelled category, category, title.

    The Atom category carries the form type structurally
    (``<category label="form type" term="8-K"/>`` in the pinned
    fixture), so a category explicitly labelled "form type"
    wins wherever it sits in the entry — an earlier unlabelled
    or differently-labelled category (a topic/industry tag, say)
    must not be misread as the form. Only when no labelled
    category carries a term does the first category term count,
    and the title prefix is the fallback for entries without
    any category term. A labelled category with a blank term
    proves nothing and is skipped, never treated as a form.
    Returns the canonical form, or "" when nothing proves one."""
    first_term = ""
    for child in entry:
        if _localname(child.tag) != "category":
            continue
        term = (child.get("term") or "").strip()
        if not term:
            continue
        if (child.get("label") or "").strip().lower() == "form type":
            return canonical_form_type(term)
        if not first_term:
            first_term = term
    if first_term:
        return canonical_form_type(first_term)
    parsed_title = parse_entry_title(title)
    return parsed_title["form_type"] if parsed_title else ""


def parse_atom(feed_bytes, source_id=None, expected_form_type=None):
    """Parse an EDGAR Atom feed into raw observations + failures.

    When ``expected_form_type`` is given (run.py passes the
    registry ``form_type``), entries whose exact form is neither
    that form nor its ``/A`` amendment are prefix-match spill:
    counted in ``result.filtered_form_mismatch`` and excluded
    from records/failures, so the caller's items_seen footing
    (records + failures + filtered + dropped) stays exact.
    Without an expected form, parsing is form-agnostic exactly
    as before this slice."""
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
        if expected_form_type is not None and not form_matches(
                expected_form_type, _entry_form_type(entry, title)):
            result.filtered_form_mismatch += 1
            continue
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
            parsed_title = parse_entry_title(title)
            result.records.append(RawObservation(
                source_native_id=accession_match.group(0),
                title=title,
                link=link,
                description=summary,
                pub_date_raw=_child_text(entry, "updated"),
                guid=entry_id,
                # Name from the title whatever the role (Filer,
                # Reporting, Subject, ...); multi-word forms
                # (SCHEDULE 13D) parse too. Unparseable titles
                # keep the generic source name, never a guess.
                source_name=(parsed_title["name"]
                             if parsed_title else "SEC EDGAR"),
                source_url="https://www.sec.gov/",
            ))
    return result


def apply_lookback(observations, now, lookback_minutes):
    """Bound the first-fetch flood: drop filings older than the
    registry lookback, counted, never silent.

    Returns (kept, dropped_stale, dropped_unparseable_date). Age
    is judged on the Atom <updated> stamp (pub_date_raw) against
    the tick start `now` (timezone-aware). Exactly at the cutoff
    is kept; future-dated stamps are kept (clock skew is not
    staleness). An unparseable or naive stamp cannot prove it is
    inside the window, so it drops under its own count rather
    than being waved through or mislabelled stale.
    """
    from datetime import datetime
    cutoff = now - timedelta(minutes=lookback_minutes)
    kept, dropped_stale, dropped_unparseable = [], 0, 0
    for observation in observations:
        raw = (observation.pub_date_raw or "").strip()
        try:
            stamp = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            stamp = None
        if stamp is None or stamp.tzinfo is None:
            dropped_unparseable += 1
        elif stamp.astimezone(timezone.utc) < cutoff:
            dropped_stale += 1
        else:
            kept.append(observation)
    return kept, dropped_stale, dropped_unparseable
