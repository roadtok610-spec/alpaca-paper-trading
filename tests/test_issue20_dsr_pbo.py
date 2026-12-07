#!/usr/bin/env python3
"""Unit tests for the issue #20 Deflated Sharpe / PBO machinery in
backtest_issue20_dsr_pbo.py: return moments, the Bailey & Lopez de
Prado (2014) DSR formula, and the CSCV Probability of Backtest
Overfitting.

Synthetic data only, offline, no network, no orders. The DSR formula
is validated against the paper's own worked example (annualized
Sharpe 2.5, T = 1250 daily returns, skew -3, kurtosis 10, N = 1000
trials -> DSR ~0.90).

Run: python3 -m unittest tests.test_issue20_dsr_pbo -v
"""
import datetime
import math
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from backtest_issue20_dsr_pbo import (  # noqa: E402
    ADJACENT, EXPECTED, TRIALS, _sharpe_from_stats, daily_returns,
    deflated_sharpe, expected_max_z, moments, pbo_cscv, sharpe_ann)


def _dates(n, start=datetime.date(2024, 1, 1)):
    return [(start + datetime.timedelta(days=i)).isoformat()
            for i in range(n)]


def _series(rets, start=datetime.date(2024, 1, 1)):
    return list(zip(_dates(len(rets), start), rets))


class TestMoments(unittest.TestCase):
    def test_symmetric_series_has_zero_skew(self):
        # Returns -2%, -1%, 0, +1%, +2%: symmetric around 0.
        _, _, skew, kurt = moments([-0.02, -0.01, 0.0, 0.01, 0.02])
        self.assertAlmostEqual(skew, 0.0, places=9)
        # m4/m2^2: m2 = 0.0002, m4 = 0.00000068 -> kurt = 1.7.
        self.assertAlmostEqual(kurt, 1.7, places=6)

    def test_sharpe_ann_known_series(self):
        # Returns +1%, +2%, +3%: mean 0.02, sample std 0.01.
        self.assertAlmostEqual(sharpe_ann([0.01, 0.02, 0.03]),
                               2.0 * math.sqrt(252), places=6)

    def test_sharpe_ann_flat_is_zero(self):
        self.assertEqual(sharpe_ann([0.0, 0.0, 0.0]), 0.0)
        self.assertEqual(sharpe_ann([0.01]), 0.0)

    def test_daily_returns_from_curve(self):
        curve = [('2024-01-01', 1000.0), ('2024-01-02', 1010.0),
                 ('2024-01-03', 999.9)]
        got = daily_returns(curve)
        self.assertEqual([d for d, _ in got],
                         ['2024-01-02', '2024-01-03'])
        self.assertAlmostEqual(got[0][1], 0.01, places=9)
        self.assertAlmostEqual(got[1][1], 999.9 / 1010.0 - 1, places=9)


class TestExpectedMaxZ(unittest.TestCase):
    def test_n1000(self):
        # Hand-computed from Bailey & Lopez de Prado Eq. 1:
        # (1-gamma)*Phi^-1(0.999) + gamma*Phi^-1(1-1/(1000*e)).
        self.assertAlmostEqual(expected_max_z(1000), 3.2551, places=3)

    def test_increases_with_n(self):
        self.assertLess(expected_max_z(14), expected_max_z(25))
        self.assertLess(expected_max_z(25), expected_max_z(1000))

    def test_too_few_trials_raises(self):
        with self.assertRaises(ValueError):
            expected_max_z(1)


class TestDeflatedSharpe(unittest.TestCase):
    def test_paper_worked_example(self):
        # Bailey & Lopez de Prado (2014) worked example: annualized
        # Sharpe 2.5, five years of daily data (T = 1250), skew -3,
        # kurtosis 10, N = 1000 trials -> DSR ~0.90.
        dsr, sr0, sigma, psr0 = deflated_sharpe(2.5, -3.0, 10.0, 1250,
                                                1000)
        self.assertAlmostEqual(dsr, 0.90, delta=0.02)
        self.assertAlmostEqual(sr0, 1.80, delta=0.05)
        self.assertAlmostEqual(sigma, 0.55, delta=0.05)
        # Without the trial correction the same Sharpe looks certain.
        self.assertGreater(psr0, 0.99)

    def test_dsr_falls_as_trials_rise(self):
        args = (0.5, 0.5, 4.0, 734)
        d14 = deflated_sharpe(*args, 14)[0]
        d25 = deflated_sharpe(*args, 25)[0]
        d1000 = deflated_sharpe(*args, 1000)[0]
        self.assertGreater(d14, d25)
        self.assertGreater(d25, d1000)

    def test_normal_returns_need_fewer_trials_than_fat_tails(self):
        # Same Sharpe and sample length: fat tails (kurt 10) deflate
        # harder than Normal returns (skew 0, kurt 3).
        d_normal = deflated_sharpe(1.0, 0.0, 3.0, 734, 14)[0]
        d_fat = deflated_sharpe(1.0, 0.0, 10.0, 734, 14)[0]
        self.assertGreater(d_normal, d_fat)

    def test_negative_sharpe_gives_tiny_dsr(self):
        dsr, _, _, _ = deflated_sharpe(-0.5, 0.0, 3.0, 734, 14)
        self.assertLess(dsr, 0.05)

    def test_longer_sample_raises_dsr(self):
        d_short = deflated_sharpe(1.0, 0.0, 3.0, 100, 14)[0]
        d_long = deflated_sharpe(1.0, 0.0, 3.0, 2000, 14)[0]
        self.assertLess(d_short, d_long)


class TestSharpeFromStats(unittest.TestCase):
    def test_matches_sharpe_ann_on_concatenated_returns(self):
        rets = [0.01, -0.02, 0.03, 0.005, -0.01, 0.02]
        n = len(rets)
        s = sum(rets)
        ss = sum(r * r for r in rets)
        self.assertAlmostEqual(_sharpe_from_stats(n, s, ss),
                               sharpe_ann(rets), places=9)

    def test_matches_on_block_subsets(self):
        # Two blocks; the first half's Sharpe from stats must equal
        # sharpe_ann on the first half's returns.
        rets = [0.01, -0.02, 0.03, 0.005, -0.01, 0.02]
        half = rets[:3]
        n = len(half)
        s = sum(half)
        ss = sum(r * r for r in half)
        self.assertAlmostEqual(_sharpe_from_stats(n, s, ss),
                               sharpe_ann(half), places=9)


class TestPBO(unittest.TestCase):
    def _block_series(self, means, noise=0.005, n_per_block=10):
        """Daily returns in 4 blocks of 10: within a block the returns
        alternate mean+noise / mean-noise, so each block's mean is
        exactly `means[b]` and its std is `noise`."""
        rets = []
        for m in means:
            for i in range(n_per_block):
                rets.append(m + noise if i % 2 == 0 else m - noise)
        return _series(rets)

    def test_dominant_strategy_gives_pbo_zero(self):
        # A beats B by a constant 1% every day: A wins in-sample on
        # every split and ranks best out-of-sample on every split.
        b = self._block_series([0.0, 0.0, 0.0, 0.0])
        a = [(d, r + 0.01) for d, r in b]
        out = pbo_cscv({'A': a, 'B': b}, n_blocks=4)
        self.assertEqual(out['n_splits'], 6)  # C(4, 2)
        self.assertEqual(out['pbo'], 0.0)
        self.assertAlmostEqual(out['mean_winner_rank'], 1.0)
        self.assertEqual(out['win_freq']['A'], 6)
        self.assertEqual(out['win_freq']['B'], 0)

    def test_regime_flip_gives_known_pbo(self):
        # A is good in blocks 0-1 (means +0.05, +0.04) and bad in
        # blocks 2-3 (-0.02, -0.03); B is flat (mean 0) everywhere.
        # Half-means decide every split (B's Sharpe is 0, A's sign
        # follows its half-mean): A wins IS on 5 of 6 splits, B on 1;
        # the IS winner ranks best OOS on 4 splits and worst on 2.
        a = self._block_series([0.05, 0.04, -0.02, -0.03])
        b = self._block_series([0.0, 0.0, 0.0, 0.0])
        out = pbo_cscv({'A': a, 'B': b}, n_blocks=4)
        self.assertEqual(out['n_splits'], 6)
        self.assertAlmostEqual(out['pbo'], 2 / 6, places=9)
        self.assertAlmostEqual(out['mean_winner_rank'], 4 / 6, places=9)
        self.assertEqual(out['win_freq']['A'], 5)
        self.assertEqual(out['win_freq']['B'], 1)
        self.assertAlmostEqual(out['win_rank_mean']['A'], 4 / 5, places=9)
        self.assertAlmostEqual(out['win_rank_mean']['B'], 0.0, places=9)

    def test_misaligned_dates_raise(self):
        a = _series([0.01] * 20)
        b = _series([0.01] * 20,
                    start=datetime.date(2024, 1, 2))
        with self.assertRaises(AssertionError):
            pbo_cscv({'A': a, 'B': b}, n_blocks=4)

    def test_pbo_in_unit_interval(self):
        a = self._block_series([0.02, -0.01, 0.03, 0.0])
        b = self._block_series([-0.01, 0.02, 0.0, 0.01])
        out = pbo_cscv({'A': a, 'B': b}, n_blocks=4)
        self.assertGreaterEqual(out['pbo'], 0.0)
        self.assertLessEqual(out['pbo'], 1.0)


class TestTrialLedger(unittest.TestCase):
    def test_primary_count_is_fourteen(self):
        self.assertEqual(len(TRIALS), 14)

    def test_sensitivity_count_is_twenty_five(self):
        self.assertEqual(len(TRIALS) + len(ADJACENT), 25)

    def test_labels_unique_and_all_have_expected_numbers(self):
        labels = [lab for lab, _, _ in TRIALS]
        self.assertEqual(len(labels), len(set(labels)))
        for lab in labels:
            self.assertIn(lab, EXPECTED)
        adj_labels = [lab for lab, _, _ in ADJACENT]
        self.assertFalse(set(adj_labels) & set(labels))


if __name__ == '__main__':
    unittest.main(verbosity=2)
