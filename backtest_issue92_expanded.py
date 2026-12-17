#!/usr/bin/env python3
"""Walk-forward comparison: baseline (521-name) cache vs the expanded
(521 + 200 slice) cache (issue #92).

Runs V1 (live rules: shrink over-cap buys) and D1 (diagnostic: skip
over-cap buys) on both caches, score-only — the V2 news-gated variant
is NOT run here, because the news cache has no coverage for the new
names and unknown (date, symbol) counts as a veto, which would zero
out slice buys and make the comparison meaningless. Extending news
coverage to the slice is the live pipeline's job — but note the
mechanism (#107): news_ingest.py (#90/#91) does not watch any
universe file; it takes holdings from state.json plus --symbols /
--watchlist, and the hourly run passes holdings + screen top
candidates. Slice names therefore reach the hourly digest only when
the screen surfaces them as top candidates (or they are held), not
merely by joining the expanded universe.

Cost variants: each run is scored gross (costs=None) and net of the
cost model. The baseline net uses CRYPTO_SPREAD_MODEL (crypto 1.5bp,
equity 5bp); the expanded net is scored twice — once with the same
CRYPTO_SPREAD_MODEL (isolating the pure universe effect) and once
with SMALLCAP_SPREAD_MODEL (crypto 1.5bp, equity 5bp, slice names
15bp: the honest cost picture for the expanded universe).

Pre-registered verdict rule (written before either run):
- Primary: D1 net-of-cost realized P&L and profit factor (baseline
  net = crypto model; expanded net = small-cap model).
- HOLD (the score holds up on the expanded universe): slice-name
  trades' net realized >= $0 AND expanded D1 pf_net >= baseline D1
  pf_net - 0.05.
- DEGRADE: slice-name trades' net realized < -$100 OR expanded D1
  pf_net < baseline D1 pf_net - 0.10.
- Otherwise MIXED: report the decomposition; no live change is
  implied either way — the comparison is diagnostic, and the slice
  still ships in the screen, where the hourly research step gates
  every buy.
The decomposition (slice-name vs old-name trades: net realized,
count, gap-loss dollars) is the evidence either way.

Usage:
    python3 backtest_issue92_expanded.py [--report PATH]
        [--screen-runtime-seconds S] [--screen-date DATE]
        [--screen-symbols N] [--screen-screened N]
        [--screen-no-data N] [--screen-stale N]
        [--screen-below-floor N] [--screen-banned N]
The screen-runtime figures are measured separately (live screen run)
and passed in; the defaults are the Dec 10, 2026 measurement recorded
in the committed report, so a plain re-run reproduces that report
exactly instead of emitting a placeholder (issue #103).
Pure simulation: places NO orders. Bars come from the caches only
(no API calls); the baseline cache is the pristine copy in
issue92-baseline/ (sha256-checked against the manifest before use)
and the expanded cache is the worktree's bars_cache_2024_2026_adj.json
(verify_or_exit proves its freshness first).
"""
import argparse
import hashlib
import json
import os
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import trade  # noqa: F401  (kept for parity; no API calls are made)
from backtest_walkforward_combined import (SIM_END, SIM_START, precompute,
                                           simulate, summarize,
                                           write_tradelog)
from cache_freshness import verify_or_exit
from cost_model import CRYPTO_SPREAD_MODEL, SMALLCAP_SPREAD_MODEL
from screen import load_slice
from sqlite_cache import load_cache

HERE = os.path.dirname(os.path.abspath(__file__))
BASELINE_CACHE = os.path.join(HERE, 'issue92-baseline',
                              'bars_cache_2024_2026_adj.json')
BASELINE_DB = os.path.join(HERE, 'issue92-baseline', 'bars.db')
EXPANDED_CACHE = os.path.join(HERE, 'bars_cache_2024_2026_adj.json')
EXPANDED_DB = os.path.join(HERE, 'bars.db')
SLICE_FILE = os.path.join(HERE, 'universe_smallcap.txt')
REPORT = os.path.join(HERE, 'backtest-issue92-expanded-universe.md')
# sha256 of the pristine adjusted cache, as recorded in its manifest
# (bars_cache_2024_2026_adj.manifest.json) before the slice was added.
BASELINE_SHA256 = ('5a6aa145157638cca111760a5b70ac4945727adebfd231ca3374'
                   '399ad8683d41')


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def decompose(res, slice_set):
    """Split closed positions into slice-name vs old-name trades."""
    out = {}
    for label, names in (('slice', slice_set), ('old', None)):
        cs = [c for c in res['closed']
              if (c['sym'] in slice_set) == (label == 'slice')]
        net = sum(c['realized'] - c.get('cost', 0.0) for c in cs)
        gap = sum(c['realized'] for c in cs
                  if c['reason'] in ('STOP-ATR-GAP', 'CHAND-GAP'))
        out[label] = {
            'n': len(cs),
            'gross': sum(c['realized'] for c in cs),
            'cost': sum(c.get('cost', 0.0) for c in cs),
            'net': net,
            'wins': sum(1 for c in cs if c['realized'] > 0),
            'gap_loss': gap,
            'gap_n': sum(1 for c in cs
                         if c['reason'] in ('STOP-ATR-GAP', 'CHAND-GAP')),
            'tp5_n': sum(1 for c in cs if c['reason'] == 'TP5'),
        }
    return out


def run_cache(cache_path, db_path, slice_set, label):
    """Precompute + V1/D1 x cost variants for one cache. Returns a dict
    of summarize() results keyed (variant, cost-model-name), plus the
    raw D1 results for the trade logs and the decomposition."""
    if os.path.abspath(cache_path) == os.path.abspath(EXPANDED_CACHE):
        verify_or_exit(cache_path)
    cache, source = load_cache(cache_path, db_path)
    log(f'{label}: bars loaded from {source} '
        f'({len(cache["symbols"])} symbols)')
    if label == 'baseline':
        sha = sha256_file(cache_path)
        assert sha == BASELINE_SHA256, \
            f'baseline cache is not pristine: {sha} != {BASELINE_SHA256}'
        log('  baseline sha256 matches the manifest — pristine')
    pre = precompute(cache)
    out = {}
    for variant, kw in (('V1', {}), ('D1', {'skip_over_cap': True})):
        for model_name, model in (('gross', None),
                                  ('crypto-model', CRYPTO_SPREAD_MODEL)):
            res = simulate(pre, SIM_START, SIM_END,
                           label=f'{label}-{variant}-{model_name}',
                           smallcap_symbols=slice_set,
                           costs=model, **kw)
            out[(variant, model_name)] = summarize(res)
            if model_name == 'gross':
                out[(variant, 'res')] = res
        if label == 'expanded':
            res = simulate(pre, SIM_START, SIM_END,
                           label=f'{label}-{variant}-smallcap-model',
                           smallcap_symbols=slice_set,
                           costs=SMALLCAP_SPREAD_MODEL, **kw)
            out[(variant, 'smallcap-model')] = summarize(res)
            out[(variant, 'res-smallcap')] = res
    return out, cache


def _row(label, s):
    return (f'| {label} | ${s["end_val"]:,.2f} | '
            f'${s["realized"]:+,.2f} | ${s["total_cost"]:,.2f} | '
            f'${s["realized_net"]:+,.2f} | {s["pf_net"]:.2f} | '
            f'{s["win_rate"] * 100:.1f}% | {s["n_buys"]} | '
            f'{s["n_closed"]} | {s["max_dd"] * 100:.1f}% |')


# Issue #106: the survivorship-bias caveat the other backtest reports
# carry; emitted into Method notes so a re-run keeps it.
SURVIVORSHIP_BULLET = (
    "- Survivorship bias: both universes are today's constituent lists backfilled over 2024-2026 — the baseline is today's S&P 500 and the slice was selected from the Dec 2026 Wikipedia S&P MidCap 400 / S&P SmallCap 600 lists, ranked by current dollar ADV. Names that were delisted, acquired, or dropped from the indices since 2024 are missing, which flatters the absolute results; the liquidity ranking adds a further look-ahead favouring the slice. The direction of the expanded-vs-baseline comparison stands, but its magnitude is flattered by an unquantified amount: the liquidity ranking is differential bias favouring the slice, and small/mid-cap delisting and index-drop rates need not match large-cap, so the delta should not be read as clean, and neither level as achievable in real time.")


# Issue #182: the recorded Dec 10, 2026 measurement, as a deliberate
# second copy used ONLY to gate the Dec-10 conclusions below. The
# signature defaults remain the single source for the figures a plain
# re-run emits; this tuple exists so editing those defaults to a fresh
# measurement cannot re-emit the Dec-10 conclusions attached to new
# figures (the gate compares against the record, not the defaults).
DEC10_SCREEN_MEASUREMENT = (8.5, 'Dec 10, 2026', 721, 706, 11, 2, 0, 2)


def screen_runtime_bullet(seconds=8.5, date='Dec 10, 2026', symbols=721,
                          screened=706, no_data=11, stale=2,
                          below_floor=0, banned=2):
    """The report's screen-runtime bullet, built from the measured
    figures passed to the driver (issue #103: no hand-edited report).

    These signature defaults are the SINGLE source of truth for the
    Dec 10, 2026 measurement (issue #144): the argparse options default
    to None and fall through to them (screen_bullet_from_args), so a
    plain re-run cannot diverge from the committed report through a
    second copy of the figures.

    The counts must account for every symbol: screened + no-data +
    stale + below-floor + banned == symbols. The banned names
    (TSLA/NVDA) are in the universe file but excluded by screen.py
    before scoring, which is why the Dec 10 counts summed to 719 of
    721 before they were named (issue #144).

    The closing conclusions are Dec-10-specific observations, not
    consequences of the figures, so they are emitted only for the
    exact Dec 10 measurement; a fresh measurement gets the figures
    alone rather than stale conclusions (issue #144)."""
    # Issue #182: a negative count can satisfy the identity below
    # (e.g. screened=718, no_data=-1) and emit nonsense; reject any
    # negative count before checking the sum.
    counts = {'symbols': symbols, 'screened': screened,
              'no_data': no_data, 'stale': stale,
              'below_floor': below_floor, 'banned': banned}
    negative = {k: v for k, v in counts.items() if v < 0}
    if negative:
        raise ValueError(
            f'screen counts must be non-negative: {negative}')
    accounted = screened + no_data + stale + below_floor + banned
    if accounted != symbols:
        raise ValueError(
            f'screen counts do not add up: {screened} screened + '
            f'{no_data} no-data + {stale} stale + {below_floor} '
            f'below-floor + {banned} banned = {accounted}, '
            f'not {symbols} symbols')
    bullet = ('- Screen runtime on the expanded universe: '
              f'{seconds:g}s for the full {symbols}-symbol screen '
              f'({date}, pre-market; {screened} screened, {no_data} '
              f'no-data, {stale} stale, {below_floor} below the '
              f'liquidity floor, {banned} banned excluded)')
    # Dec 10, 2026 conclusions — see docstring. Gated on the exact
    # recorded measurement (DEC10_SCREEN_MEASUREMENT, issue #182):
    # comparing against the signature defaults would let an edit to
    # those defaults re-emit these conclusions on new figures.
    if (seconds, date, symbols, screened, no_data, stale,
            below_floor, banned) == DEC10_SCREEN_MEASUREMENT:
        bullet += (' — the 200 extra names cost nothing measurable; '
                   'the fetch is batched and the scoring is '
                   'per-symbol. All 200 slice names returned fresh '
                   'bars and passed the floor live.')
    else:
        bullet += '.'
    return bullet


def parse_args(argv=None):
    """CLI options. The --screen-* figures default to None and fall
    through to screen_runtime_bullet()'s defaults — the single source
    of truth for the Dec 10, 2026 measurement (issue #144)."""
    ap = argparse.ArgumentParser(
        description='Issue #92 expanded-universe walk-forward comparison.')
    ap.add_argument('--report', default=REPORT)
    ap.add_argument('--screen-runtime-seconds', type=float, default=None,
                    help='measured full-screen runtime (default: the '
                         'Dec 10, 2026 measurement in the report)')
    ap.add_argument('--screen-date', default=None)
    ap.add_argument('--screen-symbols', type=int, default=None)
    ap.add_argument('--screen-screened', type=int, default=None)
    ap.add_argument('--screen-no-data', type=int, default=None)
    ap.add_argument('--screen-stale', type=int, default=None)
    ap.add_argument('--screen-below-floor', type=int, default=None)
    ap.add_argument('--screen-banned', type=int, default=None)
    return ap.parse_args(argv)


def screen_bullet_from_args(args):
    """The screen-runtime bullet for parsed CLI args: only options
    actually passed override the function's defaults (issue #144)."""
    figures = {
        'seconds': args.screen_runtime_seconds,
        'date': args.screen_date,
        'symbols': args.screen_symbols,
        'screened': args.screen_screened,
        'no_data': args.screen_no_data,
        'stale': args.screen_stale,
        'below_floor': args.screen_below_floor,
        'banned': args.screen_banned,
    }
    return screen_runtime_bullet(
        **{k: v for k, v in figures.items() if v is not None})


# Issue #178: verdict wording and report prose are built from
# their figures. Helper defaults are the recorded #92 selection
# (the driver does not re-select the slice or re-measure spreads),
# so a plain re-run reproduces the committed report; different
# figures recompute/flip the wording. Where the driver knows a
# figure (cache/slice sizes, slice bar counts, summaries), main()
# passes the computed value.

def verdict_and_why(slice_net, pf_gap, exp_pf, base_pf):
    """Pre-registered verdict + why. Issue #178: the DEGRADE why
    names only the disjunct(s) that actually hold — the rule is an
    OR, so asserting both when one holds misstates the evidence."""
    if slice_net >= 0 and pf_gap >= -0.05:
        return 'HOLD', (f"slice-name trades net ${slice_net:+,.2f} "
                        f"(>= $0) and expanded D1 pf_net "
                        f"{exp_pf:.2f} is within 0.05 of "
                        f"baseline {base_pf:.2f}")
    if slice_net < -100 or pf_gap < -0.10:
        net_clause = (f"slice-name trades net ${slice_net:+,.2f} "
                      f"(< -$100)")
        pf_clause = (f"expanded D1 pf_net {exp_pf:.2f} is more "
                     f"than 0.10 below baseline {base_pf:.2f}")
        if slice_net < -100 and pf_gap < -0.10:
            why = f"{net_clause} or {pf_clause}"
        elif slice_net < -100:
            why = (f"{net_clause}; expanded D1 pf_net {exp_pf:.2f} "
                   f"is not more than 0.10 below baseline "
                   f"{base_pf:.2f} (gap {pf_gap:+.2f})")
        else:
            why = (f"{pf_clause} (gap {pf_gap:+.2f}); slice-name "
                   f"trades net ${slice_net:+,.2f} is not below "
                   f"-$100")
        return 'DEGRADE', why
    return 'MIXED', (f"slice-name trades net ${slice_net:+,.2f}; "
                     f"expanded D1 pf_net {exp_pf:.2f} vs "
                     f"baseline {base_pf:.2f} (gap {pf_gap:+.2f})")


def slice_character_line(slice_n=200, adv_max_m=558.6,
                         adv_min_m=109.3, floor_m=5.0,
                         floor_failed=23, floor_tested=977,
                         candidates=983, no_bars=6, passed=954,
                         half_spread_bp=15.0,
                         measured_half_spread_bp=None):
    """Slice-character paragraph. The recorded paragraph is
    emitted only for the exact recorded selection figures; other
    figures get wording computed from them (floor-binds strength
    from the failed share, conservatism from a measured spread
    when given, else from how far the kept ADV range sits above
    the floor)."""
    recorded = (200, 558.6, 109.3, 5.0, 23, 977, 983, 6, 954, 15.0,
                None)
    if (slice_n, adv_max_m, adv_min_m, floor_m, floor_failed,
            floor_tested, candidates, no_bars, passed,
            half_spread_bp,
            measured_half_spread_bp) == recorded:
        return ('The slice is the 200 most liquid S&P MidCap 400 / '
                'S&P SmallCap 600 names: kept dollar-ADV range '
                '$558.6M down to $109.3M/day. That is the liquid end '
                'of mid-caps, not the thin tail — the $5M floor barely '
                'binds: 23 of the 977 floor-tested candidates '
                'failed it; 983 candidates in total, 6 had no usable '
                'bars and were excluded before the floor test, 954 '
                'passed. The 15bp '
                'small-cap half-spread is therefore conservative for '
                'these names: their true spreads are likely tighter. '
                'A later slice reaching down the ladder (the $5–50M '
                'ADV band) would test the niche-news thesis more '
                'directly, but it needs wider spreads and a gap-risk '
                'read first — filed as follow-up issue #101, not '
                'decided here.')
    if adv_min_m >= 10.0 * floor_m:
        liquid = ('That is the liquid end of mid-caps, not the '
                  'thin tail')
    elif adv_min_m > floor_m:
        liquid = 'That reaches toward the thin tail of mid-caps'
    else:
        liquid = 'That is the thin tail of mid-caps'
    failed_share = (floor_failed / floor_tested) if floor_tested else 0.0
    if failed_share < 0.05:
        binds = 'barely binds'
    elif failed_share < 0.20:
        binds = 'binds for a minority of candidates'
    else:
        binds = 'binds materially'
    if measured_half_spread_bp is not None:
        if measured_half_spread_bp < half_spread_bp:
            spread_clause = (
                f'The {half_spread_bp:g}bp small-cap half-spread is '
                f'therefore conservative for these names: measured '
                f'spreads ({measured_half_spread_bp:g}bp half) are '
                f'tighter.')
        elif measured_half_spread_bp > half_spread_bp:
            spread_clause = (
                f'The {half_spread_bp:g}bp small-cap half-spread is '
                f'therefore NOT conservative for these names: '
                f'measured spreads ({measured_half_spread_bp:g}bp '
                f'half) are wider, so their true spreads are likely '
                f'wider than assumed.')
        else:
            spread_clause = (
                f'The {half_spread_bp:g}bp small-cap half-spread '
                f'matches the measured spread for these names '
                f'({measured_half_spread_bp:g}bp half).')
    elif adv_min_m >= 10.0 * floor_m:
        spread_clause = (
            f'The {half_spread_bp:g}bp small-cap half-spread is '
            f'therefore conservative for these names: their true '
            f'spreads are likely tighter.')
    else:
        spread_clause = (
            f'The {half_spread_bp:g}bp small-cap half-spread '
            f'cannot be called conservative for these names on ADV '
            f'alone: the kept range reaches ${adv_min_m:.1f}M/day, '
            f'close to the ${floor_m:g}M floor, and no measured '
            f'spread is recorded here.')
    return (f'The slice is the {slice_n} most liquid S&P MidCap 400 '
            f'/ S&P SmallCap 600 names: kept dollar-ADV range '
            f'${adv_max_m:.1f}M down to ${adv_min_m:.1f}M/day. '
            f'{liquid} — the ${floor_m:g}M floor {binds}: '
            f'{floor_failed} of the {floor_tested} floor-tested '
            f'candidates failed it; {candidates} candidates in '
            f'total, {no_bars} had no usable bars and were excluded '
            f'before the floor test, {passed} passed. '
            f'{spread_clause} A later slice reaching down the '
            f'ladder (the $5–50M ADV band) would test the '
            f'niche-news thesis more directly, but it needs wider '
            f'spreads and a gap-risk read first — filed as '
            f'follow-up issue #101, not decided here.')


RECORDED_RATIO_NEAR_GAPS = (('BILL', '2025-02-07'),
                            ('CORT', '2024-01-02'),
                            ('GME', '2024-05-13'),
                            ('HIMS', '2026-03-09'))


def bars_bullet(gaps=RECORDED_RATIO_NEAR_GAPS,
                slice_bar_counts=(373, 776, 776)):
    """Method-notes bars bullet, built from the gap list and the
    slice bar counts (main computes the counts from the expanded
    cache; the gap list is the recorded fetch finding)."""
    head = (f'- Bars: split-adjusted Alpaca, 2023-11-01 → '
            f'{SIM_END}, merged into both caches; ')
    if gaps:
        named = ', '.join(f'{sym} {date}' for sym, date in gaps)
        gap_clause = (f'{len(gaps)} ratio-near gaps found in the '
                      f'already-adjusted bars ({named}) — real '
                      f'moves, left untouched.')
    elif gaps is None:
        gap_clause = ('ratio-near gap count not recorded by this '
                      'driver for this slice.')
    else:
        gap_clause = ('no ratio-near gaps found in the '
                      'already-adjusted bars.')
    if slice_bar_counts is None:
        return head + gap_clause
    lo, med, hi = slice_bar_counts
    return (head + gap_clause + f' Slice bars min/median/max: '
            f'{lo:g}/{med:g}/{hi:g}.')


def build_report_lines(base, exp, dec, dec_gross, verdict,
                       verdict_why, screen_bullet, universe_n=521,
                       slice_n=200, expanded_symbols=722,
                       expanded_bars=556695,
                       recorded_selection=True, slice_stats=None,
                       slice_bar_counts=(373, 776, 776)):
    """Report lines for the #92 comparison (pure). Counts come
    from the caller; the recorded selection figures/gap list are
    emitted only when recorded_selection says this run's slice is
    the recorded one (main checks the slice size)."""
    d1_base = base[('D1', 'crypto-model')]
    d1_exp = exp[('D1', 'smallcap-model')]
    d1_exp_crypto = exp[('D1', 'crypto-model')]
    lines = []
    lines.append('# Issue #92 — expanded-universe walk-forward comparison')
    lines.append('')
    lines.append(f'Baseline: {universe_n}-name universe (S&P 500 + '
                 f'extras), bars_cache_2024_2026_adj.json at sha256 '
                 f'`{BASELINE_SHA256[:12]}…` (pristine, '
                 f'manifest-checked).')
    lines.append(f'Expanded: baseline + the {slice_n}-name '
                 f'small/mid-cap slice (universe_smallcap.txt), '
                 f'{expanded_symbols} symbols, '
                 f'{expanded_bars:,} bars.')
    lines.append(f'Window: {SIM_START} → {SIM_END}, $2,000 flat, '
                 f'live V-A rules (Chandelier removed). Score-only '
                 f'entries — the V2 news-gated variant is not run: '
                 f'the news cache has no coverage for the new names '
                 f'and unknown (date, symbol) counts as a veto.')
    lines.append('')
    lines.append('## Verdict: %s' % verdict)
    lines.append('')
    lines.append(verdict_why + '.')
    lines.append('')
    lines.append('## D1 (skip over-cap buys — the release-gate variant)')
    lines.append('')
    lines.append('| Run | End value | Realized (gross) | Cost | '
                 'Realized (net) | PF (net) | Win rate | Buys | '
                 'Closed | Max DD |')
    lines.append('|---|---|---|---|---|---|---|---|---|---|')
    lines.append(_row(
        'Baseline, crypto model (%gbp crypto / %gbp eq)'
        % (CRYPTO_SPREAD_MODEL.crypto_half_spread_bps,
           CRYPTO_SPREAD_MODEL.half_spread_bps), d1_base))
    lines.append(_row(
        'Expanded, crypto model (slice at %gbp — universe effect '
        'only)' % CRYPTO_SPREAD_MODEL.smallcap_half_spread_bps,
        d1_exp_crypto))
    lines.append(_row(
        'Expanded, small-cap model (slice at %gbp — honest costs)'
        % SMALLCAP_SPREAD_MODEL.smallcap_half_spread_bps, d1_exp))
    lines.append('')
    lines.append('## V1 (live rules — shrink over-cap buys)')
    lines.append('')
    lines.append('| Run | End value | Realized (gross) | Cost | '
                 'Realized (net) | PF (net) | Win rate | Buys | '
                 'Closed | Max DD |')
    lines.append('|---|---|---|---|---|---|---|---|---|---|')
    lines.append(_row('Baseline, crypto model',
                      base[('V1', 'crypto-model')]))
    lines.append(_row('Expanded, crypto model',
                      exp[('V1', 'crypto-model')]))
    lines.append(_row('Expanded, small-cap model',
                      exp[('V1', 'smallcap-model')]))
    lines.append('')
    lines.append('## Decomposition — expanded D1, small-cap model')
    lines.append('')
    lines.append('Closed positions split by slice membership '
                 '(net = gross realized − round-trip cost):')
    lines.append('')
    lines.append('| Trades | n | Gross | Cost | Net | Wins | '
                 'Gap-loss $ | Gap exits | TP5 exits |')
    lines.append('|---|---|---|---|---|---|---|---|---|')
    for label in ('slice', 'old'):
        d = dec[label]
        lines.append(f"| {label} | {d['n']} | ${d['gross']:+,.2f} | "
                     f"${d['cost']:,.2f} | ${d['net']:+,.2f} | "
                     f"{d['wins']} | ${d['gap_loss']:+,.2f} | "
                     f"{d['gap_n']} | {d['tp5_n']} |")
    lines.append('')
    lines.append('Same split on the gross (cost-free) run, for reference: '
                 f"slice gross ${dec_gross['slice']['gross']:+,.2f} on "
                 f"{dec_gross['slice']['n']} trades, old gross "
                 f"${dec_gross['old']['gross']:+,.2f} on "
                 f"{dec_gross['old']['n']} trades.")
    lines.append('')
    lines.append('## Slice character')
    lines.append('')
    if recorded_selection:
        lines.append(slice_character_line(
            slice_n=slice_n,
            half_spread_bp=(
                SMALLCAP_SPREAD_MODEL.smallcap_half_spread_bps),
            **(slice_stats or {})))
    else:
        lines.append(
            'Slice selection figures for this slice were not '
            'recorded by this driver (the recorded figures describe '
            'the original slice); re-run the selection before '
            'quoting a kept ADV range or candidate counts for it.')
    lines.append('')
    lines.append('## Method notes')
    lines.append('')
    selection = ('- Selection: fetch_smallcap_slice.py (Wikipedia '
                 'S&P 400/600 lists, dedupe, $5.00 / $5M floor, '
                 f'top {slice_n} by dollar ADV).')
    if recorded_selection:
        # Determinism was verified for the recorded selection only.
        selection += (' Selection is deterministic: the '
                      '--select-only run and the full run picked '
                      f'the same {slice_n}.')
    lines.append(selection)
    lines.append(SURVIVORSHIP_BULLET)
    lines.append(bars_bullet(
        gaps=(RECORDED_RATIO_NEAR_GAPS if recorded_selection
              else None),
        slice_bar_counts=slice_bar_counts))
    lines.append('- Costs are a diagnostic overlay: they change no fill, '
                 'no cash balance and no gross realized P&L, so the '
                 'gross runs reproduce their controls exactly.')
    lines.append(screen_bullet)
    lines.append('')
    return lines


def main(argv=None):
    args = parse_args(argv)

    slice_syms = load_slice(SLICE_FILE)
    slice_set = set(slice_syms)
    log(f'slice: {len(slice_set)} symbols')

    base, base_cache = run_cache(BASELINE_CACHE, BASELINE_DB, set(),
                                 'baseline')
    exp, exp_cache = run_cache(EXPANDED_CACHE, EXPANDED_DB, slice_set,
                               'expanded')

    d1_base = base[('D1', 'crypto-model')]
    d1_exp = exp[('D1', 'smallcap-model')]
    dec = decompose(exp[('D1', 'res-smallcap')], slice_set)
    dec_gross = decompose(exp[('D1', 'res')], slice_set)

    # Pre-registered verdict (see module docstring).
    slice_net = dec['slice']['net']
    pf_gap = d1_exp['pf_net'] - d1_base['pf_net']
    verdict, verdict_why = verdict_and_why(
        slice_net, pf_gap, d1_exp['pf_net'], d1_base['pf_net'])

    slice_bar_counts = [len(exp_cache['symbols'][s])
                        for s in slice_set
                        if s in exp_cache['symbols']]
    lines = build_report_lines(
        base, exp, dec, dec_gross, verdict, verdict_why,
        screen_bullet_from_args(args),
        # Universe names exclude the SPY benchmark symbol the cache
        # carries on top of universe.txt.
        universe_n=(len(base_cache['symbols'])
                    - (1 if 'SPY' in base_cache['symbols'] else 0)),
        slice_n=len(slice_set),
        expanded_symbols=len(exp_cache['symbols']),
        expanded_bars=sum(len(bars)
                          for bars in exp_cache['symbols'].values()),
        recorded_selection=(len(slice_set) == 200),
        slice_bar_counts=((min(slice_bar_counts),
                           statistics.median(slice_bar_counts),
                           max(slice_bar_counts))
                          if slice_bar_counts else None))
    with open(args.report, 'w') as f:
        f.write('\n'.join(lines))
    log(f'report written to {args.report}')

    write_tradelog(os.path.join(
        HERE, 'backtest-issue92-baseline-d1-trades.csv'),
        base[('D1', 'res')]['events'])
    write_tradelog(os.path.join(
        HERE, 'backtest-issue92-expanded-d1-trades.csv'),
        exp[('D1', 'res')]['events'])
    write_tradelog(os.path.join(
        HERE, 'backtest-issue92-baseline-v1-trades.csv'),
        base[('V1', 'res')]['events'])
    write_tradelog(os.path.join(
        HERE, 'backtest-issue92-expanded-v1-trades.csv'),
        exp[('V1', 'res')]['events'])
    log('trade logs written')
    log(f"D1 baseline net ${d1_base['realized_net']:+,.2f} PF(net) "
        f"{d1_base['pf_net']:.2f}; expanded net "
        f"${d1_exp['realized_net']:+,.2f} PF(net) {d1_exp['pf_net']:.2f}; "
        f"slice net ${slice_net:+,.2f}; verdict {verdict}")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
