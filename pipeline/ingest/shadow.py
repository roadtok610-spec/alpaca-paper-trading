"""Phase 2 shadow-day guard (PR S).

Ben's go-ahead (Dec 21, 23:30 MST, via Primary): scheduled dry
runs / shadow mode for a single market day, null writer only, no
R2 writes, EDGAR and Alpaca News stay disabled. This module is the
self-disable half of that gate: a scheduled tick may fetch only
inside the pinned UTC window (shadow_date, at/after not_before
UTC). Every other scheduled tick exits before any fetch and leaves
an explicit outside_shadow_date evidence record, so a guard exit
is never indistinguishable from a dead schedule (Data QC pin,
#pipeline Dec 22). Manual workflow_dispatch runs do not consult
this guard.

The shadow day ran Dec 22, 2026 (14:15-23:45 UTC pin, 39 intended
quarters; partial-day readout: 8 fetched, 31 missed -- the GitHub
schedule trigger fired once, late). The schedule trigger was then
removed from the workflow (dispatch-only again); this guard stays
as defence in depth: if a schedule trigger is ever re-added under
a new Ben go-ahead, a scheduled tick still fetches only inside an
explicitly pinned window passed on the command line, and fails
closed without one.
"""
import re
from datetime import datetime, time, timezone

_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_TIME_RE = re.compile(r"([01]\d|2[0-3]):[0-5]\d")

# Market-regime buckets for the Phase 2 readout (Data QC pin):
# per-tick normalization alone mixes regimes, so every scheduled
# run stamps its bucket and the readout aggregates within buckets
# before any daily extrapolation. Boundaries are UTC tick times:
# regular session 14:30-21:00 inclusive (09:30-16:00 ET).
_REGIME_BOUNDS = (
    (time(12, 0), "overnight"),
    (time(14, 30), "pre_open"),
    (time(21, 0), "session"),
)


def _require_aware(moment):
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError(
            "shadow guard moment must be timezone-aware, got naive "
            "%r" % (moment,))
    return moment.astimezone(timezone.utc)


def _parse_shadow_date(shadow_date):
    if not _DATE_RE.fullmatch(shadow_date or ""):
        raise ValueError(
            "shadow_date must be YYYY-MM-DD, got %r" % (shadow_date,))
    return datetime.strptime(shadow_date, "%Y-%m-%d").date()


def _parse_not_before(not_before):
    if not _TIME_RE.fullmatch(not_before or ""):
        raise ValueError(
            "not_before must be HH:MM (UTC), got %r" % (not_before,))
    hour, minute = not_before.split(":")
    return time(int(hour), int(minute))


def scheduled_tick_floor(moment):
    """The quarter-hour tick a scheduled run belongs to.

    GitHub's schedule event does not carry the nominal tick time,
    so it is derived by flooring the actual start to the previous
    quarter hour and labelled derived in the evidence; the lag
    between tick and actual start is cadence evidence, not noise
    to hide. A run delayed past the next tick floors to that
    later tick -- visible as a missing tick in the readout.
    """
    moment = _require_aware(moment)
    return moment.replace(
        minute=moment.minute - moment.minute % 15,
        second=0, microsecond=0)


def regime_for(moment):
    moment = _require_aware(moment)
    tick_time = scheduled_tick_floor(moment).time()
    for bound, label in _REGIME_BOUNDS:
        if tick_time < bound or (label == "session"
                                 and tick_time == bound):
            return label
    return "post_close"


def _iso_z(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def evaluate_shadow_guard(moment, *, shadow_date, not_before):
    """Decide whether a scheduled tick may fetch.

    Returns the evidence dict stamped into the run report either
    way. Malformed window config raises ValueError: a guard that
    cannot parse its own window must fail loudly, never fetch.
    """
    moment = _require_aware(moment)
    window_date = _parse_shadow_date(shadow_date)
    window_start = _parse_not_before(not_before)
    tick = scheduled_tick_floor(moment)
    fetch_allowed = (
        moment.date() == window_date and moment.time() >= window_start)
    return {
        "fetch_allowed": fetch_allowed,
        "reason": None if fetch_allowed else "outside_shadow_date",
        "shadow_date": shadow_date,
        "not_before_utc": not_before,
        "scheduled_tick_utc": _iso_z(tick),
        "scheduled_tick_derived": True,
        "actual_start_utc": _iso_z(moment),
        "schedule_lag_seconds": int((moment - tick).total_seconds()),
        "regime": regime_for(moment),
    }
