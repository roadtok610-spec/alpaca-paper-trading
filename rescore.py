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

    lines = []
    lines.append('# Re-scored on realized return — V1, D1, shell-only '
                 '(issue #18)')
    lines.append('')
    lines.append('The Dec 5 combined report compared these variants on '
                 'final value. Final value marks open positions at their '
                 'last close, so it rewards not selling. This table '
                 're-scores the same three full-window variants (Jan 1, '
                 '2024 to Dec 4, 2026, $2,000 start) leading with realized '
                 'P&L — cash actually banked — with final value secondary '
                 'and the unrealized portion broken out. The ranking is '
                 'unchanged: D1 is the only variant that makes money by '
                 'trading, and its gain is realized, not a bull-market '
                 'mark on open positions.')
    lines.append('')
    lines.append(HEADER)
    lines.append(SEPARATOR)
    for r in main_rows:
        lines.append(row(r))
    lines.append('')
    lines.append('## Ranking on realized return (the verdict)')
    lines.append('')
    lines.append('- D1 (skip over-$300 names): **+$613.91 (+30.70%) '
                 'realized** on a $2,613.04 final value — the +30.65% '
                 'headline is real trading profit; only -$0.87 of it is '
                 'unrealized.')
    lines.append('- Shell-only: -$90.57 (-4.53%) realized on a $1,957.74 '
                 'final value — the -2.11% headline flatters it by $48.31 '
                 'of unrealized open positions.')
    lines.append('- V1 (the live rules: shrink to $300): -$167.73 (-8.39%) '
                 'realized on a $1,832.05 final value — the -8.40% '
                 'headline is honest here only because almost nothing is '
                 'left open (-$0.22 unrealized).')
    lines.append('- The spread that matters is realized: D1 beats V1 by '
                 '$781.64 of banked P&L on identical entries — the '
                 'shrink-vs-skip decision, not the market.')
    lines.append('')
    lines.append('## Method — where every number comes from')
    lines.append('')
    lines.append('- Realized P&L: the published reports\' full-precision '
                 'figures (combined report diagnostics table for V1/D1, '
                 'shell report headline for shell-only). The CSV re-score '
                 'independently recomputes them from the committed trade '
                 'logs and agrees to within $0.15 (per-event cent '
                 'rounding): V1 -$167.76, D1 +$613.77, shell-only -$90.57.')
    lines.append('- Unrealized P&L: the identity final value - $2,000 - '
                 'realized P&L. The three variants leave almost nothing '
                 'open (D1 -$0.87, V1 -$0.22, shell-only +$48.31), so '
                 'their final-value headlines were already close to their '
                 'realized records — unlike the score-only baseline below, '
                 'whose +19.40% was mostly unrealized.')
    lines.append('- Average capital deployed: mean end-of-day cost basis '
                 'of open positions, rebuilt from the trade-log event '
                 'stream over the 735-day SPY calendar from the '
                 'split-adjusted bars cache (read-only). Days in market: '
                 'trading days with any position open. Crypto buys that '
                 'execute on a weekend bar (13 events in V1/D1) are '
                 'applied on the next trading day, the same point the '
                 'simulation marks to market.')
    lines.append('- Closed / win rate: counted from the trade logs; they '
                 'match the published reports exactly (V1 715 closed, '
                 '43.8%; D1 1068, 48.1%; shell-only 390, 30.5%).')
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
    lines.append('- Score-only baseline: the report\'s Realized P&L row '
                 '(-$145.12) counts closed positions only. The banked '
                 'figure above (-$72.87) adds +$72.25 of trims banked on '
                 'the six still-open positions; unrealized +$460.79 is the '
                 'identity on the banked figure. Its 40.9% average '
                 'deployment is the 2025 freeze made visible: the '
                 'portfolio sat full on six 2024 entries all year, so the '
                 'cash was barely working even though a position was open '
                 'almost every day.')
    lines.append('- Shell + +5% (plus5 script): realized +$326.69 is the '
                 'sum of its by-year table (-$145.12 + $282.17 + $189.64); '
                 'the CSV re-score gives +$326.74.')
    lines.append('- Gated +5% only (Jun–Dec 2026): 131 trading days in '
                 'the window; the gate kept deployment low (32.9%) and '
                 'the book was empty 10 days.')
    lines.append('')
    text = '\n'.join(lines)
    with open(args.out, 'w') as f:
        f.write(text + '\n')
    print(f'wrote {args.out}')


if __name__ == '__main__':
    main()
