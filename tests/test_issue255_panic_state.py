"""Offline tests for issue #255 panic-state diagnostic."""
import datetime
import math
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backtest_issue255_panic_state import (
    PanicClassifier, materiality, percentile, realised_vol, summarise,
)


def make_bars(closes, start=datetime.date(2023, 1, 2)):
    bars, d = [], start
    for c in closes:
        while d.weekday() >= 5:
            d += datetime.timedelta(days=1)
        bars.append((d.isoformat(), c))
        d += datetime.timedelta(days=1)
    return bars


class TestHelpers(unittest.TestCase):
    def test_realised_vol_flat_is_zero(self):
        self.assertEqual(realised_vol([100.0] * 21), 0.0)

    def test_realised_vol_known(self):
        closes = [100.0]
        for i in range(20):
            closes.append(closes[-1] * math.exp(0.01 if i % 2 == 0 else -0.01))
        vol = realised_vol(closes)
        self.assertAlmostEqual(vol, 0.01 * math.sqrt(252) *
                               math.sqrt(20 / 19), places=6)

    def test_percentile(self):
        self.assertEqual(percentile([1.0, 2.0, 3.0, 4.0], 0.75), 3.25)
        self.assertEqual(percentile([5.0], 0.75), 5.0)
        self.assertIsNone(percentile([], 0.75))

    def test_summarise(self):
        s = summarise([10.0, -20.0, 5.0])
        self.assertEqual(s["n"], 3)
        self.assertAlmostEqual(s["total"], -5.0)
        self.assertAlmostEqual(s["win_rate"], 2 / 3)
        self.assertEqual(s["worst"], -20.0)
        self.assertEqual(summarise([])["n"], 0)


class TestClassifier(unittest.TestCase):
    def test_unclassified_without_history(self):
        bars = make_bars([100.0 + i * 0.1 for i in range(50)])
        clf = PanicClassifier(bars)
        self.assertEqual(clf.classify("2023-02-01")["state"], "unclassified")

    def test_calm_uptrend_is_non_panic(self):
        # Long steady uptrend, tiny vol: trailing return > 0.
        closes = [100.0 * (1.001 ** i) for i in range(400)]
        bars = make_bars(closes)
        clf = PanicClassifier(bars)
        entry = (datetime.date.fromisoformat(bars[-1][0]) +
                 datetime.timedelta(days=1)).isoformat()
        c = clf.classify(entry)
        self.assertEqual(c["state"], "non-panic")
        self.assertGreater(c["trail_return"], 0)

    def test_decline_then_vol_spike_is_panic(self):
        # 300 calm up days, then 150 declining days ending in a vol spike.
        closes = [100.0 * (1.001 ** i) for i in range(300)]
        price = closes[-1]
        for i in range(150):
            price *= 0.998
            if i >= 130:  # last 20 days: violent oscillation, net down
                price *= 1.03 if i % 2 == 0 else 0.94
            closes.append(price)
        bars = make_bars(closes)
        clf = PanicClassifier(bars)
        entry = (datetime.date.fromisoformat(bars[-1][0]) +
                 datetime.timedelta(days=1)).isoformat()
        c = clf.classify(entry)
        self.assertLess(c["trail_return"], 0)
        self.assertGreaterEqual(c["vol"], c["vol_threshold"])
        self.assertEqual(c["state"], "panic")

    def test_no_lookahead_entry_date_bar_excluded(self):
        # Entry ON a bar date must not use that bar.
        closes = [100.0 * (1.001 ** i) for i in range(400)]
        bars = make_bars(closes)
        clf = PanicClassifier(bars)
        c = clf.classify(bars[-1][0])
        expected = closes[-2] / closes[-2 - 126] - 1.0
        self.assertAlmostEqual(c["trail_return"], expected)


class TestMateriality(unittest.TestCase):
    def test_bar(self):
        panic = {"n": 40, "mean": -3.0}
        non = {"n": 500, "mean": 2.5}
        self.assertTrue(materiality(panic, non))          # gap -5.50
        self.assertFalse(materiality({"n": 40, "mean": -2.0}, non))
        self.assertFalse(materiality({"n": 29, "mean": -30.0}, non))
        self.assertFalse(materiality({"n": 0, "mean": None}, non))


if __name__ == "__main__":
    unittest.main()
