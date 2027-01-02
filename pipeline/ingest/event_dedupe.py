"""Event-level dedupe stage 1: log-only candidate flags.

Primary ruling #pipeline ts 1798826861.854229 (amend the logging,
not the gate), confirmed ts 1798830368.750919 /
1798833957.058659, after the Dec 31 replay showed the designed
headline-Jaccard rule catches 0/4 double-accepted groups (1
same-cycle / 3 cross-cycle). Three separately tagged signal
classes, compared against prior-cycle accepts only:

1. ``headline_jaccard`` -- headline token Jaccard >= 0.6 plus a
   corroborating signal (shared ticker / shared non-aggregator
   canonical host / shared rare numeric token in both titles).
   A URL-slug numeric never corroborates here: it is
   headline-derived text, not independent evidence (QA audit
   condition, #pipeline ts 1798826257.411409).
2. ``company_numeric`` -- a shared company token plus a shared
   rare numeric token, where the numeric may come from a title
   or a URL slug (the RTX $548.5M case: figure in the first
   title, only in the second record's slug). Candidates whose
   numeric match needed a slug are tagged ``headline_extension``
   so calibration never reads them as independently corroborated.
3. ``edgar_filer_name`` -- an EDGAR record's filer-name tokens
   (``provenance.outlet_name``, legal-suffix stopwords removed)
   matched against the other record's title/ticker tokens (the
   STLA/PBR filing-vs-rewrite shape; generic EDGAR titles carry
   no event words and no ticker, so ticker-to-ticker would miss
   both labelled shapes). CIK is read from the EDGAR title/URL
   only, never the accession prefix (PBR accession 0001292814,
   filer CIK 1119639). Verdicts for this class split
   ``same_event`` vs ``same_filer_different_event``.

Comparison set v1 (pinned, versioned in every report):
prior-cycle accepts (decision-index ``brief`` entries from runs
other than the current run) published within 48 h of the
subject record. Subjects are the current ranked pool +
below-pool; headline rejects stay out (Primary ruling
ts 1798819618.154599). Same-cycle pool-vs-pool pairs are not
compared in v1 -- Data sees both records in one cycle; the
double-accept harm this instrument calibrates is the prior
brief forgotten across cycles. If candidate volume is too low
to reach verdict counts, the set is revisited with that data,
never widened silently.

Log-only, never auto-rejecting: a candidate changes no bucket,
rank, or decision. Verdicts are Data's (stage 2); code persists
``verdict: null`` here so the shape is stable, and the stage-3
gate (>= 30 verdicts / >= 90% precision) is earned per class.
Every candidate logs its matched token(s) and the field each
side came from, per-class counts are reported including zero,
and a single-token match on a short/common token is tagged
``short_common_single_token`` (Data/QA review conditions).
The stopword/suffix list is pinned and versioned below:
changing it mid-window would silently change the denominator.

Pure: no store, no network, no writer. The dispatch loads the
prior accepts (caps-ledger reads) and hands records in.
"""
import re
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

# Rule parameters are pinned in decision_index (the persisted
# schema's home, stdlib-only core) and re-exported here.
from .decision_index import (  # noqa: F401
    CANDIDATE_TAGS,
    COMPARISON_SET_VERSION,
    CORROBORATION_SIGNALS,
    EVENT_CANDIDATE_RULE_VERSION,
    JACCARD_THRESHOLD,
    MATCH_FIELDS,
    SIGNAL_CLASSES,
    STOPWORD_LIST_VERSION,
    VERDICTS_BY_CLASS,
    WINDOW_HOURS,
)
# Legal-form suffixes and function words only. Generic corporate
# words (group, holdings, energy, bank...) deliberately survive
# the list and are tagged short/common instead, so calibration
# measures them rather than assuming them away (Data condition).
STOPWORDS = frozenset({
    "a", "an", "and", "at", "for", "in", "of", "on", "the", "to",
    "ab", "ag", "as", "asa", "bv", "co", "company", "corp",
    "corporation", "cv", "ehf", "gmbh", "hf", "inc", "jsc", "kk",
    "limited", "llc", "llp", "lp", "ltd", "nv", "oo", "ooo", "oy",
    "pjsc", "plc", "pt", "pty", "sa", "sdn", "se", "bhd", "spa",
    "srl", "tbk", "zao",
})
COMMON_TOKENS = frozenset({
    "bank", "capital", "energy", "financial", "global", "group",
    "holdings", "industries", "international", "partners",
    "systems", "technologies", "technology",
})
# Shared-host corroboration excludes aggregators: the same
# aggregator host on two records says nothing about the event.
AGGREGATOR_HOSTS = frozenset({
    "news.google.com", "www.google.com", "google.com",
    "www.bing.com", "bing.com", "www.msn.com", "msn.com",
})
# All-caps title tokens that are not company identity.
_CAPS_NON_COMPANY = frozenset({
    "US", "USA", "UK", "EU", "CEO", "CFO", "IPO", "SEC", "FDA",
    "NYSE", "NASDAQ", "AMEX", "ET", "EST", "EDT", "PT", "GMT",
    "UTC", "Q1", "Q2", "Q3", "Q4", "FY", "YOY", "EPS", "AI",
})

_TOKEN_RE = re.compile(r"[a-z0-9]+(?:\.[0-9]+)?")
_SLUG_DECIMAL_RE = re.compile(r"(?<![0-9])(\d+)-(\d+)(?![0-9])")
_EDGAR_TITLE_RE = re.compile(
    r"^(?:\d+-[A-Z]+|S-\d+|F-\d+)\s*-\s*(.+?)\s*"
    r"\((\d+)\)\s*\(Filer\)\s*$")
_EDGAR_URL_CIK_RE = re.compile(
    r"/Archives/edgar/data/(\d+)/", re.IGNORECASE)
_HOST_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://([^/?#]+)")


def _text(value):
    return value if isinstance(value, str) else ""


def _provenance(record):
    # Prior records come from unvalidated normalized batches;
    # a non-dict provenance degrades to empty, never crashes
    # the derive (Data BLOCK @d9b9f88).
    provenance = record.get("provenance")
    return provenance if isinstance(provenance, dict) else {}


def _tokens(text):
    return _TOKEN_RE.findall(_text(text).lower())


def _title_tokens(record):
    title = _text(record.get("title"))
    outlet = _text(_provenance(record).get("outlet_name"))
    if outlet and title.lower().endswith(
            " - " + outlet.lower()):
        title = title[:-(len(outlet) + 3)]
    return _tokens(title)


def _slug_text(record):
    url = _text(record.get("canonical_url"))
    match = _HOST_RE.match(url.strip())
    if not match:
        return ""
    rest = url.strip()[match.end():]
    return rest.split("?", 1)[0].split("#", 1)[0]


def _slug_tokens(record):
    return _tokens(_slug_text(record))


def _is_rare_numeric(token):
    if not any(ch.isdigit() for ch in token):
        return False
    if "." in token:
        return True
    if len(token) < 2:
        return False
    # Leading-zero plain integers (01, 001) are date or
    # pagination components, not event identity.
    if token.isdigit() and token.startswith("0"):
        return False
    # Bare years are calendar, not event identity.
    if len(token) == 4 and token.isdigit() \
            and 1900 <= int(token) <= 2099:
        return False
    return True


def _numeric_tokens(tokens):
    return {t for t in tokens if _is_rare_numeric(t)}


# Date components in a URL path are calendar, not event
# identity (Data BLOCK @d9b9f88): /2027/01/02/, 2027-01-02,
# 01-02-2027 and compact 20270102 shapes are stripped before
# slug numerics are read, so same-company dated URLs cannot
# fire company_numeric on a shared month/day.
_SLUG_DATE_RES = (
    re.compile(r"/(?:19|20)\d\d/(?:0?[1-9]|1[0-2])"
               r"(?:/(?:0?[1-9]|[12]\d|3[01]))?(?=/|$)"),
    re.compile(r"(?<![0-9])(?:19|20)\d\d-(?:0?[1-9]|1[0-2])"
               r"-(?:0?[1-9]|[12]\d|3[01])(?![0-9])"),
    re.compile(r"(?<![0-9])(?:0?[1-9]|1[0-2])"
               r"-(?:0?[1-9]|[12]\d|3[01])-(?:19|20)\d\d"
               r"(?![0-9])"),
    re.compile(r"(?<![0-9])(?:19|20)\d\d(?:0[1-9]|1[0-2])"
               r"(?:0[1-9]|[12]\d|3[01])(?![0-9])"),
)
_MAGNITUDE_WORDS = frozenset({
    "thousand", "million", "billion", "trillion"})


def _slug_numeric_tokens(record):
    slug = _slug_text(record)
    for pattern in _SLUG_DATE_RES:
        slug = pattern.sub("/", slug)
    tokens = _tokens(slug)
    numerics = set()
    for index, token in enumerate(tokens):
        if not _is_rare_numeric(token):
            continue
        # Plain slug integers need a floor: two-digit path
        # integers are dates, pages and part numbers far more
        # often than event figures. A two-digit figure next
        # to a magnitude word (45-million) is an event figure
        # and stays; decimals (548.5) stay at any size.
        if token.isdigit() and len(token) < 3:
            following = tokens[index + 1] \
                if index + 1 < len(tokens) else ""
            if following not in _MAGNITUDE_WORDS:
                continue
        numerics.add(token)
    # Slug decimals are hyphenated: 548-5-million is $548.5M in
    # the headline. Reconstruct the decimal form so it can match
    # the title form; the plain parts stay available too.
    for whole, frac in _SLUG_DECIMAL_RE.findall(slug):
        candidate = "%s.%s" % (whole, frac)
        if _is_rare_numeric(candidate):
            numerics.add(candidate)
    return numerics


def _ticker_tokens(record):
    tokens = set()
    tickers = record.get("tickers")
    if isinstance(tickers, list):
        for ticker in tickers:
            for part in re.split(r"[.\-]", _text(ticker).lower()):
                if part:
                    tokens.add(part)
    return tokens


def _outlet_tokens(record):
    outlet = _text(_provenance(record).get("outlet_name"))
    return {t for t in _tokens(outlet)
            if t not in STOPWORDS and len(t) >= 3}


def _company_tokens(record):
    """(token -> source field) company-identity tokens.

    Ticker bases, outlet-name tokens, and all-caps title tokens.
    This is deliberately narrow: a shared generic headline word
    (``contract``, ``million``) is not company identity, and a
    paraphrase where neither side carries a ticker, an outlet
    name in the other headline, or a caps token is a named miss
    of class 2, not a silent widening.
    """
    found = {}
    for token in _ticker_tokens(record):
        found.setdefault(token, "tickers")
    if record.get("source") != "edgar":
        for token in _outlet_tokens(record):
            found.setdefault(token, "outlet_name")
    for raw in re.findall(r"[A-Za-z][A-Za-z0-9]*",
                          _text(record.get("title"))):
        if len(raw) >= 2 and raw.isupper() \
                and raw not in _CAPS_NON_COMPANY:
            found.setdefault(raw.lower(), "title")
    return found


def _host(record):
    url = _text(record.get("canonical_url")).strip()
    match = _HOST_RE.match(url)
    if not match:
        return None
    host = match.group(1).rsplit("@", 1)[-1] \
        .split(":", 1)[0].strip().lower()
    return host or None


def _published_interval(record):
    """(start, end) aware datetimes, or None if unparseable.

    Date-only precision widens, never narrows: the interval is
    the whole UTC day. Unparseable returns None and the pair is
    skipped + counted -- never guessed into the window.
    """
    raw = _text(record.get("published_at_raw")).strip()
    if not raw:
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        try:
            start = datetime.strptime(raw, "%Y-%m-%d").replace(
                tzinfo=timezone.utc)
        except ValueError:
            return None
        return start, start + timedelta(days=1) \
            - timedelta(seconds=1)
    parsed = None
    iso = raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw
    try:
        parsed = datetime.fromisoformat(iso)
    except ValueError:
        try:
            parsed = parsedate_to_datetime(raw)
        except (TypeError, ValueError):
            parsed = None
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    parsed = parsed.astimezone(timezone.utc)
    return parsed, parsed


def _within_window(current, prior):
    window = timedelta(hours=WINDOW_HOURS)
    gap = max(current[0] - prior[1], prior[0] - current[1])
    return gap <= window


def _filer_tokens(record):
    """EDGAR filer-name tokens, stopwords/suffixes removed."""
    tokens = _outlet_tokens(record)
    if tokens:
        return tokens
    match = _EDGAR_TITLE_RE.match(_text(record.get("title")))
    if match:
        return {t for t in _tokens(match.group(1))
                if t not in STOPWORDS and len(t) >= 3}
    return set()


def _edgar_cik(record):
    """Filer CIK from title or URL only -- never accession."""
    match = _EDGAR_TITLE_RE.match(_text(record.get("title")))
    if match:
        return match.group(2).lstrip("0") or "0"
    match = _EDGAR_URL_CIK_RE.search(
        _text(record.get("canonical_url")))
    if match:
        return match.group(1).lstrip("0") or "0"
    return None


def _match(token, current_field, prior_field):
    return {"token": token, "current_field": current_field,
            "prior_field": prior_field}


def _short_common_tag(matched_tokens):
    if len(matched_tokens) != 1:
        return []
    token = matched_tokens[0]["token"]
    if len(token) <= 4 or token in COMMON_TOKENS:
        return ["short_common_single_token"]
    return []


def _pair_candidates(current, prior):
    """Signal-class hits for one (current, prior) record pair.

    Returns (hits, jaccard) where hits maps class ->
    {matched_tokens, tags, corroboration}.
    """
    cur_title = _title_tokens(current)
    pri_title = _title_tokens(prior)
    cur_set, pri_set = set(cur_title), set(pri_title)
    union = cur_set | pri_set
    jaccard = (len(cur_set & pri_set) / len(union)
               if union else 0.0)
    hits = {}

    # Class 1: headline Jaccard + corroboration. Slug numerics
    # are headline-extension and never corroborate here.
    if jaccard >= JACCARD_THRESHOLD:
        corroboration = []
        matched = [_match(t, "title", "title")
                   for t in sorted(cur_set & pri_set)]
        shared_tickers = _ticker_tokens(current) \
            & _ticker_tokens(prior)
        if shared_tickers:
            corroboration.append("shared_ticker")
        cur_host, pri_host = _host(current), _host(prior)
        if cur_host and cur_host == pri_host \
                and cur_host not in AGGREGATOR_HOSTS:
            corroboration.append("shared_host")
        if _numeric_tokens(cur_title) \
                & _numeric_tokens(pri_title):
            corroboration.append("shared_numeric_title")
        if corroboration:
            hits["headline_jaccard"] = {
                "matched_tokens": matched,
                "tags": [],
                "corroboration": corroboration,
            }

    # Class 2: company token + rare numeric (title or slug).
    cur_company = _company_tokens(current)
    pri_company = _company_tokens(prior)
    cur_search = {t: "title" for t in cur_set}
    for t in _slug_tokens(current):
        cur_search.setdefault(t, "url_slug")
    for t in _ticker_tokens(current):
        cur_search.setdefault(t, "tickers")
    pri_search = {t: "title" for t in pri_set}
    for t in _slug_tokens(prior):
        pri_search.setdefault(t, "url_slug")
    for t in _ticker_tokens(prior):
        pri_search.setdefault(t, "tickers")
    company_matches = []
    for token, field in sorted(cur_company.items()):
        if token in pri_search:
            company_matches.append(
                _match(token, field, pri_search[token]))
    for token, field in sorted(pri_company.items()):
        if token in cur_search and token not in cur_company:
            company_matches.append(
                _match(token, cur_search[token], field))
    cur_numeric = {t: "title"
                   for t in _numeric_tokens(cur_title)}
    for t in _slug_numeric_tokens(current):
        cur_numeric.setdefault(t, "url_slug")
    pri_numeric = {t: "title"
                   for t in _numeric_tokens(pri_title)}
    for t in _slug_numeric_tokens(prior):
        pri_numeric.setdefault(t, "url_slug")
    numeric_matches = [
        _match(t, cur_numeric[t], pri_numeric[t])
        for t in sorted(set(cur_numeric) & set(pri_numeric))]
    if company_matches and numeric_matches:
        tags = []
        if any(m["current_field"] == "url_slug"
               or m["prior_field"] == "url_slug"
               for m in numeric_matches):
            tags.append("headline_extension")
        matched = company_matches + numeric_matches
        hits["company_numeric"] = {
            "matched_tokens": matched,
            "tags": tags + _short_common_tag(company_matches),
            "corroboration": [],
        }

    # Class 3: EDGAR filer-name token vs the other record,
    # whichever side the filing is on.
    for edgar, other, edgar_is_current in (
            (current, prior, True), (prior, current, False)):
        if edgar.get("source") != "edgar":
            continue
        filer = _filer_tokens(edgar)
        other_search = {t: "title"
                        for t in _title_tokens(other)}
        for t in _ticker_tokens(other):
            other_search.setdefault(t, "tickers")
        matched = []
        for token in sorted(filer & set(other_search)):
            if edgar_is_current:
                matched.append(_match(
                    token, "outlet_name", other_search[token]))
            else:
                matched.append(_match(
                    token, other_search[token], "outlet_name"))
        cik = _edgar_cik(edgar)
        if cik:
            # Label the side the CIK actually appears on, so
            # the log reconstructs the match (Data nit).
            if cik in _tokens(_text(other.get("title"))):
                cik_field = "title"
            elif cik in _tokens(_slug_text(other)):
                cik_field = "url_slug"
            else:
                cik_field = None
            if cik_field is not None:
                if edgar_is_current:
                    matched.append(
                        _match(cik, "cik", cik_field))
                else:
                    matched.append(
                        _match(cik, cik_field, "cik"))
        if matched:
            # Both records EDGAR: check both directions and
            # merge, never break after the first side.
            existing = hits.get("edgar_filer_name")
            if existing is None:
                hits["edgar_filer_name"] = {
                    "matched_tokens": matched,
                    "tags": _short_common_tag(matched),
                    "corroboration": [],
                }
            else:
                seen = {(m["token"], m["current_field"],
                         m["prior_field"])
                        for m in existing["matched_tokens"]}
                for match in matched:
                    key = (match["token"],
                           match["current_field"],
                           match["prior_field"])
                    if key not in seen:
                        existing["matched_tokens"].append(match)
                        seen.add(key)
                existing["tags"] = _short_common_tag(
                    existing["matched_tokens"])
    return hits, round(jaccard, 4)


def derive_event_candidates(records_by_id, ranked_pool_ids,
                            below_pool_ids, prior_accepts):
    """Log-only candidates: pool + below-pool vs prior accepts.

    ``prior_accepts`` is a list of {"record", "run_id", "date"}
    dicts (decision-index brief entries, current run excluded
    by the caller). Returns (candidates, summary); summary
    carries the pinned versions and per-class counts including
    zero, so a silent class is distinguishable from a broken
    one. Order: pool rank, then below-pool sorted bucket order
    (the canonical-URL flags footing), then prior record_id,
    then signal class in SIGNAL_CLASSES order.
    """
    subjects = (
        [("ranked_pool", i + 1, rid)
         for i, rid in enumerate(ranked_pool_ids)]
        + [("not_selected_below_pool", None, rid)
           for rid in sorted(below_pool_ids)])
    priors = [p for p in prior_accepts
              if isinstance(p, dict)
              and isinstance(p.get("record"), dict)]
    candidates = []
    skipped_unparseable = 0
    pairs_compared = 0
    for bucket, pool_rank, record_id in subjects:
        current = records_by_id.get(record_id)
        if not isinstance(current, dict):
            continue
        cur_interval = _published_interval(current)
        pair_hits = []
        for prior in priors:
            prior_record = prior["record"]
            prior_id = prior_record.get("record_id")
            if not prior_id or prior_id == record_id:
                continue
            pri_interval = _published_interval(prior_record)
            if cur_interval is None or pri_interval is None:
                skipped_unparseable += 1
                continue
            if not _within_window(cur_interval, pri_interval):
                continue
            pairs_compared += 1
            hits, jaccard = _pair_candidates(
                current, prior_record)
            for signal_class in SIGNAL_CLASSES:
                if signal_class not in hits:
                    continue
                hit = hits[signal_class]
                pair_hits.append({
                    "signal_class": signal_class,
                    "record_id": record_id,
                    "bucket": bucket,
                    "pool_rank": pool_rank,
                    "prior_record_id": prior_id,
                    "prior_run_id": prior.get("run_id"),
                    "prior_date": prior.get("date"),
                    "headline_jaccard": jaccard,
                    "matched_tokens": hit["matched_tokens"],
                    "tags": hit["tags"],
                    "corroboration": hit["corroboration"],
                    "verdict": None,
                })
        pair_hits.sort(key=lambda c: (
            c["prior_record_id"],
            SIGNAL_CLASSES.index(c["signal_class"])))
        candidates.extend(pair_hits)
    counts = {cls: 0 for cls in SIGNAL_CLASSES}
    for candidate in candidates:
        counts[candidate["signal_class"]] += 1
    summary = {
        "rule_version": EVENT_CANDIDATE_RULE_VERSION,
        "comparison_set_version": COMPARISON_SET_VERSION,
        "stopword_list_version": STOPWORD_LIST_VERSION,
        "jaccard_threshold": JACCARD_THRESHOLD,
        "window_hours": WINDOW_HOURS,
        "prior_accept_count": len(priors),
        "pairs_compared": pairs_compared,
        "skipped_unparseable_published_pairs":
            skipped_unparseable,
        "counts_by_class": counts,
    }
    return candidates, summary
