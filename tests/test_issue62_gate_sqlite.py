"""Issue #62: the release gate must test the SQLite data path.

The harness takes the SQLite path whenever bars.db (built Dec 8, 2026:
522 symbols, 402,514 rows) sits next to the adjusted JSON — true of any
checkout where the DB has been built, including the live dir, though no
live component reads bars.db (trade.py fetches live bars from the Alpaca
API; screen.py/analyze.py do not reference SQLite). The release
procedure's worktree copy list named only the JSON caches, so the
regression gate exercised the JSON path the harness never takes in
practice. The fix is a procedure change (RELEASES.md copy list), and
these tests guard both halves of it:

1. The doc half: RELEASES.md's copy list names bars.db, with the
   rationale that the gate must exercise the SQLite path.
2. The mechanism half: copying bars.db next to the adjusted JSON is
   actually what switches the gate driver to SQLite — load_cache()
   returns 'sqlite' and precompute() is identical to the JSON path.

Red/green scope (issue #113, PR #109 review nit): only 2 of the 5
tests in this file fail without PR #109's RELEASES.md copy-list
change — the two doc tests naming bars.db and its rationale. The
other three pass on pre-#109 main because the mechanism predates
that PR: the JSON caches were already in the copy list, and
load_cache()'s sqlite preference / no-copy json fallback is pinned
by the pre-existing test_issue46_sqlite.py
(test_load_cache_prefers_sqlite_then_falls_back_to_json), not by
this file. Read "5 new tests" as 2 red/green doc guards plus 3
tests that already passed pre-change, not 5 red/green tests.

Offline and synthetic throughout: a tiny 3-symbol cache is built in a
temp dir, so no test touches the real 22 MB cache or any live state.
Run from the repo root: python3 -m unittest discover -s tests -t .
"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from sqlite_cache import build_db, load_cache
import backtest_walkforward_combined as bw

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _tiny_cache():
    """3 symbols x 30 bars — enough for precompute() (>= 21 bars)."""
    import datetime
    d0 = datetime.date(2024, 1, 2)
    symbols = {}
    for sym, base, step in (('SPY', 400.0, 0.21), ('AAPL', 180.0, 0.53),
                            ('MSFT', 350.0, 0.44)):
        bars = []
        for k in range(30):
            d = (d0 + datetime.timedelta(days=k)).isoformat()
            c = base + step * k
            bars.append([d, round(c - 0.4, 4), round(c + 0.6, 4),
                         round(c - 0.9, 4), round(c, 4), 1000 + 10 * k])
        symbols[sym] = bars
    return {'feed': 'iex (default) + split-adjusted',
            'fetched_at': '2026-12-05T02:56:26.544302+00:00',
            'symbols': symbols, 'splits_adjusted': []}


def _copy_list_paragraph():
    with open(os.path.join(HERE, 'RELEASES.md')) as f:
        text = f.read()
    # The paragraph is line-wrapped in the file; collapse whitespace
    # so the markers match regardless of wrapping.
    flat = ' '.join(text.split())
    start = flat.index('Copy the caches into the worktree first')
    end = flat.index('Delete the worktree when done.', start)
    return flat[start:end]


class ReleasesCopyListTestCase(unittest.TestCase):
    def test_copy_list_names_bars_db(self):
        para = _copy_list_paragraph()
        self.assertIn('bars.db', para)

    def test_copy_list_states_the_sqlite_path_rationale(self):
        para = _copy_list_paragraph()
        # The point of copying bars.db: without it the gate tests JSON
        # while the harness takes the SQLite path in any checkout where
        # bars.db has been built. If this rationale is dropped in a
        # later edit, the copy list looks like dead weight and someone
        # will "clean it up" — the rationale is the guard. The old
        # "live bot runs on SQLite" wording (issue #111) must not
        # return: no live component reads bars.db.
        self.assertIn('harness takes the SQLite path', para)
        self.assertIn('No live component reads', para)
        self.assertNotIn('live bot runs on', para)

    def test_copy_list_still_names_the_json_caches(self):
        para = _copy_list_paragraph()
        # bars.db is added, not substituted: the JSON cache stays the
        # freshness authority the drivers verify first.
        for name in ('bars_cache_2024_2026.json',
                     'bars_cache_2024_2026_adj.json',
                     'bars_cache_2024_2026_adj.manifest.json',
                     'news_cache_2024_2026.json'):
            self.assertIn(name, para)


class WorktreeCopySwitchesPathTestCase(unittest.TestCase):
    """Simulate the gate's worktree setup: adj JSON + bars.db copied
    in, nothing else. The driver must then take the SQLite path."""

    def test_bars_db_next_to_json_switches_load_to_sqlite(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = os.path.join(tmp, 'bars_cache_2024_2026_adj.json')
            with open(cache_path, 'w') as f:
                json.dump(_tiny_cache(), f)
            db_path = os.path.join(tmp, 'bars.db')
            build_db(cache_path, db_path)
            cache, source = load_cache(cache_path)
            self.assertEqual(source, 'sqlite')
            self.assertEqual(set(cache['symbols']), {'SPY', 'AAPL', 'MSFT'})

    def test_sqlite_path_precompute_matches_json_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = os.path.join(tmp, 'bars_cache_2024_2026_adj.json')
            with open(cache_path, 'w') as f:
                json.dump(_tiny_cache(), f)
            db_path = os.path.join(tmp, 'bars.db')
            build_db(cache_path, db_path)
            from_sqlite, src = load_cache(cache_path)
            self.assertEqual(src, 'sqlite')
            os.remove(db_path)
            from_json, src = load_cache(cache_path)
            self.assertEqual(src, 'json')
        # Without bars.db the same worktree falls back to JSON and the
        # sim is identical — the gate's headline numbers are path-proof,
        # but only the bars.db copy makes the gate exercise the harness
        # path taken in practice.
        self.assertEqual(bw.precompute(from_sqlite),
                         bw.precompute(from_json))


if __name__ == '__main__':
    unittest.main()
