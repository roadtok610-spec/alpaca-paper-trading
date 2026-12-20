#!/usr/bin/env python3
"""Issue #256: survivorship sensitivity bound for the 2016-2026 backtests.

Pre-registered parameters (from the issue, fixed before running; sources
cited there): performance-delisting terminal returns average about -30%
(NYSE/AMEX, Shumway 1997) to -55% (Nasdaq, Shumway & Warther 1999);
survivorship bias on current constituents is roughly 1-2%/yr for broad
universes. Scenarios: annual delisting probability p in {1%, 2%, 4%}
(4% is a deliberate stress above the literature range) crossed with
terminal haircut h in {30%, 55%} of entry notional. Seed 256, 10,000
Monte Carlo draws per scenario.

Two diagnostics on the committed issue #47 trade logs (no cache, no
network, no orders):

1. Cohort split. Closed trades grouped by when their symbol first
   appears as a BUY in the log: 2016 (traded from the window's first
   year), 2017-2020, 2021+ (late entrants to the traded set). This is
   NOT a listing-history cohort -- first-traded is a selection signal,
   not an IPO date -- and names that delisted before ever scoring are
   absent entirely, so this split can only show how realised P&L
   concentrates among the survivors that were traded. With
   --first-bars <csv> (symbol,first_bar_date, e.g. derived from the
   2016 cache on the data/caches branch) the same split is computed on
   true first-bar cohorts instead.

2. Delisting-return stress. For each closed position, the probability
   of a performance delisting during its hold is
   1 - (1-p)**(hold_days/365). On a hit, that position's realised P&L
   is replaced by -h * entry notional (sized_notional). This bounds
   only the held-name terminal-loss channel; the universe-selection
   channel (future delisters never entering the candidate set at
   depressed prices, and current members' pre-inclusion run-ups being
   tradeable in the backtest) is not measured here and needs
   point-in-time constituents.

Usage: python3 backtest_issue256_survivorship.py [--first-bars CSV]
Writes survivorship-issue256.md next to this script.
"""
import argparse
import csv
import datetime
import os
import random
import statistics

HERE = os.path.dirname(os.path.abspath(__file__))
VA_LOG = os.path.join(HERE, 'backtest-issue47-va-2016-2026-trades.csv')
D1_LOG = os.path.join(HERE, 'backtest-issue47-d1-2016-2026-trades.csv')
REPORT = os.path.join(HERE, 'survivorship-issue256.md')
# Issue #264: first-bar dates for all 522 symbols, derived from
# bars_cache_2016_2026_adj.json on the data/caches branch
# (9750c4d1c795854ae9035e1d940fe1a09ca989b1; cache fetched_at
# 2026-12-08). Split adjustment does not move bar dates.
FIRST_BARS_CSV = os.path.join(HERE, 'first-bars-2016-cache.csv')

SEED = 256
DRAWS = 10000
ANNUAL_PROBS = (0.01, 0.02, 0.04)
HAIRCUTS = (0.30, 0.55)
COHORTS = ('2016', '2017-2020', '2021+')


def cohort_of(year):
    if year <= 2016:
        return '2016'
    if year <= 2020:
        return '2017-2020'
    return '2021+'


def load_log(path):
    with open(path, newline='') as f:
        rows = list(csv.DictReader(f))
    first_buy = {}
    closed = []
    for r in rows:
        if r['action'] == 'BUY':
            d = datetime.date.fromisoformat(r['date'])
            if r['symbol'] not in first_buy or d < first_buy[r['symbol']]:
                first_buy[r['symbol']] = d
        else:
            entry = datetime.date.fromisoformat(r['entry_date'])
            exit_ = datetime.date.fromisoformat(r['date'])
            closed.append({
                'symbol': r['symbol'],
                'entry_date': entry,
                'exit_date': exit_,
                'hold_days': (exit_ - entry).days,
                'realised': float(r['realized_pnl_usd']),
                'entry_notional': float(r['sized_notional']),
            })
    return first_buy, closed


def cohort_split(closed, cohort_year):
    """cohort_year: symbol -> year int (or None if unknown)."""
    out = {c: {'symbols': set(), 'closed': 0, 'realised': 0.0}
           for c in COHORTS}
    unknown = {'symbols': set(), 'closed': 0, 'realised': 0.0}
    for t in closed:
        year = cohort_year.get(t['symbol'])
        bucket = unknown if year is None else out[cohort_of(year)]
        bucket['symbols'].add(t['symbol'])
        bucket['closed'] += 1
        bucket['realised'] += t['realised']
    return out, unknown


def delisting_prob(annual_p, hold_days):
    if hold_days <= 0:
        return 0.0
    return 1.0 - (1.0 - annual_p) ** (hold_days / 365.0)


def stress(closed, annual_p, haircut, draws=DRAWS, seed=SEED):
    """Monte Carlo realised P&L under the delisting stress.

    Returns dict with mean/p5/p50/p95 of stressed realised P&L, the
    analytic expected stressed P&L, and the expected hit count.
    """
    rng = random.Random(seed)
    base = sum(t['realised'] for t in closed)
    # q depends only on hold_days, so group deltas by hold length and
    # sample the hit count per group (binomial) plus which legs hit
    # (without replacement) -- exact, and far faster than a Bernoulli
    # draw per position per simulation.
    groups = {}
    expected = base
    expected_hits = 0.0
    for t in closed:
        q = delisting_prob(annual_p, t['hold_days'])
        delta = -haircut * t['entry_notional'] - t['realised']
        groups.setdefault(t['hold_days'], (q, []))[1].append(delta)
        expected += q * delta
        expected_hits += q
    group_list = [(q, deltas) for q, deltas in groups.values() if q > 0]
    totals = []
    for _ in range(draws):
        total = base
        for q, deltas in group_list:
            k = rng.binomialvariate(len(deltas), q)
            if k:
                total += sum(rng.sample(deltas, k))
        totals.append(total)
    totals.sort()

    def pct(p):
        return totals[min(draws - 1, int(p * draws))]

    return {'base': base, 'mean': statistics.fmean(totals),
            'p5': pct(0.05), 'p50': pct(0.50), 'p95': pct(0.95),
            'expected': expected, 'expected_hits': expected_hits}


def money(x):
    return f'${x:+,.2f}'


def cohort_table(title, split, unknown, total_realised):
    lines = [f'### {title}', '',
             '| Cohort | Symbols | Closed | Realised P&L | Share |',
             '|---|---:|---:|---:|---:|']
    for c in COHORTS:
        b = split[c]
        share = (100.0 * b['realised'] / total_realised
                 if total_realised else 0.0)
        lines.append(f"| {c} | {len(b['symbols'])} | {b['closed']} | "
                     f"{money(b['realised'])} | {share:.1f}% |")
    if unknown['closed']:
        lines.append(f"| unknown | {len(unknown['symbols'])} | "
                     f"{unknown['closed']} | {money(unknown['realised'])}"
                     ' | — |')
    lines.append('')
    return lines


def build_report(first_bars=None):
    systems = []
    for name, path in (('V-A', VA_LOG), ('D1', D1_LOG)):
        first_buy, closed = load_log(path)
        systems.append((name, first_buy, closed))
    va_first, va_closed = systems[0][1], systems[0][2]
    va_total = sum(t['realised'] for t in va_closed)
    median_hold = statistics.median(t['hold_days'] for t in va_closed)

    lines = [
        '# Issue #256: survivorship sensitivity bound (2016-2026)',
        '',
        'Generated by `backtest_issue256_survivorship.py` from the '
        'committed issue #47 trade logs. No live-rule change, no paid '
        'data, no cache read.',
        '',
        '## Pre-registered parameters',
        '',
        f'- Annual performance-delisting probability p ∈ '
        f'{{{", ".join(f"{p:.0%}" for p in ANNUAL_PROBS)}}} '
        '(1-2%/yr is the literature range for survivorship bias on '
        'current constituents cited in the issue; 4% is a deliberate '
        'stress above it).',
        f'- Terminal haircut h ∈ '
        f'{{{", ".join(f"{h:.0%}" for h in HAIRCUTS)}}} of entry '
        'notional (Shumway 1997 NYSE/AMEX ≈ -30%; Shumway & Warther '
        '1999 Nasdaq ≈ -55%, as cited in the issue).',
        f'- Seed {SEED}, {DRAWS:,} Monte Carlo draws per scenario. '
        'Per-position hit probability '
        '`1 - (1-p)**(hold_days/365)`; on a hit the realised P&L is '
        'replaced by `-h * entry notional`.',
        '',
        '## Cohort split (first-traded year)',
        '',
        'Closed trades grouped by the year their symbol first appears '
        'as a BUY in the log. First-traded is a selection signal, not '
        'a listing date: a name listed in 2016 that first scored in '
        '2022 lands in the 2021+ cohort, and names that delisted '
        'without ever scoring are absent entirely. Read this as "how '
        'realised P&L concentrates among traded survivors", not as a '
        'listing-history decomposition. '
        + ('A `--first-bars` file was supplied, so the true '
           'first-bar split follows below.'
           if first_bars else
           'Pass `--first-bars symbol,first_bar_date.csv` (derivable '
           'from the 2016 cache on the `data/caches` branch) for the '
           'true first-bar split.'),
        '',
    ]
    for name, first_buy, closed in systems:
        total = sum(t['realised'] for t in closed)
        years = {s: d.year for s, d in first_buy.items()}
        split, unknown = cohort_split(closed, years)
        lines += cohort_table(f'{name} (realised {money(total)})',
                              split, unknown, total)
    first_bar_splits = {}
    if first_bars:
        lines += ['## Cohort split (true first-bar year)', '',
                  'First-bar year from `first-bars-2016-cache.csv` '
                  '(issue #264; all 522 symbols, derived from the '
                  '2016-2026 adjusted cache on the `data/caches` '
                  'branch). A 2016 first bar means listed by the '
                  'window start, not necessarily an index member '
                  'then; a later first bar is a post-2016 listing '
                  '(or, for crypto, the feed start).', '']
        for name, _first_buy, closed in systems:
            total = sum(t['realised'] for t in closed)
            split, unknown = cohort_split(closed, first_bars)
            first_bar_splits[name] = (split, unknown, total)
            lines += cohort_table(f'{name} (realised {money(total)})',
                                  split, unknown, total)
        # Selection-channel sub-bound (issue #264): realised P&L in
        # names that did not exist at the window start is the part
        # of the headline a universe frozen at 2016 listings could
        # not have earned. It bounds the late-entrant contribution
        # only; it does not measure missing delisters or
        # pre-inclusion trading of 2016-listed names.
        lines += ['## Selection channel: late-entrant sub-bound '
                  '(issue #264)', '']
        for name, (split, unknown, total) in first_bar_splits.items():
            late = (split['2017-2020']['realised']
                    + split['2021+']['realised'])
            frozen = split['2016']['realised']
            share = 100.0 * late / total if total else 0.0
            lines.append(
                f'- {name}: post-2016 first-bar names contributed '
                f'{money(late)} ({share:.1f}% of realised); a '
                f'universe frozen at 2016 listings keeps '
                f'{money(frozen)} before any delisting stress.')
        lines += ['',
                  'That is a bound on one sub-channel, not a '
                  'measurement of selection bias: names that '
                  'delisted or shrank out never enter the logs at '
                  'all, and 2016-listed names are tradeable before '
                  'their index inclusion. Both still need '
                  'point-in-time constituents, so the selection '
                  'channel remains unmeasured in full.', '']

    lines += [
        '## Delisting-return stress (Monte Carlo)',
        '',
        f'V-A median hold is {median_hold:.0f} calendar days, so even '
        'a 4%/yr delisting rate touches only a small fraction of '
        'positions while held. Expected hits are per full 11y run.',
        '',
    ]
    results = {}
    for name, _first_buy, closed in systems:
        lines += [f'### {name}', '',
                  '| p/yr | Haircut | Expected hits | Mean | p5 | p50 '
                  '| p95 | Analytic mean |',
                  '|---:|---:|---:|---:|---:|---:|---:|---:|']
        for p in ANNUAL_PROBS:
            for h in HAIRCUTS:
                r = stress(closed, p, h)
                results[(name, p, h)] = r
                lines.append(
                    f"| {p:.0%} | {h:.0%} | {r['expected_hits']:.2f} | "
                    f"{money(r['mean'])} | {money(r['p5'])} | "
                    f"{money(r['p50'])} | {money(r['p95'])} | "
                    f"{money(r['expected'])} |")
        lines.append('')

    # Quotable bound: literature-central (p=2%, h=55%) mean as the
    # stressed centre, stress corner (p=4%, h=55%) p5 as the floor.
    central = results[('V-A', 0.02, 0.55)]
    corner = results[('V-A', 0.04, 0.55)]
    # Issue #264 ride-along: quote the analytic centre, not the
    # seed-256 Monte Carlo mean ($+7,354.93); the analytic value
    # ($+7,354.06) has no sampling noise.
    bound = (f"11y V-A realised {money(va_total)} unstressed; "
             f"delisting-stressed analytic centre "
             f"{money(central['expected'])} at "
             f"p=2%/yr, h=55%, and p5 {money(corner['p5'])} at the "
             f"p=4%/yr, h=55% stress corner (seed {SEED}).")
    lines += [
        '## Quotable bound',
        '',
        f'> {bound}',
        '',
        '## What this does not bound',
        '',
        'The stress above covers only terminal losses on names while '
        'held. It does not measure the universe-selection channel: '
        'the backtest universe is today\'s membership backfilled, so '
        '(a) names that delisted or shrank out of the index during '
        '2016-2026 never enter the candidate set, even on days they '
        'would have scored, and (b) current members are tradeable '
        'before their index inclusion, including any pre-inclusion '
        'run-up. Short holds make channel (held-name delisting) '
        'small by construction; the selection channel is the larger '
        'unknown and needs point-in-time constituents to measure. '
        'Until then the 11y figures should be quoted with the bound '
        'above plus "selection channel unmeasured", not as clean.',
        '',
        'Independence caveat (issue #264): stress hits are '
        'independent per closed trade, so the p5 is an '
        'independence-conditional floor -- clustered delistings '
        '(crisis years) fatten the left tail beyond it. The '
        'haircut is -h x entry notional, a position-level '
        'approximation of Shumway terminal-month returns, not the '
        'same quantity.',
        '',
        '## Proposed DATA.md wording',
        '',
        '> Survivorship: the 2016-2026 universe is current membership '
        'backfilled. ' + bound + ' The universe-selection channel '
        '(delisted/shrunk-out names never candidates; pre-inclusion '
        'trading of current members) is unmeasured without '
        'point-in-time constituents — see `survivorship-issue256.md`.',
        '',
    ]
    return '\n'.join(lines), bound


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--first-bars', default=FIRST_BARS_CSV,
                    help='CSV with symbol,first_bar_date columns '
                         '(default: committed issue #264 file)')
    args = ap.parse_args()
    first_bars = None
    if args.first_bars and os.path.exists(args.first_bars):
        first_bars = {}
        with open(args.first_bars, newline='') as f:
            for r in csv.DictReader(f):
                first_bars[r['symbol']] = datetime.date.fromisoformat(
                    r['first_bar_date']).year
    report, bound = build_report(first_bars)
    with open(REPORT, 'w') as f:
        f.write(report)
    print(bound)
    print(f'wrote {REPORT}')


if __name__ == '__main__':
    main()
