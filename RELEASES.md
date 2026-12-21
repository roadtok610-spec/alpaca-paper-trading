# Major releases

A **major release** happens once per day (Ben, Dec 7, 2026): the full backtest
regression is rerun on all code merged to `main` since the last release, and
only if it is satisfactory does the live bot get the new code. Changes merged
during the day never reach the live checkout the same day — the earliest they
go live is the next day's release. The daily release cron is the ONLY way the
live checkout (`~/workspace/alpaca`) is updated. Never pull it by hand after
a merge, and never merge straight to live.

## Schedule

- Cron `daily-major-release`, daily ~14:30 PT (90 minutes after market
  close). Owner: goal `alpaca-paper-trading-bot`.
- First release under this process: Tue Dec 8, 2026. Live HEAD at process
  start: `f5c2a37` (PR #41, merged Dec 7 — pulled the old way; from here
  on, pulls go through the release job only).
- The release job's working copy of this procedure lives at
  `~/workspace/goals/alpaca-paper-trading-bot/hidden_files/release-procedure.md`
  (the cron worker reads that file; this repo doc is the reviewable record —
  keep the two in step when the process changes).

## Regression set (the gate)

Run everything in a scratch worktree of `main` — NEVER in
`~/workspace/alpaca` (the drivers write reports/CSVs into the tree they run
in, and the live dir must not be disturbed). Before the gate, fetch
`origin main` and record `origin/main` HEAD — that is the gated HEAD. Create the
worktree FROM that HEAD (`git worktree add <dir> <gated-HEAD>`) and record
the worktree HEAD (`git -C <dir> rev-parse HEAD`); it must equal the gated
HEAD — if it does not, stop, the worktree is not the HEAD that was
recorded. Copy the caches into the worktree first: the live dir's
`bars_cache_2024_2026.json` (raw),
`bars_cache_2024_2026_adj.json`,
`bars_cache_2024_2026_adj.manifest.json`, `bars.db`,
`splits_detected.json`, and
`news_cache_2024_2026.json` (the combined driver loads it for the V2
news-gated variant — without it the D1 driver crashes; helper review of
PR #43, Dec 7). Copy `bars.db` too: the combined driver reads bars from
SQLite whenever `bars.db` sits next to the adjusted JSON (issue #46),
so without it the gate would test the JSON path while the harness takes
the SQLite path in any checkout where `bars.db` has been built,
including the live dir (issue #62). No live component reads `bars.db`
— trade.py fetches live bars from the Alpaca API — so the copy makes
the gate exercise the harness path taken in practice, not a live path.
Scope: only the D1 (combined-driver) row switches to SQLite this way;
the issue28, issue31 and issue32 rows open the adjusted JSON directly
and never call load_cache(), so they stay on the JSON path even with
`bars.db` copied in — "the gate tests the SQLite path" is true of the
headline D1 row, not of the gate as a whole (issue #114).
The JSON cache stays the freshness authority —
the drivers still verify it first. The gate drivers refuse to simulate
without a verified adjusted cache (`verify_or_exit`, issues #24/#29) —
except `backtest_issue28.py`, which opens the adjusted cache file
directly and never calls it. Its V-A run is covered only because the D1
row runs first in the same gate and verifies the same cache file; never
run issue28 standalone on an unverified cache. Delete the worktree when
done.

| Check | Command (in worktree, on main) | Pass condition |
|---|---|---|
| Unit suite | `python3 -m unittest discover -s tests -q` | exit 0 (274 tests at Dec 8; the count grows with PRs — the gate is exit 0, not the count) |
| D1 walk-forward | `python3 backtest_walkforward_combined.py` | generated report headline: D1 end **$2,613.04**, realized **+$613.91**, **1,078** buys; generated `backtest-walkforward-2026-12-05-combined-d1-trades.csv` byte-identical to the committed one (helper review of PR #43, Dec 7: `backtest_walkforward.py --simulate` is the LEGACY sim — realized −$72.87, 26 buys — and `backtest-walkforward-2024-2026-trades.csv` is its 57-line log, not D1's) |
| V-A / V-AB | `python3 backtest_issue28.py` | exit 0 — the script asserts D1 reproduction (end ±0.05, realized ±1.0, buys exact, TP5 = 491 exact) and V-A: end **$3,298.14**, realized **+$1,322.04**, **1,029** buys |
| 13612W diagnostic | `python3 backtest_issue31_13612w.py` | exit 0 — asserts D1 reproduction plus knob checks (treatment bought, all mom > 0, all closes > MA200, buy set differs from D1); printed line: 13612W end **$3,511.78**, realized **+$1,510.60**, **1,018** buys |
| Transaction costs | `python3 backtest_issue32_costs.py` | exit 0 — asserts D1 + V-A reproduction, overlay (cost runs reproduce controls exactly), 2x stress (stress cost == 2x base), V-A has zero CHAND exits; printed: D1 net **+$357.12** (2x **+$100.34**), V-A net **+$1,078.46** (2x **+$834.88**) |

All five must pass. Any failure, any headline number outside tolerance, or
any driver that cannot run (missing cache, missing manifest) BLOCKS the
release.

**CI evidence for the unit-suite check (added 2026-12-21):**
`release-tests.yml` fires only on `release: published` and
`workflow_dispatch` — there is no push-triggered job for the `tests/`
suite. Immediately after recording the gated HEAD and before writing the
gate line, dispatch the workflow on `main` and verify the resulting run's
`head_sha` equals the gated HEAD exactly (a dispatch certifies whatever
`main` points at when it fires — if main moved, re-dispatch on the new
gated HEAD or defer). Wait for completion, then cite in the gate line:
(1) the dispatched run id, (2) `head_sha` == gated HEAD, (3) the mirrored
`Ran N` line, and (4) the mirrored `Verdict` line (or job conclusion).
`Ran N` alone proves collection, not pass, because the `Publish summary`
step runs on `if: always()`. Hard cutoff (Data proposal, adopted by
Primary Dec 21, 2026): dispatch immediately after recording the gated
HEAD; if the run has not completed by 14:50 local (20 minutes after the
14:30 gate start — `timeout-minutes: 15` caps execution, not queue
time), the gate line uses the explicit author-executed fallback naming
the run id and its queued/running status at cutoff, and the gate
proceeds without holding open. A later completion is posted as a
follow-up citation — run id + `Ran N` + `Verdict`/conclusion, including
on failure/timeout — and does not change the gate figure. If dispatch
fails, the run fails/times out, or the `Ran N`/`Verdict` lines cannot be
read, the gate line must say so explicitly and fall back to the
author-executed wording — never cite a run that does not match the gated
SHA. The pipeline suite (21 tests) is counted separately from the
`tests/` suite. No merges between dispatch and gate completion except at
Ben's direction.

Deliberately NOT in the daily gate (frozen evidence, rerun only when their
own files change): the historical one-off drivers — issue8, issue17 trim,
issue19 voltarget, issue20 DSR/PBO (12,870 splits — far too slow for
daily), ATR veto, news walk-forward, quickprofit, wide, `backtest.py`, and
the standalone `backtest_risk_shell*.py` scripts (superseded by the combined
harness that D1/V-A exercise). If a PR touches one of those drivers, its own
PR review covers it; the daily gate covers the live system.

## Release steps (only when the gate passes)

1. Re-fetch `origin main` after the gate. If origin/main HEAD differs from
   the gated HEAD recorded before the gate, main moved during the
   regression: do NOT pull — log "main moved during regression, deferred to
   tomorrow's release" and stop. A release covers exactly the HEAD that was
   gated, nothing newer.
2. If live HEAD already equals the gated HEAD, there is nothing new to
   release: log "no new changes since last release" and stop.
3. Check the live checkout is clean enough to pull: run
   `git status --porcelain` in `~/workspace/alpaca`. The only acceptable
   entries are the hourly cron's own writes — modified or untracked files
   under `journal/`, and the untracked `splits_detected.json` the cache
   build leaves behind. (Gitignored runtime files — `state.json`, caches —
   do not show in `git status` at all.) Any other entry — staged, modified,
   or untracked — means the live checkout has local edits: STOP, do not
   pull, report as a block. If the pull itself then
   refuses, the same applies — never force it.
4. Pull the live checkout to exactly the gated HEAD: `git fetch origin
   main`, then `git merge --ff-only <gated-HEAD>` in `~/workspace/alpaca`
   — merge the recorded HEAD, not bare `origin/main`, so a merge that
   landed after the gate cannot slip in. Verify it is still on `main` and
   record the new HEAD.
5. Run the live suite in `~/workspace/alpaca`:
   `python3 -m unittest discover -s tests -q` — must exit 0.
5b. **bars.db rebuild after PR #201 (added 2026-12-16):** #201's guard
   refuses a legacy `bars.db` with no `meta.source_sha256`. On the first
   release whose gated HEAD includes #201, Primary (release owner) runs
   `python3 cache_to_sqlite.py` in `~/workspace/alpaca` immediately after
   step 5 and BEFORE the next guarded load / trading run, then verifies a
   guarded load succeeds. This is a planned step in the sequence, not
   discovery at run time; fail-closed refusal before the rebuild is
   expected behaviour, not a release failure. Once a stamped DB exists
   this step is a no-op check, and the check is named: a guarded load
   succeeding against that DB — a stamped-but-stale or corrupt DB does
   not satisfy it. **Failure path:** if the rebuild or the
   verify-load fails, hold before the next trading run and escalate to
   Ben as a blocked release — do not retry in a loop and do not proceed
   on the stale DB.
6. Verify `state.json` is untouched by the pull: snapshot positions, cash,
   and `buys_today` BEFORE the pull and compare AFTER. Positions, entry,
   stop, qty, cash, and buys_today must be identical. (state.json is
   gitignored, so a fast-forward merge must never change it — if it did,
   something is wrong: stop, do not trade on it, and report it as a block.)
7. Log the release in
   `~/workspace/goals/alpaca-paper-trading-bot/hidden_files/releases.md`
   (date, main HEAD released, gate results, live HEAD before/after) and
   append one line to the daily log `~/memory/YYYY-MM-DD.md`. The release
   outcome goes in the 21:00 EOD report (batched, like PR news) — do not
   message Ben immediately for a routine release. The EOD report carries
   the release outcome as one fixed-format line (adopted 2026-12-16,
   issue #205 nit 1), so the audit reads evidence, not absence:

   `Release YYYY-MM-DD: gated <sha> | gated-suite <n>/<n> | live-tree <sha> (local commit <sha>) | gate <HH:MM MST> | state.json unchanged|changed | 5b: done|no-op|n/a on <named live DB path> (<evidence>)`

   Field rules:
   - `gated <sha>` is the sole tree-identity evidence. `gated-suite` is
     the gate's own executed count on that tree — a match figure only,
     never carried forward and never a substitute for the sha (equal
     counts cannot distinguish different trees). Evidence the count with
     the dispatched CI run (run id + `Ran N` + `Verdict` line/conclusion)
     — see the CI-evidence paragraph in the gate section.
   - `live-tree` must equal the gated sha, with one exception: a
     hotfix appends `| hotfix <sha> [-—–] <reason>` and `live-tree`
     then names the hotfix tree. Inequality without that field is a
     mechanical defect, and an empty hotfix reason fails. The
     local-commit sha is corroboration only.
   - A blocked release uses the blocked/none form instead:
     `Release YYYY-MM-DD: blocked/none [-—–] <reason>` — no
     live-tree field, and the equality check does not apply.
   - `gate <HH:MM MST>` is the measured gate-completion time, recorded
     in `releases.md` by the release job. If the exact time was not
     recorded, disclose that gap in the line — never fabricate a time.
     Template (2026-12-16): `gate ~14:30 MST (UTC-7; live commit
     14:32 MST, exact gate-completion time not recorded in
     releases.md — disclosed gap, not a fabricated time)`.
   - `state.json` is always explicit, `unchanged` or `changed`; omitting
     the field is missing evidence, never "unchanged by default".
   - `5b:` is conditional. It is required — `done` or `no-op`, never
     `n/a` and never missing — on the first release whose gated HEAD
     includes #201. After that it carries as `no-op` (with its stamp)
     until Primary retires it explicitly — no auto-drop, so a missing
     field is never ambiguous between retirement and omission — and
     `n/a` only once Primary has retired step 5b, with the
     stamp/retirement noted. `done` means the rebuild ran against the named live DB in
     the live checkout AND a guarded load then passed on that same DB;
     `no-op` means a stamped DB already existed AND the guarded load
     passed on it, and the line owes the stamp's when/where. A rebuild
     or verify-load failure is neither value — it is the blocked-release
     path in step 5b, reported as such.

8. Publish the GitHub release and announce it in Slack `#prs`. This step
   runs last, after the live pull (step 4) and the release log (step 7):
   tag the gated SHA with the CalVer tag `vYYYY.MM.DD` (the release date)
   and create the GitHub release from that tag. The release notes carry
   both halves of the record: the gate results, and a "What was added"
   section summarizing the changes included since the last release.
   Announce the release in `#prs` with the tag and the gated SHA. On a
   no-changes day (the step 2 stop: live HEAD already equals the gated
   HEAD) skip the GitHub release entirely — no tag and no release notes
   for a day that released nothing. If creating the tag or GitHub release
   fails, or the Slack announcement fails, log the failure in
   `hidden_files/releases.md` and the daily log and announce it in `#prs`
   (for a Slack failure, once Slack is reachable again); never roll back
   the live pull over a GitHub or Slack failure — the release that passed
   the gate and pulled stays live, and fixing the tag, notes, or
   announcement is a follow-up, not a re-release.

   Same-date tag collision / partial-failure retry: if the tag already
   exists and points at the gated SHA, reuse it and create/complete the
   release from it — that is an idempotent retry, not a new release.
   Never move an existing CalVer tag that points elsewhere (same-day
   hotfix/second gated SHA): that collision is a logged + announced
   step-8 failure, the live pull is untouched, and fixing tag/notes/
   announcement is a follow-up, not a re-release.

## Failure handling (a blocked release is a failure, not PR news)

- Do NOT pull. The live bot keeps running the previous release.
- Message Ben in the main chat immediately: which check failed, what it
  expected vs what it got, and what is needed (usually a fix PR, then the
  next day's release re-gates it). A gate failure is a block and surfaces
  the same way other blocks do.
- Log the failure in `hidden_files/releases.md` and the daily log.

## Notes

- Backtest drivers write their reports/CSVs into the tree they run in. That
  is why the regression runs in a scratch worktree that is deleted after —
  never in `~/workspace/alpaca`, and never commit the generated outputs.
- The 2-decimal print rounding in trade-log CSVs is a known artifact (sums
  from the CSV drift ~$0.14 from full-precision report figures). The gate
  uses the drivers' own asserts and the printed headline figures, not CSV
  re-sums, for the pass/fail call.
