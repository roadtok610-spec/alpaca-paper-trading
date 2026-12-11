#!/usr/bin/env python3
"""Unit tests for fetch_tiingo.py (Tiingo pre-2016 bars, normalized to
the Alpaca cache format).

Offline: the Tiingo HTTP call is replaced by a fake opener returning
canned rows, so no token and no network are needed.

The split fixture models AAPL's 4:1 split on 2020-08-31: raw bars before
the split trade near $500, the split-date open is $125 (ratio 0.25),
and Tiingo reports splitFactor 0.25 on the split date. The adjusted
bars before the split must have prices x0.25 and volume x4; the split
date's own bar is unchanged. This encodes the assumption that Tiingo's
splitFactor IS the split ratio r (see adjust_bars_for_splits); the live
overlap check in verify_overlap() confirms it against Alpaca's
adjusted cache.

Run: python3 -m unittest tests.test_fetch_tiingo -v
"""
import datetime
import io
import json
import os
import re
import sys
import tempfile
import unittest
import urllib.error
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import adjust_splits  # noqa: E402
import fetch_tiingo as ft  # noqa: E402


def tiingo_row(date, o, h, l, c, v, split_factor=1.0, div_cash=0.0):
    """One Tiingo EOD row. adj* fields are split+dividend adjusted
    (deliberately different from the raw fields where a split applies,
    so a test that accidentally used them would fail)."""
    return {'date': date + 'T00:00:00.000Z', 'open': o, 'high': h,
            'low': l, 'close': c, 'volume': v,
            'adjOpen': o, 'adjHigh': h, 'adjLow': l, 'adjClose': c,
            'adjVolume': v, 'divCash': div_cash,
            'splitFactor': split_factor}


def split_fixture():
    """5 trading days around a 4:1 split on 2020-08-31. Pre-split closes
    ~$500; the split-date open is $125 (ratio 0.25)."""
    return [
        tiingo_row('2020-08-27', 498.0, 502.0, 497.0, 500.0, 1000),
        tiingo_row('2020-08-28', 500.0, 505.0, 499.0, 503.0, 1100),
        tiingo_row('2020-08-31', 125.0, 127.0, 124.0, 126.0, 4400,
                   split_factor=0.25),
        tiingo_row('2020-09-01', 126.0, 128.0, 125.0, 127.0, 1200),
        tiingo_row('2020-09-02', 127.0, 129.0, 126.0, 128.0, 1300),
    ]


class FakeResponse:
    """Minimal urlopen stand-in: `with opener(req) as r: json.load(r)`."""

    def __init__(self, payload):
        self._buf = io.BytesIO(json.dumps(payload).encode())

    def __enter__(self):
        return self._buf

    def __exit__(self, *exc):
        return False


def fake_opener(rows):
    def opener(req, timeout=None):
        return FakeResponse(rows)
    return opener


class TestNormalize(unittest.TestCase):
    def test_raw_bars_use_raw_fields_and_yyyymmdd_dates(self):
        rows = split_fixture()
        bars = ft.tiingo_rows_to_alpaca_bars(rows)
        self.assertEqual(bars[0], ['2020-08-27', 498.0, 502.0, 497.0,
                                   500.0, 1000])
        self.assertEqual(bars[2], ['2020-08-31', 125.0, 127.0, 124.0,
                                   126.0, 4400])
        # Dates are plain YYYY-MM-DD (the Alpaca cache format), not the
        # Tiingo ISO timestamp.
        self.assertTrue(all(len(b[0]) == 10 for b in bars))

    def test_split_adjustment_matches_hand_computation(self):
        adj = ft.adjust_bars_for_splits(split_fixture())
        # Pre-split bars: prices x0.25, volume x4.
        self.assertEqual(adj[0], ['2020-08-27', 124.5, 125.5, 124.25,
                                  125.0, 4000])
        self.assertEqual(adj[1], ['2020-08-28', 125.0, 126.25, 124.75,
                                  125.75, 4400])
        # The split date's own bar and later bars are unchanged.
        self.assertEqual(adj[2], ['2020-08-31', 125.0, 127.0, 124.0,
                                  126.0, 4400])
        self.assertEqual(adj[3], ['2020-09-01', 126.0, 128.0, 125.0,
                                  127.0, 1200])

    def test_no_splits_returns_raw_unchanged(self):
        rows = [tiingo_row('2020-01-02', 100.0, 101.0, 99.0, 100.5,
                           500)]
        self.assertEqual(ft.adjust_bars_for_splits(rows),
                         [['2020-01-02', 100.0, 101.0, 99.0, 100.5,
                           500]])

    def test_split_adjustment_matches_adjust_splits(self):
        """The Tiingo splitFactor method must agree exactly with
        adjust_splits.py's gap-detection method on the same raw bars.
        This is the cross-check that the two adjustment paths are the
        same method, not two different ones."""
        rows = split_fixture()
        raw_bars = ft.tiingo_rows_to_alpaca_bars(rows)
        mine = ft.adjust_bars_for_splits(rows)
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, 'raw.json')
            dst = os.path.join(d, 'adj.json')
            det = os.path.join(d, 'detected.json')
            man = os.path.join(d, 'manifest.json')
            with open(src, 'w') as f:
                json.dump({'feed': 'test', 'fetched_at': 'x',
                           'symbols': {'TEST': raw_bars}}, f)
            splits, gaps, _ = adjust_splits.adjust(
                src=src, dst=dst, detected=det, manifest_path=man)
            self.assertEqual(len(splits), 1)
            self.assertAlmostEqual(splits[0][2], 0.25, places=6)
            with open(dst) as f:
                theirs = json.load(f)['symbols']['TEST']
        self.assertEqual(len(mine), len(theirs))
        for m, t in zip(mine, theirs):
            self.assertEqual(m[0], t[0])
            for a, b in zip(m[1:], t[1:]):
                self.assertAlmostEqual(a, b, places=6)


class TestFetch(unittest.TestCase):
    def test_fetch_symbol_returns_raw_and_adjusted(self):
        rows = split_fixture()
        raw, adj = ft.fetch_symbol('fake-token', 'TEST',
                                   opener=fake_opener(rows))
        self.assertEqual(len(raw), 5)
        self.assertEqual(raw[0][4], 500.0)   # raw close, unadjusted
        self.assertEqual(adj[0][4], 125.0)   # split-adjusted close

    def test_http_error_becomes_runtime_error(self):
        def opener(req, timeout=None):
            raise urllib.error.HTTPError(req.full_url, 401, 'Unauthorized',
                                         {}, None)
        with self.assertRaises(RuntimeError):
            ft.fetch_tiingo_bars('bad-token', 'TEST', '2020-01-01',
                                 '2020-01-31', opener=opener)

    def test_seconds_to_wait(self):
        self.assertEqual(ft.seconds_to_wait(None, 1000.0), 0.0)
        self.assertAlmostEqual(
            ft.seconds_to_wait(100.0, 110.0), 65.0)
        self.assertEqual(ft.seconds_to_wait(100.0, 200.0), 0.0)

    def test_read_tiingo_token(self):
        with tempfile.NamedTemporaryFile('w', delete=False) as f:
            f.write('Alpaca keys.\nKey: AAA\nSecret: BBB\n\n'
                    'Tiingo API (free Starter)\nToken: tiingo-token-xyz\n')
            path = f.name
        try:
            self.assertEqual(ft.read_tiingo_token(path),
                             'tiingo-token-xyz')
        finally:
            os.unlink(path)
        with tempfile.NamedTemporaryFile('w', delete=False) as f:
            f.write('no token here\n')
            path = f.name
        try:
            with self.assertRaises(RuntimeError):
                ft.read_tiingo_token(path)
        finally:
            os.unlink(path)


class TestBatch(unittest.TestCase):
    def test_symbols_to_fetch_skips_done_and_crypto(self):
        with tempfile.NamedTemporaryFile('w', delete=False) as f:
            f.write('AAPL\nMSFT\nBTC/USD\nSPY\n')
            path = f.name
        try:
            progress = {'month': '2026-12', 'done': ['AAPL'],
                        'failed': {}}
            self.assertEqual(ft.symbols_to_fetch(path, progress),
                             ['MSFT', 'SPY'])
        finally:
            os.unlink(path)

    def test_fetch_batch_stops_at_monthly_cap(self):
        """A progress file already holding 500 done symbols this month
        must fetch nothing (the 500 symbols/month cap)."""
        with tempfile.TemporaryDirectory() as d:
            uni = os.path.join(d, 'universe.txt')
            with open(uni, 'w') as f:
                f.write('AAPL\nMSFT\n')
            prog = os.path.join(d, 'progress.json')
            month = datetime.date.today().strftime('%Y-%m')
            with open(prog, 'w') as f:
                json.dump({'month': month,
                           'done': ['SYM%03d' % i for i in range(500)],
                           'failed': {}}, f)
            fetched, capped = ft.fetch_batch(
                'fake-token', limit=40, progress_path=prog,
                universe_path=uni,
                raw_cache=os.path.join(d, 'raw.json'),
                adj_cache=os.path.join(d, 'adj.json'),
                opener=fake_opener(split_fixture()))
            self.assertEqual(fetched, 0)
            self.assertTrue(capped)

    def test_fetch_batch_writes_cache_files(self):
        with tempfile.TemporaryDirectory() as d:
            uni = os.path.join(d, 'universe.txt')
            with open(uni, 'w') as f:
                f.write('TEST\n')
            prog = os.path.join(d, 'progress.json')
            raw_p = os.path.join(d, 'raw.json')
            adj_p = os.path.join(d, 'adj.json')
            fetched, capped = ft.fetch_batch(
                'fake-token', limit=40, progress_path=prog,
                universe_path=uni, raw_cache=raw_p, adj_cache=adj_p,
                opener=fake_opener(split_fixture()))
            self.assertEqual(fetched, 1)
            self.assertFalse(capped)
            with open(raw_p) as f:
                raw = json.load(f)
            with open(adj_p) as f:
                adj = json.load(f)
            self.assertEqual(raw['symbols']['TEST'][0][4], 500.0)
            self.assertEqual(adj['symbols']['TEST'][0][4], 125.0)
            self.assertEqual(raw['feed'], 'tiingo')
            with open(prog) as f:
                self.assertIn('TEST', json.load(f)['done'])


class TestWindow(unittest.TestCase):
    def test_pre2016_window(self):
        # Issue #64: Tiingo is pre-2016 only now that the Alpaca floor
        # is 2016-01-04 (corrected Dec 8); Phase 2 must not duplicate
        # Alpaca's 2016-2020 slice.
        self.assertEqual(ft.START_DATE, '2010-01-01')
        self.assertEqual(ft.END_DATE, '2015-12-31')
        self.assertEqual(ft.OVERLAP_START, '2016-01-04')
        self.assertIn('2010_2015', ft.RAW_CACHE)
        self.assertIn('2010_2015', ft.ADJ_CACHE)


class TestDocstringFlags(unittest.TestCase):
    def test_usage_flags_all_exist_in_parser(self):
        # Issue #71: the docstring documented --merge, which argparse
        # rejected — the documented CLI and the real CLI had drifted
        # apart. Every --flag in the Usage section must be a
        # registered argument, so this cannot happen again.
        usage = ft.__doc__.split('Usage:')[1]
        documented = set(re.findall(r'--([a-z][a-z0-9-]*)', usage))
        parser = ft.build_parser()
        registered = set()
        for action in parser._actions:
            for opt in action.option_strings:
                if opt.startswith('--'):
                    registered.add(opt[2:])
        registered.discard('help')
        self.assertEqual(documented, registered)


class TestMain(unittest.TestCase):
    def test_bare_invocation_needs_no_token(self):
        # Issue #64: a bare `python3 fetch_tiingo.py` used to raise
        # when no token was configured, instead of printing help.
        with mock.patch.object(
                ft, 'read_tiingo_token',
                side_effect=AssertionError('must not read token')):
            with mock.patch.object(sys, 'argv', ['fetch_tiingo.py']):
                self.assertEqual(ft.main(), 2)


if __name__ == '__main__':
    unittest.main(verbosity=2)
