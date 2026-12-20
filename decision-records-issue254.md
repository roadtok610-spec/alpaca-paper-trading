# Decision/exit records (issue #254, first slice)

Source (A) past failures: QwenWork Assignment 6 (Dec 18, 2026) found
TIME-10/21 exits unscorable from public records (hold_days never
printed), most Dec 15-17 gain outside the auditable window, and the
LDOS $303.41 fill (1.1% over the $300 cap) inseparable from a
compliant sizing decision. The Dec 18 decision-record protocol
(frozen pre-outcome records; n=300 realised exits before any skill
claim, interim direction-only at n=130) needs machine-readable
records, not journal prose.

## What this slice does

- `decision_records.py`: schema v1 entry/exit record builders,
  append-only JSONL with first-record-wins per `record_id`, and a
  counter (`python3 decision_records.py count [path]`) reporting
  realised exits by reason plus progress toward n=130/n=300 from
  the records file only. Backfilled and censored exit rows are
  excluded from the realised count and reported separately, so the
  denominator is never silently dropped. A malformed line raises
  with its line number instead of being skipped.
- Records live beside `state.json` on the host checkout
  (`decision_records.jsonl`, `DECISION_RECORDS_PATH` overrides) —
  the repo `journal/` stops at Dec 5, so this is a host artifact,
  named explicitly per A7 F3. Null means unknown, never zero:
  catalyst source/age and the authorising rule-set are not visible
  to `buy_shell`, so they are recorded null. `manifest_refs` is a
  list of `{run_id, attempt}` into the #252 ingest manifest;
  run_id alone is rejected by validation.
- `trade.py exits` prints `hold_days=<n>` (or `hold_days=unknown`)
  on every HOLD/EXIT line; `evaluate_exits` decisions and pending
  exit records carry `hold_days` through to execution.
- Emission: `buy_shell` writes the frozen entry record at fill time
  (pre-outcome; `sized_notional` is the sizing decision,
  `filled_notional` what filled, `over_cap` computed from the
  filled figure vs the $300 cap — the LDOS case), and
  `execute_pending_exit` writes the realised-exit record when the
  full decided quantity fills, with booked vs fill price (the
  quantity-weighted price across booked tranches, not the final
  tranche alone) and hold_days. Pending-exit records persisted
  before this slice are backfilled with hold_days/entry fields on
  reconcile when kept, so the first exits under the new code are
  not emitted with `hold_days: null`. Emission is best-effort with
  a loud warning, record construction included: the fill is
  already booked in `state.json`, so a records failure must not
  misreport a completed trade, block the pending-record delete, or
  fail silently. A filled exit whose fill price is genuinely
  unknown is excluded from the realised count and reported
  separately (`unknown_fill_exits_excluded`), never counted
  silently.
- No live-rule change. Backfill of pre-schema trades is out of
  scope; any future backfilled rows must set `backfilled: true`.

## Residuals (named, not silently dropped)

- `rule_set` is null until the gated release SHA is visible to the
  trading process (same residual as #252 `code_sha`); without it
  the trial count per rule change is still unrecorded.
- Catalyst source/age and manifest refs are null/empty until the
  hourly run passes its decision context into `buy_shell`; the
  schema pins their shape now so that wiring is additive.
- Rejected candidates (the shadow arm of the Dec 18 spec) are not
  emitted yet — this slice records entries and realised exits only.
- Append-only with no rotation bound; a bound must be named before
  this runs for months on the live host (same residual as #252).
- Issue #263 residuals: backfilled hold_days is rewound
  completed-bar to completed-bar (decisions and pending records
  carry hold_completed_date; legacy records infer it from
  date+reason, prior session for touch reasons — a legacy touch
  decision first seen after the close infers one session
  early), by weekday count (crypto: calendar days), so a
  market holiday inside the span over-subtracts by one;
  weighted fill matching keys on entry_date when the tranche
  carries it, but tranches recorded before that stamp still match
  on symbol+deciding_date+reason (legacy episode ambiguity), and
  partial tranche coverage (early tranches predating #253) is
  unmarked in the exit record.
- Ownership per the issue: Data Engineer takes #254 after #253,
  generalising its minimal exit record; build was post-exams. This
  slice is refs-only so Data can review/extend rather than inherit
  a closed issue.
