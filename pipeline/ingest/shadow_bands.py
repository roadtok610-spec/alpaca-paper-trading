"""Shadow assertion bands (E2E step 4, synthetic slice).

Data's E2E report (#ops ts 1798613232.484769) layer 2: live
shadow ticks already fetch and count; assertion bands turn a
tick report into named breaches (per-source fresh/records
within an expected band, failure-rate ceiling,
``writes_attempted=0`` every tick) so upstream drift alerts
instead of hiding in a report nobody diffs. Primary's queue
call (#pipeline ts 1798657701.729629) scopes this slice to
synthetic fixtures only, so this module is the pure evaluator
and nothing else: it is not wired into any workflow, schedule,
or alert path, it fetches nothing, and it carries no
production band values. Bands must be set from measured churn,
not guessed (Data, same report) -- the caller supplies every
number, a fetched source with no band is a breach rather than
a silent pass, and malformed bands fail loud. Wiring this to
live shadow ticks and #agent-status alerting, with measured
per-source bands, is a later reviewed change; storage
acceptance per source stays Ben-gated exactly as now.

Band shape (all numbers caller-supplied, none defaulted)::

    {
      "sources": {
        "<source-id>": {
          "records_min": int, "records_max": int,
          "failure_rate_max": float,   # optional, 0..1
          "first_seen_min": int,       # optional pair
          "first_seen_max": int,
        }, ...
      },
      "throttled_max": int,            # optional
      "first_seen_total_min": int,     # optional pair
      "first_seen_total_max": int,
    }

A cadence-skipped source is not band-checked for records (it
did not poll this phase), but its skip must carry the named
reason and its ``first_seen`` must be null with a reason --
a not-due source counted as 0 fresh is exactly the false-zero
the seen-set null rules exist to prevent. That null-with-reason
is enforced, not just documented (Data #391 nit): a skipped
source with no ``per_source`` entry, or a null without its
reason, breaches. A fetched source whose ``first_seen`` is
null (prior tick did not fetch it, prior missing) is likewise
not band-checked for first_seen, but the null must carry its
reason. Symmetrically, a banded source absent from the report
entirely breaches as ``banded_source_missing`` (Data #391
nit) -- a source that vanished from the tick must not pass by
not being iterated; a skipped-present source counts present.
"""

_SOURCE_BAND_FIELDS = frozenset({
    "records_min", "records_max", "failure_rate_max",
    "first_seen_min", "first_seen_max",
})
_TICK_BAND_FIELDS = frozenset({
    "sources", "throttled_max",
    "first_seen_total_min", "first_seen_total_max",
})


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _validate_range(band, low_key, high_key, label, required):
    low = band.get(low_key)
    high = band.get(high_key)
    if low is None and high is None:
        if required:
            raise ValueError(
                "%s band needs %s/%s" % (label, low_key, high_key))
        return None
    if not _is_int(low) or not _is_int(high) or low < 0 \
            or high < low:
        raise ValueError(
            "%s band %s/%s must be ints with 0 <= min <= max, "
            "got %r/%r" % (label, low_key, high_key, low, high))
    return low, high


def _validate_bands(bands):
    if not isinstance(bands, dict):
        raise ValueError("bands must be an object, got %r"
                         % (bands,))
    unknown = sorted(set(bands) - _TICK_BAND_FIELDS)
    if unknown:
        raise ValueError("unknown band fields %s" % (unknown,))
    sources = bands.get("sources")
    if not isinstance(sources, dict) or not sources:
        raise ValueError(
            "bands.sources must be a non-empty object keyed by "
            "source id; unbanded shadow ticks do not pass")
    for source_id, band in sources.items():
        if not isinstance(band, dict):
            raise ValueError("band for %r must be an object"
                             % (source_id,))
        unknown = sorted(set(band) - _SOURCE_BAND_FIELDS)
        if unknown:
            raise ValueError("band for %r has unknown fields %s"
                             % (source_id, unknown))
        _validate_range(band, "records_min", "records_max",
                        "source %r records" % (source_id,),
                        required=True)
        _validate_range(band, "first_seen_min", "first_seen_max",
                        "source %r first_seen" % (source_id,),
                        required=False)
        rate = band.get("failure_rate_max")
        if rate is not None and (
                isinstance(rate, bool)
                or not isinstance(rate, (int, float))
                or not 0 <= rate <= 1):
            raise ValueError(
                "band for %r failure_rate_max must be within "
                "0..1, got %r" % (source_id, rate))
    throttled_max = bands.get("throttled_max")
    if throttled_max is not None and (
            not _is_int(throttled_max) or throttled_max < 0):
        raise ValueError("throttled_max must be a non-negative "
                         "int, got %r" % (throttled_max,))
    _validate_range(bands, "first_seen_total_min",
                    "first_seen_total_max", "tick first_seen_total",
                    required=False)
    return bands


def evaluate_shadow_bands(report, bands):
    """Named breaches for one shadow tick report.

    Returns ``{"status": "ok"|"breach", "breaches": [...],
    "checked_sources": [...]}``. Every breach is a named
    reason with the observed value, never a bare count --
    counts AND reasons is what made canary reports
    diagnosable. Raises ValueError on malformed bands or a
    report missing the fields a shadow tick must carry;
    guessing at either is how drift passes silently.
    """
    _validate_bands(bands)
    if not isinstance(report, dict):
        raise ValueError("report must be an object, got %r"
                         % (report,))
    for field in ("mode", "writes_attempted", "sources",
                  "fresh_new", "throttled_sources",
                  "auth_failed_sources"):
        if field not in report:
            raise ValueError(
                "shadow report missing %r; not a tick report "
                "this evaluator can judge" % (field,))
    breaches = []
    if report["mode"] != "dry-run":
        breaches.append("shadow_mode_not_dry_run:%s"
                        % (report["mode"],))
    if report["writes_attempted"] != 0:
        breaches.append("shadow_writes_attempted:%r"
                        % (report["writes_attempted"],))
    if report["auth_failed_sources"]:
        breaches.append("shadow_auth_failed:%s"
                        % (",".join(sorted(
                            report["auth_failed_sources"])),))
    throttled_max = bands.get("throttled_max")
    if throttled_max is not None and \
            len(report["throttled_sources"]) > throttled_max:
        breaches.append(
            "throttled_above_band:%d>%d (%s)"
            % (len(report["throttled_sources"]), throttled_max,
               ",".join(sorted(report["throttled_sources"]))))
    fresh = report["fresh_new"]
    if not isinstance(fresh, dict) \
            or not isinstance(fresh.get("per_source"), dict):
        raise ValueError("report fresh_new.per_source missing; "
                         "first_seen nulls cannot be judged")
    total_range = _validate_range(
        bands, "first_seen_total_min", "first_seen_total_max",
        "tick first_seen_total", required=False)
    if total_range is not None:
        total = fresh.get("first_seen")
        if total is None:
            if fresh.get("prior_status") == "ok":
                breaches.append(
                    "first_seen_total_null:prior_ok")
        elif not total_range[0] <= total <= total_range[1]:
            breaches.append(
                "first_seen_total_outside_band:%d not in "
                "[%d,%d]" % (total, total_range[0],
                             total_range[1]))
    checked = []
    present = set()
    for entry in report["sources"]:
        source_id = entry.get("source")
        if not source_id:
            raise ValueError("source entry without id: %r"
                             % (entry,))
        present.add(source_id)
        per_source = fresh["per_source"].get(source_id)
        if entry.get("skipped_cadence"):
            if not entry.get("cadence_skip_reason"):
                breaches.append(
                    "cadence_skip_unnamed:%s" % (source_id,))
            if entry.get("records"):
                breaches.append(
                    "cadence_skip_with_records:%s=%r"
                    % (source_id, entry.get("records")))
            if per_source is None:
                breaches.append(
                    "skipped_source_first_seen_missing:%s"
                    % (source_id,))
            elif per_source.get("first_seen") is not None:
                breaches.append(
                    "skipped_source_first_seen_not_null:%s=%r"
                    % (source_id, per_source.get("first_seen")))
            elif not per_source.get("null_reason"):
                breaches.append(
                    "skipped_source_first_seen_null_without_"
                    "reason:%s" % (source_id,))
            continue
        band = bands["sources"].get(source_id)
        if band is None:
            breaches.append("unbanded_source:%s" % (source_id,))
            continue
        checked.append(source_id)
        records = entry.get("records")
        if not _is_int(records) or not (
                band["records_min"] <= records
                <= band["records_max"]):
            breaches.append(
                "records_outside_band:%s=%r not in [%d,%d]"
                % (source_id, records, band["records_min"],
                   band["records_max"]))
        rate_max = band.get("failure_rate_max")
        if rate_max is not None:
            items_seen = entry.get("items_seen")
            failures = entry.get("failures") or []
            if not _is_int(items_seen) or items_seen < 0:
                breaches.append(
                    "items_seen_unjudgeable:%s=%r"
                    % (source_id, items_seen))
            elif items_seen == 0 and failures:
                breaches.append(
                    "failures_without_items_seen:%s=%d"
                    % (source_id, len(failures)))
            elif items_seen and \
                    len(failures) / items_seen > rate_max:
                breaches.append(
                    "failure_rate_above_band:%s=%d/%d>%.3g"
                    % (source_id, len(failures), items_seen,
                       rate_max))
        first_seen_range = _validate_range(
            band, "first_seen_min", "first_seen_max",
            "source %r first_seen" % (source_id,),
            required=False)
        if per_source is None:
            breaches.append(
                "first_seen_entry_missing:%s" % (source_id,))
        elif per_source.get("first_seen") is None:
            if not per_source.get("null_reason"):
                breaches.append(
                    "first_seen_null_without_reason:%s"
                    % (source_id,))
        elif first_seen_range is not None and not (
                first_seen_range[0]
                <= per_source["first_seen"]
                <= first_seen_range[1]):
            breaches.append(
                "first_seen_outside_band:%s=%d not in [%d,%d]"
                % (source_id, per_source["first_seen"],
                   first_seen_range[0], first_seen_range[1]))
    for source_id in sorted(set(bands["sources"]) - present):
        breaches.append(
            "banded_source_missing:%s" % (source_id,))
    return {
        "status": "breach" if breaches else "ok",
        "breaches": breaches,
        "checked_sources": sorted(checked),
    }
