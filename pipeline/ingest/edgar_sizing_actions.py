"""Dispatch-only EDGAR page-1 sizing measurement (QA, Dec 29 2026).

Primary ruling #prs ts 1798564098.302349: QA owns the page-1
fetch today via the Actions-secret route -- no direct fetch
with an invented contact, because the declared SEC contact
lives only in the USER_AGENT_CONTACT Actions secret. This
module is that measurement slice: a manual workflow_dispatch
fetches page 1 (count=100) per form, records the raw entry
timestamps per form so Data's recompute is independent
(Data ts 1798562733.413169), and summarizes with
edgar_sizing.summarize_page (the three #360 nits folded in
there). Samples are pinned, not operator-chosen:

- ``daytime``: 8-K, 6-K, 4, SCHEDULE 13D (the four pinned
  EDGAR_FORM_TYPES, registry order).
- ``post_close_form4``: Form 4 alone, dispatched after
  14:00 MST, since Form 4 clusters after the close.

Measurement only: nothing is registered, enabled, polled on
a cadence, or stored; registry.json is untouched and
writes_attempted is 0 by construction (no store is even
constructed). The report JSON is the record: the workflow
cats it into the run log and uploads it as an artifact, so
the raw stamps are readable where Data can recompute from
them, not aggregates alone. Prefix spill occupies page
slots, so raw stamps cover every entry on the page;
exact-form record / filtered_form_mismatch / failure counts
ride alongside from parse_atom with the exact-form filter.
Each entry's accession number is recorded paired with its
stamp (``entries_recorded``, feed order): the Dec 29 daytime
13D page was 100 entries over 50 filings (role-pair entries),
so unique-accession counting -- not duplicate timestamps --
is the identity evidence Data pinned before 13D depth
reliance (#prs ts 1798584386.212059).

Fail-closed shapes: missing/blank/malformed
USER_AGENT_CONTACT refuses before any fetch (same preflight
as run.py); the contact value never enters the report. A
per-form fetch/parse failure is recorded named in the
report, remaining forms still measure (spacing kept), and
the CLI exits nonzero -- a partial sample never looks
complete. Host spacing is the registry 4/minute budget:
15s between fetches to www.sec.gov, slept before every
fetch after the first.
"""
import argparse
import json
import os
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

from pipeline.ingest import edgar_sizing, registry
from pipeline.ingest.edgar import (ACCESSION_RE,
                                   FeedParseError,
                                   _entry_link,
                                   parse_atom)
from pipeline.ingest.fetcher import (FetchError, UrllibTransport,
                                     fetch_feed)

SAMPLES = {
    "daytime": ("8-K", "6-K", "4", "SCHEDULE 13D"),
    "post_close_form4": ("4",),
}
PAGE_SIZE = 100
HOST_SPACING_SECONDS = 15.0
FETCH_TIMEOUT_SECONDS = 30
MAX_FEED_BYTES = 5_000_000
CONTACT_ENV = "USER_AGENT_CONTACT"


class MeasurementError(Exception):
    """Named, fail-closed measurement refusal."""


def _localname(tag):
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def entry_timestamps(feed_bytes):
    """Raw Atom <updated> text per entry, feed order.

    Every entry counts, exact-form or spill: spill occupies
    page slots, so censoring must see it. A missing <updated>
    yields None, which summarize_page counts unparseable --
    never silently dropped.
    """
    try:
        root = ET.fromstring(feed_bytes)
    except ET.ParseError as exc:
        raise FeedParseError("feed is not well-formed XML: %s" % exc)
    if _localname(root.tag) != "feed":
        raise FeedParseError("feed root is %r, expected <feed>"
                             % _localname(root.tag))
    stamps = []
    for entry in root:
        if _localname(entry.tag) != "entry":
            continue
        updated = None
        for child in entry:
            if _localname(child.tag) == "updated":
                updated = (child.text or "").strip() or None
                break
        stamps.append(updated)
    return stamps


def _child_text(entry, name):
    for child in entry:
        if _localname(child.tag) == name:
            return (child.text or "").strip()
    return ""


def entry_accessions(feed_bytes):
    """Accession number per entry, feed order; None if absent.

    Same identity source order as parse_atom (entry <id>,
    then summary, then link href), and the link itself is
    selected by parse_atom's own _entry_link (rel absent or
    "alternate" only -- a rel="self" href is never the
    filing link), so the sizing identity agrees exactly
    with the records the ingest parser would key on
    (Data #370 review nit 2).
    Every entry counts, spill included: spill occupies page
    slots. A missing accession yields None, which
    summarize_page counts as missing identity -- never
    dropped or guessed from a duplicate timestamp.
    """
    try:
        root = ET.fromstring(feed_bytes)
    except ET.ParseError as exc:
        raise FeedParseError("feed is not well-formed XML: %s" % exc)
    if _localname(root.tag) != "feed":
        raise FeedParseError("feed root is %r, expected <feed>"
                             % _localname(root.tag))
    accessions = []
    for entry in root:
        if _localname(entry.tag) != "entry":
            continue
        link = _entry_link(entry)
        match = (ACCESSION_RE.search(_child_text(entry, "id"))
                 or ACCESSION_RE.search(
                     _child_text(entry, "summary"))
                 or ACCESSION_RE.search(link))
        accessions.append(match.group(0) if match else None)
    return accessions


def _sorted_stamps(stamps):
    """Full sorted timestamp list for independent recompute.

    Parseable stamps sort by instant; unparseable/None keep
    their raw form at the end, counted, never hidden.
    """
    def key(value):
        parsed = edgar_sizing._parse_stamp(value)
        return (0, parsed.isoformat()) if parsed else (1, str(value))
    return sorted(stamps, key=key)


def default_fetch(url, headers):
    """Single-attempt GET via fetcher.py; (status, body).

    Network access lives only in fetcher.py (dormancy guard),
    so this reuses fetch_feed/UrllibTransport. One attempt:
    a retry would move fetched_at and break the spacing the
    sample is priced against, so a failure is recorded named
    and the sample can be re-dispatched whole.
    """
    try:
        result = fetch_feed(url, UrllibTransport(),
                            timeout=FETCH_TIMEOUT_SECONDS,
                            max_attempts=1, extra_headers=headers)
    except FetchError as exc:
        raise MeasurementError(exc.reason)
    if len(result.body) > MAX_FEED_BYTES:
        raise MeasurementError(
            "feed_too_large: over %d bytes" % MAX_FEED_BYTES)
    return result.status, result.body


def measure(sample, *, environ=None, fetch=None, sleep=None,
            clock=None, dispatch_id=""):
    """Run one pinned sample; return the report dict.

    Raises MeasurementError before any fetch when the sample
    is unknown or the contact is missing/malformed. Per-form
    failures land in the report (``ok`` false overall), they
    do not abort the remaining forms.
    """
    if sample not in SAMPLES:
        raise MeasurementError(
            "unknown_sample: %r (pinned: %s)"
            % (sample, ", ".join(sorted(SAMPLES))))
    environ = os.environ if environ is None else environ
    contact = (environ.get(CONTACT_ENV) or "").strip()
    if not contact or "\r" in contact or "\n" in contact:
        raise MeasurementError(
            "missing_user_agent_contact: env %s not set or "
            "malformed; refusing to fetch SEC without a "
            "declared User-Agent contact (fair access)"
            % CONTACT_ENV)
    fetch = fetch or default_fetch
    sleep = sleep or time.sleep
    clock = clock or (lambda: datetime.now(timezone.utc))
    headers = {
        "User-Agent": ("alpaca-paper-trading-news-ingest/1.0 (%s)"
                       % contact),
        "Accept": "application/atom+xml, application/xml, text/xml",
    }
    forms = []
    for index, form_type in enumerate(SAMPLES[sample]):
        if index:
            sleep(HOST_SPACING_SECONDS)
        url = registry.feed_url({
            "family": "edgar", "form_type": form_type,
            "count": PAGE_SIZE})
        record = {"form_type": form_type, "feed_url": url}
        try:
            status, body = fetch(url, headers)
            fetched_at = clock()
            stamps = entry_timestamps(body)
            accessions = entry_accessions(body)
            parsed = parse_atom(body, expected_form_type=form_type)
            summary = edgar_sizing.summarize_page(
                form_type, fetched_at, stamps, page_size=PAGE_SIZE,
                entry_accessions=accessions)
            record.update({
                "ok": True,
                "http_status": status,
                "fetched_at": summary["fetched_at"],
                "entries": summary["entries"],
                "entry_timestamps_sorted": _sorted_stamps(stamps),
                # Paired identity+stamp per entry, feed order,
                # so unique-accession recompute is independent
                # (sorted stamps alone lose the pairing).
                "entries_recorded": [
                    {"updated": stamp, "accession": accession}
                    for stamp, accession in zip(stamps, accessions)],
                "exact_form_records": len(parsed.records),
                "filtered_form_mismatch":
                    parsed.filtered_form_mismatch,
                "parse_failures": len(parsed.failures),
                "summary": summary,
                "pages_needed": edgar_sizing.pages_needed(summary),
            })
        except (MeasurementError, FeedParseError) as exc:
            record.update({"ok": False, "error": str(exc)})
        forms.append(record)
    return {
        "schema": "edgar-sizing-measurement/v1",
        "sample": sample,
        "dispatch_id": dispatch_id,
        "measured_at": clock().isoformat(),
        "page_size": PAGE_SIZE,
        "host_spacing_seconds": HOST_SPACING_SECONDS,
        "forms": forms,
        "ok": all(f["ok"] for f in forms),
        "writes_attempted": 0,
        "registration_or_enablement": "none; measurement only",
    }


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="EDGAR page-1 sizing measurement "
                    "(dispatch-only, read-only).")
    parser.add_argument("--sample", required=True,
                        choices=sorted(SAMPLES))
    parser.add_argument("--dispatch-id", default="")
    parser.add_argument("--report", required=True)
    args = parser.parse_args(argv)
    try:
        report = measure(args.sample, dispatch_id=args.dispatch_id)
    except MeasurementError as exc:
        report = {
            "schema": "edgar-sizing-measurement/v1",
            "sample": args.sample,
            "dispatch_id": args.dispatch_id,
            "ok": False,
            "error": str(exc),
            "forms": [],
            "writes_attempted": 0,
            "registration_or_enablement": "none; measurement only",
        }
    with open(args.report, "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2, sort_keys=True)
        fh.write("\n")
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
