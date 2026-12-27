"""Cadence enforcement: poll_interval_minutes, attempts-counting.

Primary's ruling on PR #292 (Data nits 1-3): cadence keys off the
last *attempt*, not the last success — a failing entry (a 401
free-plan-ineligible symbol, a 429) must not retry on every
15-minute tick and burn a source's quota (one FMP symbol at q15 is
96 of 250 free calls/day). Failure backoff distinguishes why it
failed:

- success (200/304): next eligible one interval after the attempt;
- HTTP 401/403 (bad key / symbol not covered by the plan): a week.
  Retrying tomorrow cannot fix either; an operator who fixes the
  key or roster resets the state entry explicitly;
- HTTP 429 (quota exhausted): a full day, quota resets daily;
- anything else (other 4xx, 5xx, transport, parse): one interval,
  doubling per consecutive failure, capped at a week. Slow sources
  also get a single transport attempt per poll (see run.py), since
  each in-run retry would count against the source quota too —
  cadence itself is the retry mechanism.

A dry-run/shadow attempt counts exactly like a write-mode attempt:
it counts against the source's quota either way, so it counts
against cadence.

Where state persists while R2 writes stay dormant/Ben-gated: it
does not, durably — no cross-run store is wired into the workflow.
So enforcement is fail-closed by construction: a source slower
than the 15-minute tick is skipped (recorded in the source report,
never silent) unless the caller supplies cadence state explicitly
(the CLI --cadence-state file for manual runs, tests, replay).
Missing state is never read as "never attempted": a missing file
or a missing entry for an enabled slow source fails closed, and
legitimate first seeding is an explicit operator action
(--seed-cadence-state) recorded as an operator-seeded entry, so a
lost state file cannot silently re-seed and poll. Every run
report and manifest carries the updated state labelled
non-authoritative-across-runs, so a shadow/manual report is never
proof cadence held across runs; once Ben enables writes a later
PR can reconstruct it from the latest manifest (one Class B read)
instead of inventing a second store. Until that wiring exists
and is ruled on, a slow source cannot poll in the scheduled
workflow at all — which is the safe side. One ruled exception
(Dec 26, 2026, CNBC/Benzinga q30): outlet RSS sources may
declare cadence_mode=tick-phase and poll deterministically in
the first tick window of each interval (tick_phase_due), at
most once per interval with no state to lose; quota/auth
sources (FMP, Alpaca) keep the fail-closed state rule. An unexpected exception
after a fetch starts records an outcome_unknown attempt (run.py),
so a crash loop cannot reset eligibility either.
"""
from datetime import datetime, timedelta, timezone

# The ingest tick cadence (Cloudflare trigger, q15). A source whose
# interval is at or under this fetches every tick as before; slower
# sources need explicit cadence state, above.
TICK_INTERVAL_MINUTES = 15
AUTH_BACKOFF = timedelta(days=7)
QUOTA_BACKOFF = timedelta(days=1)
MAX_BACKOFF = timedelta(days=7)
# Report/manifest label: caller-held state is evidence of what this
# run enforced, not proof cadence held across runs (no durable
# cross-run store is wired while R2 writes stay dormant).
CADENCE_STATE_AUTHORITY = "non-authoritative-across-runs"


class CadenceStateError(Exception):
    """Supplied cadence state is malformed; fail closed."""


def _parse_iso_z(value, label):
    if not isinstance(value, str):
        raise CadenceStateError("%s must be an ISO timestamp string, "
                                "got %r" % (label, value))
    try:
        parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        raise CadenceStateError("%s is not a YYYY-MM-DDTHH:MM:SSZ "
                                "timestamp: %r" % (label, value))
    return parsed.replace(tzinfo=timezone.utc)


def _iso_z(moment):
    return moment.astimezone(timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def is_slow(entry):
    """Slower than the tick: needs explicit cadence state to poll."""
    return entry["poll_interval_minutes"] > TICK_INTERVAL_MINUTES


def tick_phase_due(entry, now):
    """Deterministic phase gate for tick-phase sources (outlets).

    A tick-phase source polls only in the first tick window of
    each interval (q30: the :00 and :30 ticks; q60: :00), so it
    polls at most once per interval on scheduled ticks with
    no cross-run state to lose (the phase window is 15 minutes
    wide, so a manual dispatch plus the scheduled tick inside
    one window can poll twice in an interval, and a :14 poll
    followed by :30 is 16 minutes apart -- bucket semantics,
    named here so "at most once" reads as scheduled-tick-only) -- the property the fail-closed state rule protects,
    obtained from the clock instead of a store. It is only for
    sources with no quota/auth backoff to protect (outlet RSS,
    registry-validated): a failure retries next interval, never
    sooner, and 429/503 still count as throttled_skip. A tick
    that starts late, past its window, skips counted
    (not_due_tick_phase) rather than polling off-phase; a manual
    dispatch outside the window likewise skips, so shadow
    dispatches must land in-window. Caller-supplied cadence
    state, when present, still governs (skip_reason below).
    """
    interval = entry["poll_interval_minutes"]
    # Phase offset (cadence-comparison wiring, dormant): the
    # offset-q30 variant polls the :15/:45 windows instead of
    # :00/:30. Registry validation pins the offset to a multiple
    # of the tick inside the interval; control stays offset 0.
    offset = entry.get("phase_offset_minutes", 0)
    epoch_minutes = int(now.timestamp() // 60)
    return (epoch_minutes - offset) % int(interval) \
        < TICK_INTERVAL_MINUTES


def validate_cadence_state(state, source_ids):
    """Raise CadenceStateError unless state is well formed.

    Only entries for enabled sources are inspected; stale entries
    for removed sources are carried untouched. A malformed entry
    fails the run closed before any fetch — guessing at cadence
    state is how quotas get burned.
    """
    if not isinstance(state, dict):
        raise CadenceStateError(
            "cadence state must be an object keyed by source id, "
            "got %r" % (state,))
    for source_id in source_ids:
        entry = state.get(source_id)
        if entry is None:
            continue
        if not isinstance(entry, dict):
            raise CadenceStateError(
                "cadence state for %r must be an object, got %r"
                % (source_id, entry))
        seeded = entry.get("operator_seeded", False)
        if not isinstance(seeded, bool):
            raise CadenceStateError(
                "cadence state for %r has invalid operator_seeded "
                "%r" % (source_id, seeded))
        if seeded:
            _parse_iso_z(entry.get("seeded_at"),
                         "%s.seeded_at" % source_id)
        if entry.get("last_attempt_at") is None:
            # A seed-only entry (explicit operator seeding, no
            # attempt yet) is the one legitimate no-attempt record.
            # Anything else without a last attempt is malformed,
            # never "never attempted, poll now".
            if not seeded:
                raise CadenceStateError(
                    "cadence state for %r has no last_attempt_at "
                    "and is not an operator-seeded entry"
                    % source_id)
            _parse_iso_z(entry.get("next_eligible_at"),
                         "%s.next_eligible_at" % source_id)
        else:
            last = _parse_iso_z(entry.get("last_attempt_at"),
                                "%s.last_attempt_at" % source_id)
            nxt = _parse_iso_z(entry.get("next_eligible_at"),
                               "%s.next_eligible_at" % source_id)
            if nxt < last:
                raise CadenceStateError(
                    "cadence state for %r has next_eligible_at "
                    "before last_attempt_at" % source_id)
        failures = entry.get("consecutive_failures", 0)
        if not isinstance(failures, int) \
                or isinstance(failures, bool) or failures < 0:
            raise CadenceStateError(
                "cadence state for %r has invalid "
                "consecutive_failures %r" % (source_id, failures))


def seed_entry(now):
    """An explicit operator seed: first poll due, distinguishable
    in the record from an attempt and from a lost state file."""
    return {
        "operator_seeded": True,
        "seeded_at": _iso_z(now),
        "last_attempt_at": None,
        "last_outcome": "operator_seed",
        "next_eligible_at": _iso_z(now),
        "consecutive_failures": 0,
    }


def skip_reason(entry, state, now):
    """None if the source may poll now, else the skip reason.

    `state` is None when the caller supplied no cadence state at
    all (the scheduled workflow today): fast sources poll as
    before, slow sources fail closed. A supplied state with no
    entry for an enabled slow source also fails closed — missing
    state is never "never attempted, first poll due", or a lost
    state file would silently re-seed and poll. The legitimate
    first poll needs an explicit operator-seeded entry
    (seed_entry), which is due at its next_eligible_at.
    """
    if state is None or state.get(entry["id"]) is None:
        if not is_slow(entry):
            return None
        if entry.get("cadence_mode") == "tick-phase":
            return None if tick_phase_due(entry, now) \
                else "not_due_tick_phase"
        return "cadence_state_unavailable"
    recorded = state.get(entry["id"])
    next_eligible = _parse_iso_z(recorded["next_eligible_at"],
                                 "next_eligible_at")
    return "not_due" if now < next_eligible else None


def record_attempt(state, entry, now, outcome):
    """Record one attempt in state; return the updated entry.

    `outcome` is "success", "not_modified", or a failure reason such
    as "http_401" / "http_429" / "http_500" / "transport_error" /
    "feed_parse_error". The attempt timestamp is the poll time
    whatever the outcome — attempts-counting.
    """
    interval = timedelta(minutes=entry["poll_interval_minutes"])
    prior = state.get(entry["id"]) or {}
    if outcome in ("success", "not_modified"):
        failures = 0
        wait = interval
    elif outcome in ("http_401", "http_403"):
        failures = prior.get("consecutive_failures", 0) + 1
        wait = max(AUTH_BACKOFF, interval)
    elif outcome == "http_429":
        failures = prior.get("consecutive_failures", 0) + 1
        wait = max(QUOTA_BACKOFF, interval)
    else:
        failures = prior.get("consecutive_failures", 0) + 1
        wait = min(interval * (2 ** min(failures - 1, 10)),
                   MAX_BACKOFF)
        wait = max(wait, interval)
    recorded = {
        "last_attempt_at": _iso_z(now),
        "last_outcome": outcome,
        "next_eligible_at": _iso_z(now + wait),
        "consecutive_failures": failures,
    }
    # Keep the seeding provenance distinguishable after the first
    # attempt overwrites the seed-only entry.
    if prior.get("operator_seeded"):
        recorded["operator_seeded"] = True
        recorded["seeded_at"] = prior.get("seeded_at")
    state[entry["id"]] = recorded
    return recorded
