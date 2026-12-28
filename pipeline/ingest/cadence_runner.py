"""Dormant cadence-comparison runner (preregistration + corrected plan).

Primary ruling #pipeline ts 1798394896.202829 (Dec 27, 2026),
accepting Data's check (ts 1798393598.283889) and QA's adds
(ts 1798394391.300589) in full. The corrected plan, not the
draft, is what this module implements:

1. Concurrent both-feed offset-q30 (CNBC + Benzinga on the same
   pinned schedule, different hosts), per-feed accounting, no
   pooling, and a correlated-invalidity table per feed/block so
   a shared cap truncation or tick failure invalidating both
   feeds in the same window is visible, never pooled away.
2. Gap handling is control polling between quads with audited
   seeding -- NOT suppression. Suppression would dump the feed
   backlog into the always-control first block of each quad and
   would need a preregistration section 9 amendment, which
   Primary ruled out. Gap attempts are tabled, never enter the
   section 7 rate/floor denominators, and stay in cluster /
   safety-stop scope; records first seen on gap polls seed the
   cross-block seen set as an audited quantity.
3. Blind per-quad artifact harvest: a named harvest owner
   records a hash manifest of the tick reports after each quad
   (7-day artifact retention makes end-of-comparison harvest
   impossible; the comparison spans more than 7 days). The
   harvest manifest carries hashes and ids only -- no fresh
   totals -- so the harvester is bound by section 4 no interim
   peeking in code, not just in prose.
4. Schedule: one market quad per weekday (4-hour quads cannot
   overlap same-feed), 6 market quads = 6 weekdays, exact
   pinned dates pairwise overlap-checked including replacement
   quads, fail-closed in ``validate_runner_config``.
5. In-loop safety-stop state machine (section 8), config
   expiry after the last pinned quad (fail closed, no silent
   continuation), and a named clean-fetch source during a
   stop: the feed returns to merged q30 control polling
   (gap/stopped control polls), whose dispatched clean
   fetches are the resume evidence. A config-in-PR merge is
   never the stop mechanism; the stop fires in the run loop
   on the attempt that completes the streak.

Dormancy: ``cadence_experiment.DEFAULT_CONFIG`` stays None and
nothing in the workflow supplies a config, so merging this
enables no variant, dispatches no block, and changes no
registry cadence. A comparison still needs a Primary go on the
pinned schedule in a reviewed config change; q15 additionally
refuses without the per-feed section 3 terms record. Safety
state is caller-held (like cadence_state): the run report
carries it back labelled non-authoritative, and naming a
durable state home for a live comparison is a dispatch
precondition for Primary, not something this slice invents --
a write surface would be a Ben gate.
"""
import hashlib
import json
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

from .cadence_experiment import (
    FEEDS, MAX_REPLACEMENT_QUADS, VARIANT_BARS, CadenceExperimentError,
    phase_for_arm)

ET = ZoneInfo("America/New_York")
QUAD_HOURS = 4
BLOCK_HOURS = 1
# Section 5 allocation of the 12 planned quads per comparison.
PLANNED_ALLOCATION = {"market": 6, "weekday_off_hours": 4,
                      "weekend": 2}
ARMS_ABBA = ("control", "variant", "variant", "control")
CLEAN_OUTCOMES = ("success", "not_modified")
THROTTLE_OUTCOMES = ("http_429", "http_503")
RESUME_CLEAN_FETCHES = 4
# Per-item terminal failures on an otherwise parseable fetch.
# These are counted in the source entry's failures list but are
# NOT the attempt outcome: section 7 failure is HTTP/transport/
# parse failure and section 8 clean is a dispatched 2xx
# parseable fetch, so one bad item neither fails the attempt
# nor breaks the clean streak (Data BLOCK ts 1798422636.787629).
ITEM_LEVEL_FAILURES = ("missing_required_field", "malformed_link")
# Warm-up seed window bound: preregistration section 4 is one
# seed fetch before quad 1, so the window opens at most this
# long before the first quad (and at least 30 minutes before).
MAX_WARMUP_SEED_LEAD = timedelta(hours=2)


def _parse_iso_z(value, label):
    if not isinstance(value, str):
        raise CadenceExperimentError(
            "%s must be an ISO timestamp string, got %r"
            % (label, value))
    try:
        parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        raise CadenceExperimentError(
            "%s is not a YYYY-MM-DDTHH:MM:SSZ timestamp: %r"
            % (label, value))
    return parsed.replace(tzinfo=timezone.utc)


def _iso_z(moment):
    return moment.astimezone(timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def _require_text(config, field):
    value = config.get(field)
    if not isinstance(value, str) or not value.strip():
        raise CadenceExperimentError(
            "cadence runner config needs %s before any block "
            "runs" % field)
    return value


def _check_quad_stratum(quad_id, stratum, start):
    """Section 5 strata, America/New_York clock, fail closed."""
    start_et = start.astimezone(ET)
    end_et = (start + timedelta(hours=QUAD_HOURS)).astimezone(ET)
    if start_et.minute not in (0, 30) or start_et.second:
        raise CadenceExperimentError(
            "quad %r must start on a :00/:30 ET boundary, got %s"
            % (quad_id, start_et.isoformat()))
    if end_et.date() != start_et.date():
        raise CadenceExperimentError(
            "quad %r crosses an ET date boundary; pin it inside "
            "one stratum day" % quad_id)
    weekday = start_et.weekday() < 5
    market_open = start_et.replace(hour=9, minute=30)
    market_close = start_et.replace(hour=16, minute=0)
    if stratum == "market":
        if not weekday:
            raise CadenceExperimentError(
                "market quad %r starts on a weekend ET" % quad_id)
        if (start_et.hour, start_et.minute) not in ((9, 30),
                                                    (12, 0)):
            raise CadenceExperimentError(
                "market quad %r must start 09:30 or 12:00 ET so "
                "the 4h quad fits the session" % quad_id)
        if start_et < market_open or end_et > market_close:
            raise CadenceExperimentError(
                "market quad %r does not fit 09:30-16:00 ET"
                % quad_id)
    elif stratum == "weekday_off_hours":
        if not weekday:
            raise CadenceExperimentError(
                "weekday off-hours quad %r starts on a weekend ET"
                % quad_id)
        if start_et < market_close and end_et > market_open:
            raise CadenceExperimentError(
                "weekday off-hours quad %r overlaps market hours "
                "ET" % quad_id)
    elif stratum == "weekend":
        if weekday:
            raise CadenceExperimentError(
                "weekend quad %r starts on a weekday ET" % quad_id)
    else:
        raise CadenceExperimentError(
            "quad %r stratum must be one of %r, got %r"
            % (quad_id, tuple(PLANNED_ALLOCATION), stratum))
    return start_et


def validate_runner_config(config):
    """Normalize a pinned runner config; None means no experiment.

    Fail-closed on every corrected-plan binding: Primary go,
    named blind-harvest owner, per-feed q15 terms records,
    6/4/2 planned allocation, one market quad per weekday,
    pairwise overlap including replacements, replacement
    budget, warm-up seed before the first quad, and config
    expiry derived from the last pinned quad. Validating still
    dispatches nothing.
    """
    if config is None:
        return {"enabled": False}
    if not isinstance(config, dict):
        raise CadenceExperimentError(
            "cadence runner config must be an object or None, "
            "got %r" % (config,))
    feeds = config.get("feeds")
    if feeds is None and config.get("feed") is not None:
        feeds = [config["feed"]]
    # Concurrent both-feed is the corrected binding: a
    # single-feed config is not a reviewed exception, it
    # refuses (Data nit, BLOCK ts 1798422636.787629).
    if (not isinstance(feeds, list)
            or sorted(feeds) != sorted(FEEDS)):
        raise CadenceExperimentError(
            "cadence runner feeds must be both feeds %r "
            "(concurrent both-feed binding), got %r"
            % (FEEDS, feeds))
    variant = config.get("variant")
    if variant not in VARIANT_BARS:
        raise CadenceExperimentError(
            "cadence runner variant must be one of %r, got %r"
            % (tuple(VARIANT_BARS), variant))
    primary_go = _require_text(config, "primary_go")
    harvest_owner = _require_text(config, "harvest_owner")
    terms_records = config.get("terms_records") or {}
    if variant == "q15":
        for feed in feeds:
            record = terms_records.get(feed)
            if not isinstance(record, str) or not record.strip():
                raise CadenceExperimentError(
                    "q15 for %r needs the preregistration "
                    "section 3 terms record clearing sub-30 "
                    "polling first" % feed)
    warmup_seed_at = _parse_iso_z(config.get("warmup_seed_at"),
                                   "warmup_seed_at")
    raw_quads = config.get("quads")
    if not isinstance(raw_quads, list) or not raw_quads:
        raise CadenceExperimentError(
            "cadence runner config needs pinned quads")
    quads = []
    seen_ids = set()
    for raw in raw_quads:
        if not isinstance(raw, dict):
            raise CadenceExperimentError(
                "quad must be an object, got %r" % (raw,))
        quad_id = raw.get("quad_id")
        if not isinstance(quad_id, str) or not quad_id.strip() \
                or quad_id in seen_ids:
            raise CadenceExperimentError(
                "quad_id must be a unique non-empty string, "
                "got %r" % (quad_id,))
        seen_ids.add(quad_id)
        start = _parse_iso_z(raw.get("start_at"),
                             "quad %s start_at" % quad_id)
        stratum = raw.get("stratum")
        start_et = _check_quad_stratum(quad_id, stratum, start)
        replacement = raw.get("replacement", False)
        if not isinstance(replacement, bool):
            raise CadenceExperimentError(
                "quad %r replacement must be a bool" % quad_id)
        positions = raw.get("counted_pair_positions", [1, 2])
        if (not isinstance(positions, list) or not positions
                or len(set(positions)) != len(positions)
                or any(p not in (1, 2) for p in positions)):
            raise CadenceExperimentError(
                "quad %r counted_pair_positions must be a "
                "non-empty subset of [1, 2], got %r"
                % (quad_id, positions))
        if not replacement and sorted(positions) != [1, 2]:
            raise CadenceExperimentError(
                "planned quad %r counts both pairs; only a "
                "replacement quad discards a pair" % quad_id)
        quads.append({
            "quad_id": quad_id,
            "stratum": stratum,
            "start_at": _iso_z(start),
            "end_at": _iso_z(start + timedelta(hours=QUAD_HOURS)),
            "start_et_date": start_et.date().isoformat(),
            "replacement": replacement,
            "counted_pair_positions": sorted(positions),
            "_start": start,
            "_end": start + timedelta(hours=QUAD_HOURS),
        })
    planned = [q for q in quads if not q["replacement"]]
    replacements = [q for q in quads if q["replacement"]]
    allocation = {}
    for quad in planned:
        allocation[quad["stratum"]] = \
            allocation.get(quad["stratum"], 0) + 1
    if allocation != PLANNED_ALLOCATION:
        raise CadenceExperimentError(
            "planned quad allocation must be %r (section 5), "
            "got %r" % (PLANNED_ALLOCATION, allocation))
    if len(replacements) > MAX_REPLACEMENT_QUADS:
        raise CadenceExperimentError(
            "at most %d replacement quads per comparison "
            "(section 8 hard cap), got %d"
            % (MAX_REPLACEMENT_QUADS, len(replacements)))
    # One market quad per weekday, replacements included: two
    # 4h market quads on one weekday overlap same-feed by
    # construction (the draft plan's 09:30+12:00 error).
    market_dates = [q["start_et_date"] for q in quads
                    if q["stratum"] == "market"]
    if len(set(market_dates)) != len(market_dates):
        raise CadenceExperimentError(
            "one market quad per weekday; duplicate market ET "
            "dates %r" % (sorted(market_dates),))
    ordered = sorted(quads, key=lambda q: q["_start"])
    for earlier, later in zip(ordered, ordered[1:]):
        if later["_start"] < earlier["_end"]:
            raise CadenceExperimentError(
                "quads %r and %r overlap same-feed; pairwise "
                "overlap check includes replacements"
                % (earlier["quad_id"], later["quad_id"]))
    if warmup_seed_at > ordered[0]["_start"] - timedelta(
            minutes=30):
        raise CadenceExperimentError(
            "warmup_seed_at must leave a control-phase seed "
            "window at least 30 minutes before the first quad")
    if warmup_seed_at < ordered[0]["_start"] \
            - MAX_WARMUP_SEED_LEAD:
        raise CadenceExperimentError(
            "warmup_seed_at must be at most %s before the "
            "first quad; the seed window is bounded "
            "(preregistration section 4, one seed fetch), "
            "not days of pre-experiment polling"
            % MAX_WARMUP_SEED_LEAD)
    expires_at = ordered[-1]["_end"]
    if config.get("expires_at") is not None and _parse_iso_z(
            config["expires_at"], "expires_at") != expires_at:
        raise CadenceExperimentError(
            "expires_at is derived from the last pinned quad "
            "(%s); a mismatched expiry fails closed"
            % _iso_z(expires_at))
    for quad in quads:
        quad.pop("_start")
        quad.pop("_end")
    return {
        "enabled": True,
        "feeds": list(feeds),
        "variant": variant,
        "primary_go": primary_go,
        "harvest_owner": harvest_owner,
        "terms_records": dict(terms_records),
        "warmup_seed_at": _iso_z(warmup_seed_at),
        "quads": sorted(quads, key=lambda q: q["start_at"]),
        "expires_at": _iso_z(expires_at),
        # Named clean-fetch source during a safety stop: merged
        # q30 control polling (gap/stopped polls), never the
        # variant phase and never a suppressed feed.
        "clean_fetch_source": "gap_control_polling",
    }


def _block_windows(quad):
    start = _parse_iso_z(quad["start_at"], "quad start_at")
    blocks = []
    for index, arm in enumerate(ARMS_ABBA):
        block_start = start + timedelta(hours=index)
        pair_position = index // 2 + 1
        blocks.append({
            "quad_id": quad["quad_id"],
            "block_id": "%s-b%d" % (quad["quad_id"], index + 1),
            "pair_id": "%s-p%d" % (quad["quad_id"], pair_position),
            "pair_position": pair_position,
            "arm": arm,
            "stratum": quad["stratum"],
            "block_start_at": _iso_z(block_start),
            "block_end_at": _iso_z(
                block_start + timedelta(hours=BLOCK_HOURS)),
            "counted": pair_position
            in quad["counted_pair_positions"],
            "replacement_quad_id": quad["quad_id"]
            if quad["replacement"] else None,
            "_start": block_start,
            "_end": block_start + timedelta(hours=BLOCK_HOURS),
        })
    return blocks


def scheduled_attempts(variant, block):
    """Pinned attempt windows for one block (section 4/7)."""
    interval, offset = phase_for_arm(variant, block["arm"])
    attempts = []
    moment = block["_start"]
    while moment < block["_end"]:
        epoch_minutes = int(moment.timestamp() // 60)
        if (epoch_minutes - offset) % interval == 0:
            attempts.append(_iso_z(moment))
        moment += timedelta(minutes=15)
    return attempts


def plan_tick(config, feed, now, safety_state=None):
    """What one q15 tick should do for one experiment feed.

    ``config`` is a validated runner config (or None). Returns
    the annotation the tick report carries: kind (warmup_seed /
    block / gap_control / safety_stopped_control / expired),
    block/arm/phase and the scheduled-attempt timestamp, plus
    the interval/offset the run loop must apply. Gap and
    stopped ticks poll the merged q30 control phase -- the feed
    is never suppressed and never polls the variant phase
    outside a counted/discarded block attempt.
    """
    if not config or not config.get("enabled"):
        return None
    if feed not in config["feeds"]:
        return None
    if now.tzinfo is None:
        raise CadenceExperimentError("plan_tick now must be aware")
    now = now.astimezone(timezone.utc)
    variant = config["variant"]
    stopped = bool(safety_state and safety_state.get("stopped"))
    base = {
        "feed": feed,
        "variant": variant,
        "primary_go": config["primary_go"],
        "warmup_seed_at": config["warmup_seed_at"],
        "config_expires_at": config["expires_at"],
        "safety_stopped": stopped,
        "clean_fetch_source": config["clean_fetch_source"],
    }
    if now >= _parse_iso_z(config["expires_at"], "expires_at"):
        interval, offset = phase_for_arm(variant, "control")
        return dict(base, kind="expired", arm="control",
                    poll_interval_minutes=interval,
                    phase_offset_minutes=offset,
                    scheduled_attempt_at=_attempt_stamp(
                        now, interval, offset),
                    poll_due=_due(now, interval, offset))
    for quad in config["quads"]:
        for block in _block_windows(quad):
            if block["_start"] <= now < block["_end"]:
                if stopped:
                    interval, offset = phase_for_arm(
                        variant, "control")
                    return dict(
                        base, kind="safety_stopped_control",
                        arm="control",
                        stopped_block_id=block["block_id"],
                        stopped_arm=block["arm"],
                        quad_id=block["quad_id"],
                        stratum=block["stratum"],
                        poll_interval_minutes=interval,
                        phase_offset_minutes=offset,
                        scheduled_attempt_at=_attempt_stamp(
                            now, interval, offset),
                        poll_due=_due(now, interval, offset))
                interval, offset = phase_for_arm(
                    variant, block["arm"])
                return dict(
                    base, kind="block",
                    quad_id=block["quad_id"],
                    block_id=block["block_id"],
                    pair_id=block["pair_id"],
                    pair_position=block["pair_position"],
                    arm=block["arm"],
                    stratum=block["stratum"],
                    block_start_at=block["block_start_at"],
                    block_end_at=block["block_end_at"],
                    counted=block["counted"],
                    replacement_quad_id=block[
                        "replacement_quad_id"],
                    poll_interval_minutes=interval,
                    phase_offset_minutes=offset,
                    scheduled_attempt_at=_attempt_stamp(
                        now, interval, offset),
                    poll_due=_due(now, interval, offset))
    warmup = _parse_iso_z(config["warmup_seed_at"],
                           "warmup_seed_at")
    first_quad = _parse_iso_z(config["quads"][0]["start_at"],
                               "first quad start_at")
    if now < warmup:
        # Pre-warm-up: no annotation at all. Labelling these
        # gap_control would seed the seen set as gap attempts
        # and bypass the pre-experiment eligibility exclusion
        # for as long as a config sits merged before warm-up
        # (Data nit, BLOCK ts 1798422636.787629). The tick
        # polls on the ordinary registry cadence, unannotated.
        return None
    interval, offset = phase_for_arm(variant, "control")
    kind = "warmup_seed" if now < first_quad else "gap_control"
    return dict(base, kind=kind, arm="control",
                poll_interval_minutes=interval,
                phase_offset_minutes=offset,
                scheduled_attempt_at=_attempt_stamp(
                    now, interval, offset),
                poll_due=_due(now, interval, offset))


def _due(now, interval, offset):
    epoch_minutes = int(now.timestamp() // 60)
    return (epoch_minutes - offset) % interval < 15


def _window_start(now, interval, offset):
    epoch_minutes = int(now.timestamp() // 60)
    phase = (epoch_minutes - offset) % interval
    start = now.replace(second=0, microsecond=0) - timedelta(
        minutes=phase)
    return _iso_z(start)


def _attempt_stamp(now, interval, offset):
    """Scheduled-attempt timestamp, or None off-phase.

    Ticks run q15 and both offset-q30 arms poll q30, so half
    the ticks in any block are off-phase. An off-phase tick is
    not a scheduled attempt: stamping it with the floored
    phase window duplicates the real attempt's timestamp and
    poisons assembly (Data BLOCK ts 1798422303.581059).
    """
    if not _due(now, interval, offset):
        return None
    return _window_start(now, interval, offset)


def new_safety_state():
    return {
        "stopped": False,
        "variant_failed": False,
        "throttle_streak": [],
        "denied_streak": [],
        "clean_streak": 0,
        "stop_reason": None,
        "stopped_at": None,
        "resume_authorization": None,
        "resumed_at": None,
        "stops": [],
    }


def apply_safety_attempt(state, *, outcome, arm, at,
                         dispatched=True, control_phase=False):
    """Section 8 safety-stop state machine, one attempt.

    Every dispatched attempt counts toward a streak whatever
    its block validity, discarded/gap status, or arm; streaks
    may span arm/block boundaries. The stop fires here, in the
    loop, on the completing attempt. Attribution: variant
    failed only if >=2 of a 3-throttle streak (or both of a
    403-repeat) are variant-arm. Resume needs a Primary
    authorization recorded in state plus >=4 consecutive clean
    dispatched control-phase fetches (the named clean-fetch
    source); a never-dispatched fetch neither counts toward
    nor breaks the clean streak, any dispatched non-clean
    fetch breaks it. A variant-failed stop never resumes.
    """
    if not dispatched:
        return state
    entry = {"outcome": outcome, "arm": arm, "at": at}
    if outcome in THROTTLE_OUTCOMES:
        state["throttle_streak"] = (
            state["throttle_streak"] + [entry])[-3:]
    else:
        state["throttle_streak"] = []
    if outcome == "http_403":
        state["denied_streak"] = (
            state["denied_streak"] + [entry])[-2:]
    else:
        state["denied_streak"] = []
    if control_phase and outcome in CLEAN_OUTCOMES:
        state["clean_streak"] += 1
    elif outcome not in CLEAN_OUTCOMES:
        state["clean_streak"] = 0
    stop = None
    if len(state["throttle_streak"]) == 3:
        stop = ("throttle_streak", state["throttle_streak"])
    elif len(state["denied_streak"]) == 2:
        stop = ("host_denial_repeat", state["denied_streak"])
    if stop and not state["stopped"]:
        reason, streak = stop
        variant_hits = sum(1 for item in streak
                           if item["arm"] == "variant")
        variant_failed = variant_hits >= 2
        state["stopped"] = True
        state["variant_failed"] = variant_failed
        state["stop_reason"] = reason
        state["stopped_at"] = at
        state["clean_streak"] = 0
        state["stops"].append({
            "reason": reason,
            "streak": list(streak),
            "variant_failed": variant_failed,
            "stopped_at": at,
        })
    elif (state["stopped"] and not state["variant_failed"]
            and state.get("resume_authorization")
            and state["clean_streak"] >= RESUME_CLEAN_FETCHES):
        state["stopped"] = False
        state["resumed_at"] = at
        state["stop_reason"] = None
        state["throttle_streak"] = []
        state["denied_streak"] = []
    return state


def harvest_manifest(config, quad_id, reports, harvested_at):
    """Blind per-quad harvest record: hashes and ids only.

    Deliberately carries no record/fresh counts, so harvesting
    cannot become interim peeking (section 4). The named owner
    in the config is the only harvester this accepts.
    """
    if not config or not config.get("enabled"):
        raise CadenceExperimentError(
            "harvest needs an enabled runner config")
    quad_ids = {q["quad_id"] for q in config["quads"]}
    if quad_id not in quad_ids:
        raise CadenceExperimentError(
            "harvest quad %r is not pinned in the config"
            % quad_id)
    entries = []
    for report in reports:
        canonical = json.dumps(report, sort_keys=True).encode(
            "utf-8")
        entries.append({
            "run_id": report.get("run_id"),
            "started_at": report.get("started_at"),
            "sha256": hashlib.sha256(canonical).hexdigest(),
            "bytes": len(canonical),
        })
    return {
        "quad_id": quad_id,
        "harvest_owner": config["harvest_owner"],
        "harvested_at": harvested_at,
        "blind": True,
        "reports": sorted(entries,
                           key=lambda e: (e["started_at"] or "",
                                          e["run_id"] or "")),
    }


def _parse_published(raw):
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    try:
        parsed = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        parsed = None
    if parsed is None:
        try:
            parsed = datetime.fromisoformat(
                text.replace("Z", "+00:00"))
        except ValueError:
            return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def attempt_outcome(source):
    """(dispatched, outcome-or-never-reason) from a tick source.

    The explicit ``attempt_outcome`` stamped at the fetch site
    (run.py) is authoritative. Harvested reports from before
    the stamp carry no such field: fall back to the entry
    shape, filtering item-level failures
    (missing_required_field / malformed_link) out of the
    outcome so a 2xx parseable fetch with bad items still
    reads success/clean, while a genuine HTTP/transport/parse
    failure entry still reads as that failure.
    """
    if source.get("skipped_cadence"):
        return False, source.get("cadence_skip_reason") \
            or "skipped_cadence"
    stamped = source.get("attempt_outcome")
    if isinstance(stamped, str) and stamped:
        return True, stamped
    if source.get("throttled_skip"):
        return True, source.get("throttle_reason") or "http_503"
    if source.get("not_modified"):
        return True, "not_modified"
    for failure in source.get("failures") or []:
        reason = failure.get("reason")
        if reason not in ITEM_LEVEL_FAILURES:
            return True, reason or "fetch_failed"
    return True, "success"


_attempt_outcome = attempt_outcome


def assemble_feed_blocks(config, feed, reports):
    """Block records for summarize_blocks, from tick reports.

    Ordered harvest in, section 9 accounting out: warm-up and
    gap records seed the seen set (audited, tabled, never in
    section 7 denominators); discarded replacement pairs seed
    too and report their first-seen count; eligibility
    excludes pre-warm-up and unparseable published times from
    the fresh numerator, counted separately. A scheduled
    attempt with no tick report is never-dispatched
    (missing_tick_report), never a silent zero.
    """
    if feed not in config["feeds"]:
        raise CadenceExperimentError(
            "feed %r is not in the runner config" % feed)
    variant = config["variant"]
    warmup = _parse_iso_z(config["warmup_seed_at"],
                           "warmup_seed_at")
    attempts = []  # (scheduled_at, annotation, source, report)
    for report in reports:
        for source in report.get("sources", []):
            if source.get("source") != feed:
                continue
            annotation = source.get("cadence_experiment")
            if not annotation:
                continue
            if annotation.get("poll_due") is False:
                # Off-phase tick: not a scheduled attempt,
                # whatever timestamp a pre-fix report floored
                # onto it. Excluded from assembly and from
                # safety_sequence alike. (Annotations without
                # poll_due are older/synthetic due attempts.)
                continue
            attempts.append((annotation.get(
                "scheduled_attempt_at") or report.get(
                    "started_at"), annotation, source, report))
    attempts.sort(key=lambda item: item[0] or "")

    blocks = {}
    for quad in config["quads"]:
        for block in _block_windows(quad):
            record = {key: value for key, value in block.items()
                      if not key.startswith("_")}
            record.update({
                "scheduled_attempts": len(scheduled_attempts(
                    variant, block)),
                "attempt_outcomes": [],
                "never_dispatched_reasons": [],
                "first_seen": 0,
                "first_seen_ages_seconds": [],
                "excluded_pre_experiment": 0,
                "excluded_unparseable_date": 0,
                "already_seen": 0,
                "items_seen": 0,
                "cap_truncated": False,
                "wrong_phase": False,
                "scheduled_attempt_timestamps":
                    scheduled_attempts(variant, block),
                "_seen_attempts": set(),
                "_cap_missing": set(),
            })
            blocks[block["block_id"]] = record

    # Cap truncation before this feed's source entry exists
    # (cap hit earlier in the tick): no annotated entry to
    # carry cap_truncated, so surface it from the report
    # itself when the tick was a due scheduled attempt of a
    # pinned block. The never-dispatched reason for that
    # stamp becomes cap_exceeded, not missing_tick_report,
    # so correlated_invalidity sees the cap reason.
    for report in reports:
        if report.get("reason") != "cap_exceeded":
            continue
        annotated = any(
            source.get("source") == feed
            and (source.get("cadence_experiment") or {}).get(
                "poll_due") is not False
            and source.get("cadence_experiment")
            for source in report.get("sources", []))
        if annotated:
            continue
        for block in blocks.values():
            if report.get("started_at") in block[
                    "scheduled_attempt_timestamps"]:
                block["cap_truncated"] = True
                block["_cap_missing"].add(
                    report["started_at"])
    seen = set()
    seen_non_block = set()
    gap_attempts = []
    warmup_attempts = []
    safety_sequence = []
    for scheduled_at, annotation, source, report in attempts:
        dispatched, outcome = _attempt_outcome(source)
        kind = annotation.get("kind")
        if kind != "block":
            # Duplicate gap/warm-up annotation for one
            # scheduled attempt (e.g. a re-harvested tick):
            # count it once, never double-seed or double-enter
            # safety scope. Block duplicates still raise below.
            key = (kind, scheduled_at)
            if key in seen_non_block:
                continue
            seen_non_block.add(key)
        safety_sequence.append({
            "scheduled_attempt_at": scheduled_at,
            "kind": kind,
            "arm": annotation.get("arm"),
            "dispatched": dispatched,
            "outcome": outcome,
        })
        record_ids = source.get("record_ids") or []
        hashes = source.get("content_hashes") or []
        published = source.get("published_at_raw") or []
        if not (len(record_ids) == len(hashes) == len(published)):
            raise CadenceExperimentError(
                "tick report %r source %r record_ids/"
                "content_hashes/published_at_raw do not foot"
                % (report.get("run_id"), feed))
        fresh = 0
        if kind == "block":
            block = blocks.get(annotation.get("block_id"))
            if block is None:
                raise CadenceExperimentError(
                    "tick report %r names unpinned block %r"
                    % (report.get("run_id"),
                       annotation.get("block_id")))
            if scheduled_at in block["_seen_attempts"]:
                raise CadenceExperimentError(
                    "duplicate scheduled attempt %s for block %r"
                    % (scheduled_at, block["block_id"]))
            block["_seen_attempts"].add(scheduled_at)
            if scheduled_at not in block[
                    "scheduled_attempt_timestamps"]:
                block["wrong_phase"] = True
            interval, offset = phase_for_arm(variant,
                                             block["arm"])
            if annotation.get("phase_offset_minutes") != offset \
                    or annotation.get(
                        "poll_interval_minutes") != interval:
                block["wrong_phase"] = True
            if report.get("reason") == "cap_exceeded" or \
                    outcome == "cap_exceeded":
                block["cap_truncated"] = True
            if dispatched:
                block["attempt_outcomes"].append(outcome)
            else:
                block["never_dispatched_reasons"].append(outcome)
                if outcome == "cap_exceeded":
                    block["cap_truncated"] = True
            block["items_seen"] += len(record_ids)
        attempt_at = _parse_iso_z(scheduled_at,
                                   "scheduled_attempt_at")
        for record_id, digest, raw_published in zip(
                record_ids, hashes, published):
            identity = (record_id, digest)
            if identity in seen:
                if kind == "block":
                    block["already_seen"] += 1
                continue
            seen.add(identity)
            if kind != "block":
                fresh += 1
                continue
            published_at = _parse_published(raw_published)
            if published_at is None:
                block["excluded_unparseable_date"] += 1
            elif published_at < warmup:
                block["excluded_pre_experiment"] += 1
            else:
                block["first_seen"] += 1
                block["first_seen_ages_seconds"].append(
                    (attempt_at - published_at).total_seconds())
        if kind in ("gap_control", "safety_stopped_control",
                    "expired"):
            gap_attempts.append({
                "scheduled_attempt_at": scheduled_at,
                "kind": kind,
                "dispatched": dispatched,
                "outcome": outcome,
                "seeded_first_seen": fresh,
            })
        elif kind == "warmup_seed":
            warmup_attempts.append({
                "scheduled_attempt_at": scheduled_at,
                "dispatched": dispatched,
                "outcome": outcome,
                "seeded_first_seen": fresh,
            })

    ordered_blocks = []
    for quad in config["quads"]:
        for block in _block_windows(quad):
            record = blocks[block["block_id"]]
            missing = [stamp for stamp in record[
                "scheduled_attempt_timestamps"]
                if stamp not in record["_seen_attempts"]]
            record["never_dispatched_reasons"].extend(
                "cap_exceeded" if stamp in record["_cap_missing"]
                else "missing_tick_report" for stamp in missing)
            record.pop("_seen_attempts")
            record.pop("_cap_missing")
            ordered_blocks.append(record)
    return {
        "feed": feed,
        "variant": variant,
        "blocks": ordered_blocks,
        "gap_attempts": gap_attempts,
        "warmup_attempts": warmup_attempts,
        # Gap/warm-up/stopped attempts stay in cluster/safety
        # scope (sections 7/8) even though they never enter
        # rate/floor denominators.
        "safety_sequence": safety_sequence,
        "seen_set_size": len(seen),
    }


def correlated_invalidity(blocks_by_feed):
    """Per-block invalidity table across concurrent feeds.

    A shared cap truncation or tick failure can invalidate the
    same block window on both feeds; table it per feed/block
    with reasons so correlated invalidity is visible and never
    pooled into either feed's decision.
    """
    from .cadence_experiment import _invalid_reasons
    table = {}
    for feed, blocks in blocks_by_feed.items():
        for block in blocks:
            reasons = _invalid_reasons(block)
            if reasons:
                table.setdefault(block["block_id"], {})[feed] = \
                    reasons
    return [
        {"block_id": block_id, "invalid_by_feed": by_feed,
         "correlated": len(by_feed) > 1}
        for block_id, by_feed in sorted(table.items())]
