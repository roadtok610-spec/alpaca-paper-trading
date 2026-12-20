#!/usr/bin/env python3
"""Per-run news-ingest manifest + scheduled-event coverage check (#252).

Why: news recall misses were unauditable. Dec 15, 2026 the digest
caught 1 of 3 fresh analyst actions (Needham LSCC and Piper SMTC
recovered by agent web search); Dec 18 a CCL earnings beat was never
ingested and no per-run artifact was retained, so "no catalyst in
the store" could not be told apart from "nothing happened" or
"the analyst source was off". This module is the manifest/coverage
slice of the news overhaul — not the deferred news-lake build.

Manifest: one append-only JSONL record per build_manifest call the
ingest path makes (written for complete, partial, and failed runs;
corrections supersede, never overwrite). Attempt counts prior
retained records with the same run_id, so it moves only when a
record actually landed — a same-slot re-run after a failed manifest
write reuses the attempt number (#252 residual 7). Schema v1 fields:

- schema_version, run_id (slot + source set), attempt. The slot is
  the scheduled hourly slot (caller-supplied, else the window end
  floored to the hour); attempt counts prior manifest records with
  the same run_id, so a retry of the same slot keeps the run_id and
  increments attempt (#254 references run_id + attempt).
- slot_at / started_at / finished_at (UTC ISO), status
  complete|partial|failed, error (null unless failed/partial cause),
  code_sha (null = unknown unless the caller stamps it; the gated
  release SHA is not visible to the ingest process — deferred
  residual named in #252), code_hash (sha256 of the ingest/manifest
  source files), config_hash (sha256 of the recall-affecting run
  config).
- window {start, end} — exact query bounds.
- universe: [{symbol, reason}] reason in holding|candidate|watch|
  unspecified (callers that do not classify say so, never guess),
  plus universe_as_of.
- sources: one record per source on EVERY path (ok, off, failed,
  skipped, not-attempted-after-failure): [{source, symbols (the
  queried set), symbols_attempted, outcome ok|off|failed|skipped,
  endpoint, params, api_calls, pagination_complete, truncated,
  request_started_at, request_finished_at, returned_count,
  zero_return_symbols, error}]. returned_count is the fetcher's own
  count, not derived from the item list, so the counts invariant
  cross-checks. zero_return_symbols is explicit: a queried symbol
  the source returned nothing for is named, not left to inference.
- items: [{id, source, symbols, published_at, fetched_at,
  dedupe_key, content_hash, disposition
  stored|duplicate|filtered|error, filter_reason}]. filter_reason
  is null unless disposition is filtered/error; frozen values:
  not_persisted (error — fetched but the store save never happened,
  so the record must not claim stored), pruned_retention (filtered
  — published before the store retention cutoff).
- counts {returned, stored, duplicate, filtered, error} with the
  invariant returned = stored + duplicate + filtered + error.
- scheduled_events: null when no calendar was supplied (unchecked
  is not checked-and-none); otherwise [{event_id, type, symbol,
  scheduled_at, source, matched_item_ids, gap, gap_status
  final|provisional|null}] with match_window_hours,
  scheduled_events_checked_at, and
  scheduled_events_out_of_window (count omitted as not this run's
  responsibility) recorded alongside. A gap is provisional until
  scheduled_at + match window has elapsed.
- watermark: {before (null — ingest tracks no persistent watermark
  yet; deferred residual in #252), after, scope} — after/scope name
  the window end + symbols a complete or named-partial run may
  advance to; a failed run advances nothing (after null, scope []).
- null means unknown, never zero / not-applicable.
- Retention: append-only with no rotation bound yet — a bound must
  be named before this runs hourly on the live host for months
  (deferred residual in #252, not silently unbounded forever).

Coverage check: a scheduled event (earnings/macro) for a queried
symbol whose scheduled_at falls in the ingest window (plus a match
window after it, default 48h, since earnings items publish at/after
the event) with no store item for that symbol published in
[scheduled_at, scheduled_at + match_window] is a recall gap.
Matching is by symbol + time only (match_rule_version 1) — it flags
absence, it does not prove the matched item is about the event.

Honesty bound: the manifest makes a miss classifiable; it does not
create recall. The Dec 15 missed analyst actions were not scheduled
events, so the coverage check would not have flagged them — the
manifest would have shown the analyst source off (FMP no-key) and
LSCC/SMTC as zero-return for that source. See
news-recall-issue252.md.
"""
import datetime
import hashlib
import json
import os

SCHEMA_VERSION = 1
MATCH_RULE_VERSION = 1
DEFAULT_MATCH_WINDOW_HOURS = 48
DISPOSITIONS = ('stored', 'duplicate', 'filtered', 'error')
STATUSES = ('complete', 'partial', 'failed')


def _fmt(dt):
    return dt.astimezone(datetime.timezone.utc).strftime(
        '%Y-%m-%dT%H:%M:%SZ')


def _parse(value):
    dt = datetime.datetime.fromisoformat(
        str(value).replace('Z', '+00:00'))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt


def make_run_id(slot_at, sources):
    """Deterministic id from the scheduled slot + source set, so a
    retry of the same slot is recognisably the same run (attempt
    distinguishes the tries)."""
    key = '%s|%s' % (_fmt(slot_at), ','.join(sorted(sources)))
    return hashlib.sha256(key.encode()).hexdigest()[:16]


def coverage_check_full(scheduled_events, store_items, window_start,
                        window_end,
                        match_window_hours=DEFAULT_MATCH_WINDOW_HOURS,
                        checked_at=None):
    """Scheduled events in [window_start, window_end] vs store items.

    Returns (records, out_of_window_count): one record per in-window
    event with matched_item_ids (store items for the symbol
    published in [scheduled_at, scheduled_at + match window]) and
    gap=True when there are none. gap_status is 'provisional' until
    checked_at reaches scheduled_at + match window (the item may
    simply not be published yet) and 'final' after; matched events
    carry gap_status null. Events outside the window are not this
    run's responsibility — omitted from records but counted, never
    silently dropped.
    """
    checked_at = checked_at or window_end
    records = []
    out_of_window = 0
    for ev in scheduled_events or []:
        try:
            when = _parse(ev['scheduled_at'])
        except (KeyError, TypeError, ValueError):
            records.append({
                'event_id': ev.get('event_id'), 'type': ev.get('type'),
                'symbol': ev.get('symbol'),
                'scheduled_at': ev.get('scheduled_at'),
                'source': ev.get('source'),
                'matched_item_ids': [], 'gap': True,
                'gap_status': 'provisional',
                'error': 'unparseable scheduled_at'})
            continue
        if not (window_start <= when <= window_end):
            out_of_window += 1
            continue
        horizon = when + datetime.timedelta(
            hours=match_window_hours)
        matched = []
        for item in store_items:
            if ev.get('symbol') not in (item.get('symbols') or []):
                continue
            try:
                pub = _parse(item['published_at'])
            except (KeyError, TypeError, ValueError):
                continue
            if when <= pub <= horizon:
                matched.append(item.get('id'))
        gap = not matched
        records.append({
            'event_id': ev.get('event_id'), 'type': ev.get('type'),
            'symbol': ev.get('symbol'),
            'scheduled_at': _fmt(when), 'source': ev.get('source'),
            'matched_item_ids': sorted(m for m in matched if m),
            'gap': gap,
            'gap_status': (None if not gap else
                           'final' if checked_at >= horizon
                           else 'provisional'),
            'error': None})
    return records, out_of_window


def coverage_check(scheduled_events, store_items, window_start,
                   window_end,
                   match_window_hours=DEFAULT_MATCH_WINDOW_HOURS,
                   checked_at=None):
    """coverage_check_full records only (compat wrapper)."""
    records, _ = coverage_check_full(
        scheduled_events, store_items, window_start, window_end,
        match_window_hours, checked_at)
    return records


def build_manifest(*, slot_at, started_at, finished_at, status,
                   window_start, window_end, universe, sources,
                   items, scheduled_event_records, attempt=1,
                   error=None, code_sha=None, config_hash=None,
                   code_hash=None, universe_as_of=None,
                   match_window_hours=None,
                   scheduled_events_checked_at=None,
                   scheduled_events_out_of_window=None,
                   watermark=None):
    """Assemble + validate one manifest record (schema v1 above).

    Validation (#252 residual 6 — previously construction-only):
    source names are present and unique, every item names a listed
    source, and the fetcher-counted per-source returned_count
    cross-checks the item list instead of counts.returned merely
    restating len(items). An 'ok' source itemised everything it
    returned, so its counts must match exactly; a failed/off/
    skipped source may have returned more than it itemised (a
    normalize error mid-loop), never less. returned_count null =
    unknown and is not cross-checked. A raise here surfaces on the
    ingest path as manifest write_failed (log-and-continue), never
    as a failed ingest.
    """
    if status not in STATUSES:
        raise ValueError('unknown manifest status %r' % (status,))
    counts = {d: 0 for d in DISPOSITIONS}
    for it in items:
        if it.get('disposition') not in DISPOSITIONS:
            raise ValueError('item %r has unknown disposition %r'
                             % (it.get('id'), it.get('disposition')))
        counts[it['disposition']] += 1
    counts['returned'] = len(items)
    if counts['returned'] != sum(counts[d] for d in DISPOSITIONS):
        raise ValueError('manifest counts invariant broken: %r'
                         % (counts,))
    names = [s.get('source') for s in sources]
    if any(not n for n in names):
        raise ValueError('manifest source record without a source '
                         'name: %r' % (names,))
    if len(set(names)) != len(names):
        raise ValueError('manifest has duplicate source records: %r'
                         % (names,))
    per_source = {n: 0 for n in names}
    for it in items:
        if it.get('source') not in per_source:
            raise ValueError('item %r names unlisted source %r'
                             % (it.get('id'), it.get('source')))
        per_source[it['source']] += 1
    for s in sources:
        returned = s.get('returned_count')
        if returned is None:
            continue
        if (isinstance(returned, bool)
                or not isinstance(returned, int) or returned < 0):
            raise ValueError('source %r returned_count %r is not a '
                             'non-negative int'
                             % (s['source'], returned))
        itemised = per_source[s['source']]
        if s.get('outcome') == 'ok' and returned != itemised:
            raise ValueError(
                'source %r outcome ok but returned_count %d != %d '
                'itemised items' % (s['source'], returned, itemised))
        if returned < itemised:
            raise ValueError(
                'source %r returned_count %d < %d itemised items'
                % (s['source'], returned, itemised))
    return {
        'schema_version': SCHEMA_VERSION,
        'run_id': make_run_id(slot_at,
                              [s['source'] for s in sources]),
        'attempt': attempt,
        'slot_at': _fmt(slot_at),
        'started_at': _fmt(started_at),
        'finished_at': _fmt(finished_at),
        'status': status,
        'error': error,
        'code_sha': code_sha,
        'code_hash': code_hash,
        'config_hash': config_hash,
        'window': {'start': _fmt(window_start),
                   'end': _fmt(window_end)},
        'universe': universe,
        'universe_as_of': (_fmt(universe_as_of)
                           if universe_as_of else None),
        'sources': sources,
        'items': items,
        'counts': counts,
        # None = no calendar supplied (unchecked); [] = checked,
        # nothing in window. The two must never read the same.
        'scheduled_events': scheduled_event_records,
        'match_window_hours': match_window_hours,
        'scheduled_events_checked_at': (
            _fmt(scheduled_events_checked_at)
            if scheduled_events_checked_at else None),
        'scheduled_events_out_of_window':
            scheduled_events_out_of_window,
        'match_rule_version': MATCH_RULE_VERSION,
        'watermark': watermark,
    }


def content_hash(item):
    """Stable hash of an item's content fields (not fetch metadata),
    so a later reader can tell a re-fetch of the same item from a
    changed one under the same id."""
    payload = {k: item.get(k) for k in
               ('id', 'kind', 'headline', 'summary', 'url', 'source',
                'published_at', 'symbols')}
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True).encode()).hexdigest()


def hash_payload(payload):
    """sha256 of a JSON-serialisable config/code payload."""
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True,
                   default=str).encode()).hexdigest()


def count_prior_attempts(path, run_id):
    """Prior manifest records with this run_id (0 when the file is
    missing/unreadable). Attempt = this count + 1, so retries of the
    same slot are distinguishable in the retained record itself."""
    count = 0
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if rec.get('run_id') == run_id:
                    count += 1
    except OSError:
        return 0
    return count


def append_manifest(path, manifest):
    """Append one JSONL record. Append-only: never rewrites prior
    runs, so a later correction is a new record, not an edit."""
    with open(path, 'a') as f:
        f.write(json.dumps(manifest, sort_keys=True) + '\n')
    return path


def default_manifest_path(store_path):
    """Manifest lives next to the store it describes."""
    return os.path.join(os.path.dirname(os.path.abspath(store_path)),
                        'news_manifests.jsonl')


def gap_lines(records):
    """Digest lines for explicit recall gaps (empty when none)."""
    lines = []
    for r in records or []:
        if r.get('gap'):
            lines.append(
                '- Recall gap: scheduled %s for %s at %s has no '
                'matching store item — "no catalyst" here means '
                'missed or unpublished, not checked-and-empty.'
                % (r.get('type') or 'event', r.get('symbol'),
                   r.get('scheduled_at')))
    return lines
