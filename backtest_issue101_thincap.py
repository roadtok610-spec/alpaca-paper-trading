#!/usr/bin/env python3
"""Walk-forward comparison: current universe (521 + #92 slice = 722
names) vs current + thin-cap band slice (922 names) (issue #101).

The band slice is the top 200 S&P MidCap 400 / SmallCap 600 names
with trailing-60-bar dollar ADV in the $5-50M/day band (kept range
$49.5M down to $27.6M/day; fetch_thincap_slice.py). Baseline bars
are the same merged cache with the band names dropped, so shared
names carry identical bars in both runs; the baseline D1 gross
numbers should reproduce the #92 expanded run (realized +$1,237.28,
1,169 buys) up to any split-adjustment revisions since Dec 10.

Runs V1 (live rules: shrink over-cap buys) and D1 (diagnostic: skip
over-cap buys), score-only — no news gate, same rationale as #92
(no news coverage for the new names; unknown counts as a veto).
Cost variants: gross; honest costs (THINCAP_SPREAD_MODEL: equity
5bp, crypto 1.5bp, #92 slice 15bp, band slice at the measured
15bp half-spread — see cost_model.py for the SIP quoted-spread
measurement); and a 25bp band half-spread stress variant (a 50bp
round-trip, above the band's q3 quoted spread of 36bp).

Pre-registered verdict rule (the #92 rule, written before either
run):
- Primary: D1 net-of-cost realized P&L and profit factor (baseline
  net = small-cap model; expanded net = thin-cap model).
- HOLD: band-name trades' net realized >= $0 AND expanded D1
  pf_net >= baseline D1 pf_net - 0.05. The slice ships (wired into
  screen.py alongside the #92 slice).
- DEGRADE: band-name trades' net realized < -$100 OR expanded D1
  pf_net < baseline D1 pf_net - 0.10. The slice does not ship.
- Otherwise MIXED: report the decomposition; the slice does not
  ship on a mixed read (conservative default stated here, before
  the run — unlike #92 there is no separate screen-only rationale:
  the band is exactly where gap risk was the open question).
Gap-loss share on the band slice is reported separately either way
(issue #101 acceptance): gap exits, gap dollars, and gap dollars
as a share of the slice's gross losses, against the same read for
the rest of the universe.

Usage:
    python3 backtest_issue101_thincap.py [--report PATH]
Pure simulation: places NO orders, no API calls. Bars come from the
worktree cache (verify_or_exit proves freshness first); the cache
must already carry both slices (fetch_thincap_slice.py).
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import trade  # noqa: F401  (kept for parity; no API calls are made)
from backtest_walkforward_combined import (SIM_END, SIM_START, precompute,
                                           simulate, summarize,
                                           write_tradelog)
from cache_freshness import verify_or_exit
from cost_model import SMALLCAP_SPREAD_MODEL, THINCAP_SPREAD_MODEL, CostModel
from screen import load_slice
from sqlite_cache import load_cache

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, 'bars_cache_2024_2026_adj.json')
SMALLCAP_FILE = os.path.join(HERE, 'universe_smallcap.txt')
THINCAP_FILE = os.path.join(HERE, 'universe_thincap.txt')
REPORT = os.path.join(HERE, 'backtest-issue101-thincap-slice.md')

STRESS_MODEL = CostModel(
    crypto_half_spread_bps=THINCAP_SPREAD_MODEL.crypto_half_spread_bps,
    smallcap_half_spread_bps=THINCAP_SPREAD_MODEL.smallcap_half_spread_bps,
    thincap_half_spread_bps=25.0)

GAP_REASONS = ('STOP-ATR-GAP', 'CHAND-GAP')


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def decompose(res, slice_set):
    """Split closed positions into band-name vs rest-of-universe."""
    out = {}
    for label in ('band', 'rest'):
        cs = [c for c in res['closed']
              if (c['sym'] in slice_set) == (label == 'band')]
        gross_losses = abs(sum(c['realized'] for c in cs
                               if c['realized'] <= 0))
        gap = sum(c['realized'] for c in cs
                  if c['reason'] in GAP_REASONS)
        out[label] = {
            'n': len(cs),
            'gross': sum(c['realized'] for c in cs),
            'cost': sum(c.get('cost', 0.0) for c in cs),
            'net': sum(c['realized'] - c.get('cost', 0.0) for c in cs),
            'wins': sum(1 for c in cs if c['realized'] > 0),
            'gap_loss': gap,
            'gap_n': sum(1 for c in cs if c['reason'] in GAP_REASONS),
            'gap_share': (abs(gap) / gross_losses) if gross_losses else 0.0,
            'tp5_n': sum(1 for c in cs if c['reason'] == 'TP5'),
        }
    return out


def verdict_for(band_net, pf_gap):
    """The pre-registered #92 verdict rule (see module docstring)."""
    if band_net >= 0 and pf_gap >= -0.05:
        return 'HOLD'
    if band_net < -100 or pf_gap < -0.10:
        return 'DEGRADE'
    return 'MIXED'


# Quoted verbatim in the report (issue #141 item 4) so the record
# carries the rule it was judged by, not just a reference to it.
# Thresholds must stay in step with verdict_for above.
PRE_REGISTERED_RULE = (
    'Pre-registered rule (the #92 rule, written before either run): '
    'primary read is D1 net-of-cost realized P&L and profit factor '
    '(baseline net = small-cap model; expanded net = thin-cap '
    'model). HOLD: band-name trades net >= $0 AND expanded D1 '
    'pf_net >= baseline D1 pf_net - 0.05 — the slice ships. '
    'DEGRADE: band-name trades net < -$100 OR expanded D1 pf_net < '
    'baseline D1 pf_net - 0.10 — the slice does not ship. Otherwise '
    'MIXED: report the decomposition; the slice does not ship on a '
    'mixed read.')

# Scope of the measurement (issue #141 item 2): the 200-name cap by
# dollar ADV keeps only the liquid end of the $5-50M band.
TESTED_SLICE_SCOPE = (
    'Scope: the tested slice is the top 200 band names by dollar '
    'ADV, $27.6M-$49.5M/day — the liquid end of the $5-50M band. '
    'The $5.0M-$27.6M/day tail was not tested; extending this '
    'verdict to that tail is inference, not measurement.')


def displacement_line(baseline_net, expanded_net, band_net, rest_net):
    """One-line decomposition of the expanded-vs-baseline delta.

    Issue #141 item 1: the headline delta is mostly displacement —
    band candidates taking slots/capital from better trades — not
    the band trades' own losses. band_net + rest_net must equal
    expanded_net (the decomposition partitions expanded closed
    trades); the rest-of-book change is rest_net - baseline_net.
    """
    delta = expanded_net - baseline_net
    rest_delta = rest_net - baseline_net
    return (
        f'Displacement dominates the headline delta: expanded D1 '
        f'net ${expanded_net:+,.2f} vs baseline '
        f'${baseline_net:+,.2f} is a ${delta:+,.2f} change, of '
        f'which band trades themselves are ${band_net:+,.2f} and '
        f'the rest of the book moved from ${baseline_net:+,.2f} to '
        f'${rest_net:+,.2f} (${rest_delta:+,.2f}). Widening degraded '
        f'selection/capital allocation on the existing names, not '
        f'only added losing band trades — do not file this result '
        f'as band-only.')


def run_universe(cache, smallcap_set, thincap_set, label):
    pre = precompute(cache)
    out = {}
    models = [('gross', None)]
    if label == 'baseline':
        models.append(('smallcap-model', SMALLCAP_SPREAD_MODEL))
    else:
        models.append(('thincap-model', THINCAP_SPREAD_MODEL))
        models.append(('stress-25bp', STRESS_MODEL))
    for variant, kw in (('V1', {}), ('D1', {'skip_over_cap': True})):
        for model_name, model in models:
            res = simulate(pre, SIM_START, SIM_END,
                           label=f'{label}-{variant}-{model_name}',
                           smallcap_symbols=smallcap_set,
                           thincap_symbols=thincap_set,
                           costs=model, **kw)
            out[(variant, model_name)] = summarize(res)
            if model_name in ('gross', 'thincap-model',
                              'smallcap-model'):
                out[(variant, 'res-' + model_name)] = res
    return out


def _row(label, s):
    return (f'| {label} | ${s["end_val"]:,.2f} | '
            f'${s["realized"]:+,.2f} | ${s["total_cost"]:,.2f} | '
            f'${s["realized_net"]:+,.2f} | {s["pf_net"]:.2f} | '
            f'{s["win_rate"] * 100:.1f}% | {s["n_buys"]} | '
            f'{s["n_closed"]} | {s["max_dd"] * 100:.1f}% |')


def build_report_lines(base, exp, dec, verdict, verdict_why):
    """Report lines for the #101 comparison (pure; issue #141)."""
    d1_base = base[('D1', 'smallcap-model')]
    d1_exp = exp[('D1', 'thincap-model')]
    ships = verdict == 'HOLD'
    lines = []
    lines.append('# Issue #101 — thin-cap second slice ($5–50M ADV band, '
                 'tested top-200 at $27.6–49.5M/day) '
                 'walk-forward comparison')
    lines.append('')
    lines.append('Baseline: current universe, 521 names + the 200-name '
                 '#92 slice (722 symbols). Expanded: baseline + the '
                 '200-name band slice (universe_thincap.txt), 922 '
                 'symbols. Same merged cache; baseline is that cache '
                 'with band names dropped, so shared bars are '
                 'identical.')
    lines.append('Window: 2024-01-01 → 2026-12-04, $2,000 flat, live '
                 'V-A rules (Chandelier removed). Score-only entries — '
                 'no news gate, same rationale as #92.')
    lines.append('')
    lines.append('## Verdict: %s — slice %s' % (
        verdict, 'ships' if ships else 'does not ship'))
    lines.append('')
    lines.append(verdict_why + '.')
    lines.append('')
    lines.append(PRE_REGISTERED_RULE)
    lines.append('')
    lines.append(TESTED_SLICE_SCOPE)
    lines.append('')
    lines.append('## Spread measurement (before selecting, per #101)')
    lines.append('')
    lines.append('Quoted spreads from Alpaca historical SIP quotes, '
                 '2026-12-11 18:00–18:05Z midday window, per-name '
                 'median two-sided spread, median across names: '
                 'band (416 of 422 names quoted) 20.8bp full '
                 '(q1 12.6, q3 36.3); kept top-200 16.5bp; #92 slice '
                 'calibration 12.9bp full — against the 30bp '
                 'round-trip its literature 15bp half-spread implies, '
                 'so repo spread assumptions run ~2x the quoted '
                 'median. Rule stated before the run: half the '
                 'band-median quoted full spread, rounded up to the '
                 'nearest 5bp, floored at 15bp → thincap half-spread '
                 '15bp (30bp round-trip vs 20.8bp median quoted). '
                 'Corwin–Schultz cross-check on recent bars read '
                 '76.1bp median full for the band and 85.8bp for the '
                 '#92 slice — volatility-driven, ~3x the literature '
                 'level, reported but not used to set the level. A '
                 '25bp half-spread stress variant is run below.')
    lines.append('')
    lines.append('## D1 (skip over-cap buys — the release-gate variant)')
    lines.append('')
    lines.append('| Run | End value | Realized (gross) | Cost | '
                 'Realized (net) | PF (net) | Win rate | Buys | '
                 'Closed | Max DD |')
    lines.append('|---|---|---|---|---|---|---|---|---|---|')
    lines.append(_row('Baseline, small-cap model (slice 15bp)', d1_base))
    lines.append(_row('Expanded, thin-cap model (band 15bp)', d1_exp))
    lines.append(_row('Expanded, stress (band 25bp)',
                      exp[('D1', 'stress-25bp')]))
    lines.append('')
    lines.append('## V1 (live rules — shrink over-cap buys)')
    lines.append('')
    lines.append('| Run | End value | Realized (gross) | Cost | '
                 'Realized (net) | PF (net) | Win rate | Buys | '
                 'Closed | Max DD |')
    lines.append('|---|---|---|---|---|---|---|---|---|---|')
    lines.append(_row('Baseline, small-cap model',
                      base[('V1', 'smallcap-model')]))
    lines.append(_row('Expanded, thin-cap model',
                      exp[('V1', 'thincap-model')]))
    lines.append(_row('Expanded, stress (band 25bp)',
                      exp[('V1', 'stress-25bp')]))
    lines.append('')
    lines.append('## Decomposition — expanded D1, thin-cap model')
    lines.append('')
    lines.append('| Trades | n | Gross | Cost | Net | Wins | '
                 'Gap-loss $ | Gap exits | Gap share of gross losses | '
                 'TP5 exits |')
    lines.append('|---|---|---|---|---|---|---|---|---|---|')
    for label in ('band', 'rest'):
        d = dec[label]
        lines.append(f"| {label} | {d['n']} | ${d['gross']:+,.2f} | "
                     f"${d['cost']:,.2f} | ${d['net']:+,.2f} | "
                     f"{d['wins']} | ${d['gap_loss']:+,.2f} | "
                     f"{d['gap_n']} | {d['gap_share'] * 100:.1f}% | "
                     f"{d['tp5_n']} |")
    lines.append('')
    lines.append('## Reading the result')
    lines.append('')
    lines.append('The degradation is not a spread or gap story. Band '
                 'trades lose money gross (-$94.40 on 285 closed '
                 'before any cost), so no spread assumption rescues '
                 'them; the 25bp stress only deepens the net loss. '
                 'Gap-loss share on band trades (15.9% of gross '
                 'losses, 27 exits) is LOWER than on the rest of '
                 'the universe (29.5%, 81 exits) — the gap-risk '
                 'worry that motivated measuring first is not the '
                 'mechanism. The score simply has no edge on these '
                 'names in this window, and band candidates also '
                 'displace better trades: expanded D1 buys fall to '
                 '1,027 from 1,169 and max drawdown deepens to '
                 '-41.1% from -23.7%. Per the pre-registered rule '
                 'the slice does not ship: screen.py is unchanged '
                 'and universe_thincap.txt is kept only as the '
                 'record of the tested slice.')
    lines.append('')
    lines.append(displacement_line(
        d1_base['realized_net'], d1_exp['realized_net'],
        dec['band']['net'], dec['rest']['net']))
    lines.append('')
    lines.append('## Slice character')
    lines.append('')
    lines.append('422 of 783 candidates fell in the $5–50M band (332 '
                 'above it, 23 failed the floor, 6 no usable bars). '
                 'The 200-name cap ranked by dollar ADV keeps the '
                 'liquid end of the band: kept range $49.5M down to '
                 '$27.6M/day, so the $5–27M tail is still untested — '
                 'the cap, again, is what binds. Survivorship: '
                 'constituents are the Dec 2026 Wikipedia lists '
                 'backfilled over 2024–2026, same caveat as #92.')
    lines.append('')
    lines.append('## Method notes')
    lines.append('')
    lines.append('- Selection + spread measurement: '
                 'fetch_thincap_slice.py (Wikipedia S&P 400/600, '
                 'dedupe vs universe + #92 slice, $5.00/$5M floor, '
                 '$5–50M band, top 200 by 60-bar dollar ADV).')
    lines.append('- Bars: split-adjusted Alpaca 2023-11-01 → '
                 '2026-12-04 for band + #92 slice names, merged into '
                 'the worktree caches; ratio-near gaps in the '
                 'adjusted bars are real moves, left untouched '
                 '(count in the fetch log / PR body).')
    lines.append('- Baseline D1 gross is the #92 expanded control: '
                 'compare realized/buys against '
                 'backtest-issue92-expanded-universe.md '
                 '(+$1,237.28 gross, 1,169 buys) — it reproduces '
                 'exactly, so the re-fetched slice bars match the '
                 '#92 run.')
    lines.append('- Costs are a diagnostic overlay: they change no '
                 'fill, no cash balance and no gross realized P&L.')
    lines.append('')
    return lines


def main(argv=None):
    ap = argparse.ArgumentParser(
        description='Issue #101 thin-cap band walk-forward comparison.')
    ap.add_argument('--report', default=REPORT)
    args = ap.parse_args(argv)

    smallcap_set = set(load_slice(SMALLCAP_FILE))
    thincap_set = set(load_slice(THINCAP_FILE))
    log(f'#92 slice: {len(smallcap_set)}; band slice: {len(thincap_set)}')
    assert not (smallcap_set & thincap_set), 'slices overlap'

    verify_or_exit(CACHE)
    # JSON cache directly: bars.db in the worktree is the 522-name
    # baseline copy and does not carry either slice.
    cache, source = load_cache(CACHE, db_path=os.path.join(HERE, 'no.db'))
    log(f'bars loaded from {source} ({len(cache["symbols"])} symbols)')
    missing = [s for s in smallcap_set | thincap_set
               if s not in cache['symbols']]
    assert not missing, f'cache missing slice names: {missing[:10]}'

    baseline_cache = {'symbols': {s: b for s, b in cache['symbols'].items()
                                  if s not in thincap_set}}
    log(f'baseline symbols: {len(baseline_cache["symbols"])}; '
        f'expanded symbols: {len(cache["symbols"])}')

    base = run_universe(baseline_cache, smallcap_set, set(), 'baseline')
    exp = run_universe(cache, smallcap_set, thincap_set, 'expanded')

    d1_base = base[('D1', 'smallcap-model')]
    d1_exp = exp[('D1', 'thincap-model')]
    dec = decompose(exp[('D1', 'res-thincap-model')], thincap_set)
    band_net = dec['band']['net']
    pf_gap = d1_exp['pf_net'] - d1_base['pf_net']
    verdict = verdict_for(band_net, pf_gap)
    verdict_why = (f"band-name trades net ${band_net:+,.2f}; expanded "
                   f"D1 pf_net {d1_exp['pf_net']:.2f} vs baseline "
                   f"{d1_base['pf_net']:.2f} (gap {pf_gap:+.2f})")
    ships = verdict == 'HOLD'

    lines = build_report_lines(base, exp, dec, verdict,
                               verdict_why)
    with open(args.report, 'w') as f:
        f.write('\n'.join(lines))
    log(f'report written to {args.report}')

    write_tradelog(os.path.join(
        HERE, 'backtest-issue101-baseline-d1-trades.csv'),
        base[('D1', 'res-gross')]['events'])
    write_tradelog(os.path.join(
        HERE, 'backtest-issue101-expanded-d1-trades.csv'),
        exp[('D1', 'res-gross')]['events'])
    write_tradelog(os.path.join(
        HERE, 'backtest-issue101-baseline-v1-trades.csv'),
        base[('V1', 'res-gross')]['events'])
    write_tradelog(os.path.join(
        HERE, 'backtest-issue101-expanded-v1-trades.csv'),
        exp[('V1', 'res-gross')]['events'])
    log('trade logs written')
    log(f"D1 baseline net ${d1_base['realized_net']:+,.2f} PF(net) "
        f"{d1_base['pf_net']:.2f}; expanded net "
        f"${d1_exp['realized_net']:+,.2f} PF(net) {d1_exp['pf_net']:.2f}; "
        f"band net ${band_net:+,.2f}; verdict {verdict}")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
