#!/usr/bin/env python3
"""Issue #54 diagnostic: re-score D1 and V-A with a crypto-specific spread.

Pre-registered on issue #54 (comment, before any run): crypto
half-spread 1.5bp per side for BTC/USD and ETH/USD — the only crypto
pairs in the book — from Aleti & Mizrach (2021), "Bitcoin spot and
futures market microstructure", Journal of Futures Markets: BTC/USD
spot bid-ask spreads average 0.0298% (2.98bp full, ~1.5bp half)
across Coinbase and three other settlement spot exchanges.
https://onlinelibrary.wiley.com/doi/abs/10.1002/fut.22163
Cross-checks sit below it (Kaiko, Jun 17, 2024: BTC-USD spreads
had fallen to 0.3bp full on Coinbase, 0.1bp on Kraken, 1.9bp on
Bitstamp after the spot-ETF approvals;
https://www.kaiko.com/resources/bitcoins-dwindling-volatility-signals-maturity),
so 1.5bp half is conservative, not a calm-day quote. Earlier
unverified sub-figures were removed per issue #79.

The run reuses the issue #32 cost driver machinery (reproduction
checks, overlay checks, 2x doubling check) with CRYPTO_SPREAD_MODEL
in place of BASE_MODEL, and reports D1/V-A net realized at base case
and 2x stress against the SURVIVES / MARGINAL / DOES NOT SURVIVE
rules stated in backtest-issue32-costs.md:82-86. Issue #32 itself
never stated those thresholds (see issue #60); the rule now lives in
verdict.classify_cost_verdict, which this driver calls. Costs stay a
overlay: same trades, same gross numbers; only the net changes. The
issue #32 artifacts are untouched — this driver writes its own cost
logs and report, so backtest_issue32_costs.py still reproduces its
published numbers exactly.

Pure simulation: places NO orders, reads only the local split-adjusted
bars cache. Writes cost-augmented trade logs + the report.
"""
import csv
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import backtest_walkforward_combined as bw
from backtest_issue32_costs import (D1_BUYS, D1_END, D1_REALIZED, D1_TP5,
                                    VA_BUYS, VA_END, VA_REALIZED, VA_TP5,
                                    check_overlay, check_reproduction,
                                    variant_stats, write_costlog)
from cache_freshness import verify_or_exit
from cost_model import BASE_CRYPTO_HALF_SPREAD_BPS, CRYPTO_SPREAD_MODEL
from verdict import classify_cost_verdict

HERE = os.path.dirname(os.path.abspath(__file__))
REPORT = os.path.join(HERE, 'backtest-issue54-crypto-spread.md')

# Published issue #32 nets, for the comparison table.
D1_NET_32 = 357.12
D1_NET_2X_32 = 100.34
VA_NET_32 = 1078.46
VA_NET_2X_32 = 834.88
# Published issue #32 crypto cost totals (from the shipped CSVs).
D1_CRYPTO_COST_32 = 21.58
VA_CRYPTO_COST_32 = 21.54


def crypto_breakdown(closed):
    """Crypto vs equity split of one cost run's closed positions."""
    cr = [c for c in closed if c['kind'] == 'crypto']
    eq = [c for c in closed if c['kind'] != 'crypto']
    return {
        'n_crypto': len(cr),
        'crypto_symbols': sorted({c['sym'] for c in cr}),
        'n_equity': len(eq),
        'crypto_gross': sum(c['realized'] for c in cr),
        'crypto_cost': sum(c['cost'] for c in cr),
        'crypto_net': sum(c['realized'] - c['cost'] for c in cr),
        'equity_cost': sum(c['cost'] for c in eq),
    }


# Issue #178: the pre-registered-spread prose is built from the
# figures it cites. Defaults are the recorded Kaiko/Aleti readings;
# the assumed half-spread comes from the cost model in main(), so
# changing the assumption (or a cited figure) flips the
# conservatism conclusion instead of leaving it stale.

def source_line(aleti_full_bp=2.98, aleti_pct=0.0298):
    return ('- **Source:** Aleti & Mizrach (2021), "Bitcoin spot '
            'and futures market microstructure", Journal of Futures '
            f'Markets — BTC/USD spot bid-ask spreads average '
            f'{aleti_pct:g}% ({aleti_full_bp:g}bp full, '
            f'~{aleti_full_bp / 2.0:.1f}bp half) across Coinbase '
            'and three other settlement spot exchanges, averaged '
            'over a multi-year window including volatile periods. '
            'https://onlinelibrary.wiley.com/doi/abs/10.1002/fut.22163')


def cross_check_line(half_spread_bp=BASE_CRYPTO_HALF_SPREAD_BPS,
                     coinbase_bp=0.3, kraken_bp=0.1,
                     bitstamp_bp=1.9, aleti_full_bp=2.98):
    """Kaiko cross-check bullet. The recorded wording is emitted
    only for the exact recorded figures; otherwise the
    below-Aleti and conservative conclusions are recomputed (the
    half-spread is conservative against the cross-checks when its
    round-trip exceeds the widest Kaiko full spread)."""
    if (half_spread_bp, coinbase_bp, kraken_bp, bitstamp_bp,
            aleti_full_bp) == (1.5, 0.3, 0.1, 1.9, 2.98):
        return ('- **Cross-checks:** Kaiko (Jun 17, 2024) reported '
                'BTC-USD bid-ask spreads had fallen to 0.3bp full on '
                'Coinbase and 0.1bp on Kraken (1.9bp on Bitstamp) '
                'following the spot-ETF approvals. '
                'https://www.kaiko.com/resources/'
                'bitcoins-dwindling-volatility-signals-maturity '
                'All three sit below the Aleti average (2.98bp '
                'full), so 1.5bp half is conservative, not a '
                'calm-day quote. (Earlier unverified sub-figures '
                'were removed per issue #79; the cross-check now '
                'rests only on the linked Kaiko reading.)')
    widest = max(coinbase_bp, kraken_bp, bitstamp_bp)
    head = (f'- **Cross-checks:** Kaiko (Jun 17, 2024) reported '
            f'BTC-USD bid-ask spreads had fallen to {coinbase_bp:g}bp '
            f'full on Coinbase and {kraken_bp:g}bp on Kraken '
            f'({bitstamp_bp:g}bp on Bitstamp) following the '
            f'spot-ETF approvals. '
            f'https://www.kaiko.com/resources/'
            f'bitcoins-dwindling-volatility-signals-maturity ')
    tail = (' (Earlier unverified sub-figures were removed per '
            'issue #79; the cross-check now rests only on the '
            'linked Kaiko reading.)')
    if widest < aleti_full_bp and 2.0 * half_spread_bp > widest:
        conclusion = (f'All three sit below the Aleti average '
                      f'({aleti_full_bp:g}bp full), so '
                      f'{half_spread_bp:g}bp half is conservative, '
                      f'not a calm-day quote.')
    elif widest < aleti_full_bp:
        conclusion = (f'All three sit below the Aleti average '
                      f'({aleti_full_bp:g}bp full), but '
                      f'{half_spread_bp:g}bp half (a '
                      f'{2.0 * half_spread_bp:g}bp round-trip) does '
                      f'not exceed the widest Kaiko reading '
                      f'({widest:g}bp full), so it cannot be called '
                      f'conservative against these cross-checks.')
    else:
        conclusion = (f'Not all three sit below the Aleti average '
                      f'({aleti_full_bp:g}bp full) — the widest is '
                      f'{widest:g}bp full — so the conservatism '
                      f'argument from these cross-checks does not '
                      f'hold as stated for {half_spread_bp:g}bp half.')
    return head + conclusion + tail


def scope_line(d1_closed, va_closed):
    """Scope bullet computed from the closed crypto positions in
    each run (pairs present and counts), not asserted."""
    def crypto(closed):
        return [c for c in closed if c['kind'] == 'crypto']
    d1, va = crypto(d1_closed), crypto(va_closed)
    symbols = sorted({c['sym'] for c in d1 + va})
    counts = f'({len(d1)} D1 / {len(va)} V-A closed crypto positions)'
    if symbols == ['BTC/USD', 'ETH/USD']:
        return (f'- **Scope:** BTC/USD and ETH/USD only — the only '
                f'two crypto pairs in the book {counts}.')
    if not symbols:
        return (f'- **Scope:** no crypto pairs in the book '
                f'{counts}.')
    noun = 'pair' if len(symbols) == 1 else 'pairs'
    return (f'- **Scope:** {", ".join(symbols)} — '
            f'{len(symbols)} crypto {noun} in the book {counts}.')


def caveat_line(half_spread_bp=BASE_CRYPTO_HALF_SPREAD_BPS):
    return ('- **Caveat:** this is the quoted top-of-book spread. '
            'Alpaca routes crypto orders to market makers and '
            'publishes no spread figure, so a routed retail fill '
            'may pay more than top-of-book; spreads also widen to '
            '5–10bp full in volatile periods. The 2x stress variant '
            f'({2.0 * half_spread_bp:g}bp crypto half) partially '
            'covers that.')


def verdict(d1_net, d1_net_2x, va_net, va_net_2x):
    """Issue #32 verdict rules, applied to the crypto-spread re-score.

    Delegates to verdict.classify_cost_verdict, the canonical home
    of the rules (backtest-issue32-costs.md:82-86). Kept as a thin
    wrapper so the rest of this driver is untouched.
    """
    return classify_cost_verdict(d1_net, d1_net_2x, va_net, va_net_2x)


def main():
    verify_or_exit(bw.CACHE)
    with open(bw.CACHE) as f:
        cache = json.load(f)
    bw.log('precomputing (scores, ATR maps) ...')
    pre = bw.precompute(cache)

    bw.log('D1 baseline (reproduction check) ...')
    d1 = bw.simulate(pre, bw.SIM_START, bw.SIM_END, skip_over_cap=True,
                     label='D1')
    s_d1 = bw.summarize(d1)
    check_reproduction('D1', s_d1, D1_END, D1_REALIZED, D1_BUYS, D1_TP5)

    bw.log('V-A (reproduction check) ...')
    va = bw.simulate(pre, bw.SIM_START, bw.SIM_END, skip_over_cap=True,
                     label='V-A no-chand', use_chand=False)
    s_va = bw.summarize(va)
    check_reproduction('V-A', s_va, VA_END, VA_REALIZED, VA_BUYS, VA_TP5)
    assert s_va['by_reason'].get('CHAND', 0) == 0, 'V-A has CHAND exits'

    model_2x = CRYPTO_SPREAD_MODEL.with_multiplier(2.0)
    results = {}
    for label, kwargs, ctrl in (
            ('D1', {'skip_over_cap': True}, s_d1),
            ('V-A', {'skip_over_cap': True, 'use_chand': False}, s_va)):
        bw.log(f'{label} base-cost run (crypto spread) ...')
        base = bw.simulate(pre, bw.SIM_START, bw.SIM_END,
                           label=f'{label} crypto-spread-base',
                           costs=CRYPTO_SPREAD_MODEL, **kwargs)
        s_base = bw.summarize(base)
        check_overlay(label, s_base, ctrl)
        bw.log(f'{label} 2x-stress run ...')
        stress = bw.simulate(pre, bw.SIM_START, bw.SIM_END,
                             label=f'{label} crypto-spread-2x',
                             costs=model_2x, **kwargs)
        s_stress = bw.summarize(stress)
        check_overlay(label, s_stress, ctrl)
        assert abs(s_stress['total_cost']
                   - 2.0 * s_base['total_cost']) < 0.01, \
            f"{label} 2x total cost {s_stress['total_cost']} != 2x base " \
            f"{s_base['total_cost']}"
        bw.log(f'{label} stress check OK: 2x cost '
               f'${s_stress["total_cost"]:,.2f} == 2x base')
        stats = variant_stats(base)
        stats['net_2x'] = s_stress['realized_net']
        stats['pf_net_2x'] = s_stress['pf_net']
        stats.update(crypto_breakdown(base['closed']))
        results[label] = (stats, base)
        write_costlog(
            os.path.join(HERE,
                         f"backtest-issue54-{label.lower().replace('-', '')}"
                         f"-costs.csv"),
            base['closed'])

    d1s, vas = results['D1'][0], results['V-A'][0]
    verdict_label = verdict(d1s['net'], d1s['net_2x'],
                            vas['net'], vas['net_2x'])

    lines = []
    lines.append('# Issue #54 — Crypto positions at a crypto-specific spread')
    lines.append('')
    lines.append('Diagnostic re-score of D1 and V-A, full window Jan 1, '
                 '2024 – Dec 4, 2026, same walk-forward harness '
                 '(`backtest_walkforward_combined.py`), same issue #32 '
                 'machinery — except crypto fills are charged the '
                 'crypto half-spread instead of the equity half-spread. '
                 'Pure simulation — no orders placed. No live-rule '
                 'change is made by this report.')
    lines.append('')
    lines.append('## Pre-registered crypto spread (recorded on issue #54 '
                 'before any run)')
    lines.append('')
    lines.append(f'- **Crypto half-spread: '
                 f'{CRYPTO_SPREAD_MODEL.crypto_half_spread_bps:g}bp '
                 f'per side** (equity half-spread stays '
                 f'{CRYPTO_SPREAD_MODEL.half_spread_bps:g}bp; impact '
                 f'c={CRYPTO_SPREAD_MODEL.impact_c:g}, commission '
                 f'${CRYPTO_SPREAD_MODEL.commission_per_side:g}).')
    lines.append(source_line())
    lines.append(cross_check_line(
        half_spread_bp=(
            CRYPTO_SPREAD_MODEL.crypto_half_spread_bps)))
    lines.append(scope_line(results['D1'][1]['closed'],
                            results['V-A'][1]['closed']))
    lines.append(caveat_line(
        CRYPTO_SPREAD_MODEL.crypto_half_spread_bps))
    lines.append('')
    lines.append('## Verdict (issue #32 rules, as stated in '
                 'backtest-issue32-costs.md:82-86)')
    lines.append('')
    lines.append('The rules were written in that report before any cost '
                 'run; issue #32 itself never stated them (see issue '
                 '#60). Applied here:')
    lines.append('')
    lines.append('- **SURVIVES** if net realized P&L > 0 for both D1 '
                 'and V-A at the base case AND at the 2x stress.')
    lines.append('- **MARGINAL** if net realized P&L > 0 at the base '
                 'case but ≤ 0 at the 2x stress for either variant.')
    lines.append('- **DOES NOT SURVIVE** if net realized P&L ≤ 0 at '
                 'the base case for either variant.')
    lines.append('')
    lines.append(f'**{verdict_label}.** Net realized P&L at the base case: '
                 f'D1 ${d1s["net"]:+,.2f}, V-A ${vas["net"]:+,.2f}; at '
                 f'the 2x stress: D1 ${d1s["net_2x"]:+,.2f}, V-A '
                 f'${vas["net_2x"]:+,.2f}.')
    lines.append('')
    lines.append('### Headline (D1 and V-A, full window Jan 2024 – Dec 2026)')
    lines.append('')
    lines.append(
        f'Cost model: equity half-spread '
        f'{CRYPTO_SPREAD_MODEL.half_spread_bps:g}bp/side, crypto '
        f'half-spread '
        f'{CRYPTO_SPREAD_MODEL.crypto_half_spread_bps:g}bp/side, '
        f'impact c={CRYPTO_SPREAD_MODEL.impact_c:g} × ATR(14)% × '
        f'sqrt(Q/ADV60), commission '
        f'${CRYPTO_SPREAD_MODEL.commission_per_side:g}. Base case '
        f'multiplier 1.0; stress 2.0.')
    lines.append('')
    lines.append('| Metric | D1 gross | D1 net of costs | V-A gross | '
                 'V-A net of costs |')
    lines.append('|---|---:|---:|---:|---:|')
    for key, fmt in (
            ('end_val', lambda v: f'${v:,.2f}'),
            ('ret', lambda v: f'{v * 100:+.2f}%'),
            ('n_buys', str), ('n_closed', str),
            ('win_rate_net', lambda v: f'{v * 100:.1f}%'),
            ('pf', lambda v: f'{v:.2f}'),
            ('pf_net', lambda v: f'{v:.2f}'),
            ('realized', lambda v: f'${v:+,.2f}')):
        if key in ('n_buys', 'n_closed'):
            lines.append(f"| {key} | {fmt(d1s[key])} | {fmt(d1s[key])} | "
                         f"{fmt(vas[key])} | {fmt(vas[key])} |")
        elif key == 'end_val':
            lines.append(f"| end value | {fmt(d1s['end_val'])} | "
                         f"{fmt(d1s['end_val_net'])} | "
                         f"{fmt(vas['end_val'])} | "
                         f"{fmt(vas['end_val_net'])} |")
        elif key == 'ret':
            lines.append(f"| return | {fmt(d1s['ret'])} | "
                         f"{fmt(d1s['ret_net'])} | {fmt(vas['ret'])} | "
                         f"{fmt(vas['ret_net'])} |")
        elif key == 'win_rate_net':
            lines.append(f"| win rate (net) | — | {fmt(d1s[key])} | — | "
                         f"{fmt(vas[key])} |")
        elif key == 'pf':
            lines.append(f"| profit factor (gross) | {fmt(d1s[key])} | — | "
                         f"{fmt(vas[key])} | — |")
        elif key == 'pf_net':
            lines.append(f"| profit factor (net) | — | {fmt(d1s[key])} | — | "
                         f"{fmt(vas[key])} |")
        else:
            lines.append(f"| realized P&L | {fmt(d1s['gross'])} | "
                         f"{fmt(d1s['net'])} | {fmt(vas['gross'])} | "
                         f"{fmt(vas['net'])} |")
    lines.append('')
    lines.append('### Cost detail')
    lines.append('')
    lines.append('| Metric | D1 | V-A |')
    lines.append('|---|---:|---:|')
    for key, fmt in (
            ('total_cost', lambda v: f'${v:,.2f}'),
            ('cost_pct_gross', lambda v: f'{v:.1f}% of gross realized'),
            ('avg_notional', lambda v: f'${v:,.2f}'),
            ('avg_rt_cost', lambda v: f'${v:.2f} / round trip'),
            ('med_rt_bps', lambda v: f'{v:.1f} bp / round trip (median)'),
            ('p90_rt_bps', lambda v: f'{v:.1f} bp / round trip (p90)'),
            ('viability_pct', lambda v: f'{v:.1f}% (round-trip cost / '
             'avg net win)'),
            ('avg_net_win', lambda v: f'${v:+,.2f}'),
            ('avg_net_loss', lambda v: f'${v:+,.2f}'),
            ('k_star', lambda v: f'{v:.2f}x base costs'),
            ('be_rt_dollars', lambda v: f'${v:.2f} / round trip'),
            ('be_rt_bps', lambda v: f'{v:.1f} bp / round trip'),
            ('net_2x', lambda v: f'${v:+,.2f}'),
            ('pf_net_2x', lambda v: f'{v:.2f}'),
            ('n_fallbacks', str)):
        label = {'total_cost': 'Total cost (base case)',
                 'cost_pct_gross': 'Cost as % of gross realized',
                 'avg_notional': 'Average notional / position',
                 'avg_rt_cost': 'Average round-trip cost',
                 'med_rt_bps': 'Median round-trip cost',
                 'p90_rt_bps': 'p90 round-trip cost',
                 'viability_pct': 'Viability test',
                 'avg_net_win': 'Average net win',
                 'avg_net_loss': 'Average net loss',
                 'k_star': 'Break-even cost multiplier',
                 'be_rt_dollars': 'Break-even round-trip cost ($)',
                 'be_rt_bps': 'Break-even round-trip cost (bp)',
                 'net_2x': 'Net realized at 2x stress',
                 'pf_net_2x': 'Net profit factor at 2x stress',
                 'n_fallbacks': 'Cost fallbacks (missing ATR/ADV)'}[key]
        lines.append(f"| {label} | {fmt(d1s[key])} | {fmt(vas[key])} |")
    lines.append('')
    lines.append('### Crypto vs equity split, and vs issue #32')
    lines.append('')
    lines.append('| Metric | D1 | V-A |')
    lines.append('|---|---:|---:|')
    for label, d1v, vav in (
            ('Closed crypto positions',
             f"{d1s['n_crypto']}", f"{vas['n_crypto']}"),
            ('Closed equity positions',
             f"{d1s['n_equity']}", f"{vas['n_equity']}"),
            ('Crypto gross realized',
             f"${d1s['crypto_gross']:+,.2f}",
             f"${vas['crypto_gross']:+,.2f}"),
            ('Crypto cost (%gbp half-spread)'
             % CRYPTO_SPREAD_MODEL.crypto_half_spread_bps,
             f"${d1s['crypto_cost']:,.2f}",
             f"${vas['crypto_cost']:,.2f}"),
            ('Crypto cost under issue #32 (5bp half-spread)',
             f"${D1_CRYPTO_COST_32:,.2f}",
             f"${VA_CRYPTO_COST_32:,.2f}"),
            ('Equity cost (unchanged from issue #32)',
             f"${d1s['equity_cost']:,.2f}",
             f"${vas['equity_cost']:,.2f}"),
            ('Crypto net realized',
             f"${d1s['crypto_net']:+,.2f}",
             f"${vas['crypto_net']:+,.2f}"),
            ('Net realized, issue #32 (base)',
             f"${D1_NET_32:+,.2f}", f"${VA_NET_32:+,.2f}"),
            ('Net realized, this re-score (base)',
             f"${d1s['net']:+,.2f}", f"${vas['net']:+,.2f}"),
            ('Net realized, issue #32 (2x stress)',
             f"${D1_NET_2X_32:+,.2f}", f"${VA_NET_2X_32:+,.2f}"),
            ('Net realized, this re-score (2x stress)',
             f"${d1s['net_2x']:+,.2f}", f"${vas['net_2x']:+,.2f}"),
    ):
        lines.append(f"| {label} | {d1v} | {vav} |")
    lines.append('')
    lines.append('### Reading the numbers')
    lines.append('')
    lines.append('<!-- filled in after reviewing the numbers above -->')
    lines.append('')
    lines.append('### How to reproduce')
    lines.append('')
    lines.append('`python3 backtest_issue54_crypto_spread.py` in the repo '
                 'root (reads only `bars_cache_2024_2026_adj.json`; '
                 'verifies the cache manifest, asserts D1 and V-A '
                 'reproduction, the overlay checks and the 2x doubling '
                 'before writing anything). Cost-augmented trade logs: '
                 '`backtest-issue54-d1-costs.csv`, '
                 '`backtest-issue54-va-costs.csv`. Unit tests: '
                 '`python3 -m unittest tests.test_issue32_costs -v`.')
    lines.append('')

    with open(REPORT, 'w') as f:
        f.write('\n'.join(lines))
    bw.log('report written to %s' % REPORT)
    for label, st in (('D1', d1s), ('V-A', vas)):
        print(f"{label}: gross ${st['gross']:+,.2f} cost "
              f"${st['total_cost']:,.2f} (crypto "
              f"${st['crypto_cost']:.2f} / equity "
              f"${st['equity_cost']:.2f}) net ${st['net']:+,.2f} "
              f"(2x: ${st['net_2x']:+,.2f}) pf_net {st['pf_net']:.2f} "
              f"break-even {st['k_star']:.2f}x / {st['be_rt_bps']:.1f}bp "
              f"fallbacks {st['n_fallbacks']}")
    print(f"VERDICT: {verdict_label}")


if __name__ == '__main__':
    main()
