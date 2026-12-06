"""Tests for the issue #16 ATR-extension veto.

Offline, no network, no orders. The predicate tests fail before the
veto exists (ImportError) and pass after; the simulate() tests run the
real walk-forward harness on a hand-built 30-day cache.
"""
import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backtest_walkforward_combined import (  # noqa: E402
    _atr_map, _chand_map, _ma_map, extension_vetoed, simulate)


def _dates(n=30):
    start = datetime.date(2024, 1, 2)
    return [(start + datetime.timedelta(days=i)).isoformat()
            for i in range(n)]


def _flat_bars(dates, close=100.0, hl=1.0):
    """[date, o, h, l, c, v] bars, flat close with a small daily range."""
    return [[d, close, close + hl, close - hl, close, 1000.0]
            for d in dates]


def _jump_bars(dates, jump_idx=25, close0=100.0, close1=120.0, hl=1.0):
    bars = _flat_bars(dates, close0, hl)
    for i in range(jump_idx, len(bars)):
        bars[i] = [bars[i][0], close1, close1 + hl, close1 - hl, close1,
                   1000.0]
    return bars


def _build_pre(sym_bars, scores_by_date):
    """Hand-built `pre` dict for simulate(), mirroring precompute()."""
    syms = {'SPY': _flat_bars(_dates(), 100.0, 0.0)}
    syms.update(sym_bars)
    spy_bars = syms['SPY']
    spy_close = {b[0]: b[4] for b in spy_bars}
    spy_open = {b[0]: b[1] for b in spy_bars}
    closes = [b[4] for b in spy_bars]
    dates = [b[0] for b in spy_bars]
    spy_ma5 = {dates[k]: sum(closes[k - 4:k + 1]) / 5
               for k in range(4, len(spy_bars))}
    bar_of = {s: {b[0]: (b[1], b[2], b[3], b[4]) for b in bars}
              for s, bars in syms.items()}
    dates_of = {s: [b[0] for b in bars] for s, bars in syms.items()}
    atr14_map, atr22_map, chand_map, ma20_map = {}, {}, {}, {}
    for s, bars in syms.items():
        atr14_map[s] = _atr_map(bars, 14)
        a22 = _atr_map(bars, 22)
        atr22_map[s] = a22
        chand_map[s] = _chand_map(bars, a22)
        ma20_map[s] = _ma_map(bars, 20)
    return {'symbols': syms, 'spy_close': spy_close, 'spy_open': spy_open,
            'spy_ma5': spy_ma5, 'bar_of': bar_of, 'dates_of': dates_of,
            'atr14_map': atr14_map, 'atr22_map': atr22_map,
            'chand_map': chand_map, 'ma20_map': ma20_map,
            'scores_by_date': scores_by_date}


DECISION = _dates()[25]  # 2024-01-27, the jump day


class TestExtensionVetoed(unittest.TestCase):
    def test_atr_leg_fires(self):
        # (120 - 100) = 20 > 2 x 9 = 18
        self.assertTrue(extension_vetoed(120.0, 100.0, 9.0))

    def test_pct_leg_fires(self):
        # ATR leg quiet (20 > 20 is False) but 120 > 110
        self.assertTrue(extension_vetoed(120.0, 100.0, 10.0))

    def test_atr_boundary_not_vetoed(self):
        # Exactly 2x ATR above the MA, and under the 10% leg.
        self.assertFalse(extension_vetoed(105.0, 100.0, 2.5))

    def test_pct_boundary_not_vetoed(self):
        # Exactly 10% above the MA, ATR leg quiet.
        self.assertFalse(extension_vetoed(110.0, 100.0, 10.0))

    def test_just_inside_both_legs(self):
        self.assertFalse(extension_vetoed(109.0, 100.0, 10.0))

    def test_missing_inputs_do_not_veto(self):
        self.assertFalse(extension_vetoed(120.0, None, 9.0))
        self.assertFalse(extension_vetoed(120.0, 100.0, None))
        self.assertFalse(extension_vetoed(None, 100.0, 9.0))

    def test_nonpositive_inputs_do_not_veto(self):
        self.assertFalse(extension_vetoed(120.0, 100.0, 0.0))
        self.assertFalse(extension_vetoed(120.0, 100.0, -1.0))
        self.assertFalse(extension_vetoed(120.0, 0.0, 9.0))


class TestMaMap(unittest.TestCase):
    def test_values(self):
        dates = _dates(5)
        bars = [[d, 0, 0, 0, float(i + 1), 0] for i, d in enumerate(dates)]
        m = _ma_map(bars, 3)
        self.assertEqual(m, {dates[2]: 2.0, dates[3]: 3.0, dates[4]: 4.0})


class TestSimulateVeto(unittest.TestCase):
    def test_veto_blocks_extended_stock_but_not_crypto(self):
        dates = _dates()
        pre = _build_pre(
            {'TEST': _jump_bars(dates), 'BTC/USD': _jump_bars(dates)},
            {DECISION: [('TEST', 4, 5.0), ('BTC/USD', 4, 5.0)]})
        vetoed = simulate(pre, '2024-01-01', '2024-03-01',
                          extension_veto=True, label='veto')
        self.assertEqual(vetoed['n_veto_ext'], 1)
        self.assertEqual(len(vetoed['events']), 1)  # only the crypto BUY
        self.assertEqual(vetoed['events'][0][1], 'BTC/USD')
        self.assertNotIn('TEST', vetoed['positions'])

        allowed = simulate(pre, '2024-01-01', '2024-03-01',
                           extension_veto=False, label='base')
        self.assertEqual(allowed['n_veto_ext'], 0)
        self.assertEqual(len(allowed['events']), 2)  # TEST + BTC/USD buys
        self.assertIn('TEST', allowed['positions'])
        self.assertIn('BTC/USD', allowed['positions'])

    def test_veto_allows_unextended_stock(self):
        dates = _dates()
        pre = _build_pre({'CALM': _flat_bars(dates)},
                         {DECISION: [('CALM', 4, 1.0)]})
        res = simulate(pre, '2024-01-01', '2024-03-01',
                       extension_veto=True, label='veto')
        self.assertEqual(res['n_veto_ext'], 0)
        self.assertEqual(len(res['events']), 1)
        self.assertIn('CALM', res['positions'])


if __name__ == '__main__':
    unittest.main()
