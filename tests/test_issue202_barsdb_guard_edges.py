"""bars.db guard remedy/race edges (issue #202, PR #201 review nits).

Remaining nits from Data's APPROVE WITH NITS review of PR #201:

2. True NULL meta values were untested (deleting a row is not NULL):
   meta.fetched_at / meta.source_sha256 NULL must refuse with the
   rebuild remedy, and meta.splits_adjusted NULL must not escape as a
   raw TypeError.
3. build_db hashed the JSON file after parsing an earlier read of it;
   a rewrite between parse and hash would stamp the new file's hash
   over the old bars and the guard would pass. The stamp must be the
   hash of the exact bytes parsed.
4. Remedy edges: load_bars raised raw TypeError/JSONDecodeError for a
   NULL/corrupt meta.splits_adjusted, and sqlite connect errors (DB
   path is a directory) sat outside the remedy wrap in both _db_meta
   and load_bars.
5. Byte-exact hash: a formatting-only JSON rewrite refuses and
   demands a rebuild. Confirmed Dec 17 that no routine writer
   reformats the bars JSON without a content change (every writer
   stamps fresh provenance or is byte-deterministic), so the only
   churn case is a manual reformat; this pins the fail-closed
   behaviour.

Offline, synthetic, temp-dir only — no real cache, no live state.
"""
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import sqlite_cache
from sqlite_cache import build_db, load_bars, load_cache

FRESH = '2026-12-13T02:56:26+00:00'


def _cache(close=1.5):
    return {
        'feed': 'iex',
        'fetched_at': FRESH,
        'symbols': {'SPY': [['2026-12-11', 1.0, 2.0, 0.5, close, 100]]},
        'splits_adjusted': [],
    }


class BarsDbGuardEdgesTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cache_path = os.path.join(self.tmp.name, 'adj.json')
        self.db_path = os.path.join(self.tmp.name, 'bars.db')
        with open(self.cache_path, 'w') as f:
            json.dump(_cache(), f)
        build_db(self.cache_path, self.db_path)

    def tearDown(self):
        self.tmp.cleanup()

    def _set_meta(self, key, value):
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute('UPDATE meta SET value = ? WHERE key = ?',
                         (value, key))
            conn.commit()
        finally:
            conn.close()

    def _meta_value(self, key):
        conn = sqlite3.connect(self.db_path)
        try:
            return conn.execute(
                'SELECT value FROM meta WHERE key = ?', (key,)
            ).fetchone()[0]
        finally:
            conn.close()

    # Nit 2: true NULL meta values (row present, value NULL).

    def test_null_fetched_at_refused_with_remedy(self):
        self._set_meta('fetched_at', None)
        self.assertIsNone(self._meta_value('fetched_at'))
        with self.assertRaises(ValueError) as ctx:
            load_cache(self.cache_path)
        self.assertIn('cache_to_sqlite.py', str(ctx.exception))

    def test_null_source_sha256_refused_with_remedy(self):
        self._set_meta('source_sha256', None)
        self.assertIsNone(self._meta_value('source_sha256'))
        with self.assertRaises(ValueError) as ctx:
            load_cache(self.cache_path)
        self.assertIn('cache_to_sqlite.py', str(ctx.exception))

    def test_null_feed_falls_back_to_unknown(self):
        # Issue #218: the NULL meta.feed fallback claimed in PR #216
        # (meta.get('feed') or 'unknown') was unpinned.
        self._set_meta('feed', None)
        self.assertIsNone(self._meta_value('feed'))
        self.assertEqual(load_bars(self.db_path)['feed'], 'unknown')

    def test_null_splits_adjusted_refused_with_remedy(self):
        self._set_meta('splits_adjusted', None)
        self.assertIsNone(self._meta_value('splits_adjusted'))
        with self.assertRaises(ValueError) as ctx:
            load_bars(self.db_path)
        self.assertIn('cache_to_sqlite.py', str(ctx.exception))

    # Nit 4: corrupt splits_adjusted and connect errors get the remedy.

    def test_corrupt_splits_adjusted_refused_with_remedy(self):
        self._set_meta('splits_adjusted', 'not json {')
        with self.assertRaises(ValueError) as ctx:
            load_bars(self.db_path)
        self.assertIn('cache_to_sqlite.py', str(ctx.exception))

    def test_non_list_splits_adjusted_refused_with_remedy(self):
        self._set_meta('splits_adjusted', '{"SPY": 0.5}')
        with self.assertRaises(ValueError) as ctx:
            load_bars(self.db_path)
        self.assertIn('cache_to_sqlite.py', str(ctx.exception))

    def test_db_path_is_directory_refused_with_remedy_guarded(self):
        with self.assertRaises(ValueError) as ctx:
            load_cache(self.cache_path, db_path=self.tmp.name)
        self.assertIn('cache_to_sqlite.py', str(ctx.exception))

    def test_db_path_is_directory_refused_with_remedy_db_only(self):
        with self.assertRaises(ValueError) as ctx:
            load_bars(self.tmp.name)
        self.assertIn('cache_to_sqlite.py', str(ctx.exception))

    # Nit 3: the stamp is the hash of the bytes parsed, even if the
    # file is rewritten after the parse.

    def test_build_db_stamps_hash_of_parsed_bytes_not_reread(self):
        with open(self.cache_path, 'rb') as f:
            original_hash = hashlib.sha256(f.read()).hexdigest()

        def rewrite_then_hash(path):
            # Stand-in for a concurrent rewrite landing between
            # build_db's parse and a later re-read for hashing: the
            # file now holds different bars under the same stamp.
            with open(path, 'w') as f:
                json.dump(_cache(close=9.5), f)
            with open(path, 'rb') as f:
                return hashlib.sha256(f.read()).hexdigest()

        with mock.patch.object(sqlite_cache, '_file_sha256',
                               side_effect=rewrite_then_hash):
            build_db(self.cache_path, self.db_path)
        # Post-fix there is no second read to hook, so the rewrite
        # never happens; either way the stamp must describe the bars
        # actually built (close 1.5), never a later file state.
        self.assertEqual(self._meta_value('source_sha256'),
                         original_hash)
        loaded = load_bars(self.db_path)
        self.assertEqual(loaded['symbols']['SPY'][0][4], 1.5)

    # Nit 5: formatting-only rewrite refuses (fail-closed, pinned).

    def test_formatting_only_rewrite_refused_with_remedy(self):
        with open(self.cache_path) as f:
            cache = json.load(f)
        with open(self.cache_path, 'w') as f:
            json.dump(cache, f, indent=2, sort_keys=True)
        with self.assertRaises(ValueError) as ctx:
            load_cache(self.cache_path)
        self.assertIn('cache_to_sqlite.py', str(ctx.exception))


if __name__ == '__main__':
    unittest.main()
