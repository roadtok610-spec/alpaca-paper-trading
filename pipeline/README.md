# pipeline/

Everything pertaining to the news pipeline lives here (Ben, Dec 20,
2026): ingestion, normalization handoff, storage, and the guardrails
around them. Design source of truth is the ingestion design doc
(Draft v1.2) in the shared Drive; this folder is where the build
lands once Ben gives the go-ahead. Nothing here touches live trading
rules, and nothing here spends money: free tiers only, Standard
storage class only.

## Test layer (current contents)

- `mock_r2.py` — a local, dependency-free mock of the Cloudflare R2
  surface the pipeline design uses: `put_object` / `get_object` /
  `head_object` / `list_objects(prefix)` / `delete_object`, in-memory
  with optional filesystem backing. It mirrors the design's
  accounting semantics so guardrail behaviour is testable offline,
  before any Cloudflare account exists:
  - **Attempts-counting caps:** post-auth Put failures count as
    Class A attempts; auth-style failures are unbilled. Class A =
    writes/lists (put/list), Class B = reads (get/head), deletes
    are free.
  - **Storage-class guard:** Standard only; Infrequent Access is
    rejected (it breaks the $0 rule at design volume).
  - **Byte accounting:** exact stored bytes / object count, shaped
    like the usage monitor's inputs via `usage()`.
  - **Kill switch:** flag object with fail-closed reads — an
    unreadable or malformed flag reads as TRIPPED; only an absent
    flag or an explicit clear reads as clear.
  - **Failure injection:** `fail_next_puts(n)`,
    `fail_next_puts_auth(n)`, `set_kill_switch_unreadable()` for
    rehearsing cap-hit, auth-outage, and kill-switch drills.
- `tests/test_mock_r2.py` — offline unittest suite for the mock.
- `tests/e2e_harness.py` + `tests/test_e2e_golden.py` +
  `tests/test_e2e_fault_injection.py` +
  `tests/test_e2e_phase_shadow.py` + `ingest/shadow_bands.py`
  — hermetic E2E steps 1–4
  (Data report #ops ts 1798613232.484769, QA additions
  ts 1798613802.957419; step 2 closes Data's three #382 nits,
  step 3 the fault-injection set closing Data's two #386 nits
  first, step 4 the phase matrix + shadow assertion bands on
  synthetic fixtures only, conditional-writer fault scenarios
  in scope closing Data's #388 nit): one stateful fake R2 transport backs the real
  writer/store paths so a scenario runs sequential ticks over
  shared state (ingest → triage → decide via the real close
  dispatch → re-ingest → dedupe, already_curated > 0, exact-cover
  partitions foot, unchosen pile — headline rejects + below-pool
  + audit sample — reproduces on tick 2, the resurface set derived
  from the persisted triage report, not hand-fed). Every replayed
  fixture needs a provenance stamp in the harness whose contents
  validate (kind / source / capture date / vantage / terms
  reading; only an explicitly synthetic stamp may lack a capture
  date, and a captured stamp's source / vantage / terms may not
  read "none"); no article-body fixture is captured or replayed
  until Ben rules, and feed-payload fixtures need their
  per-source terms check before capture. The fake honours
  conditional PUT with S3 comparison rules (If-None-Match weak
  over a list or `*`, If-Match strong; 412, object untouched;
  malformed conditional 400), HEAD (no body, absent included),
  records delete outcomes, and injects per-key Put 500s
  (`fail_next_put`) so a multi-Put dispatch can be stranded
  mid-landing. Fault injection covers, over shared fake state:
  shifted partition without the supersede flag fails closed
  (no Put, no scrape), with the flag lands the v1 report+log
  pair beside the preserved originals and close exact-covers
  against v1, a partial supersede landing (log v1 landed,
  report Put injected-500) refuses an identical-partition
  repair and recovers by re-dispatching the sanctioned
  supersede, a differing log-ahead is refused unoverwritten,
  and a malformed headline-log name refuses both entry paths
  with no writes; an injected Put 500 never masks or consumes
  a conditional 412/400 refusal. Step 4 replays the real
  ingest tick at :00/:15/:30/:45 over a q15 source plus the
  q30 tick-phase offset-0/offset-15 pair: due exactly in
  window, skipped counted `not_due_tick_phase` and unfetched
  outside it, a not-due source's `first_seen` null with its
  reason, never a false 0. `ingest/shadow_bands.py` is the
  dormant pure shadow-band evaluator (named breaches,
  `writes_attempted=0`, unbanded fetched source breaches, a
  banded source absent from the report breaches as
  `banded_source_missing` with skipped-present counting
  present, a skipped source's `first_seen` null-with-reason
  enforced, malformed bands fail loud); it carries no
  production band values and is wired to no workflow or alert path — live
  wiring with bands from measured churn, per-source
  recorded-shape fixtures, and the canary-checklist shrink
  remain later steps.

## Running the tests

From the repo root:

```bash
python3 -m unittest discover -s pipeline/tests -v
```

No network, no credentials. Pipeline code developed against the
mock should keep its R2 access behind a thin interface with the
same method shapes, so swapping the mock for the real client is a
constructor change, not a rewrite.

## Ingest (PR 1: Google News RSS, dormant)

`ingest/` is the ingest spine — fetch, parse, dedupe, normalize,
batch, manifest — with Google News RSS as the only source family and
one query enabled (earnings/guidance; the other six draft query
families are registered disabled in `ingest/registry.json`). The
pipeline was **dormant by construction** through the build
(manual runs default to dry-run, and the writer is a null writer
that records
would-be objects and writes nothing, `writes_attempted=0`). The real
R2 writer now exists behind two switches (the
`PIPELINE_WRITES_ENABLED` repo variable + an explicit write mode);
either gate off returns the null writer, both gates on with missing
R2 config fails closed, and R2 secrets reach the ingest step only
when both gates are on. With both gates on, production ingest first
reads the real kill-switch flag (`control/kill-switch.json`, one
Class B GET on the run caps ledger) before any fetch or Put:
absent/explicit-clear proceeds; tripped, malformed, unreadable, or
missing/invalid config aborts `kill_switch_tripped`. Either gate
off reads no credentials and makes no R2 request. Phase 4
recurring writes went live Dec 30, 2026 on Ben's go (both write
variables set, q15 Worker dispatch `mode=write`); the gates
above are unchanged, and turning either off returns the surface
to dormant.

- `registry.py` / `registry.json` — versioned source registry
  (`registry/v1`): enabled flag (default off), host, cadence, rate
  limit, reconciliation class, terms status, and
  `storage_accepted` (Dec 30, 2026): Ben's storage ruling as a
  machine-readable flag, `true` only where a ruling covers the
  source (Dec 29, 2026 ruling, #pipeline ts 1798580652.779559:
  then-current sources plus Finnhub/Yahoo), absent/`false` =
  not accepted, fail-closed. Dry-run/shadow fetches every
  enabled source unchanged; write mode excludes an enabled
  unaccepted source unfetched, counted
  `skipped_storage_not_accepted` and named in
  `storage_excluded_sources` (report + manifest), and refuses
  outright (`storage_not_accepted`) when no enabled source is
  accepted — so a writes flip cannot store a source on the
  strength of a registry note nobody read. At the Dec 30, 2026
  inventory the enabled-but-unaccepted five were
  `federal-reserve-press-releases`, `oilprice-main`,
  `thestreet-full`, `zero-hedge-feed`, and `cnbc-top-news`;
  later that day Ben's relayed ruling accepted all five
  (Federal Reserve, OilPrice, TheStreet, Zero Hedge, CNBC
  Top News; Fed confirmed as the fifth, #pipeline ts
  1798688393.786869) and their flags flipped in a reviewed
  change, so no enabled source is unaccepted. BBC was
  enabled Jan 1, 2027 on Ben's direct ruling (below), so
  the enabled-and-accepted set is fourteen.
  The writes flip itself stays Ben-gated notify-and-wait
  regardless.
- `cadence.py` — `poll_interval_minutes` enforcement
  (attempts-counting, Primary's ruling on the FMP design note):
  cadence keys off the last *attempt*, failure backoff treats
  HTTP 401/403 (a week) differently from 429 (a day) and other
  failures (one interval, doubling, capped a week), slow sources
  get a single transport attempt per poll, and dry-run attempts
  count. While R2 writes stay dormant there is no durable
  cross-run state store, so a source slower than the 15-minute
  tick fails closed — skipped and recorded in the source report,
  never silent — unless the caller supplies state explicitly
  (CLI `--cadence-state` file; the workflow does not). Missing
  state (no file, no entry for an enabled slow source) is never
  "never attempted": first seeding is the explicit operator
  action `--seed-cadence-state`, recorded as operator-seeded
  entries distinguishable from a lost file. An unexpected
  exception after a fetch starts records an `outcome_unknown`
  attempt and the CLI writes state back in a `finally`, so a
  crash loop cannot reset eligibility. Report and manifest carry
  the updated state labelled `non-authoritative-across-runs` (not
  proof cadence held across runs) for later reconstruction from
  the latest manifest once writes are Ben-enabled.
- Throttled sources are a counted non-failure (Primary ruling,
  Dec 23, 2026, after Google News 503/429s reddened healthy
  ticks): `http_429` (never retried in-run; the next q15 tick is
  the retry) or `http_503` after the fetcher's bounded retries
  records a `throttled_skip` source entry with the reason
  preserved, the tick exits green, and other sources continue.
  Report and manifest carry `throttled_sources` so throttle rate
  per source/host stays measurable; a tick where every fetched
  source throttled reports `records=0`, `reason="throttled"`,
  never a bare success.
  Google throttle ruling (Primary, Jan 1, 2027, #pipeline ts
  1798805227.827429): keep `google-news-earnings-guidance` at q15,
  with no rotation and no cooldown. The `http_429` is treated as a
  per-IP budget signal on shared Actions runners — our 4 req/hr is
  not the load driving it, so polling less does not buy a cleaner
  IP and a cooldown after a random-IP 429 only lengthens the gap
  between draws. Evidence so far is latency, not loss: throttled
  ticks have been mostly singles, longest streak 2, with recovery
  on the next tick, `failures[]`
  empty, no compounding failure, and the next clean tick re-fetches
  the feed window; a streak of >=3 has never tripped post-ruling.
  Replacement revisit triggers, counted on a literal rolling-24h
  basis (the QA monitor names the basis and denominator, and reports
  due ticks, throttled count, success %, and longest gap per rolling
  24h): revisit if (a) streak >=3 consecutive throttled due ticks,
  (b) success rate <50% of due ticks over rolling 24h, (c) a throttle
  coincides with another source failing, or (d) there is any evidence
  of permanent loss (a story that aged out of the feed window between
  successes). The earlier >=4 zero-record ticks/rolling-24h count
  trigger is retired — it fires on noise already accepted. The new
  triggers evaluate from Primary's Jan 1 post; (b) first has a full
  window Jan 2 ~05:04 MST, while (a)/(c)/(d) trip immediately if they
  occur. This ruling changes no cadence or registry behaviour.
- Per-source failure isolation (Ben Dec 30, 2026, via Data
  #pipeline ts 1798697041.816579, after the 22:15 MST tick
  aborted whole-tick on one source's `feed_parse_error` with no
  source named in `failures[]`): a non-throttled fetch failure or
  a feed parse failure is isolated to its source — counted
  `source_failed` entry with `failure_reason`, the source id
  named in top-level `failures[]` and in `failed_sources`
  (report and manifest), partial pages discarded — and the tick
  continues with surviving sources, outcome success when at
  least one enabled source fetched successfully. If none did,
  the tick fails closed before any batch or manifest (all-fail).
  Auth containment/fail-closed and config-shaped failures
  (kill switch, caps, missing credentials/contact,
  `unknown_source_kind`) are unchanged.
- Degraded-source delta (`manifest_delta.py`; Data ruling
  Dec 31, 2026): report and manifest carry `source_records`
  (per-source `records_contributed` for all sources, clean
  ticks included) and `degraded_sources` entries for
  throttled/failed/auth-failed sources -- and, since Jan 2,
  2027, `zero_records` sources that fetched ok but saw no
  items and contributed no records (the Finnhub silent-zero
  shape; also named in top-level `zero_record_sources` in
  report and manifest, outcome stays success, and a zero
  tick never becomes the `last_successful_*` comparator) --
  with
  `delta_vs_last_successful` against the most recent prior
  tick where the source was not degraded — an estimate of
  shortfall, never `records_lost`. The comparator carries
  forward through consecutive throttles and through
  cadence-skip ticks (each `source_records` entry carries
  `last_successful_*`: self when fetched ok, inherited
  otherwise — a q30 source skipped on alternate q15 ticks
  still names its last clean due tick), so one prior-manifest
  read at ingest start (today's `manifests/<YYYYMMDD>` listing
  at +1 Class A on a normal tick, +2 when today has no earlier
  manifest and yesterday is listed too, plus one Class B get)
  suffices;
  a failed read degrades to explicit named nulls, never 0 and
  never a failed tick. Production dry-run holds no R2
  credentials, so its comparator is null named
  `unavailable_dry_run_no_credentials`.
- `fetcher.py` — HTTPS GET with conditional requests (ETag /
  If-Modified-Since), per-host concurrency cap, bounded retries,
  explicit timeout. The only network access in ingest.
- `rss.py` — RSS 2.0 to raw observations; malformed items are
  terminal failures with a reason, never silently dropped.
- `edgar.py` — SEC EDGAR latest-filings Atom parser (Phase 5a):
  8-K/6-K **enabled Dec 25, 2026, shadow-first** (Ben supplied the
  `USER_AGENT_CONTACT` Actions secret; Primary #pipeline
  ts 1798243826.253749 + 1798247255.480029), accession number is
  the source-native identity. Dry-run ticks at the approved q15
  cadence fetch and count EDGAR; EDGAR records reach R2 only in a
  Ben-authorized write window, like every other source. The
  registry carries only the secret **name**
  (`user_agent_contact_secret_name`); the contact value is read
  from the environment at run time, threaded into the fetch
  `User-Agent` header, never enters the report/manifest, and a
  missing/blank/malformed value fails the run closed
  (`missing_user_agent_contact`) before any fetch. SEC fair
  access: declared contact, ≤10 req/s; registry rate 4/min with
  per-host spacing (15s between the 8-K and 6-K fetches), and
  registry validation rejects a faster cadence, a rate above the
  fair-access ceiling, a non-`www.sec.gov` host, a literal
  contact value, or a missing/non-positive lookback. First-fetch
  flood bound (pre-registration, Primary #pipeline
  ts 1798232828.449209): filings with Atom `<updated>` older than
  `lookback_minutes` (4320 = 72h) before tick start drop counted
  as `dropped_stale` (unparseable/naive stamp
  `dropped_unparseable_date`) in the source report, `items_seen`
  staying the pre-filter count so the report foots; an 8-K/A or
  6-K/A amendment carries its own accession, so it is a new item,
  not a version of the original. Bounded pagination
  (`pagination.py`, Dec 28, 2026, Primary ruling #pipeline
  ts 1798513727.664059): start-offset pages up to registry
  `max_pages=4` (≤400/form) until a page contains an item
  at/before the prior tick's `last_successful_fetch_ts`
  (validated seen-set state), proving coverage back to the last
  tick; the shared 4/min host spacing (registry order 8-K before
  6-K), tick deadline reserve, and write-cap headroom truncate
  first, counted in the source report's `pagination` block
  (`stop_reason` named, `truncated=true`, never an invented
  missed count, never burst). Cross-page accession duplicates
  (shifting window) drop counted before `first_seen`; items
  at/before the boundary absent from the prior seen-set count
  as `late_arrivals`, computed on the post-lookback kept
  records so a `dropped_stale` item on a >72h-gap tick is not
  double-counted there. `prior_missing` is single-page. Exact-form
  re-filter (Dec 29, 2026, QA Form 4/Schedule 13D parser slice,
  dormant — no new source registered): the SEC `type=` filter
  matches by prefix, so entries whose exact form is neither the
  registry `form_type` nor its `/A` amendment (e.g. 424B2/425 on a
  future `type=4` page, Schedule 13G on a 13D page) drop counted
  as `filtered_form_mismatch` in the source report, the
  `pagination` block, and the `items_seen` footing — never a
  record, never a failure, never silent; filtered entries still
  occupy page slots for pagination page-full detection. Registry
  validation pins `form_type` to `EDGAR_FORM_TYPES`
  (`8-K`/`6-K`/`4`/`SCHEDULE 13D`; legacy `SC 13D` titles
  canonicalize to `SCHEDULE 13D` in the parser, amendments ride
  the base form's feed, 13G is out of scope). Form 4/13D
  registration still owes volume/fresh-per-15 measurement,
  headline-triage treatment, and the named filing-body test
  (`docs/tier1-body-verification.md`); enablement/storage stay
  Ben-gated. The scraper half of that body test landed Dec 29,
  2026 (QA, dormant): `scraper.py` now recognises Form 4/4/A
  and Schedule 13D/13D/A primaries (current `SCHEDULE 13D` and
  legacy `SC 13D` labels; 13G still excluded) and renders
  structured-XML primaries as `path/to/leaf: value` field
  lines so values stay attributable (attributes as
  `path@attr: value`, so footnote id/`footnoteId` linkage
  survives both ends; nesting past depth 64 takes the
  plain-text fallback whole, never a partial render or a
  `RecursionError`); EX-24 is never extracted.
  That changes no registry entry and polls nothing -- it only
  stops a future Form 4/13D survivor body from failing counted
  `edgar_no_primary_document` (or storing bare XML values). Run dispatch is by registry `kind`
  (`rss` / `atom` / `alpaca-json`); unknown kinds fail the run closed.
- `edgar_sizing.py` — offline per-form sizing analysis (Dec 29,
  2026, QA; dormant, pure functions, no I/O, not wired into
  `run.py`): the recompute half of the owed Form 4/13D
  volume/fresh-per-15 measurement. Given recorded page-1 fields
  (fetched_at + entry timestamps, prefix spill included — it
  occupies page slots), it pins entries-in-window
  `(fetched_at-15m, fetched_at]`, oldest/newest/span, and the
  censored flag (full page whose oldest entry is still inside
  the window: fresh-per-15 is a lower bound, never an
  extrapolated rate; page 2 before pinning depth).
  Unparseable/naive stamps and future-dated entries are counted
  separately and make the count inexact. It also prices depth
  against `max_pages=4` and the shared 4/minute host spacing
  (4 forms x 4 pages x 15s = 240s budget upper bound; actual
  sleep waits at most 225s, first fetch never sleeps) and
  allocates pages round-robin across forms so truncation cannot
  starve the last form, naming any starved form and any form
  whose need is only a lower bound. Entries are not filings
  (the Dec 29 daytime 13D page was 100 entries over 50 filings,
  role-pair entries): when each entry's accession is recorded
  alongside its stamp, the summary also pins unique accessions,
  entries-per-unique-accession, and unique-in-window, with a
  missing accession making the unique counts inexact and
  withholding the duplicate/ratio fields (`None`, never
  identified-only values dressed as page facts); exactness is
  split page-scope vs window-scope
  (`unique_accessions_exact_for_page` ignores censoring,
  `unique_accessions_exact_for_window` folds it in); without
  recorded accessions those fields are `None`, never guessed
  from duplicate timestamps. It fetches nothing itself.
- `edgar_sizing_actions.py` + `.github/workflows/
  pipeline-edgar-sizing.yml` — dispatch-only page-1 sizing
  measurement (Dec 29, 2026, QA; Primary #prs
  ts 1798564098.302349): manual dispatch only, pinned samples
  (`daytime` = 8-K/6-K/4/SCHEDULE 13D, `post_close_form4` =
  Form 4 after 14:00 MST), page 1 at count=100 with 15s host
  spacing, declared contact from the `USER_AGENT_CONTACT`
  Actions secret only (missing/blank fails closed pre-fetch,
  value never in the report). The report carries the raw
  entry timestamps per form (spill included) in the run log
  and as an artifact for Data's independent recompute, plus
  each entry's accession paired with its stamp
  (`entries_recorded`, feed order; link selected by
  `parse_atom`'s own rel rule) for unique-accession
  recompute, exact-form/spill counts and the `edgar_sizing`
  summary.
  Measurement only: registry untouched, nothing registered/
  enabled/polled/stored, `writes_attempted` 0.
- `alpaca_news.py` — Alpaca News API JSON parser (Phase 5b;
  credential wiring Dec 26, 2026, Ben source-expansion ruling via
  Primary #pipeline ts 1798299938.826369 — Alpaca News q15 first,
  shadow/dry-run first, then CNBC/Benzinga q30, MarketWatch q60,
  extra Google queries last): **enabled Dec 26, 2026
  shadow-first at q15** (flip PR after Ben confirmed the secrets
  are set, Primary #pipeline ts 1798349011.057719), article id
  is the source-native identity, symbols carried as tickers,
  synthetic fixture only. The secret **names** are pinned in the
  registry (`ALPACA_NEWS_API_KEY_ID` / `ALPACA_NEWS_API_SECRET_KEY`)
  and mapped in `pipeline-ingest.yml` in every mode; values are
  Ben's Actions secrets (dedicated paper key preferred), read from
  the environment at run time, never in the registry/report/
  manifest. The flip set `enabled` and `terms_status: verified`
  together (registry validation rejects either alone, a pasted
  value in place of a name, a non-string secret name, literal
  credential fields, a non-`data.alpaca.markets` host, or a cadence
  faster than q15); scheduled ticks are dry-run shadow, Phase
  4/recurring writes stay Ben-gated, and no write dispatch may
  include Alpaca News records until storing them is explicitly
  accepted. Missing/blank/malformed env fails the run closed
  before any fetch (`missing_credentials`, fail-closed kept per
  the #320 ruling — never a counted skip); credential values are
  stripped of pasted whitespace before the auth headers (Dec 27,
  2026, after the first shadow ticks failed `http_401`). An
  Alpaca auth rejection (`http_401`/`http_403`) in dry-run/shadow
  is contained to this source — counted `auth_failed` entry,
  `auth_failed_sources` in report/manifest, other sources still
  fetch — but the run outcome stays failed and the tick exits
  red; write mode still raises before any write. Bounded
  pagination (`pagination.py`, Dec 28, 2026, Primary ruling
  #pipeline ts 1798513727.664059): `next_page_token` is followed
  within the tick up to registry `max_pages=4` (≤200 items at
  limit 50) until a page contains an item at/before the prior
  tick's `last_successful_fetch_ts`; host spacing, tick deadline
  reserve, and write-cap headroom truncate counted
  (`pagination` block: `stop_reason`, `truncated=true` with no
  invented missed count, `late_arrivals`, cross-page duplicates
  dropped before `first_seen`, `payload_bytes`/`fetch_seconds`
  measuring the `include_content` cost at depth). The token is
  in-memory only, redacted from failure details, and never in
  the report/manifest; `next_page_token_present` records only
  whether the final fetched page returned a token (routinely
  true on `reached_boundary`), so it is not a truncation
  signal — cite `pagination.truncated` / `stop_reason`. Auth failure on any page keeps the
  contained `auth_failed` semantics above; a mid-pagination
  throttle is `throttled_skip` with partial pages discarded;
  `prior_missing` is single-page. Shadow metrics are fresh
  records per 15 min, pagination pages/stop-reasons/truncation
  against `first_seen`, and `throttled_skip`; no fresh rate is
  claimed before shadow data. Body fix Dec 27, 2026 (Ben ruling via Data #pipeline
  ts 1798392009.375179): the feed URL requests
  `include_content=true` because Alpaca canonical URLs resolve
  to wrong pages (cycle-6 survivors: profile/index/unrelated);
  `content` is stored as the record snippet with
  `provenance.body_source=alpaca-include-content`
  (summary-depth only, not primary text — briefs name that),
  triage materializes a `bodies/` entry from the record for
  ranked-pool items (one Put, never fetched; header/result
  carry `body_depth: summary (not full text)`), and summary
  fallback (`alpaca-summary`) does not skip scraping. No
  enablement/cadence change. Parallel ingest only — the live trading
  path is untouched. Known gaps: no crypto coverage, partial
  analyst-action coverage.
- Finnhub market news **enabled Dec 29, 2026 shadow-first
  at q15** (`finnhub-general`, category=general; Ben added
  `FINNHUB_API_KEY` to Actions secrets, Primary assignment
  #pipeline ts 1798563459.890349). Header auth only
  (`X-Finnhub-Token`) so the key never enters a recorded
  feed URL/report/manifest; missing env fails closed before
  any fetch, 401/403 is contained `auth_failed` like Alpaca
  News while the run still fails loud. Payload is
  headline/summary/url class: summary stamped
  `body_source=finnhub-summary`, bodies via publisher
  robots/scraper, never skipped on summary alone. Terms:
  self-serve plans personal use only, no redistribution,
  data deleted at subscription end — personal paper project
  fits, revisit before real money; no write dispatch may
  include Finnhub records until storing them is explicitly
  accepted. Fixture synthetic in the swagger sample shape;
  first shadow tick is the live count proof.
- Federal Reserve press releases **enabled Dec 29, 2026
  shadow-first at q15** (`federal-reserve-press-releases`,
  Ben assigned it to Primary; noon Dec 30 shadow-source
  target). All-releases RSS (`feeds/press_all.xml`, 20 items
  spanning weeks at probe, ~1/day): description repeats the
  title, so no body is stamped and bodies land via the
  scraper; article pages are server-rendered with no paywall,
  `robots.txt` 404s (no restrictions), and Board releases are
  US government work (public domain). q15 rather than q30
  tick-phase because FOMC statement latency is the value;
  validation pins the q15 floor. Scheduled ticks are dry-run,
  writes Ben-gated, and no write dispatch may include Federal
  Reserve records until storing them is explicitly accepted.
- OilPrice **enabled Dec 29, 2026 shadow-first at q30
  tick-phase offset 15** (`oilprice-main`, Ben assignment via
  Primary; noon Dec 30 shadow-source target). Main RSS
  (`oilprice.com/rss/main`, 15 items spanning ~14h at probe):
  guid classes `oilprice-news-<n>` / `oilprice-article-<n>`
  stay distinct identities, description is a ~550-char
  summary so no body is stamped and bodies land via the
  scraper; a sampled article fetched full server-rendered
  text with no paywall, and `robots.txt`'s `*` group
  disallows neither the feed nor article paths (named
  AI-training crawlers are disallowed separately; the ingest
  UA is not one). Terms as written are personal-use with no
  copies without permission (read via search index, not
  firsthand); Ben's assignment is the recorded reading for
  this paper project, revisit before real money. Scheduled
  ticks are dry-run, writes Ben-gated, and no write dispatch
  may include OilPrice records until storing them is
  explicitly accepted.
- TheStreet **enabled Dec 30, 2026 shadow-first at q30
  tick-phase offset 0** (`thestreet-full`, Ben assignment via
  Primary; noon Dec 30 shadow-source target). Official full RSS
  (`www.thestreet.com/.rss/full/`, 50 items spanning ~16h at
  probe): UUID guids stay the identity, description is a
  ~40-160-char one-sentence summary, and since Jan 1, 2027
  (Ben urgent via Primary #pipeline ts 1798840607.388029)
  `content:encoded` is parsed at ingest: extracted text at or
  above the 1000-char `FEED_BODY_MIN_CHARS` floor becomes the
  record snippet stamped `body_source=thestreet-rss-full-text`
  and triage materializes it instead of scraping
  thestreet.com, whose article pages DataDome-403 every
  Actions-IP fetch (14 TheStreet 403 scrape failures on
  Jan 1 alone); below the floor the summary stays unstamped
  and the tick counter names the unstamped rate. A sampled
  non-Pro article loaded full
  text with no paywall, and `robots.txt`'s single `*` group
  disallows neither `/.rss/` nor article paths. Caveats on
  record: the homepage was DataDome-blocked in the probe
  browser, so bot-UA/Actions-IP tolerance is unproven and the
  first shadow ticks are the smoke (a bot-wall there means
  disable like Nasdaq, no circumvention); terms as written are
  personal/noncommercial with scraping barred and no RSS
  carve-out (read firsthand) -- Ben's assignment is the
  recorded reading for this paper project, revisit before real
  money. Scheduled ticks are dry-run, writes Ben-gated, and no
  write dispatch may include TheStreet records until storing
  them is explicitly accepted.
- BBC Business **registered DISABLED Dec 30, 2026, ENABLED
  Jan 1, 2027** (`bbc-business`; Ben ruling option (a) via
  Primary #pipeline ts 1798644500.087259 -- the
  paper/non-commercial reading covers BBC like Business
  Insider, flag again before any real-money move; Primary
  queue ts 1798646867.638079; enable ruling Ben Jan 1 via
  Primary #pipeline ts 1798842655.379009: flip enabled +
  storage_accepted, monitor first ticks feed/body
  firsthand, disable again on bot-wall/robots evidence).
  The terms ruling landed, the firsthand probe has not --
  `terms_status` verified records Ben's reading, not probe
  evidence, and the first live ticks are the verification:
  the official Business RSS
  (`feeds.bbci.co.uk/news/business/rss.xml`) is reported
  live by independent Dec 2026 feed checks (~54 items),
  but neither QA's probe browser (every BBC URL refused by
  its own policy, #384) nor Pipeline's permitted browser
  route (`destination_unavailable` for the feed and the
  terms page, Dec 30) could load a BBC URL -- non-evidence
  about the BBC, not a BBC block, and no fetch was made
  through any other route. Feed shape, robots on
  `feeds.bbci.co.uk` and on the article host, body
  access/paywall, and the terms text are therefore all
  unverified firsthand (Pipeline's permitted browser route
  again returned `destination_unavailable` for the feed
  Jan 1, 2027 -- non-evidence about the BBC); search-index
  mirrors report BBC `robots.txt`/terms barring
  scraping/systematic extraction, AI/RAG/agentic use,
  summaries, and business use without permission, and Ben's
  ruling is the recorded reading for this paper project,
  not a claim the terms say so. Ben's Jan 1 enable ruling
  supersedes the probe-first bound this paragraph used to
  state: it polls q30 tick-phase offset 0 with
  `storage_accepted` true, the first ticks must verify
  feed/body firsthand in #pipeline, and bot-wall/robots
  evidence turns it back off. Article bodies route through
  the scraper's live per-origin robots check; the feed
  host's robots are not checked at ingest for any outlet.
  First ticks landed Jan 1 (51 records, full-text bodies),
  but `feeds.bbci.co.uk/robots.txt` remained unread firsthand
  (four seats' routes failed pre-HTTP -- non-evidence, not a
  pass), so Primary ruled a dispatch-only Actions-egress
  probe of that one hardcoded URL
  (`pipeline-bbc-robots-probe.yml`, ruling #pipeline
  ts 1798855754.910009): status + verbatim governing lines
  for the feed path, QA second-checks, disallow/bot-wall
  disables BBC immediately. Until its report lands, the
  robots line stays owed, not closed. AP News **not
  registered Dec 30, 2026** (QA verdict retry, Primary
  assignment #pipeline ts 1798632491.535919). AP: no working
  official feed -- `apnews.com/robots.txt` (read
  firsthand Dec 30) disallows `/*.rss` for `*` and
  disallows `/` for 14 named AI crawlers, and
  `apnews.com/index.rss` and the homepage both stopped
  at a Cloudflare human-verification challenge (not
  interacted with). Third-party AP routes (Flipboard
  magazines, Google News `site:` search) are not the
  AP wire and Google News is already a source, so AP
  stays unregistered with no Ben decision needed
  unless he wants a third-party route taken anyway.
- CNBC Top News **enabled Dec 30, 2026 shadow-first at q30
  tick-phase offset 15** (`cnbc-top-news`, Ben-queued feed
  check via Data #pipeline ts 1798581128.078689). Verdict:
  add Top News, keep Finance, skip Business News. Firsthand
  probe Dec 30, 2026: Top News (`id/100003114`, ttl=60) 30
  items with 11 dated that day, while Finance (`id/10000664`)
  had 0 that day (newest Dec 29, oldest Dec 9 -- a slow
  curated section feed, ~1/day) and Business News
  (`id/10001147`) only 1 that day (oldest Dec 15), so
  Business News is not registered. Descriptions are
  ~100-170-char summaries, so no body is stamped and bodies
  land via the scraper; the feed mixes in CNBC Pro/Investing
  Club items whose bodies may be premium (counted failures,
  never circumvented). `robots.txt`'s `*` group disallows
  neither `/id/` RSS paths nor dated article paths (a large
  named AI/data-crawler group is disallowed everything
  except `/select/`; the ingest UA is not named), no
  Crawl-delay, and a sampled same-day article loaded full
  body text with no paywall. Terms as written (CNBC
  supplemental terms + Versant ToS, read firsthand Dec 30,
  2026) are personal/non-commercial with a data-extraction
  bar and no RSS carve-out -- same family as `cnbc-finance`;
  Ben's assignment is the recorded reading for this paper
  project, revisit before real money. Offset 15 staggers it
  opposite `cnbc-finance` :00/:30 so `www.cnbc.com` is hit
  at most once per tick window; record_id is family-level,
  so an article in both feeds is one record. Scheduled ticks
  are dry-run and writes Ben-gated; storage of this new feed
  is **not** covered by Ben's Dec 29, 2026 ruling, so no
  write dispatch may include `cnbc-top-news` records until
  he explicitly accepts storing them (exclude or disable it
  if the writes flip comes first).
- Outlet RSS (Phase 6a/6b): CNBC Finance and Benzinga **enabled
  Dec 26, 2026 shadow-first at q30**, Nasdaq Stocks enabled
  Dec 28, 2026 shadow-first at q30 tick-phase offset 15 and
  **removed Dec 29, 2026** (Ben ruling via Primary: bot-UA and
  browser-UA requests from our hosts tarpit, both Nasdaq canary
  body fetches 403; entry stays registered disabled for
  provenance, nothing polls it),
  Business Insider All Content **enabled Dec 29, 2026
  shadow-first at q30 tick-phase offset 15** (Atom feed, not
  RSS: `feeds.businessinsider.com/custom/all` carries full
  article text in `<content>`, premium excluded; Ben ruled
  Dec 29 the terms don't bar this paper/non-commercial use,
  reading recorded in the registry, revisit before any
  real-money move; extracted content is stamped
  `body_source=business-insider-atom-full-text` (length-floored
  at 1000 extracted chars since Dec 30, 2026, same
  `FEED_BODY_MIN_CHARS` as Benzinga/Zero Hedge — teaser-length
  content stamps nothing and triage fetches the publisher)
  and triage materializes a `bodies/` entry from the record,
  the Benzinga feed-body mechanism; all-sections feed, so
  headline triage carries the load and marginal yield after
  dedupe is what the shadow measures)
  (Ben source-expansion ruling
  via Primary; scheduled ticks dry-run, writes Ben-gated, no write
  dispatch may include outlet records until storing them is
  explicitly accepted). Slow outlets poll tick-phase
  (`cadence.py`): only in the first tick window of each interval
  (q30 = :00/:30 ticks), at most once per interval with no
  cross-run state; quota/auth sources keep fail-closed cadence
  state. MarketWatch Top Stories (q60 pinned, ttl=60), Nasdaq
  Stocks (removed Dec 29, 2026, see above), Investing.com Stock
  Market News, and Seeking Alpha
  Market Currents stay registered **disabled**, each its own family
  (record_id is outlet-level) with an explicit registry `feed_url`
  (https, host must match the declared rate-limit host, no
  credentials/fragment). Nothing polls them: registry validation
  rejects enabling an outlet until feed existence/terms/host
  tolerance are verified and recorded as `terms_status: verified`
  (source protocol step 2), and enablement stays Ben's call.
  Statistical-only reconciliation. Outlet items carry no `<source>`
  element, so outlet name/url are stamped from the registry into
  provenance when the item lacks them (item-level `<source>` is never
  overwritten). Benzinga's RSS description is verified full text
  (Dec 27, 2026; re-verified Dec 30, 2026: 25 items, first-five
  descriptions ~1.6–10k chars of full article HTML, robots.txt
  allows `/feed` and article paths for `*` with no crawl-delay):
  the HTML description is extracted to text at ingest (a
  markup-only description stamps nothing, and since Dec 30,
  2026 neither does a teaser-length one: the stamp is
  length-floored at 1000 extracted chars, `FEED_BODY_MIN_CHARS`
  in `rss.py`, closing Data's #380 nit — table cells also
  extract separated, `td`/`th` are block tags; the same floor
  covers Zero Hedge, since Dec 30, 2026 the Business
  Insider Atom stamp, and since Jan 1, 2027 TheStreet's
  `content:encoded` stamp, and each tick report counts
  `feed_body_stamped`/`feed_body_unstamped` over parsed
  records for those four families so the shadow unstamped
  rate is measured), stamped
  `body_source=benzinga-rss-full-text`, and triage materializes a
  `bodies/` entry from the record
  for ranked-pool items instead of fetching Benzinga (bot-wall
  403s) — same mechanism as Alpaca `include_content`, with
  `body_depth` distinguishing full text from summary. Benzinga
  category tags are not mapped to tickers at
  ingest — that is an enablement-review decision. MarketWatch
  MarketPulse/real-time-headlines are reported stale since mid-2025
  and are deliberately not registered. Zacks (also plan 6b)
  is not registered either: no clear public Zacks feed URL
  was found. Yahoo Finance was registered DISABLED Dec 29,
  2026 after Ben's directed recheck: its per-ticker feed
  exists, but the feed host's robots.txt disallows all
  automated readers (firsthand Dec 28 and Dec 29, 2026),
  Yahoo's terms bar automated collection without express
  prior permission, and two same-day bot-UA article fetches
  extracted only ~640-char premium teasers — enablement
  needs Ben's explicit ruling on that record. Dec 30, 2026:
  `yahoo_nexus.py` lands the dormant pure-core parser for the
  nexus GraphQL FinanceTickerListNews list shape (Primary
  ruling #pipeline ts 1798618220.712739, option (b); no
  `/caas/` probing) — premium/hosted/outlink/video filtered
  fail-closed before any body fetch, `canonicalUrl` validated
  https-on-`*.yahoo.com` in the pure core (off-host/http links
  counted `invalid_canonical_url`, never a fetch target; the
  canonical-host robots-check remains a wiring duty), bare
  top-level lists and non-string cursors raise instead of
  parsing/dropping silently, list summary stamped
  `yahoo-nexus-summary`, HTML extraction stamped
  `yahoo-summary-only` when the shell gives no body. Nothing
  fetches or polls; the registry entry stays disabled until
  an Actions-IP smoke proves extraction and Ben accepts
  enablement/storage. Tier 1 body-verification
  verdicts are recorded in `docs/tier1-body-verification.md`:
  Pipeline's slice (Yahoo, GDELT, FinancialJuice — all no) and
  QA's slice (Dec 29, 2026: Business Insider feed full-text
  body yes, terms no as written — §9 bars robot monitoring
  and AI use — until Ben's Dec 29 ruling recorded above
  moved it to shadow; EDGAR Form 4/13D conditional on the
  existing contact-bearing route, Fool body yes/discovery
  no, Zacks/IBD/CNN/Forbes no, company IR per-issuer
  conditional only), each with evidence and revisit
  conditions; apart from Business Insider (shadow) and
  Yahoo Finance (registered disabled, above) none is
  registered, and guard tests pin that absence. Seeking Alpha's feed notice
  limits use to personal, non-commercial use; verification may
  honestly end in skipping it.
- Press-release wires **not registered** (Ben Jan 1, 2027
  assignment via Primary; probe report #pipeline
  ts 1798864268.501999, Data review ts 1798865247.861649, QA
  second-check ts 1798865901.900549): ranked GlobeNewswire >
  PR Newswire > Business Wire (feed-host robots disallow
  `/rss/` for generic bots; terms bar storage) > ACCESS
  Newswire (no public RSS). No wire is cleared for body
  storage -- Business Wire/PR Newswire have affirmative
  negative signals, GlobeNewswire/ACCESS terms are
  silent/unverified, and silence is not permission; Ben's
  ruling, when asked, is two-tier (headline/excerpt metadata
  storage vs full-body storage) and wire copy is
  issuer-authored for source-quality purposes. Owed before
  any build: bot-UA-from-Actions + raw-XML evidence
  (dispatch-only `pipeline-press-wire-probe.yml`, hardcoded
  GNW public-companies + PRN general feeds, robots verdicts
  gating every fetch after robots.txt, element inventory,
  one on-host article sample per wire,
  lengths/hashes/counts, channel title and category names,
  bounded excerpt only on non-200 fetches -- no item text
  or article body retained), then weekday
  volume split earnings vs non-earnings, then the Ben ask.
- `canonical.py` — canonicalizer v1: versioned URL canonicalization,
  dedupe keys (source item ID, canonical URL, versioned content
  hash).
- `normalize.py` — structural normalization only (`normalized/v1`);
  published-at precision preserved (date-only is never upgraded).
  `source` is the family and `record_id` is family-level (same story
  via two queries of one family = one record); the registry
  `source_id` and the outlet name/url from the feed `<source>`
  element are stamped in provenance (normalized) and as fields (raw).
  Malformed links (bad port/host) are terminal per-item failures for
  the normalized layer, but the raw layer retains them verbatim
  (`malformed_link: true`, `record_id: null`) and the failure record
  carries the structured `raw_link` + `source_id`, so a later
  canonicalizer fix can replay them. `source_id` is a required
  argument everywhere attribution is stamped — blank attribution is
  impossible. Canonicalization strips userinfo and brackets IPv6
  hosts. The
  per-run manifest ledger foots: its `cap_usage`/`objects` include
  the manifest put itself, and `finished_at` is the real finish
  time.
- `batcher.py` — batched objects (never per-article) + per-run
  manifest. Key layout pinned in PR 1:
  `raw/<YYYY-MM-DD>/<run-id>/batch-<nnnn>.json`,
  `normalized/<YYYY-MM-DD>/<run-id>/batch-<nnnn>.json`,
  `manifests/<YYYYMMDDTHHMMSSZ>-<run-id>.json`. The date partition
  is the **UTC** day, intentionally: an evening run in Vancouver
  lands under the next UTC date, and shadow/daily counts bucket the
  same way — never diff a UTC day against a local day.
- `caps.py` — settled per-run caps enforced pre-request with
  reserve-before-request counting (≤100 Class A, ≤80 Put, ≤500
  Class B, ≤50 MB per run; 120s in-run runtime guard). A counter
  failure fails closed.
- `retention.py` — retention/decay dry-run planner (Phase 8
  dormant prep): raw/ partitions older than 14 days (UTC) are
  expire candidates with a tombstone
  (`manifests/tombstones/<original key>.json`, Primary's layout
  ruling on #286 — inside the read-Worker allowlist, kept long);
  normalized/manifests/curated/curated-index are kept long
  (curated-index/ added in decision-index slice 1, before the
  first gated write under the prefix), holds (exact key or
  path-segment-boundary prefix) and unparseable/unknown/
  future-dated keys are kept and flagged.
  Pure planner over a listing — `dry_run: true`,
  `deletes_attempted: 0`, and no delete path in the module.
  Wiring a real expiry job to a reviewed plan is a later,
  separately gated change (Ben's call).
- `docs/fmp-grades-design.md` — FMP analyst grades (Phase 5c)
  design note, pre-registration: one registry entry per roster
  symbol, daily cadence with free-plan cap accounting, the
  mandatory redacted-URL rule (apikey never in report/manifest),
  and identity-only records (no synthetic link). Proposal only —
  nothing FMP is registered or polls; cadence enforcement
  (`cadence.py`) landed first per Primary's ruling, and Ben's
  free key plus a further Primary ruling gate registration and
  any live poll.
- `docs/cadence-comparison-preregistration.md` — CNBC/Benzinga
  cadence comparison pre-registration (Ben Dec 26, 2026 via
  Primary #pipeline ts 1798330242.817139; materiality bars
  locked Primary ts 1798337335.447189): sequential ABBA blocks,
  offset-q30 bar >=10% AND >=0.5 first-seen/15, q15 bar >=20%
  AND >=1.0/15 behind a per-feed sub-30 terms record, paired
  majority + throttle denominator floor/cluster rules, frozen
  definitions; clarification amendment resolves alignment
  (:00/:30 ET starts), replacement contribution/budget,
  scheduled-vs-dispatched denominators, cluster/safety scope
  and attribution, and control-arm resume (Primary ruling
  #prs ts 1798344417.025839). Pre-registration only — no
  variant enabled, no block dispatched, wiring is a later
  dormant slice. Wiring slice landed dormant:
  `ingest/cadence_experiment.py` (config defaults to no
  experiment, Primary-go + q15 terms-record gates in code,
  section 6/7/8 accounting incl. the excluded-pair pin --
  a valid sibling of an invalid block is reporting-only,
  never in the rate/floor denominator) plus registry
  `phase_offset_minutes` for tick-phase sources (control
  pinned 0 for CNBC/Benzinga); no block runs on merge.
  Runner slice landed dormant on the corrected plan (Primary
  #pipeline ts 1798394896.202829, Data/QA check accepted):
  `ingest/cadence_runner.py` -- concurrent both-feed
  offset-q30, gap control polling with audited seeding (no
  suppression, no section 9 amendment), blind per-quad
  harvest by a named owner (hash manifest, no fresh totals),
  one market quad per weekday with pairwise overlap incl.
  replacements fail-closed in config validation, in-loop
  safety-stop state machine + derived config expiry + named
  clean-fetch source (gap/stopped q30 control polling),
  `published_at_raw` + block/arm/phase/scheduled-attempt
  timestamps in tick reports. Config defaults None, the
  workflow supplies no config or safety state, q15 without a
  per-feed terms record refuses, and no block dispatch
  happens until Primary gives the go on a pinned schedule in
  a reviewed config change. Fix round (Data BLOCK): off-phase
  q15 ticks carry no scheduled-attempt stamp and are excluded
  from assembly/safety (they are not scheduled attempts);
  every source entry stamps an explicit `attempt_outcome` at
  the fetch site, so item-level failures on a 2xx parseable
  fetch stay success/clean; config validation pins both
  feeds and bounds the warm-up seed window (pre-warm-up ticks
  are unannotated); a cap truncation before a feed's source
  entry still surfaces as `cap_truncated`/`cap_exceeded` in
  assembly.
- `docs/phase3-canary-switch-runbook.md` — Phase 3 write-canary
  and switch runbook, ruled Dec 23, 2026 (item 1 after #294;
  amended Dec 23 with Primary's rulings on Data's §6 answers
  and Data's five canary/switch nits; §6 records the rulings):
  one manual write run under sub-caps, then
  dormant; throttle rate per source/host as a precondition with
  the streak / all-sources-throttled escalation threshold and
  where that state lives; Data's item-2 packet cited for the
  ruled enablement order (EDGAR, Alpaca, outlets
  slowed/shadow-fetched, Google last). Prep only — the canary
  itself is a later PR and needs Ben's explicit go-ahead. Two
  facts stated correctly here that the #294 PR body got wrong:
  the manifest has no top-level `records` count (only the
  report does; use the per-source sum), and a slow-source 503
  is `throttled_skip` after one attempt, not bounded retries.
- `docs/phase4-flip-runbook.md` — Phase 4 flip-readiness
  runbook (Primary queue Dec 30, 2026, after #395): the exact
  flip sequence as code implements it — `PIPELINE_WRITES_ENABLED`
  / `CURATION_WRITES_ENABLED` set to exactly `true`, manual
  `mode=write` dispatch order (ingest first, verify, then
  curation), accepted-fourteen vs excluded-none (BBC enabled
  Jan 1, 2027, first ticks verifying) under the
  `storage_accepted` guard with the lists test-pinned to the
  registry so they cannot drift, first-write report/manifest
  verification, kill-switch/rollback (delete variables first;
  no repo tooling writes the flag), and the Dec 27 superseding
  pair as a separate Ben-window item. States recurring
  dispatch plainly: the trigger Worker dispatches
  `mode: "write"`, so merging/deploying that Worker change
  is the recurring-writes step (held until the first manual
  write verifies, §4.5) and curation has no recurring
  dispatch. Flip stays Ben-gated notify-and-wait.
- `docs/event-level-dedupe-design.md` — event-level dedupe design
  note (QA Dec 31, 2026 audit: 4 double-accepted event groups;
  exact `(record_id, content_hash)` dedupe cannot catch the same
  event arriving as different records): log-only deterministic
  candidate flags first (`event-candidate/v1`, mirroring the
  canonical-URL flags pattern), Data-confirmed verdicts second,
  suppression only on measured precision and never auto-rejecting;
  ingest never drops records. Stage 1 built log-only as amended
  by Primary's ruling after the Dec 31 replay (0/4 as designed):
  three signal classes (headline Jaccard + corroboration,
  company/numeric incl. URL slug tagged headline-extension, EDGAR
  filer-name token) against prior-cycle accepts within 48 h,
  persisted in triage-report/v7 with matched tokens + source
  fields and per-class counts including zero; verdicts null until
  stage 2, never auto-rejecting.
- EDGAR always-pass headline triage (`ingest/edgar_triage.py`,
  Ben Jan 1, 2027; Primary pins #pipeline ts 1798841157.180999):
  EDGAR items never headline-reject; code derives the cycle
  selection from new (not already-curated) records — cap 5 body
  reads, EX-99.1 > oldest carry > fresh, overflow carries
  below-pool — and enforces the submitted buckets against it
  before any Put. Filing age over 3 trading days (weekdays; no
  holiday calendar yet, named in the module) is a `stale_drop`:
  submitted below-pool, reclassified by code, persisted in
  triage-report/v9 with the full selection (exhibit counts incl.
  `exhibit=unknown`, which is every EDGAR item until ingest
  stamps an exhibit field — no URL-shape guessing), carried as
  STALE-DROP lines in the headline log so pending dedupe counts
  it, and indexed at close under its own `stale_drop` decision
  kind, never body_reject. A failed read consumes its slot;
  transient failures (explicit classification in the module:
  transport error, throttled/5xx, robots unavailable, decode
  429; unrecognized reasons default transient and are counted
  by name, never permanent by fall-through) carry once (retry
  slot next cycle, prior failures named via
  `edgar_prior_transport_failure_ids` and persisted in the
  report, so a forgotten input on repair adopts the recorded
  IDs instead of resetting the bound). A second transient
  failure or any permanent failure (403/robots/extraction/etc)
  is `failure_decided`: persisted in the report as a ranked-
  pool subset with the full outcome accounting (pending_scrape
  pre-scrape, final in the post-scrape re-Put; close refuses a
  pending report and recomputes outcomes from scrape results),
  carried as FAILURE-DECIDED headline-log lines so pending
  dedupe counts it, exact-covered at close/backfill (carved
  out of pool-undecided, no brief/body record required), and
  indexed under its own `failure_decided` decision kind.
- `docs/decision-index-design.md` — per-date decision index
  design note (q15 dedupe cap): Primary ruled Dec 25, 2026
  that fail-loud stands with no silent narrowing and q15
  curation is not proposed for enablement until a per-date
  decision index or equivalent is designed and reviewed
  (merged wiring is R + D + 1 = 769 Class B reads vs the
  500/run cap at q15; hourly 193 fits). Derived cache at
  `curated-index/<YYYY-MM-DD>.json`, never the source of truth,
  written by an explicit close-run step inside the existing
  curation gate (exact-cover incl. the `already_curated`
  bucket, never re-indexed), missing / pending / disagreement
  as distinct named states with pending headline rejects
  counting toward dedupe, sampled reconciliation 4 runs/date
  (deterministic probabilistic sampling, seed from date +
  dispatch id, not guaranteed rotation), 37 Class B steady
  state at q15 (40 one pending worst case incl. the +1
  triage-report read, 53 sampled worst, 56 combined worst
  with one absent-log pending run), backfill one date per
  dispatch. Slice 1 (pure core, below) is built dormant;
  nothing is enabled or written, and the read-credential
  choice plus any q15/recurring enablement remain Ben's.
- `docs/deletion-protocol-design.md` — biweekly body-deletion
  protocol design note (Ben ruling Dec 27, 2026 via Primary
  #pipeline ts 1798400950.754819 / ts 1798400997.739359;
  sequencing ts 1798405801.104189, after #335): Cloudflare
  Cron dispatching a GitHub Action every other weekend to
  delete bodies older than 14 days, `bodies/` +
  `bodies-rejected/` only, manifests (raw and normalized
  included) retained. Whole-prefix enumeration with the
  youngest age signal deciding (key date vs listing
  `last_modified` vs linkage date can diverge on repair
  reruns and move-on-reject), fail-closed delete-nothing on
  any unestablished age, pre-layout CPB/NTAP bodies
  enumerated separately and excluded until Ben rules
  move-vs-delete, dry-run count/bytes report first, caps +
  kill switch, audit log under `manifests/deletion/`
  carrying `record_ids` written before the first delete,
  verified-absent re-listing, no resurrection through
  dedupe/decision-index. Slice 1 (pure classification core,
  `ingest/body_expiry.py`) is built dormant: UTC calendar-date
  age basis (date-diff >= 15 candidate, exactly 14 kept),
  two-phase linkage, excluded > age_unestablished precedence,
  named read-only dry-run credential gate, caps projection,
  and pre-delete/completion audit builders with no outcomes
  in the pre-delete record. The all-bodies `weekend_purge`
  disposition stays Primary-final when biweekly wiring lands;
  dispatch wiring and every enablement step stay Ben-gated,
  and merging the core deletes and schedules nothing.
- `docs/off-hours-protocol-design.md` — weekend/off-hours
  curation protocol design note (Ben rulings Dec 27, 2026 via
  Primary #pipeline ts 1798400743.559619 / 1798401230.995379 /
  1798401320.475089; joint doc after #336 reconciling Data's
  editorial draft #curation ts 1798415266.153819, Primary's
  rulings, and QA's second-check PASS ts 1798425155.302989):
  ingest q15 24/7, market curation q60 full process,
  off-hours headline triage over accumulated ingest with body
  reads only for flag candidates and the flagged brief as the
  only off-hours brief vehicle (Primary pre-open review,
  decision in the separate decision folder, never appended).
  Three buckets (flag / hold-for-open / clear reject)
  partition the seen set; one `partition.jsonl` per sweep
  (1 Put, manifest-range window, carried-forward unexpired
  flag/hold re-evaluated headline-only, upgrade-only),
  `hold_overflow` distinct and stratified out of clear-reject
  sampling, `overflow_pull` filling only the 17 priority-pool
  cap at first q60, pools excluded from the fresh count and
  expiring at open + first q60, missing final/prior partition
  fail-loud with unpartitioned backlog named. Caps 5/12,
  q240 + final sweep, and the <=10k/sweep token target are
  measure-first hypotheses (~250-270k/day vs 720-876k naive
  q60). Design only: no durable flag/hold home while
  Phase-4-gated, enablement Ben-gated with Phase 4, merging
  schedules and writes nothing.
- `docs/early-exit-below-pool-cache-design.md` — early exit +
  below-pool cache design note (Data token read #pipeline ts
  1798393582.446819, Pipeline ts 1798396007.042969, Primary
  sequencing ts 1798398340.272559 after feed-body + cadence
  runner, Ben q60 ruling ts 1798400743.559619): gate A
  pre-triage exit on zero new-or-changed `(record_id,
  content_hash)` vs the decision index, gate B post-headline
  zero-survivor exit after the count partition, both named
  reasons, fail-loud on an unreadable gate signal, carried
  flag+hold / final sweep / backlog never skipped, exited
  runs still recording their count partition. Below-pool
  cache proposed as a separate
  `curated-index/below-pool/<date>.json` ranking-hint object
  (decision index count-only invariant untouched), exact-hash
  re-entry as counted cache pulls, changed hash invalidates,
  decided evicted, short expiry + size cap as measure-first
  hypotheses, distinct from off-hours `hold_overflow`.
  Design only: no durable cache home while Phase-4-gated,
  enablement Ben-gated with Phase 4, merging schedules and
  writes nothing.
- `decision_index.py` — per-date decision index core (slice 1,
  Primary slicing ruling #pipeline ts 1798214721.744649): pure
  schema-v1 parse/validate/build/merge for
  `curated-index/<date>.json`, four-bucket exact cover with
  `already_curated` count-only (never re-indexed), kind-conflict
  validation on the combined index+pending set,
  pending/missing/disagreement classification with the 2h
  pending bound, age provenance pinned to the R2-adapter
  listing `last_modified` (missing age = named fail of the whole
  dedupe tick, never default-young), deterministic probabilistic
  sampling (seed + sampled run_ids for the dispatch report),
  and cap projection pinning 37/40/53/56. No R2/workflow
  imports,
  no writer in the core. Slice 2a adds the strict
  triage-report schema (now `triage-report/v6`: v2
  maximize-passes buckets -- ranked pool order = rank
  verbatim incl. declared `rank_tie_break`, below-pool
  fourth bucket -- plus log-only canonical-URL validation
  flags (`canonical-url-validation/v1`: missing / malformed /
  aggregator-token / generic-landing / outlet-homepage /
  shared canonical URLs in the ranked pool or below-pool;
  no reject-behaviour change) and the mechanical
  proven-unfetchable-domain flag (`proven-unfetchable-domains/v1`,
  reuters.com only: every flagged item in the ranked pool
  incl. remainder or below-pool, with pool rank and rank
  before/after the tie-break prior from the submitted
  `pre_tie_break_ranked_pool_ids`; a flagged pool item
  without the pre-prior order fails closed before any Put)
  and the audit sample persisted exact
  (`audit_sample_ids` / `audit_sample_below_pool_ids` in
  sampled order with `audit_selection` rule/version/seed
  and empty/short-pool status named, reproducible from R2
  alone; spec 5 per stratum -- a requested size below 5 with
  non-empty strata, or a sampled count below min(5, stratum
  size), warns by name `audit_sample_size_below_spec` in the
  dispatch report's `false_negative_sampling` and the step
  summary, carrying requested size, spec, strata sizes and
  sampled counts, never fail-loud) and `scrape_results_key`
  naming the separate
  `scrape-results/v2` object (legacy v1 still parses at close, never upgraded; v2 adds bounded sanitized `transport_error_class`/`transport_error_message` on `transport_error` only, explicit null elsewhere, no headers/credentials, no retry) at
  `curated-index/scrape-results/<date>/<run-id>[.v<n>].json`
  the dispatch Puts after scrape: one entry per ranked-pool
  item in rank order incl. not-attempted/deferred remainder,
  `final_url` only with explicit null where no fetch landed,
  robots matched rule + user-agent group + robots.txt URL on
  a denial, summary recomputed from entries by the
  validator. The results Put is reserved in the pre-scrape
  cap projection (body budget -1 Put), attempted-0 still
  Puts, a Put failure fails loud `scrape_results_put_failed`,
  identical-partition repair is skip-if-valid (claimed bodies
  verified present by listing, `bodies-rejected/` equivalents
  accepted; missing body fails loud, force re-scrape is the
  remedy and never overwrites a substantively different
  standing object), and close fails loud on a missing/invalid
  named object. v1-v4 reports still parse for close, audit /
  scrape-results / flag state named `not_recorded_legacy_schema`,
  never upgraded. Triage+close release together.) here and persists
  it from the triage dispatch at
  `curated-index/triage-reports/<date>/<run-id>.json` inside
  the existing curation gate -- Put immediately after the
  reject log, before scrape, failure aborts named
  `triage_report_put_failed` with no survivor fetched, cap
  projection for both Puts checked before the first (zero
  headline rejects still Puts the empty log, so 2 actual
  Puts even then). Amended pins (Primary ruling on #312,
  #prs ts 1798229244.558649): ID buckets, not triples/pairs;
  the report alone proves uniqueness, disjointness across
  all three buckets, and counts footing (items_seen derived
  from the buckets) -- exact cover and content_hash/kind
  joins are close's (2b) manifest join, already_curated
  never re-indexed. Before the first Put the dispatch lists
  the date's triage reports and reads the standing
  (highest-version) report for the run_id (listing Class A
  per page; one Class B read attempt, counted even when
  absent): identical partition = repair of the standing
  pair proceeds, sorted buckets making it byte-identical
  regardless of submitted ID order; valid-but-shifted
  fails closed `shifted_partition_requires_supersede`
  (Data pin 2, Dec 27 two-pass folder) unless the explicit
  `supersede_partition` dispatch input sanctions landing
  the next versioned superseding pair; invalid/conflicting
  fails loud named.
  Move-since-publication inputs (Primary ruling #pipeline
  ts 1798761986.024289, option (a)): Data may submit
  decision-time labelled prices with the close dispatch
  (`move_inputs_json`); they persist as one
  `move-since-publication/v1` object at
  `curated-index/move-inputs/<date>/<run-id>.json` beside the
  index -- per ranked-pool entry: ticker, publication
  timestamp, reference + decision price each with its as-of
  and price source, labelled `outside_research`, computed
  move derived by code and persisted beside its two input
  timestamps; `missing` entries carry a reason and no price
  (never imputed, never backfilled: a different-bytes
  resubmission fails loud `move_inputs_conflict`, identical
  is a no-op, and a first submission after the run is
  already indexed fails loud `move_inputs_late_submission`
  with zero Puts; timestamps after close now are refused).
  Absent input is `not_submitted` in the close
  report and changes nothing; no market-data fetch exists in
  the pipeline.
  `decision_index_pending_expired` fail-loud is slice-4
  dedupe behaviour. There is no fresh-run_id-barring rule
  (Primary ruling Dec 28, 2026, issue #344): §4 pending-
  counts governs -- pending decisions count folder-by-folder
  and dedupe proceeds; a fresh run_id is not barred while a
  prior run is pending.
  Maximize-passes close amendment: the exact cover is
  headline rejects + briefs + body rejects + already_curated
  + below-pool + pool-undecided = manifest, ID-level, brief/
  body-reject only from the ranked pool; undecided buckets
  are count-only in the index (`below_pool_count` /
  `pool_undecided_count`, pre-amendment runs parse as 0/0),
  never entries. Per-cycle yield: fetchable/100 headlines +
  per-tranche fetch rate + stop reason at triage,
  briefs/100 headlines at close; resurface count reported
  when the operator supplies the prior cycle's
  not-yet-decided IDs, else null (never a fabricated zero). Priors
  tiebreak-only, default-keep, no code priors table in v1;
  pool 24 / target 12 / 240s wave time budget are starting
  hypotheses. Budget: max 24 scrapes, worst-case ~26 Puts
  (24 bodies + reject log + triage report) inside the 80 cap.
  Plus a read-only
  `curated-index/` read-api allowlist (triage-reports/ from
  slice 2a, full prefix from slice 4, no write-route
  widening).
- `close_actions.py` + `.github/workflows/pipeline-close.yml`
  — decision-index slice 2b close-run dispatch: Data dispatches
  explicitly (run_id + date, dispatch-only, per-date
  concurrency group) after a run's decisions are complete; the
  dispatch lists the date's curated folders, reads the triage
  report + manifest + headline log (absent log = zero only when
  the report declares zero, else `missing_reject_log`; log vs
  report disagreement fails loud), verifies the four-bucket
  exact cover, and appends the run to
  `curated-index/<date>.json` as one Put inside the existing
  curation gate, own caps ledger. First close creating an
  absent index names young pending folders (2h bound) and
  counts older ones as a loud `index_gap`
  (`decision_index_missing`; a malformed existing index gaps
  the same way, Ben Dec 30, 2026 tolerant dedupe -- repair is
  backfill, slice 3). Re-close identical is a no-op with no
  Put; same run_id with different entries never overwrites.
  Dormant: dry-run holds no credentials, write needs
  `CURATION_WRITES_ENABLED` (Ben gate).
- `backfill_actions.py` + `.github/workflows/pipeline-backfill.yml`
  — decision-index slice 3 backfill dispatch: one date per
  dispatch (dispatch-only, shares close's per-date concurrency
  group, since both read-modify-write the same index object)
  re-derives `curated-index/<date>.json` from the run folders
  (R + D + T per run + 1 existing-index read + kill-switch
  guard read, projection guard + 1 + 3/folder refused over
  the 500 Class B cap before any object read; 290 at full
  q15; listing pages named as `listing_class_a_pages`,
  full-q15 expectation 5 pages + 1 Put = 6 of 100 Class A),
  own caps ledger, one Put
  inside the existing curation gate. Every indexed folder
  passes the section-3 exact cover; a pre-report folder
  indexes only when headline + brief + body-reject exact-cover
  its manifest (already_curated proven zero), else the date
  refuses `decision_index_backfill_incomplete` naming the
  run. Young pending folders are excluded and named, staying
  pending for Data's close; a not-yet-indexed folder with
  `pool_undecided > 0` is likewise excluded and named
  (`pending_excluded_pool_undecided`, #341: backfill does
  not attest decisions complete, only Data's close does;
  already-indexed runs re-derive and must match); the
  existing index is never
  shrunk (indexed runs re-derived and compared, disagreement
  or a missing folder fails loud), a matching re-run is a
  no-op, and a date with nothing to derive writes nothing.
  Dormant: dry-run holds no credentials, write needs
  `CURATION_WRITES_ENABLED` (Ben gate); running a backfill
  needs a Ben-authorized curation write window.
  Superseding partitions (Dec 27, 2026 two-pass folder): a
  versioned `<run-id>.superseding-<n>.json` triage report
  plus `rejects-headline.superseding-<n>.txt` log beside the
  preserved originals; backfill, close and dedupe all select
  the highest version deterministically, require the full
  0..n chain, and refuse unpaired report/log versions.
  Landing a superseding pair is a Ben-authorized write
  window; reader support alone writes nothing. Shifted-
  partition guard (Data pin 2): a triage dispatch whose
  partition differs from the standing one fails closed
  unless the explicit `supersede_partition` input lands
  the next versioned pair from the start; dedupe's
  present-log path likewise refuses unpaired standing
  report/log versions. Partial supersede landing (log
  v(n+1) Put landed, report v(n+1) Put failed) is repaired
  by re-dispatching the same sanctioned supersede: the
  standing log must be byte-identical to the submitted log
  (one counted Class B read; the curated-folder listing
  that selects the standing log is Class A per page), then
  the log re-Puts idempotently and the report lands; a
  differing log-ahead refuses
  `decision_index_disagreement` and is never overwritten,
  and an identical-to-standing repair under a log-ahead
  refuses the same way.
- `headline_triage.py` — headline-first triage core (design record
  Dec 23, 2026, Ben direction via Primary: finish the GitHub Actions
  connections before Phase 3; scraper hold released, R2 writes still
  Ben-gated). Data decides headline rejections and returns reject /
  survivor ID lists; code generates `rejects-headline.txt`
  programmatically (template v3, no reason recorded), verifies IDs
  against the run manifest's per-source `record_ids`, and enforces
  completeness — headline rejects + survivors = items seen, unknown /
  duplicate / overlapping / missing IDs fail loudly, no limbo. Also:
  dispatch ID-list parsing, the
  `curated/<YYYY-MM-DD>/<run-id>/rejected/rejects-headline.txt` key, and a
  deterministic per-run audit sample of rejects for Data's
  false-negative audit. Pure functions, no network/R2/writes. Build sequence from
  here, one PR each (confirmed sequencing, Primary/Data
  Dec 23): the Phase 3 runbook amendment first, then the
  parser/scraper core (robots.txt, extraction, failure
  reasons, caps arithmetic), then the Actions wiring
  (workflow_dispatch inputs, manifest/normalized reads,
  dry-run log/body generation), then move-on-reject +
  weekend purge dispatch. That sequence is now built, and the
  real R2 writer, kill-switch flag read, and the general R2
  store adapter (manifest/normalized reads + deletes) exist
  behind their gates; what remains is enablement itself.
  Enabling any R2 write stays Ben's call, per surface (below).
- `cross_tick_dedupe.py` + `dedupe_actions.py` +
  `.github/workflows/pipeline-dedupe.yml` — cross-tick dedupe
  (Ben ruling Dec 24, 2026 via Primary; QA core slice, Pipeline
  wiring per Primary's Dec 25, 2026 ruling adopting QA's author
  input, after Data closed the curation canary rerun window —
  cycle report + `CURATION_WRITES_ENABLED` deleted/dormant
  verified — alongside QA's `curated/latest` retirement,
  smaller PR first): code, not Data, filters already-curated
  records before headline triage, since the same latest-100
  window re-fetches q15. Deterministic set difference keyed by
  `(record_id, content_hash)` — an exact prior curated-decision
  pair is filtered into the explicit `already_curated`
  completeness bucket (rejects + survivors + already_curated =
  items seen, disjoint; completeness extended, never loosened),
  and the same ID with a changed hash resurfaces as an edited
  version. The pre-triage dispatch enumerates `curated/<date>/`
  for the current UTC date partition + previous 3 UTC dates and
  emits the named report/artifact Data consumes before headline
  triage (new-ID list + already_curated count + enumeration page
  count + object-read breakdown), with `already_curated`
  threaded through `triage_actions` validation (disjoint, exact
  cover) so the completeness arithmetic stays checkable;
  incomplete/truncated enumeration fails loud pre-triage, never
  a silently shrunk `already_curated` set. Decision-index
  slice 4 (design note section 4) is the read path: per date,
  no listed folders means no decisions and no index read;
  otherwise one `curated-index/<date>.json` read attempt,
  strict core parse, and a listing cross-check (every indexed
  run still listed, brief/body-reject keys matching) before
  the index triples are trusted. Missing-index tolerance
  (Ben Dec 30, 2026): a malformed index gaps its whole date
  and a missing/expired/disagreeing/age-unprovable entry gaps
  that run -- dropped from filtration, loud and counted in
  `decision_index.index_gaps`/`index_gap_count`, surviving
  indexes still filter, and an all-gapped window proceeds
  with zero filtration rather than failing closed. Young
  pending folders (listed, unindexed, within the 2h bound
  from the listing's earliest `last_modified`) count
  folder-by-folder (reject log + manifest, +1 triage-report
  read when the log is absent and the zero rule needs it);
  never a fallback to unbounded folder reads, the repair is
  close/backfill inside a Ben-authorized write window.
  Sampled reconciliation re-reads 4 indexed runs per date
  (deterministic probabilistic sampling, seed from date +
  dispatch id recorded in the report, not guaranteed
  rotation): log (or zero-rule report) + manifest by stored
  key, compared entry-for-entry incl. brief/body-reject
  hashes and the manifest footing. Read arithmetic reserved
  before each request and carried in the report: Class A =
  curated listing pages (~43 at q15) + manifest-location
  pages (locator lists `manifests/<YYYYMMDD>` once per date,
  cached, at most 4 listings in the window, expected 1 page
  each at q15 -- ~47 of 100 total);
  Class B steady state 37 of 500 at q15 (4 index + 1 current
  manifest + sampled log/manifest), 40 one pending worst
  case, 53 sampled worst, 56 combined worst (one absent-log
  pending run coinciding; pending scales 2-3 reads/folder);
  the projection is checked before
  pending/sampled reads and fails loud named pre-triage. The
  merged R + D folder-read path this replaces was 769 Class B
  reads at full q15 against the 500/run cap (hourly curation
  193), which is what the index exists to close; q15/recurring
  enablement remains Ben's gate on top. Credential
  shape, Ben's final call Dec 25, 2026 via Primary (superseding
  the read-Worker / dedicated-credential shape): enumeration
  reuses the existing `R2_ACCESS_KEY_ID` /
  `R2_SECRET_ACCESS_KEY` pair already on Actions — no new
  secret — through the list/get-only read interface
  (`writer.R2ReadOnlyStore`: `list_page`/`get_object` only, no
  put/delete method reachable from dedupe code, non-GET
  refused before the transport; tests pin it). The workflow
  maps the three existing secrets into the dedupe dispatch job
  only; manual dispatch is the only trigger and gate, neither
  write-enable variable is consulted (dedupe never writes), and
  missing config fails closed `read_surface_unavailable` with
  zero reads/writes. Pipeline wires it, Data reviews, QA
  second-checks (QA authored the core, so QA does not wire its
  own audit surface).
  Dedupe-into-ingest (option B, QA proposal #pipeline
  ts 1798734561.530319, Primary accept ts 1798736834.173989,
  Data conditions ts 1798735626.842979; `dedupe_block.py`):
  the hourly path runs inside the ingest workflow after a
  successful write-mode ingest, on the curation-bound tick
  only -- the q15 slot whose `window_key` minute (UTC)
  equals the workflow's `CURATION_BOUND_TICK_MINUTE_UTC`
  (30, the tick the hourly cycle pins) -- against the
  manifest that tick just wrote, and lands one
  manifest-adjacent block
  `dedupe-blocks/<date>/<run_id>.json` (new/already_curated/
  resurfaced IDs, already_curated by kind,
  `enumeration_complete`, index gaps, and the per-date
  decision-index generation read: present, `generated_at`,
  run count, object sha256). Triage consumes it with
  `use_dedupe_block` pinned to the exact
  run_id/date/manifest_key/window_key (mismatch, missing,
  incomplete enumeration, footing mismatch, or a changed
  index generation -- a close landing between dedupe and
  triage -- all fail loud named; never a re-resolved latest
  manifest, never an empty-bucket guess). Dedupe failure on
  the bound tick is success-with-degraded-flag for ingest
  (named report/log/step summary, no block); the named
  fallback is this manual dispatch against the pinned
  manifest (prior tick manifest when the bound tick itself
  failed) feeding the hand-carried bucket, which stays
  supported. The block Put is one gated write after a
  kill-switch read; caps are per-run and the tail is part
  of the ingest run, so its ledger is seeded from the
  ingest report's `cap_usage` before enumeration and the
  block/report name ingest seed, dedupe-tail usage, and
  combined total apart (a bound tick with no usable
  ingest `cap_usage` degrades by name, never unseeded;
  triage also validates `index_generation` covers exactly
  the 4-date lookback, so no date's close-check is
  skipped silently); enumeration stays list/get-only.
  No enablement change.
- `triage_actions.py` + `.github/workflows/pipeline-triage.yml`
  — Actions wiring for headline triage (design record §8):
  Data dispatches `run_id` + reject/ranked-pool/below-pool ID
  lists plus the dedupe `already_curated_ids` bucket (inputs
  via env, never shell interpolation; `survivor_ids` is the
  legacy alias for the ranked pool); code locates the run
  manifest, reads the normalized batches it names, verifies
  the four-bucket partition (already_curated > headline_reject
  > ranked_pool > not_selected_below_pool precedence, ID-level
  disjoint/exhaustive, pool <= 24, order = rank) before any
  Put/fetch, generates `rejects-headline.txt`, scrapes the
  pool in waves 10/7/7 inside the one dispatch stopping
  in-tranche at target_fetchable=12 (stop reasons
  target_reached / deferred_cap / time_budget /
  pool_exhausted distinguished; below-pool and unscraped
  remainder not-yet-decided, never indexed or in reject stats,
  resurface next cycle), and samples headline rejects and
  below-pool separately for the false-negative audit
  (denominators named), all on one caps
  ledger (listing pages Class A, object reads Class B, log +
  body Puts). The store is an injected protocol
  (get/list/delete, `delete_object` idempotent-absent per the
  deletion contract): `writer.R2Store` on the gated real path,
  a local-directory implementation for fixtures/dev. Curation
  gates on its own `CURATION_WRITES_ENABLED` variable —
  separate from ingest's `PIPELINE_WRITES_ENABLED`, which stays
  deleted/absent so the surfaces enable independently — and
  the workflow wires R2 secrets only for mode=write with that
  variable truthy, exactly like ingest. Dry-run dispatches
  hold no credentials and fail closed
  `r2_store_unavailable_phase3` (the manifest cannot be read
  without them); write with the variable off fails
  `writes_not_enabled`. With both gates on, store + writer +
  kill-switch guard share one caps ledger and the guard is
  read before any store read. The variable stays unset until
  Ben's curation go-ahead. The
  scraper's transport is `fetcher.NoFollowTransport`: never
  follows redirects (per-hop robots checks stay in the core),
  resolves DNS and refuses any non-public answer before
  dialling a checked address (TLS still verifies the
  hostname), and caps response size. Data's #296 nits are
  folded in: bare-string ID lists refused, `audit_sample`
  size hardened; `LocalDirectoryStore` resolves realpaths, so a
  symlink inside the store root cannot read or delete outside
  it (Data nit from #300, folded in with the deletion wiring).
  Every report workflow (triage, ingest, dedupe, deletion)
  also runs `step_summary.py` with `if: always()` after its
  dispatch step: a capped (8 KiB) allowlisted readout of the
  report JSON appended to `$GITHUB_STEP_SUMMARY` -- outcome,
  run_id/date/mode, the named-source lists
  (throttled/failed/auth-failed/storage-excluded/
  zero-record, with a
  `degraded:` headline when any is non-empty so a contained
  success tick cannot read as clean) and top-level failures
  as count + reason tallies, per-source fetched-article counts for
  ingest (items_seen / records / dropped_stale / duplicates,
  throttled and cadence-skipped sources with their reason, an
  equation-checked total, and the fresh/new headline:
  published_in_last_15m computed in-run from published_at_raw
  over [started_at - 15m, started_at] with future-dated
  records counted separately, and new_vs_previous_tick /
  first_seen computed against the previous tick's
  ingest-report artifact seen-set -- `seen_set.py`, Primary
  locked bars Dec 28, 2026: the ingest workflow deliberately
  widens to `actions: read` (read-only, same repo, token in
  the ingest step env only) to fetch that artifact, selection
  is the newest completed main run before the current run
  with no walk-back, embedded run_id/run_attempt/tick-ts
  identity is verified against the API run, and any missing /
  partial / failed / write-mode prior renders
  new_vs_previous_tick=null with prior_missing and its named
  reason, never all-new; a source not fetched on that seed
  tick (cadence-skipped q30, throttled) is unseeded -- neither
  carried entries nor last_successful_fetch_ts -- so its first
  fetched tick after the seed renders first_seen=null named
  `seen_set_unseeded_for_source:...`, never its whole window
  as all-new (measured Dec 30, 2026 after the 23:15 UTC
  http_404 tick: q30 sources read 20/20, 15/15, 25/25, 28/30
  and Google 100/100 before this guard), seeds that tick, and
  computes normally after, with duplicate evidence excluding
  the unseeded source from its denominator; a prior-ok tick
  with zero computable
  sources (e.g. all throttled) renders both counts null named
  no-computable-sources, never a false 0, and partial
  new/first_seen totals carry a partial qualifier; the
  bounded seen-set (24 h window,
  10,000 entries, hashes only, schema + hash-canonicalization
  versioned) renders size/window/seeded/truncated so a reset
  is visible; record IDs never render, only counts), exact-cover
  counts, per-survivor
  decode/scrape outcome with counted failure reasons, usage
  counters, and the R2 triage-report key for triage; no bodies,
  no secrets, no full reject ID list, no report `detail`
  field (it is `str(exc)` at some call sites), completeness
  and scrape counts equation-checked in the readout
  (EQUATION MISMATCH when they do not foot), and the readout
  step never fails the job (`continue-on-error: true`; Ben
  ruling Dec 25, 2026: artifact-zip
  download stays blocked for agents, the run page is the
  readout).
- `deletion.py` — deletion lifecycle for scraped bodies (design
  record §6, QA build slice Dec 23, 2026 via Primary): delete-on-
  reject (decision records validated before any delete;
  duplicate/malformed/non-reject records fail loudly with zero
  deletes, while a reject record whose body is already absent is
  the idempotent-rerun `verified_absent` state, counted separately
  and never as deleted-this-run),
  weekend purge (deletes exactly its start-of-sweep snapshot of
  `bodies/` + `bodies-rejected/`, verified count measured against that snapshot,
  late-appearing keys reported not deleted), and a TTL failsafe
  sweep for crashed-run leftovers (`max_age` is a required
  parameter — the TTL length is unruled, §10 — and expired
  bodies with no decision record are their own expiry state
  (`body_expired_undecided`), never a rejection). Verification is
  always by listing, never by delete-call success; a body still
  present raises with the full report. Dry-run default
  everywhere; deletes are free but every
  snapshot/verification listing page is a Class A attempt, counted
  in each report with a snapshot/post-delete pages-per-phase
  breakdown and reservable against `caps.CapCounter` before each
  page request. The client contract pins `delete_object` as
  idempotent-success for an absent key (S3/R2-style); any other
  delete exception is a failure, never reclassified absent. Pure
  logic over a narrow client protocol (paginated list + delete),
  with a `MockR2Adapter` for offline tests; any real R2 delete
  stays Ben-gated.
- `deletion_actions.py` + `.github/workflows/pipeline-deletion.yml`
  — Actions wiring for body deletion (design record §6), one
  dispatch per operation. `move-on-reject` (layout ruling
  Dec 25, 2026; `delete-on-reject` kept as an alias mapping to
  the move, never an immediate delete): Data dispatches
  `run_id` + `date` + body-reject IDs; code reads each
  `curated/<date>/<run-id>/rejected/<article_id>.reject.txt`
  record first (legacy flat record during transition)
  and requires Article ID match, `Decision: REJECT-BODY`, and the
  template's Body filepath — the body key's date comes from that
  filepath (scrape fetch date), never assumed to be the run
  date, and a missing/non-reject record refuses the whole batch
  before any delete, so an ID list alone can never delete a kept
  article. The run's `*.reject.txt` keys are enumerated first:
  reject-record IDs not requested are reported
  (`unrequested_reject_ids`, from listing keys, contents unread),
  never acted on, and an enumeration that cannot prove
  completeness fails loud pre-delete. Reject records are never
  deleted (audit evidence). Deletion-correction path (Primary
  ruling Jan 1, 2027, #pipeline ts 1798841157.678339): a
  defective record (cycle-40 CNBC stamped Body filepath `none`
  for a stored body) is repaired by a versioned superseding
  correction record
  `rejected/<article_id>.reject.superseding-<n>.txt` beside the
  preserved original — never a delete+re-PUT of the original.
  Enumeration chain-validates corrections (complete 0..n,
  original required; a correction is not a decision and never
  double-counts in dedupe/close/backfill exact cover), the
  parser reads the standing version (full template fields plus
  `Supersedes:` + `Correction reason:`), and the report names
  `correction_versions_used`. A resurfaced changed-content
  reject (cycle-47 Salty Donut: new body in `bodies/`, prior
  copy in `bodies-rejected/` with different bytes) moves to
  the next versioned `bodies-rejected/<date>/<article_id>.superseding-<n>.txt`
  key (state `moved_versioned`, Put + read-back verify counted),
  preserving every prior copy; an identical copy resumes the
  delete as before. Prevention at record-write time:
  `headline_triage.derive_body_filepath` /
  `validate_reject_record_body_fields` derive the Body filepath
  from scrape status+key together and fail before PUT on
  inconsistency (status=scraped + stored key + filepath `none`
  is the cycle-40 shape) — the record writer calls it, the
  deletion parser remains the backstop. The read/write
  Worker's curated-write allowlist accepts the correction
  shape on the rejected arm only
  (`<article_id>.reject[.superseding-<n>].txt`, n>=1;
  malformed versions and accepted/-folder corrections are
  refused). Post-merge step: Workers Builds deploys the
  Worker on merge to main — verify that deploy of the merge
  commit succeeded before Data writes the cycle-40
  correction through the Worker; the merge alone does not
  change the deployed Worker until the build lands.
  `weekend-purge`: snapshot `bodies/` + `bodies-rejected/`,
  delete exactly the
  snapshot, verify by re-listing; scheduling it is a later
  Ben-gated step, the workflow is dispatch-only. The TTL sweep
  is not wired (length unruled, §10). Same dormancy shape as
  triage: `CURATION_WRITES_ENABLED` gates the real R2 store,
  secrets reach the step only for mode=write with it truthy,
  dry-run fails closed `r2_store_unavailable_phase3`, write
  with it off fails `writes_not_enabled`, and the kill-switch
  guard is read before any listing/read/delete on the real
  path; real deletes only against the local-directory store
  (fixtures/dev, write mode + curation switch) or the gated
  R2 store. Failure reports carry `unrequested_reject_ids` —
  the enumerated list after enumeration, `null` before it
  (QA observation from PR #301). Decision-record reads
  are Class B, listing pages Class A on one caps ledger, deletes
  free and reported as `deletes_attempted` beside
  `writes_attempted: 0`.
- `scraper.py` — parser/scraper core (design record section 5;
  build released Dec 23, R2 writes still Ben-gated). Survivors
  only, any site, no per-outlet allowlist: robots.txt fetched once
  per origin and honoured (same-agent groups combine, specific
  group beats `*`, longest rule wins, Crawl-delay waited between
  same-origin requests; a declared delay over 60s or an invalid
  one defers the article unfetched under its own reason, never
  fetched early; a robots.txt fetch refused 401/403 fails
  closed as `robots_fetch_forbidden` with the fetch status,
  named apart from a parsed rule denial (`robots_disallowed`,
  which carries the matched rule + fetch status — Dec 31, 2026
  Reuters/PENN flags), 5xx fails closed `robots_unavailable`
  with its fetch status), redirects followed manually (max 3)
  with robots
  re-checked per hop, no paywall/bot-wall circumvention —
  throttled, paywalled, forbidden, gone, unsupported-type, and
  too-short extractions are counted failures with a reason per
  outlet, never silent; a fetched body sharing no distinctive
  headline token (title carried from the record; EDGAR exempt)
  fails as `headline_body_mismatch` and is never stored under
  the wrong article_id; malformed survivor URLs and non-bytes
  response bodies are counted, never batch crashes. Literal
  private/loopback/localhost and all-numeric non-canonical hosts
  are rejected on every hop (SSRF floor; DNS-rebinding defence
  and a response-size limit are wiring-transport duties).
  Extraction is stdlib-only (JSON-LD `articleBody` when at least
  as long, else the narrowest of `<article>`/`<main>`/body
  clearing the 200-char floor, furniture skipped).
  Bodies land at `bodies/<UTC fetch date>/<article_id>.txt` with a
  provenance header (source/final URL, outlet, fetched-at,
  extractor version). Caps arithmetic: one body = one Put (the
  deletion lifecycle deletes per article, so no shared-object
  batching), so at most min(Put, Class A) headroom bodies store per
  run — 80 on a fresh counter, 100 survivors cannot all scrape in
  one run — and the excess is `deferred_cap` unfetched; counted
  failures charge no Put and consume no budget, and a
  `cap_exceeded` from the writer defers the rest unfetched too.
  Transport is injected and must not follow redirects itself (the
  Actions wiring PR supplies a no-follow transport plus dispatch
  inputs); dry-run/null writer by default, `dry_run=True` refuses
  a writing writer before any fetch, and `dry_run=False` is
  refused unless a real R2 writer is supplied. EDGAR filing-index
  survivors (canonical URL `.../<accession>-index.htm`) fetch the
  complete-submission `.txt` for the same accession instead and
  extract the primary document (8-K/6-K, and dormant Form
  4/Schedule 13D incl. legacy `SC 13D` labels, XML primaries
  rendered as field lines) plus EX-99.1/EX-99
  exhibit from its SGML `<DOCUMENT>` sections into one body
  (provenance `edgar_documents:` line; an XML primary that
  falls back to plain text — unparseable, nested past 64
  rendered levels, or empty render — is stamped
  `xml_fallback=<reason>` there and counted in the scrape
  result as `edgar_xml_fallbacks`, so the fallback rate is
  measurable; a fallback section whose extraction is empty
  is kept as a stamped `empty` entry in that provenance/
  result — excluded from the stored body, and
  `edgar_no_primary_document` when no section is usable) —
  the index page itself is
  never stored (cycle-1 blocker, Dec 25, 2026); no primary/exhibit
  section is counted `edgar_no_primary_document`, and a missing
  `USER_AGENT_CONTACT` fails EDGAR survivors closed counted
  `edgar_contact_missing` before any fetch (SEC fair access;
  contact sent only to sec.gov, never stored).
- `gnews_decoder.py` — Google News URL decoder (PR #306, merged
  Dec 24, 2026). Every Google News survivor URL is an opaque
  `news.google.com/rss/articles/...` redirect token with no
  publisher URL embedded, so the scraper robots-checking it
  scraped 0/16 on the first curation canary. A `news.google.com`
  survivor is now decoded first, before any robots check, and
  robots is then checked at the resolved publisher origin,
  exactly as for a direct publisher link; body provenance
  records both the Google token URL (`source_url`) and the
  resolved URL (`decoded_url`). The decoder is a vendored
  minimal core of SSujitX/google-news-url-decoder v0.2.2 (MIT,
  Copyright (c) 2024 Sujit Biswas; provenance header + full MIT
  text in the module) — vendored, not a dependency: stdlib only,
  injected transport, no new runtime dependency. It reads the
  signature/timestamp off the article splash page and POSTs one
  `batchexecute` RPC per survivor; that endpoint is undocumented,
  and using it is Ben's explicit terms ruling (Dec 24, 2026, via
  Primary), superseding the direct-outlet-RSS ruling and the
  earlier mechanism guesses Data BLOCKed after live probes
  (offline token decode 0/16; the interstitial is the Google
  News app shell with no publisher link). Decode is
  per-survivor and sequential so each survivor gets its own
  counted failure reason — `signature_missing`,
  `rpc_shape_changed`, `decode_429`, `decode_failed` — never
  silent and never relabelled `robots_disallowed`; the scrape
  report carries a decode section (attempted / resolved /
  failed by reason over survivors only), and 0 resolved is the
  named `decode_collapse` breakage signal. Throttling backs off
  5s, then 10s, with a 5s floor between successive survivors'
  decode starts (elapsed fetch time counts toward the floor);
  decoder requests are not paced by any publisher's robots
  Crawl-delay, which applies only at the resolved publisher
  origin, after decode. Dormant like the rest of the scraper:
  it runs only inside a dispatched triage run, and writes stay
  behind the curation gates.
- `writer.py` — null writer/guard + gated factories + real
  Cloudflare R2 writer (S3-compatible PutObject, stdlib SigV4,
  Standard storage class only, no retries, caps reserved before
  any request), real kill-switch guard (one signed GET of
  `control/kill-switch.json`, Class B reserved before request,
  fail-closed semantics), and the real R2 store adapter
  (`R2Store`: signed GetObject/ListObjectsV2/DeleteObject on
  the same client machinery, delete idempotent-absent,
  listings fail loud when completeness cannot be proven,
  response bodies bounded; caps stay on the caller's ledger).
  Constructed only with both write gates on (which variable
  feeds the enable gate is the caller's surface: ingest
  `PIPELINE_WRITES_ENABLED`, curation
  `CURATION_WRITES_ENABLED`); missing/invalid R2 config fails
  closed. R2 credential names and R2 network access live only
  in this module (dormancy tests pin that). Offline tests with
  fake transports in `tests/test_ingest_r2_writer.py`,
  `tests/test_ingest_r2_kill_switch.py`, and
  `tests/test_ingest_r2_store.py`.
- `run.py` / `main.py` — one run end to end; CLI entry
  `python3 -m pipeline.ingest.main` (dry-run default).
- `shadow.py` — Phase 2 shadow-day guard (PR S; Ben's go-ahead
  Dec 21 23:30 MST via Primary). The shadow day ran Dec 22, 2026
  as a partial day (8 of 39 intended quarters fetched; the GitHub
  schedule trigger fired once, late) and the schedule trigger was
  then removed — the workflow is dispatch-only again, and no
  cadence returns without a new Ben go-ahead (trigger mechanism
  is his switch-plan decision). The guard stays as defence in
  depth: a scheduled tick (`--event-name schedule`) fetches only
  inside an explicitly pinned UTC window, exits before any fetch
  outside it with an `outside_shadow_date` evidence report
  (`fetch_attempted: false`, `writes_attempted: 0`, derived
  scheduled tick vs actual start, market-regime bucket), and
  forces dry-run with writes disabled whatever the inputs/repo
  variable say; manual dispatch never consults the guard. Every
  run report carries `fetch_attempted` unconditionally.
  `google-news-earnings-guidance` plus EDGAR `edgar-8k`/`edgar-6k`
  (enabled Dec 25, 2026, shadow-first) plus Alpaca News (enabled
  Dec 26, 2026, q15 shadow) plus CNBC Finance and Benzinga
  (enabled Dec 26, 2026, q30 tick-phase shadow) are enabled;
  Nasdaq Stocks (enabled Dec 28, removed Dec 29, 2026) and the
  other outlet feeds stay registered-disabled.

Known PR 1 limits: conditional-request state and cross-run version
linking are in-memory only (a second run re-fetches fresh; a version
edit across runs surfaces as a record_id/content_hash mismatch in the
manifests, not a linked version). Both land with scheduled runs.

Run a local dry run (no network, fixture feed; the fixture
transport serves EDGAR an empty Atom feed and Alpaca News an
empty news page, and contact/credential env is required or the
run correctly fails closed):

```bash
USER_AGENT_CONTACT="Your Name you@example.com" \
ALPACA_NEWS_API_KEY_ID="fixture" ALPACA_NEWS_API_SECRET_KEY="fixture" \
  python3 -m pipeline.ingest.main --fixture pipeline/tests/fixtures/google-news-basic.xml
```

Layout ruling (Ben via Primary, Dec 25, 2026): `bodies/`
lists passed/briefed candidates only; body rejects move to
`bodies-rejected/<date>/<article_id>.txt` (copy + size/sha256
read-back + delete + verify-absent, all cap-counted; crash
window resumes the delete only on content match, mismatch
fails loud `bodies_invariant_mismatch`, failed delete reports
`bodies_invariant_violation` count/IDs, expected 0) and are
retained there until the weekend purge covers both prefixes.
Curated records split the same way:
`curated/<date>/<run-id>/accepted/<article_id>.txt` briefs,
`rejected/<article_id>.reject.txt` reject records,
`rejected/rejects-headline.txt` headline log. Enumeration
(dedupe + move dispatch) reads both the split and legacy flat
layouts while the lookback can see flat runs; a mixed-layout
run folder, an accepted+rejected duplicate, or a stray suffix
fails loud named. New writes emit only the split layout
(Worker PUT/batch enforce the shape; DELETE still removes
legacy flat keys). Existing canary objects stay put — no
retroactive move; the 2 rerun rejected bodies await Ben's
call. Nothing enabled by this layout change. `audit_bodies`
(both-prefix duplicate + recordless bodies-rejected occupant +
unparseable body key) has no production caller yet: the
maximize-passes cycle PR is the deferred caller, so its
fixtures are not live coverage until that wiring lands.

Duplicate-dispatch guard (Primary ruling Dec 26, 2026, after two
seats dispatched the cycle-5 ingest write in one window):
duplicate = same `window_key`, the canonical q15 UTC slot
`YYYYMMDDTHHMMZ` (MM 00/15/30/45) scheduled ticks derive, never
manifest-in-last-N-minutes. Ingest/triage write mode list
`claims/<workflow>/<window>/` and land a claim stub
(`claims/<workflow>/<window>/<run-id>.json`, window_key +
run_id) before the first fetch/Put; an existing claim -- a
completed or crashed/partial first run -- fails loud with zero
further writes, and retry is only via the explicit
`force_window` input, superseded claim keys preserved under
their own keys and named in the claim, report, manifest
(ingest), and step summary. Ingest retry takes a new run_id,
and an explicit ingest `window_key` differing from the
current slot requires `force_window=true` so the bypass is a
recorded force, never silent. Triage retry reuses the ingest
run_id by construction; its claim_id carries a
dispatch-unique suffix so a same-second force retry cannot
collide with its superseded claim. Dry-run puts no claim and
reports an existing one where it can read the store (production
ingest dry-run holds no credentials and records the check as
not run). Dedupe runs the same derivation/validation plus a
read-only claims check and lands no claim, preserving its
read-only containment. Listing pages reserve Class A and the
claim Put reserves Class A/Put/bytes before their requests on
the run's one caps ledger; an incomplete listing fails loud
with zero writes. Check-then-claim is race-free only because
each workflow's concurrency group serializes same-workflow
runs -- removing or splitting a group reopens the duplicate
window (the claim Put is not conditional). Nothing is enabled
by the guard; write gates and Ben's Phase 4/recurring
go-ahead are unchanged, and no Phase 4/recurring writes
before this merges.

## Read API + curated write (deployed)

- `read-api/` — REST schema (OpenAPI 3.1) + Cloudflare Worker
  for agent access to the R2 bucket `paper-alpaca-data` via
  bearer tokens. Agents cannot hold S3 key pairs; the Worker
  reads R2 natively and serves only `raw/`, `normalized/`,
  `manifests/`, `curated/`, `bodies/`, `bodies-rejected/`
  (READ_TOKEN; `bodies/`
  added in PR #306 so scraped survivor bodies are readable
  through the same allowlist). Narrow write routes
  under `curated/` (WRITE_TOKEN, Data only): create-only PUT
  carries Data's per-article curated records
  (`curated/<date>/<run-id>/accepted|rejected/`, read
  list-based; flat legacy keys readable/DELETE-able, never
  writable; the
  single-brief `curated/latest` pointer was retired
  Dec 25, 2026), batch
  PUT writes up to 50 objects with per-item results, and
  DELETE (single exact key, If-Match + key-echo confirmation)
  prunes briefs older than ~2 months / undoes mistakes. Deployed
  Dec 21, 2026 via Workers Builds. See `read-api/README.md`.

## Cron trigger (Cloudflare → GitHub Actions)

- `trigger-worker/` — Cloudflare Cron Trigger Worker that POSTs
  `workflow_dispatch` (`mode: "write"`; the workflow fails
  closed unless `PIPELINE_WRITES_ENABLED` is set) to the
  ingest workflow every 15 minutes; GitHub Actions keeps all ingest compute. Added after
  the Dec 22, 2026 Phase 2 shadow day, when GitHub's own scheduler
  fired once in 39 intended quarters: Ben's switch-plan decision
  moves the clock to Cloudflare. Deployed Dec 22, 2026 via Workers
  Builds as `alpaca-paper-trading-cloudflare-trigger` (root
  `pipeline/trigger-worker`, schedule every 15 minutes); ticks start
  once Ben sets the `GITHUB_TOKEN` Worker secret. The GitHub
  schedule trigger is retired — removed by PR #285 and verified
  absent from every workflow file on main — so there is no GitHub
  scheduler left to delete or fall back to. See
  `trigger-worker/README.md`.
