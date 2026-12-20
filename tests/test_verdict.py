"""Realized-first verdicts (issue #18).

Offline, stdlib only. Run from the repo root:

    python3 -m unittest discover -s tests -t .

The verdict module did not exist before this change, so every test here
fails before (ImportError) and passes after — the point of the issue is
that the reporting harness itself was missing, not that one formula was
wrong.
"""
import csv
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import verdict  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

# The published report figures for the three re-scored variants
# (backtest-walkforward-2026-12-05-combined.md diagnostics table and
# backtest-risk-shell-2024-2026.md). The CSV re-score sums per-event
# realized_pnl_usd rounded to cents, so it agrees only to ~$0.15.
KNOWN = {
    'v1': ('backtest-walkforward-2026-12-05-combined-v1-trades.csv',
           1832.05, -167.73),
    'd1': ('backtest-walkforward-2026-12-05-combined-d1-trades.csv',
           2613.04, 613.91),
    'shell': ('backtest-risk-shell-2024-2026-trades.csv', 1957.74, -90.57),
}


def closed(realized):
    return [{'realized': r} for r in realized]


class TestComputeVerdict(unittest.TestCase):
    def test_realized_is_banked_cash_not_final_value(self):
        # The score-only baseline shape: 20 closed positions totalling
        # -$145.12, six still-open positions with +$72.25 of trims banked
        # and +$460.79 unrealized, final value $2,387.92.
        v = verdict.compute_verdict(
            2000.0, 2387.92,
            closed([-145.12]),
            {'LLY': {'qty': 0.1999, 'entry': 625.26, 'realized': 16.18},
             'MCK': {'qty': 0.2624, 'entry': 476.39, 'realized': 12.99},
             'WRB': {'qty': 2.5448, 'entry': 49.12, 'realized': 16.27},
             'ORLY': {'qty': 1.8918, 'entry': 66.08, 'realized': 12.84},
             'CAH': {'qty': 0.5841, 'entry': 214.00, 'realized': 13.97},
             'TSCO': {'qty': 6.5155, 'entry': 38.37, 'realized': 0.0}},
            {'LLY': 1424.07, 'MCK': 1073.80, 'WRB': 76.89, 'ORLY': 91.07,
             'CAH': 270.11, 'TSCO': 37.39},
            [875.0] * 400 + [625.0] * 335)
        # Realized is the banked cash: closed -145.12 + trims +72.25.
        self.assertAlmostEqual(v['realized'], -72.87, places=2)
        self.assertAlmostEqual(v['realized_closed'], -145.12, places=2)
        self.assertAlmostEqual(v['banked_open'], 72.25, places=2)
        # Unrealized is only the open positions' mark-to-market gain.
        self.assertAlmostEqual(v['unrealized'], 460.77, places=1)
        # The books balance: final - start == realized + unrealized.
        self.assertAlmostEqual(v['residual'], 0.0, places=1)
        self.assertEqual(v['n_closed'], 1)  # one aggregated closed entry
        self.assertEqual(v['n_open'], 6)

    def test_trim_on_open_position_counts_as_realized_not_unrealized(self):
        v = verdict.compute_verdict(
            2000.0, 2020.0,
            closed([]),
            {'AAA': {'qty': 1.0, 'entry': 100.0, 'realized': 10.0}},
            {'AAA': 110.0},
            [100.0])
        # $10 banked by the trim + $10 still unrealized = $20 total gain.
        self.assertAlmostEqual(v['realized'], 10.0)
        self.assertAlmostEqual(v['unrealized'], 10.0)
        self.assertAlmostEqual(v['residual'], 0.0, places=9)

    def test_no_open_positions_is_fully_realized(self):
        v = verdict.compute_verdict(
            2000.0, 1900.0, closed([-100.0]), {}, {}, [0.0, 500.0, 0.0])
        self.assertAlmostEqual(v['realized'], -100.0)
        self.assertAlmostEqual(v['unrealized'], 0.0)
        self.assertEqual(v['n_open'], 0)
        self.assertAlmostEqual(v['residual'], 0.0, places=9)

    def test_deployed_fraction_measures_cash_actually_working(self):
        # Half the window fully deployed, half flat: avg 50%, but
        # positions were open only half the days.
        v = verdict.compute_verdict(
            2000.0, 2000.0, closed([]), {}, {},
            [2000.0, 2000.0, 0.0, 0.0])
        self.assertAlmostEqual(v['avg_deployed_frac'], 0.5)
        self.assertEqual(v['days_in_market'], 2)
        self.assertAlmostEqual(v['days_in_market_frac'], 0.5)

    def test_empty_window_does_not_divide_by_zero(self):
        v = verdict.compute_verdict(2000.0, 2000.0, closed([]), {}, {}, [])
        self.assertEqual(v['avg_deployed_frac'], 0.0)
        self.assertEqual(v['days_in_market_frac'], 0.0)


class TestHeadlineLines(unittest.TestCase):
    def test_realized_leads_final_value_is_secondary(self):
        v = verdict.compute_verdict(
            2000.0, 2387.92, closed([-145.12]),
            {'LLY': {'qty': 0.2, 'entry': 625.0, 'realized': 16.18}},
            {'LLY': 1424.0}, [125.0])
        lines = verdict.headline_lines(v, 2000.0)
        self.assertTrue(lines[0].startswith('- Realized P&L:'),
                        lines[0])
        self.assertIn('Final value', lines[1])
        self.assertIn('unrealized', lines[1])
        self.assertIn('Capital deployed', lines[2])
        # The old headline order (final value first) must not appear.
        self.assertNotIn('$2,387.92', lines[0])

    def test_fully_realized_headline_says_so(self):
        v = verdict.compute_verdict(
            2000.0, 1900.0, closed([-100.0]), {}, {}, [0.0])
        lines = verdict.headline_lines(v, 2000.0)
        self.assertIn('fully realized', lines[1])


class TestRescoreTradesCsv(unittest.TestCase):
    def _write_csv(self, path, rows):
        with open(path, 'w', newline='') as f:
            w = csv.writer(f)
            w.writerow(['date', 'symbol', 'action', 'qty', 'price',
                        'notional', 'realized_pnl_usd', 'entry_date',
                        'entry_price', 'score_at_entry', 'R'])
            w.writerows(rows)

    def test_rebuilds_verdict_from_a_small_log(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'trades.csv')
            self._write_csv(p, [
                # AAA: buy $250, trim half at +10% (+$12.50), stop the
                # rest at -5% on the remaining half (-$6.25): net +$6.25.
                ['2024-01-02', 'AAA', 'BUY', '2.5', '100.0000', '250.00',
                 '0.00', '2024-01-02', '100.0000', '5', '0.00'],
                ['2024-01-05', 'AAA', 'TRIM', '1.25', '110.0000', '137.50',
                 '12.50', '2024-01-02', '100.0000', '5', '1.00'],
                ['2024-01-09', 'AAA', 'STOP', '1.25', '95.0000', '118.75',
                 '-6.25', '2024-01-02', '100.0000', '5', '-0.50'],
                # BBB: buy $100, never exits: still open at the end.
                ['2024-01-03', 'BBB', 'BUY', '1.0', '100.0000', '100.00',
                 '0.00', '2024-01-03', '100.0000', '4', '0.00'],
            ])
            # Final value $2,006.25: start $2,000 + $6.25 realized.
            # (BBB is flat, so unrealized is $0.)
            v = verdict.rescore_trades_csv(
                p, 2000.0, 2006.25,
                ['2024-01-02', '2024-01-03', '2024-01-04', '2024-01-05',
                 '2024-01-08', '2024-01-09'])
            self.assertAlmostEqual(v['realized'], 6.25, places=2)
            self.assertAlmostEqual(v['realized_closed'], 6.25, places=2)
            self.assertAlmostEqual(v['unrealized'], 0.0, places=2)
            self.assertEqual(v['n_buys'], 2)
            self.assertEqual(v['n_closed'], 1)
            self.assertEqual(v['n_open'], 1)
            self.assertAlmostEqual(v['win_rate'], 1.0)
            # Deployed at cost: 250 on 01-02; 350 on 01-03/01-04;
            # 225 after the 01-05 trim (125 AAA + 100 BBB); 100 after
            # the 01-09 exit (BBB only).
            self.assertAlmostEqual(v['avg_deployed'],
                                   (250 + 350 + 350 + 225 + 225 + 100) / 6,
                                   places=2)
            self.assertEqual(v['days_in_market'], 6)

    def test_buy_counts_as_deployed_from_execution_date_only(self):
        # A buy decided at one close and executed at the next open is
        # deployed from the execution date, not the decision date: the
        # live simulate() once credited it a day early (positions sit in
        # `positions` with a future entry_date during the decision day's
        # mark-to-market step). The CSV series is the reference.
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'trades.csv')
            self._write_csv(p, [
                ['2024-01-02', 'AAA', 'BUY', '2.5', '100.0000', '250.00',
                 '0.00', '2024-01-02', '100.0000', '5', '0.00'],
            ])
            v = verdict.rescore_trades_csv(
                p, 2000.0, 2250.0,
                ['2024-01-01', '2024-01-02', '2024-01-03'])
            # Deployed on 01-01 (before the buy) is 0; on 01-02/01-03 it
            # is 250. Average is (0 + 250 + 250) / 3, not 250.
            self.assertAlmostEqual(v['avg_deployed'], 500.0 / 3, places=2)
            self.assertEqual(v['days_in_market'], 2)

    def test_profit_action_is_an_exit(self):
        # The quick-profit logs name their take-profit exits PROFIT, not
        # TP5. A PROFIT row must close the position (this once raised the
        # malformed-log error on qp-v1.csv).
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'trades.csv')
            self._write_csv(p, [
                ['2026-06-02', 'AAA', 'BUY', '2.5', '100.0000', '250.00',
                 '0.00', '2026-06-02', '100.0000', '5', '0.00'],
                ['2026-06-05', 'AAA', 'PROFIT', '2.5', '105.0000', '262.50',
                 '12.50', '2026-06-02', '100.0000', '5', '1.00'],
            ])
            v = verdict.rescore_trades_csv(
                p, 2000.0, 2012.50, ['2026-06-02', '2026-06-05'])
            self.assertAlmostEqual(v['realized'], 12.50, places=2)
            self.assertEqual(v['n_closed'], 1)
            self.assertEqual(v['n_open'], 0)

    @unittest.skipUnless(
        all(os.path.exists(os.path.join(ROOT, name))
            for name, _end, _rep in KNOWN.values()),
        'backtest result CSVs moved to Drive (public-repo move '
        '2026-12-20); restore locally to run this check')
    def test_real_csvs_rank_d1_above_shell_above_v1_on_realized(self):
        # Calendar-independent check: realized P&L and closed counts
        # come from the event stream alone. The calendar passed here is
        # just the event dates, so deployed stats are not asserted.
        scored = {}
        for label, (name, end_val, report_realized) in KNOWN.items():
            path = os.path.join(ROOT, name)
            with open(path, newline='') as f:
                dates = sorted({r['date'] for r in csv.DictReader(f)})
            v = verdict.rescore_trades_csv(path, 2000.0, end_val, dates)
            # CSV per-event rounding: agree with the report to $0.15.
            self.assertAlmostEqual(v['realized'], report_realized,
                                   delta=0.15, msg=label)
            scored[label] = v['realized_return']
        self.assertGreater(scored['d1'], scored['shell'])
        self.assertGreater(scored['shell'], scored['v1'])
        self.assertGreater(scored['d1'], 0)  # D1 is the only winner


if __name__ == '__main__':
    unittest.main()
