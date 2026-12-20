# Issue #253 — pending-exit booked-vs-fill gap: instrumentation

Close-based exits (TP5, TIME-10/21) are decided on a completed bar,
booked at that close, and executed at the next session's first
in-hours run. The walk-forward backtests book these exits at the
deciding close — a fill the live system cannot realise. This change
instruments the gap; it does not change any live rule.

## What is recorded

Every pending-exit fill delta (clean fill, partial fill, and the
crash-recovery re-read path) appends one record to
`state['pending_exit_fills']`, persisted in the same `save_state` as
the fill booking and the pending counters, so a crash cannot record
a gap without its fill or book a fill without its gap. Fields:
timestamp, symbol, branch, reason, deciding date, booked price
(the deciding close), fill price, filled qty, gap $/share,
gap % (denominator: booked price), gap total, entry price,
realised P&L on fill and booked bases, client order id.

Branches, per the capture spec frozen on the issue Dec 19, 2026:

- `as_booked` — the persisted decision executed as booked.
- `reason_superseded` — a newer EXIT decision replaced the pending
  record before any attempt. The original booked decision is now
  carried on the record (`superseded`), and the fill record also
  carries gap vs the superseded booked price. These fills are
  excluded from the as-booked gap sample.
- Non-fills (rejected/live/ambiguous, nothing filled) record
  nothing; they remain visible in the pending record's attempts log.

Sign convention: gap = fill − booked; positive is favourable for a
sell. Pinned by `tests/test_issue253_pending_exit_gap.py` (offline).

## Live gaps to date

Recorded by this instrumentation: n = 0. The first captures are the
Dec 18, 2026 TP5 pending exits — ANET booked $226.20, APP booked
$491.71 — filling at the Dec 21, 2026 session, branch-labelled per
the frozen spec. No distribution or systematic-bias claim is made
from the coming n = 2.

## Not in this change

Acceptance criterion 2 (next-open-fill V-A walk-forward variant vs
the close-fill baseline) is a separate pre-registration, to be
stated before it is run, per the Dec 19 capture spec. No live-rule
change.
