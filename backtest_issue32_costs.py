#!/usr/bin/env python3
"""Issue #32 diagnostic: re-score D1 and V-A net of transaction costs.

Pre-registered model (see backtest-issue32-costs.md, written before
this script ran): half-spread 5bp per side + square-root impact with
c=0.75, sigma = ATR(14)/price, ADV = trailing-60-day mean volume,
commission $0 (Alpaca paper); base case multiplier 1.0, stress 2.0.
Costs are a diagnostic overlay in the harness: they change no fill,
no cash balance and no gross realized P&L, so the cost runs must
reproduce their control runs exactly, and the 2x runs must record
exactly twice the base-case total cost.

The run first re-runs D1 and V-A cost-free and asserts both reproduce
the published issue #8 numbers; if either does not, the re-score is
invalid and the script exits non-zero before trusting any cost result.

Pure simulation: places NO orders, reads only the local split-adjusted
bars cache. Writes cost-augmented trade logs + appends results to the
report.
"""
import csv
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import backtest_walkforward_combined as bw
from cache_freshness import verify_or_exit
from cost_model import BASE_MODEL

HERE = os.path.dirname(os.path.abspath(__file__))
REPORT = os.path.join(HERE, 'backtest-issue32-costs.md')

# Published numbers (issue #8 report) — reproduction targets.
D1_END = 2613.04
D1_REALIZED = 613.91
D1_BUYS = 1078
D1_TP5 = 491
VA_END = 3298.14
VA_REALIZED = 1322.04
VA_BUYS = 1029
VA_TP5 = 536


def write_costlog(path, closed):
    """Per-position cost-augmented trade log: gross and net realized
    side by side so any row can be re-derived by hand."""
    with open(path, 'w', newline='') as f:
        w = csv.writer(f)
        w.writerow(['symbol', 'kind', 'entry_date', 'exit_date', 'entry',
                    'exit', 'qty', 'buy_notional', 'sell_notional',
                    'gross_realized', 'cost_buy', 'cost_sell',
                    'cost_total', 'net_realized', 'reason'])
        for c in closed:
            buy_not = c['qty0'] * c['entry']
            sell_not = c['qty0'] * c['exit']
            w.writerow([c['sym'], c['kind'], c['entry_date'],
                        c['exit_date'], f"{c['entry']:.4f}",
                        f"{c['exit']:.4f}", f"{c['qty0']:.6f}",
                        f'{buy_not:.2f}', f'{sell_not:.2f}',
                        f"{c['realized']:.2f}",
                        f"{c['cost_buy']:.4f}", f"{c['cost_sell']:.4f}",
                        f"{c['cost']:.4f}",
                        f"{c['realized'] - c['cost']:.2f}",
                        c['reason']])


def variant_stats(res):
    """Net-of-costs stats for one cost run, from its closed positions."""
    s = bw.summarize(res)
    closed = res['closed']
    n = len(closed)
    total_cost = s['total_cost']
    gross = s['realized']
    net = s['realized_net']
    # Per-trade round-trip cost in bps on the average notional, and
    # the break-even cost multiplier k* = gross / total_cost.
    notionals = [(c['qty0'] * c['entry'] + c['qty0'] * c['exit']) / 2.0
                 for c in closed]
    avg_notional = sum(notionals) / n if n else 0.0
    avg_rt_cost = total_cost / n if n else 0.0
    rt_bps = [c['cost'] / notional * 10000.0
              for c, notional in zip(closed, notionals) if notional > 0]
    rt_bps_sorted = sorted(rt_bps)
    med_rt_bps = (rt_bps_sorted[len(rt_bps_sorted) // 2]
                  if rt_bps_sorted else 0.0)
    p90_rt_bps = (rt_bps_sorted[int(len(rt_bps_sorted) * 0.9)]
                  if rt_bps_sorted else 0.0)
    k_star = gross / total_cost if total_cost > 0 else float('inf')
    be_rt_dollars = k_star * avg_rt_cost if total_cost > 0 else 0.0
    be_rt_bps = (be_rt_dollars / avg_notional * 10000.0
                 if avg_notional > 0 else 0.0)
    net_wins = [c for c in closed
                if c['realized'] - c['cost'] > 0]
    net_losses = [c for c in closed
                  if c['realized'] - c['cost'] <= 0]
    avg_net_win = (sum(c['realized'] - c['cost'] for c in net_wins)
                   / len(net_wins) if net_wins else 0.0)
    avg_net_loss = (sum(c['realized'] - c['cost'] for c in net_losses)
                    / len(net_losses) if net_losses else 0.0)
    # Net end value: the account after paying every cost incurred —
    # the closed positions' round-trip costs plus the buy-side costs
    # of positions still open at the end of the window (their sell
    # side has not happened yet, so only the buy side is charged).
    open_buy_cost = sum(p.get('cost_buy', 0.0)
                        for p in res['positions'].values())
    end_val_net = s['end_val'] - total_cost - open_buy_cost
    ret_net = end_val_net / bw.START_CASH - 1
    # The cited viability test: round-trip cost vs average winning
    # trade — above ~15% the strategy is probably not viable.
    viability = (avg_rt_cost / avg_net_win * 100.0
                 if avg_net_win > 0 else 0.0)
    return {
        'gross': gross, 'total_cost': total_cost, 'net': net,
        'pf': s['pf'], 'pf_net': s['pf_net'],
        'end_val': s['end_val'], 'ret': s['ret'],
        'end_val_net': end_val_net, 'ret_net': ret_net,
        'open_buy_cost': open_buy_cost,
        'n_buys': s['n_buys'], 'n_closed': n,
        'win_rate_net': len(net_wins) / n if n else 0.0,
        'avg_net_win': avg_net_win, 'avg_net_loss': avg_net_loss,
        'avg_notional': avg_notional, 'avg_rt_cost': avg_rt_cost,
        'med_rt_bps': med_rt_bps, 'p90_rt_bps': p90_rt_bps,
        'k_star': k_star, 'be_rt_dollars': be_rt_dollars,
        'be_rt_bps': be_rt_bps, 'viability_pct': viability,
        'cost_pct_gross': (total_cost / gross * 100.0
                           if gross > 0 else 0.0),
        'n_fallbacks': s['n_cost_fallbacks'],
    }


def check_reproduction(label, s, end, realized, buys, tp5):
    assert abs(s['end_val'] - end) < 0.05, \
        f"{label} end value {s['end_val']} != published {end}"
    assert abs(s['realized'] - realized) < 1.0, \
        f"{label} realized {s['realized']} != published {realized}"
    assert s['n_buys'] == buys, \
        f"{label} buys {s['n_buys']} != published {buys}"
    assert s['by_reason'].get('TP5', 0) == tp5, \
        f"{label} TP5 {s['by_reason'].get('TP5')} != published {tp5}"
    bw.log(f'{label} reproduced: end ${s["end_val"]:.2f}, realized '
           f'${s["realized"]:.2f}, {s["n_buys"]} buys — OK')


def check_overlay(label, s_cost, s_ctrl):
    """A cost run must reproduce its control run's gross numbers
    exactly — costs are an overlay, so any difference is harness
    drift, not the cost model."""
    assert abs(s_cost['end_val'] - s_ctrl['end_val']) < 0.005, \
        f"{label} cost run end {s_cost['end_val']} != control " \
        f"{s_ctrl['end_val']}"
    assert abs(s_cost['realized'] - s_ctrl['realized']) < 0.005, \
        f"{label} cost run realized {s_cost['realized']} != control " \
        f"{s_ctrl['realized']}"
    assert s_cost['n_buys'] == s_ctrl['n_buys'], \
        f"{label} cost run buys {s_cost['n_buys']} != control " \
        f"{s_ctrl['n_buys']}"
    assert s_cost['by_reason'] == s_ctrl['by_reason'], \
        f"{label} cost run exit reasons differ from control"
    assert s_cost['total_cost'] > 0, f"{label} recorded zero total cost"
    bw.log(f'{label} overlay check OK: gross identical to control, '
           f'total cost ${s_cost["total_cost"]:,.2f}')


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

    model_2x = BASE_MODEL.with_multiplier(2.0)
    results = {}
    for label, kwargs, ctrl in (
            ('D1', {'skip_over_cap': True}, s_d1),
            ('V-A', {'skip_over_cap': True, 'use_chand': False}, s_va)):
        bw.log(f'{label} base-cost run ...')
        base = bw.simulate(pre, bw.SIM_START, bw.SIM_END,
                           label=f'{label} costs-base', costs=BASE_MODEL,
                           **kwargs)
        s_base = bw.summarize(base)
        check_overlay(label, s_base, ctrl)
        bw.log(f'{label} 2x-stress run ...')
        stress = bw.simulate(pre, bw.SIM_START, bw.SIM_END,
                             label=f'{label} costs-2x', costs=model_2x,
                             **kwargs)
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
        results[label] = (stats, base)
        write_costlog(
            os.path.join(HERE,
                         f"backtest-issue32-{label.lower().replace('-', '')}"
                         f"-costs.csv"),
            base['closed'])

    d1s, vas = results['D1'][0], results['V-A'][0]

    lines = []
    lines.append('### Headline (D1 and V-A, full window Jan 2024 – Dec 2026)')
    lines.append('')
    lines.append('Cost model (pre-registered): half-spread 5bp/side, '
                 'impact c=0.75 × ATR(14)% × sqrt(Q/ADV60), commission $0. '
                 'Base case multiplier 1.0; stress 2.0.')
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
    lines.append('### Reading the numbers')
    lines.append('')
    lines.append('<!-- filled in after reviewing the numbers above -->')
    lines.append('')
    lines.append('### How to reproduce')
    lines.append('')
    lines.append('`python3 backtest_issue32_costs.py` in the repo root '
                 '(reads only `bars_cache_2024_2026_adj.json`; verifies '
                 'the cache manifest, asserts D1 and V-A reproduction, '
                 'the overlay checks and the 2x doubling before writing '
                 'anything). Cost-augmented trade logs: '
                 '`backtest-issue32-d1-costs.csv`, '
                 '`backtest-issue32-va-costs.csv`.')
    lines.append('')

    with open(REPORT, 'a') as f:
        f.write('\n'.join(lines))
    bw.log('report appended to %s' % REPORT)
    for label, st in (('D1', d1s), ('V-A', vas)):
        print(f"{label}: gross ${st['gross']:+,.2f} cost "
              f"${st['total_cost']:,.2f} net ${st['net']:+,.2f} "
              f"(2x: ${st['net_2x']:+,.2f}) pf_net {st['pf_net']:.2f} "
              f"break-even {st['k_star']:.2f}x / {st['be_rt_bps']:.1f}bp "
              f"fallbacks {st['n_fallbacks']}")


if __name__ == '__main__':
    main()
