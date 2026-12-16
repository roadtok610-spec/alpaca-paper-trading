#!/usr/bin/env python3
"""Issue #178 (pkgC): date-pinned record prose in the risk-shell,
risk-shell+plus5, walkforward, and walkforward-combined report
generators.

Record-only prose (baseline comparators, split-adjust paragraph,
verdicts quoting the recorded Dec 2026 runs) is guarded by
_pin178 asserts on the computed stats it cites: matching inputs emit
the prose unchanged, mutated inputs fail with AssertionError naming
the pinned record instead of emitting stale conclusions. The
walkforward verdict claims are gated on computed shares instead
(preserving the issue #35 generated-narrative contract).

Offline: synthetic fixtures only, no network/data. Run from the repo
root: python3 -m unittest discover -s tests -t .
"""
import copy
import datetime
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

import backtest_risk_shell as shell  # noqa: E402
import backtest_risk_shell_plus5 as plus5  # noqa: E402
import backtest_walkforward as wf  # noqa: E402
import backtest_walkforward_combined as comb  # noqa: E402


def _run(module, *args, **kwargs):
    """write_report into a temp dir; return report text."""
    with tempfile.TemporaryDirectory() as tmp:
        saved = {}
        for attr, name in (('REPORT', 'report.md'),
                           ('TRADELOG', 'trades.csv')):
            if hasattr(module, attr):
                saved[attr] = getattr(module, attr)
                setattr(module, attr, os.path.join(tmp, name))
        try:
            with redirect_stdout(io.StringIO()):
                module.write_report(*args, **kwargs)
            with open(os.path.join(tmp, 'report.md')) as f:
                return f.read()
        finally:
            for attr, val in saved.items():
                setattr(module, attr, val)


def _closed(sym, entry_date, exit_date, realized, r=0.5,
            reason='CHAND', entry=100.0):
    return {'sym': sym, 'entry_date': entry_date,
            'exit_date': exit_date, 'entry': entry,
            'exit': entry + realized, 'qty0': 1.0,
            'realized': realized, 'risk': 20.0, 'R': r,
            'reason': reason, 'score': 4}


def _event(date, sym, action, realized=0.0):
    return [date, sym, action, 1.0, 100.0, 100.0, realized,
            date, 100.0, 4, 0.0]


def _base_res(closed, events, end_val, **over):
    res = {
        'cash': end_val, 'positions': {}, 'closed': closed,
        'events': events,
        'equity_curve': [('2024-12-31', 1900.0),
                         ('2025-12-31', 2100.0),
                         ('2026-12-04', end_val)],
        'deployed_cost': [1000.0, 1000.0],
        'end_val': end_val, 'max_dd': -0.10, 'spy_ret': 0.5420,
        'spy_max_dd': -0.1900, 'bench_events': 0, 'cand_days': 735,
        'cand_total': 1000, 'usable': ['AAA'], 'stale': [],
        'missing': [], 'spy_dates': ['2024-01-02', '2026-12-04'],
        'feed': 'test', 'last_close': {},
    }
    res.update(over)
    return res


CACHE = {'symbols': {'SPY': [], 'AAA': []}}


def shell_fixture():
    """Synthetic result matching the recorded Dec 2026 shell run's
    pinned stats (390 closed, PF ~0.98, 2025 +$407.62 table figure,
    2026 -$423.33, worst RBLX -$65.97, exit-reason counts)."""
    closed = []
    spec = {'2024': (40, 92, -74.85), '2025': (50, 74, 407.62),
            '2026': (29, 105, -423.33)}
    for year, (n_wins, n_losses, target) in spec.items():
        items = ([_closed('AAA', f'{year}-06-01', f'{year}-06-10',
                          30.0, r=1.53) for _ in range(n_wins)]
                 + [_closed('AAA', f'{year}-06-01', f'{year}-06-10',
                            -20.0, r=-0.6803)
                    for _ in range(n_losses)])
        # One balancer win carries the year to its recorded total.
        items[0]['realized'] += target - sum(
            c['realized'] for c in items)
        closed += items
    worst = next(c for c in closed
                  if c['exit_date'].startswith('2024')
                  and c['realized'] < 0)
    closed[0]['realized'] += worst['realized'] + 65.97
    worst.update(sym='RBLX', entry_date='2024-05-06',
                 exit_date='2024-05-09', realized=-65.97, R=-3.30,
                 reason='STOP-ATR-GAP')
    events = []
    for year, n in (('2024', 138), ('2025', 124), ('2026', 133)):
        events += [_event(f'{year}-06-01', 'AAA', 'BUY')
                   for _ in range(n)]
    for action, n in (('CHAND', 179), ('CHAND-GAP', 45),
                      ('STOP-ATR', 43), ('STOP-ATR-GAP', 26),
                      ('TIME-10', 35), ('TIME-21', 62)):
        events += [_event('2026-06-10', 'AAA', action)
                   for _ in range(n)]
    return _base_res(closed, events, 1957.74, max_dd=-0.2959)


def plus5_fixture():
    """Synthetic result matching the recorded Dec 5, 2026 combined
    run's pinned stats (776 closed, TP5 355, reason aggregates,
    year totals, worst FDX/RBLX, 8 open, +$26.09 unrealized)."""
    groups = []  # (reason, [realized, ...])
    groups.append(('TP5', [18.0] * 355))
    groups.append(('CHAND', [10.0] * 12 + [-12.81] * 165 + [-13.27]))
    groups.append(('CHAND-GAP', [-12.81] * 47 + [-12.63]))
    # CHAND+CHAND-GAP: 120 - 212*12.81 - 13.27 - 12.63 = -2621.62
    groups.append(('STOP-ATR', [-20.0] * 95))
    gap = [-82.37, -65.97] + [-27.66] * 42 + [-28.12]
    groups.append(('STOP-ATR-GAP', gap))  # sums to -1338.18
    groups.append(('TIME-10', [-5.0] * 48 + [-27.80]))
    groups.append(('TIME-21', [-5.0] * 6))
    items = []
    holds = [5] * 200 + [9] * 100 + [10] * 55  # median 5, mean 6.90
    for reason, amounts in groups:
        for amt in amounts:
            items.append({'reason': reason, 'realized': amt})
    assert len(items) == 776
    # Assign exit years proportionally per reason group, then spread
    # each year's deficit over that year's TP5 items (preserves the
    # TP5 aggregate to within the $0.05 year-target rounding).
    quotas = {'2024': 219, '2025': 235, '2026': 322}
    targets = {'2024': -145.12, '2025': 282.17, '2026': 189.64}
    by_reason = {}
    for it in items:
        by_reason.setdefault(it['reason'], []).append(it)
    for group in by_reason.values():
        n = len(group)
        cuts = [round(n * quotas[y] / 776) for y in quotas]
        cuts[-1] = n - cuts[0] - cuts[1]
        idx = 0
        for year, k in zip(quotas, cuts):
            for it in group[idx:idx + k]:
                it['year'] = year
            idx += k
    for year in quotas:
        deficit = targets[year] - sum(
            it['realized'] for it in items if it['year'] == year)
        tp5_year = [it for it in items
                    if it['year'] == year and it['reason'] == 'TP5']
        for it in tp5_year:
            it['realized'] += deficit / len(tp5_year)
    closed, tp5_i = [], 0
    for it in items:
        exit_d = datetime.date(int(it['year']), 6, 15)
        if it['reason'] == 'TP5':
            entry_d = exit_d - datetime.timedelta(days=holds[tp5_i])
            tp5_i += 1
        else:
            entry_d = datetime.date(int(it['year']), 6, 1)
        closed.append(_closed(
            'AAA', entry_d.isoformat(), exit_d.isoformat(),
            it['realized'],
            r=0.5 if it['realized'] > 0 else -0.5,
            reason=it['reason']))
    fdx = next(c for c in closed if c['realized'] == -82.37)
    fdx.update(sym='FDX', R=-4.12)
    rblx = next(c for c in closed if c['realized'] == -65.97)
    rblx.update(sym='RBLX', R=-3.30)
    events = [_event('2024-06-01', 'AAA', 'BUY') for _ in range(784)]
    events += [_event(c['exit_date'], c['sym'], c['reason'],
                      c['realized']) for c in closed]
    positions = {f'OP{i}': {'qty': 1.0, 'entry': 100.0,
                            'entry_date': '2026-11-01',
                            'trimmed': False, 'realized': 0.0,
                            'risk': 20.0, 'score': 4}
                 for i in range(8)}
    last_close = {sym: 100.0 + 26.09 / 8 for sym in positions}
    return _base_res(closed, events, 2352.83, max_dd=-0.2747,
                     positions=positions, last_close=last_close)


def wf_fixture():
    """Synthetic result matching the recorded Dec 2026 baseline
    (20 closed / -$145.12, 6 open, 5 trimmed banking $72.25,
    +$460.79 unrealized, end $2,387.92)."""
    closed = ([_closed('AAA', '2024-03-01', '2024-06-01', 7.01,
                       r=0.56, reason='STOP') for _ in range(5)]
              + [_closed('AAA', '2026-03-01', '2026-06-01',
                         -180.17 / 15, r=-1.04, reason='STOP')
                 for _ in range(15)])
    syms = ['LLY', 'MCK', 'WRB', 'ORLY', 'CAH', 'TSCO']
    positions, last_close = {}, {}
    for i, sym in enumerate(syms):
        positions[sym] = {
            'qty': 1.0, 'entry': 100.0,
            'entry_date': '2024-01-05' if i < 4 else '2026-02-02',
            'trimmed': i < 5, 'realized': 14.45 if i < 5 else 0.0,
            'risk': 12.5, 'score': 4}
        last_close[sym] = 100.0 + 460.79 / 6
    events = ([_event('2024-03-01', 'AAA', 'BUY') for _ in range(12)]
              + [_event('2026-03-01', 'AAA', 'BUY') for _ in range(14)]
              + [_event(c['exit_date'], 'AAA', 'STOP', c['realized'])
                 for c in closed]
              + [_event('2025-06-01', sym, 'TRIM', 14.45)
                 for sym in syms[:5]])
    # Trims in 2025 would break the zero-trades-2025 quiet year;
    # bank them in 2024 instead (recorded trims were 2024/2026).
    for e in events:
        if e[2] == 'TRIM':
            e[0] = '2024-09-01'
    return _base_res(closed, events, 2387.92, max_dd=-0.0511,
                     positions=positions, last_close=last_close)


def _summary(**over):
    s = {
        'label': 'X', 'end_val': 2000.0, 'ret': 0.0,
        'realized_total': 0.0, 'realized_return': 0.0,
        'unrealized': 0.0, 'avg_deployed': 1000.0,
        'avg_deployed_frac': 0.5, 'days_in_market': 700,
        'n_days': 735, 'days_in_market_frac': 0.95,
        'max_dd': -0.10, 'spy_ret': 0.5420, 'spy_max_dd': -0.1900,
        'n_buys': 700, 'n_sells': 700, 'n_closed': 700, 'n_wins': 300,
        'win_rate': 0.43, 'avg_win': 16.0, 'avg_win_r': 1.0,
        'avg_loss': -13.0, 'avg_loss_r': -0.8, 'pf': 0.97,
        'realized': 0.0, 'total_cost': 0.0, 'realized_net': 0.0,
        'pf_net': 0.97, 'n_cost_fallbacks': 0, 'n_open': 5,
        'years': {y: {'entered': 200, 'closed': 200, 'realized': 0.0}
                  for y in ('2024', '2025', '2026')},
        'by_reason': {'TP5': 282}, 'bench_events': 0,
        'cand_days': 735, 'cand_total': 1000, 'peak_pos': 10,
        'n_shrunk': 277, 'shrunk_notional': 117697.0,
        'n_skip_small': 93, 'n_skip_cap': 60502, 'n_skip_cash': 109073,
        'n_veto_ext': 0, 'n_cap_blocked': 271, 'n_scaled_buys': 0,
        'n_stock_buys': 700, 'avg_scale': 1.0, 'gate_days': 127,
        'gate_checks': 635, 'gate_passes': 118, 'gate_vetoes': 75,
        'gate_unknowns': 442,
    }
    s.update(over)
    return s


def combined_fixture():
    """Summaries/tp5 matching the recorded Dec 5, 2026 combined run."""
    s = {
        'V1': _summary(label='V1', ret=-0.0840, end_val=1832.05,
                       realized_total=-167.73, pf=0.97, n_closed=715),
        'V2': _summary(label='V2', ret=0.0012, end_val=2002.36,
                       realized_total=3.14, pf=1.01, spy_ret=-0.0361,
                       spy_max_dd=-0.1146, peak_pos=7),
        'D1': _summary(label='D1', ret=0.3065, end_val=2613.04,
                       realized_total=613.91, n_wins=514,
                       avg_win=16.16, peak_pos=13),
        'D2': _summary(label='D2', ret=-0.0054, end_val=1989.12,
                       peak_pos=6),
    }
    tp5 = {
        'V1': {'n': 282, 'rows': [], 'actual': 1000.0, 'cf': 1344.50,
               'better': 119, 'worse': 162, 'same': 1,
               'by_reason': {'CHAND': 282}, 'median_diff': -4.49},
        'V2': {'n': 26, 'rows': [], 'actual': 500.0, 'cf': 356.09,
               'better': 9, 'worse': 17, 'same': 0,
               'by_reason': {'CHAND': 26}, 'median_diff': -10.08},
    }
    res = {'closed': [_closed('AAA', '2026-01-05', '2026-02-05', 10.0)],
           'positions': {}, 'last_close': {}, 'usable': ['AAA'],
           'stale': [], 'missing': [], 'feed': 'test',
           'spy_dates': ['2024-01-02', '2026-12-04']}
    return s, tp5, copy.deepcopy(res), copy.deepcopy(res)


class RiskShellPinTestCase(unittest.TestCase):
    def test_matching_inputs_emit_recorded_prose(self):
        text = _run(shell, shell_fixture(), CACHE)
        self.assertIn('## How to read the headline (-2.11%)', text)
        self.assertIn('390 closed', text)
        self.assertIn('Verdict: test passed as a risk fix', text)
        self.assertIn('## First run (unadjusted data, Dec 2026)', text)

    def test_mutated_spy_fails_intro_pin(self):
        res = shell_fixture()
        res['spy_ret'] = 0.10
        with self.assertRaisesRegex(AssertionError,
                                    'intro baseline comparator'):
            _run(shell, res, CACHE)

    def test_held_across_named_gap_fails_split_pin(self):
        res = shell_fixture()
        res['closed'].append(_closed('SNAP', '2024-01-02',
                                     '2024-03-01', -10.0))
        with self.assertRaisesRegex(AssertionError,
                                    'split-adjust paragraph'):
            _run(shell, res, CACHE)

    def test_mutated_end_val_fails_how_to_read_pin(self):
        res = shell_fixture()
        res['end_val'] = 2600.0
        with self.assertRaisesRegex(AssertionError, 'how-to-read'):
            _run(shell, res, CACHE)


class Plus5PinTestCase(unittest.TestCase):
    def test_matching_inputs_emit_recorded_prose(self):
        text = _run(plus5, plus5_fixture(), CACHE)
        self.assertIn('## Baseline context', text)
        self.assertIn('- Combined: $2,000 -> $2,352.83', text)
        self.assertIn('As of Dec 5, 2026, nothing live had changed',
                      text)

    def test_mutated_spy_fails_intro_pin(self):
        res = plus5_fixture()
        res['spy_ret'] = -0.10
        with self.assertRaisesRegex(AssertionError,
                                    'intro baseline comparator'):
            _run(plus5, res, CACHE)

    def test_held_across_named_gap_fails_split_pin(self):
        res = plus5_fixture()
        res['closed'].append(_closed('SMCI', '2024-09-01',
                                     '2024-11-15', -10.0))
        with self.assertRaisesRegex(AssertionError,
                                    'split-adjust paragraph'):
            _run(plus5, res, CACHE)

    def test_mutated_closed_count_fails_baseline_context_pin(self):
        res = plus5_fixture()
        res['closed'].append(_closed('AAA', '2026-07-01',
                                     '2026-07-10', 1.0))
        with self.assertRaisesRegex(AssertionError, 'baseline context'):
            _run(plus5, res, CACHE)

    def test_mutated_tp5_fails_verdict_pin(self):
        res = plus5_fixture()
        tp5_item = next(c for c in res['closed']
                        if c['reason'] == 'TP5')
        tp5_item['realized'] = -50.0
        with self.assertRaisesRegex(AssertionError, 'plus5 verdict'):
            _run(plus5, res, CACHE)


class WalkforwardGateTestCase(unittest.TestCase):
    def test_matching_inputs_emit_recorded_prose(self):
        text = _run(wf, wf_fixture(), CACHE)
        self.assertIn('mostly UNREALIZED: 6 open positions '
                      '(LLY, MCK, WRB, ORLY, CAH, TSCO)', text)
        self.assertIn('zero trades in 2025', text)
        self.assertIn('## First run (unadjusted data, Dec 2026)', text)

    def test_held_across_named_gap_fails_split_pin(self):
        res = wf_fixture()
        res['closed'].append(_closed('SNAP', '2024-01-02',
                                     '2024-03-01', -10.0))
        with self.assertRaisesRegex(AssertionError,
                                    'split-adjust paragraph'):
            _run(wf, res, CACHE)

    def test_tiny_unrealized_is_not_mostly_unrealized(self):
        closed = [_closed('AAA', '2026-01-05', '2026-02-05', 500.0,
                          reason='STOP')]
        res = _base_res(
            closed, [_event('2026-01-05', 'AAA', 'BUY'),
                     _event('2026-02-05', 'AAA', 'STOP', 500.0)],
            2501.0,
            positions={'BBB': {'qty': 1.0, 'entry': 100.0,
                               'entry_date': '2026-11-25',
                               'trimmed': False, 'realized': 0.0,
                               'risk': 12.5, 'score': 4}},
            last_close={'BBB': 101.0})
        text = _run(wf, res, CACHE)
        self.assertIn('not mostly unrealized', text)
        self.assertNotIn('mostly UNREALIZED', text)
        self.assertNotIn('diverge because', text)

    def _else_branch_res(self, entry_date):
        closed = [_closed('AAA', '2026-01-05', '2026-02-05', 100.0,
                          reason='STOP')]
        return _base_res(
            closed, [_event('2026-01-05', 'AAA', 'BUY'),
                     _event('2026-02-05', 'AAA', 'STOP', 100.0)],
            2300.0,
            positions={'BBB': {'qty': 1.0, 'entry': 100.0,
                               'entry_date': entry_date,
                               'trimmed': False, 'realized': 0.0,
                               'risk': 12.5, 'score': 4}},
            last_close={'BBB': 300.0})

    def test_material_old_gap_diverges(self):
        text = _run(wf, self._else_branch_res('2024-01-05'), CACHE)
        self.assertIn('diverge because', text)
        self.assertIn('capital sits in open positions for years', text)

    def test_material_young_gap_does_not_diverge(self):
        text = _run(wf, self._else_branch_res('2026-11-01'), CACHE)
        self.assertNotIn('diverge because', text)
        self.assertIn('not, on its own, evidence', text)


class CombinedPinTestCase(unittest.TestCase):
    def _run_combined(self, s, tp5, res_v1, res_v2):
        return _run(comb, s, tp5, s['D1'], s['D2'], res_v1, res_v2,
                    CACHE, {})

    def test_matching_inputs_emit_recorded_prose(self):
        text = self._run_combined(*combined_fixture())
        self.assertIn('do not trade it live on Monday', text)
        self.assertIn('- SPY buy-and-hold, same window: +54.20%', text)
        self.assertIn('- SPY buy-and-hold, same window: -3.61%', text)
        self.assertIn('MU +$156', text)

    def test_mutated_spy_fails_baseline_prose_pin(self):
        s, tp5, r1, r2 = combined_fixture()
        s['V1']['spy_ret'] = 0.10
        with self.assertRaisesRegex(AssertionError,
                                    'baseline/SPY prose'):
            self._run_combined(s, tp5, r1, r2)

    def test_mutated_skip_cash_fails_dominated_pin(self):
        s, tp5, r1, r2 = combined_fixture()
        s['V1']['n_skip_cash'] = 0
        with self.assertRaisesRegex(AssertionError, 'skip-count'):
            self._run_combined(s, tp5, r1, r2)

    def test_mutated_gated_spy_fails_extra_spy_pin(self):
        s, tp5, r1, r2 = combined_fixture()
        s['V2']['spy_ret'] = 0.20
        with self.assertRaisesRegex(AssertionError,
                                    'gated-window SPY'):
            self._run_combined(s, tp5, r1, r2)

    def test_mutated_gate_unknowns_fails_lower_bound_pin(self):
        s, tp5, r1, r2 = combined_fixture()
        s['V2']['gate_unknowns'] = 0
        with self.assertRaisesRegex(AssertionError, 'lower-bound'):
            self._run_combined(s, tp5, r1, r2)

    def test_mutated_skip_cap_fails_diagnostic_pin(self):
        s, tp5, r1, r2 = combined_fixture()
        s['D1']['n_skip_cap'] = 0
        with self.assertRaisesRegex(AssertionError, 'diagnostic'):
            self._run_combined(s, tp5, r1, r2)

    def test_mutated_tp5_better_fails_huge_runners_pin(self):
        s, tp5, r1, r2 = combined_fixture()
        tp5['V1']['better'] = 3
        with self.assertRaisesRegex(AssertionError, 'huge-runners'):
            self._run_combined(s, tp5, r1, r2)

    def test_mutated_d1_ret_fails_verdict_pin(self):
        s, tp5, r1, r2 = combined_fixture()
        s['D1']['ret'] = -0.10
        with self.assertRaisesRegex(AssertionError,
                                    'combined verdict'):
            self._run_combined(s, tp5, r1, r2)


if __name__ == '__main__':
    unittest.main()
