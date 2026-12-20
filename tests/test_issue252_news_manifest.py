"""Issue #252: per-run ingest manifest + scheduled-event coverage.

Pins: manifest artifact written per run (complete/partial/failed),
schema fields + counts invariant, explicit zero-return symbols,
analyst-source-off recorded (the Dec 15 shape), scheduled-earnings
gap flagged / no flag when the item is present, digest gap line.
Offline: fetchers injected, tmp dirs only.
"""
import datetime
import json
import os
import tempfile
import unittest

import news_ingest
import news_manifest

NOW = datetime.datetime(2026, 12, 18, 21, 0,
                        tzinfo=datetime.timezone.utc)


def article(aid, sym, hours_ago=1):
    return {'id': aid, 'headline': 'H %s' % aid, 'summary': '',
            'url': '', 'source': 'wire',
            'created_at': news_ingest.fmt_ts(
                NOW - datetime.timedelta(hours=hours_ago)),
            'symbols': [sym]}


class ManifestTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.store = os.path.join(self.dir, 'store.json')
        self.digest = os.path.join(self.dir, 'digest.md')
        self.manifest = os.path.join(self.dir, 'manifests.jsonl')

    def run_ingest(self, articles=(), **kw):
        kw.setdefault('news_fetcher',
                      lambda s, a, b: (list(articles), 1))
        kw.setdefault('skip_edgar', True)
        return news_ingest.ingest(
            kw.pop('symbols', ['CCL', 'LSCC']),
            store_path=self.store, digest_path=self.digest,
            manifest_path=self.manifest, now=NOW, **kw)

    def manifests(self):
        with open(self.manifest) as f:
            return [json.loads(line) for line in f if line.strip()]

    def test_manifest_written_with_schema_and_counts(self):
        self.run_ingest([article(1, 'CCL')],
                        grades_fetcher=lambda s, a, b: ([], 0))
        (m,) = self.manifests()
        self.assertEqual(m['schema_version'], 1)
        self.assertTrue(m['run_id'])
        self.assertEqual(m['window']['end'], '2026-12-18T21:00:00Z')
        self.assertEqual(
            {u['symbol']: u['reason'] for u in m['universe']},
            {'CCL': 'unspecified', 'LSCC': 'unspecified'})
        self.assertEqual(m['counts'], {'returned': 1, 'stored': 1,
                                        'duplicate': 0,
                                        'filtered': 0, 'error': 0})
        self.assertEqual(m['items'][0]['disposition'], 'stored')
        src = {s['source']: s for s in m['sources']}
        # Explicit zero-return: LSCC queried, nothing returned.
        self.assertEqual(src['alpaca_news']['zero_return_symbols'],
                         ['LSCC'])
        self.assertEqual(src['alpaca_news']['returned_count'], 1)

    def test_duplicate_disposition_on_second_run(self):
        self.run_ingest([article(1, 'CCL')])
        self.run_ingest([article(1, 'CCL')])
        ms = self.manifests()  # append-only: both runs retained
        self.assertEqual(len(ms), 2)
        self.assertEqual(ms[1]['counts']['duplicate'], 1)
        self.assertEqual(ms[1]['counts']['stored'], 0)

    def test_analyst_source_off_is_partial_dec15_shape(self):
        # Dec 15, 2026: FMP grades off, analyst actions missed. The
        # manifest must say the source was off, not read as empty.
        self.run_ingest([])  # no grades fetcher, no key
        (m,) = self.manifests()
        self.assertEqual(m['status'], 'partial')
        src = {s['source']: s for s in m['sources']}
        self.assertEqual(src['fmp_grades']['outcome'], 'off')
        self.assertEqual(src['fmp_grades']['zero_return_symbols'],
                         ['CCL', 'LSCC'])

    def test_failed_fetch_still_writes_manifest(self):
        def boom(symbols, start, end):
            raise SystemExit('news API -> 500')
        with self.assertRaises(SystemExit):
            self.run_ingest(news_fetcher=boom)
        (m,) = self.manifests()
        self.assertEqual(m['status'], 'failed')
        self.assertIn('500', m['error'])
        self.assertFalse(os.path.exists(self.digest))

    def test_scheduled_earnings_gap_flagged_in_manifest_and_digest(
            self):
        events = [{'event_id': 'ccl-q4', 'type': 'earnings',
                   'symbol': 'CCL',
                   'scheduled_at': '2026-12-18T12:00:00Z',
                   'source': 'calendar'}]
        stats = self.run_ingest([], scheduled_events=events)
        (rec,) = stats['scheduled_events']
        self.assertTrue(rec['gap'])
        (m,) = self.manifests()
        self.assertTrue(m['scheduled_events'][0]['gap'])
        with open(self.digest) as f:
            self.assertIn('Recall gap: scheduled earnings for CCL',
                          f.read())

    def test_no_gap_when_store_item_present(self):
        events = [{'event_id': 'ccl-q4', 'type': 'earnings',
                   'symbol': 'CCL',
                   'scheduled_at': '2026-12-18T12:00:00Z',
                   'source': 'calendar'}]
        # Item published 1h ago (20:00Z), after the 12:00Z event.
        stats = self.run_ingest([article(1, 'CCL')],
                                scheduled_events=events)
        (rec,) = stats['scheduled_events']
        self.assertFalse(rec['gap'])
        self.assertEqual(rec['matched_item_ids'], ['news:1'])
        with open(self.digest) as f:
            self.assertNotIn('Recall gap', f.read())

    def test_coverage_check_ignores_out_of_window_events(self):
        records = news_manifest.coverage_check(
            [{'event_id': 'x', 'type': 'earnings', 'symbol': 'CCL',
              'scheduled_at': '2026-12-01T12:00:00Z',
              'source': 'calendar'}], [],
            NOW - datetime.timedelta(hours=48), NOW)
        self.assertEqual(records, [])

    def test_failed_edgar_mid_loop_record_is_truthful(self):
        # Data review probe: Alpaca returns 1 article, EDGAR returns
        # a filing for CCL then raises on LSCC. The retained record
        # must name the failing source and must not claim 'stored'
        # for items the never-saved store does not hold.
        def edgar(sym, start, end, cache):
            if sym == 'LSCC':
                raise RuntimeError('edgar boom')
            return [{'accession': '0001', 'date': '2026-12-18',
                     'doc': 'a.htm'}]
        with self.assertRaises(RuntimeError):
            self.run_ingest([article(1, 'CCL')], skip_edgar=False,
                            edgar_cache={}, edgar_fetcher=edgar)
        (m,) = self.manifests()
        self.assertEqual(m['status'], 'failed')
        src = {s['source']: s for s in m['sources']}
        self.assertEqual(set(src),
                         {'alpaca_news', 'edgar_8k', 'fmp_grades'})
        self.assertEqual(src['edgar_8k']['outcome'], 'failed')
        self.assertIn('edgar boom', src['edgar_8k']['error'])
        self.assertEqual(src['edgar_8k']['symbols_attempted'],
                         ['CCL', 'LSCC'])
        self.assertEqual(src['fmp_grades']['outcome'], 'skipped')
        self.assertEqual(src['fmp_grades']['symbols'],
                         ['CCL', 'LSCC'])
        self.assertFalse(os.path.exists(self.store))
        for it in m['items']:
            self.assertNotEqual(it['disposition'], 'stored')
            self.assertEqual(it['disposition'], 'error')
            self.assertEqual(it['filter_reason'], 'not_persisted')
        self.assertEqual(m['counts']['error'], 2)
        self.assertIsNone(m['watermark']['after'])
        self.assertEqual(m['watermark']['scope'], [])

    def test_retry_same_slot_keeps_run_id_increments_attempt(self):
        self.run_ingest([article(1, 'CCL')])
        self.run_ingest([article(1, 'CCL')])
        ms = self.manifests()
        self.assertEqual(ms[0]['run_id'], ms[1]['run_id'])
        self.assertEqual([m['attempt'] for m in ms], [1, 2])
        self.assertEqual(ms[0]['slot_at'], '2026-12-18T21:00:00Z')
        # Explicit different slot = different run.
        self.run_ingest(
            [article(1, 'CCL')],
            slot_at=NOW + datetime.timedelta(hours=1))
        ms = self.manifests()
        self.assertNotEqual(ms[2]['run_id'], ms[0]['run_id'])
        self.assertEqual(ms[2]['attempt'], 1)

    def test_cheap_frozen_fields_wired(self):
        self.run_ingest(
            [article(1, 'CCL')],
            grades_fetcher=lambda s, a, b: ([], 2),
            universe_reasons={'CCL': 'holding', 'LSCC': 'candidate'})
        (m,) = self.manifests()
        self.assertEqual(
            {u['symbol']: u['reason'] for u in m['universe']},
            {'CCL': 'holding', 'LSCC': 'candidate'})
        self.assertEqual(m['universe_as_of'], '2026-12-18T21:00:00Z')
        self.assertTrue(m['config_hash'])
        self.assertTrue(m['code_hash'])
        self.assertIsNone(m['code_sha'])  # unknown, never invented
        # No calendar supplied: null/unchecked, not [].
        self.assertIsNone(m['scheduled_events'])
        self.assertIsNone(m['match_window_hours'])
        self.assertIsNone(m['scheduled_events_checked_at'])
        src = {s['source']: s for s in m['sources']}
        self.assertEqual(src['alpaca_news']['api_calls'], 1)
        self.assertEqual(src['alpaca_news']['endpoint'],
                         '/v1beta1/news')
        self.assertIn('max_articles', src['alpaca_news']['params'])
        self.assertEqual(src['fmp_grades']['api_calls'], 2)
        # Skipped source records the queried set, attempted empty.
        self.assertEqual(src['edgar_8k']['outcome'], 'skipped')
        self.assertEqual(src['edgar_8k']['symbols'],
                         ['CCL', 'LSCC'])
        self.assertEqual(src['edgar_8k']['symbols_attempted'], [])
        item = m['items'][0]
        self.assertEqual(item['dedupe_key'], item['id'])
        self.assertTrue(item['content_hash'])
        self.assertEqual(m['watermark']['after'],
                         '2026-12-18T21:00:00Z')
        self.assertEqual(m['watermark']['scope'], ['CCL', 'LSCC'])

    def test_scheduled_checked_empty_vs_unchecked_and_provisional(self):
        events = [{'event_id': 'ccl-q4', 'type': 'earnings',
                   'symbol': 'CCL',
                   'scheduled_at': '2026-12-18T21:00:00Z',
                   'source': 'calendar'},
                  {'event_id': 'old', 'type': 'earnings',
                   'symbol': 'CCL',
                   'scheduled_at': '2026-12-01T12:00:00Z',
                   'source': 'calendar'}]
        self.run_ingest([], scheduled_events=events)
        (m,) = self.manifests()
        self.assertEqual(m['match_window_hours'], 48)
        self.assertEqual(m['scheduled_events_checked_at'],
                         '2026-12-18T21:00:00Z')
        self.assertEqual(m['scheduled_events_out_of_window'], 1)
        (rec,) = m['scheduled_events']
        self.assertTrue(rec['gap'])
        # Event at window end: match window has not elapsed, so the
        # frozen gap is provisional, not final.
        self.assertEqual(rec['gap_status'], 'provisional')
        # Checked with an empty calendar is [] + checked stamp.
        self.run_ingest([], scheduled_events=[])
        m2 = self.manifests()[1]
        self.assertEqual(m2['scheduled_events'], [])
        self.assertEqual(m2['scheduled_events_checked_at'],
                         '2026-12-18T21:00:00Z')

    def test_manifest_write_failure_log_and_continue(self):
        bad = os.path.join(self.dir, 'nope', 'manifests.jsonl')
        stats = news_ingest.ingest(
            ['CCL'], store_path=self.store,
            digest_path=self.digest, manifest_path=bad, now=NOW,
            news_fetcher=lambda s, a, b: ([article(1, 'CCL')], 1),
            skip_edgar=True,
            grades_fetcher=lambda s, a, b: ([], 0))
        # Ingest succeeded; only the audit append failed, named.
        self.assertEqual(stats['manifest_status'], 'write_failed')
        self.assertIn('manifest_error', stats)
        self.assertTrue(os.path.exists(self.store))
        self.assertTrue(os.path.exists(self.digest))

    def test_truncated_pagination_recorded(self):
        self.run_ingest(
            [article(1, 'CCL')],
            news_fetcher=lambda s, a, b: (
                [article(1, 'CCL')], 10,
                {'pagination_complete': False, 'truncated': True}))
        (m,) = self.manifests()
        src = {s['source']: s for s in m['sources']}
        self.assertTrue(src['alpaca_news']['truncated'])
        self.assertFalse(src['alpaca_news']['pagination_complete'])

    def test_filtered_pruned_retention(self):
        old = article(9, 'CCL', hours_ago=24 * 30)
        self.run_ingest([old],
                        grades_fetcher=lambda s, a, b: ([], 0))
        (m,) = self.manifests()
        self.assertEqual(m['items'][0]['disposition'], 'filtered')
        self.assertEqual(m['items'][0]['filter_reason'],
                         'pruned_retention')
        self.assertEqual(m['counts']['filtered'], 1)

    def test_counts_invariant_rejects_bad_disposition(self):
        with self.assertRaises(ValueError):
            news_manifest.build_manifest(
                slot_at=NOW, started_at=NOW, finished_at=NOW,
                status='complete', window_start=NOW, window_end=NOW,
                universe=[], sources=[],
                items=[{'id': 'x', 'disposition': 'vanished'}],
                scheduled_event_records=[])

    # Residual 6 (#252): build_manifest validation cross-checks the
    # fetcher-counted per-source returned_count against the items.

    def _build(self, sources, items, status='complete'):
        return news_manifest.build_manifest(
            slot_at=NOW, started_at=NOW, finished_at=NOW,
            status=status, window_start=NOW, window_end=NOW,
            universe=[], sources=sources, items=items,
            scheduled_event_records=[])

    def test_duplicate_source_record_rejected(self):
        src = {'source': 'alpaca_news', 'outcome': 'ok',
               'returned_count': 0}
        with self.assertRaises(ValueError):
            self._build([src, dict(src)], [])

    def test_item_with_unlisted_source_rejected(self):
        with self.assertRaises(ValueError):
            self._build(
                [{'source': 'alpaca_news', 'outcome': 'ok',
                  'returned_count': 0}],
                [{'id': 'x', 'source': 'fmp_grades',
                  'disposition': 'stored'}])

    def test_ok_source_returned_count_must_match_items(self):
        with self.assertRaises(ValueError):
            self._build(
                [{'source': 'alpaca_news', 'outcome': 'ok',
                  'returned_count': 2}],
                [{'id': 'x', 'source': 'alpaca_news',
                  'disposition': 'stored'}])

    def test_failed_source_may_return_more_than_itemised(self):
        # Normalize error mid-loop: fetcher returned 3, 1 itemised
        # (the error record). The failed-run manifest must still
        # build — that is the run the audit exists for.
        m = self._build(
            [{'source': 'alpaca_news', 'outcome': 'failed',
              'returned_count': 3}],
            [{'id': 'x', 'source': 'alpaca_news',
              'disposition': 'error'}], status='failed')
        self.assertEqual(m['counts']['returned'], 1)

    def test_returned_count_below_itemised_rejected(self):
        with self.assertRaises(ValueError):
            self._build(
                [{'source': 'fmp_grades', 'outcome': 'failed',
                  'returned_count': 0}],
                [{'id': 'x', 'source': 'fmp_grades',
                  'disposition': 'stored'}], status='partial')

    def test_null_returned_count_is_unknown_not_zero(self):
        m = self._build(
            [{'source': 'alpaca_news', 'outcome': 'ok',
              'returned_count': None}],
            [{'id': 'x', 'source': 'alpaca_news',
              'disposition': 'stored'}])
        self.assertEqual(m['counts']['returned'], 1)


if __name__ == '__main__':
    unittest.main()
