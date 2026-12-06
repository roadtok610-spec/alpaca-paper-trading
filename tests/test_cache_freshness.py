"""Adjusted-bars-cache freshness: manifest + stale-cache refusal (#5).

Everything here is offline and synthetic: tiny raw/adjusted caches are
built in a temp dir, so no test touches the real 45 MB caches or any
live state. Run from the repo root with the standard library only:

    python3 -m unittest discover -s tests -t .
"""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cache_freshness
from cache_freshness import (StaleCacheError, check_adjusted_cache,
                             verify_adjusted_cache, verify_or_exit,
                             write_manifest)


def _write(path, obj):
    with open(path, 'w') as f:
        json.dump(obj, f)


def _tiny_cache(fetched_at, symbols=None):
    return {'feed': 'iex', 'fetched_at': fetched_at,
            'symbols': symbols or {
                'AAA': [['2026-12-01', 100.0, 101.0, 99.0, 100.0, 1000]]}}


class CacheFreshnessTestCase(unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.raw_path = os.path.join(self.tmp.name, 'raw.json')
        self.adj_path = os.path.join(self.tmp.name, 'adj.json')
        self.manifest_path = os.path.join(
            self.tmp.name, 'adj.manifest.json')

    def _fresh_pair(self, fetched_at='2026-12-05T02:56:26+00:00'):
        """Write matching raw + adjusted caches and a manifest for them."""
        _write(self.raw_path, _tiny_cache(fetched_at))
        _write(self.adj_path, _tiny_cache(fetched_at))
        return write_manifest(self.raw_path, self.adj_path,
                              self.manifest_path, splits_adjusted=0)

    def _check(self):
        return check_adjusted_cache(self.raw_path, self.adj_path,
                                    self.manifest_path)

    def test_fresh_manifest_passes(self):
        manifest = self._fresh_pair()
        self.assertEqual(manifest, self._check())
        self.assertEqual(manifest['splits_adjusted'], 0)
        self.assertEqual(
            manifest['raw_cache']['fetched_at'], '2026-12-05T02:56:26+00:00')
        self.assertEqual(manifest['raw_cache']['path'], 'raw.json')
        self.assertEqual(manifest['adjusted_cache']['path'], 'adj.json')

    def test_raw_refetch_is_stale(self):
        self._fresh_pair()
        # The raw cache is re-fetched (new bar appended) after adjustment.
        raw = _tiny_cache('2026-12-06T02:56:26+00:00')
        raw['symbols']['AAA'].append(
            ['2026-12-02', 101.0, 102.0, 100.0, 101.0, 1100])
        _write(self.raw_path, raw)
        with self.assertRaises(StaleCacheError) as ctx:
            self._check()
        self.assertIn('raw cache', str(ctx.exception))
        self.assertIn('adjust_splits.py', str(ctx.exception))

    def test_adjusted_change_is_stale(self):
        self._fresh_pair()
        _write(self.adj_path, _tiny_cache('2026-12-05T02:56:26+00:00',
                                          {'AAA': [['2026-12-01', 1.0, 1.0,
                                                    1.0, 1.0, 1]]}))
        with self.assertRaises(StaleCacheError) as ctx:
            self._check()
        self.assertIn('adjusted cache', str(ctx.exception))

    def test_missing_manifest_fails(self):
        _write(self.raw_path, _tiny_cache('2026-12-05T02:56:26+00:00'))
        _write(self.adj_path, _tiny_cache('2026-12-05T02:56:26+00:00'))
        with self.assertRaises(StaleCacheError) as ctx:
            self._check()
        self.assertIn('no manifest', str(ctx.exception))
        self.assertIn('adjust_splits.py', str(ctx.exception))

    def test_malformed_manifest_fails(self):
        self._fresh_pair()
        with open(self.manifest_path, 'w') as f:
            f.write('{not json')
        with self.assertRaises(StaleCacheError):
            self._check()
        with open(self.manifest_path, 'w') as f:
            json.dump({'unexpected': 'shape'}, f)
        with self.assertRaises(StaleCacheError):
            self._check()

    def test_missing_raw_cache_fails(self):
        self._fresh_pair()
        os.remove(self.raw_path)
        with self.assertRaises(StaleCacheError) as ctx:
            self._check()
        self.assertIn('raw cache', str(ctx.exception))

    def test_missing_adjusted_cache_fails(self):
        self._fresh_pair()
        os.remove(self.adj_path)
        with self.assertRaises(StaleCacheError) as ctx:
            self._check()
        self.assertIn('adjusted cache', str(ctx.exception))

    def test_regenerate_clears_stale(self):
        # Acceptance criterion for #5: stale -> regenerate -> fresh.
        self._fresh_pair()
        raw = _tiny_cache('2026-12-06T02:56:26+00:00')
        raw['symbols']['AAA'].append(
            ['2026-12-02', 101.0, 102.0, 100.0, 101.0, 1100])
        _write(self.raw_path, raw)
        with self.assertRaises(StaleCacheError):
            self._check()
        write_manifest(self.raw_path, self.adj_path,
                       self.manifest_path, splits_adjusted=0)
        self.assertEqual(self._check()['raw_cache']['fetched_at'],
                         '2026-12-06T02:56:26+00:00')

    def test_custom_cache_path_skips_check(self):
        # A --cache pointing elsewhere is the caller's explicit choice:
        # no manifest covers it, so the check skips with a note.
        other = os.path.join(self.tmp.name, 'other.json')
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            result = verify_adjusted_cache(
                other, self.raw_path, self.adj_path, self.manifest_path)
        self.assertIsNone(result)
        self.assertIn('skipped', err.getvalue())

    def test_default_cache_path_is_checked(self):
        self._fresh_pair()
        manifest = verify_adjusted_cache(
            self.adj_path, self.raw_path, self.adj_path,
            self.manifest_path)
        self.assertEqual(manifest['splits_adjusted'], 0)

    def test_verify_or_exit_exits_2_on_stale(self):
        _write(self.raw_path, _tiny_cache('2026-12-05T02:56:26+00:00'))
        _write(self.adj_path, _tiny_cache('2026-12-05T02:56:26+00:00'))
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            with self.assertRaises(SystemExit) as ctx:
                verify_or_exit(self.adj_path, self.raw_path,
                               self.adj_path, self.manifest_path)
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn('ERROR: stale adjusted bars cache', err.getvalue())


class AdjustSplitsIntegrationTestCase(unittest.TestCase):
    """The real adjust_splits.py writes the manifest, and re-running it
    after the raw cache changes clears the stale check."""

    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.raw_path = os.path.join(self.tmp.name, 'raw.json')
        self.adj_path = os.path.join(self.tmp.name, 'adj.json')
        self.manifest_path = os.path.join(
            self.tmp.name, 'adj.manifest.json')
        self.detected_path = os.path.join(
            self.tmp.name, 'splits_detected.json')

    def _run_adjust(self):
        import adjust_splits
        adjust_splits.SRC = self.raw_path
        adjust_splits.DST = self.adj_path
        adjust_splits.DETECTED = self.detected_path
        adjust_splits.MANIFEST = self.manifest_path
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            adjust_splits.main()
        return out.getvalue()

    def test_adjust_writes_manifest_and_regenerate_clears(self):
        # AAA gaps 100 -> 50 overnight: a clean 2:1 split.
        _write(self.raw_path, _tiny_cache('2026-12-05T02:56:26+00:00', {
            'AAA': [['2026-12-01', 100.0, 101.0, 99.0, 100.0, 1000],
                    ['2026-12-02', 50.0, 51.0, 49.0, 50.0, 2000]]}))
        self._run_adjust()
        with open(self.adj_path) as f:
            adj = json.load(f)
        # The pre-split bar was halved; the split-day bar is untouched.
        self.assertEqual(adj['symbols']['AAA'][0][:5],
                         ['2026-12-01', 50.0, 50.5, 49.5, 50.0])
        manifest = check_adjusted_cache(
            self.raw_path, self.adj_path, self.manifest_path)
        self.assertEqual(manifest['splits_adjusted'], 1)

        # Re-fetch the raw cache (a new bar) -> stale ...
        with open(self.raw_path) as f:
            raw = json.load(f)
        raw['symbols']['AAA'].append(
            ['2026-12-03', 51.0, 52.0, 50.0, 51.0, 2100])
        raw['fetched_at'] = '2026-12-06T02:56:26+00:00'
        _write(self.raw_path, raw)
        with self.assertRaises(StaleCacheError):
            check_adjusted_cache(self.raw_path, self.adj_path,
                                 self.manifest_path)
        # ... and re-running adjust_splits.py (regenerate) clears it.
        self._run_adjust()
        manifest = check_adjusted_cache(
            self.raw_path, self.adj_path, self.manifest_path)
        self.assertEqual(manifest['raw_cache']['fetched_at'],
                         '2026-12-06T02:56:26+00:00')
        self.assertEqual(manifest['splits_adjusted'], 1)


if __name__ == '__main__':
    unittest.main()
