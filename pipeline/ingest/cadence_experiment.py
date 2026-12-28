"""Dormant cadence-comparison wiring (preregistration §10 step 2).

Implements the code side of
``pipeline/docs/cadence-comparison-preregistration.md`` without
running anything: the block-schedule config defaults to no
experiment, and the accounting below is a pure function over
block records the dormant runner (cadence_runner.py, corrected
plan Primary #pipeline ts 1798394896.202829) assembles from
tick reports. The run loop reads a runner config only when one
is supplied; DEFAULT_CONFIG stays None and the workflow
supplies none, so no block runs on merge. Merging this enables no variant,
changes no registry cadence (control phase offset stays 0), and
dispatches no block; running blocks still needs a Primary go per
comparison, q15 additionally needs the §3 per-feed sub-30 terms
record, and Phase 4 / recurring writes stay Ben-gated.

Binding pin carried from the #324 review (Data/QA nit, Primary
#pipeline ts 1798351995.947679, Dec 27, 2026): the valid sibling
block of an invalid block -- the excluded pair -- is
reporting-only. Its dispatched attempts are tabled by arm/block/
reason but never enter the §7 rate numerator, rate denominator,
or 40-attempt floor denominator, exactly like invalid and
discarded-replacement attempts. ``summarize_blocks`` enforces
that in code so the wiring has no discretion; cluster (§7) and
safety-stop (§8) scope still cover every dispatched attempt.
"""
import statistics

FEEDS = ("cnbc-finance", "benzinga-top-stories")
# variant -> (mean-diff fraction of control mean, absolute
# first-seen per 15 min floor); §6 locked bars.
VARIANT_BARS = {
    "offset-q30": (0.10, 0.5),
    "q15": (0.20, 1.0),
}
PLANNED_VALID_PAIRS = 24
DENOMINATOR_FLOOR = 40
MAX_REPLACEMENT_QUADS = 2
THROTTLE_OUTCOMES = ("http_429", "http_503")
SUCCESS_OUTCOMES = ("success", "not_modified")

# Block-schedule config: no experiment until a Primary go per
# comparison replaces this in a reviewed change. Nothing in the
# run loop consults it; it exists so the default is explicit and
# test-pinned rather than implied by absence.
DEFAULT_CONFIG = None


class CadenceExperimentError(Exception):
    """Malformed experiment config or block record; fail closed."""


def validate_config(config):
    """Normalize an experiment config; None means no experiment.

    A non-None config must name one feed, one variant, and the
    Primary go authorizing that comparison; q15 additionally
    requires the §3 terms record (explicit sub-30 clearance with
    evidence) before any q15 block. Validating a config still
    dispatches nothing -- it is the gate a future block runner
    must pass, checked here so the terms/authority rules live in
    code, not only in the preregistration prose.
    """
    if config is None:
        return {"enabled": False}
    if not isinstance(config, dict):
        raise CadenceExperimentError(
            "cadence experiment config must be an object or None, "
            "got %r" % (config,))
    feed = config.get("feed")
    if feed not in FEEDS:
        raise CadenceExperimentError(
            "cadence experiment feed must be one of %r, got %r"
            % (FEEDS, feed))
    variant = config.get("variant")
    if variant not in VARIANT_BARS:
        raise CadenceExperimentError(
            "cadence experiment variant must be one of %r, got %r"
            % (tuple(VARIANT_BARS), variant))
    primary_go = config.get("primary_go")
    if not isinstance(primary_go, str) or not primary_go.strip():
        raise CadenceExperimentError(
            "cadence experiment needs a Primary go reference "
            "before any block runs")
    terms_record = config.get("terms_record")
    if variant == "q15" and (
            not isinstance(terms_record, str)
            or not terms_record.strip()):
        raise CadenceExperimentError(
            "q15 for %r needs the preregistration section 3 "
            "terms record clearing sub-30 polling first" % feed)
    return {
        "enabled": True,
        "feed": feed,
        "variant": variant,
        "primary_go": primary_go,
        "terms_record": terms_record,
    }


def phase_for_arm(variant, arm):
    """(poll_interval_minutes, phase_offset_minutes) per arm.

    Control is the merged q30 tick-phase (offset 0); offset-q30
    shifts the window +15 minutes at the same interval; q15 polls
    every tick. Registry validation keeps offsets inside the
    interval, so a settle PR only ever writes one of these pairs.
    """
    if variant not in VARIANT_BARS:
        raise CadenceExperimentError("unknown variant %r" % variant)
    if arm == "control":
        return (30, 0)
    if arm != "variant":
        raise CadenceExperimentError("unknown arm %r" % arm)
    return (30, 15) if variant == "offset-q30" else (15, 0)


def _check_block(block):
    for field in ("block_id", "pair_id", "arm", "stratum",
                  "scheduled_attempts", "attempt_outcomes",
                  "first_seen"):
        if field not in block:
            raise CadenceExperimentError(
                "block %r missing %s" % (block.get("block_id"), field))
    if block["arm"] not in ("control", "variant"):
        raise CadenceExperimentError(
            "block %r arm must be control/variant, got %r"
            % (block["block_id"], block["arm"]))
    outcomes = block["attempt_outcomes"]
    never = block.get("never_dispatched_reasons", [])
    if not isinstance(outcomes, list) or not isinstance(never, list):
        raise CadenceExperimentError(
            "block %r attempt_outcomes/never_dispatched_reasons "
            "must be lists" % block["block_id"])
    if block["scheduled_attempts"] != len(outcomes) + len(never):
        raise CadenceExperimentError(
            "block %r scheduled_attempts %r does not foot with "
            "dispatched %d + never-dispatched %d"
            % (block["block_id"], block["scheduled_attempts"],
               len(outcomes), len(never)))
    if not isinstance(block["first_seen"], int) \
            or isinstance(block["first_seen"], bool) \
            or block["first_seen"] < 0:
        raise CadenceExperimentError(
            "block %r first_seen must be a non-negative int"
            % block["block_id"])


def _invalid_reasons(block):
    reasons = []
    scheduled = block["scheduled_attempts"]
    dispatched = len(block["attempt_outcomes"])
    if scheduled == 0 or dispatched < 0.75 * scheduled:
        reasons.append("under_dispatched")
    if block.get("cap_truncated"):
        reasons.append("cap_truncated")
    if block.get("wrong_phase"):
        reasons.append("wrong_phase")
    return reasons


def _failures(outcomes):
    return [o for o in outcomes if o not in SUCCESS_OUTCOMES]


def summarize_blocks(blocks, variant):
    """§6/§7/§8 accounting over ordered block records, one feed.

    ``blocks`` is in dispatch order (cluster/safety streaks are
    feed-level and may span block/arm boundaries). A block record
    carries ``counted=False`` for a discarded replacement pair
    (§8) and ``replacement_quad_id`` when it belongs to a
    replacement quad. Returns the §9 report fields needed to
    recompute the decision from the report alone; the decision
    is inconclusive (keep q30 control) unless exactly 24 valid
    counted pairs, the denominator floor, and every §6 bar hold.
    """
    if variant not in VARIANT_BARS:
        raise CadenceExperimentError("unknown variant %r" % variant)
    for block in blocks:
        _check_block(block)
    seen_block_ids = set()
    for block in blocks:
        if block["block_id"] in seen_block_ids:
            raise CadenceExperimentError(
                "duplicate block_id %r" % block["block_id"])
        seen_block_ids.add(block["block_id"])

    invalid = {b["block_id"]: _invalid_reasons(b) for b in blocks}
    # Pair exclusion: a counted pair with any invalid block is
    # excluded whole. Its valid sibling is reporting-only (the
    # binding excluded-pair pin in the module docstring).
    pairs = {}
    for block in blocks:
        pairs.setdefault(block["pair_id"], []).append(block)
    for pair_id, members in pairs.items():
        strata = {m["stratum"] for m in members}
        if len(strata) > 1:
            raise CadenceExperimentError(
                "pair %r stratum mismatch %r" % (pair_id, strata))
    excluded_pairs = set()
    for pair_id, members in pairs.items():
        if any(m.get("counted", True) for m in members) and \
                any(invalid[m["block_id"]] for m in members):
            excluded_pairs.add(pair_id)

    def reporting_only(block):
        if not block.get("counted", True):
            return "discarded_replacement"
        if invalid[block["block_id"]]:
            return "invalid_block"
        if block["pair_id"] in excluded_pairs:
            return "excluded_pair_sibling"
        return None

    arms = {}
    for arm in ("control", "variant"):
        arms[arm] = {
            "scheduled_attempts": 0,
            "dispatched_attempts": 0,
            "never_dispatched_by_reason": {},
            "failures_by_reason": {},
            "throttle_responses": 0,
            # §7 rate/floor scope: dispatched attempts in valid
            # blocks of counted, non-excluded pairs only.
            "rate_denominator": 0,
            "rate_failures": 0,
            "reporting_only_dispatched": 0,
            "reporting_only_failures": 0,
            "first_seen_counted": 0,
            "first_seen_ages_seconds": [],
        }
    for block in blocks:
        bucket = arms[block["arm"]]
        outcomes = block["attempt_outcomes"]
        bucket["scheduled_attempts"] += block["scheduled_attempts"]
        bucket["dispatched_attempts"] += len(outcomes)
        for reason in block.get("never_dispatched_reasons", []):
            bucket["never_dispatched_by_reason"][reason] = \
                bucket["never_dispatched_by_reason"].get(reason, 0) + 1
        for reason in _failures(outcomes):
            bucket["failures_by_reason"][reason] = \
                bucket["failures_by_reason"].get(reason, 0) + 1
        bucket["throttle_responses"] += sum(
            1 for o in outcomes if o in THROTTLE_OUTCOMES)
        if reporting_only(block):
            bucket["reporting_only_dispatched"] += len(outcomes)
            bucket["reporting_only_failures"] += len(_failures(outcomes))
        else:
            bucket["rate_denominator"] += len(outcomes)
            bucket["rate_failures"] += len(_failures(outcomes))
            bucket["first_seen_counted"] += block["first_seen"]
            bucket["first_seen_ages_seconds"].extend(
                block.get("first_seen_ages_seconds", []))
    for bucket in arms.values():
        denom = bucket["rate_denominator"]
        bucket["failure_rate"] = (
            bucket["rate_failures"] / denom if denom else None)
        bucket["denominator_floor_met"] = denom >= DENOMINATOR_FLOOR
        ages = bucket.pop("first_seen_ages_seconds")
        bucket["median_first_seen_age_seconds"] = (
            statistics.median(ages) if ages else None)
        bucket["fresh_per_fetch"] = (
            bucket["first_seen_counted"] / denom if denom else None)

    # Clusters and safety streaks: every dispatched attempt, in
    # order, regardless of validity/discarded/arm (§7/§8).
    sequence = [(b, outcome) for b in blocks
                for outcome in b["attempt_outcomes"]]
    clusters = []
    for block in blocks:
        hits = sum(1 for o in block["attempt_outcomes"]
                   if o in THROTTLE_OUTCOMES)
        if hits >= 2:
            clusters.append({
                "kind": "within_block", "block_id": block["block_id"],
                "arm": block["arm"], "pair_id": block["pair_id"],
                "throttle_responses": hits})
    run = []
    for block, outcome in sequence + [(None, None)]:
        if outcome in THROTTLE_OUTCOMES:
            run.append((block, outcome))
            continue
        if len(run) >= 2:
            clusters.append({
                "kind": "consecutive",
                "block_ids": [b["block_id"] for b, _ in run],
                "arms": [b["arm"] for b, _ in run],
                "pair_ids": [b["pair_id"] for b, _ in run],
                "throttle_responses": len(run)})
        run = []
    control_cluster_pairs = set()
    for cluster in clusters:
        if cluster["kind"] == "within_block" \
                and cluster["arm"] == "control":
            control_cluster_pairs.add(cluster["pair_id"])
        elif cluster["kind"] == "consecutive":
            for arm, pair_id in zip(cluster["arms"],
                                    cluster["pair_ids"]):
                if arm == "control":
                    control_cluster_pairs.add(pair_id)
    variant_cluster_unpaired = False
    for cluster in clusters:
        if cluster["kind"] == "within_block":
            if cluster["arm"] == "variant" and \
                    cluster["pair_id"] not in control_cluster_pairs:
                variant_cluster_unpaired = True
        elif all(a == "variant" for a in cluster["arms"]) and \
                not any(p in control_cluster_pairs
                        for p in cluster["pair_ids"]):
            variant_cluster_unpaired = True

    safety_stops = []
    for outcomes_wanted, length in ((THROTTLE_OUTCOMES, 3),
                                     (("http_403",), 2)):
        streak = []
        for block, outcome in sequence:
            if outcome in outcomes_wanted:
                streak.append((block, outcome))
                if len(streak) == length:
                    variant_hits = sum(
                        1 for b, _ in streak if b["arm"] == "variant")
                    safety_stops.append({
                        "outcomes": [o for _, o in streak],
                        "block_ids": [b["block_id"] for b, _ in streak],
                        "arms": [b["arm"] for b, _ in streak],
                        "variant_failed": variant_hits >= length - 1
                        and variant_hits >= 2,
                    })
                    streak = []
            else:
                streak = []

    # Paired differences over counted, non-excluded pairs (§9).
    paired = []
    stratum_diffs = {}
    for pair_id, members in pairs.items():
        if pair_id in excluded_pairs or \
                not all(m.get("counted", True) for m in members):
            continue
        by_arm = {m["arm"]: m for m in members}
        if set(by_arm) != {"control", "variant"}:
            raise CadenceExperimentError(
                "counted pair %r must hold one control and one "
                "variant block" % pair_id)
        diff = (by_arm["variant"]["first_seen"]
                - by_arm["control"]["first_seen"]) / 4.0
        paired.append({
            "pair_id": pair_id,
            "stratum": by_arm["control"]["stratum"],
            "control_rate_per_15": by_arm["control"]["first_seen"] / 4.0,
            "variant_rate_per_15": by_arm["variant"]["first_seen"] / 4.0,
            "paired_difference": diff,
        })
        stratum_diffs.setdefault(
            by_arm["control"]["stratum"], []).append(diff)

    report = {
        "variant": variant,
        "arms": arms,
        "invalid_blocks": [
            {"block_id": b["block_id"], "arm": b["arm"],
             "pair_id": b["pair_id"],
             "reasons": invalid[b["block_id"]]}
            for b in blocks if invalid[b["block_id"]]],
        "excluded_pairs": sorted(excluded_pairs, key=str),
        "reporting_only_blocks": [
            {"block_id": b["block_id"], "arm": b["arm"],
             "pair_id": b["pair_id"], "reason": reporting_only(b),
             "dispatched_attempts": len(b["attempt_outcomes"]),
             "failures": len(_failures(b["attempt_outcomes"]))}
            for b in blocks if reporting_only(b)],
        "discarded_pairs": [
            {"pair_id": pair_id,
             "first_seen": sum(m["first_seen"] for m in members)}
            for pair_id, members in pairs.items()
            if not all(m.get("counted", True) for m in members)],
        "replacement_budget_charges": len({
            b["replacement_quad_id"] for b in blocks
            if b.get("replacement_quad_id")}),
        "replacement_budget_max": MAX_REPLACEMENT_QUADS,
        "clusters": clusters,
        "variant_cluster_unpaired": variant_cluster_unpaired,
        "safety_stops": safety_stops,
        "paired_differences": paired,
        "stratum_mean_paired_difference": {
            stratum: statistics.fmean(diffs)
            for stratum, diffs in stratum_diffs.items()},
        "valid_counted_pairs": len(paired),
    }

    fraction, absolute = VARIANT_BARS[variant]
    if report["replacement_budget_charges"] > MAX_REPLACEMENT_QUADS:
        # Section 8 hard cap: over-budget replacements can never
        # carry a variant win, however clean the counted pairs.
        report["decision"] = "inconclusive_keep_control"
        report["decision_reason"] = (
            "replacement budget exceeded: %d charges, max %d"
            % (report["replacement_budget_charges"],
               MAX_REPLACEMENT_QUADS))
        return report
    if len(paired) != PLANNED_VALID_PAIRS:
        report["decision"] = "inconclusive_keep_control"
        report["decision_reason"] = (
            "%d valid counted pairs, planned %d"
            % (len(paired), PLANNED_VALID_PAIRS))
        return report
    control_mean = statistics.fmean(
        p["control_rate_per_15"] for p in paired)
    mean_diff = statistics.fmean(
        p["paired_difference"] for p in paired)
    wins = sum(1 for p in paired if p["paired_difference"] > 0)
    report.update({
        "control_mean_rate_per_15": control_mean,
        "mean_paired_difference": mean_diff,
        "median_paired_difference": statistics.median(
            p["paired_difference"] for p in paired),
        "pair_wins": wins,
    })
    market = report["stratum_mean_paired_difference"].get("market")
    other = [d for s, diffs in stratum_diffs.items() if s != "market"
             for d in diffs]
    if market is not None and other:
        other_mean = statistics.fmean(other)
        if (market > 0) != (other_mean > 0) \
                and market != 0 and other_mean != 0:
            report["decision"] = "inconclusive_keep_control"
            report["decision_reason"] = "stratum sign disagreement"
            return report
    if not all(a["denominator_floor_met"] for a in arms.values()):
        report["decision"] = "inconclusive_keep_control"
        report["decision_reason"] = "denominator floor below %d" \
            % DENOMINATOR_FLOOR
        return report
    throttle_ok = (
        arms["variant"]["failure_rate"]
        <= arms["control"]["failure_rate"] + 0.02
        and not variant_cluster_unpaired
        and not any(s["variant_failed"] for s in safety_stops))
    bars_ok = (
        mean_diff >= fraction * control_mean
        and mean_diff >= absolute
        and wins >= PLANNED_VALID_PAIRS // 2 + 1)
    report["throttle_rule_passed"] = throttle_ok
    if bars_ok and throttle_ok:
        report["decision"] = "variant_replaces_control"
        report["decision_reason"] = "all section 6 bars met"
    else:
        report["decision"] = "keep_control"
        report["decision_reason"] = (
            "section 6 bar not met" if not bars_ok
            else "throttle rule failed")
    return report
