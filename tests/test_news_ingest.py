"""Tests for news_ingest.py (issue #90): live news ingestion pipeline.

Offline: the Alpaca News fetch and the EDGAR cache are injected, so no
test touches the network or ~/TOOLS.md. The store/digest live in a temp
dir per test.

Red/green (issue #58 convention): this file was run before news_ingest.py
existed — it failed at import (ModuleNotFoundError), which is the red
run for a new module. The coverage checks against the live feed (Dec 9
META ruling, Dec 1 Wells Fargo SNAP note) cannot run offline; they were
done as a live verification run and the outcome is recorded in DATA.md.
"""
import datetime
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import news_ingest  # noqa: E402

NOW = datetime.datetime(2026, 12, 9, 21, 0, 0,
                        tzinfo=datetime.timezone.utc)


def _iso(dt):
    return dt.strftime('%Y-%m-%dT%H:%M:%SZ')


def article(aid, sym, headline, age_h, source='reuters',
            summary='Summary text.', url=None):
    """One Alpaca News article dict, published age_h hours before NOW."""
    return {
        'id': aid,
        'headline': headline,
        'summary': summary,
        'url': url or f'https://example.com/{aid}',
        'source': source,
        'created_at': _iso(NOW - datetime.timedelta(hours=age_h)),
        'symbols': [sym],
    }


class IngestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = os.path.join(self.tmp.name, 'news_store.json')
        self.digest = os.path.join(self.tmp.name, 'news_digest.md')
        self.fetched = []  # (symbols, start, end) per fake fetch call

    def tearDown(self):
        self.tmp.cleanup()

    def fake_fetcher(self, articles):
        def fetch(symbols, start, end):
            self.fetched.append((list(symbols), start, end))
            return list(articles), 1
        return fetch

    def run_ingest(self, symbols, fetcher, edgar_cache=None,
                   edgar_fetcher=None, **kw):
        return news_ingest.ingest(
            symbols, store_path=self.store, digest_path=self.digest,
            now=NOW, news_fetcher=fetcher,
            edgar_cache={} if edgar_cache is None else edgar_cache,
            edgar_fetcher=(lambda *a: []) if edgar_fetcher is None
            else edgar_fetcher, **kw)

    def read_digest(self):
        with open(self.digest) as f:
            return f.read()

    def read_store(self):
        with open(self.store) as f:
            return json.load(f)

    def test_digest_lists_fresh_items_with_published_timestamps(self):
        arts = [
            article(1, 'META', 'EU court backs ad curbs in Meta case', 2),
            article(2, 'META', 'Meta launches Muse in Europe', 30),
            article(3, 'META', 'Old Meta headline', 72),
        ]
        stats = self.run_ingest(['META'], self.fake_fetcher(arts))
        text = self.read_digest()
        self.assertIn('EU court backs ad curbs in Meta case', text)
        self.assertIn('Meta launches Muse in Europe', text)
        self.assertNotIn('Old Meta headline', text)
        # Published timestamps and ages are on the digest, so a reader
        # can tell fresh from stale without re-fetching.
        self.assertIn('2026-12-09T19:00:00Z', text)  # 2h before NOW
        self.assertIn('2026-12-08T15:00:00Z', text)  # 30h before NOW
        self.assertIn('2.0h ago', text)
        self.assertIn('30.0h ago', text)
        self.assertEqual(stats['fresh_items'], 2)
        self.assertEqual(stats['new_items'], 3)

    def test_dedup_across_runs(self):
        arts = [article(1, 'META', 'EU court backs ad curbs', 2)]
        fetch = self.fake_fetcher(arts)
        self.run_ingest(['META'], fetch)
        stats = self.run_ingest(['META'], fetch)
        store = self.read_store()
        self.assertEqual(len(store['items']), 1)
        self.assertEqual(stats['new_items'], 0)
        self.assertEqual(stats['fresh_items'], 1)

    def test_edgar_filing_appears_when_news_empty(self):
        edgar = {'SNAP': {
            'cik': 1564408,
            'fetched_at': _iso(NOW),
            'filings': [{'date': '2026-12-08',
                         'accession': '0001564408-26-000001',
                         'doc': 'snap-8k.htm'}]}}
        stats = self.run_ingest(['SNAP'], self.fake_fetcher([]),
                                edgar_cache=edgar,
                                edgar_fetcher=news_ingest.edgar_filings
                                .fresh_filings)
        text = self.read_digest()
        self.assertIn('8-K', text)
        self.assertIn('2026-12-08', text)
        self.assertIn('sec.gov/Archives/edgar/data/1564408/'
                      '000156440826000001/snap-8k.htm', text)
        self.assertNotIn('No fresh items', text)
        self.assertEqual(stats['fresh_filings'], 1)

    def test_crypto_skips_edgar(self):
        asked = []

        def edgar_spy(sym, start, close, cache):
            asked.append(sym)
            return []

        arts = [article(9, 'BTC/USD', 'Bitcoin bounces', 3)]
        self.run_ingest(['BTC/USD'], self.fake_fetcher(arts),
                        edgar_fetcher=edgar_spy)
        self.assertEqual(asked, [])
        self.assertIn('Bitcoin bounces', self.read_digest())

    def test_store_round_trip_and_prune(self):
        arts = [article(1, 'META', 'Fresh headline', 2)]
        self.run_ingest(['META'], self.fake_fetcher(arts))
        store = self.read_store()
        # An 8-day-old item sneaks into the store (e.g. a backfill);
        # the next ingest prunes anything older than 7 days.
        store['items']['news:old'] = {
            'id': 'news:old', 'kind': 'news', 'headline': 'Ancient',
            'summary': '', 'url': 'https://example.com/old',
            'source': 'reuters',
            'published_at': _iso(NOW - datetime.timedelta(days=8)),
            'symbols': ['META'], 'fetched_at': _iso(NOW)}
        with open(self.store, 'w') as f:
            json.dump(store, f)
        self.run_ingest(['META'], self.fake_fetcher([]))
        store = self.read_store()
        self.assertNotIn('news:old', store['items'])
        self.assertIn('news:1', store['items'])

    def test_digest_only_regenerates_without_fetching(self):
        arts = [article(1, 'META', 'EU court backs ad curbs', 2)]
        self.run_ingest(['META'], self.fake_fetcher(arts))

        def boom(symbols, start, end):
            raise AssertionError('fetcher must not be called in '
                                 'digest-only mode')

        stats = self.run_ingest(['META'], boom, digest_only=True)
        self.assertEqual(stats['api_calls'], 0)
        text = self.read_digest()
        self.assertIn('EU court backs ad curbs', text)
        # Issue #95: a regenerated digest must not read as a fresh
        # check that found nothing — the header labels the mode and
        # the zero-count lines say "not checked", not "checked: 0".
        self.assertIn('Regenerated from store — no fetch this run',
                      text)
        self.assertIn('News API calls: 0 (not checked this run)',
                      text)
        self.assertIn('EDGAR 8-K: not checked this run', text)
        self.assertNotIn('EDGAR 8-K: 0 symbols checked', text)

    def test_normal_digest_has_no_regenerated_label(self):
        self.run_ingest(['META'], self.fake_fetcher([]))
        text = self.read_digest()
        self.assertNotIn('Regenerated from store', text)
        self.assertIn('EDGAR 8-K: 1 symbols checked', text)

    def test_empty_result_writes_coverage_lines(self):
        self.run_ingest(['META', 'DLTR'], self.fake_fetcher([]))
        text = self.read_digest()
        self.assertIn('## META', text)
        self.assertIn('## DLTR', text)
        # A symbol with no fresh items says so explicitly — the reader
        # must be able to tell "checked, nothing fresh" from "not
        # checked".
        self.assertEqual(text.count('No fresh items in the last 48 hours'), 2)

    def test_holdings_from_state(self):
        state_path = os.path.join(self.tmp.name, 'state.json')
        with open(state_path, 'w') as f:
            json.dump({'cash': 959.68, 'positions': {
                'BIIB': {'qty': 0.874}, 'META': {'qty': 0.377}}}, f)
        self.assertEqual(news_ingest.holdings_from_state(state_path),
                         ['BIIB', 'META'])
        self.assertEqual(news_ingest.holdings_from_state(
            os.path.join(self.tmp.name, 'missing.json')), [])

    def test_window_override_uses_given_start_end(self):
        arts = [article(1, 'SNAP', 'Wells Fargo note?', 2)]
        start = NOW - datetime.timedelta(days=9)
        end = NOW - datetime.timedelta(days=8)
        self.run_ingest(['SNAP'], self.fake_fetcher(arts),
                        start=start, end=end)
        # The fetcher was asked for the override window, not last-48h.
        _syms, got_start, got_end = self.fetched[0]
        self.assertEqual(got_start, start)
        self.assertEqual(got_end, end)
        # The 2h-old article is outside the Dec 1 window, so the
        # digest reports no fresh items for it.
        self.assertIn('No fresh items', self.read_digest())


class GradesCase(unittest.TestCase):
    """FMP grades as the second (analyst-action) source (issue #91)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = os.path.join(self.tmp.name, 'news_store.json')
        self.digest = os.path.join(self.tmp.name, 'news_digest.md')

    def tearDown(self):
        self.tmp.cleanup()

    def run_ingest(self, symbols, arts=None, grades=None,
                   grades_fetcher=None, now=NOW, **kw):
        def news_fetch(symbols, start, end):
            return list(arts or []), 1

        if grades_fetcher is None:
            def grades_fetch(symbols, start, end):
                return list(grades or []), 1
        else:
            grades_fetch = grades_fetcher

        return news_ingest.ingest(
            symbols, store_path=self.store, digest_path=self.digest,
            now=now, news_fetcher=news_fetch,
            edgar_cache={}, edgar_fetcher=lambda *a: [],
            grades_fetcher=grades_fetch, **kw)

    def read_digest(self):
        with open(self.digest) as f:
            return f.read()

    def read_store(self):
        with open(self.store) as f:
            return json.load(f)

    def test_grades_land_in_store_and_digest_as_analyst_items(self):
        recs = [{'symbol': 'SNAP', 'date': '2026-12-01',
                 'gradingCompany': 'Wells Fargo',
                 'previousGrade': 'Equal Weight',
                 'newGrade': 'Equal Weight'}]
        # The Dec 2 07:04 PT run (15:04 UTC) — the actual decision
        # time of the SNAP buy. The Dec 1 grade is inside the 48h
        # window (fresh_grades counts it) and inside the 7-day store
        # prune; the calendar rule still marks it STALE.
        dec2 = datetime.datetime(2026, 12, 2, 15, 4, 0,
                                 tzinfo=datetime.timezone.utc)
        stats = self.run_ingest(['SNAP'], grades=recs, now=dec2)
        store = self.read_store()
        self.assertIn('fmp:SNAP:2026-12-01:Wells Fargo',
                      store['items'])
        got = store['items']['fmp:SNAP:2026-12-01:Wells Fargo']
        self.assertEqual(got['kind'], 'analyst')
        self.assertTrue(got['analyst_action'])
        text = self.read_digest()
        self.assertIn('[analyst]', text)
        self.assertIn('Wells Fargo', text)
        self.assertEqual(stats['fresh_grades'], 1)
        self.assertEqual(stats['fmp_status'], 'ok')
        # And the ranked section marks the day-old grade STALE — the
        # veto the Dec 2 run lacked.
        ranked = text.split('## Freshest catalysts (ranked)')[1]
        self.assertIn('STALE', ranked)

    def test_digest_ranks_freshest_catalyst_first(self):
        arts = [
            article(1, 'STALE', 'Yesterday headline', 30),
            article(2, 'FRESH', 'An hour ago', 1),
        ]
        self.run_ingest(['STALE', 'FRESH'], arts=arts)
        text = self.read_digest()
        self.assertIn('## Freshest catalysts (ranked)', text)
        ranked = text.split('## Freshest catalysts (ranked)')[1]
        ranked = ranked.split('## ')[0]
        self.assertLess(ranked.index('FRESH'), ranked.index('STALE'))
        # The per-symbol sections follow the same order.
        self.assertLess(text.index('## FRESH —'),
                        text.index('## STALE —'))

    def test_no_key_degrades_gracefully(self):
        stats = news_ingest.ingest(
            ['META'], store_path=self.store, digest_path=self.digest,
            now=NOW, news_fetcher=lambda *a: ([], 0),
            edgar_cache={}, edgar_fetcher=lambda *a: [])
        text = self.read_digest()
        self.assertEqual(stats['fmp_status'], 'no-key')
        self.assertIn('FMP grades: no key', text)
        # The digest still renders without the second source.
        self.assertIn('## META', text)

    def test_grades_fetch_failure_degrades_gracefully(self):
        def boom(symbols, start, end):
            raise RuntimeError('FMP down')

        arts = [article(1, 'META', 'EU court ruling', 2)]
        stats = news_ingest.ingest(
            ['META'], store_path=self.store, digest_path=self.digest,
            now=NOW, news_fetcher=lambda *a: (list(arts), 1),
            edgar_cache={}, edgar_fetcher=lambda *a: [],
            grades_fetcher=boom)
        text = self.read_digest()
        self.assertEqual(stats['fmp_status'], 'failed')
        self.assertIn('EU court ruling', text)

    def test_skip_fmp_never_calls_the_fetcher(self):
        called = []

        def spy(symbols, start, end):
            called.append(symbols)
            return [], 0

        stats = self.run_ingest(['META'], grades_fetcher=spy,
                                skip_fmp=True)
        self.assertEqual(called, [])
        self.assertEqual(stats['fmp_status'], 'skipped')


class NewsReqCase(unittest.TestCase):
    """_news_req error paths (issue #96).

    Offline: trade.creds and urlopen are mocked, so no network and no
    ~/TOOLS.md. A DNS/connect failure raises URLError, which must take
    the same clean SystemExit path as an HTTP error (main() turns it
    into 'ERROR: news ingest failed' + exit 1) instead of escaping as
    an uncaught traceback.
    """

    URL = 'https://data.alpaca.markets/v1beta1/news?symbols=META'

    def call_req(self, side_effect):
        with mock.patch.object(news_ingest.trade, 'creds',
                               return_value=('k', 's', None)), \
                mock.patch.object(news_ingest.urllib.request,
                                  'urlopen', side_effect=side_effect):
            return news_ingest._news_req(self.URL)

    def test_url_error_exits_cleanly(self):
        err = urllib.error.URLError('Name or service not known')
        with self.assertRaises(SystemExit) as cm:
            self.call_req(err)
        msg = str(cm.exception)
        self.assertIn('news API', msg)
        self.assertIn('Name or service not known', msg)

    def test_http_error_still_exits_with_status_code(self):
        # HTTPError is a URLError subclass: the HTTP handler (status
        # code + body) must keep winning over the network handler.
        err = urllib.error.HTTPError(self.URL, 403, 'Forbidden', {},
                                     io.BytesIO(b'bad key'))
        with self.assertRaises(SystemExit) as cm:
            self.call_req(err)
        self.assertIn('403', str(cm.exception))
        self.assertIn('bad key', str(cm.exception))


class CryptoNewsSymbolsCase(unittest.TestCase):
    """Crypto symbols in the Alpaca News call (issue #97).

    Verified live Dec 12, 2026: the API accepts the slash form
    (BTC/USD) without error and a mixed equity+crypto query returns
    the same equity articles as equity-only, but it returns ZERO
    crypto articles over 180 days (BTC/USD, ETH/USD, BTCUSD, ETHUSD
    all 0, while META returned 476). Bare BTC/ETH are unrelated
    equities in the feed (Bluesky Digital Assets / Eurotech), so
    mapping BTC/USD -> BTC would import wrong-company news. The
    slash form therefore stays as-is, and the digest must say the
    feed carries no crypto news instead of letting a crypto holding
    read as silently checked-and-empty.
    """

    def test_fetch_passes_crypto_slash_form_through(self):
        urls = []

        def fake_req(url):
            urls.append(url)
            return {'news': [], 'next_page_token': None}

        start = NOW - datetime.timedelta(hours=48)
        with mock.patch.object(news_ingest, '_news_req', fake_req):
            articles, calls = news_ingest.fetch_news_live(
                ['META', 'BTC/USD'], start, NOW)
        self.assertEqual((articles, calls), ([], 1))
        self.assertEqual(len(urls), 1)
        # Sorted symbols, comma percent-encoded by quote(), slash
        # left as-is: the exact form verified live against the API.
        self.assertIn('symbols=BTC/USD%2CMETA', urls[0])
        self.assertNotIn('BTCUSD', urls[0].replace('BTC/USD', ''))

    def test_digest_flags_no_crypto_coverage(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = os.path.join(tmp.name, 'news_store.json')
        digest = os.path.join(tmp.name, 'news_digest.md')
        news_ingest.ingest(
            ['BTC/USD', 'META'], store_path=store,
            digest_path=digest, now=NOW,
            news_fetcher=lambda *a: ([], 1),
            edgar_cache={}, edgar_fetcher=lambda *a: [])
        with open(digest) as f:
            text = f.read()
        self.assertIn('no crypto coverage', text)
        self.assertIn('BTC/USD', text)

    def test_crypto_no_fresh_line_does_not_claim_sources_checked(self):
        # Issue #135: the per-symbol "no fresh items" line must not
        # claim news + 8-K + grades were checked for a slash symbol —
        # EDGAR skips slash symbols and FMP is equity-only, and the
        # Alpaca feed carries no crypto news, so nothing was checked.
        # The equity line keeps the checked wording.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = os.path.join(tmp.name, 'news_store.json')
        digest = os.path.join(tmp.name, 'news_digest.md')
        for kw in ({}, {'digest_only': True}):
            news_ingest.ingest(
                ['BTC/USD', 'META'], store_path=store,
                digest_path=digest, now=NOW,
                news_fetcher=lambda *a: ([], 1),
                edgar_cache={}, edgar_fetcher=lambda *a: [], **kw)
            with open(digest) as f:
                text = f.read()
            btc_section = text.split('## BTC/USD', 1)[1] \
                .split('\n## ', 1)[0]
            meta_section = text.split('## META', 1)[1] \
                .split('\n## ', 1)[0]
            self.assertIn('No fresh items', btc_section)
            # Issue #172: pin the whole coverage sentence, not only
            # 'no coverage' — the EDGAR/FMP/nothing-was-checked half
            # could drift or be deleted with the old pin green.
            self.assertIn(
                'no coverage for crypto symbols — the Alpaca feed '
                'carries none and EDGAR/FMP are equity-only, so '
                'nothing was checked', btc_section)
            self.assertNotIn('news + 8-K + grades checked',
                             btc_section)
            # Issue #172: the ranked line is qualified the same way.
            ranked = text.split('## Freshest catalysts (ranked)', 1)[1] \
                .split('\n## ', 1)[0]
            self.assertIn(
                'BTC/USD — no catalyst in store (no crypto '
                'coverage; nothing was checked)', ranked)
            self.assertIn('META — no catalyst', ranked)
            # Issue #221: the equity pin must not be prefix-only — if
            # the equity ranked line ever gains the crypto
            # qualification, that is the drift #172 exists to catch.
            self.assertNotIn('META — no catalyst in store', ranked)
            if not kw:
                self.assertIn('news + 8-K + grades checked',
                              meta_section)
            else:
                # Issue #172: pin the digest-only equity wording too.
                self.assertIn(
                    'from stored items; not re-checked this run',
                    meta_section)

    def test_digest_no_crypto_note_for_equity_only(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = os.path.join(tmp.name, 'news_store.json')
        digest = os.path.join(tmp.name, 'news_digest.md')
        news_ingest.ingest(
            ['META'], store_path=store, digest_path=digest, now=NOW,
            news_fetcher=lambda *a: ([], 1),
            edgar_cache={}, edgar_fetcher=lambda *a: [])
        with open(digest) as f:
            text = f.read()
        self.assertNotIn('no crypto coverage', text)


class CorruptStoreCase(unittest.TestCase):
    """Issue #98: a corrupt news_store.json must not kill every hourly
    ingest — load_store falls back to an empty store with a stderr
    warning, and the next save overwrites the bad file."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = os.path.join(self.tmp.name, 'news_store.json')

    def _write(self, text):
        with open(self.store, 'w') as f:
            f.write(text)

    def test_bad_json_falls_back_to_empty_store_with_warning(self):
        self._write('{not json')
        err = io.StringIO()
        with mock.patch.object(sys, 'stderr', err):
            store = news_ingest.load_store(self.store)
        self.assertEqual(store, {'meta': {}, 'items': {}})
        self.assertIn(self.store, err.getvalue())

    def test_wrong_shape_falls_back_to_empty_store(self):
        for text in ('[1, 2]', '"just a string"',
                     '{"items": [1, 2]}', '{"meta": 5, "items": {}}'):
            self._write(text)
            with mock.patch.object(sys, 'stderr', io.StringIO()):
                store = news_ingest.load_store(self.store)
            self.assertEqual(store, {'meta': {}, 'items': {}}, text)

    def test_missing_file_is_empty_store_no_warning(self):
        err = io.StringIO()
        with mock.patch.object(sys, 'stderr', err):
            store = news_ingest.load_store(self.store)
        self.assertEqual(store, {'meta': {}, 'items': {}})
        self.assertEqual(err.getvalue(), '')

    def test_valid_store_loads_unchanged(self):
        saved = {'meta': {'last_run': 'x'}, 'items': {'a': {'id': 'a'}}}
        self._write(json.dumps(saved))
        self.assertEqual(news_ingest.load_store(self.store), saved)

    def test_ingest_recovers_from_corrupt_store(self):
        self._write('\x00garbage')
        digest = os.path.join(self.tmp.name, 'news_digest.md')
        with mock.patch.object(sys, 'stderr', io.StringIO()):
            stats = news_ingest.ingest(
                ['META'], store_path=self.store, digest_path=digest,
                now=NOW,
                news_fetcher=lambda *a: (
                    [article('a1', 'META', 'Fresh headline', 1)], 1),
                edgar_cache={}, edgar_fetcher=lambda *a: [])
        self.assertEqual(stats['new_items'], 1)
        # The save overwrote the corrupt file with valid JSON.
        with open(self.store) as f:
            self.assertIn('news:a1', json.load(f)['items'])


if __name__ == '__main__':
    unittest.main()
