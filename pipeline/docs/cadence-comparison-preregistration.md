# CNBC/Benzinga cadence comparison — pre-registration

Status: **pre-registration only. Nothing in this document enables a
variant, changes a registry cadence, dispatches a block, or writes
anything.** The merged q30 tick-phase shadow (#321, main `efb4e2b`)
stays the control arm exactly as merged. Experiment wiring is a
later, separately reviewed slice that may only be built against this
document after it merges; running blocks needs a further Primary go
per comparison, and Phase 4 / recurring writes stay Ben-gated.

Authority, in order:

- Ben ruling (main chat Dec 26, 2026, relayed Primary #pipeline
  ts 1798330242.817139): test CNBC at different offsets/cadences,
  same for Benzinga, compare fresh records per 15 min and
  throttle/host-tolerance per variant, report in #pipeline before
  settling the cadence. Terms check and caps bind; dormant PRs.
- Primary ruling #pipeline ts 1798333578.265729: sequential blocks,
  not simultaneous variants; Data/QA pins binding; numeric
  materiality bar stated before the first block; q15 only if the
  terms check explicitly clears sub-30 polling for that feed,
  otherwise q30 offsets only.
- Data pins #pipeline ts 1798335998.201199 and QA pins #pipeline
  ts 1798336640.379039: per-feed separate decisions, uniform floors,
  offset-q30 is a different (cost-free) treatment, ABBA order,
  paired differences, frozen definitions, throttle denominator
  floor and cluster definition up front, median
  published->first-seen age reported, no interim peeking.
- Primary materiality ruling #pipeline ts 1798337335.447189: the
  bars in §6 are locked as ruled there. Guard #322 merged
  `1138fbb` first; this pre-registration is the next builder slice.
  MarketWatch q60 after the cadence comparison, extra Google last;
  decision-index 2b / maximize-passes stay behind cadence.

## 1. Question and scope

For each of `cnbc-finance` and `benzinga-top-stories`, separately:
does a different poll phase (offset q30), or — only where terms
explicitly clear it — a faster cadence (q15), deliver materially
more cross-block first-seen records per 15 minutes than the merged
q30 tick-phase control, without a worse per-fetch
throttle/failure rate?

Decisions are per feed. No pooled CNBC+Benzinga win can carry the
other feed, and a win on one feed changes only that feed's
registry entry in the later settle PR.

Out of scope: MarketWatch, extra Google queries, Alpaca News,
decision-index 2b, maximize-passes, any write-mode run, and any
change to what is stored. Blocks run in the same dry-run shadow
mode as the merged q30 control; outlet records are counted, not
stored, until Ben/Primary explicitly accept storing them.

## 2. Variants

- **Control (A): q30 tick-phase as merged.** Polls in the :00 and
  :30 tick windows (`cadence.tick_phase_due`, window = first
  15 minutes of each 30-minute interval), at most once per
  30 minutes on scheduled ticks.
- **Offset variant (B): q30, phase offset +15 minutes.** Polls in
  the :15 and :45 tick windows, same fetch count, same interval,
  no extra throttle or terms cost. This is the operative
  comparison unless the q15 terms gate (§3) clears.
- **Faster variant (C): q15, every tick.** Runs only for a feed
  whose terms gate (§3) is explicitly cleared and recorded before
  its first q15 block. If C ever runs, it is compared against the
  then-current q30 phase for that feed (control A, or B if the
  offset comparison already settled on B), with the §6 q15 bar
  unchanged.

Variants never run simultaneously against the same feed:
double-fetching would confound throttle attribution and
first-seen credit. Both feeds may run the same block schedule at
the same time (different hosts, per-feed accounting), which does
not confound either feed's comparison.

## 3. Terms gate (per feed, before any q15 block)

The registry pins CNBC/Benzinga at `poll_interval_minutes=30`
with `terms_status=verified` for that q30 shadow reading. That
verification does **not** clear sub-30 polling.

Before any q15 block for a feed, a terms record must be added to
that feed's registry notes (in the wiring PR or an earlier one)
stating explicitly that the terms reading clears polling faster
than every 30 minutes for that feed, with the evidence. Absent
that record, q15 does not run for that feed, the offset-q30 bar
is the operative decision, and the report states that plainly —
q15 is recorded as "not run (terms gate)", never as having failed
the bar. Offset q30 stays inside the existing verified q30
reading and needs no new terms record.

## 4. Block design (frozen)

- **Block:** 1 hour, aligned to a UTC hour boundary. A q30 block
  schedules 2 fetch attempts (one per due tick window); a q15
  block schedules 4.
- **Pair:** two adjacent blocks, one control and one variant, in
  the same stratum (§5), with no gap block between them.
- **Quad:** ABBA — control, variant, variant, control — giving
  two pairs, the second pair in reverse order, so first-claim
  advantage on persisting items alternates within the quad.
- **Planned size, per comparison:** 12 quads = 48 blocks =
  24 pairs. Each arm gets 24 blocks; at q30 that is 48 scheduled
  attempts per arm pooled, which clears the §7 denominator floor
  if blocks are valid. The q15 comparison, if it runs, uses the
  same 12-quad design (96 scheduled variant attempts, 48 control).
- **Warm-up:** before the first block of a comparison, one
  control-phase fetch per feed seeds the seen set and is excluded
  from every numerator and denominator. This keeps the standing
  feed backlog out of the first block's fresh count.
- **No interim peeking:** fresh counts are not totalled, compared,
  or reported until the planned 24 valid pairs (after §8
  replacements) are complete. Operational monitoring during
  blocks is limited to the §8 safety stop (throttle/host-denial
  signals only, never fresh counts). There is no early-stop-for-
  success and no extension rule: 24 valid pairs is the sample,
  whatever it shows.

## 5. Clock windows and strata

Pairs never cross a stratum boundary; a quad is scheduled wholly
inside one stratum. Strata (America/New_York clock):

- **Market:** weekday 09:30–16:00 ET. Market quads start at
  09:30 or 12:00 ET so the 4-hour quad fits inside the session.
- **Weekday off-hours:** weekday outside 09:30–16:00 ET.
- **Weekend:** Saturday/Sunday ET.

Allocation of the 12 quads per comparison: 6 market (on at least
3 distinct weekdays), 4 weekday off-hours, 2 weekend. The
decision rule (§6) is computed on all 24 pairs pooled — that
pooling is pre-registered here, not silent — and the report must
also table paired differences by stratum. If the market-stratum
mean paired difference and the combined off-hours/weekend mean
paired difference have opposite signs, the result is
**inconclusive, keep q30 control**, regardless of the pooled
numbers: a variant that only wins in one regime has not settled
the cadence.

## 6. Decision rules (locked, Primary ts 1798337335.447189)

Definitions first (§9), then the bars. All differences are
variant minus control, per feed, on cross-block first-seen
records per 15 minutes.

**Offset q30 (B) replaces control only if all hold:**

1. Mean paired difference >= +10% of the control mean **and**
   >= +0.5 extra first-seen records per 15 min in absolute terms.
2. The variant wins a majority of the 24 pairs (paired difference
   > 0 in at least 13 pairs; ties are not wins).
3. The throttle rule (§7) passes.

**q15 (C) replaces the then-current q30 only if all hold:**

1. Mean paired difference >= +20% of the control mean **and**
   >= +1.0 extra first-seen records per 15 min in absolute terms.
   The 1.0 floor is uniform across feeds and is not scaled
   per-feed after seeing volumes; on a quiet feed it binds harder
   than the percentage, which is the intended conservatism for a
   variant that doubles fetches.
2. The variant wins a majority of the 24 pairs.
3. The throttle rule (§7) passes.
4. The §3 terms record for that feed predates its first q15 block.

Anything short of the full bar — a tie, a percentage-only win, an
absolute-only win, a per-fetch-only win, a majority without the
mean, or the mean without the majority — **keeps the q30
control**. Median paired difference is reported alongside the
mean for every comparison; it is evidence on the record, not a
second decision rule. Fresh-per-fetch is reported as cost
context only (at exactly +20% fresh, q15 fresh/fetch falls ~40%
mechanically); it is never a veto and never a win condition.

## 7. Throttle / failure rule (frozen)

- **Attempt:** every scheduled fetch that is actually dispatched,
  counted in the denominator of its block, pair, and arm —
  including failed, throttled, and cap-truncated attempts. A
  block with failed fetches is never reported as a zero-fresh
  block; attempts and failures appear in every denominator.
- **Failure:** an attempt ending in HTTP 429, HTTP 503
  (`throttled_skip`), another HTTP error, transport failure, or
  parse failure, each with its reason preserved. 304 / not-
  modified is a success with zero fresh, not a failure.
- **Rate rule:** the variant's pooled failure rate must be no
  worse than the control's by more than 2 percentage points.
- **Denominator floor:** the rate rule is only meaningful with at
  least 40 pooled attempts per arm. Below 40 attempts in either
  arm (e.g. after §8 exclusions), the comparison is
  **inconclusive, keep q30 control** — a small denominator never
  passes by default.
- **Cluster:** >= 2 responses of 429/503 within one block, or
  429/503 on 2 consecutive attempts of the same feed. A variant
  cluster with no control cluster in the paired blocks is
  attributable to the variant and fails the comparison outright,
  whatever the pooled rate says. Clusters in both arms are
  reported and the rate rule decides.

## 8. Invalid blocks, replacement, safety stop

- A block is **invalid** if fewer than 75% of its scheduled
  attempts were dispatched, or it was truncated by a run cap, or
  the wrong variant phase ran. Invalid blocks are named in the
  report with the reason; their attempts/failures still appear in
  the §7 reporting table, but the block contributes no fresh
  count and its pair is excluded from §6.
- An excluded pair is **replaced** by scheduling one additional
  quad in the same stratum at the next available slot of that
  stratum, preserving ABBA order. At most 2 replacement quads per
  comparison; beyond that the comparison is **inconclusive, keep
  q30 control**. Replacement is by this rule only — a valid pair
  is never dropped after its results exist, for any reason.
- **Safety stop:** if a feed returns 429/503 on 3 consecutive
  attempts, or a 403/host-denial response repeats on 2
  consecutive attempts, blocks for that feed stop immediately,
  the variant is recorded as failed on host tolerance, and the
  feed returns to the merged q30 control. A safety stop is a
  result, not an inconclusive: the host has answered the
  question. It is reported in #pipeline the same day. No
  circumvention of a denying host is attempted at any point.

## 9. Frozen analysis definitions

- **First-seen identity:** the exact pair (`record_id`,
  `content_hash`) within a feed, deduped cross-block against
  every prior block of the comparison plus the warm-up seed —
  not merely within the block. The same `record_id` with a new
  `content_hash` is a new first-seen record; the same pair seen
  again is never counted twice. Cross-feed overlap is not
  deduped (decisions are per feed) but is reported as a secondary
  count.
- **Credit:** a first-seen record is credited to the block in
  which it was first observed, regardless of its published time.
  ABBA order plus paired differences are the pre-registered
  mitigation for first-claim advantage; no re-crediting by
  published time after the fact.
- **Eligibility:** a record whose published time predates the
  warm-up seed, or whose published time is missing/unparseable,
  is excluded from the fresh numerator and counted separately
  (`excluded_pre_experiment` / `excluded_unparseable_date`), so
  backlog and dateless items cannot inflate a variant. The
  report foots: items seen = first-seen + already-seen +
  excluded, per block.
- **Per-15-minutes rate:** block first-seen count divided by 4
  (four 15-minute slots per 1-hour block), for both arms —
  including q30 arms, so the unit is identical across variants.
- **Pair construction:** pairs are (block 1, block 2) and
  (block 3, block 4) of each ABBA quad, in schedule order.
  Paired difference = variant block rate − control block rate
  within the pair. Mean paired difference, median paired
  difference, and pair win count are computed over the 24 valid
  pairs. Percentage bars use the control mean rate over the same
  valid pairs as the denominator.
- **Latency reporting:** median published->first-seen age per arm
  over eligible first-seen records, reported with the decision.
  If a feed retains items longer than 30 minutes, q15 may buy
  latency without buying fresh count; under §6 that keeps q30,
  but the latency number goes on the record when the comparison
  is reported, not reconstructed later.
- **Also reported per arm:** scheduled attempts, dispatched
  attempts, failures by reason/status, 429/503 count, clusters,
  cap-truncated blocks by name, fresh per fetch, and the
  stratum table (§5). Every number needed to recompute §6/§7
  from the report alone must be in the report.

## 10. Sequencing after this document

1. This pre-registration merges (Data review, QA second-check,
   Primary merge). Merging it enables nothing.
2. Wiring slice (separate PR, dormant): registry phase-offset
   parameter for tick-phase sources, block schedule config
   defaulting to no experiment, and the report fields §9 needs.
   No block runs on merge.
3. Primary go per comparison, then blocks run in dry-run shadow
   under §4–§8. Offset comparison first; q15 only behind the §3
   terms record.
4. Comparison report in #pipeline per feed, then a settle PR
   changing only the winning feed's registry cadence/phase.
   MarketWatch q60 follows the cadence comparison; extra Google
   last; decision-index 2b / maximize-passes stay behind cadence
   per Ben's source order.
