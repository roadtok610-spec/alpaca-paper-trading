#!/usr/bin/env python3
"""Machine-readable decision/exit records (issue #254, first slice).

Why: the Dec 18, 2026 decision-record protocol (frozen pre-outcome
records; verdict bar n=300 realised exits, interim direction-only at
n=130) cannot be counted from journal prose. QwenWork Assignment 6
found TIME-10/21 exits unscorable from public records because
hold_days was never printed, and the LDOS $303.41 fill (1.1% over
the $300 cap) could not be separated from a compliant sizing
decision. This module is the record layer that protocol needs; it
changes no live rule.

Location: one append-only JSONL file beside state.json on the host
checkout (decision_records.jsonl; DECISION_RECORDS_PATH overrides).
The repo copy of journal/ stops at Dec 5, so records are a host
artifact like state.json, not a repo file. Corrections supersede by
appending a record with the same record_id and a later ts_utc only
for fields that were unknown at first write; append_record itself
is first-record-wins per record_id, so a re-run cannot rewrite a
frozen decision or double-count an exit. Readers that need the
superseding view must say so explicitly — summarize() counts the
first record per record_id, matching the run-idempotency rule in
the Dec 18 pinned spec.

Schema v1, one JSON object per line:

- schema_version (1), record_id (deterministic, see builders),
  record_type entry|exit, status: entry records are 'filled'
  (written at fill time, before the trade outcome is known); exit
  records are 'filled' only when the full decided quantity filled
  (a decided-but-unfilled exit is not a realised exit and is never
  emitted here — pending_exits in state.json carries that state).
- symbol, ts_utc (write time, ISO UTC), entry_date, qty.
- entry: score, catalyst {source, age_hours} (null = unknown,
  never guessed), sized_notional, cap, over_cap (filled notional
  strictly over cap — the LDOS case), stop, entry_px.
- exit: reason, deciding_date, hold_days (completed trading days
  after entry_date, null = unknown), booked_px (deciding close),
  fill_px (null = unknown), entry_px, score.
- rule_set: identity of the release/tree that authorised the
  decision, null = unknown (the gated SHA is not visible to the
  trading process; named residual, same as #252 code_sha).
- manifest_refs: list of {run_id, attempt} into the #252 ingest
  manifest — run_id alone is not a reference, attempt is required.
- backfilled (bool): rows reconstructed after the fact are marked
  and excluded from the realised-exit count; censored (bool):
  episode-censored rows per the Dec 18 spec, also excluded.
- null means unknown, never zero / not-applicable.

Counter: summarize() reads only the records file (no prose parsing)
and reports realised exits by reason plus progress toward the
n=130 interim and n=300 verdict bars. CLI:

    python3 decision_records.py count [path]
"""
import datetime
import json
import os
import sys

SCHEMA_VERSION = 1
INTERIM_BAR = 130
VERDICT_BAR = 300

_REQUIRED = ('schema_version', 'record_id', 'record_type', 'status',
             'symbol', 'ts_utc', 'entry_date', 'qty', 'score',
             'rule_set', 'manifest_refs', 'backfilled', 'censored')
_ENTRY_REQUIRED = ('catalyst', 'sized_notional', 'cap', 'over_cap',
                   'stop', 'entry_px')
_EXIT_REQUIRED = ('reason', 'deciding_date', 'hold_days',
                  'booked_px', 'fill_px', 'entry_px')


def _now_iso(now=None):
    ts = now or datetime.datetime.now(datetime.timezone.utc)
    return ts.isoformat()


def validate(record):
    """Raise ValueError unless record carries the full v1 schema."""
    if not isinstance(record, dict):
        raise ValueError('record must be a dict, got %r' % (record,))
    missing = [k for k in _REQUIRED if k not in record]
    rtype = record.get('record_type')
    if rtype == 'entry':
        missing += [k for k in _ENTRY_REQUIRED if k not in record]
    elif rtype == 'exit':
        missing += [k for k in _EXIT_REQUIRED if k not in record]
    else:
        raise ValueError('record_type must be entry|exit, got %r'
                         % (rtype,))
    if missing:
        raise ValueError('record missing fields: %s'
                         % ', '.join(sorted(missing)))
    if record['schema_version'] != SCHEMA_VERSION:
        raise ValueError('schema_version must be %d, got %r'
                         % (SCHEMA_VERSION, record['schema_version']))
    refs = record['manifest_refs']
    if not isinstance(refs, list) or any(
            not isinstance(r, dict) or 'run_id' not in r
            or 'attempt' not in r for r in refs):
        raise ValueError('manifest_refs must be a list of '
                         '{run_id, attempt} dicts, got %r' % (refs,))
    return record


def entry_record(symbol, entry_date, qty, entry_px, stop, score,
                 sized_notional, cap=300.0, catalyst_source=None,
                 catalyst_age_hours=None, rule_set=None,
                 manifest_refs=(), backfilled=False, censored=False,
                 now=None):
    """Frozen entry record, written at fill time (pre-outcome)."""
    return validate({
        'schema_version': SCHEMA_VERSION,
        'record_id': 'entry-%s-%s' % (symbol.replace('/', '-'),
                                      entry_date),
        'record_type': 'entry',
        'status': 'filled',
        'symbol': symbol,
        'ts_utc': _now_iso(now),
        'entry_date': entry_date,
        'qty': qty,
        'score': score,
        'catalyst': {'source': catalyst_source,
                     'age_hours': catalyst_age_hours},
        'sized_notional': sized_notional,
        'cap': cap,
        'over_cap': bool(sized_notional is not None
                         and cap is not None
                         and sized_notional > cap),
        'stop': stop,
        'entry_px': entry_px,
        'rule_set': rule_set,
        'manifest_refs': [dict(r) for r in manifest_refs],
        'backfilled': bool(backfilled),
        'censored': bool(censored),
    })


def exit_record(symbol, entry_date, qty, reason, deciding_date,
                hold_days, booked_px, fill_px, entry_px, score=None,
                rule_set=None, manifest_refs=(), backfilled=False,
                censored=False, now=None):
    """Realised-exit record, written when the exit fully fills."""
    return validate({
        'schema_version': SCHEMA_VERSION,
        'record_id': 'exit-%s-%s-%s' % (
            symbol.replace('/', '-'), deciding_date,
            (reason or 'exit').lower()),
        'record_type': 'exit',
        'status': 'filled',
        'symbol': symbol,
        'ts_utc': _now_iso(now),
        'entry_date': entry_date,
        'qty': qty,
        'score': score,
        'reason': reason,
        'deciding_date': deciding_date,
        'hold_days': hold_days,
        'booked_px': booked_px,
        'fill_px': fill_px,
        'entry_px': entry_px,
        'rule_set': rule_set,
        'manifest_refs': [dict(r) for r in manifest_refs],
        'backfilled': bool(backfilled),
        'censored': bool(censored),
    })


def read_records(path):
    """All records in file order; missing file reads as empty.

    A malformed line raises ValueError naming the line — a counter
    that silently skips lines would understate n without saying so.
    """
    if not os.path.exists(path):
        return []
    records = []
    with open(path) as f:
        for lineno, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                records.append(validate(json.loads(line)))
            except (ValueError, TypeError) as e:
                raise ValueError('%s:%d: %s' % (path, lineno, e))
    return records


def append_record(path, record):
    """Append record unless its record_id is already present.

    First-record-wins: returns True if written, False if the id
    was already recorded (re-run / retry of the same decision).
    """
    validate(record)
    existing = {r['record_id'] for r in read_records(path)}
    if record['record_id'] in existing:
        return False
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    with open(path, 'a') as f:
        f.write(json.dumps(record, sort_keys=True) + '\n')
        f.flush()
        os.fsync(f.fileno())
    return True


def summarize(records):
    """Realised-exit counts toward the n=130 / n=300 bars.

    First record per record_id wins. Only filled, non-backfilled,
    non-censored exit records count as realised; excluded rows are
    reported separately so the denominator is never silently
    dropped.
    """
    seen, unique = set(), []
    for r in records:
        if r['record_id'] in seen:
            continue
        seen.add(r['record_id'])
        unique.append(r)
    by_reason = {}
    realised = backfilled = censored = entries = 0
    for r in unique:
        if r['record_type'] == 'entry':
            entries += 1
            continue
        if r['backfilled']:
            backfilled += 1
        elif r['censored']:
            censored += 1
        elif r['status'] == 'filled':
            realised += 1
            by_reason[r['reason']] = by_reason.get(r['reason'], 0) + 1
    return {
        'entries': entries,
        'realised_exits': realised,
        'exits_by_reason': dict(sorted(by_reason.items())),
        'backfilled_exits_excluded': backfilled,
        'censored_exits_excluded': censored,
        'interim_bar': INTERIM_BAR,
        'verdict_bar': VERDICT_BAR,
        'interim_reached': realised >= INTERIM_BAR,
        'verdict_reached': realised >= VERDICT_BAR,
    }


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] != 'count' or len(argv) > 2:
        print('usage: decision_records.py count [path]',
              file=sys.stderr)
        return 2
    path = argv[1] if len(argv) == 2 else os.environ.get(
        'DECISION_RECORDS_PATH', 'decision_records.jsonl')
    print(json.dumps(summarize(read_records(path)), indent=2,
                     sort_keys=True))
    return 0


if __name__ == '__main__':
    sys.exit(main())
