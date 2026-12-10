"""SQLite bars cache (issue #46): converter, schema, harness fallback.

Everything here is offline and synthetic: a tiny adjusted cache is built
in a temp dir, so no test touches the real 22 MB cache or any live state.
The synthetic cache includes SPY plus two symbols with 30 bars each —
enough for precompute() to score symbol-days (needs >= 21 bars) — and
one split-affected symbol (AVGO, 10:1 split mid-series) so the
round-trip and the precompute-equivalence checks cover adjusted bars.

Run from the repo root with the standard library only:

    python3 -m unittest discover -s tests -t .
"""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import sqlite_cache
from sqlite_cache import (build_db, date_to_int, db_path_for, int_to_date,
                          load_bars, load_cache)
import backtest_walkforward_combined as bw

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _bars(start_day, n, base, step=0.37):
    """n consecutive daily bars from 2024-01-02, closes drifting up."""
    import datetime
    d0 = datetime.date(2024, 1, 2)
    out = []
    for k in range(n):
        d = (d0 + datetime.timedelta(days=k)).isoformat()
        c = base + step * k
        out.append([d, round(c - 0.4, 4), round(c + 0.6, 4),
                    round(c - 0.9, 4), round(c, 4), 1000 + 10 * k])
    return out


def _tiny_cache():
    """SPY + AAPL + AVGO (10:1 split after bar 15: ~1500 -> ~150).

    Deliberately non-alphabetical insertion order (SPY first) and one
    int-valued close (SPY bar 0, exactly 400): the JSON cache stores
    whole-number prices as ints, and both the symbol order and the
    int/float normalization are part of the precompute contract.
    """
    spy = _bars(2, 30, 400.0, step=0.21)
    aapl = _bars(2, 30, 180.0, step=0.53)
    avgo = _bars(2, 30, 1500.0, step=1.1)
    spy[0][4] = 400  # int, as the real JSON cache stores whole prices
    for b in avgo[15:]:
        b[1] /= 10.0
        b[2] /= 10.0
        b[3] /= 10.0
        b[4] /= 10.0
    return {
        'feed': 'iex (default) + split-adjusted',
        'fetched_at': '2026-12-05T02:56:26.544302+00:00',
        'symbols': {'SPY': spy, 'AAPL': aapl, 'AVGO': avgo},
        'splits_adjusted': [{'symbol': 'AVGO', 'date': '2024-01-17',
                             'ratio': 0.1, 'err_pct': 0.04}],
    }


class DateConversionTestCase(unittest.TestCase):
    def test_round_trip(self):
        self.assertEqual(date_to_int('2024-07-15'), 20240715)
        self.assertEqual(int_to_date(20240715), '2024-07-15')
        self.assertEqual(int_to_date(date_to_int('2026-12-04')),
                         '2026-12-04')


class SchemaTestCase(unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.cache_path = os.path.join(self.tmp.name, 'adj.json')
        with open(self.cache_path, 'w') as f:
            json.dump(_tiny_cache(), f)
        self.db_path = os.path.join(self.tmp.name, 'bars.db')
        build_db(self.cache_path, self.db_path)

    def tearDown(self):
        self.tmp.cleanup()
        super().tearDown()

    def test_bars_table_is_without_rowid_with_composite_pk(self):
        conn = sqlite3.connect(self.db_path)
        try:
            sql = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' "
                "AND name='bars'").fetchone()[0]
        finally:
            conn.close()
        self.assertIn('WITHOUT ROWID', sql)
        self.assertIn('PRIMARY KEY (symbol_id, date)', sql)

    def test_source_column_present_with_alpaca_default(self):
        conn = sqlite3.connect(self.db_path)
        try:
            cols = {r[1]: r for r in conn.execute(
                'PRAGMA table_info(bars)').fetchall()}
            sources = conn.execute(
                'SELECT DISTINCT source FROM bars').fetchall()
        finally:
            conn.close()
        self.assertIn('source', cols)
        self.assertEqual(cols['source'][4], "'alpaca'")
        self.assertEqual(sources, [('alpaca',)])

    def test_symbols_unique_and_meta_present(self):
        conn = sqlite3.connect(self.db_path)
        try:
            sql = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' "
                "AND name='symbols'").fetchone()[0]
            meta = dict(conn.execute(
                'SELECT key, value FROM meta').fetchall())
        finally:
            conn.close()
        self.assertIn('UNIQUE', sql)
        self.assertEqual(meta['feed'], 'iex (default) + split-adjusted')
        self.assertEqual(meta['source'], 'alpaca')
        self.assertIn('AVGO', meta['splits_adjusted'])


class RoundTripTestCase(unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.cache = _tiny_cache()
        self.cache_path = os.path.join(self.tmp.name, 'adj.json')
        with open(self.cache_path, 'w') as f:
            json.dump(self.cache, f)
        self.db_path = os.path.join(self.tmp.name, 'bars.db')

    def tearDown(self):
        self.tmp.cleanup()
        super().tearDown()

    def test_sqlite_bars_equal_json_bars_for_every_symbol(self):
        build_db(self.cache_path, self.db_path)
        back = load_bars(self.db_path)
        self.assertEqual(set(back['symbols']), set(self.cache['symbols']))
        for sym in self.cache['symbols']:
            self.assertEqual(back['symbols'][sym],
                             self.cache['symbols'][sym], sym)
        # Symbol order is part of the contract too: precompute() builds
        # its per-date lists by iterating the symbols dict, so the load
        # must reproduce the JSON cache's order, not sorted order.
        self.assertEqual(list(back['symbols']),
                         list(self.cache['symbols']))
        self.assertEqual(back['feed'], self.cache['feed'])
        self.assertEqual(back['fetched_at'], self.cache['fetched_at'])
        self.assertEqual(back['splits_adjusted'],
                         self.cache['splits_adjusted'])

    def test_split_affected_symbol_preserved_across_the_split(self):
        build_db(self.cache_path, self.db_path)
        back = load_bars(self.db_path)
        avgo = back['symbols']['AVGO']
        # Pre-split bars stay ~1500, post-split bars ~150: the adjusted
        # values round-trip exactly, no rescaling on either side.
        self.assertAlmostEqual(avgo[14][4], 1500.0 + 1.1 * 14, places=4)
        self.assertAlmostEqual(avgo[15][4], (1500.0 + 1.1 * 15) / 10.0,
                              places=4)

    def test_rebuild_is_idempotent(self):
        def dump(db_path):
            conn = sqlite3.connect(db_path)
            try:
                return (
                    conn.execute('SELECT * FROM symbols ORDER BY id')
                    .fetchall(),
                    conn.execute('SELECT * FROM bars ORDER BY symbol_id, '
                                 'date').fetchall(),
                    sorted(conn.execute('SELECT key, value FROM meta '
                                        "WHERE key != 'generated_at'")
                           .fetchall()))
            finally:
                conn.close()

        build_db(self.cache_path, self.db_path)
        first = dump(self.db_path)
        build_db(self.cache_path, self.db_path)
        second = dump(self.db_path)
        self.assertEqual(first, second)

    def test_load_cache_prefers_sqlite_then_falls_back_to_json(self):
        build_db(self.cache_path, self.db_path)
        cache, source = load_cache(self.cache_path)
        self.assertEqual(source, 'sqlite')
        self.assertEqual(cache['symbols'], self.cache['symbols'])
        os.remove(self.db_path)
        cache, source = load_cache(self.cache_path)
        self.assertEqual(source, 'json')
        self.assertEqual(cache['symbols'], self.cache['symbols'])

    def test_db_path_derived_next_to_cache(self):
        self.assertEqual(db_path_for('/some/dir/adj.json'),
                         '/some/dir/bars.db')


class PrecomputeEquivalenceTestCase(unittest.TestCase):
    """Both read paths must produce identical precompute() output —
    the bars dict is the only input precompute() takes from the cache,
    so identical bars mean identical scores, ATR maps and sims.

    Both sides go through load_cache(), exactly as the harness does,
    and the synthetic cache carries an int-valued close plus
    non-alphabetical symbol order. The order half is what this test
    pins: it fails without the id-ordered symbol load. The float
    normalization is pinned separately by NormalizeTestCase — this
    test's synthetic MA5 values never differ by a ULP, so it would
    still pass with _normalize deleted."""

    def test_json_and_sqlite_precompute_are_identical(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = os.path.join(tmp, 'adj.json')
            with open(cache_path, 'w') as f:
                json.dump(_tiny_cache(), f)
            db_path = os.path.join(tmp, 'bars.db')
            build_db(cache_path, db_path)
            from_sqlite, src_sqlite = load_cache(cache_path)
            self.assertEqual(src_sqlite, 'sqlite')
            os.remove(db_path)
            from_json, src_json = load_cache(cache_path)
            self.assertEqual(src_json, 'json')
        pre_json = bw.precompute(from_json)
        pre_sqlite = bw.precompute(from_sqlite)
        self.assertEqual(pre_json, pre_sqlite)


class NormalizeTestCase(unittest.TestCase):
    """load_cache() must return float OHLC on both paths (issue #61).

    The JSON cache stores whole-number prices as ints while a REAL
    column returns floats; _normalize coerces both paths to float so
    precompute() is bit-identical whichever source it read. The
    precompute-equivalence test does not pin this — its synthetic MA5
    values never differ by a ULP — so this test asserts the types
    directly: the JSON half fails with _normalize deleted (the SQLite
    half already returns floats from the REAL columns).
    """

    def test_ohlc_are_floats_on_both_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = os.path.join(tmp, 'adj.json')
            with open(cache_path, 'w') as f:
                json.dump(_tiny_cache(), f)
            db_path = os.path.join(tmp, 'bars.db')
            build_db(cache_path, db_path)
            from_sqlite, src_sqlite = load_cache(cache_path)
            self.assertEqual(src_sqlite, 'sqlite')
            os.remove(db_path)
            from_json, src_json = load_cache(cache_path)
            self.assertEqual(src_json, 'json')
        for label, cache in (('sqlite', from_sqlite), ('json', from_json)):
            for sym, bars in cache['symbols'].items():
                for b in bars:
                    for value in b[1:5]:
                        self.assertIsInstance(value, float, (label, sym, b))
                    # Volume is the other half of the contract: it stays
                    # int, the INTEGER column preserving it exactly.
                    self.assertIsInstance(b[5], int, (label, sym, b))
        # The int-valued close in the synthetic cache (SPY bar 0, exactly
        # 400) is the case that actually exercises the coercion.
        self.assertEqual(from_json['symbols']['SPY'][0][4], 400.0)
        self.assertIsInstance(from_json['symbols']['SPY'][0][4], float)


class ConverterCliTestCase(unittest.TestCase):
    def test_cli_builds_db_from_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = os.path.join(tmp, 'adj.json')
            with open(cache_path, 'w') as f:
                json.dump(_tiny_cache(), f)
            db_path = os.path.join(tmp, 'bars.db')
            proc = subprocess.run(
                [sys.executable,
                 os.path.join(REPO_ROOT, 'cache_to_sqlite.py'),
                 '--cache', cache_path, '--db', db_path],
                capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn('3 symbols, 90 rows', proc.stdout)
            back = load_bars(db_path)
            self.assertEqual(back['symbols']['AAPL'],
                             _tiny_cache()['symbols']['AAPL'])


class GitignoreTestCase(unittest.TestCase):
    def test_bars_db_is_gitignored(self):
        with open(os.path.join(REPO_ROOT, '.gitignore')) as f:
            patterns = [line.strip() for line in f]
        self.assertIn('bars.db', patterns)


if __name__ == '__main__':
    unittest.main()
