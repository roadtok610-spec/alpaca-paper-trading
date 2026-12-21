"""Offline tests for issue #264 survivorship follow-up.

Pins: the committed first-bar CSV (522 symbols, 476 with a 2016
first bar), the true first-bar cohort split reproducing the
published V-A/D1 realised totals, the late-entrant sub-bound
figures, and the analytic-centre quotable bound with the
independence caveat in the regenerated report.
"""
import csv
import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backtest_issue256_survivorship import (
    cohort_split, load_log, FIRST_BARS_CSV, VA_LOG, D1_LOG,
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def first_bar_years():
    with open(FIRST_BARS_CSV, newline='') as f:
        return {r['symbol']: datetime.date.fromisoformat(
            r['first_bar_date']).year for r in csv.DictReader(f)}


class TestFirstBarsCsv(unittest.TestCase):
    def test_522_symbols_476_from_2016(self):
        years = first_bar_years()
        self.assertEqual(len(years), 522)
        self.assertEqual(
            sum(1 for y in years.values() if y == 2016), 476)
        self.assertEqual(
            sum(1 for y in years.values() if y > 2016), 46)


class TestTrueCohortSplit(unittest.TestCase):
    @unittest.skipUnless(
        os.path.exists(VA_LOG),
        'backtest result artifact moved to Drive (public-repo move 2026-12-20); restore locally to run this check')
    def test_va_split_sums_and_late_entrant_bound(self):
        _first, closed = load_log(VA_LOG)
        split, unknown = cohort_split(closed, first_bar_years())
        self.assertEqual(unknown['closed'], 0)
        self.assertAlmostEqual(split['2016']['realised'], 6580.01,
                               places=2)
        late = (split['2017-2020']['realised']
                + split['2021+']['realised'])
        self.assertAlmostEqual(late, 1073.34, places=2)
        self.assertAlmostEqual(
            split['2016']['realised'] + late, 7653.35, places=2)

    @unittest.skipUnless(
        os.path.exists(D1_LOG),
        'backtest result artifact moved to Drive (public-repo move 2026-12-20); restore locally to run this check')
    def test_d1_split_sums(self):
        _first, closed = load_log(D1_LOG)
        split, unknown = cohort_split(closed, first_bar_years())
        self.assertEqual(unknown['closed'], 0)
        self.assertAlmostEqual(split['2016']['realised'], 4521.38,
                               places=2)


class TestReport(unittest.TestCase):
    def test_report_carries_264_results(self):
        with open(os.path.join(ROOT, 'survivorship-issue256.md')) as f:
            report = f.read()
        for needle in ('true first-bar year',
                       'late-entrant sub-bound',
                       '$+1,073.34 (14.0% of realised)',
                       'analytic centre $+7,354.06',
                       'independence-conditional floor',
                       'clustered delistings',
                       'selection channel remains unmeasured'):
            self.assertIn(needle, report)


if __name__ == '__main__':
    unittest.main()
