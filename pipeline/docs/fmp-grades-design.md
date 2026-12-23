# FMP analyst grades — design note (Phase 5c, pre-registration)

Status: **proposal for Data review and Primary ruling. Nothing here
registers, enables, or polls FMP.** Ben's free FMP key (an account
action, his alone) still gates any live poll, and enablement stays a
separate Ben go-ahead after that. This note exists because Primary
ruled (Dec 22, #pipeline) that FMP is not built until three design
calls are settled: fetch shape + cap accounting, the redacted-URL
rule, and record identity for URL-less grade records. Pipeline
proposes below; Data reviews; Primary rules before any registration
PR.

## What FMP grades are (and are not)

The old pipeline already wires FMP grades offline (`fmp_grades.py`,
issue #91): per-action records — symbol, date (date-only, no
intraday time), gradingCompany, previousGrade, newGrade — from a
per-symbol historical-grade endpoint, capped at 10 records per call
on the free Basic plan (250 calls/day, $0; free symbol coverage is
restricted to roughly the largest ~87 names, per the Dec 2026
research note in the repo). It has never been live-verified: the
demo key is retired and a real key is Ben's to create. Two honest
limits carry over: FMP grades carry **no price target** (an
unchanged-grade/PT-raise action reads as "unchanged"), and a symbol
outside the free list (the motivating SNAP case may be one) simply
is not covered — that gap is documented, never papered over.

Endpoint currency is itself unverified: the old code targets the
legacy `/api/v3/historical-grade/<symbol>` path, FMP now documents
`/stable/` endpoints, and FMP also documents a
`grades-latest-news` endpoint (one call across symbols, records
carry a news URL and title). Which endpoint the free plan actually
serves, with what fields and limits, can only be settled with Ben's
key in a verification step. The design below assumes the per-symbol
shape Primary ruled on; §6 lists the latest-news alternative as an
explicit verification question, not a silent substitution.

## 1. Fetch shape: one registry entry per symbol (proposed)

Recommendation: **one registry entry per roster symbol**, family
`fmp-grades`, kind `fmp-json`, id `fmp-grades-<symbol-lowercase>`,
each with an explicit `symbol` field. This keeps the run loop's
one-fetch-per-entry contract exactly as it stands — no sub-fetch
expansion, no new manifest sub-record schema — and every existing
mechanism (per-source report record, rate limit, host limiter,
enable/disable, failure isolation per entry) works unchanged. The
alternative (one family entry with a `symbols` list expanded into
counted sub-fetches) saves registry lines but bends the loop and
needs new partial-failure and per-symbol manifest semantics; that
machinery is not worth it for a daily-cadence source.

Consequences, stated plainly:

- The **roster is the registry**: adding or dropping a symbol is a
  reviewed registry PR, same as every other source change. No
  dynamic roster (holdings/watchlist auto-sync) in v1 — a symbol
  the trader starts holding does not silently start polling.
- Initial roster is proposed at registration time from current
  holdings plus Primary's watchlist, **capped at 20 symbols** (cap
  accounting in §2), each entry registered **disabled**. A symbol
  the free plan does not cover is discovered at verification/shadow
  time and its entry stays disabled with the gap recorded — never
  enabled-and-erroring.
- Registry validation (registration PR) must reject: duplicate
  symbols, a symbol that is not a plain ticker shape, enabling
  without the secret-name field (§3), and a roster over the cap.

## 2. Cadence and cap accounting

Grades are date-only and change at most a few times per symbol per
week; polling them every 15 minutes would burn the free quota for
nothing. The arithmetic that forces a cadence rule:

- Free plan: 250 calls/day total, across **all** FMP use.
- At q15 cadence one symbol costs 96 calls/day; two symbols cost
  192/250 calls/day (77% of the free plan) and three (288) exceed
  it outright. **FMP must never poll on the q15 ingest cadence.**
- Proposed: each roster symbol polls **at most once per UTC day**
  (poll_interval_minutes 1440), so a 20-symbol roster costs
  20 calls/day — 8% of the free cap — leaving headroom for bounded
  retries, manual verification, and the old pipeline's use if it
  ever shares the key. Even a 50-symbol roster would be 50/day
  (20%); the 20 cap is a starting bound, raisable by ruling.

Cadence enforcement (Primary's ruling on this note, Data nits
1-3) is implemented in `pipeline/ingest/cadence.py` + the run
loop, before any registration: enforcement keys off the
last *attempt*, not the last success (attempts-counting, same
philosophy as the R2 caps), so a failing entry cannot retry every
q15 tick. Failure backoff distinguishes the cause: HTTP 401/403
(bad key / free-plan ineligible) backs off a week — retrying
tomorrow fixes neither, an operator resets state explicitly after
fixing key or roster; HTTP 429 (quota) backs off a full day;
other failures wait one interval, doubling per consecutive
failure, capped at a week. Slow sources get a single transport
attempt per poll, since each in-run retry counts against quota
too. A dry-run/shadow attempt counts against cadence exactly
like a write-mode attempt, because it counts against FMP's 250
either way. Skips are recorded in the source report
(`skipped_cadence` + reason + next eligible time), never silent.

Where cross-run state persists while R2 writes stay
dormant/Ben-gated: it does not, durably — no store is wired into
the workflow. Enforcement is therefore fail-closed: a source
slower than the 15-minute tick is skipped unless the caller
supplies cadence state explicitly (CLI `--cadence-state` file for
manual runs; the scheduled workflow does not pass one, so a slow
source cannot poll there at all yet). Missing state — no file, or
no entry for an enabled slow source — is never read as "never
attempted, first poll due": legitimate first seeding is the
explicit operator action `--seed-cadence-state`, recorded as
operator-seeded entries distinguishable from a lost state file,
which fails closed instead of silently re-seeding. An unexpected
exception after a fetch starts records an `outcome_unknown`
attempt and the CLI writes state back in a `finally`, so a crash
loop cannot reset eligibility. Every report and manifest carries
the updated state labelled `non-authoritative-across-runs` — a
shadow/manual report is not proof cadence held across runs — so
once Ben enables writes a later PR can reconstruct it from the
latest manifest (one Class B read) instead of inventing a second
store. Registration is still
gated on Ben's free key plus Primary's ruling after the cadence
PR; firm-name identity normalization and redaction zero-hits over
stdout/logs/Slack bind the registration PR (Data nits 4-5).

R2 arithmetic, shown (Data nit 2): records batch across sources
at 500 records / 1 MiB per batch (`batcher.py`), so the
records-per-Put figure is up to 500, not one record per Put. A
20-symbol roster returning the 10-record maximum each is 200
records, which lands in at most one extra raw batch + one extra
normalized batch + the manifest — 3 Put attempts worst case on
its own, against the ≤80 Put attempts/run cap on
attempts-counting. No symbol staggering is needed at this roster
size; the byte bound (1 MiB/batch) is the only way grade records
could split further, and 200 small grade records are nowhere near
it. FMP adds no new writer path.

## 3. Redacted-URL rule (mandatory before registration)

FMP authenticates with `apikey` in the query string (header auth
is **not** assumed until verified with a live key). The run loop
stamps the fetched URL verbatim into the source report, raw
records, normalized provenance, and therefore the manifest — so an
unredacted FMP URL would write Ben's key into R2 and every report.
Rules for the registration PR, all test-pinned:

1. The registry carries only the secret **name**
   (`api_key_secret_name`, env-var-shaped, same validation as
   Alpaca News); the value is read from the environment at run
   time, missing/blank fails the run closed before any fetch, and
   the value never enters the report, manifest, raw, or normalized
   records.
2. The URL used for fetching is built at fetch time with the key
   appended; the URL recorded everywhere (`feed_url`) is the
   **redacted** form — endpoint + symbol + limit, with the apikey
   parameter absent entirely (not masked-with-stars, absent). The
   conditional-request state key is likewise the redacted URL.
3. Registry validation extends the existing outlet credential ban:
   any registry `feed_url`/endpoint field containing `apikey=`,
   userinfo, or a fragment is rejected, for every family, not just
   FMP.
4. Error paths must not echo the request URL: fetch failures,
   parse failures, and exception messages for FMP entries carry
   the redacted URL only. A test greps a full run report/manifest
   fixture for the fixture key value and requires zero hits.

## 4. Identity: identity-only records, no synthetic link

Grade records have no URL. Per Primary's ruling, **no synthetic
link is fabricated** — a made-up URL would poison canonical-URL
dedupe against real articles about the same action. Instead:

- `source_native_id` is the grade identity tuple, rendered as
  `<symbol>|<date>|<gradingCompany>` (the same identity the old
  pipeline uses: `fmp:<symbol>:<date>:<firm>`), with firm-name
  whitespace/case normalized by a pinned rule in the parser.
  Previous/new grade are **content**, not identity: if FMP later
  corrects a grade, the same record_id with a changed content
  hash becomes a linked new version, matching existing semantics.
  Known edge: two distinct actions by the same firm on the same
  symbol on the same date would collide into one identity — if
  verification shows that happens, identity gains the action/grade
  fields by ruling, not by silent parser choice.
- `record_id` keeps the existing derivation
  (family + source_native_id + canonical_url) with canonical_url
  the **empty string** for identity-only records, and normalized
  records carry `canonical_url: ""` plus an explicit
  `identity_only: true` marker so consumers never mistake the
  empty URL for a malformed link. This needs a small, explicit
  branch in normalize/run (today a link that canonicalizes to
  nothing is a terminal malformed-link failure) — scoped to the
  `fmp-json` kind, test-pinned so RSS/Atom behaviour is unchanged.
- Title/snippet are rendered structurally from the fields
  ("<firm>: <symbol> <previousGrade> → <newGrade>", unchanged-grade
  stated plainly), tickers = [symbol], published-at precision is
  **date-only** and never upgraded to a fabricated intraday time.
- Dedupe against news coverage of the same action is a semantic
  layer problem (Data's curated layer), not ingest identity:
  ingest keeps both records; nothing merges them by URL or hash.

## 5. Failure and reconciliation semantics

- Reconciliation class: **statistical-only** (design doc roster):
  the 10-record cap means a burst of actions can scroll past
  between daily polls; absence of a grade record is never proof
  no action occurred.
- A per-symbol fetch/parse failure fails that source's report
  record with a reason; whether it fails the whole run follows
  the existing loop semantics (today: run fails closed) unless
  Primary rules per-source isolation as part of cadence work.
- HTTP 401/403 (bad key / symbol not on free plan) and 429
  (quota) must be distinguishable in the failure reason, since
  they mean different things (Ben's key vs roster vs cadence) —
  with the redacted URL only, per §3.4.

## 6. Open questions for Data review / Primary ruling

1. Fetch shape: one entry per symbol (§1) vs family entry with
   counted sub-fetches. Pipeline proposes per-symbol.
2. Cadence mechanism: run-loop interval enforcement (needs
   cross-run last-fetch state) vs separate daily dispatch (§2).
   Pipeline proposes interval enforcement as its own PR first.
3. Identity tuple (§4): symbol|date|firm, grades as content —
   acceptable, or should action/grades join identity?
4. `grades-latest-news` alternative: if verification with Ben's
   key shows the free plan serves it with usable coverage, it is
   one fetch with real URLs and no roster — but a 10-record page
   across the whole market is a firehose sample, not roster
   coverage. Pipeline proposes verifying it for the record and
   still building per-symbol; Primary may rule otherwise.
5. Initial roster (≤20) contents at registration time, and
   whether the old pipeline and new pipeline may ever share one
   FMP key (cap accounting in §2 assumes worst case they do).

## 7. Gates, unchanged

- Ben creates the free FMP key and sets it as a repo secret
  (account action; never in chat/Slack/code). No key, no poll.
- Registration PR (disabled entries + parser + redaction +
  identity branch, fixture-first, synthetic fixtures only) only
  after Primary rules on §6. Shadow/enablement is a further
  Ben go-ahead. Dormancy rules apply throughout: dry-run default,
  no R2 writes, caps and kill switch untouched.
