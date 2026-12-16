#!/usr/bin/env python3
"""Tests for issue #92 — expand the trading universe (small/mid caps).

Covers: the small-cap half-spread in cost_model.py (kind dispatch,
default back-compat, multiplier), the liquidity floor in screen.py,
the slice-file loader, the Wikipedia constituent parser and the
selection/merge helpers in fetch_smallcap_slice.py, and the
smallcap_symbols plumbing in backtest_walkforward_combined.simulate
(slice fills charged 15bp, everything else unchanged, position kind
still 'stock' so exits and the loser bench are untouched).

Offline: synthetic bars and fixtures only; no network, no orders, no
live state.json. Run from the repo root:

    python3 -m unittest discover -s tests -t .
    python3 tests/test_issue92_expanded.py
"""
import datetime
import json
import math
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fetch_smallcap_slice as fss
import screen
from backtest_walkforward_combined import (_atr_map, _chand_map,
                                          simulate, summarize)
from cache_freshness import check_adjusted_cache, write_manifest
from cost_model import (BASE_MODEL, BASE_SMALLCAP_HALF_SPREAD_BPS,
                        SMALLCAP_SPREAD_MODEL, CostModel,
                        side_cost_dollars)

# --- cost_model: small-cap kind ---------------------------------------

EXP_BUY_5BP = 200.0 * (0.0005 + 0.75 * 0.05 * math.sqrt(2.0 / 1000.0))
EXP_BUY_15BP = 200.0 * (0.0015 + 0.75 * 0.05 * math.sqrt(2.0 / 1000.0))


class TestSmallcapCostModel(unittest.TestCase):
    def test_smallcap_half_spread_is_15bp(self):
        self.assertEqual(BASE_SMALLCAP_HALF_SPREAD_BPS, 15.0)

    def test_smallcap_kind_charges_15bp_under_smallcap_model(self):
        self.assertAlmostEqual(
            side_cost_dollars(200.0, 2.0, 0.05, 1000.0,
                              SMALLCAP_SPREAD_MODEL, kind='smallcap'),
            EXP_BUY_15BP, places=6)

    def test_stock_kind_unchanged_under_smallcap_model(self):
        self.assertAlmostEqual(
            side_cost_dollars(200.0, 2.0, 0.05, 1000.0,
                              SMALLCAP_SPREAD_MODEL, kind='stock'),
            EXP_BUY_5BP, places=6)

    def test_crypto_kind_unchanged_under_smallcap_model(self):
        self.assertAlmostEqual(
            side_cost_dollars(200.0, 2.0, 0.05, 1000.0,
                              SMALLCAP_SPREAD_MODEL, kind='crypto'),
            200.0 * (0.00015 + 0.75 * 0.05 * math.sqrt(2.0 / 1000.0)),
            places=6)

    def test_default_model_charges_smallcap_at_equity_spread(self):
        # Back-compat: the default keeps small-cap fills at the equity
        # spread, so the issue #32 driver reproduces its numbers.
        self.assertAlmostEqual(
            side_cost_dollars(200.0, 2.0, 0.05, 1000.0, BASE_MODEL,
                              kind='smallcap'),
            EXP_BUY_5BP, places=6)

    def test_multiplier_carries_smallcap_spread(self):
        model_2x = SMALLCAP_SPREAD_MODEL.with_multiplier(2.0)
        self.assertAlmostEqual(
            side_cost_dollars(200.0, 2.0, 0.05, 1000.0, model_2x,
                              kind='smallcap'),
            2.0 * EXP_BUY_15BP, places=6)
        # Issue #143: factor baked into the field (15bp -> 30bp).
        self.assertEqual(model_2x.smallcap_half_spread_bps, 30.0)

    def test_unknown_kind_still_raises(self):
        with self.assertRaises(ValueError):
            side_cost_dollars(200.0, 2.0, 0.05, 1000.0, BASE_MODEL,
                              kind='midcap')


# --- screen: liquidity floor ------------------------------------------

def _api_bars(n, close, volume):
    # Real sequential dates (issue #108: the floor now parses the last
    # bar's date to drop an in-progress bar; '2026-12-65' is not one).
    # All in the past, so every bar counts as completed.
    start = datetime.date(2026, 9, 1)
    return [{'t': (start + datetime.timedelta(days=i)).isoformat()
             + 'T05:00:00Z', 'o': close,
             'h': close, 'l': close, 'c': close, 'v': volume}
            for i in range(n)]


class TestLiquidityFloor(unittest.TestCase):
    def test_passes_when_liquid(self):
        # $20 close, 500k shares/day -> $10M/day dollar ADV.
        self.assertTrue(screen.passes_liquidity_floor(
            _api_bars(25, 20.0, 500_000), symbol='AAA'))

    def test_fails_below_price_floor(self):
        self.assertFalse(screen.passes_liquidity_floor(
            _api_bars(25, 4.99, 10_000_000), symbol='AAA'))

    def test_passes_at_exactly_five_dollars(self):
        self.assertTrue(screen.passes_liquidity_floor(
            _api_bars(25, 5.0, 1_000_000), symbol='AAA'))

    def test_fails_below_dollar_adv_floor(self):
        # $20 close, 100k shares/day -> $2M/day, below the $5M floor.
        self.assertFalse(screen.passes_liquidity_floor(
            _api_bars(25, 20.0, 100_000), symbol='AAA'))

    def test_passes_at_exactly_five_million_adv(self):
        # $10 close, 500k shares/day -> exactly $5M/day.
        self.assertTrue(screen.passes_liquidity_floor(
            _api_bars(25, 10.0, 500_000), symbol='AAA'))

    def test_fails_on_short_history(self):
        self.assertFalse(screen.passes_liquidity_floor(
            _api_bars(19, 20.0, 500_000), symbol='AAA'))

    def test_window_uses_last_bars_only(self):
        # First 20 bars illiquid ($2k/day), last 20 liquid ($8M/day):
        # the 20-bar window sees only the liquid tail; the 40-bar
        # window averages both and falls below the $5M floor.
        bars = _api_bars(20, 20.0, 100) + _api_bars(20, 20.0, 400_000)
        self.assertTrue(screen.passes_liquidity_floor(
            bars, symbol='AAA', window=20))
        self.assertFalse(screen.passes_liquidity_floor(
            bars, symbol='AAA', window=40))

    def test_load_slice_missing_file_is_empty(self):
        self.assertEqual(screen.load_slice('/nonexistent/slice.txt'), [])

    def test_load_slice_skips_comments(self):
        with tempfile.NamedTemporaryFile('w', suffix='.txt',
                                         delete=False) as f:
            f.write('# header\nAAA\n# comment\nBBB\n\n')
            path = f.name
        try:
            self.assertEqual(screen.load_slice(path), ['AAA', 'BBB'])
        finally:
            os.unlink(path)


# --- fetch_smallcap_slice: Wikipedia parsing ---------------------------

WIKI_FIXTURE = """<html><body>
<table class="wikitable sortable"><caption>Constituents</caption>
<tr><th>Symbol</th><th>Company</th></tr>
<tr><td><a href="/wiki/AA">AA</a></td><td>Alcoa</td></tr>
<tr><td><a href="/wiki/AAL">AAL</a></td><td>American Airlines</td></tr>
<tr><td>TXCP[35]</td><td>Texas Capital</td></tr>
</table>
<table class="wikitable"><caption>Changes</caption>
<tr><th>Date</th></tr><tr><td>2026-01-01</td></tr>
</table></body></html>"""


class TestWikipediaParsing(unittest.TestCase):
    def test_first_wikitable_only(self):
        # The changes table (second wikitable) must not leak in.
        self.assertEqual(
            fss.parse_constituent_tickers(WIKI_FIXTURE),
            ['AA', 'AAL', 'TXCP'])

    def test_footnote_markers_stripped(self):
        self.assertEqual(fss.strip_footnotes('TXCP[35]'), 'TXCP')
        self.assertEqual(fss.strip_footnotes('AA'), 'AA')

    def test_empty_page_parses_to_empty(self):
        self.assertEqual(fss.parse_constituent_tickers('<html></html>'),
                         [])


# --- fetch_smallcap_slice: selection -----------------------------------

class TestSelection(unittest.TestCase):
    def test_select_ranks_by_dollar_adv_and_caps_size(self):
        # Three candidates, all passing the floor; rank by dollar ADV.
        recent = {
            'AAA': _api_bars(65, 10.0, 1_000_000),   # $10M/day
            'BBB': _api_bars(65, 50.0, 500_000),    # $25M/day
            'CCC': _api_bars(65, 5.0, 2_000_000),   # $10M/day
        }
        old_size = fss.SLICE_SIZE
        fss.SLICE_SIZE = 2
        try:
            selected, stats = fss.select_slice(['AAA', 'BBB', 'CCC'],
                                               recent)
        finally:
            fss.SLICE_SIZE = old_size
        self.assertEqual(selected, ['BBB', 'AAA'])
        self.assertEqual(stats['passed'], 3)
        self.assertEqual(stats['failed_floor'], 0)
        self.assertEqual(stats['no_data'], 0)

    def test_select_drops_floor_failures_and_short_histories(self):
        recent = {
            'AAA': _api_bars(65, 10.0, 1_000_000),  # passes
            'BBB': _api_bars(65, 4.0, 1_000_000),   # price floor
            'CCC': _api_bars(30, 10.0, 1_000_000),  # < 60 bars
        }
        selected, stats = fss.select_slice(['AAA', 'BBB', 'CCC'], recent)
        self.assertEqual(selected, ['AAA'])
        self.assertEqual(stats['failed_floor'], 1)
        self.assertEqual(stats['no_data'], 1)

    def test_dollar_adv_uses_trailing_window(self):
        bars = _api_bars(60, 10.0, 100_000) + _api_bars(5, 10.0, 900_000)
        # Last 60 bars: 55 x $1M + 5 x $9M -> mean $1.67M/day.
        self.assertAlmostEqual(fss.dollar_adv(bars, 60, 'AAA'),
                               (55 * 1_000_000 + 5 * 9_000_000) / 60)


# --- fetch_smallcap_slice: ratio gaps + merge --------------------------

class TestMerge(unittest.TestCase):
    def _write_cache(self, path, symbols):
        with open(path, 'w') as f:
            json.dump({'feed': 'test',
                       'fetched_at': '2026-12-05T00:00:00+00:00',
                       'symbols': symbols}, f)

    def test_ratio_near_gap_listed_but_not_adjusted(self):
        # Already-adjusted bars with a 2:1-looking overnight gap: a
        # real move, listed for the record, never adjusted.
        bars = {'XYZ': [['2024-01-02', 100.0, 100.0, 100.0, 100.0, 1000],
                        ['2024-01-03', 50.0, 51.0, 49.0, 50.0, 2000],
                        ['2024-01-04', 50.0, 51.0, 49.0, 50.0, 2000]]}
        gaps = fss.ratio_near_gaps(bars)
        self.assertEqual(gaps, [('XYZ', '2024-01-03', 0.5)])

    def test_ordinary_gap_not_listed(self):
        bars = {'XYZ': [['2024-01-02', 100.0, 100.0, 100.0, 100.0, 1000],
                        ['2024-01-03', 90.0, 91.0, 89.0, 90.0, 2000]]}
        self.assertEqual(fss.ratio_near_gaps(bars), [])

    def test_merge_adds_to_both_caches_and_refreshes_manifest(self):
        with tempfile.TemporaryDirectory() as d:
            raw_path = os.path.join(d, 'raw.json')
            adj_path = os.path.join(d, 'adj.json')
            man_path = os.path.join(d, 'manifest.json')
            base = {'SPY': [['2024-01-02', 100.0, 100.0, 100.0, 100.0,
                              1000]]}
            self._write_cache(raw_path, dict(base))
            self._write_cache(adj_path, dict(base))
            write_manifest(raw_path, adj_path, man_path,
                           splits_adjusted=3)
            new = {'XYZ': [['2026-12-03', 20.0, 21.0, 19.0, 20.0, 5000],
                           ['2026-12-04', 21.0, 22.0, 20.0, 21.0, 6000]]}
            prov = fss.merge_slice_bars(new, raw_path, adj_path, man_path)
            self.assertEqual(prov['count'], 1)
            self.assertEqual(prov['symbols'], ['XYZ'])
            for path in (raw_path, adj_path):
                with open(path) as f:
                    cache = json.load(f)
                self.assertIn('XYZ', cache['symbols'])
                self.assertIn('SPY', cache['symbols'])
                self.assertEqual(cache['symbols']['XYZ'], new['XYZ'])
                self.assertEqual(cache['universe_slice_added']['count'], 1)
            # The refreshed manifest still proves the pair.
            man = check_adjusted_cache(raw_path, adj_path, man_path)
            self.assertEqual(man['splits_adjusted'], 3)
            cov = fss.verify_merged(adj_path, ['XYZ'])
            self.assertEqual(cov['missing'], [])
            self.assertEqual(cov['bars_min'], 2)

    def test_write_slice_file_has_documented_header(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'slice.txt')
            stats = {'candidates': 900, 'passed': 300, 'failed_floor': 500,
                     'no_data': 100, 'adv_max': 25_000_000.0,
                     'adv_min': 6_000_000.0}
            fss.write_slice_file(['BBB', 'AAA'], stats, path)
            text = open(path).read()
            self.assertIn('# Small/mid-cap slice — issue #92', text)
            self.assertIn('Candidates: 900', text)
            self.assertTrue(text.endswith('BBB\nAAA\n'))


# --- simulate: smallcap cost plumbing ----------------------------------

N_BARS = 40
START = datetime.date(2024, 1, 1)
DECISION_IDX = 25


def _dates():
    return [(START + datetime.timedelta(days=i)).isoformat()
            for i in range(N_BARS)]


def _bar(d, o, h, l, c):
    return [d, o, h, l, c, 1000]


def build_pre_two():
    """SPY + two identical symbols (ABC old universe, XYZ slice): flat
    $100, run to $103, then fall to $77. Both score 5 on the decision
    day and both buy at the next open; both exit STOP-ATR at $90."""
    dates = _dates()
    spy_bars = [_bar(d, 100.0, 100.0, 100.0, 100.0) for d in dates]
    closes = [100.0] * N_BARS
    closes[27] = 102.0
    closes[28] = 103.0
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
    base = {'skip_over_cap': True, 'label': 'test-issue92',
            'use_chand': False}
    base.update(kw)
    return simulate(pre, '2024-01-01', '2024-02-09', **base)


EXP_SELL_5BP = 180.0 * (0.0005 + 0.75 * (81.0 / 14.0 / 90.0)
                        * math.sqrt(2.0 / 1000.0))
EXP_SELL_15BP = 180.0 * (0.0015 + 0.75 * (81.0 / 14.0 / 90.0)
                         * math.sqrt(2.0 / 1000.0))


class TestSimulateSmallcap(unittest.TestCase):
    def test_slice_symbol_charged_15bp_others_5bp(self):
        res = run_two(costs=SMALLCAP_SPREAD_MODEL,
                      smallcap_symbols={'XYZ'})
        self.assertEqual(len(res['closed']), 2)
        by_sym = {c['sym']: c for c in res['closed']}
        abc, xyz = by_sym['ABC'], by_sym['XYZ']
        # Same fills, same gross P&L; only the spread differs.
        self.assertAlmostEqual(abc['realized'], xyz['realized'])
        self.assertAlmostEqual(abc['cost_buy'], EXP_BUY_5BP, places=4)
        self.assertAlmostEqual(xyz['cost_buy'], EXP_BUY_15BP, places=4)
        self.assertAlmostEqual(abc['cost_sell'], EXP_SELL_5BP, places=4)
        self.assertAlmostEqual(xyz['cost_sell'], EXP_SELL_15BP, places=4)
        # The position kind stays 'stock': exits and the bench are
        # untouched by the cost dispatch.
        self.assertEqual(xyz['kind'], 'stock')
        self.assertEqual(abc['kind'], 'stock')

    def test_no_smallcap_set_means_no_smallcap_charge(self):
        res = run_two(costs=SMALLCAP_SPREAD_MODEL)
        by_sym = {c['sym']: c for c in res['closed']}
        self.assertAlmostEqual(by_sym['XYZ']['cost_buy'], EXP_BUY_5BP,
                               places=4)
        self.assertAlmostEqual(by_sym['XYZ']['cost'],
                               by_sym['ABC']['cost'], places=6)

    def test_smallcap_cost_run_reproduces_control_gross(self):
        ctrl = run_two()
        cost = run_two(costs=SMALLCAP_SPREAD_MODEL,
                       smallcap_symbols={'XYZ'})
        self.assertEqual(cost['end_val'], ctrl['end_val'])
        self.assertEqual(cost['events'], ctrl['events'])
        self.assertEqual([c['realized'] for c in cost['closed']],
                         [c['realized'] for c in ctrl['closed']])
        s = summarize(cost)
        self.assertAlmostEqual(s['realized_net'],
                               s['realized'] - s['total_cost'], places=6)


if __name__ == '__main__':
    unittest.main()
