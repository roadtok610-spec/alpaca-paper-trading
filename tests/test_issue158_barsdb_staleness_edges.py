"""bars.db staleness-guard edge cases (issue #158, PR #156 review nits).

The issue #112 guard compared only fetched_at stamps. Four holes:

1. Stamp equality proves the same raw fetch, not the same adjusted
   content: adjust_splits.py preserves fetched_at while changing
   symbols/splits_adjusted, so a DB built before a re-adjustment beside
   the re-adjusted JSON passed with stale bars. build_db now stamps
   the source file's sha256 into meta and the guard compares it.
2. Both stamps empty compared equal and loaded. An empty/missing
   stamp on either side is refused (fail-closed).
3. The head-chunk regex took the first "fetched_at" wherever it sat;
   a nested or in-string earlier occurrence false-refused a good DB.
   Only the top-level key counts.
4. A missing meta table (foreign/corrupt bars.db) raised a raw
   sqlite OperationalError with no rebuild remedy, unlike every other
   refusal path.

Offline, synthetic, temp-dir only — no real cache, no live state.
"""
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlite_cache import build_db, load_cache

FRESH = '2026-12-13T02:56:26+00:00'
STALE = '2026-12-05T02:56:26+00:00'


def _cache(fetched_at=FRESH, close=1.5, splits=None):
    return {
        'feed': 'iex',
        'fetched_at': fetched_at,
        'symbols': {'SPY': [['2026-12-11', 1.0, 2.0, 0.5, close, 100]]},
        'splits_adjusted': splits if splits is not None else [],
    }


class BarsDbStalenessEdgesTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cache_path = os.path.join(self.tmp.name, 'adj.json')
        self.db_path = os.path.join(self.tmp.name, 'bars.db')

    def tearDown(self):
        self.tmp.cleanup()

    def _write_json(self, cache, path=None):
        with open(path or self.cache_path, 'w') as f:
            json.dump(cache, f)

    def _build_db_from(self, cache):
        src = os.path.join(self.tmp.name, 'src.json')
        self._write_json(cache, src)
        build_db(src, self.db_path)

    # Nit 1: same stamp, different adjusted content.

    def test_readjusted_json_beside_pre_readjustment_db_is_refused(self):
        # adjust_splits.py preserves fetched_at while changing
        # splits_adjusted (and the bars): the stamp alone cannot tell
        # the DB predates the re-adjustment.
        split = [{'symbol': 'SPY', 'date': '2026-12-11', 'ratio': 0.5,
                  'err_pct': 0.0}]
        self._write_json(_cache(splits=split, close=0.75))
        self._build_db_from(_cache(splits=[], close=1.5))
        with self.assertRaises(ValueError) as ctx:
            load_cache(self.cache_path)
        self.assertIn('cache_to_sqlite.py', str(ctx.exception))

    def test_same_stamp_same_splits_different_bars_is_refused(self):
        self._write_json(_cache(close=9.5))
        self._build_db_from(_cache(close=1.5))
        with self.assertRaises(ValueError) as ctx:
            load_cache(self.cache_path)
        self.assertIn('cache_to_sqlite.py', str(ctx.exception))

    def test_build_db_stamps_source_sha256_and_matching_db_loads(self):
        self._write_json(_cache())
        build_db(self.cache_path, self.db_path)
        with open(self.cache_path, 'rb') as f:
            expected = hashlib.sha256(f.read()).hexdigest()
        conn = sqlite3.connect(self.db_path)
        try:
            row = conn.execute(
                "SELECT value FROM meta WHERE key = 'source_sha256'"
            ).fetchone()
        finally:
            conn.close()
        self.assertEqual(row[0], expected)
        cache, source = load_cache(self.cache_path)
        self.assertEqual(source, 'sqlite')
        self.assertEqual(cache['fetched_at'], FRESH)

    def test_legacy_db_without_source_hash_is_refused(self):
        # A DB built before the hash stamp cannot prove it holds this
        # JSON's adjusted content; refuse with the rebuild remedy
        # rather than trusting stamp equality alone (nit 1).
        self._write_json(_cache())
        build_db(self.cache_path, self.db_path)
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute(
                "DELETE FROM meta WHERE key = 'source_sha256'")
            conn.commit()
        finally:
            conn.close()
        with self.assertRaises(ValueError) as ctx:
            load_cache(self.cache_path)
        self.assertIn('cache_to_sqlite.py', str(ctx.exception))

    # Nit 2: empty stamps.

    def test_both_stamps_empty_is_refused(self):
        self._write_json(_cache(fetched_at=''))
        self._build_db_from(_cache(fetched_at=''))
        with self.assertRaises(ValueError) as ctx:
            load_cache(self.cache_path)
        self.assertIn('cache_to_sqlite.py', str(ctx.exception))

    def test_missing_json_stamp_is_refused(self):
        cache = _cache()
        del cache['fetched_at']
        self._write_json(cache)
        self._build_db_from(_cache(fetched_at=''))
        with self.assertRaises(ValueError):
            load_cache(self.cache_path)

    def test_empty_db_stamp_beside_stamped_json_is_refused(self):
        self._write_json(_cache())
        self._build_db_from(_cache(fetched_at=''))
        with self.assertRaises(ValueError):
            load_cache(self.cache_path)

    # Nit 3: only the top-level fetched_at counts.

    def test_nested_earlier_fetched_at_does_not_false_refuse(self):
        cache = {'pad': {'fetched_at': STALE}}
        cache.update(_cache())
        self._write_json(cache)
        build_db(self.cache_path, self.db_path)
        loaded, source = load_cache(self.cache_path)
        self.assertEqual(source, 'sqlite')
        self.assertEqual(loaded['fetched_at'], FRESH)

    def test_fetched_at_inside_a_string_does_not_false_refuse(self):
        cache = _cache()
        cache['feed'] = '"fetched_at": "%s"' % STALE
        # feed must precede fetched_at in the file, as writers emit it.
        ordered = {'feed': cache['feed'], 'fetched_at': FRESH,
                   'symbols': cache['symbols'],
                   'splits_adjusted': []}
        self._write_json(ordered)
        build_db(self.cache_path, self.db_path)
        loaded, source = load_cache(self.cache_path)
        self.assertEqual(source, 'sqlite')
        self.assertEqual(loaded['fetched_at'], FRESH)

    # Nit 4: missing meta table gets the rebuild remedy.

    def _foreign_db(self):
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute('CREATE TABLE something_else (x INTEGER)')
            conn.commit()
        finally:
            conn.close()

    def test_missing_meta_table_refused_with_remedy(self):
        self._write_json(_cache())
        self._foreign_db()
        with self.assertRaises(ValueError) as ctx:
            load_cache(self.cache_path)
        self.assertIn('cache_to_sqlite.py', str(ctx.exception))

    def test_missing_meta_table_db_only_refused_with_remedy(self):
        # No JSON alongside: load_bars hits the same missing table and
        # must give the same remedy, not a raw OperationalError.
        self._foreign_db()
        with self.assertRaises(ValueError) as ctx:
            load_cache(self.cache_path)
        self.assertIn('cache_to_sqlite.py', str(ctx.exception))


if __name__ == '__main__':
    unittest.main()
