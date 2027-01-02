"""EDGAR always-pass headline triage (Ben Jan 1, 2027).

Ben direction (main chat Jan 1 13:54 MST, relayed #pipeline
ts 1798836897.820319): EDGAR items always pass headline
rejection -- headline triage on a bare ``8-K (Filer)`` title is
noise. Only NEW EDGAR items (not already_curated) get a
required body read. Primary sequencing (ts 1798837624.894059):
cap 5 EDGAR body reads per cycle, priority EX-99.1 exhibits
first, then oldest carry, then fresh; overflow carries with
age priority and never competes with fresh tranches of other
sources; an EDGAR item still undecided when its filing age
exceeds 3 trading days is dropped explicitly that cycle --
named with age, never silent starvation.

Primary ruling on the three pins (ts 1798841157.180999,
adopting Data ts 1798839974.500629, QA concurring
ts 1798840611.259129):

1. A stale drop writes a distinct ``stale_drop``
   decision-index entry the same cycle (not body_reject, so
   the body/failure-decided split and reject-quality metrics
   never absorb never-read items; no resurrection loop).
2. Cap accounting: a failed read consumes its slot;
   transport-class failures carry ONCE, the retry consumes a
   slot in its cycle, and a second transport failure is
   failure-decided by name rather than re-queuing (one
   persistently failing oldest carry must not re-take top
   priority every cycle until the stale drop). Permanent
   failures (403/robots) do not carry at all.
3. EX-99.1 unprovable from normalized metadata is tagged
   ``exhibit=unknown``, ranked as non-exhibit, and unknowns
   are counted per cycle so a priority miss is measurable
   instead of invisible. No URL-shape guessing: the tag comes
   only from an explicit exhibit field in the record.

This module is the pure core: classification, priority,
stale age, and scrape-outcome accounting. It reads no store,
fetches nothing, and writes nothing. triage_actions derives
the plan from the run records + submitted buckets and
enforces it before any Put; decision_index persists the
selection in triage-report/v9 and indexes stale_drop at
close; the headline log carries STALE-DROP lines so a
pending (pre-close) folder already counts the drop in
dedupe and the item cannot resurrect between triage and
close.

Failure-decided indexing (Data BLOCK on PR #429, QA
concurring, Primary confirming): a second transient failure
or any permanent failure is indexed the same cycle under
its own ``failure_decided`` decision kind -- never
body_reject (no body was read and rejected) and never
stale_drop (the read was attempted and failed) -- exact-
covered at close/backfill and carried as FAILURE-DECIDED
headline-log lines so pending dedupe counts it before
close. The outcome accounting, including the prior-cycle
transport-failure IDs it was derived from, persists in the
triage report (pending_scrape before the scrape, final
after it), so the one-retry bound cannot reset silently on
a forgotten operator input and close can recompute the
outcomes from the persisted scrape results and compare.
Transient-vs-permanent classification is explicit below:
an unrecognized reason defaults to transient/carry, named
and counted -- never terminal by fall-through.

Named limits, stated plainly:

- Trading-day age counts weekdays. There is no market
  holiday calendar in the pipeline today, so a holiday
  weekday counts toward the 3 days and an item can stale-drop
  one calendar day early across a holiday. ``holidays`` is an
  explicit parameter so a calendar can be supplied without
  redefining the rule; the dispatch passes none today.
- Normalized EDGAR records carry no exhibit field today, so
  every EDGAR item tags exhibit=unknown and ranks as
  non-exhibit until ingest stamps one. The per-cycle unknown
  count is exactly the measure of that gap.
- Carry identity comes from the operator-supplied prior
  undecided IDs (the same input that drives the resurface
  count); without it every new EDGAR item ranks as fresh and
  the selection says so (``carry_known: false``), never a
  fabricated carry set.
"""
import re
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

EDGAR_RULE_VERSION = "edgar-always-pass/v1"
# Primary cap: 5 EDGAR body reads per cycle.
EDGAR_CYCLE_CAP = 5
# Stale metric: filing age exceeds 3 trading days.
EDGAR_STALE_TRADING_DAYS = 3
# Transport failures carry once; the second is failure-decided.
EDGAR_TRANSPORT_RETRIES = 1

EXHIBIT_EX_99_1 = "ex_99_1"
EXHIBIT_NON_EXHIBIT = "non_exhibit"
EXHIBIT_UNKNOWN = "unknown"

# Failure classification (Data BLOCK item 3 on PR #429):
# pinned explicitly before failure-decided indexing makes a
# classification terminal. The vocabulary below enumerates
# every scrape failure reason the codebase emits
# (scraper.py scrape_one/_finish/_materialize_feed_body and
# the Google News decoder reasons it surfaces). Three
# classes, plus a named unknown default:
#
# - transient: no body was read and the failure says
#   nothing durable about the filing (transport error,
#   throttling, 5xx, robots.txt unavailable, decode 429).
#   Carries ONCE; a second transient failure is
#   failure-decided. Throttled/5xx/robots_unavailable must
#   never become permanent by fall-through.
# - permanent: retrying next cycle would reproduce the
#   same refusal (robots disallow / robots fetch forbidden,
#   bot-wall 401/403, paywall, gone 404/410, other 4xx,
#   invalid URL, extraction too short, no primary
#   document). Failure-decided immediately, never carries.
# - operator_side_carry: our own side prevented the read
#   (missing EDGAR contact, Put cap exhausted). The filing
#   is never decided for our config/budget: it carries
#   undecided (stale_drop remains the bound), named.
# - unknown_default_transient: any reason not enumerated
#   here (a future scraper reason, a missing reason) is
#   treated as transient -- carry once, then decided --
#   and counted by name in the persisted outcomes, so a
#   new reason can never become terminal by fall-through
#   and its arrival is visible instead of silent.
TRANSIENT_FAILURE_REASONS = frozenset({
    "transport_error",
    "throttled_http_429",
    "throttled_http_503",
    "robots_unavailable",
    "decode_429",
    "decode_failed",
    "crawl_delay_invalid",
    "crawl_delay_exceeded",
    "redirect_without_location",
    "too_many_redirects",
    "invalid_response_body",
    "signature_missing",
    "rpc_shape_changed",
})
PERMANENT_FAILURE_REASONS = frozenset({
    "invalid_url",
    "robots_disallowed",
    "robots_fetch_forbidden",
    "unsupported_content_type",
    "edgar_no_primary_document",
    "paywalled_snippet",
    "extraction_too_short",
    "headline_body_mismatch",
    "feed_body_too_short",
})
OPERATOR_SIDE_CARRY_REASONS = frozenset({
    "edgar_contact_missing",
    "cap_exceeded",
})
# Back-compat name: the transient set is the transport
# class pin 2 bounded-retries.
TRANSPORT_FAILURE_REASONS = TRANSIENT_FAILURE_REASONS

_HTTP_REASON_RE = re.compile(
    r"^(throttled_http|paywalled_http|"
    r"bot_wall_or_forbidden_http|gone_http|http)_(\d{3})$")
# Bare http_<status> (scraper._finish fall-through for
# non-2xx): 408/425/429 and every 5xx are transient; other
# 4xx and stray 3xx are permanent. The prefixed forms are
# fixed by the scraper's own table (throttled 429/503,
# paywalled 402/451, bot-wall 401/403, gone 404/410); the
# prefix decides, so a future status under a known prefix
# classifies by its named meaning, not by fall-through.
_TRANSIENT_HTTP_STATUSES = frozenset({408, 425, 429})


def classify_scrape_failure(reason):
    """transient / permanent / operator_side_carry /
    unknown_default_transient for one scrape failure reason.

    Explicit sets first, then the HTTP-status patterns the
    scraper emits; anything else is the named unknown
    default (transient), never permanent by fall-through.
    """
    if reason in TRANSIENT_FAILURE_REASONS:
        return "transient"
    if reason in PERMANENT_FAILURE_REASONS:
        return "permanent"
    if reason in OPERATOR_SIDE_CARRY_REASONS:
        return "operator_side_carry"
    if isinstance(reason, str):
        match = _HTTP_REASON_RE.match(reason)
        if match:
            prefix, status = match.group(1), int(match.group(2))
            if prefix == "throttled_http":
                return "transient"
            if prefix in ("paywalled_http",
                          "bot_wall_or_forbidden_http",
                          "gone_http"):
                return "permanent"
            if status in _TRANSIENT_HTTP_STATUSES \
                    or 500 <= status < 600:
                return "transient"
            return "permanent"
    return "unknown_default_transient"


class EdgarTriageError(Exception):
    """The submitted buckets break the EDGAR always-pass rule.

    ``reason`` is the machine-readable named state; ``detail``
    names the IDs and the expected selection so the redispatch
    is mechanical.
    """

    def __init__(self, reason, detail):
        super().__init__(detail)
        self.reason = reason
        self.detail = detail


def is_edgar_record(record):
    """True iff the normalized record is an EDGAR filing.

    Family-level: ``source`` is the source family
    (normalize.py), so ``source == "edgar"`` covers edgar-8k
    and edgar-6k alike. The provenance source_id is the
    fallback for records whose family field is absent.
    """
    if not isinstance(record, dict):
        return False
    if record.get("source") == "edgar":
        return True
    provenance = record.get("provenance") or {}
    source_id = provenance.get("source_id")
    return isinstance(source_id, str) \
        and source_id.startswith("edgar-")


_EXHIBIT_RE = re.compile(r"^EX[- ]?99\.1$", re.IGNORECASE)


def exhibit_tag(record):
    """ex_99_1 / non_exhibit / unknown, metadata only.

    Provable means an explicit exhibit field on the record
    (``exhibit_type`` / ``exhibit`` at top level or under
    provenance). A present non-EX-99.1 value is a proven
    non-exhibit; absence is unknown. The canonical URL is
    never consulted -- URL shape is not evidence (pin 3).
    """
    if not isinstance(record, dict):
        return EXHIBIT_UNKNOWN
    provenance = record.get("provenance") or {}
    for container in (record, provenance):
        for field in ("exhibit_type", "exhibit"):
            value = container.get(field)
            if isinstance(value, str) and value.strip():
                if _EXHIBIT_RE.match(value.strip()):
                    return EXHIBIT_EX_99_1
                return EXHIBIT_NON_EXHIBIT
    return EXHIBIT_UNKNOWN


def _published_date(record):
    """Filing date (UTC) from published_at_raw, or None.

    EDGAR Atom stamps are ISO-8601; RFC-822 is accepted for
    robustness. An unparseable stamp proves no age: the item
    is never stale-dropped on a guess and ranks oldest-last
    within its priority class under its own named count.
    """
    raw = record.get("published_at_raw") \
        if isinstance(record, dict) else None
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    try:
        stamp = datetime.fromisoformat(
            text.replace("Z", "+00:00"))
    except ValueError:
        try:
            stamp = parsedate_to_datetime(text)
        except (TypeError, ValueError):
            return None
    if stamp is None:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone.utc).date()


def trading_days_between(start, end, holidays=()):
    """Trading days elapsed from ``start`` to ``end``.

    Counts weekdays strictly after ``start`` up to and
    including ``end``, excluding any supplied holiday dates.
    Same-day filing = 0; filed Friday, judged Monday = 1.
    Future-dated filings are 0 (clock skew is not staleness).
    """
    if end <= start:
        return 0
    holiday_set = set(holidays)
    days = 0
    cursor = start
    while cursor < end:
        cursor += timedelta(days=1)
        if cursor.weekday() < 5 and cursor not in holiday_set:
            days += 1
    return days


def plan_edgar_cycle(records_by_id, *, new_ids, cycle_date,
                     carry_ids=None, holidays=()):
    """The cycle's EDGAR selection, derived from the records.

    ``new_ids`` are this cycle's not-already-curated item IDs
    (every bucket except already_curated); only EDGAR records
    among them are planned -- already_curated EDGAR needs no
    body read and is never re-planned. ``carry_ids`` are the
    prior cycle's undecided IDs still present (None = not
    supplied, named in the plan); a new EDGAR item in that set
    is carry, the rest fresh. ``cycle_date`` is the run date
    (a ``date``); filing age is judged against it.

    Returns the plan dict persisted in triage-report/v9:
    selected (priority order, at most EDGAR_CYCLE_CAP),
    overflow_carry (priority order), stale_drops (with age),
    exhibit counts incl. unknowns, and per-item tags for every
    planned item. Priority: EX-99.1 first, then oldest carry,
    then fresh; inside a class oldest filing first, record_id
    as the deterministic tie-break. Stale items (age exceeds
    EDGAR_STALE_TRADING_DAYS) drop before selection -- a stale
    EX-99.1 drops too; the metric is age, not merit.
    """
    if not isinstance(cycle_date, date):
        raise EdgarTriageError(
            "edgar_cycle_date_invalid",
            "cycle_date %r is not a date" % (cycle_date,))
    carry_known = carry_ids is not None
    carry_set = set(carry_ids or ())
    items = []
    for record_id in new_ids:
        record = records_by_id.get(record_id)
        if record is None or not is_edgar_record(record):
            continue
        published = _published_date(record)
        age = (trading_days_between(published, cycle_date,
                                    holidays)
               if published is not None else None)
        items.append({
            "record_id": record_id,
            "exhibit": exhibit_tag(record),
            "carry": record_id in carry_set,
            "published_date": (published.isoformat()
                               if published else None),
            "age_trading_days": age,
        })

    def priority(item):
        # EX-99.1 first; then oldest carry; then fresh.
        # Unknown exhibit ranks as non-exhibit (pin 3).
        if item["exhibit"] == EXHIBIT_EX_99_1:
            klass = 0
        elif item["carry"]:
            klass = 1
        else:
            klass = 2
        published = item["published_date"] or "9999-12-31"
        return (klass, published, item["record_id"])

    stale = [i for i in items
             if i["age_trading_days"] is not None
             and i["age_trading_days"]
             > EDGAR_STALE_TRADING_DAYS]
    stale_ids = {i["record_id"] for i in stale}
    live = sorted(
        (i for i in items if i["record_id"] not in stale_ids),
        key=priority)
    selected = live[:EDGAR_CYCLE_CAP]
    overflow = live[EDGAR_CYCLE_CAP:]
    for item in items:
        if item["record_id"] in stale_ids:
            item["disposition"] = "stale_drop"
        elif item in selected:
            item["disposition"] = "selected"
        else:
            item["disposition"] = "overflow_carry"
    return {
        "rule_version": EDGAR_RULE_VERSION,
        "cap": EDGAR_CYCLE_CAP,
        "stale_trading_days": EDGAR_STALE_TRADING_DAYS,
        "carry_known": carry_known,
        "new_edgar": len(items),
        "exhibit_counts": {
            EXHIBIT_EX_99_1: sum(
                1 for i in items
                if i["exhibit"] == EXHIBIT_EX_99_1),
            EXHIBIT_NON_EXHIBIT: sum(
                1 for i in items
                if i["exhibit"] == EXHIBIT_NON_EXHIBIT),
            EXHIBIT_UNKNOWN: sum(
                1 for i in items
                if i["exhibit"] == EXHIBIT_UNKNOWN),
        },
        "selected_ids": [i["record_id"] for i in selected],
        "overflow_carry_ids": [i["record_id"]
                               for i in overflow],
        "stale_drop_ids": sorted(stale_ids),
        "items": sorted(items,
                        key=lambda i: i["record_id"]),
    }


def enforce_edgar_plan(plan, *, reject_ids, ranked_pool_ids,
                       below_pool_ids):
    """Fail loud if the submitted buckets break the plan.

    Always-pass: no planned EDGAR item may sit in headline
    rejects. Selected items must be in the ranked pool (the
    required body read); overflow carry and stale drops must
    be submitted below-pool (code reclassifies stale drops
    into their own bucket for the report/log/index; overflow
    stays below-pool undecided and resurfaces). Any other
    placement refuses before any Put, naming the expected
    selection so Data's redispatch is mechanical.
    """
    planned = {i["record_id"]: i["disposition"]
               for i in plan["items"]}
    if not planned:
        return
    rejects = set(reject_ids)
    pool = set(ranked_pool_ids)
    below = set(below_pool_ids)
    in_rejects = sorted(r for r in planned if r in rejects)
    if in_rejects:
        raise EdgarTriageError(
            "edgar_headline_reject_forbidden",
            "EDGAR item(s) %s submitted as headline rejects; "
            "EDGAR always passes headline rejection (%s) -- "
            "move selected %s to the ranked pool and overflow/"
            "stale %s to below-pool, then redispatch; nothing "
            "was written"
            % (in_rejects, EDGAR_RULE_VERSION,
               plan["selected_ids"],
               plan["overflow_carry_ids"]
               + plan["stale_drop_ids"]))
    misplaced = []
    for record_id, disposition in sorted(planned.items()):
        want_pool = disposition == "selected"
        if want_pool and record_id not in pool:
            misplaced.append(
                "%s selected but not in ranked pool"
                % record_id)
        elif not want_pool and record_id not in below:
            misplaced.append(
                "%s %s but not below-pool"
                % (record_id, disposition))
    if misplaced:
        raise EdgarTriageError(
            "edgar_selection_mismatch",
            "submitted buckets break the EDGAR selection "
            "(%s, cap %d, EX-99.1 > oldest carry > fresh, "
            "stale >%d trading days): %s. Expected selected "
            "(ranked pool) %s, overflow carry (below-pool) "
            "%s, stale_drop (below-pool, reclassified by "
            "code) %s; exhibit_unknown=%d. Nothing was "
            "written; redispatch with the selection placed "
            "as named"
            % (EDGAR_RULE_VERSION, plan["cap"],
               plan["stale_trading_days"],
               "; ".join(misplaced), plan["selected_ids"],
               plan["overflow_carry_ids"],
               plan["stale_drop_ids"],
               plan["exhibit_counts"][EXHIBIT_UNKNOWN]))


def pending_edgar_outcomes(plan, *,
                           prior_transport_failure_ids=()):
    """Pre-scrape outcome accounting persisted in the report.

    The triage report Puts before scrape (already_curated
    must persist before any fetch), so the selected items'
    outcomes cannot be final yet. This pending shape carries
    the prior-cycle transport-failure IDs the derivation
    will use -- persisted before the scrape, so a crash or a
    forgotten operator input on repair cannot reset the
    one-retry bound silently. triage_actions re-Puts the
    report with the final shape after scrape; close/backfill
    refuse a still-pending report by name. An empty
    selection is final immediately (nothing to scrape).
    """
    selected = list(plan["selected_ids"])
    return {
        "rule_version": EDGAR_RULE_VERSION,
        "status": "final" if not selected else "pending_scrape",
        "selected": len(selected),
        "slots_consumed": 0,
        "counts_by_outcome": {},
        "carry_ids": [],
        "failure_decided_ids": [],
        "prior_transport_failure_ids": sorted(
            set(prior_transport_failure_ids or ())),
        "unknown_failure_reasons": {},
        "outcomes": [],
    }


def edgar_scrape_outcomes(plan, scrape_results, *,
                          prior_transport_failure_ids=()):
    """Per-selected-item outcome accounting after scrape.

    Every selected item consumed a cap slot whether its read
    landed or failed (pin 2). Outcomes: ``body_stored`` (read
    landed; Data decides accept/reject + shadow score),
    ``transport_failure_carry`` (first transient failure;
    carries once, retry consumes a slot next cycle),
    ``transport_failure_decided`` (second transient failure;
    failure-decided, indexed under the ``failure_decided``
    kind, never re-queues), ``permanent_failure_decided``
    (explicit permanent class; does not carry, indexed the
    same way), ``not_attempted_carry`` (wave target / time
    budget / cap deferral reached it first, or an
    operator-side reason prevented the read; carries
    undecided -- named, never silent).
    ``prior_transport_failure_ids`` are the items the
    operator reports as already having burned their one
    transient retry in a prior cycle; they persist in the
    returned accounting so close/QA can verify the bound
    from the artifact. Unrecognized failure reasons classify
    ``unknown_default_transient`` and are counted by name in
    ``unknown_failure_reasons``.
    """
    prior = set(prior_transport_failure_ids or ())
    by_id = {}
    for entry in scrape_results or ():
        if isinstance(entry, dict) and entry.get("article_id"):
            by_id[entry["article_id"]] = entry
    outcomes = []
    unknown_reasons = {}
    for record_id in plan["selected_ids"]:
        entry = by_id.get(record_id) or {}
        status = entry.get("status")
        reason = entry.get("reason")
        classification = None
        if status in ("scraped", "body_materialized",
                      "body_materialized_existing"):
            outcome = "body_stored"
        elif status == "failed":
            classification = classify_scrape_failure(reason)
            if classification == "permanent":
                outcome = "permanent_failure_decided"
            elif classification == "operator_side_carry":
                outcome = "not_attempted_carry"
            else:
                # transient or unknown_default_transient:
                # carry once, second failure decided.
                outcome = ("transport_failure_decided"
                           if record_id in prior
                           else "transport_failure_carry")
                if classification == \
                        "unknown_default_transient":
                    name = reason if isinstance(reason, str) \
                        and reason else "<missing_reason>"
                    unknown_reasons[name] = \
                        unknown_reasons.get(name, 0) + 1
        else:
            outcome = "not_attempted_carry"
        outcomes.append({
            "record_id": record_id,
            "outcome": outcome,
            "classification": classification,
            "scrape_status": status,
            "scrape_reason": reason,
            "slot_consumed": True,
            "prior_transport_failure": record_id in prior,
        })
    counts = {}
    for outcome in outcomes:
        counts[outcome["outcome"]] = \
            counts.get(outcome["outcome"], 0) + 1
    return {
        "rule_version": EDGAR_RULE_VERSION,
        "status": "final",
        "selected": len(plan["selected_ids"]),
        "slots_consumed": len(outcomes),
        "counts_by_outcome": counts,
        "carry_ids": [o["record_id"] for o in outcomes
                      if o["outcome"].endswith("_carry")],
        "failure_decided_ids": [
            o["record_id"] for o in outcomes
            if o["outcome"].endswith("_decided")],
        "prior_transport_failure_ids": sorted(prior),
        "unknown_failure_reasons": unknown_reasons,
        "outcomes": outcomes,
    }
