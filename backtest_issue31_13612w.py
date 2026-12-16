#!/usr/bin/env python3
"""Issue #31 diagnostic: 13612W momentum ranking (Keller & Keuning /
VAA) replaces the 0-5 score for buy selection, on the D1 walk-forward.

Pre-registered variant (see backtest-issue31-13612w.md, written before
this script ran): D1 with the entry ranking replaced by the 13612W
momentum rank — mom = 12*r1m + 4*r3m + 2*r6m + 1*r12m, r1m skipping
the most recent week (Jegadeesh-Titman), buy bar mom > 0, candidate
close above its own 200-day MA, top 2 per day. Everything else = D1
(skip over-$300, Chandelier kept as in the published D1, +5% exit,
time stops, max 2 buys/day, loser bench). Same window Jan 1 2024 -
Dec 4 2026, same harness.

The run first re-runs D1 and asserts it reproduces the published
issue #8 numbers; if it does not, the variant comparison is invalid
and the script exits non-zero before trusting any variant result.
Knob assertions then prove the treatment actually did what it claims:
every treatment buy has mom > 0, every treatment buy's decision-day
close is above its 200-day MA, no treatment buy executes before the
first mom signal exists, and the treatment's buy set differs from
D1's (the ranking change must change something).

Pure simulation: places NO orders, reads only the local split-adjusted
bars cache (freshness verified first, issue #5). Writes the variant
trade log + appends results to the report.
"""
import bisect
import json
import os
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import backtest_walkforward_combined as bw
from cache_freshness import verify_or_exit

HERE = os.path.dirname(os.path.abspath(__file__))
REPORT = os.path.join(HERE, 'backtest-issue31-13612w.md')

# Published numbers (issue #8 report) — reproduction targets.
D1_END = 2613.04
D1_REALIZED = 613.91
D1_BUYS = 1078
D1_TP5 = 491
DOWN_START = '2026-06-01'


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


def window_stats(res, start, end):
    """Closed trades entered in [start, end]: count, realized P&L,
    wins, win rate."""
    sel = [c for c in res['closed'] if start <= c['entry_date'] <= end]
    wins = [c for c in sel if c['realized'] > 0]
    return {'n': len(sel),
            'realized': sum(c['realized'] for c in sel),
            'wins': len(wins),
            'win_rate': len(wins) / len(sel) if sel else 0.0}


def _assert_hist_pins(first_mom_date, d1, tr, down_d1, down_tr):
    """HIST date-pin (issue #178): the warm-up / candidate-day /
    down-window prose appended below is the record of the Dec 6, 2026
    run, not a template. Assert the computed stats it cites still
    match that record; a re-run on different inputs fails loudly here
    instead of emitting stale conclusions. Output is unchanged when
    they match. 'The window the 0-5 score had no edge in' is the
    prior walk-forward premise; the computable guard is the pinned
    down-window split itself."""
    def pin(cond, what):
        # Explicit raise, not bare assert: python -O must not strip
        # the pin (PR #183 review BLOCK).
        if not cond:
            raise AssertionError('HIST pin (Dec 6, 2026 issue #31 record): ' + what)

    def close(got, want, tol, what):
        pin(got is not None and abs(got - want) <= tol,
            f'{what} {got!r} != recorded {want!r}')

    # Warm-up: treatment could not trade before the first mom signal;
    # D1 traded from Jan 2024, so the headline gap includes warm-up.
    pin(first_mom_date == '2024-07-10',
        f'first 13612W signal {first_mom_date} != recorded 2024-07-10')
    d1_buys = [e[0] for e in d1['events'] if e[2] == 'BUY']
    tr_buys = [e[0] for e in tr['events'] if e[2] == 'BUY']
    pin(bool(d1_buys) and min(d1_buys) == '2024-01-03',
        f"first D1 buy {min(d1_buys) if d1_buys else None} != "
        'recorded 2024-01-03 (D1 traded from Jan 2024)')
    pin(bool(tr_buys) and min(tr_buys) > first_mom_date,
        'no treatment buy before the first mom signal')
    # Candidate-day gap is the disclosed warm-up cost, same definition
    # both sides (issue #40 counting).
    pin(tr['cand_days'] == 605 and d1['cand_days'] == 735,
        f"candidate days treatment {tr['cand_days']} vs D1 "
        f"{d1['cand_days']} != recorded 605 vs 735")
    pin(tr['cand_total'] == 132074 and d1['cand_total'] == 157001,
        f"candidates treatment {tr['cand_total']} vs D1 "
        f"{d1['cand_total']} != recorded 132074 vs 157001")
    # Down-window split figures.
    pin(down_d1['n'] == 226 and down_tr['n'] == 250,
        f"down-window trades D1 {down_d1['n']} vs 13612W "
        f"{down_tr['n']} != recorded 226 vs 250")
    close(down_d1['realized'], 147.58, 0.06, 'down-window D1 realized')
    close(down_tr['realized'], -537.90, 0.06,
          'down-window 13612W realized')
    pin(down_d1['wins'] == 115 and down_tr['wins'] == 103,
        f"down-window wins D1 {down_d1['wins']} vs 13612W "
        f"{down_tr['wins']} != recorded 115 vs 103")
    close(down_d1['win_rate'], 0.509, 0.001, 'down-window D1 win rate')
    close(down_tr['win_rate'], 0.412, 0.001,
          'down-window 13612W win rate')


def main():
    verify_or_exit(bw.CACHE)
    with open(bw.CACHE) as f:
        cache = json.load(f)
    bw.log('precomputing (scores, 13612W mom, ATR maps) ...')
    pre = bw.precompute(cache)
    pre['feed'] = cache.get('feed', 'unknown')
    pre['spy_dates_all'] = [b[0] for b in cache['symbols']['SPY']]
    first_mom_date = min(pre['mom_by_date'])
    bw.log(f'first 13612W signal: {first_mom_date} '
           f'({len(pre["mom_by_date"])} signal days)')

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

    bw.log('13612W treatment (mom ranking, mom > 0, close > MA200) ...')
    tr = bw.simulate(pre, bw.SIM_START, bw.SIM_END, skip_over_cap=True,
                     label='13612W', rank_by='mom13612')
    s_tr = bw.summarize(tr)

    # --- knob checks: the treatment must actually do what it claims ---
    buys_tr = [e for e in tr['events'] if e[2] == 'BUY']
    assert buys_tr, '13612W treatment bought nothing'
    # Every buy's ranking metric (event score field) is mom > 0.
    assert all(e[9] > 0 for e in buys_tr), \
        '13612W buy with mom <= 0: %s' % \
        [e for e in buys_tr if e[9] <= 0][:3]
    # No buy before the first mom signal can exist.
    assert all(e[0] > first_mom_date for e in buys_tr), \
        '13612W buy before the first mom signal'
    # Every buy's decision-day close is above its 200-day MA. The
    # decision is the close of the bar before the execution (entry)
    # date; re-derive it from the cache, not from the sim's memory.
    ma200_map = pre['ma200_map']
    bar_of, dates_of = pre['bar_of'], pre['dates_of']
    for e in buys_tr:
        sym, exec_date = e[1], e[0]
        dl = dates_of[sym]
        j = bisect.bisect_left(dl, exec_date)
        assert j > 0, f'{sym} buy {exec_date} has no prior bar'
        dec_date = dl[j - 1]
        close_d = bar_of[sym][dec_date][3]
        ma200_d = ma200_map[sym][dec_date]
        assert close_d > ma200_d, \
            f'{sym} bought {exec_date} (decided {dec_date}) with close ' \
            f'${close_d:.2f} <= MA200 ${ma200_d:.2f}'
    # The ranking change must change the buys: D1 and the treatment
    # cannot have identical buy sets.
    buys_d1 = [(e[0], e[1]) for e in d1['events'] if e[2] == 'BUY']
    buys_tr_set = [(e[0], e[1]) for e in buys_tr]
    assert buys_d1 != buys_tr_set, \
        '13612W buy set identical to D1 — the ranking changed nothing'
    bw.log('knob checks OK: %d buys, all mom > 0, all closes > MA200, '
           'buy set differs from D1' % len(buys_tr))

    down_d1 = window_stats(d1, DOWN_START, bw.SIM_END)
    down_tr = window_stats(tr, DOWN_START, bw.SIM_END)
    _assert_hist_pins(first_mom_date, d1, tr, down_d1, down_tr)

    bw.write_tradelog(
        os.path.join(HERE, 'backtest-issue31-13612w-trades.csv'),
        tr['events'])

    lines = []
    lines.append('## Results')
    lines.append('')
    lines.append('<!-- appended by backtest_issue31_13612w.py -->')
    lines.append('### Headline (both: D1 rules, full window Jan 2024 – Dec 2026; '
                 'the only difference is the entry ranking)')
    lines.append('')
    lines.append('| Metric | D1 baseline (0-5 score) | 13612W treatment |')
    lines.append('|---|---:|---:|')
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
        lines.append(f"| {key} | {fmt(s_d1[key])} | {fmt(s_tr[key])} |")
    lines.append('')
    lines.append(f'- First 13612W signal: {first_mom_date}. The treatment '
                 f'could not trade before then (252 trading days of '
                 f'history required); D1 traded from Jan 2024. The '
                 f'headline gap therefore includes the warm-up cost.')
    lines.append(f'- Treatment candidate days: {tr["cand_days"]} days with '
                 f'a 13612W signal ({tr["cand_total"]} candidates passing '
                 f'mom > 0 and close > MA200, counted before the '
                 f'position/BANNED filter); D1: {d1["cand_days"]} days, '
                 f'{d1["cand_total"]} evaluations (same definition: days '
                 f'with any scored candidate; evaluations with score >= '
                 f'buy bar, before the position/BANNED filter — issue '
                 f'#40). The remaining day gap is the disclosed warm-up '
                 f'cost (first 13612W signal {first_mom_date}), not a '
                 f'definition mismatch.')
    lines.append('')
    lines.append('### 13612W — exits by reason')
    lines.append('')
    lines.append(reason_table(tr))
    lines.append('')
    lines.append('### Down-window split (trades entered Jun 1 – Dec 4, 2026; '
                 'the window the 0-5 score had no edge in)')
    lines.append('')
    lines.append('| Metric | D1 | 13612W |')
    lines.append('|---|---:|---:|')
    lines.append(f"| Trades entered | {down_d1['n']} | {down_tr['n']} |")
    lines.append(f"| Realized P&L | ${down_d1['realized']:+,.2f} | "
                 f"${down_tr['realized']:+,.2f} |")
    lines.append(f"| Wins | {down_d1['wins']} | {down_tr['wins']} |")
    lines.append(f"| Win rate | {down_d1['win_rate'] * 100:.1f}% | "
                 f"{down_tr['win_rate'] * 100:.1f}% |")
    lines.append('')
    lines.append('### Realized P&L by year (closed positions, by exit year)')
    lines.append('')
    lines.append('| Year | D1 realized | 13612W realized |')
    lines.append('|---|---:|---:|')
    for y in ('2024', '2025', '2026'):
        lines.append(f"| {y} | ${s_d1['years'][y]['realized']:+,.2f} | "
                     f"${s_tr['years'][y]['realized']:+,.2f} |")
    lines.append('')
    lines.append('### Top 5 best 13612W closed positions (by realized P&L)')
    lines.append('')
    for c in sorted(tr['closed'], key=lambda c: -c['realized'])[:5]:
        lines.append(f"- {c['sym']}: {c['entry_date']} -> {c['exit_date']}, "
                     f"${c['entry']:.2f} -> ${c['exit']:.2f}, "
                     f"${c['realized']:+,.2f} ({c['R']:+.2f}R), "
                     f"{c['reason']}, mom {c['score']:+.3f}")
    lines.append('')
    lines.append('### Top 5 worst 13612W closed positions (by realized P&L)')
    lines.append('')
    for c in sorted(tr['closed'], key=lambda c: c['realized'])[:5]:
        lines.append(f"- {c['sym']}: {c['entry_date']} -> {c['exit_date']}, "
                     f"${c['entry']:.2f} -> ${c['exit']:.2f}, "
                     f"${c['realized']:+,.2f} ({c['R']:+.2f}R), "
                     f"{c['reason']}, mom {c['score']:+.3f}")
    lines.append('')
    lines.append('### Verdict (against the pre-registered criteria)')
    lines.append('')
    lines.append('<!-- filled in after reviewing the numbers above -->')
    lines.append('')
    lines.append('### How to reproduce')
    lines.append('')
    lines.append('`python3 backtest_issue31_13612w.py` in the repo root '
                 '(reads only `bars_cache_2024_2026_adj.json` after '
                 'verifying its freshness; asserts D1 reproduction and '
                 'the variant knobs before writing anything). Trade log: '
                 '`backtest-issue31-13612w-trades.csv`. Unit tests: '
                 '`python3 -m unittest tests.test_issue31_13612w -v`.')
    lines.append('')

    with open(REPORT, 'a') as f:
        f.write('\n'.join(lines))
    bw.log('report appended to %s' % REPORT)
    print('D1    end $%.2f realized $%.2f pf %.2f dd %.2f%% buys %d'
          % (s_d1['end_val'], s_d1['realized'], s_d1['pf'],
             s_d1['max_dd'] * 100, s_d1['n_buys']))
    print('13612W end $%.2f realized $%.2f pf %.2f dd %.2f%% buys %d'
          % (s_tr['end_val'], s_tr['realized'], s_tr['pf'],
             s_tr['max_dd'] * 100, s_tr['n_buys']))
    print('DOWN  D1 n=%d realized $%.2f win %.1f%% | 13612W n=%d '
          'realized $%.2f win %.1f%%'
          % (down_d1['n'], down_d1['realized'],
             down_d1['win_rate'] * 100, down_tr['n'],
             down_tr['realized'], down_tr['win_rate'] * 100))


if __name__ == '__main__':
    main()
