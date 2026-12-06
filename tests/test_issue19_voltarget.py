#!/usr/bin/env python3
"""Unit tests for the issue #19 volatility-targeting overlay:
the risk_scale hook in backtest_walkforward_combined.simulate and
the scale/Sharpe builders in backtest_issue19_voltarget.

Synthetic bars, offline, no network, no orders.

Run: python3 -m unittest tests.test_issue19_voltarget -v
"""
import datetime
import math
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from backtest_issue19_voltarget import (  # noqa: E402
    build_spy_vol_scale, build_strategy_vol_scale, realized_vol_scale,
    sharpe)
from backtest_walkforward_combined import (  # noqa: E402
    _atr_map, _chand_map, simulate)

N_BARS = 40
START = datetime.date(2024, 1, 1)
DECISION_IDX = 25  # score 5 on this day; buy at the next open


def _dates(n=N_BARS):
    return [(START + datetime.timedelta(days=i)).isoformat()
            for i in range(n)]


def _bar(d, o, h, l, c):
    return [d, o, h, l, c, 1000]


def build_pre():
    """Minimal synthetic pre dict: flat SPY, ABC flat at $100 with a
    5-point daily range (ATR 5 -> $10 stop, qty 2, $200 notional at
    full $20 risk), then a steady +1/day rise after entry so the
    position exits at +5% (TP5) on the fifth day after entry:
    unscaled realized +$10.00 (0.50R), scaled realized +$5.00 at
    the same 0.50R (R is invariant to the scale, since both the
    dollars at risk and the P&L scale together)."""
    dates = _dates()
    spy_bars = [_bar(d, 100.0, 100.0, 100.0, 100.0) for d in dates]
    closes = [100.0] * N_BARS
    closes[27] = 101.0
    closes[28] = 102.0
    closes[29] = 103.0
    closes[30] = 104.0
    closes[31] = 105.0  # +5% -> TP5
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
    scores = {_dates()[DECISION_IDX]: [('ABC', 5, 0.10)]}
    return {'symbols': syms, 'spy_close': spy_close,
            'spy_open': spy_open, 'spy_ma5': spy_ma5,
            'bar_of': bar_of, 'dates_of': dates_of,
            'atr14_map': atr14_map, 'atr22_map': atr22_map,
            'chand_map': chand_map, 'scores_by_date': scores}


def run(risk_scale=None):
    pre = build_pre()
    kw = {'skip_over_cap': True, 'label': 'voltarget-test'}
    if risk_scale is not None:
        kw['risk_scale'] = risk_scale
    return simulate(pre, '2024-01-01', '2024-02-09', **kw)


class TestRealizedVolScale(unittest.TestCase):
    def test_flat_returns_scale_is_one(self):
        dates = _dates(30)
        scale = realized_vol_scale(dates, [0.0] * 30, 10, 0.12)
        self.assertTrue(all(v == 1.0 for v in scale.values()))

    def test_warmup_is_one_until_window_fills(self):
        dates = _dates(30)
        rets = [0.05 if i % 2 else -0.05 for i in range(30)]
        scale = realized_vol_scale(dates, rets, 10, 0.12)
        for i in range(9):  # fewer than 10 returns through this date
            self.assertEqual(scale[dates[i]], 1.0)
        # Once the window fills, the ~79% annualized vol binds hard.
        self.assertLess(scale[dates[9]], 0.5)

    def test_scale_is_target_over_vol_when_vol_exceeds_target(self):
        # Alternating +5% / -5% returns: sample std of any 10-window
        # is 0.05 * sqrt(10/9) (mean ~0), ann vol = std * sqrt(252).
        dates = _dates(30)
        rets = [0.05 if i % 2 else -0.05 for i in range(30)]
        scale = realized_vol_scale(dates, rets, 10, 0.12)
        w = rets[0:10]
        mean = sum(w) / len(w)
        var = sum((r - mean) ** 2 for r in w) / (len(w) - 1)
        vol = math.sqrt(var) * math.sqrt(252)
        self.assertAlmostEqual(scale[dates[9]], 0.12 / vol, places=6)

    def test_no_lookahead(self):
        # Changing a later return must not change any earlier scale.
        dates = _dates(30)
        rets_a = [0.01] * 30
        rets_b = [0.01] * 29 + [0.50]
        sa = realized_vol_scale(dates, rets_a, 10, 0.12)
        sb = realized_vol_scale(dates, rets_b, 10, 0.12)
        for i in range(29):
            self.assertEqual(sa[dates[i]], sb[dates[i]])


class TestSharpe(unittest.TestCase):
    def test_known_series(self):
        # Returns +1%, +2%, +3%: mean 0.02, sample std 0.01.
        curve = [('2024-01-01', 1000.0), ('2024-01-02', 1010.0),
                 ('2024-01-03', 1030.2), ('2024-01-04', 1061.106)]
        self.assertAlmostEqual(sharpe(curve), 2.0 * math.sqrt(252),
                               places=4)

    def test_flat_curve_is_zero(self):
        curve = [('2024-01-01', 1000.0), ('2024-01-02', 1000.0),
                 ('2024-01-03', 1000.0)]
        self.assertEqual(sharpe(curve), 0.0)

    def test_too_short_is_zero(self):
        self.assertEqual(sharpe([('2024-01-01', 1000.0)]), 0.0)
        self.assertEqual(sharpe([]), 0.0)


class TestRiskScaleHook(unittest.TestCase):
    def test_default_is_unscaled(self):
        res = run()
        buys = [e for e in res['events'] if e[2] == 'BUY']
        self.assertEqual(len(buys), 1)
        self.assertAlmostEqual(buys[0][3], 2.0)    # qty
        self.assertAlmostEqual(buys[0][5], 200.0)  # notional
        self.assertAlmostEqual(buys[0][12], 200.0)  # sized notional
        self.assertEqual(len(res['closed']), 1)
        self.assertEqual(res['closed'][0]['reason'], 'TP5')
        self.assertAlmostEqual(res['closed'][0]['realized'], 10.0)
        self.assertAlmostEqual(res['closed'][0]['risk'], 20.0)
        self.assertAlmostEqual(res['closed'][0]['R'], 0.5)
        self.assertEqual(res['n_scaled_buys'], 0)
        self.assertAlmostEqual(res['avg_scale'], 1.0)

    def test_scale_halves_risk_and_qty(self):
        # Scale keyed on the DECISION date, not the execution date.
        scale = {_dates()[DECISION_IDX]: 0.5}
        res = run(scale)
        buys = [e for e in res['events'] if e[2] == 'BUY']
        self.assertEqual(len(buys), 1)
        self.assertAlmostEqual(buys[0][3], 1.0)    # qty halved
        self.assertAlmostEqual(buys[0][5], 100.0)  # notional halved
        self.assertAlmostEqual(buys[0][12], 100.0)  # sized halved
        self.assertEqual(len(res['closed']), 1)
        self.assertEqual(res['closed'][0]['reason'], 'TP5')
        self.assertAlmostEqual(res['closed'][0]['risk'], 10.0)
        self.assertEqual(res['n_scaled_buys'], 1)
        self.assertEqual(res['n_stock_buys'], 1)
        self.assertAlmostEqual(res['avg_scale'], 0.5)
        # The P&L halves with the size, but R is invariant: both
        # the dollars at risk and the P&L scale together.
        self.assertAlmostEqual(res['closed'][0]['realized'], 5.0)
        self.assertAlmostEqual(res['closed'][0]['R'], 0.5)

    def test_scale_on_execution_date_only_does_not_apply(self):
        # The buy is decided on DECISION_IDX and executed the next
        # day; a scale keyed only on the execution date must not
        # change the buy — the scale is a decision-day property.
        scale = {_dates()[DECISION_IDX + 1]: 0.5}
        res = run(scale)
        buys = [e for e in res['events'] if e[2] == 'BUY']
        self.assertAlmostEqual(buys[0][3], 2.0)
        self.assertAlmostEqual(res['closed'][0]['risk'], 20.0)
        self.assertEqual(res['n_scaled_buys'], 0)

    def test_empty_and_all_ones_scale_reproduce_default(self):
        default = run()
        for scale in ({}, {_dates()[DECISION_IDX]: 1.0}):
            res = run(scale)
            self.assertEqual(res['events'], default['events'])
            self.assertEqual(res['closed'], default['closed'])


class TestScaleSeriesBuilders(unittest.TestCase):
    def test_spy_vol_scale_flat_is_one(self):
        bars = [_bar(d, 100.0, 100.0, 100.0, 100.0) for d in _dates(40)]
        scale = build_spy_vol_scale(bars)
        self.assertTrue(all(v == 1.0 for v in scale.values()))

    def test_spy_vol_scale_binds_in_high_vol(self):
        # SPY alternating 100 / 110: daily returns ~+10% / -9.1%,
        # 21-day realized vol >> 20% target, so the scale must bind
        # once the window fills — and stay 1.0 during warm-up.
        dates = _dates(40)
        closes = [100.0 if i % 2 == 0 else 110.0 for i in range(40)]
        bars = [_bar(d, closes[i], closes[i], closes[i], closes[i])
                for i, d in enumerate(dates)]
        scale = build_spy_vol_scale(bars)
        self.assertEqual(scale[dates[5]], 1.0)   # warm-up
        self.assertLess(scale[dates[30]], 0.5)   # bound
        self.assertGreater(scale[dates[30]], 0.0)

    def test_strategy_vol_scale_flat_is_one(self):
        curve = [(d, 2000.0) for d in _dates(150)]
        scale = build_strategy_vol_scale(curve)
        self.assertTrue(all(v == 1.0 for v in scale.values()))

    def test_strategy_vol_scale_binds_after_warmup(self):
        # Equity alternating +5% / -4.76% daily: 126-day realized
        # vol ~77% >> 12% target, so the scale binds once the
        # 126-return window fills — and is 1.0 before that.
        dates = _dates(150)
        vals = [2000.0]
        for i in range(1, 150):
            vals.append(vals[-1] * (1.05 if i % 2 else 0.9524))
        curve = list(zip(dates, vals))
        scale = build_strategy_vol_scale(curve)
        self.assertEqual(scale[dates[50]], 1.0)   # warm-up
        self.assertLess(scale[dates[140]], 0.5)   # bound
        self.assertGreater(scale[dates[140]], 0.0)


if __name__ == '__main__':
    unittest.main(verbosity=2)
