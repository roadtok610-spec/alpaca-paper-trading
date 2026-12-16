#!/usr/bin/env python3
"""Issue #178 (pkgB): HIST date-pins are assert-or-fail.

The historical verdict prose in these six backtest scripts is the
record of the Dec 6, 2026 runs. Each script now asserts the computed
stats that prose cites before emitting it: stubbed recorded inputs
pass (and write_report emits the recorded prose), mutated inputs
raise AssertionError naming the HIST pin instead of emitting stale
conclusions. Offline, no network, no orders; report paths are
redirected to temp files.
"""
import contextlib
import copy
import io
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import backtest_atr_extension_veto as atr  # noqa: E402
import backtest_issue17_trim as i17  # noqa: E402
import backtest_issue19_voltarget as i19  # noqa: E402
import backtest_issue20_dsr_pbo as i20  # noqa: E402
import backtest_issue31_13612w as i31  # noqa: E402
import backtest_issue8 as i8  # noqa: E402


def _closed(sym, realized, r, entry_date='2025-01-02',
            exit_date='2025-01-09', entry=100.0, exit_=110.0,
            reason='TP5', score=5, trimmed=False):
    return {'sym': sym, 'realized': realized, 'R': r,
            'entry_date': entry_date, 'exit_date': exit_date,
            'entry': entry, 'exit': exit_, 'reason': reason,
            'score': score, 'trimmed': trimmed}


# ---------------------------------------------------------------- ATR
def _atr_stub():
    s1 = {'realized': 613.91, 'win_rate': 0.481, 'n_buys': 1078}
    s2 = {'realized': 310.67, 'win_rate': 0.455, 'n_buys': 1015,
          'n_veto_ext': 21863}
    rows = [_closed('CRM', 57.14, 2.86), _closed('SNDK', 53.94, 2.70),
            _closed('TPR', 40.02, 2.00), _closed('APP', 36.59, 1.83),
            _closed('SNDK', 36.08, 1.80),
            _closed('FIS', -60.86, -3.04, reason='STOP-ATR-GAP')]
    ext = {'n': 383, 'realized': -203.44, 'n_full_stops': 87,
           'rows': rows}
    return s1, s2, ext, ['OPEN1']


class TestAtrHistPin(unittest.TestCase):
    def test_recorded_inputs_pass(self):
        atr._assert_hist_pins(*_atr_stub())

    def test_mutations_fail(self):
        def mut_ext_realized(a):
            a[2]['realized'] = 50.0  # net winners, not losers

        def mut_stops(a):
            a[2]['n_full_stops'] = 0

        def mut_worst_r(a):
            a[2]['rows'][-1]['R'] = -0.5  # no -2R..-3R gap

        def mut_veto_breadth(a):
            a[1]['n_veto_ext'] = 3  # not reshaping the book

        def mut_replacement(a):
            a[1]['realized'] = 900.0  # replacements did better

        def mut_best_winners(a):
            for c in a[2]['rows'][:5]:
                c['R'] = 0.5  # no +1.8R..+2.9R winners given up

        def mut_no_winners(a):
            for c in a[2]['rows'][:5]:
                c['realized'] = -1.0  # best-entries heading has none

        def mut_verdict_branch(a):
            a[1]['win_rate'] = 0.50  # mixed headline, not REJECT

        def mut_buys(a):
            a[1]['n_buys'] = a[0]['n_buys']  # buys do not fall by 63
            a[2]['n'] = 2
            a[3].clear()

        for mutate in (mut_ext_realized, mut_stops, mut_worst_r,
                       mut_veto_breadth, mut_replacement,
                       mut_best_winners, mut_no_winners,
                       mut_verdict_branch, mut_buys):
            args = copy.deepcopy(_atr_stub())
            mutate(args)
            with self.assertRaisesRegex(AssertionError, 'HIST pin'):
                atr._assert_hist_pins(*args)


# ------------------------------------------------------------- issue17
def _summary(**kw):
    base = {'end_val': 2613.04, 'ret': 0.3065, 'max_dd': -0.2793,
            'n_buys': 1078, 'n_closed': 1068, 'win_rate': 0.481,
            'pf': 1.08, 'realized': 613.91, 'avg_win': 16.16,
            'avg_win_r': 0.88, 'avg_loss': -13.88, 'avg_loss_r': -0.76,
            'n_open': 10, 'peak_pos': 13, 'spy_ret': 0.5420,
            'spy_max_dd': -0.1900,
            'years': {y: {'entered': 1, 'closed': 1, 'realized': r}
                      for y, r in (('2024', 18.64), ('2025', 159.84),
                                   ('2026', 435.43))},
            'by_reason': {'TP5': 491, 'TIME-21': 8}}
    base.update(kw)
    return base


def _i17_stub():
    d1 = _summary()
    t1 = _summary(end_val=2910.20, ret=0.4551, max_dd=-0.3087,
                  n_buys=863, n_closed=850, win_rate=0.454, pf=1.15,
                  realized=865.59, n_open=13, peak_pos=21,
                  years={y: {'entered': 1, 'closed': 1, 'realized': r}
                         for y, r in (('2024', 20.96), ('2025', 215.18),
                                      ('2026', 629.44))},
                  by_reason={'TP5': 34, 'TIME-21': 121})
    t2 = _summary(end_val=2424.38, ret=0.2122, max_dd=-0.3154,
                  n_buys=763, n_closed=754, win_rate=0.374, pf=1.06,
                  realized=381.90, n_open=9, peak_pos=11,
                  years={y: {'entered': 1, 'closed': 1, 'realized': r}
                         for y, r in (('2024', -239.07),
                                      ('2025', 116.13),
                                      ('2026', 504.84))},
                  by_reason={'TP10': 208, 'TIME-21': 17})
    s = {'D1': d1, 'T1': t1, 'T2': t2}
    t10 = {'D1': (476.79, 613.91, 0.777),
           'T1': (726.50, 865.59, 0.839),
           'T2': (602.37, 381.90, 1.577)}
    trim_stats = {'n': 349, 'realized': 6169.54, 'n_trims': 353,
                  'by_reason': {'CHAND': 175, 'TIME-21': 117}}
    sndk = _closed('SNDK', 115.44, 5.77, entry_date='2025-08-15',
                   exit_date='2025-09-16', entry=43.06, exit_=91.55,
                   reason='TIME-21', trimmed=True)
    results = {lab: {'closed': [sndk] if lab == 'T1'
                     else [_closed('AAA', 10.0, 0.5)]}
               for lab in ('D1', 'T1', 'T2')}
    return s, t10, trim_stats, results


class TestIssue17HistPin(unittest.TestCase):
    def test_recorded_inputs_pass_and_emit_prose(self):
        s, t10, trim_stats, results = _i17_stub()
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, 'report.md')
            old = i17.REPORT
            i17.REPORT = path
            try:
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    i17.write_report(s, t10, trim_stats, results)
            finally:
                i17.REPORT = old
            with open(path) as f:
                text = f.read()
        self.assertEqual(text, out.getvalue())
        self.assertIn('**Adopt T1 (trim half at +5%), reject T2', text)
        self.assertIn('SPY buy-and-hold, same window: +54.20%', text)
        self.assertIn('349 trimmed positions total +$6,169.54', text)

    def test_mutations_fail_before_writing(self):
        def mut_baseline(a):
            a[0]['D1'].update(ret=0.0, realized=0.0, pf=1.0)

        def mut_spy(a):
            a[0]['D1'].update(spy_ret=0.0, spy_max_dd=0.0)

        def mut_ordering(a):
            a[0]['T1']['realized'] = 100.0
            a[0]['T2']['realized'] = 900.0

        def mut_pf(a):
            a[0]['T1']['pf'] = 1.0  # no longer beats D1

        def mut_year(a):
            a[0]['T1']['years']['2025']['realized'] = 0.0

        def mut_trim(a):
            a[2].update(n=0, realized=-1.0)
            a[3]['T1']['closed'] = []

        def mut_costs(a):
            a[0]['T1']['max_dd'] = -0.10
            a[1]['T1'] = (1.0, 1.0, 0.10)
            a[0]['T1']['by_reason']['TIME-21'] = 0

        def mut_t2(a):
            a[0]['T2'].update(realized=900.0, max_dd=-0.10)
            a[0]['T2']['years']['2024']['realized'] = 50.0

        for mutate in (mut_baseline, mut_spy, mut_ordering, mut_pf,
                       mut_year, mut_trim, mut_costs, mut_t2):
            args = copy.deepcopy(_i17_stub())
            mutate(args)
            with tempfile.TemporaryDirectory() as td:
                path = os.path.join(td, 'report.md')
                old = i17.REPORT
                i17.REPORT = path
                try:
                    with self.assertRaisesRegex(AssertionError,
                                                'HIST pin'):
                        with contextlib.redirect_stdout(io.StringIO()):
                            i17.write_report(*args)
                finally:
                    i17.REPORT = old
                self.assertFalse(os.path.exists(path))


# ------------------------------------------------------------- issue19
def _i19_stub():
    d1 = _summary(sharpe=0.50)
    v1 = _summary(end_val=2213.50, ret=0.1068, max_dd=-0.1449,
                  n_buys=1082, n_closed=1070, win_rate=0.428, pf=1.04,
                  realized=203.81, n_open=12, peak_pos=15, sharpe=0.30,
                  n_scaled_buys=871, n_stock_buys=1026, avg_scale=0.56)
    v2 = _summary(end_val=2664.33, ret=0.3322, max_dd=-0.2779,
                  n_buys=1067, n_closed=1056, win_rate=0.476, pf=1.09,
                  realized=668.48, n_open=11, peak_pos=13, sharpe=0.52,
                  n_scaled_buys=92, n_stock_buys=985, avg_scale=0.98)
    s = {'D1': d1, 'V1': v1, 'V2': v2}
    t10 = {'D1': (476.79, 613.91, 0.777),
           'V1': (346.78, 203.81, 1.701),
           'V2': (489.67, 668.48, 0.733)}
    stats = {lab: {'n_days': 735, 'n_scaled': 609, 'min_scale': 0.40,
                   'mean_scale': 0.57,
                   'lowest': [(0.40, '2025-08-13')]}
             for lab in ('V1', 'V2')}
    results = {lab: {'closed': [_closed('AAA', 10.0, 0.5)]}
               for lab in ('D1', 'V1', 'V2')}
    return s, t10, stats, results, {}


class TestIssue19HistPin(unittest.TestCase):
    def test_recorded_inputs_pass_and_emit_prose(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, 'report.md')
            old = i19.REPORT
            i19.REPORT = path
            try:
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    i19.write_report(*_i19_stub())
            finally:
                i19.REPORT = old
            with open(path) as f:
                text = f.read()
        self.assertEqual(text, out.getvalue())
        self.assertIn('**V1: REJECT.**', text)
        self.assertIn('**V2: ADOPT.**', text)
        self.assertIn('SPY buy-and-hold, same window: +54.20%', text)

    def test_mutations_fail_before_writing(self):
        def mut_baseline(a):
            a[0]['D1'].update(ret=0.0, realized=0.0, max_dd=0.0,
                              pf=1.0)

        def mut_spy(a):
            a[0]['D1'].update(spy_ret=0.0, spy_max_dd=0.0)

        def mut_both_reject(a):
            a[0]['V2']['sharpe'] = 0.10  # V2 verdict flips to REJECT
            a[0]['V1']['realized'] = 700.0  # and no give-back

        for mutate in (mut_baseline, mut_spy, mut_both_reject):
            args = copy.deepcopy(_i19_stub())
            mutate(args)
            with tempfile.TemporaryDirectory() as td:
                path = os.path.join(td, 'report.md')
                old = i19.REPORT
                i19.REPORT = path
                try:
                    with self.assertRaisesRegex(AssertionError,
                                                'HIST pin'):
                        with contextlib.redirect_stdout(io.StringIO()):
                            i19.write_report(*args)
                finally:
                    i19.REPORT = old
                self.assertFalse(os.path.exists(path))


# ------------------------------------------------------------- issue20
def _i20_stub():
    d1_label = 'D1 shell + TP5, skip over $300'
    d1_rets = [('2024-01-03', 0.01), ('2024-01-04', -0.005)]
    dsr = {14: (0.186, 1.02, 0.59, 0.802),
           25: (0.125, 1.17, 0.59, 0.802)}
    pbo = {'n_blocks': 16, 'block_days': 734, 'n_splits': 12870,
           'pbo': 0.479, 'mean_winner_rank': 0.502,
           'frac_rank_below_quarter': 0.235,
           'win_freq': {d1_label: 100, 'Baseline score-only': 200},
           'win_rank_mean': {d1_label: 0.50,
                             'Baseline score-only': 0.40}}
    strat_sharpe = {'Baseline score-only': 0.85, d1_label: 0.50}
    results = {d1_label: {'end_val': 2613.04,
                          'closed': [{'realized': 613.91}]}}
    return (d1_rets, 0.000484, 0.015477, 0.059, 4.234, 0.50, dsr, pbo,
            strat_sharpe, results, True)


class TestIssue20HistPin(unittest.TestCase):
    def test_recorded_inputs_pass_and_emit_prose(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, 'report.md')
            old = i20.REPORT
            i20.REPORT = path
            try:
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    i20.write_report(*_i20_stub())
            finally:
                i20.REPORT = old
            with open(path) as f:
                text = f.read()
        self.assertEqual(text, out.getvalue())
        self.assertIn('D1 (+30.65%, realized +$613.91', text)

    def test_mutations_fail_before_writing(self):
        def mut_figures(a):
            a = list(a)
            a[9] = {'D1 shell + TP5, skip over $300':
                    {'end_val': 2000.0, 'closed': [{'realized': 0.0}]}}
            return tuple(a)

        def mut_other_selected(a):
            a = list(a)
            a[9] = {'Baseline score-only':
                    {'end_val': 2387.92, 'closed': [{'realized': -145.12}]}}
            return tuple(a)

        def mut_sharpe(a):
            a = list(a)
            a[5] = 1.50
            return tuple(a)

        for mutate in (mut_figures, mut_other_selected, mut_sharpe):
            args = mutate(copy.deepcopy(_i20_stub()))
            with tempfile.TemporaryDirectory() as td:
                path = os.path.join(td, 'report.md')
                old = i20.REPORT
                i20.REPORT = path
                try:
                    with self.assertRaisesRegex(AssertionError,
                                                'HIST pin'):
                        with contextlib.redirect_stdout(io.StringIO()):
                            i20.write_report(*args)
                finally:
                    i20.REPORT = old
                self.assertFalse(os.path.exists(path))


# ------------------------------------------------------------- issue31
def _i31_stub():
    d1 = {'events': [('2024-01-03', 'BTC/USD', 'BUY')],
          'cand_days': 735, 'cand_total': 157001}
    tr = {'events': [('2024-07-20', 'ETH/USD', 'BUY')],
          'cand_days': 605, 'cand_total': 132074}
    down_d1 = {'n': 226, 'realized': 147.58, 'wins': 115,
               'win_rate': 115 / 226}
    down_tr = {'n': 250, 'realized': -537.90, 'wins': 103,
               'win_rate': 103 / 250}
    return '2024-07-10', d1, tr, down_d1, down_tr


class TestIssue31HistPin(unittest.TestCase):
    def test_recorded_inputs_pass(self):
        i31._assert_hist_pins(*_i31_stub())

    def test_mutations_fail(self):
        def mut_first_signal(a):
            return ('2024-01-02',) + a[1:]

        def mut_d1_start(a):
            a[1]['events'] = [('2024-07-20', 'BTC/USD', 'BUY')]
            return a

        def mut_cand_days(a):
            a[2]['cand_days'] = a[1]['cand_days']  # no warm-up gap
            return a

        def mut_down_window(a):
            a[3]['realized'] = 2000.0  # 0-5 score had a strong edge
            a[4]['realized'] = 2000.0
            return a

        for mutate in (mut_first_signal, mut_d1_start, mut_cand_days,
                       mut_down_window):
            args = mutate(copy.deepcopy(_i31_stub()))
            with self.assertRaisesRegex(AssertionError, 'HIST pin'):
                i31._assert_hist_pins(*args)


# -------------------------------------------------------------- issue8
class TestIssue8HistPin(unittest.TestCase):
    def test_recorded_inputs_pass(self):
        i8._assert_hist_pins(
            {'by_reason': {'CHAND': 222, 'CHAND-GAP': 93}},
            {'by_reason': {'CHAND': 0, 'CHAND-GAP': 0}})

    def test_mutations_fail(self):
        for s_d1, s_va in (
                ({'by_reason': {'CHAND': 10, 'CHAND-GAP': 1}},
                 {'by_reason': {}}),
                ({'by_reason': {'CHAND': 222, 'CHAND-GAP': 93}},
                 {'by_reason': {'CHAND': 5}})):
            with self.assertRaisesRegex(AssertionError, 'HIST pin'):
                i8._assert_hist_pins(s_d1, s_va)



class TestHistPinsSurviveOptimizedPython(unittest.TestCase):
    """PR #183 BLOCK: pins must raise under python -O (bare assert
    would be stripped silently)."""

    def test_issue8_pin_raises_under_dash_O(self):
        root = os.path.dirname(os.path.dirname(
            os.path.abspath(__file__)))
        code = ("import backtest_issue8 as i8; "
                "i8._assert_hist_pins({'by_reason': {}}, "
                "{'by_reason': {}})")
        proc = subprocess.run(
            [sys.executable, '-O', '-c', code], cwd=root,
            capture_output=True, text=True, timeout=60)
        self.assertNotEqual(proc.returncode, 0, proc.stdout)
        self.assertIn('HIST pin', proc.stderr)

    def test_all_six_pin_helpers_raise_explicitly(self):
        root = os.path.dirname(os.path.dirname(
            os.path.abspath(__file__)))
        for name in ('backtest_atr_extension_veto.py',
                     'backtest_issue17_trim.py',
                     'backtest_issue19_voltarget.py',
                     'backtest_issue20_dsr_pbo.py',
                     'backtest_issue31_13612w.py',
                     'backtest_issue8.py'):
            with open(os.path.join(root, name)) as fh:
                src = fh.read()
            pin_block = src.split('def pin(cond, what):', 1)[1]
            pin_block = pin_block.split('\n\n', 1)[0]
            self.assertIn('raise AssertionError', pin_block, name)
            self.assertNotIn('assert cond', pin_block, name)

if __name__ == '__main__':
    unittest.main()
