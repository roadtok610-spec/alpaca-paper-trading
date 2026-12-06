#!/usr/bin/env python3
"""Unit tests for the issue #17 profit-taking variants in
backtest_walkforward_combined.simulate (tp_mode).

Synthetic bars, offline, no network, no orders: one symbol ABC that
runs +6% then +11% then falls back, so the three tp_modes diverge
on the same price path:
  full5  -> full exit at +5% (TP5) on the +6% close.
  full10 -> holds through +6%, full exit at +10% (TP10) on the +11%
            close.
  trim5  -> sells half at +5% (one TRIM5 event), lets the rest ride
            (no full exit on the later +11% close), exits later via
            the Chandelier.
Also guards the refactor: default tp_mode reproduces the old
full-+5% behaviour exactly.

Run: python3 -m unittest tests.test_issue17_trim -v
"""
import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from backtest_walkforward_combined import _atr_map, _chand_map, simulate

N_BARS = 40
START = datetime.date(2024, 1, 1)
DECISION_IDX = 25  # score 5 on this day; buy at the next open


def _dates():
    return [(START + datetime.timedelta(days=i)).isoformat()
            for i in range(N_BARS)]


def _bar(d, o, h, l, c):
    return [d, o, h, l, c, 1000]


def build_pre():
    """Minimal synthetic pre dict: flat SPY, ABC flat at $100 with a
    5-point daily range (ATR 5 -> $10 stop, qty 2, $200 notional),
    then a run to +11% and a fall back."""
    dates = _dates()
    spy_bars = [_bar(d, 100.0, 100.0, 100.0, 100.0) for d in dates]
    closes = [100.0] * N_BARS
    # Entry at index 26 open ($100). Run up, then fall back.
    closes[27] = 103.0   # +3%
    closes[28] = 106.0   # +6%  -> trim5 trims / full5 exits
    closes[29] = 111.0   # +11% -> full10 exits
    closes[30] = 108.0
    closes[31] = 105.0
    closes[32] = 102.0
    closes[33] = 100.0
    closes[34] = 98.0
    closes[35] = 96.0
    closes[36] = 94.0
    closes[37] = 92.0
    closes[38] = 90.0
    closes[39] = 88.0
    abc_bars = [_bar(d, closes[i], closes[i] + 2.5, closes[i] - 2.5,
                     closes[i]) for i, d in enumerate(dates)]
    syms = {'SPY': spy_bars, 'ABC': abc_bars}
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
    scores = {dates[DECISION_IDX]: [('ABC', 5, 0.10)]}
    return {'symbols': syms, 'spy_close': spy_close,
            'spy_open': spy_open, 'spy_ma5': spy_ma5,
            'bar_of': bar_of, 'dates_of': dates_of,
            'atr14_map': atr14_map, 'atr22_map': atr22_map,
            'chand_map': chand_map, 'scores_by_date': scores}


def run(mode=None):
    pre = build_pre()
    kw = {'skip_over_cap': True, 'label': mode or 'default'}
    if mode is not None:
        kw['tp_mode'] = mode
    return simulate(pre, '2024-01-01', '2024-02-09', **kw)


class TestTrimExit(unittest.TestCase):
    def test_full5_exits_at_plus5(self):
        res = run('full5')
        self.assertEqual(len(res['closed']), 1)
        c = res['closed'][0]
        self.assertEqual(c['reason'], 'TP5')
        self.assertAlmostEqual(c['exit'], 106.0)
        self.assertAlmostEqual(c['realized'], (106.0 - 100.0) * 2.0)
        self.assertFalse(c['trimmed'])
        self.assertEqual([e for e in res['events'] if e[2] == 'TRIM5'], [])

    def test_default_mode_is_full5(self):
        # The refactor must not change the old default behaviour.
        default = run()
        explicit = run('full5')
        self.assertEqual(default['events'], explicit['events'])
        self.assertEqual(len(default['closed']), 1)
        self.assertEqual(default['closed'][0]['reason'], 'TP5')

    def test_full10_holds_through_plus5_and_exits_at_plus10(self):
        res = run('full10')
        self.assertEqual(len(res['closed']), 1)
        c = res['closed'][0]
        self.assertEqual(c['reason'], 'TP10')
        self.assertAlmostEqual(c['exit'], 111.0)
        self.assertAlmostEqual(c['realized'], (111.0 - 100.0) * 2.0)
        self.assertFalse(c['trimmed'])
        self.assertEqual([e for e in res['events'] if e[2] == 'TRIM5'], [])

    def test_trim5_trims_once_and_rides(self):
        res = run('trim5')
        dates = _dates()
        trims = [e for e in res['events'] if e[2] == 'TRIM5']
        self.assertEqual(len(trims), 1, 'exactly one trim')
        trim = trims[0]
        self.assertEqual(trim[0], dates[28])  # the +6% close
        self.assertAlmostEqual(trim[3], 1.0)  # half of the 2-share buy
        self.assertAlmostEqual(trim[4], 106.0)
        self.assertAlmostEqual(trim[6], 6.0)  # 1 share x $6
        # No full exit on the +11% close the next day: the trimmed
        # remainder must NOT re-trigger a +5% full exit.
        sells_on_29 = [e for e in res['events']
                       if e[0] == dates[29] and e[2] != 'BUY']
        self.assertEqual(sells_on_29, [])
        # The remainder exits later via the shell, not a profit target.
        self.assertEqual(len(res['closed']), 1)
        c = res['closed'][0]
        self.assertTrue(c['trimmed'])
        self.assertIn(c['reason'], ('CHAND', 'CHAND-GAP', 'TIME-10',
                                     'TIME-21'))
        self.assertNotIn(c['reason'], ('TP5', 'TP10'))
        # Closed P&L = trim leg + final-exit leg, from the event log.
        exit_ev = [e for e in res['events']
                   if e[2] not in ('BUY', 'TRIM5')][0]
        self.assertAlmostEqual(c['realized'], trim[6] + exit_ev[6])
        self.assertAlmostEqual(c['qty0'], 1.0)  # half remains at exit


if __name__ == '__main__':
    unittest.main(verbosity=2)
