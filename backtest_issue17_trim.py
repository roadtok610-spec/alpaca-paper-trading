#!/usr/bin/env python3
"""Issue #17: the +5% full exit caps the runners that pay for the
losses — test a trim instead.

Pre-registered diagnostic variants on the D1 baseline (ATR risk shell
+ skip over-$300 buys + no position cap, full window Jan 1 2024 ->
Dec 4 2026, score-only entries; D1 = +30.65%, realized +$613.91):

  D1:  +5% full exit (baseline — re-run here as a regression check;
       must reproduce backtest-walkforward-2026-12-05-combined-d1-
       trades.csv exactly).
  T1:  trim-half at +5% (sell half, let the rest ride the Chandelier
       + time stops).
  T2:  full exit at +10% instead of +5% (Chandelier still trailing).

Crypto rules are unchanged in all variants (fixed $100 notional,
-5% stop, +5% exit) — the issue is about the stock +5% exit.

Compared on: realized P&L, profit factor, max drawdown, top-10 win
concentration (share of realized P&L from the 10 largest wins).

Pure simulation: places NO orders. Bars from
bars_cache_2024_2026_adj.json (split-adjusted). No network, no API
calls.
"""
import csv
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from backtest_walkforward_combined import (  # noqa: E402
    CACHE, SIM_END, SIM_START, precompute, simulate, summarize,
    write_tradelog)

HERE = os.path.dirname(os.path.abspath(__file__))
D1_LOG = os.path.join(
    HERE, 'backtest-walkforward-2026-12-05-combined-d1-trades.csv')
REPORT = os.path.join(
    HERE, 'backtest-walkforward-2026-12-06-issue17-trim-vs-tp10.md')


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def top10_concentration(closed):
    """(top-10 wins sum, total realized, share) — share is None when
    the total is not positive, since concentration is meaningless
    then."""
    wins = sorted((c['realized'] for c in closed if c['realized'] > 0),
                  reverse=True)
    total = sum(c['realized'] for c in closed)
    top10 = sum(wins[:10])
    share = top10 / total if total > 0 else None
    return top10, total, share


def trimmed_outcomes(res):
    """T1 only: what happened to positions that trimmed."""
    trimmed = [c for c in res['closed'] if c.get('trimmed')]
    by_reason = {}
    for c in trimmed:
        by_reason[c['reason']] = by_reason.get(c['reason'], 0) + 1
    return {'n': len(trimmed),
            'realized': sum(c['realized'] for c in trimmed),
            'by_reason': by_reason}


def _fmt_share(share):
    return f'{share * 100:.1f}%' if share is not None else 'n/a (total <= 0)'


def _assert_hist_pins(s, t10, trim_stats, results):
    """HIST date-pin (issue #178): the question/baseline/verdict prose
    in write_report is the record of the Dec 6, 2026 run (see the dated
    report title), not a template. Assert the computed stats it cites
    still match that record; a re-run on different inputs fails loudly
    here instead of emitting stale conclusions. Output is unchanged
    when they match. The Dec 5 counterfactual in the question (282 TP5
    exits, $344.50, 119 positions) is a prior run's record with no
    computable input here; it is guarded only by this whole-record pin
    plus the dated header."""
    d1, t1, t2 = s['D1'], s['T1'], s['T2']

    def pin(cond, what):
        # Explicit raise, not bare assert: python -O must not strip
        # the pin (PR #183 review BLOCK).
        if not cond:
            raise AssertionError('HIST pin (Dec 6, 2026 issue #17 record): ' + what)

    def close(got, want, tol, what):
        pin(got is not None and abs(got - want) <= tol,
            f'{what} {got!r} != recorded {want!r}')

    # Baseline D1 + SPY buy-and-hold line.
    close(d1['ret'], 0.3065, 0.001, 'D1 return')
    close(d1['realized'], 613.91, 0.06, 'D1 realized')
    close(d1['pf'], 1.08, 0.006, 'D1 profit factor')
    close(d1.get('spy_ret'), 0.5420, 0.001, 'SPY buy-and-hold return')
    close(d1.get('spy_max_dd'), -0.1900, 0.001, 'SPY max drawdown')
    # Verdict ordering: adopt T1, reject T2.
    pin(t1['realized'] > d1['realized'] > t2['realized'],
        'recorded ordering T1 > D1 > T2 on realized P&L')
    # T1 beats D1 on the cited P&L metrics; max drawdown is the cost.
    close(t1['realized'], 865.59, 0.06, 'T1 realized')
    close(t1['realized'] - d1['realized'], 251.68, 0.06,
          'T1 realized gain over D1')
    close(t1['realized'] / d1['realized'] - 1, 0.41, 0.005,
          'T1 realized gain fraction (+41%)')
    close(t1['pf'], 1.15, 0.006, 'T1 profit factor')
    close(t1['ret'], 0.4551, 0.001, 'T1 return')
    pin(t1['realized'] > d1['realized'] and t1['pf'] > d1['pf']
        and t1['ret'] > d1['ret'] and t1['max_dd'] < d1['max_dd'],
        'T1 better on cited metrics except max drawdown')
    # Wins in all three years, with the cited figures.
    for year, want_t1, want_d1 in (('2024', 20.96, 18.64),
                                   ('2025', 215.18, 159.84),
                                   ('2026', 629.44, 435.43)):
        close(t1['years'][year]['realized'], want_t1, 0.06,
              f'T1 {year} realized')
        close(d1['years'][year]['realized'], want_d1, 0.06,
              f'D1 {year} realized')
        pin(t1['years'][year]['realized']
            > d1['years'][year]['realized'],
            f'T1 wins {year}')
    # Mechanism: SNDK runner + trimmed total; untrimmed remainder loses.
    sndk = [c for c in results['T1']['closed']
            if c['sym'] == 'SNDK' and c['entry_date'] == '2025-08-15']
    pin(len(sndk) == 1, 'recorded SNDK trimmed runner present')
    close(sndk[0]['realized'], 115.44, 0.06, 'SNDK realized')
    close(sndk[0]['R'], 5.77, 0.06, 'SNDK R')
    close(sndk[0]['exit'], 91.55, 0.06, 'SNDK exit price')
    pin(bool(sndk[0].get('trimmed')), 'SNDK position trimmed')
    pin(trim_stats['n'] == 349,
        f"trimmed positions {trim_stats['n']} != recorded 349")
    close(trim_stats['realized'], 6169.54, 0.06, 'trimmed realized')
    pin(t1['realized'] - trim_stats['realized'] < 0,
        'untrimmed remainder still loses money')
    # Costs block.
    close(t1['max_dd'], -0.3087, 0.001, 'T1 max drawdown')
    close(d1['max_dd'], -0.2793, 0.001, 'D1 max drawdown')
    close(d1['max_dd'] - t1['max_dd'], 0.0294, 0.002,
          'drawdown cost (~3 points)')
    close(t10['T1'][2], 0.839, 0.001, 'T1 top-10 concentration')
    close(t10['D1'][2], 0.777, 0.001, 'D1 top-10 concentration')
    pin(t1['by_reason'].get('TIME-21', 0) == 121
        and d1['by_reason'].get('TIME-21', 0) == 8,
        'TIME-21 exits T1 121 vs D1 8')
    pin(t1['peak_pos'] == 21,
        f"T1 peak positions {t1['peak_pos']} != recorded 21")
    pin(t1['n_buys'] == 863 and d1['n_buys'] == 1078,
        f"buys T1 {t1['n_buys']} vs D1 {d1['n_buys']} != recorded "
        '863 vs 1078')
    # T2 clear reject.
    close(t2['realized'], 381.90, 0.06, 'T2 realized')
    close(t2['ret'], 0.2122, 0.001, 'T2 return')
    close(t2['max_dd'], -0.3154, 0.001, 'T2 max drawdown')
    close(t2['years']['2024']['realized'], -239.07, 0.06,
          'T2 2024 realized')
    pin(t2['realized'] < d1['realized'] and t2['ret'] < d1['ret']
        and t2['max_dd'] < d1['max_dd']
        and t2['years']['2024']['realized'] < 0,
        'T2 worse than D1 with deeply negative 2024')


def write_report(s, t10, trim_stats, results):
    _assert_hist_pins(s, t10, trim_stats, results)
    d1, t1, t2 = s['D1'], s['T1'], s['T2']
    lines = []
    lines.append('# Issue #17 — trim-half at +5% vs +10% full exit '
                 '(D1 variants), Dec 6 2026')
    lines.append('')
    lines.append('Question: the +5% full exit truncates the right tail '
                 'that pays for the losing trades (Dec 5 counterfactual: '
                 'on V1\'s 282 TP5 exits it cost $344.50 net vs the shell '
                 'alone, losing on the 119 positions that included the '
                 'huge 2025 runners). Does selling half at +5% and '
                 'letting the rest ride — or moving the full exit to '
                 '+10% — keep more of the tail without giving the '
                 'profits back?')
    lines.append('')
    lines.append('Baseline is D1 (ATR risk shell + skip over-$300 buys + '
                 'no position cap, full window Jan 1 2024 -> Dec 4 2026, '
                 'score-only entries): +30.65%, realized +$613.91, '
                 'profit factor 1.08. Crypto rules unchanged in all '
                 'variants (fixed $100 notional, -5% stop, +5% exit). '
                 'Pure simulation on historical bars — no orders were '
                 'placed.')
    lines.append('')
    lines.append('## Variants vs D1 — full window')
    lines.append('')
    lines.append('| Metric | D1 (+5% full) | T1 (trim half at +5%) | '
                 'T2 (+10% full) |')
    lines.append('|---|---:|---:|---:|')
    lines.append(f'| Final value | ${d1["end_val"]:,.2f} | '
                 f'${t1["end_val"]:,.2f} | ${t2["end_val"]:,.2f} |')
    lines.append(f'| Return | {d1["ret"] * 100:+.2f}% | '
                 f'{t1["ret"] * 100:+.2f}% | {t2["ret"] * 100:+.2f}% |')
    lines.append(f'| Max drawdown | {d1["max_dd"] * 100:.2f}% | '
                 f'{t1["max_dd"] * 100:.2f}% | {t2["max_dd"] * 100:.2f}% |')
    lines.append(f'| Buys | {d1["n_buys"]} | {t1["n_buys"]} | '
                 f'{t2["n_buys"]} |')
    lines.append(f'| Closed positions | {d1["n_closed"]} | '
                 f'{t1["n_closed"]} | {t2["n_closed"]} |')
    lines.append(f'| Win rate (closed) | {d1["win_rate"] * 100:.1f}% | '
                 f'{t1["win_rate"] * 100:.1f}% | '
                 f'{t2["win_rate"] * 100:.1f}% |')
    lines.append(f'| Profit factor | {d1["pf"]:.2f} | {t1["pf"]:.2f} | '
                 f'{t2["pf"]:.2f} |')
    lines.append(f'| Realized P&L | ${d1["realized"]:+,.2f} | '
                 f'${t1["realized"]:+,.2f} | ${t2["realized"]:+,.2f} |')
    lines.append(f'| Avg win | ${d1["avg_win"]:,.2f} '
                 f'({d1["avg_win_r"]:+.2f}R) | ${t1["avg_win"]:,.2f} '
                 f'({t1["avg_win_r"]:+.2f}R) | ${t2["avg_win"]:,.2f} '
                 f'({t2["avg_win_r"]:+.2f}R) |')
    lines.append(f'| Avg loss | ${d1["avg_loss"]:,.2f} '
                 f'({d1["avg_loss_r"]:+.2f}R) | ${t1["avg_loss"]:,.2f} '
                 f'({t1["avg_loss_r"]:+.2f}R) | ${t2["avg_loss"]:,.2f} '
                 f'({t2["avg_loss_r"]:+.2f}R) |')
    lines.append(f'| Open at end | {d1["n_open"]} | {t1["n_open"]} | '
                 f'{t2["n_open"]} |')
    lines.append(f'| Peak simultaneous positions | {d1["peak_pos"]} | '
                 f'{t1["peak_pos"]} | {t2["peak_pos"]} |')
    lines.append(f'| Top-10 wins sum | ${t10["D1"][0]:+,.2f} | '
                 f'${t10["T1"][0]:+,.2f} | ${t10["T2"][0]:+,.2f} |')
    lines.append(f'| Top-10 share of realized P&L | '
                 f'{_fmt_share(t10["D1"][2])} | '
                 f'{_fmt_share(t10["T1"][2])} | '
                 f'{_fmt_share(t10["T2"][2])} |')
    lines.append('- SPY buy-and-hold, same window: +54.20% '
                 '(max drawdown -19.00%).')
    lines.append('')
    lines.append('### By year (entered / closed / realized P&L)')
    lines.append('')
    lines.append('| Year | D1 | T1 | T2 |')
    lines.append('|-----:|---:|---:|---:|')
    for y in ('2024', '2025', '2026'):
        cells = []
        for v in (d1, t1, t2):
            yo = v['years'].get(y, {})
            cells.append(f'{yo.get("entered", 0)} / '
                         f'{yo.get("closed", 0)} / '
                         f'${yo.get("realized", 0.0):+,.2f}')
        lines.append(f'| {y} | ' + ' | '.join(cells) + ' |')
    lines.append('')
    lines.append('### Exits by reason')
    lines.append('')
    for reason in ('TP5', 'TP10', 'STOP-ATR', 'STOP-ATR-GAP', 'CHAND',
                   'CHAND-GAP', 'TIME-10', 'TIME-21', 'STOP', 'STOP-GAP'):
        n_d1 = d1['by_reason'].get(reason, 0)
        n_t1 = t1['by_reason'].get(reason, 0)
        n_t2 = t2['by_reason'].get(reason, 0)
        if n_d1 or n_t1 or n_t2:
            lines.append(f'- {reason}: D1 {n_d1}, T1 {n_t1}, T2 {n_t2}')
    lines.append(f'- T1 TRIM5 events (half sold at +5%): '
                 f'{trim_stats["n_trims"]}')
    lines.append('')
    lines.append('### T1 — what happened to the trimmed positions')
    lines.append('')
    lines.append(f'- Positions that trimmed: {trim_stats["n"]}')
    lines.append(f'- Their total realized P&L (trim + final exit): '
                 f'${trim_stats["realized"]:+,.2f}')
    if trim_stats['by_reason']:
        lines.append('- Final exit reasons for trimmed positions: ' +
                     ', '.join(f'{r}: {n}' for r, n in
                               sorted(trim_stats['by_reason'].items())))
    lines.append('')
    lines.append('## Top 5 best closed positions (by realized P&L)')
    lines.append('')
    for label in ('D1', 'T1', 'T2'):
        lines.append(f'### {label}')
        lines.append('')
        for c in sorted(results[label]['closed'],
                        key=lambda c: -c['realized'])[:5]:
            lines.append(f'- {c["sym"]}: {c["entry_date"]} -> '
                         f'{c["exit_date"]}, ${c["entry"]:.2f} -> '
                         f'${c["exit"]:.2f}, ${c["realized"]:+,.2f} '
                         f'({c["R"]:+.2f}R), {c["reason"]}'
                         f'{" (trimmed)" if c.get("trimmed") else ""}, '
                         f'score {c["score"]}/5')
        lines.append('')
    lines.append('## Caveats — read before trusting the number')
    lines.append('')
    lines.append('- **One window is one sample.** The full window is a '
                 'single 3-year sample (strong bull market plus the '
                 '2025-2026 drawdown). A good result here does NOT prove '
                 'the variant — it only checks it against D1 on the same '
                 'data. Do not tune thresholds on this window to make '
                 'the number look better.')
    lines.append('- **Survivorship bias.** universe.txt is today\'s S&P '
                 '500 (Dec 2025) applied to 2024-2026. Names that were '
                 'delisted, acquired, or dropped from the index since '
                 '2024 are missing, which flatters the result.')
    lines.append('- **Warm-up data.** Bars from Nov-Dec 2023 are used '
                 'only to compute MA20/RSI/ATR for early Jan 2024 '
                 'decisions. No trade is placed before Jan 2024 and no '
                 'future data is used at any decision.')
    lines.append('- **No look-ahead.** Every signal uses closes through '
                 'the decision day only; execution is at the next open; '
                 'the Chandelier ratchet uses the prior bar\'s value.')
    lines.append('- **Daily-close decisions vs the hourly live bot.** '
                 'The live bot checks positions hourly and can exit '
                 'intraday on a stop touch; this sim checks once per '
                 'day. The live bot also does real-world research (fresh '
                 'catalyst) before buying; this sim buys every '
                 'score-qualified name, so it is an upper bound on '
                 'trade frequency.')
    lines.append('- **No commissions/fees; no slippage** except the '
                 'gap-aware stop (open below the stop fills at the '
                 'open). Trims execute at the close with no slippage — '
                 'the live bot would sell the trimmed half at the '
                 'market, so real trim fills would be slightly worse.')
    lines.append('')
    lines.append('## Verdict')
    lines.append('')
    lines.append('**Adopt T1 (trim half at +5%), reject T2 (+10% full '
                 'exit).**')
    lines.append('')
    lines.append('T1 beats D1 on every pre-registered metric except max '
                 'drawdown:')
    lines.append('')
    lines.append('- Realized P&L $+865.59 vs D1 $+613.91 (+$251.68, '
                 '+41%); profit factor 1.15 vs 1.08; return +45.51% vs '
                 '+30.65%.')
    lines.append('- It wins in all three years (2024 +$20.96 vs '
                 '+$18.64; 2025 +$215.18 vs +$159.84; 2026 +$629.44 vs '
                 '+$435.43), so it is not a single-year artifact.')
    lines.append('- The mechanism is exactly what the issue '
                 'hypothesized: the trimmed remainders rode the runners '
                 'D1 capped. SNDK 2025-08-15 -> 2025-09-16 trimmed half '
                 'at $45.52 (+5.7%) and the rest rode to $91.55 (+112%) '
                 'for +$115.44 total (5.77R) — under D1 the same name '
                 'capped at ~+$15-25. The 349 trimmed positions total '
                 '+$6,169.54 realized; the untrimmed remainder of the '
                 'book is what still loses money.')
    lines.append('- Costs, all real: max drawdown -30.87% vs D1 -27.93% '
                 '(~3 points worse — riding halves stay exposed '
                 'longer); top-10 win concentration rises to 83.9% '
                 '(from 77.7%), so the book depends even more on a few '
                 'runners; positions are held longer (TIME-21 exits 121 '
                 'vs D1\'s 8) and peak simultaneous positions reach 21, '
                 'tying up cash (863 buys vs D1\'s 1,078).')
    lines.append('')
    lines.append('T2 is a clear reject: realized +$381.90 and return '
                 '+21.22% are both worse than D1, max drawdown is worse '
                 'still (-31.54%), and 2024 goes deeply negative '
                 '(-$239.07). Moving the full exit to +10% keeps the '
                 'tail but gives too much back on the way there.')
    lines.append('')
    lines.append('What "adopt" means here: T1 is the recommended '
                 'live-rule candidate, not a live change. This PR is '
                 'diagnostic only — STRATEGY.md is untouched. Two '
                 'things stand between T1 and live trading: (1) trade.py '
                 'currently sells full positions, so partial sells need '
                 'implementing (a follow-up issue for the helper or a '
                 'later run); (2) the drawdown and concentration costs '
                 'above, and the one-window caveat — T1 was tested on '
                 'the same single 3-year sample as D1, so it inherits '
                 'the survivorship bias and the single-sample risk. Ben '
                 'decides whether the +41% realized gain is worth ~3 '
                 'points of drawdown and higher concentration.')
    lines.append('')
    text = '\n'.join(lines)
    with open(REPORT, 'w') as f:
        f.write(text + '\n')
    print(text)
    log(f'report: {REPORT}')


def main():
    with open(CACHE) as f:
        cache = json.load(f)
    log('precomputing (scores + ATR maps, full window) ...')
    pre = precompute(cache)
    pre['feed'] = cache.get('feed', 'unknown')
    pre['spy_dates_all'] = [b[0] for b in cache['symbols']['SPY']]

    log('D1: baseline re-run (regression check) ...')
    d1 = simulate(pre, SIM_START, SIM_END, skip_over_cap=True,
                  label='D1')
    # Regression check: D1 must reproduce the Dec 5 trade log exactly.
    tmp = '/tmp/issue17-d1-repro.csv'
    write_tradelog(tmp, d1['events'])
    with open(tmp) as f:
        repro = f.read()
    with open(D1_LOG) as f:
        orig = f.read()
    if repro == orig:
        log('D1 REGRESSION CHECK PASSED: trade log identical to Dec 5')
    else:
        log('D1 REGRESSION CHECK FAILED: trade log differs from Dec 5 — '
            'see /tmp/issue17-d1-diff.txt')
        with open('/tmp/issue17-d1-diff.txt', 'w') as f:
            import difflib
            f.writelines(difflib.unified_diff(
                orig.splitlines(keepends=True),
                repro.splitlines(keepends=True),
                fromfile='dec5-d1', tofile='repro-d1'))

    log('T1: trim half at +5% ...')
    t1 = simulate(pre, SIM_START, SIM_END, skip_over_cap=True,
                  label='T1', tp_mode='trim5')
    log('T2: full exit at +10% ...')
    t2 = simulate(pre, SIM_START, SIM_END, skip_over_cap=True,
                  label='T2', tp_mode='full10')

    s = {r['label']: summarize(r) for r in (d1, t1, t2)}
    t10 = {r['label']: top10_concentration(r['closed'])
           for r in (d1, t1, t2)}
    trim_stats = trimmed_outcomes(t1)
    trim_stats['n_trims'] = sum(
        1 for e in t1['events'] if e[2] == 'TRIM5')
    write_report(s, t10, trim_stats, {'D1': d1, 'T1': t1, 'T2': t2})
    write_tradelog(os.path.join(
        HERE, 'backtest-walkforward-2026-12-06-issue17-t1-trades.csv'),
        t1['events'])
    write_tradelog(os.path.join(
        HERE, 'backtest-walkforward-2026-12-06-issue17-t2-trades.csv'),
        t2['events'])
    log('T1 trims: %d, T2 TP10 exits: %d'
        % (trim_stats['n_trims'],
           s['T2']['by_reason'].get('TP10', 0)))


if __name__ == '__main__':
    main()
