#!/usr/bin/env python3
"""Issue #28 diagnostic: V-A+V-B combined (no Chandelier + 3xATR stop).

Pre-registered variant (see backtest-issue28-chand-gap-combined.md,
written before this script ran): D1 with the Chandelier disabled AND
the ATR stop widened 2x -> 3x with qty re-scaled to the same $20 risk.
Run against the D1 baseline and the V-A result in the same harness and
window (Jan 1 2024 - Dec 4 2026).

The run first re-runs D1 and V-A and asserts both reproduce the
published issue #8 numbers; if either does not, the variant comparison
is invalid and the script exits non-zero before trusting any variant
result.

Pure simulation: places NO orders, reads only the local split-adjusted
bars cache. Writes the variant trade log + appends results to the
report.
"""
import json
import os
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import backtest_walkforward_combined as bw

HERE = os.path.dirname(os.path.abspath(__file__))
REPORT = os.path.join(HERE, 'backtest-issue28-chand-gap-combined.md')

# Published numbers (issue #8 report) — reproduction targets.
D1_END = 2613.04
D1_REALIZED = 613.91
D1_BUYS = 1078
D1_TP5 = 491
VA_END = 3298.14
VA_REALIZED = 1322.04
VA_BUYS = 1029


def reason_pnl(res):
    tot, cnt = defaultdict(float), defaultdict(int)
    for c in res['closed']:
        tot[c['reason']] += c['realized']
        cnt[c['reason']] += 1
    return tot, cnt


def reason_table(res):
    tot, cnt = reason_pnl(res)
    lines = ['| Exit reason | n | Total P&L | Avg |',
             '|---|---:|---:|---:|']
    for r in ('TP5', 'STOP-ATR', 'STOP-ATR-GAP', 'CHAND', 'CHAND-GAP',
              'TIME-10', 'TIME-21', 'STOP', 'STOP-GAP'):
        if cnt[r]:
            lines.append(f"| {r} | {cnt[r]} | ${tot[r]:+,.2f} | "
                         f"${tot[r] / cnt[r]:+.2f} |")
    return '\n'.join(lines)


def main():
    with open(bw.CACHE) as f:
        cache = json.load(f)
    bw.log('precomputing (scores, ATR maps) ...')
    pre = bw.precompute(cache)

    bw.log('D1 baseline (reproduction check) ...')
    d1 = bw.simulate(pre, bw.SIM_START, bw.SIM_END, skip_over_cap=True,
                     label='D1')
    s_d1 = bw.summarize(d1)
    # --- validity check: reproduce the published D1 numbers ---
    assert abs(s_d1['end_val'] - D1_END) < 0.05, \
        f"D1 end value {s_d1['end_val']} != published {D1_END}"
    assert abs(s_d1['realized'] - D1_REALIZED) < 1.0, \
        f"D1 realized {s_d1['realized']} != published {D1_REALIZED}"
    assert s_d1['n_buys'] == D1_BUYS, \
        f"D1 buys {s_d1['n_buys']} != published {D1_BUYS}"
    assert s_d1['by_reason'].get('TP5', 0) == D1_TP5, \
        f"D1 TP5 {s_d1['by_reason'].get('TP5')} != published {D1_TP5}"
    bw.log('D1 reproduced: end $%.2f, realized $%.2f, %d buys — OK'
           % (s_d1['end_val'], s_d1['realized'], s_d1['n_buys']))

    bw.log('V-A (reproduction check) ...')
    va = bw.simulate(pre, bw.SIM_START, bw.SIM_END, skip_over_cap=True,
                     label='V-A no-chand', use_chand=False)
    s_va = bw.summarize(va)
    assert abs(s_va['end_val'] - VA_END) < 0.05, \
        f"V-A end value {s_va['end_val']} != published {VA_END}"
    assert abs(s_va['realized'] - VA_REALIZED) < 1.0, \
        f"V-A realized {s_va['realized']} != published {VA_REALIZED}"
    assert s_va['n_buys'] == VA_BUYS, \
        f"V-A buys {s_va['n_buys']} != published {VA_BUYS}"
    assert s_va['by_reason'].get('CHAND', 0) == 0, 'V-A has CHAND exits'
    bw.log('V-A reproduced: end $%.2f, realized $%.2f, %d buys — OK'
           % (s_va['end_val'], s_va['realized'], s_va['n_buys']))

    bw.log('V-AB: no Chandelier + stop 3xATR ...')
    vab = bw.simulate(pre, bw.SIM_START, bw.SIM_END, skip_over_cap=True,
                      label='V-AB no-chand-stop-3x', use_chand=False,
                      stop_atr=3.0)
    s_vab = bw.summarize(vab)
    # Harness-knob checks: the variant must actually do what it claims.
    assert s_vab['by_reason'].get('CHAND', 0) == 0, \
        'V-AB still has CHAND exits'
    assert s_vab['by_reason'].get('CHAND-GAP', 0) == 0, \
        'V-AB still has CHAND-GAP exits'
    # Wider stop with the same $20 risk must shrink quantities: the
    # average sized notional of buys must be below D1's.
    d1_sized = [e[12] for e in d1['events'] if e[2] == 'BUY']
    vab_sized = [e[12] for e in vab['events'] if e[2] == 'BUY']
    assert sum(vab_sized) / len(vab_sized) < sum(d1_sized) / len(d1_sized), \
        'V-AB did not shrink average sized notional'

    bw.write_tradelog(
        os.path.join(HERE, 'backtest-issue28-vab-trades.csv'), vab['events'])

    tot_d1, _ = reason_pnl(d1)
    tot_va, _ = reason_pnl(va)
    tot_vab, _ = reason_pnl(vab)
    gap_d1 = tot_d1['STOP-ATR-GAP']
    gap_va = tot_va['STOP-ATR-GAP']
    gap_vab = tot_vab['STOP-ATR-GAP']

    lines = []
    lines.append('### Headline (all variants: D1 rules, full window Jan 2024 – Dec 2026)')
    lines.append('')
    lines.append('| Metric | D1 baseline | V-A: no Chandelier | V-AB: no Chandelier + stop 3×ATR |')
    lines.append('|---|---:|---:|---:|')
    for key, fmt in (
            ('end_val', lambda v: f'${v:,.2f}'),
            ('ret', lambda v: f'{v * 100:+.2f}%'),
            ('max_dd', lambda v: f'{v * 100:.2f}%'),
            ('n_buys', str), ('n_closed', str),
            ('win_rate', lambda v: f'{v * 100:.1f}%'),
            ('pf', lambda v: f'{v:.2f}'),
            ('realized', lambda v: f'${v:+,.2f}'),
            ('peak_pos', str), ('bench_events', str),
            ('n_skip_cap', str)):
        lines.append(f"| {key} | {fmt(s_d1[key])} | {fmt(s_va[key])} | "
                     f"{fmt(s_vab[key])} |")
    lines.append('')
    lines.append('### V-AB: no Chandelier + stop 3×ATR — exits by reason')
    lines.append('')
    lines.append(reason_table(vab))
    lines.append('')
    lines.append('### Targeted loss source vs D1 and V-A')
    lines.append('')
    lines.append(f"- STOP-ATR-GAP total: D1 ${gap_d1:+,.2f} "
                 f"({s_d1['by_reason'].get('STOP-ATR-GAP', 0)} exits, "
                 f"avg ${gap_d1 / s_d1['by_reason'].get('STOP-ATR-GAP', 1):+.2f}) "
                 f"→ V-A ${gap_va:+,.2f} "
                 f"({s_va['by_reason'].get('STOP-ATR-GAP', 0)} exits) "
                 f"→ V-AB ${gap_vab:+,.2f} "
                 f"({s_vab['by_reason'].get('STOP-ATR-GAP', 0)} exits, "
                 f"avg ${gap_vab / s_vab['by_reason'].get('STOP-ATR-GAP', 1):+.2f}).")
    lines.append(f"- V-AB realized P&L vs V-A: "
                 f"${s_vab['realized'] - s_va['realized']:+,.2f}; "
                 f"vs D1: ${s_vab['realized'] - s_d1['realized']:+,.2f}.")
    lines.append('')
    lines.append('### Verdict (against the pre-registered criteria)')
    lines.append('')
    lines.append('<!-- filled in after reviewing the numbers above -->')
    lines.append('')
    lines.append('### How to reproduce')
    lines.append('')
    lines.append('`python3 backtest_issue28.py` in the repo root (reads only '
                 '`bars_cache_2024_2026_adj.json`; asserts D1 and V-A '
                 'reproduction and the variant knobs before writing '
                 'anything). Trade log: '
                 '`backtest-issue28-vab-trades.csv`.')
    lines.append('')

    with open(REPORT, 'a') as f:
        f.write('\n'.join(lines))
    bw.log('report appended to %s' % REPORT)
    print('D1  end $%.2f realized $%.2f pf %.2f dd %.2f%% buys %d'
          % (s_d1['end_val'], s_d1['realized'], s_d1['pf'],
             s_d1['max_dd'] * 100, s_d1['n_buys']))
    print('V-A end $%.2f realized $%.2f pf %.2f dd %.2f%% buys %d'
          % (s_va['end_val'], s_va['realized'], s_va['pf'],
             s_va['max_dd'] * 100, s_va['n_buys']))
    print('V-AB end $%.2f realized $%.2f pf %.2f dd %.2f%% buys %d'
          % (s_vab['end_val'], s_vab['realized'], s_vab['pf'],
             s_vab['max_dd'] * 100, s_vab['n_buys']))


if __name__ == '__main__':
    main()
