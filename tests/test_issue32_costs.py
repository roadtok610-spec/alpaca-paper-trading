#!/usr/bin/env python3
"""Unit tests for the issue #32 transaction-cost model (cost_model.py)
and its harness overlay in backtest_walkforward_combined.simulate.

Synthetic bars, offline, no network, no orders. The harness test reuses
the issue #28 synthetic setup — one symbol ABC flat at $100 with a
5-point daily range (ATR 5 -> $10 stop at 2x), a run to $103 with an
intraday high spike to $115, then a fall to $77 — with the Chandelier
disabled so the exit is a clean STOP-ATR at $90:

  buy:  decision day index 25, executed at the next open ($100),
        qty = $20 risk / $10 stop = 2 shares, notional $200.
        ATR(14) at the decision day is 5 (all prior TRs are 5), so
        sigma = 5/100 = 0.05; ADV is 1000 (every bar's volume).
        buy cost = 200 * (0.0005 + 0.75 * 0.05 * sqrt(2/1000)).
  sell: first bar whose low touches $90 is index 33 (low $88.50),
        exit at the $90 stop, qty 2, notional $180. The prior day's
        ATR(14) is 81/14 (ten 5s, one 14.5 spike TR, three 5.5s),
        so sigma = (81/14)/90; ADV is still 1000.
        sell cost = 180 * (0.0005 + 0.75 * (81/14/90) * sqrt(2/1000)).

Costs are a diagnostic overlay: a cost run must reproduce its
cost-free control exactly (same fills, same gross realized), and the
2x-stress model must record exactly twice the base-case total cost.

Run: python3 -m unittest tests.test_issue32_costs -v
"""
import datetime
import math
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from backtest_walkforward_combined import _atr_map, _chand_map, simulate
from backtest_walkforward_combined import summarize
from cost_model import (BASE_MODEL, CostModel, side_cost_dollars,
                        trailing_adv_shares)

N_BARS = 40
START = datetime.date(2024, 1, 1)
DECISION_IDX = 25  # score 5 on this day; buy at the next open


def _dates():
    return [(START + datetime.timedelta(days=i)).isoformat()
            for i in range(N_BARS)]


def _bar(d, o, h, l, c):
    return [d, o, h, l, c, 1000]


def build_pre():
    """Minimal synthetic pre dict (same shape as issue #28's)."""
    dates = _dates()
    spy_bars = [_bar(d, 100.0, 100.0, 100.0, 100.0) for d in dates]
    closes = [100.0] * N_BARS
    closes[27] = 102.0
    closes[28] = 103.0   # intraday high spike to $115, close +3%
    closes[29] = 102.0
    closes[30] = 99.0
    closes[31] = 96.0
    closes[32] = 93.0
    closes[33] = 91.0
    closes[34] = 88.0
    closes[35] = 86.0
    closes[36] = 83.0
    closes[37] = 81.0
    closes[38] = 79.0
    closes[39] = 77.0
    abc_bars = [_bar(d, closes[i], closes[i] + 2.5, closes[i] - 2.5,
                     closes[i]) for i, d in enumerate(dates)]
    abc_bars[28] = _bar(dates[28], 103.0, 115.0, 100.5, 103.0)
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


def run(**kw):
    pre = build_pre()
    base = {'skip_over_cap': True, 'label': 'test-issue32',
            'use_chand': False}
    base.update(kw)
    return simulate(pre, '2024-01-01', '2024-02-09', **base)


# Hand-computed expected costs (independent arithmetic, not the model).
EXP_BUY = 200.0 * (0.0005 + 0.75 * 0.05 * math.sqrt(2.0 / 1000.0))
EXP_SELL = 180.0 * (0.0005 + 0.75 * (81.0 / 14.0 / 90.0)
                    * math.sqrt(2.0 / 1000.0))


class TestCostModel(unittest.TestCase):
    def test_spread_only_when_no_volume(self):
        # ADV 0 -> impact term dropped, spread only.
        self.assertAlmostEqual(
            side_cost_dollars(200.0, 2.0, 0.05, 0.0, BASE_MODEL),
            200.0 * 0.0005, places=6)

    def test_spread_plus_impact(self):
        self.assertAlmostEqual(
            side_cost_dollars(200.0, 2.0, 0.05, 1000.0, BASE_MODEL),
            EXP_BUY, places=6)

    def test_multiplier_scales_the_whole_side(self):
        model_2x = BASE_MODEL.with_multiplier(2.0)
        self.assertAlmostEqual(
            side_cost_dollars(200.0, 2.0, 0.05, 1000.0, model_2x),
            2.0 * EXP_BUY, places=6)

    def test_commission_adds_per_side(self):
        model = CostModel(commission_per_side=1.0)
        self.assertAlmostEqual(
            side_cost_dollars(200.0, 2.0, 0.05, 1000.0, model),
            EXP_BUY + 1.0, places=6)

    def test_zero_notional_or_shares_costs_nothing(self):
        self.assertEqual(
            side_cost_dollars(0.0, 2.0, 0.05, 1000.0, BASE_MODEL), 0.0)
        self.assertEqual(
            side_cost_dollars(200.0, 0.0, 0.05, 1000.0, BASE_MODEL), 0.0)

    def test_impact_grows_with_size_and_volatility(self):
        small = side_cost_dollars(200.0, 2.0, 0.05, 1000.0, BASE_MODEL)
        big = side_cost_dollars(200.0, 20.0, 0.05, 1000.0, BASE_MODEL)
        volatile = side_cost_dollars(200.0, 2.0, 0.10, 1000.0, BASE_MODEL)
        self.assertGreater(big, small)
        self.assertGreater(volatile, small)

    def test_trailing_adv_uses_only_prior_bars(self):
        dates = ['2024-01-0%d' % i for i in range(1, 8)]
        bars = [[d, 100.0, 100.0, 100.0, 100.0, v]
                for d, v in zip(dates, [100, 200, 300, 400, 500, 600,
                                        700])]
        # Fill on 2024-01-05: prior bars are 100..400, mean 250.
        self.assertAlmostEqual(
            trailing_adv_shares(bars, dates, '2024-01-05'), 250.0)
        # Window of 2: only 300, 400 -> 350.
        self.assertAlmostEqual(
            trailing_adv_shares(bars, dates, '2024-01-05', window=2),
            350.0)
        # No prior bar -> 0.0 (spread-only fallback).
        self.assertEqual(
            trailing_adv_shares(bars, dates, '2024-01-01'), 0.0)


class TestCostOverlay(unittest.TestCase):
    def test_control_has_zero_cost(self):
        res = run()
        self.assertEqual(len(res['closed']), 1)
        c = res['closed'][0]
        self.assertEqual(c['reason'], 'STOP-ATR')
        self.assertAlmostEqual(c['exit'], 90.0)
        self.assertAlmostEqual(c['realized'], -20.0)
        self.assertEqual(c['cost'], 0.0)
        self.assertEqual(res['total_cost'], 0.0)

    def test_cost_run_records_hand_computed_costs(self):
        res = run(costs=BASE_MODEL)
        self.assertEqual(len(res['closed']), 1)
        c = res['closed'][0]
        self.assertAlmostEqual(c['cost_buy'], EXP_BUY, places=4)
        self.assertAlmostEqual(c['cost_sell'], EXP_SELL, places=4)
        self.assertAlmostEqual(c['cost'], EXP_BUY + EXP_SELL, places=4)
        self.assertAlmostEqual(res['total_cost'], EXP_BUY + EXP_SELL,
                               places=4)
        self.assertEqual(res['n_cost_fallbacks'], 0)

    def test_cost_run_reproduces_control_gross_exactly(self):
        ctrl = run()
        cost = run(costs=BASE_MODEL)
        self.assertEqual(cost['end_val'], ctrl['end_val'])
        self.assertEqual(cost['events'], ctrl['events'])
        self.assertEqual([c['realized'] for c in cost['closed']],
                         [c['realized'] for c in ctrl['closed']])
        s_ctrl = summarize(ctrl)
        s_cost = summarize(cost)
        self.assertEqual(s_cost['realized'], s_ctrl['realized'])
        self.assertAlmostEqual(s_cost['realized_net'],
                               s_ctrl['realized'] - s_cost['total_cost'],
                               places=6)
        self.assertLessEqual(s_cost['pf_net'], s_ctrl['pf'])

    def test_2x_model_doubles_recorded_cost(self):
        base = run(costs=BASE_MODEL)
        stress = run(costs=BASE_MODEL.with_multiplier(2.0))
        self.assertAlmostEqual(stress['total_cost'],
                               2.0 * base['total_cost'], places=6)
        self.assertEqual(stress['end_val'], base['end_val'])
        self.assertEqual([c['realized'] for c in stress['closed']],
                         [c['realized'] for c in base['closed']])


if __name__ == '__main__':
    unittest.main(verbosity=2)
