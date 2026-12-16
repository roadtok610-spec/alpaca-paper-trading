#!/usr/bin/env python3
"""Re-score existing backtest variants on realized return (issue #18).

Reads the committed trades CSVs (no simulation is re-run) plus the SPY
trading calendar from the split-adjusted bars cache (read-only), and
writes backtest-realized-rescore-2026-12-06.md: the realized-first table
for V1, D1 and shell-only, with an appendix for the other variants the
combined report hardcodes.

Why two realized figures per variant: the reports' Realized P&L rows are
full-precision sums from the simulation; the CSV re-score sums
realized_pnl_usd rounded to cents per event, so it agrees only to about
$0.15. The table leads with the report figure (it matches the issue's
anchor numbers exactly) and shows the CSV re-score as a cross-check.
Unrealized comes from the identity final - start == realized +
unrealized, using the report figure. Average capital deployed and days
in market come from the CSV event stream at cost basis
(verdict.rescore_trades_csv).

Usage:
  python3 rescore.py [--cache bars_cache_2024_2026_adj.json]
                     [--out backtest-realized-rescore-2026-12-06.md]
Stdlib only, no network, no orders, no live state. The cache is read,
never written.
"""
import argparse
import csv
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import verdict  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, 'bars_cache_2024_2026_adj.json')
OUT = os.path.join(HERE, 'backtest-realized-rescore-2026-12-06.md')
START_CASH = 2000.0
FULL_START = '2024-01-01'
FULL_END = '2026-12-04'

# (label, trades csv, end value, window start, window end,
#  report realized P&L, report closed positions, report win rate)
# Report figures are from the published reports (see the md for sources).
MAIN = [
    ('D1 — shell + +5%, skip over-$300 names (diagnostic)',
     'backtest-walkforward-2026-12-05-combined-d1-trades.csv',
     2613.04, FULL_START, FULL_END, 613.91, 1068, 48.1),
    ('Shell-only (ATR risk shell, Design 1)',
     'backtest-risk-shell-2024-2026-trades.csv',
     1957.74, FULL_START, FULL_END, -90.57, 390, 30.5),
    ('V1 — shell + +5%, shrink to $300 (the live rules)',
     'backtest-walkforward-2026-12-05-combined-v1-trades.csv',
     1832.05, FULL_START, FULL_END, -167.73, 715, 43.8),
]
APPENDIX = [
    # Score-only baseline: the report's Realized P&L row (-$145.12) counts
    # closed positions only. The banked figure adds +$72.25 of trims on
    # the six still-open positions (from the report's open-positions
    # section); unrealized is the identity on the banked figure.
    ('Score-only baseline (the +19.40% headline)',
     'backtest-walkforward-2024-2026-trades.csv',
     2387.92, FULL_START, FULL_END, -72.87, 20, 25.0),
    ('Shell + +5% (plus5 script, $500 cap, no count cap)',
     'backtest-risk-shell-plus5-2024-2026-trades.csv',
     2352.83, FULL_START, FULL_END, 326.69, 776, 47.3),
    ('Gated +5% only, Jun–Dec 2026 (quick-profit V1)',
     'backtest-walkforward-2026-06-01-qp-v1.csv',
     2143.00, '2026-06-01', FULL_END, 143.78, 57, 49.1),
]


def load_trading_days(cache_path, start, end):
    with open(cache_path) as f:
        cache = json.load(f)
    return [b[0] for b in cache['symbols']['SPY']
            if start <= b[0] <= end]


def money(x):
    return f'${x:,.2f}'


def signed(x):
    return f'${x:+,.2f}'


def rescore_one(cache_days, label, csv_name, end_val, start, end,
                report_realized, report_closed, report_win_rate):
    days = [d for d in cache_days if start <= d <= end]
    v = verdict.rescore_trades_csv(os.path.join(HERE, csv_name),
                                   START_CASH, end_val, days)
    gap = v['realized'] - report_realized
    if abs(gap) > 0.50:
        raise SystemExit(
            f'{label}: CSV realized {signed(v["realized"])} disagrees with '
            f'the report {signed(report_realized)} by {signed(gap)} — '
            f'beyond per-event rounding; refusing to publish')
    if abs(gap) > 0.15:
        print(f'WARNING {label}: CSV/report realized gap {signed(gap)}',
              file=sys.stderr)
    unrealized = (end_val - START_CASH) - report_realized
    # Crypto buys dated on a non-trading day (weekend/holiday bar) are
    # applied on the next trading day by the deployed-series rebuild.
    trading = set(days)
    with open(os.path.join(HERE, csv_name), newline='') as f:
        off_calendar_crypto = sum(
            1 for r in csv.DictReader(f)
            if r['action'] == 'BUY' and '/' in r['symbol']
            and r['date'] not in trading)
    return {
        'label': label, 'csv': csv_name, 'end_val': end_val,
        'report_realized': report_realized,
        'csv_realized': v['realized'],
        'realized_return': report_realized / START_CASH,
        'total_return': end_val / START_CASH - 1,
        'unrealized': unrealized,
        'avg_deployed': v['avg_deployed'],
        'avg_deployed_frac': v['avg_deployed_frac'],
        'days_in_market': v['days_in_market'],
        'n_days': v['n_days'],
        'days_in_market_frac': v['days_in_market_frac'],
        'n_closed': v['n_closed'],
        'win_rate': v['win_rate'],
        'report_closed': report_closed,
        'report_win_rate': report_win_rate,
        'off_calendar_crypto_events': off_calendar_crypto,
    }


def row(r):
    return (
        f'| {r["label"]} | {signed(r["report_realized"])} | '
        f'{r["realized_return"] * 100:+.2f}% | '
        f'{money(r["end_val"])} | {r["total_return"] * 100:+.2f}% | '
        f'{signed(r["unrealized"])} | '
        f'{money(r["avg_deployed"])} ({r["avg_deployed_frac"] * 100:.1f}%) | '
        f'{r["days_in_market"]}/{r["n_days"]} '
        f'({r["days_in_market_frac"] * 100:.1f}%) | '
        f'{r["n_closed"]} | {r["win_rate"] * 100:.1f}% |')


HEADER = ('| Variant | Realized P&L | Realized return | Final value | '
          'Total return | Unrealized P&L | Avg capital deployed | '
          'Days in market | Closed | Win rate |')
SEPARATOR = ('|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|')



# Appendix comparator figures quoted in the prose below. These are
# labelled published-report constants, not recomputed inputs; the
# identities they claim against the appendix rows are asserted in
# render_report so a changed row cannot leave stale prose behind.
BASELINE_CLOSED_REALIZED = -145.12   # report Realized P&L row (closed only)
BASELINE_OPEN_TRIMS = 72.25          # trims banked on still-open positions
PLUS5_BY_YEAR = (-145.12, 282.17, 189.64)
# "Almost nothing left open" threshold for the verdict prose.
SMALL_UNREALIZED = 50.0


def psigned(x):
    """Signed money as written in prose: +$613.91 / -$90.57."""
    return f'+${x:,.2f}' if x >= 0 else f'-${-x:,.2f}'


def pct(x):
    return f'{x * 100:+.2f}%'


def render_report(main_rows, app_rows):
    """Report text computed from the rescored rows. Every verdict
    clause is either interpolated from the rows or emitted only when
    the condition it claims actually holds for them, so re-running on
    different inputs cannot republish the recorded conclusions."""
    d1, shell, v1 = main_rows
    baseline, plus5, gated = app_rows
    # Identity claims made in the appendix prose.
    assert abs(BASELINE_CLOSED_REALIZED + BASELINE_OPEN_TRIMS
               - baseline['report_realized']) < 0.005, baseline
    assert abs(sum(PLUS5_BY_YEAR) - plus5['report_realized']) < 0.005, plus5

    lines = []
    lines.append('# Re-scored on realized return — V1, D1, shell-only '
                 '(issue #18)')
    lines.append('')
    intro = ('The Dec 5 combined report compared these variants on '
             'final value. Final value marks open positions at their '
             'last close, so it rewards not selling. This table '
             're-scores the same three full-window variants (Jan 1, '
             '2024 to Dec 4, 2026, $2,000 start) leading with realized '
             'P&L — cash actually banked — with final value secondary '
             'and the unrealized portion broken out. ')
    names = ['D1', 'Shell-only', 'V1']
    by_realized = [names[i] for i in sorted(
        range(3), key=lambda i: -main_rows[i]['report_realized'])]
    by_final = [names[i] for i in sorted(
        range(3), key=lambda i: -main_rows[i]['end_val'])]
    only_positive = [names[i] for i, r in enumerate(main_rows)
                     if r['report_realized'] > 0]
    if (by_realized == by_final and only_positive == ['D1']
            and abs(d1['unrealized']) <= SMALL_UNREALIZED):
        intro += ('The ranking is unchanged: D1 is the only variant '
                  'that makes money by trading, and its gain is '
                  'realized, not a bull-market mark on open positions.')
    else:
        intro += (f'The realized ranking is {" > ".join(by_realized)} '
                  f'(final-value ranking: {" > ".join(by_final)}); '
                  f'{len(only_positive)} of the three variants made '
                  f'money by trading, and D1 unrealized P&L is '
                  f'{psigned(d1["unrealized"])}.')
    lines.append(intro)
    lines.append('')
    lines.append(HEADER)
    lines.append(SEPARATOR)
    for r in main_rows:
        lines.append(row(r))
    lines.append('')
    lines.append('## Ranking on realized return (the verdict)')
    lines.append('')
    d1_bullet = (f'- D1 (skip over-$300 names): '
                 f'**{psigned(d1["report_realized"])} '
                 f'({pct(d1["realized_return"])}) realized** on a '
                 f'{money(d1["end_val"])} final value — ')
    if (d1['report_realized'] > 0
            and abs(d1['unrealized']) <= SMALL_UNREALIZED):
        d1_bullet += (f'the {pct(d1["total_return"])} headline is real '
                      f'trading profit; only {psigned(d1["unrealized"])} '
                      f'of it is unrealized.')
    elif d1['report_realized'] > 0:
        d1_bullet += (f'the {pct(d1["total_return"])} headline includes '
                      f'{psigned(d1["unrealized"])} of unrealized P&L on '
                      f'open positions, so it is not all banked trading '
                      f'profit.')
    else:
        d1_bullet += (f'the {pct(d1["total_return"])} headline includes '
                      f'{psigned(d1["unrealized"])} of unrealized P&L; D1 '
                      f'did not make money by trading on this input.')
    lines.append(d1_bullet)
    shell_bullet = (f'- Shell-only: {psigned(shell["report_realized"])} '
                    f'({pct(shell["realized_return"])}) realized on a '
                    f'{money(shell["end_val"])} final value — ')
    if shell['unrealized'] > 0:
        shell_bullet += (f'the {pct(shell["total_return"])} headline '
                         f'flatters it by {money(shell["unrealized"])} of '
                         f'unrealized open positions.')
    elif shell['unrealized'] < 0:
        shell_bullet += (f'the {pct(shell["total_return"])} headline '
                         f'understates it by '
                         f'{money(-shell["unrealized"])} of unrealized '
                         f'losses on open positions.')
    else:
        shell_bullet += (f'the {pct(shell["total_return"])} headline has '
                         f'no unrealized component.')
    lines.append(shell_bullet)
    v1_bullet = (f'- V1 (the live rules: shrink to $300): '
                 f'{psigned(v1["report_realized"])} '
                 f'({pct(v1["realized_return"])}) realized on a '
                 f'{money(v1["end_val"])} final value — ')
    if abs(v1['unrealized']) <= SMALL_UNREALIZED:
        v1_bullet += (f'the {pct(v1["total_return"])} headline is honest '
                      f'here only because almost nothing is left open '
                      f'({psigned(v1["unrealized"])} unrealized).')
    else:
        v1_bullet += (f'the {pct(v1["total_return"])} headline differs '
                      f'from the realized record by '
                      f'{psigned(v1["unrealized"])} of unrealized P&L '
                      f'left open, so it is not a realized-only figure.')
    lines.append(v1_bullet)
    spread = d1['report_realized'] - v1['report_realized']
    if spread > 0:
        spread_text = f'D1 beats V1 by {money(spread)}'
    elif spread < 0:
        spread_text = f'D1 trails V1 by {money(-spread)}'
    else:
        spread_text = 'D1 matches V1'
    lines.append(f'- The spread that matters is realized: {spread_text} '
                 f'of banked P&L on identical entries — the '
                 f'shrink-vs-skip decision, not the market.')
    lines.append('')
    lines.append('## Method — where every number comes from')
    lines.append('')
    max_gap = max(abs(r['csv_realized'] - r['report_realized'])
                  for r in main_rows)
    if max_gap <= 0.15:
        agreement = 'agrees to within $0.15 (per-event cent rounding)'
    else:
        agreement = (f'agrees to within ${max_gap:.2f} (larger than '
                     f'per-event cent rounding alone would suggest)')
    lines.append('- Realized P&L: the published reports\' full-precision '
                 'figures (combined report diagnostics table for V1/D1, '
                 'shell report headline for shell-only). The CSV re-score '
                 'independently recomputes them from the committed trade '
                 f'logs and {agreement}: V1 '
                 f'{psigned(v1["csv_realized"])}, D1 '
                 f'{psigned(d1["csv_realized"])}, shell-only '
                 f'{psigned(shell["csv_realized"])}.')
    unreal_list = (f'D1 {psigned(d1["unrealized"])}, '
                   f'V1 {psigned(v1["unrealized"])}, '
                   f'shell-only {psigned(shell["unrealized"])}')
    baseline_gain = baseline['end_val'] - START_CASH
    if (all(abs(r['unrealized']) <= SMALL_UNREALIZED for r in main_rows)
            and baseline_gain > 0
            and baseline['unrealized'] > 0.5 * baseline_gain):
        unreal_tail = (f'The three variants leave almost nothing open '
                       f'({unreal_list}), so their final-value headlines '
                       f'were already close to their realized records — '
                       f'unlike the score-only baseline below, whose '
                       f'{pct(baseline["total_return"])} was mostly '
                       f'unrealized.')
    else:
        unreal_tail = (f'The three variants leave ({unreal_list}) open, '
                       f'so their final-value headlines differ from '
                       f'their realized records by those amounts; the '
                       f'score-only baseline below has '
                       f'{psigned(baseline["unrealized"])} unrealized on '
                       f'a {pct(baseline["total_return"])} headline.')
    lines.append('- Unrealized P&L: the identity final value - '
                 f'${START_CASH:,.0f} - realized P&L. {unreal_tail}')
    d1_crypto = d1.get('off_calendar_crypto_events')
    v1_crypto = v1.get('off_calendar_crypto_events')
    if d1_crypto is not None and v1_crypto is not None:
        if d1_crypto == v1_crypto and d1_crypto > 0:
            crypto_text = (f'Crypto buys that execute on a weekend bar '
                           f'({d1_crypto} events in V1/D1) are applied '
                           f'on the next trading day')
        elif d1_crypto == v1_crypto:
            crypto_text = ('No crypto buys executed on a weekend bar '
                           'in V1/D1; any that did would be applied on '
                           'the next trading day')
        else:
            crypto_text = (f'Crypto buys that execute on a weekend bar '
                           f'(D1 {d1_crypto} events, V1 {v1_crypto} '
                           f'events) are applied on the next trading day')
    else:
        crypto_text = ('Crypto buys that execute on a weekend bar are '
                       'applied on the next trading day')
    lines.append('- Average capital deployed: mean end-of-day cost basis '
                 'of open positions, rebuilt from the trade-log event '
                 f'stream over the {d1["n_days"]}-day SPY calendar from '
                 'the split-adjusted bars cache (read-only). Days in '
                 f'market: trading days with any position open. '
                 f'{crypto_text}, the same point the simulation marks '
                 'to market.')
    def closed_text(r, word=True):
        return (f'{r["n_closed"]}{" closed" if word else ""}, '
                f'{r["win_rate"] * 100:.1f}%')
    if all(r['n_closed'] == r['report_closed']
           and abs(r['win_rate'] * 100 - r['report_win_rate']) < 0.05
           for r in main_rows):
        lines.append('- Closed / win rate: counted from the trade logs; '
                     'they match the published reports exactly (V1 '
                     f'{closed_text(v1)}; D1 {closed_text(d1, False)}; '
                     f'shell-only {closed_text(shell, False)}).')
    else:
        def vs_report(r):
            return (f'{closed_text(r)} vs report {r["report_closed"]} '
                    f'closed, {r["report_win_rate"]:.1f}%')
        lines.append('- Closed / win rate: counted from the trade logs; '
                     'they do not all match the published reports (V1 '
                     f'{vs_report(v1)}; D1 {vs_report(d1)}; '
                     f'shell-only {vs_report(shell)}).')
    lines.append('- Generated by `rescore.py` (verdict.rescore_trades_csv); '
                 're-run it to regenerate this file.')
    lines.append('')
    lines.append('## Appendix — other variants on the same basis')
    lines.append('')
    lines.append('The combined report hardcodes these columns; their '
                 'realized-first figures are here so those tables can be '
                 'rewritten the same way.')
    lines.append('')
    lines.append(HEADER)
    lines.append(SEPARATOR)
    for r in app_rows:
        lines.append(row(r))
    lines.append('')
    baseline_bullet = (
        f'- Score-only baseline: the report\'s Realized P&L row '
        f'({psigned(BASELINE_CLOSED_REALIZED)}) counts closed positions '
        f'only. The banked figure above '
        f'({psigned(baseline["report_realized"])}) adds '
        f'{psigned(BASELINE_OPEN_TRIMS)} of trims banked on the six '
        f'still-open positions; unrealized '
        f'{psigned(baseline["unrealized"])} is the identity on the '
        f'banked figure. ')
    if (baseline['avg_deployed_frac'] < 0.5
            and baseline['days_in_market_frac'] >= 0.9):
        baseline_bullet += (
            f'Its {baseline["avg_deployed_frac"] * 100:.1f}% average '
            f'deployment is the 2025 freeze made visible: the portfolio '
            f'sat full on six 2024 entries all year, so the cash was '
            f'barely working even though a position was open almost '
            f'every day.')
    else:
        baseline_bullet += (
            f'Its {baseline["avg_deployed_frac"] * 100:.1f}% average '
            f'deployment, with a position open '
            f'{baseline["days_in_market"]}/{baseline["n_days"]} days, '
            f'does not show the low-deployment freeze reading; that '
            f'interpretation does not apply to this input.')
    lines.append(baseline_bullet)
    by_year = psigned(PLUS5_BY_YEAR[0]) + ''.join(
        f' + {money(x)}' if x >= 0 else f' - {money(-x)}'
        for x in PLUS5_BY_YEAR[1:])
    lines.append(f'- Shell + +5% (plus5 script): realized '
                 f'{psigned(plus5["report_realized"])} is the sum of its '
                 f'by-year table ({by_year}); the CSV re-score gives '
                 f'{psigned(plus5["csv_realized"])}.')
    empty_days = gated['n_days'] - gated['days_in_market']
    day_word = 'day' if empty_days == 1 else 'days'
    if gated['avg_deployed_frac'] < 0.5:
        deployment_text = (f'the gate kept deployment low '
                           f'({gated["avg_deployed_frac"] * 100:.1f}%)')
    else:
        deployment_text = (f'deployment was '
                           f'{gated["avg_deployed_frac"] * 100:.1f}% '
                           f'(not low)')
    lines.append(f'- Gated +5% only (Jun–Dec 2026): {gated["n_days"]} '
                 f'trading days in the window; {deployment_text} and '
                 f'the book was empty {empty_days} {day_word}.')
    lines.append('')
    return '\n'.join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--cache', default=CACHE)
    ap.add_argument('--out', default=OUT)
    args = ap.parse_args()
    cache_days = load_trading_days(args.cache, FULL_START, FULL_END)
    main_rows = []
    for spec in MAIN:
        r = rescore_one(cache_days, *spec)
        main_rows.append(r)
        print(f'{r["label"]}: realized {signed(r["report_realized"])} '
              f'(CSV {signed(r["csv_realized"])}), final '
              f'{money(r["end_val"])}, unrealized '
              f'{signed(r["unrealized"])}, avg deployed '
              f'{money(r["avg_deployed"])}')
    app_rows = []
    for spec in APPENDIX:
        r = rescore_one(cache_days, *spec)
        app_rows.append(r)
        print(f'[appendix] {r["label"]}: realized '
              f'{signed(r["report_realized"])} (CSV '
              f'{signed(r["csv_realized"])}), final '
              f'{money(r["end_val"])}, unrealized '
              f'{signed(r["unrealized"])}, avg deployed '
              f'{money(r["avg_deployed"])}')

    # Cross-checks the reader can verify from the published reports.
    assert main_rows[0]['report_realized'] == 613.91
    assert main_rows[2]['report_realized'] == -167.73
    ranking = [r['report_realized'] for r in main_rows]
    assert ranking[0] > ranking[1] > ranking[2], ranking

    text = render_report(main_rows, app_rows)
    with open(args.out, 'w') as f:
        f.write(text + '\n')
    print(f'wrote {args.out}')


if __name__ == '__main__':
    main()
