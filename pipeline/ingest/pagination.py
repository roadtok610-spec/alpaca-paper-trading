"""Bounded pagination to the last tick (EDGAR + Alpaca News).

Ben directive relayed by Data in #pipeline ts 1798512798.342199 /
1798512806.650809; Primary sequencing ruling ts 1798513727.664059
accepted the QA design as the build spec: max_pages=4 starting
hypothesis (Alpaca <=200 items, EDGAR <=400/form), boundary =
``last_successful_fetch_ts[source]`` tick time from the validated
prior seen-set state (never oldest-item-ts), host budget / tick
deadline truncates first and counts it (never bursts),
``truncated=true`` rendered and never an invented count, auth
failure on any page = whole-tick failure / prior_missing reseed,
prior_missing = single page. Pipeline build notes
(ts 1798514776.475819) and Data review criteria
(ts 1798515980.164419) bind: late-arrival count rendered,
stop_reason deadline/host_budget distinct from page_cap,
cross-page dedupe before first_seen counting, shifting-window
offset fixture, Alpaca include_content payload/runtime measured.

This module is the pure accounting half: it merges pages, dedupes
by source-native identity (Alpaca article id / EDGAR accession)
before any first_seen counting, checks newest-first ordering, and
decides whether another page may be fetched. run.py owns the
fetch loop, host spacing, and failure semantics, which are
unchanged from the single-page contract: a page fetch failure is
handled exactly as a page-1 failure today, and partial pages are
never recorded as a complete fetch.

Dormancy: pagination only ever fetches extra pages for sources
already enabled in the registry, inside the existing dry-run /
write gates. It enables no source, changes no cadence, and writes
nothing by itself; Phase 4 / recurring writes stay Ben-gated.
A prior_missing tick fetches a single page, so the first tick
after this lands behaves exactly as today.
"""
from datetime import datetime, timezone

# Families with a page mechanism: Alpaca next_page_token, EDGAR
# start offset. Every other family stays single-page and carries
# no pagination block in the report.
PAGINATED_FAMILIES = ("edgar", "alpaca-news")

# Registry max_pages is validated to 1..MAX_PAGES_LIMIT: a config
# edit cannot silently raise the approved starting hypothesis.
MAX_PAGES_LIMIT = 4

# Seconds of tick guard kept in reserve before fetching an extra
# page, for the remaining sources' first pages plus batching and
# the manifest. Extra pages are the first thing truncated when
# the tick runs long; a later source's page 1 is never starved
# by an earlier source's burst pages. Allocation order across
# the two EDGAR forms is registry order (8-K before 6-K) under
# this shared reserve; if the readout shows 6-K truncating on
# deadline/host_budget while 8-K pages deep, that is the named
# signal to revisit allocation (interleaving), not a silent gap.
DEADLINE_RESERVE_SECONDS = 30.0

STOP_REASONS = (
    "reached_boundary",
    "no_next_page",
    "page_cap",
    "prior_missing_single_page",
    "no_boundary_single_page",
    "invalid_boundary_single_page",
    "host_budget",
    "deadline",
    "cap_headroom",
    "ordering_violation_cap",
    "invalid_page_token",
    "repeated_page_token",
    "throttled",
    "auth_failed",
    "not_modified",
    "fetch_failed",
    "feed_parse_error",
)

# Stop reasons that mean coverage back to the boundary was NOT
# proven and more items may exist beyond what was fetched. The
# count beyond the stop point is unknown by construction, so
# the report renders truncated=true, never an invented number.
TRUNCATED_STOP_REASONS = frozenset((
    "page_cap",
    "host_budget",
    "deadline",
    "cap_headroom",
    "ordering_violation_cap",
    "invalid_page_token",
    "repeated_page_token",
))


def parse_item_ts(raw):
    """Aware datetime for an item timestamp, or None.

    ISO-8601 only (Alpaca created_at, EDGAR Atom <updated>).
    A naive or unparseable stamp cannot prove an item is at or
    before the boundary, so it returns None and the caller
    counts it rather than waving it through.
    """
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    try:
        parsed = datetime.fromisoformat(
            text.replace("Z", "+00:00")
            if text.endswith("Z") else text)
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _iso_z(moment):
    if moment is None:
        return None
    return moment.astimezone(timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


class PaginationTracker:
    """Merge fetched pages for one source in one tick.

    ``boundary`` is an aware datetime or None (prior_missing /
    no boundary: single page, decided by the caller). Records
    keep first occurrence order (newest page first); a repeated
    source-native identity on a later page -- the shifting
    window case, where new items between page fetches push
    already-seen items onto the next page -- is counted in
    ``duplicates_across_pages`` and dropped before first_seen
    counting, so burst ticks do not inflate churn.
    """

    def __init__(self, *, max_pages, boundary):
        self.max_pages = max_pages
        self.boundary = boundary
        self.records = []
        self.failures = []
        self.pages_fetched = 0
        self.payload_bytes = 0
        self.duplicates_across_pages = 0
        # EDGAR prefix-match spill filtered by the parser
        # (edgar.py form pinning): counted here so items_seen
        # footing and failure item_index offsets stay exact
        # across pages. Zero for Alpaca News.
        self.filtered_form_mismatch = 0
        self.ordering_violations = 0
        self.unparseable_item_ts = 0
        self.items_beyond_boundary = 0
        self.oldest_item_ts = None
        self._seen_native_ids = set()
        self._items_before_page = 0
        self._prev_page_last_ts = None

    def add_page(self, parsed, *, payload_bytes=0):
        """Merge one parsed page; return True if this page proves
        coverage back to the boundary (monotonic newest-first
        and contains an item at or before the boundary)."""
        self.pages_fetched += 1
        self.payload_bytes += payload_bytes
        filtered = getattr(parsed, "filtered_form_mismatch", 0)
        if isinstance(filtered, int) \
                and not isinstance(filtered, bool) and filtered > 0:
            self.filtered_form_mismatch += filtered
        else:
            filtered = 0
        page_ts = []
        page_unparseable = 0
        for observation in parsed.records:
            stamp = parse_item_ts(observation.pub_date_raw)
            if stamp is None:
                page_unparseable += 1
            page_ts.append(stamp)
        self.unparseable_item_ts += page_unparseable
        # Ordering guard: the stop rule assumes newest-first
        # within and across pages. A non-monotonic page, an
        # unparseable stamp, or a page that starts newer than
        # the previous page ended cannot prove coverage, so it
        # never early-stops; pagination continues to the cap
        # and the violation is counted, never silent.
        monotonic = page_unparseable == 0
        known = [stamp for stamp in page_ts if stamp is not None]
        for earlier, later in zip(known, known[1:]):
            if later > earlier:
                monotonic = False
        if known and self._prev_page_last_ts is not None \
                and known[0] > self._prev_page_last_ts:
            monotonic = False
        if not monotonic:
            self.ordering_violations += 1
        if known:
            self._prev_page_last_ts = known[-1]
            oldest = min(known)
            if self.oldest_item_ts is None \
                    or oldest < self.oldest_item_ts:
                self.oldest_item_ts = oldest
        for observation, stamp in zip(parsed.records, page_ts):
            native_id = observation.source_native_id
            if native_id and native_id in self._seen_native_ids:
                self.duplicates_across_pages += 1
                continue
            if native_id:
                self._seen_native_ids.add(native_id)
            self.records.append(observation)
            if self.boundary is not None and stamp is not None \
                    and stamp <= self.boundary:
                self.items_beyond_boundary += 1
        for failure in parsed.failures:
            adjusted = dict(failure)
            if isinstance(adjusted.get("item_index"), int):
                adjusted["item_index"] += self._items_before_page
            self.failures.append(adjusted)
        self._items_before_page += (
            len(parsed.records) + len(parsed.failures) + filtered)
        if self.boundary is None or not monotonic:
            return False
        return any(stamp is not None and stamp <= self.boundary
                   for stamp in page_ts)

    def block(self, *, stop_reason, fetch_seconds=None,
              late_arrivals=None, truncated=None):
        """The report block for this source. Counts only: the
        page token itself never enters the report, and a
        truncated fetch renders truncated=true with no invented
        count of what was missed."""
        return {
            "pages_fetched": self.pages_fetched,
            "page_cap": self.max_pages,
            "page_cap_hit": stop_reason in (
                "page_cap", "ordering_violation_cap"),
            "stop_reason": stop_reason,
            "truncated": (stop_reason in TRUNCATED_STOP_REASONS
                          if truncated is None else truncated),
            "boundary_ts": _iso_z(self.boundary),
            "oldest_item_ts_fetched": _iso_z(self.oldest_item_ts),
            "items_beyond_boundary": self.items_beyond_boundary,
            "late_arrivals": late_arrivals,
            "duplicates_across_pages":
                self.duplicates_across_pages,
            "filtered_form_mismatch":
                self.filtered_form_mismatch,
            "ordering_violations": self.ordering_violations,
            "unparseable_item_ts": self.unparseable_item_ts,
            "payload_bytes": self.payload_bytes,
            "fetch_seconds": (
                round(fetch_seconds, 3)
                if isinstance(fetch_seconds, (int, float))
                else None),
        }


def decide_next_page(*, pages_fetched, max_pages, reached_boundary,
                     has_next_page, ordering_violations=0,
                     token_issue=None, remaining_seconds=None,
                     required_sleep_seconds=0.0,
                     cap_headroom_ok=True):
    """Stop reason if pagination must stop, else None to fetch
    the next page. Order matters: proven coverage and a clean
    end of pages win over every budget; budgets are checked
    before the next fetch so spacing is never burst past."""
    if reached_boundary:
        return "reached_boundary"
    if token_issue is not None:
        return token_issue
    if not has_next_page:
        return "no_next_page"
    if pages_fetched >= max_pages:
        if ordering_violations:
            return "ordering_violation_cap"
        return "page_cap"
    if remaining_seconds is not None:
        if remaining_seconds <= DEADLINE_RESERVE_SECONDS:
            return "deadline"
        if required_sleep_seconds > (
                remaining_seconds - DEADLINE_RESERVE_SECONDS):
            return "host_budget"
    if not cap_headroom_ok:
        return "cap_headroom"
    return None


def write_cap_headroom_ok(*, usage, existing_records,
                          source_records, page_size,
                          class_a_cap, put_cap):
    """Upper-bound Class A / Put headroom for one more page.

    Batches are per layer (raw + normalized, 500 records per
    batch) plus the manifest Put. The estimate assumes the next
    page is full and every record survives dedupe, so fetching
    it cannot manufacture a cap_exceeded that a single page
    would not have produced. Bytes are not estimated here: the
    payload_bytes readout is the measurement, and a full
    include_content page is orders of magnitude under the
    50 MB/run byte cap at max_pages=4.
    """
    records_upper = existing_records + source_records + page_size
    batches_per_layer = -(-records_upper // 500)
    projected_puts = 2 * batches_per_layer + 1
    return (
        usage.get("class_a_attempts", 0) + projected_puts
        <= class_a_cap
        and usage.get("put_attempts", 0) + projected_puts
        <= put_cap)
