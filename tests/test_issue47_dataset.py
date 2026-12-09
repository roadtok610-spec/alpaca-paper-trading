#!/usr/bin/env python3
"""Unit tests for issue #47 Phase 1 (backtest_issue47.py).

Offline, no network, no orders: the helpers are pure functions over
synthetic data, and the constants pin the design (Alpaca floor
2016-01-04, fetch from Jan 1 2016 for warm-up, 2016 cache filenames, and
the published D1/V-A numbers the 2024-2026 slice must reproduce).
The live fetch/simulate path is exercised by running the script
itself, not by these tests.

Run: python3 -m unittest tests.test_issue47_dataset -v
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import backtest_issue47 as b47


class TestEightToOneSplit(unittest.TestCase):
    """GE's 1-for-8 reverse split (2021-08-02) must be detected: the
    ratio list used to lack 8, so the 2020 cache carried GE's pre-split
    bars unadjusted by 8x. A near-miss gap (4.6% from 1/8) must stay
    untouched."""

    def test_ge_like_8x_gap_is_adjusted(self):
        import adjust_splits
        import json
        import tempfile
        raw = {'feed': 'test', 'fetched_at': '2026-12-08T00:00:00+00:00',
               'symbols': {
                   # GE-like: $13 pre-split, $104.88 open on the split
                   # date (8.068x the prev close), then trading ~$105.
                   'GE': [['2021-07-30', 13.0, 13.1, 12.9, 13.0, 1000],
                          ['2021-08-02', 104.88, 105.5, 104.0, 105.0,
                           120],
                          ['2021-08-03', 105.0, 106.0, 104.5, 105.5,
                           110]],
                   # Near-miss: 0.1192 is 4.6% from 1/8 — outside the
                   # 3% tolerance, so it stays untouched.
                   'SNDK': [['2026-11-19', 100.0, 101.0, 99.0, 100.0,
                             1000],
                            ['2026-11-20', 11.92, 12.0, 11.5, 11.8, 900]],
               }}
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, 'raw.json')
            dst = os.path.join(td, 'adj.json')
            det = os.path.join(td, 'detected.json')
            man = os.path.join(td, 'manifest.json')
            with open(src, 'w') as f:
                json.dump(raw, f)
            splits, gaps, _m = adjust_splits.adjust(
                src, dst, det, man)
            self.assertEqual(
                [(s, d, r) for s, d, r, _e in splits],
                [('GE', '2021-08-02', 8)])
            self.assertEqual([s for s, _d, _r in gaps], ['SNDK'])
            with open(dst) as f:
                adj = json.load(f)['symbols']
            # GE's pre-split close is multiplied by the ratio (8x, the
            # reverse-split direction); the split day is not adjusted.
            self.assertAlmostEqual(adj['GE'][0][4], 13.0 * 8)
            self.assertAlmostEqual(adj['GE'][1][4], 105.0)
            self.assertAlmostEqual(adj['GE'][0][5], 1000 / 8)
            # SNDK untouched.
            self.assertAlmostEqual(adj['SNDK'][0][4], 100.0)


class TestRepairMissing(unittest.TestCase):
    """The chunked multi-symbol fetch silently dropped DOW on the 2016
    fetch; repair_missing() must re-fetch it (single-symbol) and merge
    it in, and refuse to proceed if a symbol stays missing."""

    def _write_cache(self, td, symbols):
        import json
        path = os.path.join(td, 'raw.json')
        with open(path, 'w') as f:
            json.dump({'feed': 'test',
                       'fetched_at': '2026-12-08T00:00:00+00:00',
                       'symbols': symbols}, f)
        return path

    def _api_bars(self):
        return [{'t': '2016-01-04T00:00:00Z', 'o': 10.0, 'h': 11.0,
                 'l': 9.0, 'c': 10.5, 'v': 100},
                {'t': '2016-01-05T00:00:00Z', 'o': 10.5, 'h': 11.5,
                 'l': 10.0, 'c': 11.0, 'v': 120}]

    def test_merges_missing_symbol(self):
        import json
        import tempfile
        # A tiny universe (monkeypatched) so the test does not depend on
        # the real universe file.
        with tempfile.TemporaryDirectory() as td:
            cache = self._write_cache(td, {'AAA': [['2016-01-04', 1, 1,
                                                    1, 1, 10]],
                                         'SPY': [['2016-01-04', 2, 2,
                                                  2, 2, 20]]})
            orig = b47.universe_symbols
            b47.universe_symbols = (
                lambda universe_path=None: ['AAA', 'DOW', 'SPY'])
            try:
                got = b47.repair_missing(
                    cache,
                    fetch_stock_bars=lambda syms: {'DOW': self._api_bars()}
                    if syms == ['DOW'] else {})
            finally:
                b47.universe_symbols = orig
            self.assertEqual(got, ['DOW'])
            with open(cache) as f:
                syms = json.load(f)['symbols']
            self.assertEqual(syms['DOW'],
                             [['2016-01-04', 10.0, 11.0, 9.0, 10.5, 100],
                              ['2016-01-05', 10.5, 11.5, 10.0, 11.0, 120]])

    def test_repair_uses_the_2016_window(self):
        """Regression: --repair must fetch the full window, not the
        walkforward module defaults (2023-11-01). The first live repair
        merged a truncated DOW (776 bars from Nov 2023) because the
        window was never set on the repair path."""
        import tempfile
        import backtest_walkforward as wf
        seen = {}

        def fake_fetch(syms):
            seen['start'] = wf.FETCH_START
            seen['end'] = wf.FETCH_END
            return {'DOW': self._api_bars()}

        with tempfile.TemporaryDirectory() as td:
            cache = self._write_cache(td, {'AAA': [], 'SPY': []})
            orig = b47.universe_symbols
            b47.universe_symbols = (
                lambda universe_path=None: ['AAA', 'DOW', 'SPY'])
            try:
                b47.repair_missing(cache, fetch_stock_bars=fake_fetch)
            finally:
                b47.universe_symbols = orig
        self.assertEqual(seen['start'], b47.FETCH_START)
        self.assertEqual(seen['end'], b47.FETCH_END)

    def test_noop_when_complete(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            cache = self._write_cache(td, {'AAA': [], 'SPY': []})
            orig = b47.universe_symbols
            b47.universe_symbols = (
                lambda universe_path=None: ['AAA', 'SPY'])
            try:
                got = b47.repair_missing(
                    cache, fetch_stock_bars=lambda syms: {})
            finally:
                b47.universe_symbols = orig
            self.assertEqual(got, [])

    def test_raises_when_unrepairable(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            cache = self._write_cache(td, {'AAA': []})
            orig = b47.universe_symbols
            b47.universe_symbols = (
                lambda universe_path=None: ['AAA', 'DOW', 'SPY'])
            try:
                with self.assertRaises(RuntimeError):
                    b47.repair_missing(
                        cache, fetch_stock_bars=lambda syms: {})
            finally:
                b47.universe_symbols = orig


class TestCacheStats(unittest.TestCase):
    def test_counts_symbols_dates_rows(self):
        cache = {'symbols': {
            'AAA': [['2020-07-27', 1, 1, 1, 1, 10],
                    ['2020-07-28', 1, 1, 1, 1, 10]],
            'BBB': [['2021-01-04', 2, 2, 2, 2, 20]],
            'EMPTY': [],
        }}
        n, first, last, rows = b47.cache_stats(cache)
        self.assertEqual(n, 3)
        self.assertEqual(first, '2020-07-27')
        self.assertEqual(last, '2021-01-04')
        self.assertEqual(rows, 3)


class TestSummaryRow(unittest.TestCase):
    def test_formats_pf_and_drawdown(self):
        # summarize() returns 'pf' (not 'profit_factor') and max_dd as
        # a signed fraction — the row must show pf as-is and the
        # drawdown scaled to percent.
        s = {'end_val': 2613.04, 'realized': 613.91, 'pf': 1.08,
             'max_dd': -0.2793, 'n_buys': 1078, 'win_rate': 0.509}
        row = b47.summary_row('D1', s)
        self.assertIn('| D1 | $2613.04 | $+613.91 | 1.08 | -27.93% | '
                      '1078 | 50.9% |', row)


class TestByYearLines(unittest.TestCase):
    def test_groups_closed_by_exit_year(self):
        res = {'closed': [
            {'exit_date': '2020-09-01', 'realized': 10.0},
            {'exit_date': '2020-11-01', 'realized': -4.0},
            {'exit_date': '2024-02-01', 'realized': 100.0},
        ]}
        lines = b47.by_year_lines(res)
        self.assertIn('| 2020 | 2 | $+6.00 |', lines)
        self.assertIn('| 2024 | 1 | $+100.00 |', lines)


class TestConstants(unittest.TestCase):
    def test_alpaca_floor_window(self):
        # Fetch starts Jan 1 (warm-up) so the sim can open at the
        # verified floor, Jan 4 2016 (corrected Dec 8 — the Dec 7
        # 'Jul 27 2020' floor was wrong).
        self.assertEqual(b47.FETCH_START, '2016-01-01T00:00:00Z')
        self.assertEqual(b47.FULL_START, '2016-01-04')
        self.assertEqual(b47.FULL_END, '2026-12-04')

    def test_cache_filenames_are_2016(self):
        for path in (b47.RAW_CACHE, b47.ADJ_CACHE, b47.MANIFEST,
                     b47.DETECTED):
            self.assertIn('2016_2026', os.path.basename(path),
                          path)
        self.assertNotEqual(b47.RAW_CACHE, b47.ADJ_CACHE)
        self.assertEqual(os.path.basename(b47.REPORT),
                         'backtest-issue47-dataset.md')

    def test_published_reproduction_targets(self):
        # Must match the numbers asserted in backtest_issue28.py.
        self.assertEqual(b47.D1_END, 2613.04)
        self.assertEqual(b47.D1_REALIZED, 613.91)
        self.assertEqual(b47.D1_BUYS, 1078)
        self.assertEqual(b47.VA_END, 3298.14)
        self.assertEqual(b47.VA_REALIZED, 1322.04)
        self.assertEqual(b47.VA_BUYS, 1029)
        self.assertEqual(b47.SLICE_START, '2024-01-01')
        self.assertEqual(b47.SLICE_END, '2026-12-04')


if __name__ == '__main__':
    unittest.main()
