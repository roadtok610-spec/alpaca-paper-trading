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
import math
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
# dollar ADV keeps only the liquid end of the $5-50M band. Issue
# #178: built from the slice figures (defaults are the recorded
# slice) so a different slice cannot inherit the recorded range.
def tested_slice_scope(cap=200, adv_min_m=27.6, adv_max_m=49.5,
                       band_low_m=5.0, band_high_m=50.0):
    head = (f'Scope: the tested slice is the top {cap} band names '
            f'by dollar ADV, ${adv_min_m:.1f}M-${adv_max_m:.1f}M/day')
    if adv_min_m > band_low_m:
        return (head + f' — the liquid end of the '
                f'${band_low_m:g}-{band_high_m:g}M band. '
                f'The ${band_low_m:.1f}M-${adv_min_m:.1f}M/day tail '
                f'was not tested; extending this verdict to that '
                f'tail is inference, not measurement.')
    return (head + f' — reaching the bottom of the '
            f'${band_low_m:g}-{band_high_m:g}M band, so there is no '
            f'untested lower tail within the band.')


TESTED_SLICE_SCOPE = tested_slice_scope()


def displacement_line(baseline_net, expanded_net, band_net, rest_net):
    """One-line decomposition of the expanded-vs-baseline delta.

    Issue #141 item 1: the headline delta is mostly displacement —
    band candidates taking slots/capital from better trades — not
    the band trades' own losses. band_net + rest_net must equal
    expanded_net (the decomposition partitions expanded closed
    trades); the rest-of-book change is rest_net - baseline_net.

    Issue #178: that reading is emitted only when the figures show
    it (headline down, band trades losing, and the rest-of-book
    move larger than the band component). Sign-flipped inputs get
    the decomposition with clauses computed from the signs and
    magnitudes, not the recorded conclusion.
    """
    assert abs(band_net + rest_net - expanded_net) < 0.02, (
        f'band ${band_net:+,.2f} + rest ${rest_net:+,.2f} != '
        f'expanded ${expanded_net:+,.2f}')
    delta = expanded_net - baseline_net
    rest_delta = rest_net - baseline_net
    figures = (
        f'expanded D1 net ${expanded_net:+,.2f} vs baseline '
        f'${baseline_net:+,.2f} is a ${delta:+,.2f} change, of '
        f'which band trades themselves are ${band_net:+,.2f} and '
        f'the rest of the book moved from ${baseline_net:+,.2f} to '
        f'${rest_net:+,.2f} (${rest_delta:+,.2f})')
    if (delta < 0 and band_net < 0 and rest_delta < 0
            and abs(rest_delta) > abs(band_net)):
        return (
            f'Displacement dominates the headline delta: {figures}. '
            f'Widening degraded selection/capital allocation on the '
            f'existing names, not only added losing band trades — '
            f'do not file this result as band-only.')
    if abs(rest_delta) > abs(band_net):
        larger = ('the rest-of-book move (displacement) is the '
                  'larger component')
    elif abs(band_net) > abs(rest_delta):
        larger = 'band trades themselves are the larger component'
    else:
        larger = ('the band and rest-of-book components are equal '
                  'in magnitude')
    if rest_delta < 0:
        rest_clause = ('the rest of the book moved against the '
                       'baseline')
    elif rest_delta > 0:
        rest_clause = 'the rest of the book improved on the baseline'
    else:
        rest_clause = 'the rest of the book was unchanged'
    if band_net < 0:
        band_clause = 'band trades themselves lost money net'
    elif band_net > 0:
        band_clause = 'band trades themselves made money net'
    else:
        band_clause = 'band trades themselves broke even net'
    return (f'Decomposition of the headline delta: {figures}. '
            f'Here {larger}: {rest_clause}, and {band_clause} — '
            f'do not file this result as band-only.')


# Issue #178: the report prose below is built from its figures.
# Helper defaults are the recorded #101 measurement/selection (the
# driver does not re-measure spreads or re-select the slice), so a
# plain re-run reproduces the committed report; different figures
# passed in recompute the wording instead of inheriting it. Where
# the driver itself knows a figure (universe/slice/cache counts,
# run summaries, decomposition, verdict), main() passes the
# computed value rather than relying on the default.

def universe_line(universe_n=521, smallcap_n=200,
                  baseline_symbols=722, thincap_n=200,
                  expanded_symbols=922):
    return (f'Baseline: current universe, {universe_n} names + the '
            f'{smallcap_n}-name #92 slice ({baseline_symbols} '
            f'symbols). Expanded: baseline + the {thincap_n}-name '
            f'band slice (universe_thincap.txt), '
            f'{expanded_symbols} symbols. Same merged cache; '
            f'baseline is that cache with band names dropped, so '
            f'shared bars are identical.')


def spread_measurement_line(cap=200, quoted=416, candidates=422,
                            band_median_bp=20.8, band_q1_bp=12.6,
                            band_q3_bp=36.3, kept_median_bp=16.5,
                            smallcap_median_bp=12.9,
                            literature_half_bp=15.0,
                            cs_band_bp=76.1, cs_smallcap_bp=85.8,
                            stress_half_bp=25.0):
    # The pre-stated rule (fetch_thincap_slice.thincap_half_spread_bps):
    # half the band median, rounded up to the nearest 5bp, floored
    # at 15bp.
    derived = max(15.0, math.ceil(band_median_bp / 2.0 / 5.0) * 5.0)
    ratio = (2.0 * literature_half_bp) / smallcap_median_bp
    if ratio >= 1.0:
        ratio_clause = (f'so repo spread assumptions run '
                        f'~{ratio:.0f}x the quoted median')
    else:
        ratio_clause = (f'so repo spread assumptions run below the '
                        f'quoted median (~{ratio:.1f}x it)')
    cs_ratio = ((cs_band_bp + cs_smallcap_bp) / 2.0
                / (2.0 * literature_half_bp))
    cs_clause = (f'~{cs_ratio:.0f}x' if cs_ratio >= 0.5
                 else f'~{cs_ratio:.1f}x')
    return (
        f'Quoted spreads from Alpaca historical SIP quotes, '
        f'2026-12-11 18:00–18:05Z midday window, per-name median '
        f'two-sided spread, median across names: band ({quoted} of '
        f'{candidates} names quoted) {band_median_bp:.1f}bp full '
        f'(q1 {band_q1_bp:.1f}, q3 {band_q3_bp:.1f}); kept '
        f'top-{cap} {kept_median_bp:.1f}bp; #92 slice calibration '
        f'{smallcap_median_bp:.1f}bp full — against the '
        f'{2.0 * literature_half_bp:g}bp round-trip its literature '
        f'{literature_half_bp:g}bp half-spread implies, '
        f'{ratio_clause}. Rule stated before the run: half the '
        f'band-median quoted full spread, rounded up to the nearest '
        f'5bp, floored at 15bp → thincap half-spread {derived:g}bp '
        f'({2.0 * derived:g}bp round-trip vs '
        f'{band_median_bp:.1f}bp median quoted). Corwin–Schultz '
        f'cross-check on recent bars read {cs_band_bp:.1f}bp median '
        f'full for the band and {cs_smallcap_bp:.1f}bp for the #92 '
        f'slice — volatility-driven, {cs_clause} the literature '
        f'level, reported but not used to set the level. A '
        f'{stress_half_bp:g}bp half-spread stress variant is run '
        f'below.')


def reading_line(d1_base, d1_exp, d1_stress, dec, verdict):
    """'Reading the result' paragraph, clauses computed from the
    run summaries/decomposition/verdict (issue #178). The recorded
    wording is emitted only when every clause it asserts holds."""
    band, rest = dec['band'], dec['rest']
    stress_bp = STRESS_MODEL.thincap_half_spread_bps
    if (verdict == 'DEGRADE' and band['gross'] < 0
            and band['gap_share'] < rest['gap_share']
            and d1_stress['realized_net'] < d1_exp['realized_net']
            and d1_exp['n_buys'] < d1_base['n_buys']
            and d1_exp['max_dd'] < d1_base['max_dd']):
        return (
            f'The degradation is not a spread or gap story. Band '
            f'trades lose money gross (-${abs(band["gross"]):,.2f} '
            f'on {band["n"]} closed before any cost), so no spread '
            f'assumption rescues them; the {stress_bp:g}bp stress '
            f'only deepens the net loss. Gap-loss share on band '
            f'trades ({band["gap_share"] * 100:.1f}% of gross '
            f'losses, {band["gap_n"]} exits) is LOWER than on the '
            f'rest of the universe '
            f'({rest["gap_share"] * 100:.1f}%, {rest["gap_n"]} '
            f'exits) — the gap-risk worry that motivated measuring '
            f'first is not the mechanism. The score simply has no '
            f'edge on these names in this window, and band '
            f'candidates also displace better trades: expanded D1 '
            f'buys fall to {d1_exp["n_buys"]:,} from '
            f'{d1_base["n_buys"]:,} and max drawdown deepens to '
            f'{d1_exp["max_dd"] * 100:.1f}% from '
            f'{d1_base["max_dd"] * 100:.1f}%. Per the '
            f'pre-registered rule the slice does not ship: '
            f'screen.py is unchanged and universe_thincap.txt is '
            f'kept only as the record of the tested slice.')
    if verdict == 'HOLD':
        opening = 'The slice holds up on this read.'
    elif verdict == 'MIXED':
        opening = ('The read is mixed, so the pre-registered rule '
                   'does not ship the slice on this evidence.')
    else:
        opening = 'The degradation is in the clauses below.'
    if band['gross'] < 0:
        gross_clause = (
            f'Band trades lose money gross '
            f'(-${abs(band["gross"]):,.2f} on {band["n"]} closed '
            f'before any cost), so no spread assumption rescues '
            f'them')
        edge_clause = ('the score shows no gross edge on these '
                       'names in this window')
    elif band['gross'] > 0:
        gross_clause = (
            f'Band trades make money gross '
            f'(+${band["gross"]:,.2f} on {band["n"]} closed before '
            f'any cost), so the spread assumption matters to '
            f'whether they stay positive net')
        edge_clause = ('the score shows a gross edge on these '
                       'names in this window')
    else:
        gross_clause = (
            f'Band trades break even gross ($0.00 on {band["n"]} '
            f'closed before any cost), so any spread assumption '
            f'puts them net negative')
        edge_clause = ('the score shows no gross edge on these '
                       'names in this window')
    if d1_stress['realized_net'] < d1_exp['realized_net']:
        stress_clause = (f'the {stress_bp:g}bp stress deepens the '
                         f'net result '
                         f'(${d1_stress["realized_net"]:+,.2f} vs '
                         f'${d1_exp["realized_net"]:+,.2f})')
    elif d1_stress['realized_net'] > d1_exp['realized_net']:
        stress_clause = (f'the {stress_bp:g}bp stress net is '
                         f'higher than the base net '
                         f'(${d1_stress["realized_net"]:+,.2f} vs '
                         f'${d1_exp["realized_net"]:+,.2f})')
    else:
        stress_clause = (f'the {stress_bp:g}bp stress leaves the '
                         f'net result unchanged '
                         f'(${d1_exp["realized_net"]:+,.2f})')
    if band['gap_share'] < rest['gap_share']:
        gap_word = 'LOWER than'
    elif band['gap_share'] > rest['gap_share']:
        gap_word = 'HIGHER than'
    else:
        gap_word = 'the same as'
    gap_clause = (
        f'Gap-loss share on band trades '
        f'({band["gap_share"] * 100:.1f}% of gross losses, '
        f'{band["gap_n"]} exits) is {gap_word} on the rest of the '
        f'universe ({rest["gap_share"] * 100:.1f}%, '
        f'{rest["gap_n"]} exits)')
    if d1_exp['n_buys'] < d1_base['n_buys']:
        buys_clause = (f'expanded D1 buys fall to '
                       f'{d1_exp["n_buys"]:,} from '
                       f'{d1_base["n_buys"]:,}')
    elif d1_exp['n_buys'] > d1_base['n_buys']:
        buys_clause = (f'expanded D1 buys rise to '
                       f'{d1_exp["n_buys"]:,} from '
                       f'{d1_base["n_buys"]:,}')
    else:
        buys_clause = (f'expanded D1 buys stay at '
                       f'{d1_exp["n_buys"]:,}')
    if d1_exp['max_dd'] < d1_base['max_dd']:
        dd_clause = (f'max drawdown deepens to '
                     f'{d1_exp["max_dd"] * 100:.1f}% from '
                     f'{d1_base["max_dd"] * 100:.1f}%')
    elif d1_exp['max_dd'] > d1_base['max_dd']:
        dd_clause = (f'max drawdown shallows to '
                     f'{d1_exp["max_dd"] * 100:.1f}% from '
                     f'{d1_base["max_dd"] * 100:.1f}%')
    else:
        dd_clause = (f'max drawdown stays at '
                     f'{d1_exp["max_dd"] * 100:.1f}%')
    if verdict == 'HOLD':
        ship_clause = ('Per the pre-registered rule the slice '
                       'ships.')
    else:
        ship_clause = ('Per the pre-registered rule the slice does '
                       'not ship: screen.py is unchanged and '
                       'universe_thincap.txt is kept only as the '
                       'record of the tested slice.')
    return (f'{opening} {gross_clause}; {stress_clause}. '
            f'{gap_clause}. On this evidence {edge_clause}, and '
            f'{buys_clause} and {dd_clause}. {ship_clause}')


def slice_character_line(cap=200, candidates=783, in_band=422,
                         above=332, failed_floor=23, no_bars=6,
                         kept_max_m=49.5, kept_min_m=27.6,
                         band_low_m=5.0, band_high_m=50.0):
    head = (f'{in_band} of {candidates} candidates fell in the '
            f'${band_low_m:g}–{band_high_m:g}M band ({above} above '
            f'it, {failed_floor} failed the floor, {no_bars} no '
            f'usable bars). ')
    survivorship = (' Survivorship: constituents are the Dec 2026 '
                    'Wikipedia lists backfilled over 2024–2026, '
                    'same caveat as #92.')
    if in_band > cap and kept_min_m > band_low_m:
        body = (f'The {cap}-name cap ranked by dollar ADV keeps '
                f'the liquid end of the band: kept range '
                f'${kept_max_m:.1f}M down to ${kept_min_m:.1f}M/day, '
                f'so the ${band_low_m:g}–{int(kept_min_m)}M tail is '
                f'still untested — the cap, again, is what binds.')
    elif in_band > cap:
        body = (f'The {cap}-name cap ranked by dollar ADV binds '
                f'({in_band} in band), but the kept range '
                f'${kept_max_m:.1f}M down to ${kept_min_m:.1f}M/day '
                f'reaches the bottom of the band, so there is no '
                f'untested lower tail.')
    else:
        body = (f'The {cap}-name cap does not bind: all {in_band} '
                f'in-band candidates were kept (kept range '
                f'${kept_max_m:.1f}M down to ${kept_min_m:.1f}M/day), '
                f'so there is no cap-excluded tail within the band.')
    return head + body + survivorship


def control_line(realized, n_buys, recorded_realized=1237.28,
                 recorded_buys=1169):
    """Baseline-D1-vs-#92-control bullet: the reproduces-exactly
    claim is emitted only when the figures match (issue #178);
    main() additionally asserts the identity before writing."""
    head = ('- Baseline D1 gross is the #92 expanded control: '
            'compare realized/buys against '
            'backtest-issue92-expanded-universe.md '
            f'(+${recorded_realized:,.2f} gross, '
            f'{recorded_buys:,} buys) — ')
    if (round(realized, 2) == round(recorded_realized, 2)
            and n_buys == recorded_buys):
        return (head + 'it reproduces exactly, so the re-fetched '
                'slice bars match the #92 run.')
    return (head + f'it does NOT reproduce exactly (this run: '
            f'${realized:+,.2f} gross, {n_buys:,} buys), so this '
            f'run does not match the #92 run; check for '
            f'split-adjustment revisions or bar differences before '
            f'trusting the comparison.')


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


def build_report_lines(base, exp, dec, verdict, verdict_why,
                       universe_n=521, smallcap_n=200,
                       baseline_symbols=722, thincap_n=200,
                       expanded_symbols=922,
                       recorded_measurement=True, spread=None,
                       slice_stats=None):
    """Report lines for the #101 comparison (pure; issue #141).

    Issue #178: counts come from the caller (main passes the actual
    slice/cache sizes); the recorded spread measurement and slice
    selection figures are emitted only when recorded_measurement
    says this run's slices are the recorded ones (main checks the
    slice sizes), and their wording is computed from the figures
    in spread/slice_stats (defaults: the recorded values)."""
    d1_base = base[('D1', 'smallcap-model')]
    d1_exp = exp[('D1', 'thincap-model')]
    ships = verdict == 'HOLD'
    slice_stats = slice_stats or {}
    kept_min_m = slice_stats.get('kept_min_m', 27.6)
    kept_max_m = slice_stats.get('kept_max_m', 49.5)
    lines = []
    if recorded_measurement:
        lines.append(
            f'# Issue #101 — thin-cap second slice ($5–50M ADV '
            f'band, tested top-{thincap_n} at '
            f'${kept_min_m:.1f}–{kept_max_m:.1f}M/day) '
            f'walk-forward comparison')
    else:
        lines.append('# Issue #101 — thin-cap second slice '
                     '($5–50M ADV band) walk-forward comparison')
    lines.append('')
    lines.append(universe_line(universe_n, smallcap_n,
                               baseline_symbols, thincap_n,
                               expanded_symbols))
    lines.append(f'Window: {SIM_START} → {SIM_END}, $2,000 flat, '
                 f'live V-A rules (Chandelier removed). Score-only '
                 f'entries — no news gate, same rationale as #92.')
    lines.append('')
    lines.append('## Verdict: %s — slice %s' % (
        verdict, 'ships' if ships else 'does not ship'))
    lines.append('')
    lines.append(verdict_why + '.')
    lines.append('')
    lines.append(PRE_REGISTERED_RULE)
    lines.append('')
    if recorded_measurement:
        lines.append(tested_slice_scope(thincap_n, kept_min_m,
                                        kept_max_m))
    else:
        lines.append(
            f'Scope: this run tested a {thincap_n}-name band slice '
            f'whose ADV range was not recorded by this driver; the '
            f'recorded slice scope does not describe it, so no '
            f'recorded range is claimed here.')
    lines.append('')
    lines.append('## Spread measurement (before selecting, per #101)')
    lines.append('')
    if recorded_measurement:
        lines.append(spread_measurement_line(
            cap=thincap_n, **(spread or {})))
    else:
        lines.append(
            'Spread measurement for this slice was not recorded by '
            'this driver (the recorded measurement describes the '
            'original slice); re-measure before quoting a spread '
            'level for it.')
    lines.append('')
    lines.append('## D1 (skip over-cap buys — the release-gate variant)')
    lines.append('')
    lines.append('| Run | End value | Realized (gross) | Cost | '
                 'Realized (net) | PF (net) | Win rate | Buys | '
                 'Closed | Max DD |')
    lines.append('|---|---|---|---|---|---|---|---|---|---|')
    lines.append(_row(
        'Baseline, small-cap model (slice %gbp)'
        % SMALLCAP_SPREAD_MODEL.smallcap_half_spread_bps, d1_base))
    lines.append(_row(
        'Expanded, thin-cap model (band %gbp)'
        % THINCAP_SPREAD_MODEL.thincap_half_spread_bps, d1_exp))
    lines.append(_row(
        'Expanded, stress (band %gbp)'
        % STRESS_MODEL.thincap_half_spread_bps,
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
    lines.append(_row(
        'Expanded, stress (band %gbp)'
        % STRESS_MODEL.thincap_half_spread_bps,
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
    lines.append(reading_line(d1_base, d1_exp,
                              exp[('D1', 'stress-25bp')], dec,
                              verdict))
    lines.append('')
    lines.append(displacement_line(
        d1_base['realized_net'], d1_exp['realized_net'],
        dec['band']['net'], dec['rest']['net']))
    lines.append('')
    lines.append('## Slice character')
    lines.append('')
    if recorded_measurement:
        lines.append(slice_character_line(cap=thincap_n,
                                          **slice_stats))
    else:
        lines.append(
            'Slice selection figures for this slice were not '
            'recorded by this driver (the recorded figures describe '
            'the original slice); re-run the selection before '
            'quoting candidate counts or a kept ADV range for it.')
    lines.append('')
    lines.append('## Method notes')
    lines.append('')
    lines.append('- Selection + spread measurement: '
                 'fetch_thincap_slice.py (Wikipedia S&P 400/600, '
                 'dedupe vs universe + #92 slice, $5.00/$5M floor, '
                 f'$5–50M band, top {thincap_n} by 60-bar dollar '
                 f'ADV).')
    lines.append('- Bars: split-adjusted Alpaca 2023-11-01 → '
                 '2026-12-04 for band + #92 slice names, merged into '
                 'the worktree caches; ratio-near gaps in the '
                 'adjusted bars are real moves, left untouched '
                 '(count in the fetch log / PR body).')
    lines.append(control_line(d1_base['realized'],
                              d1_base['n_buys']))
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

    # Issue #178 identity gate: the report claims the baseline D1
    # gross reproduces the #92 control exactly, so assert it here
    # (control_line also flips its wording for other callers).
    gross_base = base[('D1', 'gross')]
    assert (round(gross_base['realized'], 2) == 1237.28
            and gross_base['n_buys'] == 1169), (
        f"baseline D1 gross ${gross_base['realized']:+,.2f} on "
        f"{gross_base['n_buys']} buys does not reproduce the #92 "
        f"control (+$1,237.28, 1,169 buys)")
    baseline_symbols = len(baseline_cache['symbols'])
    lines = build_report_lines(
        base, exp, dec, verdict, verdict_why,
        # Universe names exclude the slice and the SPY benchmark
        # symbol the cache carries on top of universe.txt.
        universe_n=(baseline_symbols - len(smallcap_set)
                    - (1 if 'SPY' in baseline_cache['symbols']
                       else 0)),
        smallcap_n=len(smallcap_set),
        baseline_symbols=baseline_symbols,
        thincap_n=len(thincap_set),
        expanded_symbols=len(cache['symbols']),
        recorded_measurement=(len(smallcap_set) == 200
                              and len(thincap_set) == 200))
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
