"""Staleness guard on the copied bars.db (issue #112).

load_cache() prefers bars.db whenever it exists, while callers run
cache_freshness.verify_or_exit on the JSON cache only. A stale bars.db
copied alongside a fresh JSON therefore passed every check and the
driver silently simulated on stale bars. load_cache() must compare the
DB's meta.fetched_at against the JSON cache's fetched_at and refuse on
mismatch (either direction: the DB was not built from this JSON).

Offline, synthetic, temp-dir only — no real cache, no live state.
"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlite_cache import build_db, load_cache

FRESH = '2026-12-13T02:56:26+00:00'
STALE = '2026-12-05T02:56:26+00:00'


def _cache(fetched_at):
    return {
        'feed': 'iex',
        'fetched_at': fetched_at,
        'symbols': {'SPY': [['2026-12-11', 1.0, 2.0, 0.5, 1.5, 100]]},
        'splits_adjusted': [],
    }


class BarsDbStalenessTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cache_path = os.path.join(self.tmp.name, 'adj.json')
        self.db_path = os.path.join(self.tmp.name, 'bars.db')

    def tearDown(self):
        self.tmp.cleanup()

    def _write_json(self, cache):
        with open(self.cache_path, 'w') as f:
            json.dump(cache, f)

    def _build_db_from(self, fetched_at):
        # Build the DB from a *different* JSON file, as a copied-in
        # bars.db from an earlier fetch would have been.
        src = os.path.join(self.tmp.name, 'src.json')
        with open(src, 'w') as f:
            json.dump(_cache(fetched_at), f)
        build_db(src, self.db_path)

    def test_matching_fetched_at_loads_sqlite(self):
        self._write_json(_cache(FRESH))
        self._build_db_from(FRESH)
        cache, source = load_cache(self.cache_path)
        self.assertEqual(source, 'sqlite')
        self.assertEqual(cache['fetched_at'], FRESH)

    def test_stale_db_beside_fresh_json_is_refused(self):
        self._write_json(_cache(FRESH))
        self._build_db_from(STALE)
        with self.assertRaises(ValueError) as ctx:
            load_cache(self.cache_path)
        msg = str(ctx.exception)
        self.assertIn(STALE, msg)
        self.assertIn(FRESH, msg)
        self.assertIn('cache_to_sqlite.py', msg)

    def test_newer_db_beside_older_json_is_also_refused(self):
        # Mismatch in either direction means the DB was not built from
        # this JSON; the JSON is the freshness authority callers verify.
        self._write_json(_cache(STALE))
        self._build_db_from(FRESH)
        with self.assertRaises(ValueError):
            load_cache(self.cache_path)

    def test_db_without_json_still_loads(self):
        # No JSON alongside = nothing to compare against; the previous
        # DB-only behaviour is preserved (callers that need the guard
        # pass a cache_path that exists).
        self._build_db_from(FRESH)
        cache, source = load_cache(self.cache_path)
        self.assertEqual(source, 'sqlite')
        self.assertEqual(cache['fetched_at'], FRESH)

    def test_fetched_at_beyond_head_chunk_still_checked(self):
        # fetched_at is normally near the top of the JSON, but the guard
        # must not silently skip the check if it is not: a large leading
        # field pushes it past any head-read window.
        cache = {'pad': 'x' * 200000}
        cache.update(_cache(FRESH))
        self._write_json(cache)
        self._build_db_from(STALE)
        with self.assertRaises(ValueError):
            load_cache(self.cache_path)


if __name__ == '__main__':
    unittest.main()
