# Alpaca paper trading — strategy & hourly-run playbook

Ben's instruction (Dec 1, 2026): full autonomy on a mock (paper) account.
Paper only. Never touch a live endpoint — `trade.py` refuses any endpoint
that is not `paper-api.alpaca.markets`.

## Budget — virtual $2,000

The paper account actually holds $100,000. The strategy pretends it has
$2,000, tracked in `state.json` (virtual cash + virtual positions).
`trade.py` enforces it: any buy that would leave less than $150 virtual
cash is refused. No ticker exclusions: Ben removed the universe
constraint and the TSLA/NVDA ban on Dec 27, 2026 — buys are based on
articles, and all US-listed companies (including listed ADRs) are
considered; OTC names are flagged scope-unpinned in curation and not
traded until Ben pins them, and TSX-only listings stay out.
Liquidity/spread is flagged in the brief and decided at Primary's
decision time, never a curation reject. No margin use beyond the paper
account's own defaults; keep total deployed under the $2,000 virtual budget at all times.

## Basket (prices = Dec 1, 2026 close, live-checked)

## Universe (widened Dec 4, 2026, at Ben's direction — was 18, then 34; expanded Dec 10, 2026, issue #92)

The hourly run screens the whole universe in `universe.txt` plus the
small/mid-cap slice in `universe_smallcap.txt`: the S&P 500
(503 names, Wikipedia Dec 17, 2025) + the basket extras below it + BTC/ETH
— 521 symbols — plus 200 liquid S&P MidCap 400 / S&P SmallCap 600 names,
721 symbols in total. `screen.py` fetches 25 daily bars per symbol in batches,
scores each with `analyze.score_bars` (one score definition: the last 25
completed bars — issue #36, see the completed-bar policy below), and prints
the ranked table plus the top buy candidates. This universe list and
screen are interim candidate discovery only, not an eligibility gate
(Ben, Dec 27, 2026): an article brief on any in-scope name is eligible
at decision time subject to the shell sizing/liquidity checks, whether
or not the name is in universe.txt, and TSLA/NVDA are screened and
tradable like any other name. 11 names had
no data on the first run (stale IEX feed — their last bars are months
old); the screener reports them and skips them, which is correct — stale
bars would corrupt the score. First full screen (Dec 4): 508/521 screened,
149 names at score ≥4 not CHASING — the score is loose across 500 names,
so the research step below is the real filter, not the score.

The slice (issue #92, `fetch_smallcap_slice.py`): S&P MidCap 400 +
S&P SmallCap 600 constituents (Wikipedia, Dec 10, 2026), minus the 521
already held, ranked by trailing-60-bar dollar ADV, top 200 kept. A
slice name is admitted conditionally — it must pass the liquidity
floor (last close ≥ $5.00, trailing mean daily dollar volume ≥ $5M)
or the screen lists it as illiquid and it is not a candidate that
run. Walk-forward comparison (`backtest-issue92-expanded-universe.md`):
D1 net +$700.43 / PF(net) 1.08 on the expanded universe vs +$362.72 /
1.05 on the baseline — verdict HOLD, slice-name trades net +$345.72.
The slice is the liquid end of mid-caps (kept dollar-ADV $558.6M down
to $109.3M/day), so the 15bp small-cap half-spread charged on its
fills is conservative for these names.

## Basket (widened Dec 4, 2026, at Ben's direction — was 18 names)

Volatile, liquid names; position sizes are notional ($100–$350), so
fractional shares keep even the pricey names granular. Crypto is
fractional, capped small, for overnight hours only. Prices = Dec 4,
2026 close, live-checked. The Dec 2 backtest covered only the original
18 (marked *); the wider basket has not been backtested as a set yet —
see the Dec 4 wide backtest note in the Backtest section.

| Symbol | Price Dec 4 | What it is |
|---|---|---|
| SOXL * | $37.89 | 3x semiconductor ETF — fastest mover |
| TQQQ * | $49.09 | 3x Nasdaq ETF |
| SMCI * | $24.40 | AI server hardware, very volatile |
| MARA * | $5.07 | Bitcoin miner |
| RIOT * | $18.63 | Bitcoin miner |
| SNAP * | $5.38 | Social, huge daily swings |
| NIO * | $2.40 | EV, penny-ish, very volatile |
| DKNG * | $17.66 | Sports betting |
| HOOD * | $69.07 | Fintech / crypto proxy |
| SOFI * | $12.92 | Fintech |
| INTC * | $58.23 | Chips, turnaround story |
| RBLX * | $59.69 | Gaming platform |
| UBER * | $64.57 | Rideshare |
| ARKK * | $71.96 | Innovation ETF |
| BABA * | $85.38 | China tech |
| XLF * | $56.44 | Financials ETF, steadier ballast |
| F | $11.96 | Autos — up 5.7% on a -20% SOXL day |
| PLTR | $177.95 | AI software, high beta |
| AMD | $449.48 | Chips |
| MU | $727.43 | Memory / AI hardware |
| IWM | $275.75 | Small-cap ETF |
| PFE | $28.86 | Pharma, steadier |
| NKE | $34.73 | Consumer |
| SBUX | $109.40 | Consumer |
| AAL | $12.24 | Airlines, volatile |
| LYFT | $16.84 | Rideshare |
| DELL | $354.98 | Hardware |
| CSCO | $109.26 | Networking, steadier |
| VZ | $48.45 | Telecom, steadier |
| T | $22.89 | Telecom, steadier |
| ABNB | $180.50 | Travel |
| SPXL | $233.25 | 3x S&P 500 ETF |
| BTC/USD * | fractional | Overnight hours only, max $200 |
| ETH/USD * | fractional | Overnight hours only, max $200 |

## Rules (ATR risk shell wired in Dec 5, 2026 — Ben's decision)

Sizing and exits use the ATR risk shell (Design 1, walk-forward tested Jan 2024–Dec 2026: roughly breakeven, profit factor 0.98 vs 0.19 baseline; fixes the 2025 freeze). Use `python3 analyze.py shell SYMBOL [ENTRY]` for a symbol's ATR levels — same formulas as the test, verified against it (SNAP ATR14 $0.39, SPY $15.57 on Dec 4).

- Sizing (stocks): risk $20 per trade (1% of $2,000). Stop distance = 2×ATR(14) from the last 25–30 daily bars. Shares = $20 / stop distance. If the ATR-sized notional is over $300, SKIP the trade — do NOT shrink the shares to fit. (Changed Dec 5, 2026, Ben's direction to fix what the test found: the combined walk-forward test showed shrinking quiet names to $300 loses ~39 points vs skipping them — a shrunk quiet name has a tight 2×ATR stop that normal noise hits constantly while tying up $300 for a few dollars of risk. The skip rule means the bot only trades names whose 2×ATR stop is ≥6.7% of price. Live rules now match diagnostic D1 exactly, tested at +30.65% over Jan 2024–Dec 2026.) If the ATR-sized notional is under $100, skip the trade (too small to matter). Notional cap $300 (Ben, Dec 5 — the shell test used $500; the $300 guard limits gap losses, worst tested loss was -$65.97 on a $500 RBLX position).
- Stop-loss (stocks): fixed at entry − 2×ATR(14), recorded in state.json at entry. Sell it all if the price touches it. No arguing, no waiting for a bounce. (Replaces the old fixed -5% stop.)
- Take-profit: if a holding is up 5% from entry, sell it all (adopted Dec 4, 2026 — walk-forward sim: full exit at +5% beat trim-half-at-+10% by ~11–15 points). Kept alongside the shell; whichever exit fires first wins. (Corrected Dec 5: the combined test showed the +5% exit is NOT the problem — the shrink rule was. An earlier note here said "if the combination is worse than the shell alone, the +5% exit goes"; that was wrong. Dropping +5% while keeping shrink would have kept the losing rule. +5% stays.)
- Chandelier exit REMOVED (Dec 7, 2026 — issue #30, adopts the V-A verdict of issue #8): the Chandelier was D1's biggest loss source — 315 CHAND/CHAND-GAP exits totalling -$3,568.81 (CHAND-only 222: avg -$12.75, -0.64R; CHAND-GAP-only 93: avg -$7.93, -0.40R; combined avg -$11.33, -0.57R), only 18 profitable — and its profit-protection role is pre-empted by the +5% exit, which takes any position up 5% before the Chandelier can trail up. The pre-registered V-A variant (Chandelier disabled, everything else = D1) passed every adopt criterion: realized P&L +$1,322.04 vs D1 +$613.91 (+$708.13, +115%), return +64.91% vs +30.65%, profit factor 1.17 vs 1.08, max drawdown -25.07% vs -27.93%. Exit order is now gap -> touch -> TP5 -> TIME-21 -> TIME-10. Caveats: one 3-year window; the gain depends on TP5 existing — if TP5 were ever removed, re-test before assuming the Chandelier is still worthless; STOP-ATR-GAP exits rose 45 -> 60 in V-A because positions held longer have more nights to gap. The V-A+V-B combined variant (no Chandelier + 3×ATR stop) was tested separately (issue #28) and REJECTED vs V-A, so the 2×ATR stop stays.
- Time stop (stocks): if a holding is flat or down after 10 trading days (close ≤ entry), sell it all at the close. Hard exit after 21 trading days regardless. (This is what unfreezes the portfolio — the 2025 freeze was positions that never exited.)
- Completed-bar policy (Dec 6, 2026 — issue #6): exit and shell decisions never use a partial close. The last daily bar is in-progress while its day is still open (stocks until the 16:00 ET close; crypto until 00:00 UTC). The gap and touch checks use the latest bar — the open is final once the day starts, and a low that has touched the stop is a final fact — so a stop touched intraday still fires the same day, on the same days the walk-forward test (V-A) would fire it. TP5 (+5%), TIME-10 and TIME-21 use the last completed bar's close; hold_days counts completed trading days after entry. Consequence: a close-based exit is decided at the first run after the close and executed at the next open, booked at the completed close; the fill is the next open. Shell levels for a buy are computed from completed bars only, so the entry estimate, ATRs and score do not drift through the day; entry_date is the actual buy day. The screen scores the same way (issue #36): screen.py scores the last 25 completed bars, so the screen's score, the shell's score and the score recorded on a buy are the same number — the decision score. Before this fix the screen scored the last 25 bars including the in-progress bar, so the Dec 7 BIIB buy was decided on a screen score of 4 while buy-shell recorded 2. This reproduces the V-A variant's exit days exactly — the same days fire, for the same reasons — with execution at the next hourly run instead of the sim's same-day booking. Screen floor (Dec 9, 2026 — issue #58): the screen scores only symbols with at least 23 completed bars — the shell's floor, since ATR(22) needs 23 — so a screen score never exists for a symbol the shell refuses. The floor lives in `score_symbol_bars`, not the raw scorer: the backtests call `score_bars` directly, so their headlines are unaffected.
- Position state: each open position in state.json records entry, entry_date, qty, stop (fixed at entry), and hold_days (updated every run). Count hold_days in trading days from entry_date.
- Crypto: the shell does NOT apply (bars feed stale since Nov 24; ATR cannot be computed fresh). Crypto keeps the fixed rules: size $50–$200, stop -5%, take-profit +5%.
- No cap on the number of positions (removed Dec 4, 2026 — Ben: the cap blocked good plays). Cash is the only limit: a buy that would leave less than $150 virtual cash is refused.
- Max 2 buys per day (D1 tested max 2 buys/day — the old "per hourly run"
  wording allowed ~16 buys/day across the runs and was never tested).
  Enforced in code by `trade.py buy-shell` (state.json `buys_today`).
- Buy only after research (below). Never buy on price alone with no
  catalyst or momentum read.
- Stocks only while the market is open — check `trade.py clock` first
  (`is_open`) — and only after 07:00 PT (see Open rules). Outside market
  hours: crypto only, or hold.
- Never short. Never buy options. Never exceed the virtual budget.

## Open rules (added Dec 2, from other Muse traders' lessons)

- No stock trades in the first 30 minutes after the open. The 06:30–07:00 PT
  hourly run is research-only for stocks (crypto still tradeable). Wait for
  the open's noise to settle; the 07:00 PT run is the first that may buy.
- Before any buy, check SPY's direction (`analyze.py SPY`): if SPY is down
  >1% on the day or below its MA5, new buys need a trend score of 4+ instead
  of 3, or wait an hour. The below-MA5 half compares today's live close (the
  in-progress bar's partial close) against the MA5 of the last 25 completed
  bars — a today's-move readout, not a close-based statistic (issue #58,
  nit 1); the day-change half is the same, today's live close vs
  yesterday's close.
- Loser bench: a symbol that hits its ATR stop-loss twice in one calendar week
  is benched until the next week — no re-buys, no matter the score. (Time-stop
  exits do not bench — the test benched on ATR stops only.)

## Post-mortem rule (added Dec 4, 2026 — Ben's direction)

After any stop-loss (ATR stop, or a time-stop exit closed at a loss), the next hourly run
must write a post-mortem to that day's journal before anything else:
what the entry thesis was, what actually happened, which rule allowed
the failure, and one concrete pipeline change (implemented now or
proposed with a reason). A stop is a data point, not just a loss — if
the post-mortem finds nothing to change, say so explicitly and why.
Backtesting is a rear-view check, not the strategy: the pipeline must
also look forward — market regime, trend persistence, and whether the
catalyst still has follow-through — not just trailing averages.

Iteration (Ben, Dec 4, 2026): the pipeline never stands still. Every
stop-loss gets a post-mortem (above); every week, review the journal +
P&L and make one concrete pipeline change — a rule, a guard, a new
signal, or a removed one — and record it in STRATEGY.md with the date
and the evidence. No change without a reason written down; no week
without asking whether the week's results earned one.

## Backtest (run Dec 2, 2026 — honest result, not a pass)

`backtest.py` simulates the daily-signal rules close-to-close, Sep 1–Dec 1,
2026 (84 trading days, 64 testable after 20-day warm-up), $2,000 virtual.

- v1 (rules as written): **-6.01%** ($2,000 → $1,879.83) vs SPY buy-and-hold
  **-4.18%**. Max drawdown -13.45%. 88 trades, winning sells 16/46 (35%).
- v2 (+ 5-day re-buy cool-down after a stop): **-7.31%**, drawdown -12.87%,
  83 trades. The cool-down did NOT help, so it was not adopted.
- Verdict: the rules underperformed SPY in this window and churned hard.
  Two real flaws: the 5% stop does not cap losses at -5% — overnight gaps
  blew past it (INTC -28.6% in one gap, RBLX -13.3%, SMCI -11.3%); and
  score >= 3 is a loose buy bar (any name above its MA5 with a positive
  5-day return nearly qualifies). The window was a down market, so this is
  a bad-stretch result, not a full verdict.
- Dec 4 wide-basket re-run (32 stocks, same rules, window to Dec 4,
  `backtest-2026-12-04.md`): **-11.91%** vs SPY **-5.84%**; 85 trades,
  winning sells 11/43 (26%), max drawdown -14.53%. Widening did NOT help
  in this window — similar trade count, worse win rate. The bottleneck is
  the rules in a down market (buying dips that keep falling, stops gapping
  past -5%), not the size of the universe. Widening still gives more
  chances to find a 4+ with a catalyst, but expect more stop-outs too.
- What not to do: do not tune thresholds on this same window to make the
  number look better — that is overfitting. The live paper run is now the
  out-of-sample test. If after a few weeks the live record also trails SPY,
  revisit the rules (first hypothesis: raise the buy bar to score >= 4).
- Re-run the backtest when the data window grows; never trade a rule that
  has not been backtested.
- **Pre-registration rule (issue #40, Dec 8, 2026):** a diagnostic run
  that claims to be pre-registered must state its exact numeric
  thresholds in the GitHub issue itself, before the run starts — the
  buy-bar rule with its numbers, and the full ADOPT / REJECT /
  TEST FURTHER clauses with their numeric tolerances (e.g. the
  drawdown tolerance in points). The report's pre-registration section
  must point at the issue and may not introduce a threshold the issue
  did not state. Issue #31 stated only the criteria *dimensions*
  (realized P&L, profit factor, drawdown, down-window win rate) while
  the exact thresholds (3-point drawdown tolerance, the ADOPT/REJECT
  clauses) lived only in the report — written before the run, but not
  in the issue, so the verdict rule was not fully pre-registered where
  it counts. If a run's report needs a threshold the issue lacks, the
  run is not pre-registered: add the thresholds to the issue first,
  then run. Issue #32 is a second instance of the same gap: its
  SURVIVES / MARGINAL / DOES NOT SURVIVE thresholds lived only in
  `backtest-issue32-costs.md:82-86`, and PR #55's body initially
  claimed they had been pre-registered in issue #32 itself; corrected
  per issue #60, which also moved the rule into
  `verdict.classify_cost_verdict` so a later report calls the rule
  instead of restating it from memory.
- **Red/green test convention (issue #58, Dec 9, 2026):** a test that
  asserts a fix must be demonstrated failing against the old code, not
  just asserted inside the test — run the new test with the pre-fix code
  (or assert the old behaviour in-test, as test_issue36 does with the
  pre-fix score) and record the red run in the PR. A test that was never
  seen red is not evidence the fix works.

## Hourly run procedure

1. Read `state.json` and `trade.py positions` (paper truth) — reconcile;
   if they disagree, trust the paper positions and fix `state.json`.
2. Screen first — run `screen.py` (whole 721-name universe, one score
   definition). Then read `news_digest.md` — the hourly news ingest
   (issue #90) covers holdings + top candidates with published
   timestamps, so the digest is the first research source, not a web
   search. The digest opens with a ranked "Freshest catalysts"
   section (issue #91) — read that first; the per-symbol sections
   follow the same order. If the digest is older than 90 minutes or
   does not cover a candidate, run `python3 news_ingest.py --symbols
   <top candidates>` once (holdings come from state.json
   automatically) and re-read it. For each candidate, run
   `python3 news_catalyst.py SYMBOL` and paste its line into the
   journal — it logs news_age_hours at decision time. Stale-catalyst
   veto (issue #91): a catalyst older than 6h is STALE — do not buy
   on it, no matter the score; date-only items (8-K, FMP grade) count
   as fresh only if dated today. The veto keys on the freshest item
   of any kind (issue #100) — a fresh earnings/ruling headline is a
   real catalyst a stale analyst note must not veto — but if the
   journal line carries the generic-news NOTE (FRESH resting on a
   generic headline while the freshest analyst/filing catalyst is
   stale), the fresh headline itself must be the researched
   catalyst; never buy on the stale analyst/filing thesis it
   names. Then RESEARCH the top candidates —
   this is the real decision step, not the score. For each of the top
   5 buy candidates (score ≥4, not CHASING), do real-world research
   (up to 5 news searches per run, one per candidate, for depth beyond
   the digest): what the company does, why it is moving, whether the
   catalyst is fresh (a day-old headline that already moved the stock
   is stale, per the SNAP post-mortem — the 6h veto above is the
   mechanical form of that judgment), the analyst's actual rating (not
   just the price-target move), and any upcoming earnings. A candidate
   with no fresh, real catalyst is a PASS no matter its score. Buy only
   the best-researched candidate. If none has a catalyst, hold — never
   force a trade to "make something happen". Live news research is the
   operator's responsibility, not the code's — trade.py fetches no news;
   the hourly `news_ingest.py` run does the fetching (issue #90) and the
   agent running the hourly check reads its digest and searches only for
   depth beyond it, every run, before any buy.
   Scoring (analyze.py / screen.py, standard techniques, 25 daily bars):
   - Trend: price vs MA5 and MA20 (above both = uptrend).
   - Momentum: 5-day return; RSI(14) — 45–70 is healthy momentum, >75
     overbought (don't chase), <30 oversold (dip candidate only with a
     reason, never a falling knife).
   - Chasing guard (Dec 4, 2026 — SNAP post-mortem): a name up >10% in
     5 days sitting above 80% of its 5-day range is capped at score 2/5
     in analyze.py ([CHASING] flag) — it cannot reach either buy bar.
     Buying yesterday's vertical run at the range top is chasing, not a
     pullback entry, no matter how good the catalyst reads.
   - Volume confirmation: today's volume vs its 5-day average — moves on
     >1.2x volume count more than quiet drift.
   - Support/resistance: position inside the 5-day high-low range;
     buying near the low of the range after a bounce beats buying at the
     high after a vertical run.
   - News: for any holding that moved >3% today or any name you are about
     to buy — what is driving it? No catalyst, no buy on price alone.
   `screen.py` prints the ranked table; use its score, don't eyeball.
3. Decide: buy (a NEW position only — never add to a holding; D1 tested
   one position per symbol and adding blends avg_cost without moving the
   fixed stop, breaking the $20-risk math), sell (some or all), or hold.
   Write the reasoning in one or two lines per decision. Respect the Open
   rules: no stock buys before 07:00 PT, SPY-direction check before buys,
   loser bench.
4. Check exits FIRST, every run: `trade.py exits` prints HOLD/EXIT per
   position (sim's order: gap -> touch -> TP5 -> TIME-21 -> TIME-10) and
   updates the stored hold_days. Close-based
   checks (TP5, TIME-10, TIME-21) use the last completed bar — see the
   Completed-bar policy above. With `--execute`
   it places the exit sells. Do this before any buy decision.
5. Execute buys via `trade.py buy-shell SYMBOL` — it enforces the shell
   in code (SKIP over $300 / under $100, already-held,
   benched, max 2 buys/day, $150 cash floor) and records entry,
   entry_date, stop and hold_days in state.json. Plain `trade.py
   buy` does not enforce the shell — use it only for manual, non-shell
   orders. Market orders during market hours. Crypto via `--notional`
   ($50-$200, enforced). Confirm the fill from the script output.
6. Append to the day's journal `journal/YYYY-MM-DD.md`: time, research
   notes, decisions + reasoning, orders + fills, virtual cash/positions,
   running virtual P&L.
7. If anything errors (API down, order rejected, state mismatch), log it
   and hold — never force a trade to "make something happen".

## End-of-day report (21:00 PT daily cron)

Read the day's journal + `state.json`. Compute virtual P&L vs the $2,000
start and vs a buy-and-hold SPY reference (note SPY's day move). Report
to Ben in chat: what worked, what had issues (bad fills, missed stops,
research that was wrong, API errors), current holdings, and one line on
what the strategy will do differently tomorrow. Keep it short.

## Journal

`~/workspace/alpaca/journal/YYYY-MM-DD.md`. One file per day, append-only.
Each hourly entry: time, market open/closed, research, decision, orders,
virtual cash + positions + P&L after the run.

## Major releases (Ben, Dec 7, 2026)

A major release happens once per day: the full backtest regression is rerun
on all code merged to `main` since the last release, and only if it is
satisfactory does the live bot get the new code. Changes merged during the
day never reach the live checkout the same day — the earliest they go live
is the next day's release. The daily release cron (`daily-major-release`,
~13:30 PT, 30 minutes after market close) is the ONLY way the live checkout
(`~/workspace/alpaca`) is updated. Never pull it by hand after a merge.
Full procedure, regression set, and gate: `RELEASES.md`.
