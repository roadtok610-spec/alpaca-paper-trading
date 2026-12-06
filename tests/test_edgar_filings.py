#!/usr/bin/env python3
"""Offline tests for edgar_filings.py and its gate wiring (issue #9).

No network, no orders. The SEC calls are stubbed with unittest.mock;
the gate test pre-populates the news cache so no Alpaca call is made.
Run: python3 tests/test_edgar_filings.py  (or pytest tests/)
"""
import datetime
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import edgar_filings as ef
import backtest_walkforward_news as wf

# A submissions payload shaped like the real data.sec.gov response for
# SNAP (CIK 1564408), trimmed to a handful of rows. Real 8-K dates:
# 2026-11-04 is SNAP's Q3-2026 earnings 8-K; 2024-02-08 is a 2024 8-K.
SUBMISSIONS_FIXTURE = {
    'name': 'Snap Inc',
    'filings': {'recent': {
        'form': ['8-K', '10-Q', '8-K', '8-K/A', '8-K', '4'],
        'filingDate': ['2026-11-04', '2026-11-04', '2026-10-29',
                       '2026-10-15', '2024-02-08', '2024-02-08'],
        'accessionNumber': ['acc-1', 'acc-2', 'acc-3', 'acc-4', 'acc-5',
                            'acc-6'],
        'primaryDocument': ['snap-8k.htm', 'snap-10q.htm', 'snap-8k2.htm',
                            'snap-8ka.htm', 'snap-8k-2024.htm',
                            'form4.xml'],
    }},
}

TICKERS_FIXTURE = {
    '0': {'cik_str': 320193, 'ticker': 'AAPL', 'title': 'Apple Inc.'},
    '1': {'cik_str': 1564408, 'ticker': 'SNAP', 'title': 'Snap Inc'},
    '2': {'cik_str': 1067983, 'ticker': 'BRK/B', 'title':
          'BERKSHIRE HATHAWAY INC'},
    '3': {'cik_str': 14693, 'ticker': 'BF-B', 'title':
          'BROWN FORMAN CORP'},
}


def _fake_urlopen(payload):
    """urlopen stub returning `payload` as a JSON body."""
    resp = mock.MagicMock()
    resp.__enter__.return_value = resp
    resp.__exit__.return_value = False
    resp.read.return_value = json.dumps(payload).encode()
    return resp


class TestNormalizeAndResolve(unittest.TestCase):
    def test_crypto_has_no_cik(self):
        self.assertIsNone(ef.normalize_ticker('BTC/USD'))
        self.assertIsNone(ef.normalize_ticker('ETH/USD'))

    def test_class_share_slash(self):
        self.assertEqual(ef.normalize_ticker('BRK.B'), 'BRK/B')
        self.assertEqual(ef.normalize_ticker('BF.B'), 'BF/B')

    def test_resolve_cik(self):
        cache = {}
        with mock.patch.object(ef, '_get_json',
                               return_value=TICKERS_FIXTURE):
            self.assertEqual(ef.resolve_cik('SNAP', cache), 1564408)
            self.assertEqual(ef.resolve_cik('AAPL', cache), 320193)
            self.assertEqual(ef.resolve_cik('BRK.B', cache), 1067983)
            # Brown-Forman is 'BF-B' (hyphen) in the SEC map, not 'BF/B'.
            self.assertEqual(ef.resolve_cik('BF.B', cache), 14693)
            # Unknown ticker / ETF: no CIK, no crash.
            self.assertIsNone(ef.resolve_cik('ARKK', cache))
            self.assertIsNone(ef.resolve_cik('BTC/USD', cache))

    def test_cik_overrides(self):
        # WBD / PSKY are absent from company_tickers.json; the override
        # is used without touching the network.
        cache = {}
        with mock.patch.object(ef, '_get_json') as get:
            self.assertEqual(ef.resolve_cik('WBD', cache), 1437107)
            self.assertEqual(ef.resolve_cik('PSKY', cache), 2041610)
            get.assert_not_called()

    def test_tickers_cached_a_week(self):
        cache = {}
        with mock.patch.object(ef, '_get_json',
                               return_value=TICKERS_FIXTURE) as get:
            ef.fetch_tickers(cache)
            ef.fetch_tickers(cache)
            self.assertEqual(get.call_count, 1)


class TestFetchFilings(unittest.TestCase):
    def _cache_with_tickers(self):
        cache = {'_tickers': {'SNAP': 1564408, 'AAPL': 320193},
                 '_tickers_fetched_at': datetime.datetime.now(
                     datetime.timezone.utc).isoformat()}
        return cache

    def test_only_8k_kept_sorted(self):
        cache = self._cache_with_tickers()
        with mock.patch.object(ef, '_get_json',
                               return_value=SUBMISSIONS_FIXTURE):
            filings = ef.fetch_filings('SNAP', cache)
        # 10-Q, 8-K/A and Form 4 are excluded; the three 8-Ks remain,
        # sorted oldest-first.
        self.assertEqual([f['date'] for f in filings],
                         ['2024-02-08', '2026-10-29', '2026-11-04'])
        self.assertEqual(filings[-1]['accession'], 'acc-1')
        self.assertEqual(filings[-1]['doc'], 'snap-8k.htm')
        self.assertEqual(cache['SNAP']['cik'], 1564408)
        self.assertEqual(cache['SNAP']['name'], 'Snap Inc')

    def test_fetch_failure_returns_empty_and_caches(self):
        cache = self._cache_with_tickers()
        import urllib.error
        err = urllib.error.HTTPError('u', 404, 'x', {}, io.BytesIO(b''))
        with mock.patch.object(ef, '_get_json', side_effect=err):
            self.assertEqual(ef.fetch_filings('SNAP', cache), [])
        # The empty result is cached: no second network attempt.
        with mock.patch.object(ef, '_get_json') as get:
            self.assertEqual(ef.fetch_filings('SNAP', cache), [])
            get.assert_not_called()

    def test_no_cik_returns_empty_without_fetch(self):
        cache = self._cache_with_tickers()
        with mock.patch.object(ef, '_get_json') as get:
            self.assertEqual(ef.fetch_filings('ARKK', cache), [])
            get.assert_not_called()


class TestFreshFilings(unittest.TestCase):
    def _cache(self):
        return {'SNAP': {
            'cik': 1564408,
            'filings': [
                {'date': '2024-02-08', 'accession': 'a5',
                 'doc': 'snap-8k-2024.htm'},
                {'date': '2026-10-29', 'accession': 'a3',
                 'doc': 'snap-8k2.htm'},
                {'date': '2026-11-04', 'accession': 'a1',
                 'doc': 'snap-8k.htm'},
            ]}}

    def test_window_boundaries(self):
        cache = self._cache()
        # Decision close Wed 2026-11-04 21:00 UTC; 48h window starts
        # Mon 2026-11-02 21:00 UTC. At date granularity the window is
        # [2026-11-02, 2026-11-04]: the Nov 4 filing is fresh, Oct 29
        # and Feb 2024 are not.
        close = datetime.datetime(2026, 11, 4, 21, 0,
                                  tzinfo=datetime.timezone.utc)
        start = close - datetime.timedelta(hours=48)
        fresh = ef.fresh_filings('SNAP', start, close, cache)
        self.assertEqual([f['date'] for f in fresh], ['2026-11-04'])

    def test_day_before_counts(self):
        cache = self._cache()
        close = datetime.datetime(2026, 10, 30, 21, 0,
                                  tzinfo=datetime.timezone.utc)
        start = close - datetime.timedelta(hours=48)
        fresh = ef.fresh_filings('SNAP', start, close, cache)
        self.assertEqual([f['date'] for f in fresh], ['2026-10-29'])

    def test_nothing_fresh_in_2024_gap(self):
        # A decision day in mid-2024 with no filing within 48h: the
        # supplementary source correctly finds nothing (it is a real
        # absence, not a feed hole).
        cache = self._cache()
        close = datetime.datetime(2024, 6, 3, 21, 0,
                                  tzinfo=datetime.timezone.utc)
        start = close - datetime.timedelta(hours=48)
        self.assertEqual(ef.fresh_filings('SNAP', start, close, cache), [])


class TestCacheRoundTrip(unittest.TestCase):
    def test_save_load(self):
        cache = {'SNAP': {'cik': 1564408, 'filings': [
            {'date': '2026-11-04', 'accession': 'a1',
             'doc': 'snap-8k.htm'}]}}
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, 'edgar_filings_cache.json')
            with mock.patch.object(ef, 'EDGAR_CACHE', path):
                ef.save_cache(cache)
                self.assertEqual(ef.load_cache(), cache)


class TestGateWiring(unittest.TestCase):
    """gate_check with an EDGAR cache: a fresh 8-K passes a candidate
    whose Alpaca news is stale, and nothing passes when both are stale.
    The news cache is pre-populated so no Alpaca call happens."""

    def test_edgar_symbol_count_excludes_bookkeeping(self):
        # The _tickers map and its timestamp are bookkeeping, not
        # submissions fetches: a cold cache that fetched 2 symbols
        # counts 2, not 4. (Caught in review: the first version counted
        # len(cache) and reported 242 fetches for 240 symbols.)
        cache = {'_tickers': {'SNAP': 1564408},
                 '_tickers_fetched_at': '2026-12-06T00:00:00+00:00',
                 'SNAP': {'cik': 1564408, 'filings': []},
                 'AAPL': {'cik': 320193, 'filings': []}}
        self.assertEqual(wf._edgar_symbol_count(cache), 2)

    def test_edgar_passes_when_news_stale(self):
        news_cache = {'2026-11-04|SNAP': [
            {'symbols': ['SNAP'], 'headline': 'old',
             'created_at': '2026-08-03T22:02:12Z'}]}
        edgar_cache = {'SNAP': {'cik': 1564408, 'filings': [
            {'date': '2026-11-04', 'accession': 'a1',
             'doc': 'snap-8k.htm'}]}}
        out = wf.gate_check(['SNAP'], '2026-11-04', news_cache,
                            edgar_cache=edgar_cache)
        self.assertTrue(out['SNAP']['pass'])
        self.assertFalse(out['SNAP']['news_pass'])
        self.assertTrue(out['SNAP']['edgar_pass'])
        self.assertEqual(out['SNAP']['n_edgar'], 1)

    def test_both_stale_vetoes(self):
        news_cache = {'2026-11-04|SNAP': [
            {'symbols': ['SNAP'], 'headline': 'old',
             'created_at': '2026-08-03T22:02:12Z'}]}
        edgar_cache = {'SNAP': {'cik': 1564408, 'filings': [
            {'date': '2024-02-08', 'accession': 'a5',
             'doc': 'snap-8k-2024.htm'}]}}
        out = wf.gate_check(['SNAP'], '2026-11-04', news_cache,
                            edgar_cache=edgar_cache)
        self.assertFalse(out['SNAP']['pass'])
        self.assertFalse(out['SNAP']['news_pass'])
        self.assertFalse(out['SNAP']['edgar_pass'])

    def test_news_pass_unchanged_without_edgar(self):
        news_cache = {'2026-11-04|SNAP': [
            {'symbols': ['SNAP'], 'headline': 'fresh',
             'created_at': '2026-11-04T15:00:00Z'}]}
        out = wf.gate_check(['SNAP'], '2026-11-04', news_cache)
        self.assertTrue(out['SNAP']['pass'])
        self.assertTrue(out['SNAP']['news_pass'])
        self.assertFalse(out['SNAP']['edgar_pass'])
        self.assertEqual(out['SNAP']['n_edgar'], 0)


if __name__ == '__main__':
    unittest.main(verbosity=2)
