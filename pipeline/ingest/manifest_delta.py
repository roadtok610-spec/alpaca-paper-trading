"""Degraded-source record delta in the ingest manifest.

Data ruling Dec 31, 2026 (#pipeline ts 1798731952.306839),
Primary pin ts 1798733323.223529, QA edge ts 1798732636.459159:
a throttled/failed source in the manifest carries
``delta_vs_last_successful`` -- records contributed this tick
minus that source's records in the most recent prior tick where
it was not throttled/failed. It is an estimate of shortfall,
never ``records_lost``: natural tick-to-tick variation (EDGAR
bursts) means the delta does not prove records were lost.

Carry-forward is what makes one prior-manifest read enough:
every manifest stores ``source_records`` (per-source
records_contributed for ALL sources, clean ticks included, so
the first degraded tick after a clean run has a comparator)
and ``degraded_sources`` entries whose
last_successful_records / last_successful_run_id /
last_successful_tick carry forward unchanged through a
consecutive throttle run, so tick 2+ still compares against
the last clean tick with no multi-manifest walk. Each
``source_records`` entry also carries those last-successful
fields itself -- self when the source fetched ok this tick,
inherited from the prior manifest otherwise -- so the chain
carries *through* cadence-skip ticks too: a q30 source is
skipped on alternate q15 ticks, and without this its due-tick
throttle would always compare against a skip and land null
(Data BLOCK on PR #410, Dec 31, 2026).

Zero records (Jan 2, 2027; Finnhub silent zeros Jan 1 --
fetched ok, items_seen=0, records=0, neighbours at 100, no
degraded entry): a success entry that saw no items at all is
degraded with status ``zero_records`` and the same delta.
Surfacing only -- the tick outcome stays success. A zero
tick never becomes the last_successful comparator (it
inherits the prior one, like a throttle), so consecutive
zeros keep comparing against the last non-zero success
instead of poisoning the comparator to 0. Explained zeroes
are not flagged: not_modified (unchanged feed), items_seen
> 0 with every item dropped/deduped (the source entry's own
counters say why), cadence/storage skips (not a fetch).

Nulls are explicit, never 0: no prior success recorded, no
prior manifest, or a failed prior-manifest read all land as
null comparator fields with a named ``comparator_status``.
The prior read never fails the tick (Data ruling): any list /
get / parse failure degrades to named nulls. Location lists
``manifests/<YYYYMMDD>`` for today (then yesterday when today
has no earlier manifest -- the dedupe locator precedent),
one Class A attempt per page, plus one Class B get. In
production dry-run there are no R2 credentials, so the
comparator is null named
``prior_manifest_unavailable_dry_run_no_credentials``; write
mode reuses the duplicate-guard store.
"""
import json
import re
from datetime import timedelta

MANIFEST_KEY_RE = re.compile(
    r"^manifests/\d{8}T\d{6}Z-.+\.json$")
_MAX_LIST_PAGES = 10
_FETCHED_OK = ("success", "not_modified")


def is_zero_records(entry):
    """Fetched ok, saw no items, contributed no records.

    The run stamps ``zero_records`` on the source entry; the
    signature is re-derived here so a report rebuilt from
    source entries alone still surfaces it. items_seen must
    be an explicit 0 -- a missing counter is unknown, not a
    silent zero.
    """
    return entry.get("attempt_outcome") == "success" \
        and entry.get("records") == 0 \
        and entry.get("items_seen") == 0


def _is_count(value):
    return isinstance(value, int) and not isinstance(value, bool) \
        and value >= 0


def source_records(sources_report, prior_manifest=None, *,
                   run_id=None, tick=None):
    """Per-source records_contributed for every source entry.

    attempt_outcome rides along so a cadence/storage skip's 0
    can never be read back as a successful 0-record tick.
    last_successful_* rides along too: this tick's own result
    when the source fetched ok, else the comparator inherited
    from the prior manifest (explicit nulls when none is
    recorded). That is what carries the comparator through
    cadence-skip ticks -- a q30 source's skip tick still
    names its last clean due tick, so the next due tick's
    throttle compares against it instead of landing null.
    """
    records = []
    for entry in sources_report:
        contributed = entry.get("records", 0)
        if entry.get("attempt_outcome") in _FETCHED_OK \
                and _is_count(contributed) \
                and not is_zero_records(entry):
            last = (contributed, run_id, tick)
        else:
            inherited = _comparator(
                prior_manifest, entry.get("source"))
            last = inherited[:3] \
                if inherited[3] == "ok" else (None, None, None)
        records.append({
            "source": entry.get("source"),
            "records_contributed": contributed,
            "attempt_outcome": entry.get("attempt_outcome"),
            "last_successful_records": last[0],
            "last_successful_run_id": last[1],
            "last_successful_tick": last[2],
        })
    return records


def _degraded_status(entry):
    if entry.get("throttled_skip") is True:
        return "throttled", entry.get("throttle_reason")
    if entry.get("source_failed") is True:
        return "failed", entry.get("failure_reason")
    if entry.get("auth_failed") is True:
        return "auth_failed", entry.get("auth_reason")
    if is_zero_records(entry):
        return "zero_records", "zero_records"
    return None, None


def _comparator(prior_manifest, source):
    """(records, run_id, tick, status) last-successful for source.

    A prior degraded entry carries its comparator forward; a
    prior clean entry is itself the comparator. Legacy
    manifests (no source_records/degraded_sources) derive from
    their sources[] entries, so the first degraded tick after
    this slice lands still compares against the legacy prior
    tick. A prior skip/throttle/failure with no carried
    comparator is unknown, never 0.
    """
    if prior_manifest is None:
        return None, None, None, None  # status set by caller
    for entry in prior_manifest.get("degraded_sources") or []:
        if isinstance(entry, dict) \
                and entry.get("source") == source:
            records = entry.get("last_successful_records")
            if _is_count(records):
                return (records,
                        entry.get("last_successful_run_id"),
                        entry.get("last_successful_tick"),
                        "ok")
            return (None, None, None,
                    "unknown:no_prior_success_recorded")
    degraded_names = set()
    for field in ("throttled_sources", "failed_sources",
                  "auth_failed_sources"):
        degraded_names.update(
            prior_manifest.get(field) or [])
    if source in degraded_names:
        # Degraded in the prior tick with no carried
        # comparator (legacy manifest): unknown, never 0.
        return (None, None, None,
                "unknown:no_prior_success_recorded")
    for entry in prior_manifest.get("source_records") or []:
        if isinstance(entry, dict) \
                and entry.get("source") == source:
            carried = entry.get("last_successful_records")
            if _is_count(carried):
                # Carried through a cadence-skip (or degraded)
                # prior tick: the last clean due tick, named
                # on the entry itself.
                return (carried,
                        entry.get("last_successful_run_id"),
                        entry.get("last_successful_tick"),
                        "ok")
            if entry.get("attempt_outcome") in _FETCHED_OK \
                    and _is_count(
                        entry.get("records_contributed")):
                return (entry["records_contributed"],
                        prior_manifest.get("run_id"),
                        prior_manifest.get("started_at"),
                        "ok")
            return (None, None, None,
                    "unknown:no_prior_success_recorded")
    for entry in prior_manifest.get("sources") or []:
        if isinstance(entry, dict) \
                and entry.get("source") == source:
            if entry.get("attempt_outcome") in _FETCHED_OK \
                    and _is_count(entry.get("records")):
                return (entry["records"],
                        prior_manifest.get("run_id"),
                        prior_manifest.get("started_at"),
                        "ok")
            return (None, None, None,
                    "unknown:no_prior_success_recorded")
    return (None, None, None,
            "unknown:source_absent_in_prior_manifest")


def degraded_sources(sources_report, prior_manifest,
                     prior_status):
    """Manifest degraded entries with delta_vs_last_successful.

    ``prior_status`` names why there is no prior manifest
    (read failure / none found / dry-run no credentials);
    it becomes each entry's comparator_status when the
    comparator is null for that reason.
    """
    entries = []
    for entry in sources_report:
        status, reason = _degraded_status(entry)
        if status is None:
            continue
        contributed = entry.get("records", 0)
        records, run_id, tick, comp_status = _comparator(
            prior_manifest, entry.get("source"))
        if comp_status is None:
            comp_status = "unknown:%s" % prior_status
        entries.append({
            "source": entry.get("source"),
            "status": status,
            "reason": reason,
            "records_contributed": contributed,
            "items_seen": entry.get("items_seen"),
            "last_successful_records": records,
            "delta_vs_last_successful": (
                contributed - records
                if records is not None else None),
            "last_successful_run_id": run_id,
            "last_successful_tick": tick,
            "comparator_status": comp_status,
        })
    return entries


def _list_manifest_keys(store, caps, prefix):
    keys = []
    token = None
    for _page in range(_MAX_LIST_PAGES):
        caps.reserve(class_a=1)
        page = store.list_page(prefix, continuation_token=token)
        if not isinstance(page, dict) \
                or not isinstance(page.get("objects"), list):
            raise ValueError("manifest listing malformed")
        for obj in page["objects"]:
            if isinstance(obj, dict) \
                    and isinstance(obj.get("key"), str):
                keys.append(obj["key"])
        token = page.get("continuation_token")
        if not token:
            return keys
    raise ValueError("manifest listing truncated")


def fetch_prior_manifest(store, caps, *, now,
                         current_manifest_key):
    """(manifest_or_None, prior_block) for the latest prior tick.

    Never raises: every failure degrades to (None, named
    status). ``prior_block`` is what the manifest records
    about the read itself, so a null delta is auditable
    without trusting the report.
    """
    if store is None:
        return None, {
            "status": "unavailable_dry_run_no_credentials",
            "manifest_key": None, "run_id": None}
    try:
        candidates = []
        for day in (now, now - timedelta(days=1)):
            prefix = "manifests/%s" % day.strftime("%Y%m%d")
            keys = _list_manifest_keys(store, caps, prefix)
            candidates = [
                key for key in keys
                if MANIFEST_KEY_RE.match(key)
                and key < current_manifest_key]
            if candidates:
                break
        if not candidates:
            return None, {
                "status": "no_prior_manifest",
                "manifest_key": None, "run_id": None}
        key = max(candidates)
        caps.reserve(class_b=1)
        body = store.get_object(key)
        if isinstance(body, str):
            body = body.encode("utf-8")
        manifest = json.loads(body.decode("utf-8"))
        if not isinstance(manifest, dict) \
                or not isinstance(manifest.get("run_id"), str) \
                or not isinstance(manifest.get("sources"), list):
            return None, {
                "status": "prior_manifest_malformed",
                "manifest_key": key, "run_id": None}
        return manifest, {
            "status": "ok", "manifest_key": key,
            "run_id": manifest["run_id"]}
    except Exception as exc:
        # Name the failure class/reason only; transport text
        # could echo request material. The tick continues.
        reason = getattr(exc, "reason", None) \
            or type(exc).__name__
        return None, {
            "status": "prior_manifest_read_failed:%s" % reason,
            "manifest_key": None, "run_id": None}
