#!/usr/bin/env python3
"""Tests for issue #101 — thin-cap second slice ($5-50M ADV band).

Covers: the thincap half-spread in cost_model.py (kind dispatch,
default back-compat, multiplier), band selection and the
Corwin-Schultz / quoted-spread helpers in fetch_thincap_slice.py,
thincap_symbols plumbing in backtest_walkforward_combined.simulate
(band fills charged the thin-cap spread, thinner tier wins, gross
reproduces the control), and the pre-registered verdict rule +
decomposition in backtest_issue101_thincap.py.

Offline: synthetic bars and fixtures only; no network, no orders,
no live state.json. Run from the repo root:

    python3 -m unittest discover -s tests -t .
    python3 tests/test_issue101_thincap.py
"""
import datetime
import math
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import backtest_issue101_thincap as driver
import fetch_thincap_slice as fts
from backtest_walkforward_combined import (_atr_map, _chand_map,
                                          simulate, summarize)
from cost_model import (BASE_MODEL, BASE_THINCAP_HALF_SPREAD_BPS,
                        THINCAP_SPREAD_MODEL, side_cost_dollars)

# --- cost_model: thincap kind ------------------------------------------

EXP_BUY_5BP = 200.0 * (0.0005 + 0.75 * 0.05 * math.sqrt(2.0 / 1000.0))
EXP_BUY_15BP = 200.0 * (0.0015 + 0.75 * 0.05 * math.sqrt(2.0 / 1000.0))


class TestThincapCostModel(unittest.TestCase):
    def test_thincap_half_spread_is_measured_15bp(self):
        self.assertEqual(BASE_THINCAP_HALF_SPREAD_BPS, 15.0)

    def test_thincap_kind_charges_15bp_under_thincap_model(self):
        self.assertAlmostEqual(
            side_cost_dollars(200.0, 2.0, 0.05, 1000.0,
                              THINCAP_SPREAD_MODEL, kind='thincap'),
            EXP_BUY_15BP, places=6)

    def test_stock_and_smallcap_kinds_unchanged(self):
        self.assertAlmostEqual(
            side_cost_dollars(200.0, 2.0, 0.05, 1000.0,
                              THINCAP_SPREAD_MODEL, kind='stock'),
            EXP_BUY_5BP, places=6)
        self.assertAlmostEqual(
            side_cost_dollars(200.0, 2.0, 0.05, 1000.0,
                              THINCAP_SPREAD_MODEL, kind='smallcap'),
            EXP_BUY_15BP, places=6)

    def test_default_model_charges_thincap_at_equity_spread(self):
        # Back-compat: the default keeps thincap fills at the equity
        # spread, so earlier drivers reproduce their numbers.
        self.assertAlmostEqual(
            side_cost_dollars(200.0, 2.0, 0.05, 1000.0, BASE_MODEL,
                              kind='thincap'),
            EXP_BUY_5BP, places=6)

    def test_multiplier_carries_thincap_spread(self):
        model_2x = THINCAP_SPREAD_MODEL.with_multiplier(2.0)
        self.assertAlmostEqual(
            side_cost_dollars(200.0, 2.0, 0.05, 1000.0, model_2x,
                              kind='thincap'),
            2.0 * EXP_BUY_15BP, places=6)
        # Issue #143: the factor is baked into the component field
        # (15bp -> 30bp at 2x), not carried unscaled; the effective
        # cost above is still exactly 2x, not double-counted.
        self.assertEqual(model_2x.thincap_half_spread_bps, 30.0)


# --- fetch_thincap_slice: band selection --------------------------------

def _api_bars(n, close, volume):
    # Real sequential dates (issue #108: the floor now parses the last
    # bar's date to drop an in-progress bar; '2026-12-65' is not one).
    # All in the past, so every bar counts as completed.
    start = datetime.date(2026, 9, 1)
    return [{'t': (start + datetime.timedelta(days=i)).isoformat()
             + 'T05:00:00Z', 'o': close,
             'h': close, 'l': close, 'c': close, 'v': volume}
            for i in range(n)]


class TestSelectBand(unittest.TestCase):
    def test_band_bounds_floor_and_cap(self):
        # $20 close; volume sets dollar ADV: 250k -> $5M (floor,
        # in band), 1M -> $20M (in band), 2.5M -> $50M (band top,
        # in), 3M -> $60M (above band), 100k -> $2M (fails floor).
        recent = {
            'FLOOR': _api_bars(60, 20.0, 250_000),
            'MID': _api_bars(60, 20.0, 1_000_000),
            'TOP': _api_bars(60, 20.0, 2_500_000),
            'ABOVE': _api_bars(60, 20.0, 3_000_000),
            'THIN': _api_bars(60, 20.0, 100_000),
            'SHORT': _api_bars(30, 20.0, 1_000_000),
            'CHEAP': _api_bars(60, 4.99, 10_000_000),
        }
        selected, stats, band = fts.select_band(list(recent), recent)
        self.assertEqual(selected, ['TOP', 'MID', 'FLOOR'])
        self.assertEqual([s for s, _ in band], ['TOP', 'MID', 'FLOOR'])
        self.assertEqual(stats['band'], 3)
        self.assertEqual(stats['above_band'], 1)
        self.assertEqual(stats['failed_floor'], 2)  # THIN + CHEAP
        self.assertEqual(stats['no_data'], 1)       # SHORT
        self.assertAlmostEqual(stats['adv_max'], 50_000_000.0)
        self.assertAlmostEqual(stats['band_adv_min'], 5_000_000.0)


# --- fetch_thincap_slice: spread helpers --------------------------------

class TestSpreadHelpers(unittest.TestCase):
    def test_corwin_schultz_flat_bars_zero(self):
        bars = [{'h': 100.0, 'l': 100.0}] * 10
        self.assertEqual(fts.corwin_schultz_spread(bars), 0.0)

    def test_corwin_schultz_wide_range_positive(self):
        bars = [{'h': 102.0, 'l': 98.0}, {'h': 102.0, 'l': 98.0}] * 10
        s = fts.corwin_schultz_spread(bars)
        self.assertGreater(s, 0.0)
        self.assertLess(s, 0.10)

    def test_corwin_schultz_too_few_bars(self):
        self.assertIsNone(fts.corwin_schultz_spread([{'h': 1, 'l': 1}]))

    def test_quoted_spread_bp(self):
        # 99.90 / 100.10 on a 100 mid -> 20bp full spread.
        self.assertAlmostEqual(
            fts.quoted_spread_bp({'bp': 99.90, 'ap': 100.10}), 20.0,
            places=6)
        self.assertIsNone(fts.quoted_spread_bp({'bp': 0, 'ap': 100.0}))
        self.assertIsNone(fts.quoted_spread_bp({'bp': 100.0, 'ap': 100.0}))
        self.assertIsNone(fts.quoted_spread_bp({'bp': 101.0, 'ap': 100.0}))

    def test_half_spread_rule(self):
        # Measured band median 20.8bp -> half 10.4 -> ceil to 15
        # (also the floor).
        self.assertEqual(fts.thincap_half_spread_bps(20.8), 15.0)
        self.assertEqual(fts.thincap_half_spread_bps(10.0), 15.0)
        self.assertEqual(fts.thincap_half_spread_bps(41.0), 25.0)
        self.assertEqual(fts.thincap_half_spread_bps(60.0), 30.0)

    def test_median_read(self):
        r = fts.median_read([10.0, 20.0, 30.0, 40.0])
        self.assertEqual(r['n'], 4)
        self.assertEqual(r['median_bp'], 25.0)
        self.assertIsNone(fts.median_read([]))


# --- driver: verdict rule + decomposition -------------------------------

class TestVerdictRule(unittest.TestCase):
    def test_hold(self):
        self.assertEqual(driver.verdict_for(0.0, -0.05), 'HOLD')
        self.assertEqual(driver.verdict_for(100.0, 0.02), 'HOLD')

    def test_degrade(self):
        self.assertEqual(driver.verdict_for(-100.01, 0.0), 'DEGRADE')
        self.assertEqual(driver.verdict_for(50.0, -0.11), 'DEGRADE')

    def test_mixed(self):
        self.assertEqual(driver.verdict_for(-50.0, -0.02), 'MIXED')
        self.assertEqual(driver.verdict_for(50.0, -0.08), 'MIXED')


class TestDecompose(unittest.TestCase):
    def test_gap_share_and_net(self):
        res = {'closed': [
            {'sym': 'BAND', 'realized': -40.0, 'cost': 2.0,
             'reason': 'STOP-ATR-GAP'},
            {'sym': 'BAND', 'realized': 60.0, 'cost': 2.0,
             'reason': 'TP5'},
            {'sym': 'BAND', 'realized': -10.0, 'cost': 2.0,
             'reason': 'STOP-ATR'},
            {'sym': 'OLD', 'realized': 30.0, 'cost': 1.0,
             'reason': 'TP5'},
        ]}
        dec = driver.decompose(res, {'BAND'})
        self.assertEqual(dec['band']['n'], 3)
        self.assertAlmostEqual(dec['band']['net'], 10.0 - 6.0)
        self.assertEqual(dec['band']['gap_n'], 1)
        self.assertAlmostEqual(dec['band']['gap_loss'], -40.0)
        # Gap dollars are 40 of 50 gross-loss dollars.
        self.assertAlmostEqual(dec['band']['gap_share'], 0.8)
        self.assertEqual(dec['rest']['n'], 1)
        self.assertEqual(dec['rest']['gap_share'], 0.0)


# --- simulate: thincap cost plumbing -------------------------------------

N_BARS = 40
START = datetime.date(2024, 1, 1)
DECISION_IDX = 25


def _dates():
    return [(START + datetime.timedelta(days=i)).isoformat()
            for i in range(N_BARS)]


def _bar(d, o, h, l, c):
    return [d, o, h, l, c, 1000]


def build_pre_two():
    """SPY + two identical symbols (ABC old universe, XYZ band):
    flat $100, run to $103, then fall to $77. Both score 5 on the
    decision day and buy at the next open; both exit STOP-ATR.
    Same fixture shape as the #92 simulate tests."""
    dates = _dates()
    spy_bars = [_bar(d, 100.0, 100.0, 100.0, 100.0) for d in dates]
    closes = [100.0] * N_BARS
    for idx, c in ((27, 102.0), (28, 103.0), (29, 102.0), (30, 99.0),
                   (31, 96.0), (32, 93.0), (33, 91.0), (34, 88.0),
                   (35, 86.0), (36, 83.0), (37, 81.0), (38, 79.0),
                   (39, 77.0)):
        closes[idx] = c
    bars = [_bar(d, closes[i], closes[i] + 2.5, closes[i] - 2.5,
                 closes[i]) for i, d in enumerate(dates)]
    bars[28] = _bar(dates[28], 103.0, 115.0, 100.5, 103.0)
    syms = {'SPY': spy_bars, 'ABC': [list(b) for b in bars],
            'XYZ': [list(b) for b in bars]}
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
    scores = {dates[DECISION_IDX]: [('ABC', 5, 0.10), ('XYZ', 5, 0.10)]}
    return {'symbols': syms, 'spy_close': spy_close,
            'spy_open': spy_open, 'spy_ma5': spy_ma5,
            'bar_of': bar_of, 'dates_of': dates_of,
            'atr14_map': atr14_map, 'atr22_map': atr22_map,
            'chand_map': chand_map, 'scores_by_date': scores}


def run_two(**kw):
    pre = build_pre_two()
    base = {'skip_over_cap': True, 'label': 'test-issue101',
            'use_chand': False}
    base.update(kw)
    return simulate(pre, '2024-01-01', '2024-02-09', **base)


class TestSimulateThincap(unittest.TestCase):
    def test_band_symbol_charged_thincap_spread(self):
        res = run_two(costs=THINCAP_SPREAD_MODEL,
                      thincap_symbols={'XYZ'})
        self.assertEqual(len(res['closed']), 2)
        by_sym = {c['sym']: c for c in res['closed']}
        self.assertAlmostEqual(by_sym['ABC']['cost_buy'], EXP_BUY_5BP,
                               places=4)
        self.assertAlmostEqual(by_sym['XYZ']['cost_buy'], EXP_BUY_15BP,
                               places=4)
        self.assertEqual(by_sym['XYZ']['kind'], 'stock')

    def test_thinner_tier_wins_when_in_both_sets(self):
        # XYZ in both sets with a stress thincap spread: charged as
        # thincap (25bp), not smallcap (15bp).
        res = run_two(costs=driver.STRESS_MODEL,
                      smallcap_symbols={'XYZ'}, thincap_symbols={'XYZ'})
        by_sym = {c['sym']: c for c in res['closed']}
        exp_25bp = 200.0 * (0.0025 + 0.75 * 0.05
                            * math.sqrt(2.0 / 1000.0))
        self.assertAlmostEqual(by_sym['XYZ']['cost_buy'], exp_25bp,
                               places=4)

    def test_no_thincap_set_means_no_thincap_charge(self):
        res = run_two(costs=THINCAP_SPREAD_MODEL)
        by_sym = {c['sym']: c for c in res['closed']}
        self.assertAlmostEqual(by_sym['XYZ']['cost_buy'], EXP_BUY_5BP,
                               places=4)

    def test_thincap_cost_run_reproduces_control_gross(self):
        ctrl = run_two()
        cost = run_two(costs=THINCAP_SPREAD_MODEL,
                       thincap_symbols={'XYZ'})
        self.assertEqual(cost['end_val'], ctrl['end_val'])
        self.assertEqual(cost['events'], ctrl['events'])
        s = summarize(cost)
        self.assertAlmostEqual(s['realized_net'],
                               s['realized'] - s['total_cost'], places=6)


if __name__ == '__main__':
    unittest.main()
