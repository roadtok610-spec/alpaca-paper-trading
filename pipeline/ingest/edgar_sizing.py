"""Offline EDGAR per-form sizing analysis (dormant, no I/O).

Form 4 / Schedule 13D registration still owes a volume /
fresh-per-15 measurement (docs/tier1-body-verification.md; the
exact-form parser slice landed in edgar.py without registering
anything). The measurement method the team recorded (Primary
#prs ts 1798553155.847609, Pipeline ts 1798557932.387409, Data
ts 1798559136.063179) is: fetch page 1 per form (including a
post-close Form 4 sample, since Form 4 clusters after the
close), record fetched_at / entries / oldest / newest, count
entries within the 15 minutes before fetched_at, and flag the
sample censored when the page does not reach back across the
whole window -- a censored count is a lower bound on
fresh-per-15, never the rate itself, and page 2 is needed
before pinning per-form depth. Pacing is the other half:
forms share one sec.gov host budget (registry rate 4/minute,
i.e. 15s spacing), so depth per form trades against the tick
budget, and truncation must round-robin across forms rather
than starving whichever form sorts last (Pipeline design flag,
#prs thread ts 1798546650.450579).

This module is the offline half of that measurement: pure
functions over already-recorded page-1 fields. It performs no
fetch, holds no contact, registers/enables/polls nothing, and
is not wired into run.py. Whoever Primary pins as fetch owner
records the raw fields; anyone can then recompute the same
summary from them (Data's independent-recompute step), and
Pipeline can price pacing/depth from the same numbers instead
of from prose. Registration, enablement, and storage remain
Ben-gated; a sizing result is an input to that decision, not
the decision.

Definitions pinned here so every recompute agrees:

- Window: (fetched_at - window, fetched_at]. An entry exactly
  at the window start belongs to the previous tick's window
  (the pagination boundary rule: coverage back to the last
  tick), so it is not counted fresh here; an entry exactly at
  fetched_at is counted. Future-dated entries (clock skew)
  are counted separately and never counted fresh.
- Censored: the page was full (entries >= page_size) and its
  oldest parseable entry is still inside the window, so
  entries between the window start and that oldest entry may
  exist unseen on page 2. A short page (entries < page_size)
  is complete by construction, and a full page whose oldest
  entry is at/before the window start covers the window; in
  both cases entries_in_window is exact (subject to the
  unparseable count below).
- Unparseable/naive timestamps cannot prove freshness: they
  are counted, excluded from every count, and make the
  summary inexact (entries_in_window becomes a lower bound),
  same fail-closed shape as apply_lookback in edgar.py.
  Future-dated entries (clock skew) are likewise counted
  separately, never counted fresh, and make the summary
  inexact: a page whose stamps run ahead of fetched_at
  cannot prove its window count is complete (Data #360
  review nit 1, Dec 29 2026).
- No invented counts: a censored summary reports
  fresh_per_window as a lower bound with exact=False; it
  never extrapolates a rate from the page span. Span is
  reported as evidence, not converted into a filing count.
- Entries are not filings: the Dec 29 daytime sample's
  SCHEDULE 13D page carried 100 entries over 50 unique
  timestamps, each twice (role-pair entries per filing), so
  an entry count read as a filing count overstates volume
  2x while page-slot depth is still priced in entries.
  When the caller records each entry's accession number
  (``entry_accessions``, parallel to the stamps), the
  summary also pins unique_accessions,
  entries_per_unique_accession, duplicate_entries, and
  unique_accessions_in_window -- Data's pin before any 13D
  depth reliance (#prs ts 1798584386.212059). Without
  recorded accessions those fields are None, never guessed
  from duplicate timestamps; an entry with no accession
  makes the unique counts inexact (lower bounds), counted
  in missing_accessions. Two exactness scopes are kept
  apart (Data #370 review nits, Dec 29 2026):
  unique_accessions_exact_for_page covers the unique count
  over the entries on this page (exact iff every entry
  carried an accession -- censoring does not touch it, so
  a full 100-entry / 50-filing page is exact-for-page even
  when censored), while unique_accessions_exact_for_window
  covers unique_accessions_in_window and folds in
  censoring / unparseable / future-dated stamps exactly as
  fresh_per_window_exact does. unique_accessions_exact is
  retained as the window-scope alias. Likewise
  duplicate_entries and entries_per_unique_accession are
  None when missing_accessions > 0: computed over
  identified entries only they would read as page facts
  (3 entries / 1 identified / 2 missing would show ratio
  1.0, duplicates 0), so they are withheld, not labelled.
"""
import math
from datetime import datetime, timedelta, timezone

# Registry facts this analysis prices against (registry.json /
# registry.py at the time of writing): EDGAR sources poll q15
# at rate_limit_per_minute=4 on the shared www.sec.gov host,
# and bounded pagination caps depth at max_pages=4 per form
# (100 entries/page, <=400/form). They are parameters with
# these defaults, not constants baked into the arithmetic, so
# a registry change reprices without a code change.
DEFAULT_WINDOW_MINUTES = 15
DEFAULT_PAGE_SIZE = 100
DEFAULT_MAX_PAGES = 4
DEFAULT_HOST_SPACING_SECONDS = 15.0


def _parse_stamp(value):
    """Aware datetime or None (unparseable/naive proves nothing)."""
    if isinstance(value, datetime):
        stamp = value
    elif isinstance(value, str):
        try:
            stamp = datetime.fromisoformat(
                value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if stamp.tzinfo is None:
        return None
    return stamp.astimezone(timezone.utc)


def summarize_page(form_type, fetched_at, entry_timestamps,
                   window_minutes=DEFAULT_WINDOW_MINUTES,
                   page_size=DEFAULT_PAGE_SIZE,
                   entry_accessions=None):
    """Summarize one recorded page-1 fetch for one form.

    ``entry_timestamps`` are the page's entry stamps as recorded
    (ISO strings or aware datetimes), in any order, including
    any prefix-spill entries: spill occupies page slots, so it
    counts toward page fullness/censoring exactly as it does
    for pagination page-full detection. Callers who recorded
    only exact-form entries must say so via a smaller
    ``page_size`` or the censoring flag will understate.

    ``entry_accessions`` optionally records each entry's
    accession number in the same order (None/blank where the
    entry carried none). It must be parallel to
    ``entry_timestamps``; a length mismatch is a caller bug
    and raises, never a silently truncated identity list.

    Returns a plain dict (JSON-shaped, ISO strings) so the
    recorded fields and the summary can sit side by side in a
    report and be recomputed independently.
    """
    fetched = _parse_stamp(fetched_at)
    if fetched is None:
        raise ValueError("fetched_at must be a timezone-aware "
                         "timestamp, got %r" % (fetched_at,))
    if window_minutes <= 0:
        raise ValueError("window_minutes must be positive")
    if page_size <= 0:
        raise ValueError("page_size must be positive")
    window_start = fetched - timedelta(minutes=window_minutes)

    stamps = []
    unparseable = 0
    for value in entry_timestamps:
        stamp = _parse_stamp(value)
        if stamp is None:
            unparseable += 1
        else:
            stamps.append(stamp)
    entries = len(entry_timestamps)
    future_dated = sum(1 for s in stamps if s > fetched)
    in_window = sum(1 for s in stamps if window_start < s <= fetched)
    oldest = min(stamps) if stamps else None
    newest = max(stamps) if stamps else None

    page_full = entries >= page_size
    censored = bool(page_full and oldest is not None
                    and oldest > window_start)
    exact = (not censored and unparseable == 0
             and future_dated == 0)

    # Unique-accession identity (entries != filings). Only
    # computed from recorded accessions; duplicate timestamps
    # alone prove nothing about identity.
    if entry_accessions is None:
        accession_identity = {
            "accession_identity_recorded": False,
            "unique_accessions": None,
            "duplicate_entries": None,
            "entries_per_unique_accession": None,
            "unique_accessions_in_window": None,
            "missing_accessions": None,
            "unique_accessions_exact": False,
            "unique_accessions_exact_for_page": False,
            "unique_accessions_exact_for_window": False,
        }
    else:
        if len(entry_accessions) != entries:
            raise ValueError(
                "entry_accessions must be parallel to "
                "entry_timestamps (%d != %d)"
                % (len(entry_accessions), entries))
        identified = []
        missing = 0
        unique_in_window = set()
        for value, raw_accession in zip(entry_timestamps,
                                        entry_accessions):
            accession = (raw_accession.strip()
                         if isinstance(raw_accession, str)
                         else None)
            if not accession:
                missing += 1
                continue
            identified.append(accession)
            stamp = _parse_stamp(value)
            if stamp is not None and window_start < stamp <= fetched:
                unique_in_window.add(accession)
        unique = len(set(identified))
        # Page scope: identity over the entries on this page
        # is exact iff none is missing, censored or not.
        exact_for_page = missing == 0
        # Window scope: the in-window unique count also needs
        # the window itself proven (not censored, no
        # unparseable/future-dated stamps).
        exact_for_window = exact and missing == 0
        accession_identity = {
            "accession_identity_recorded": True,
            "unique_accessions": unique,
            # Withheld (None) when any identity is missing:
            # identified-only values would masquerade as page
            # facts. unique_accessions stays as the lower
            # bound it honestly is.
            "duplicate_entries": (
                len(identified) - unique if missing == 0
                else None),
            "entries_per_unique_accession": (
                len(identified) / unique
                if missing == 0 and unique else None),
            "unique_accessions_in_window": len(unique_in_window),
            "missing_accessions": missing,
            "unique_accessions_exact": exact_for_window,
            "unique_accessions_exact_for_page": exact_for_page,
            "unique_accessions_exact_for_window":
                exact_for_window,
        }
    summary = {
        "form_type": form_type,
        "fetched_at": fetched.isoformat(),
        "window_minutes": window_minutes,
        "window_start": window_start.isoformat(),
        "page_size": page_size,
        "entries": entries,
        "page_full": page_full,
        "oldest": oldest.isoformat() if oldest else None,
        "newest": newest.isoformat() if newest else None,
        "span_seconds": ((newest - oldest).total_seconds()
                         if oldest and newest else None),
        "entries_in_window": in_window,
        "future_dated": future_dated,
        "unparseable_timestamps": unparseable,
        "censored": censored,
        # Exact fresh-per-window, or a lower bound when not
        # exact. Never an extrapolated estimate.
        "fresh_per_window": in_window,
        "fresh_per_window_exact": exact,
    }
    summary.update(accession_identity)
    return summary


def pages_needed(summary, page_size=DEFAULT_PAGE_SIZE,
                 max_pages=DEFAULT_MAX_PAGES):
    """Depth a form needs to cover one window at the measured rate.

    Returns (pages, exceeds_max_pages, is_lower_bound). A
    censored/inexact summary yields a lower bound on depth:
    the true fresh count can only be higher, so pinning depth
    from it alone would under-provision -- fetch page 2 first
    (the recorded method). Zero fresh still needs the first
    page: coverage must be proven, not assumed.
    """
    if page_size <= 0 or max_pages <= 0:
        raise ValueError("page_size and max_pages must be positive")
    fresh = summary["fresh_per_window"]
    if fresh < 0:
        raise ValueError("fresh_per_window must be non-negative")
    pages = max(1, math.ceil(fresh / page_size)) if fresh else 1
    return {
        "form_type": summary["form_type"],
        "pages_needed": pages,
        "exceeds_max_pages": pages > max_pages,
        "is_lower_bound": not summary["fresh_per_window_exact"],
    }


def pacing_seconds(page_counts,
                   spacing_seconds=DEFAULT_HOST_SPACING_SECONDS):
    """Host-spacing cost of a tick's EDGAR pages, in seconds.

    All EDGAR forms share the one sec.gov host budget, so the
    budget cost is total pages x spacing regardless of form
    split: 4 forms x 4 pages x 15s = 240s. That is a budget
    upper bound, NOT elapsed sleep: the first fetch does not
    sleep and fetch time counts toward the interval (run.py),
    so actual waiting is at most (total_pages - 1) x spacing
    -- pacing_wait_seconds below (Data #360 review nit 3).
    Either way per-form depth is a tick-budget decision, not
    a per-form one.
    """
    if spacing_seconds < 0:
        raise ValueError("spacing_seconds must be non-negative")
    total_pages = sum(page_counts)
    if total_pages < 0:
        raise ValueError("page counts must be non-negative")
    return total_pages * spacing_seconds


def pacing_wait_seconds(page_counts,
                        spacing_seconds=DEFAULT_HOST_SPACING_SECONDS):
    """Upper bound on sleep actually waited for a tick's pages.

    Spacing is measured from the last fetch to the same host
    (run.py): the first page never sleeps, and each later
    page sleeps at most spacing minus the previous fetch's
    elapsed time. So 16 pages at 15s spacing wait at most
    15 x 15s = 225s, not the 240s budget pacing_seconds
    reports. Fetch/parse time only reduces the wait.
    """
    if spacing_seconds < 0:
        raise ValueError("spacing_seconds must be non-negative")
    total_pages = sum(page_counts)
    if total_pages < 0:
        raise ValueError("page counts must be non-negative")
    return max(0, total_pages - 1) * spacing_seconds


def allocate_pages(needs, max_total_pages,
                   max_pages_per_form=DEFAULT_MAX_PAGES):
    """Round-robin page allocation across forms under a budget.

    ``needs`` is an ordered list of pages_needed dicts (order
    is the caller's registry order). Every form gets its first
    page before any form gets a second, and so on, so a tight
    host/tick budget truncates depth evenly instead of
    starving the last form entirely -- the truncation shape
    Pipeline flagged for the 4-form case. Allocation never
    exceeds a form's need or ``max_pages_per_form``; forms
    allocated less than they need are named in ``starved``
    (counted, never silent), and a form whose need itself
    exceeds the per-form cap is starved by the cap even with
    budget to spare.
    """
    if max_total_pages < 0 or max_pages_per_form <= 0:
        raise ValueError("page budgets must be non-negative/"
                         "positive")
    forms = [need["form_type"] for need in needs]
    if len(set(forms)) != len(forms):
        raise ValueError("duplicate form_type in needs: %r" % (forms,))
    if any(need["pages_needed"] < 0 for need in needs):
        raise ValueError("pages_needed must be non-negative")
    allocation = {form: 0 for form in forms}
    remaining = max_total_pages
    depth = 1
    while remaining > 0:
        progressed = False
        for need in needs:
            if remaining <= 0:
                break
            form = need["form_type"]
            if (allocation[form] < depth
                    and allocation[form] < need["pages_needed"]
                    and allocation[form] < max_pages_per_form):
                allocation[form] += 1
                remaining -= 1
                progressed = True
        if not progressed:
            break
        depth += 1
    starved = [need["form_type"] for need in needs
               if allocation[need["form_type"]]
               < need["pages_needed"]]
    # A form whose need is itself a lower bound (censored /
    # inexact page) can look satisfied at its lower-bound
    # need while truly needing more; name those forms so a
    # satisfied-looking allocation is never read as proven
    # depth (Data #360 review nit 2).
    lower_bound_forms = [need["form_type"] for need in needs
                         if need.get("is_lower_bound")]
    return {
        "allocation": allocation,
        "total_pages": sum(allocation.values()),
        "starved": starved,
        "lower_bound_forms": lower_bound_forms,
    }
