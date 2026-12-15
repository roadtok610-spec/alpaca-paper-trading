#!/usr/bin/env python3
"""Issue #8 diagnostic: D1's two biggest loss sources.

Pre-registered variants (see backtest-issue8-chandelier-gap.md, written
before this script ran): V-A disables the Chandelier; V-B widens the ATR
stop 2x -> 3x with qty re-scaled to the same $20 risk. Both are run
against the D1 baseline (shell + +5% + skip over-$300 + no count cap) in
the same harness and window (Jan 1 2024 - Dec 4 2026).

The run first re-runs D1 and asserts it reproduces the published Dec 5
numbers; if it does not, the variant comparison is invalid and the script
exits non-zero before trusting any variant result.

Pure simulation: places NO orders, reads only the local split-adjusted
bars cache. Writes variant trade logs + appends results to the report.
"""
import json
import os
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import backtest_walkforward_combined as bw

HERE = os.path.dirname(os.path.abspath(__file__))
REPORT = os.path.join(HERE, 'backtest-issue8-chandelier-gap.md')

# Published D1 numbers (Dec 5 combined run) — reproduction targets.
D1_END = 2613.04
D1_REALIZED = 613.91
D1_BUYS = 1078
D1_TP5 = 491


def reason_pnl(res):
    tot, cnt = defaultdict(float), defaultdict(int)
    for c in res['closed']:
        tot[c['reason']] += c['realized']
        cnt[c['reason']] += 1
    return tot, cnt


def fmt_table(s):
    rows = [
        ('End value', f"${s['end_val']:,.2f}"),
        ('Return', f"{s['ret'] * 100:+.2f}%"),
        ('Max drawdown', f"{s['max_dd'] * 100:.2f}%"),
        ('Buys', str(s['n_buys'])),
        ('Closed positions', str(s['n_closed'])),
        ('Win rate', f"{s['win_rate'] * 100:.1f}%"),
        ('Profit factor', f"{s['pf']:.2f}"),
        ('Realized P&L', f"${s['realized']:+,.2f}"),
        ('Avg win', f"${s['avg_win']:.2f} ({s['avg_win_r']:+.2f}R)"),
        ('Avg loss', f"${s['avg_loss']:.2f} ({s['avg_loss_r']:+.2f}R)"),
        ('Open at end', str(s['n_open'])),
        ('Peak simultaneous positions', str(s['peak_pos'])),
        ('Loser-bench triggers', str(s['bench_events'])),
        ('Buys skipped over $300 cap', str(s['n_skip_cap'])),
    ]
    return '\n'.join(f'| {k} | {v} |' for k, v in rows)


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


def _assert_hist_pins(s_d1, s_va):
    """HIST date-pin (issue #178): the '222 CHAND + 93 CHAND-GAP exits
    removed' prose appended below is the record of the Dec 6, 2026
    run, not a template. Assert the computed exit counts it cites
    still match that record; a re-run on different inputs fails loudly
    here instead of emitting stale conclusions. Output is unchanged
    when they match. (The V-A $0.00-by-construction half is already
    asserted in main.)"""
    def pin(cond, what):
        # Explicit raise, not bare assert: python -O must not strip
        # the pin (PR #183 review BLOCK).
        if not cond:
            raise AssertionError('HIST pin (Dec 6, 2026 issue #8 record): ' + what)

    pin(s_d1['by_reason'].get('CHAND', 0) == 222,
        f"D1 CHAND exits {s_d1['by_reason'].get('CHAND', 0)} != "
        'recorded 222')
    pin(s_d1['by_reason'].get('CHAND-GAP', 0) == 93,
        f"D1 CHAND-GAP exits {s_d1['by_reason'].get('CHAND-GAP', 0)} "
        '!= recorded 93')
    pin(s_va['by_reason'].get('CHAND', 0) == 0
        and s_va['by_reason'].get('CHAND-GAP', 0) == 0,
        'V-A removes all Chandelier exits ($0.00 by construction)')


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
    # Harness-knob checks: the variants must actually do what they claim.
    bw.log('D1 reproduced: end $%.2f, realized $%.2f, %d buys — OK'
           % (s_d1['end_val'], s_d1['realized'], s_d1['n_buys']))

    bw.log('V-A: Chandelier disabled ...')
    va = bw.simulate(pre, bw.SIM_START, bw.SIM_END, skip_over_cap=True,
                     label='V-A no-chand', use_chand=False)
    s_va = bw.summarize(va)
    assert s_va['by_reason'].get('CHAND', 0) == 0, 'V-A still has CHAND exits'
    assert s_va['by_reason'].get('CHAND-GAP', 0) == 0, \
        'V-A still has CHAND-GAP exits'
    _assert_hist_pins(s_d1, s_va)

    bw.log('V-B: stop 3xATR ...')
    vb = bw.simulate(pre, bw.SIM_START, bw.SIM_END, skip_over_cap=True,
                     label='V-B stop-3x', stop_atr=3.0)
    s_vb = bw.summarize(vb)
    # Wider stop with the same $20 risk must shrink quantities: the
    # average sized notional of buys must be below D1's.
    d1_sized = [e[12] for e in d1['events'] if e[2] == 'BUY']
    vb_sized = [e[12] for e in vb['events'] if e[2] == 'BUY']
    assert sum(vb_sized) / len(vb_sized) < sum(d1_sized) / len(d1_sized), \
        'V-B did not shrink average sized notional'

    bw.write_tradelog(
        os.path.join(HERE, 'backtest-issue8-va-trades.csv'), va['events'])
    bw.write_tradelog(
        os.path.join(HERE, 'backtest-issue8-vb-trades.csv'), vb['events'])

    tot_d1, _ = reason_pnl(d1)
    tot_va, _ = reason_pnl(va)
    tot_vb, _ = reason_pnl(vb)
    chand_d1 = tot_d1['CHAND'] + tot_d1['CHAND-GAP']
    gap_d1 = tot_d1['STOP-ATR-GAP']
    gap_vb = tot_vb['STOP-ATR-GAP']

    lines = []
    lines.append('### Headline (all variants: D1 rules, full window Jan 2024 – Dec 2026)')
    lines.append('')
    lines.append('| Metric | D1 baseline | V-A: no Chandelier | V-B: stop 3×ATR |')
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
                     f"{fmt(s_vb[key])} |")
    lines.append('')
    lines.append('### V-A: no Chandelier — exits by reason')
    lines.append('')
    lines.append(reason_table(va))
    lines.append('')
    lines.append('### V-B: stop 3×ATR — exits by reason')
    lines.append('')
    lines.append(reason_table(vb))
    lines.append('')
    lines.append('### Targeted loss sources vs D1')
    lines.append('')
    lines.append(f"- Chandelier total (CHAND + CHAND-GAP): D1 "
                 f"${chand_d1:+,.2f} → V-A $0.00 by construction "
                 f"(222 CHAND + 93 CHAND-GAP exits removed). "
                 f"V-A realized P&L vs D1: "
                 f"${s_va['realized'] - s_d1['realized']:+,.2f}.")
    lines.append(f"- STOP-ATR-GAP total: D1 ${gap_d1:+,.2f} "
                 f"({s_d1['by_reason'].get('STOP-ATR-GAP', 0)} exits, "
                 f"avg ${gap_d1 / s_d1['by_reason'].get('STOP-ATR-GAP', 1):+.2f}) "
                 f"→ V-B ${gap_vb:+,.2f} "
                 f"({s_vb['by_reason'].get('STOP-ATR-GAP', 0)} exits, "
                 f"avg ${gap_vb / s_vb['by_reason'].get('STOP-ATR-GAP', 1):+.2f}).")
    lines.append('')
    lines.append('### Verdict (against the pre-registered criteria)')
    lines.append('')
    lines.append('<!-- filled in after reviewing the numbers above -->')
    lines.append('')
    lines.append('### How to reproduce')
    lines.append('')
    lines.append('`python3 backtest_issue8.py` in the repo root (reads only '
                 '`bars_cache_2024_2026_adj.json`; asserts D1 reproduction '
                 'and the variant knobs before writing anything). Trade logs: '
                 '`backtest-issue8-va-trades.csv`, '
                 '`backtest-issue8-vb-trades.csv`.')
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
    print('V-B end $%.2f realized $%.2f pf %.2f dd %.2f%% buys %d'
          % (s_vb['end_val'], s_vb['realized'], s_vb['pf'],
             s_vb['max_dd'] * 100, s_vb['n_buys']))


if __name__ == '__main__':
    main()
