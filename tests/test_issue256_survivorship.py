"""Offline tests for issue #256 survivorship bound."""
import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backtest_issue256_survivorship import (
    cohort_of, cohort_split, delisting_prob, load_log, stress, VA_LOG,
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def trade(symbol, realised, notional=300.0, hold=7):
    entry = datetime.date(2020, 1, 1)
    return {'symbol': symbol, 'entry_date': entry,
            'exit_date': entry + datetime.timedelta(days=hold),
            'hold_days': hold, 'realised': realised,
            'entry_notional': notional}


class TestCohorts(unittest.TestCase):
    def test_cohort_boundaries(self):
        self.assertEqual(cohort_of(2016), '2016')
        self.assertEqual(cohort_of(2017), '2017-2020')
        self.assertEqual(cohort_of(2020), '2017-2020')
        self.assertEqual(cohort_of(2021), '2021+')

    def test_split_sums_to_total_and_unknown_bucket(self):
        closed = [trade('AAA', 10.0), trade('BBB', -4.0),
                  trade('CCC', 1.0)]
        split, unknown = cohort_split(closed, {'AAA': 2016, 'BBB': 2023})
        self.assertEqual(split['2016']['realised'], 10.0)
        self.assertEqual(split['2021+']['realised'], -4.0)
        self.assertEqual(unknown['realised'], 1.0)
        total = sum(b['realised'] for b in split.values()) \
            + unknown['realised']
        self.assertEqual(total, 7.0)


class TestStress(unittest.TestCase):
    def test_prob_zero_hold_and_full_year(self):
        self.assertEqual(delisting_prob(0.02, 0), 0.0)
        self.assertAlmostEqual(delisting_prob(0.02, 365), 0.02)

    def test_zero_prob_is_identity(self):
        closed = [trade('AAA', 10.0), trade('BBB', -4.0)]
        r = stress(closed, 0.0, 0.55, draws=100)
        self.assertEqual(r['mean'], 6.0)
        self.assertEqual(r['expected_hits'], 0.0)

    def test_certain_hit_replaces_realised_with_haircut(self):
        # p=1 over a positive hold hits with probability 1.
        closed = [trade('AAA', 10.0, notional=200.0)]
        r = stress(closed, 1.0, 0.30, draws=50)
        self.assertEqual(r['mean'], -60.0)
        self.assertEqual(r['expected'], -60.0)
        self.assertEqual(r['expected_hits'], 1.0)

    def test_mc_mean_tracks_analytic(self):
        closed = [trade(f'S{i}', 5.0, hold=30) for i in range(200)]
        r = stress(closed, 0.04, 0.55, draws=4000, seed=256)
        self.assertAlmostEqual(r['mean'], r['expected'], delta=15.0)
        self.assertLess(r['p5'], r['p50'])


class TestCommittedLogs(unittest.TestCase):
    @unittest.skipUnless(
        os.path.exists(VA_LOG),
        'backtest result artifact moved to Drive (public-repo move 2026-12-20); restore locally to run this check')
    def test_va_log_reproduces_published_realised(self):
        _first, closed = load_log(VA_LOG)
        self.assertEqual(len(closed), 4647)
        self.assertAlmostEqual(
            sum(t['realised'] for t in closed), 7653.35, places=2)

    def test_report_and_data_md_carry_bound(self):
        with open(os.path.join(ROOT, 'survivorship-issue256.md')) as f:
            report = f.read()
        with open(os.path.join(ROOT, 'DATA.md')) as f:
            data = ' '.join(f.read().split())
        self.assertIn('seed 256', report)
        self.assertIn('selection channel unmeasured', report)
        # DATA.md quotes the same stressed figures as the report.
        for figure in ('$+7,653.35', '$+7,354.06', '$+6,524.75'):
            self.assertIn(figure, report)
            self.assertIn(figure, data)


if __name__ == '__main__':
    unittest.main()
