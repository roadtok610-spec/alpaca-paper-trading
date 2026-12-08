#!/usr/bin/env python3
"""Unit tests for the issue #44 max_buys_per_day parameter in
backtest_walkforward_combined.simulate().

Synthetic bars, offline, no network, no orders.

Four symbols score 5, 5, 4, 4 on one decision day, all flat at $100
with a 5-point daily range (ATR 5, stop $10, $20 risk -> 2 shares,
$200 notional each — under the $300 cap, cash ample for all four).
The default cap (2) must buy exactly the top two; cap 4 and
uncapped (None) must buy all four; cap 1 must buy exactly one.
The default behaviour (no parameter passed) is unchanged.

Run: python3 -m unittest tests.test_issue44_uncapped -v
"""
import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from backtest_issue44_uncapped import compute_verdict
from backtest_walkforward_combined import (
    _atr_map, _chand_map, _ma_map, simulate)

N_BARS = 40
START = datetime.date(2024, 1, 1)
DECISION_IDX = 25  # decision day; buy at the next open
DECISION_DATE = (START + datetime.timedelta(days=DECISION_IDX)).isoformat()


def _dates(n=N_BARS):
    return [(START + datetime.timedelta(days=i)).isoformat()
            for i in range(n)]


def _bar(d, o, h, l, c):
    return [d, o, h, l, c, 1000]


def build_pre():
    """Minimal synthetic pre: flat SPY; four symbols flat at $100 with
    a 5-point range (ATR 5). Scores are set by hand: S5A/S5B score 5,
    S4A/S4B score 4, all with zero 5-day return (flat — no chasing
    flag)."""
    dates = _dates()
    spy_bars = [_bar(d, 100.0, 100.0, 100.0, 100.0) for d in dates]
    syms = {'SPY': spy_bars}
    for s in ('S5A', 'S5B', 'S4A', 'S4B'):
        syms[s] = [_bar(d, 100.0, 102.5, 97.5, 100.0) for d in dates]
    spy_close = {b[0]: b[4] for b in spy_bars}
    spy_open = {b[0]: b[1] for b in spy_bars}
    _closes = [b[4] for b in spy_bars]
    spy_ma5 = {dates[k]: sum(_closes[k - 4:k + 1]) / 5
               for k in range(4, len(spy_bars))}
    bar_of = {s: {b[0]: (b[1], b[2], b[3], b[4]) for b in bars}
              for s, bars in syms.items()}
    dates_of = {s: [b[0] for b in bars] for s, bars in syms.items()}
    atr14_map = {s: _atr_map(bars, 14) for s, bars in syms.items()}
    atr22_map = {s: _atr_map(bars, 22) for s, bars in syms.items()}
    chand_map = {s: _chand_map(bars, atr22_map[s])
                 for s, bars in syms.items()}
    ma20_map = {s: _ma_map(bars, 20) for s, bars in syms.items()}
    scores = {DECISION_DATE: [('S5A', 5, 0.0), ('S5B', 5, 0.0),
                              ('S4A', 4, 0.0), ('S4B', 4, 0.0)]}
    return {'symbols': syms, 'spy_close': spy_close,
            'spy_open': spy_open, 'spy_ma5': spy_ma5,
            'bar_of': bar_of, 'dates_of': dates_of,
            'atr14_map': atr14_map, 'atr22_map': atr22_map,
            'chand_map': chand_map, 'ma20_map': ma20_map,
            'scores_by_date': scores}


def run(**kw):
    pre = build_pre()
    base = {'skip_over_cap': True, 'label': 'test-issue44'}
    base.update(kw)
    res = simulate(pre, '2024-01-01', '2024-02-09', **base)
    return [e[1] for e in res['events'] if e[2] == 'BUY']


class TestMaxBuysPerDay(unittest.TestCase):
    def test_default_cap_buys_top_two(self):
        # No parameter passed: the D1-tested default (2) is unchanged.
        self.assertEqual(sorted(run()), ['S5A', 'S5B'])

    def test_cap_four_buys_all_four(self):
        self.assertEqual(sorted(run(max_buys_per_day=4)),
                         ['S4A', 'S4B', 'S5A', 'S5B'])

    def test_uncapped_buys_all_four(self):
        self.assertEqual(sorted(run(max_buys_per_day=None)),
                         ['S4A', 'S4B', 'S5A', 'S5B'])

    def test_cap_one_buys_exactly_one(self):
        buys = run(max_buys_per_day=1)
        self.assertEqual(len(buys), 1)
        self.assertIn(buys[0], ('S5A', 'S5B'))


class TestVerdictDrawdownBand(unittest.TestCase):
    """The drawdown band in compute_verdict: max_dd is negative, so a
    worse drawdown is a MORE NEGATIVE number and d_dd must be
    capped − uncapped (positive when worse). The original code had it
    backwards (uncapped − capped), so a 13.69pt-worse drawdown read as
    −13.69pts and passed the +3pts band (helper review of PR #45,
    Dec 7). These tests pin the direction."""

    def test_worse_drawdown_fails_the_band(self):
        # V-A numbers from the Dec 7 run: capped −25.07%, uncapped
        # −38.76% — 13.69pts worse, outside the 3pt band.
        s_va = {'realized': 1322.04, 'pf': 1.17, 'max_dd': -0.2507}
        s_unc = {'realized': 1322.04, 'pf': 1.17, 'max_dd': -0.3876}
        adopt, d_real, d_pf, d_dd = compute_verdict(s_va, s_unc)
        self.assertFalse(adopt)
        self.assertAlmostEqual(d_dd, 0.1369, places=4)

    def test_drawdown_within_band_passes(self):
        s_va = {'realized': 1322.04, 'pf': 1.17, 'max_dd': -0.2507}
        s_unc = {'realized': 1322.04, 'pf': 1.17, 'max_dd': -0.2707}
        adopt, d_real, d_pf, d_dd = compute_verdict(s_va, s_unc)
        self.assertTrue(adopt)
        self.assertAlmostEqual(d_dd, 0.02, places=4)


if __name__ == '__main__':
    unittest.main(verbosity=2)
