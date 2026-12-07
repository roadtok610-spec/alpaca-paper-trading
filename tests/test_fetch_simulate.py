"""Fetch-then-simulate path must not silently use unadjusted bars (#24, #29).

Before the fix, `fetch_all()` in backtest_risk_shell.py and
backtest_risk_shell_plus5.py wrote freshly fetched UNADJUSTED bars to the
adjusted-cache path, and main() skipped verify_or_exit() whenever the run
had just fetched -- so `--fetch --simulate` simulated on unadjusted bars
with no warning. After the fix the fetch writes to the raw-cache path,
the run adjusts the fresh bars immediately, and verify_or_exit() runs on
every simulate, fetch or not.

backtest_walkforward.py had the same bug class live after #24 (issue
#29): its default cache was the UNADJUSTED bars_cache_2024_2026.json and
its main() never called verify_or_exit() or adjust(). The fix mirrors
#24 exactly: the default cache is the adjusted one, the fetch writes the
raw cache and adjusts it immediately, and verify_or_exit() runs on every
simulate.

Everything here is offline and synthetic: a tiny raw cache with a clean
2:1 split is built in a temp dir, the network fetch is stubbed, and no
test touches the real 45 MB caches or any live state. Run from the repo
root with the standard library only:

    python3 -m unittest discover -s tests -t .
"""
import contextlib
import importlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import adjust_splits
from cache_freshness import check_adjusted_cache


def _write(path, obj):
    with open(path, 'w') as f:
        json.dump(obj, f)


def _raw_cache_with_split(fetched_at='2026-12-06T02:56:26+00:00'):
    """Tiny raw cache: AAA halves 100 -> 50 overnight, a clean 2:1 split."""
    return {'feed': 'iex', 'fetched_at': fetched_at,
            'symbols': {
                'AAA': [['2026-12-01', 100.0, 101.0, 99.0, 100.0, 1000],
                        ['2026-12-02', 50.0, 51.0, 49.0, 50.0, 2000]],
                'SPY': [['2026-12-01', 100.0, 101.0, 99.0, 100.0, 1000],
                        ['2026-12-02', 101.0, 102.0, 100.0, 101.0, 1100]]}}


class FetchSimulateTestCase(unittest.TestCase):
    """The fetch-then-simulate flow through the scripts' main()."""

    MODULES = ('backtest_risk_shell', 'backtest_risk_shell_plus5',
               'backtest_walkforward')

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
        self.seen_caches = []
        self.report_calls = []

    def _stub_fetch(self, mod):
        """Stand-in for the network fetch: write the split raw cache."""
        def _fetch():
            _write(mod.RAW_CACHE, _raw_cache_with_split())
            return None
        return _fetch

    def _run_main(self, mod_name, argv):
        mod = importlib.import_module(mod_name)

        def _simulate(cache):
            self.seen_caches.append(cache)
            return {}

        def _write_report(res, cache):
            self.report_calls.append((res, cache))

        patches = mock.patch.multiple(
            mod, RAW_CACHE=self.raw_path, CACHE=self.adj_path,
            DETECTED=self.detected_path, MANIFEST=self.manifest_path,
            fetch_all=self._stub_fetch(mod), simulate=_simulate,
            write_report=_write_report)
        out = io.StringIO()
        err = io.StringIO()
        with patches, mock.patch.object(sys, 'argv', argv), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            mod.main()
        return out.getvalue(), err.getvalue()

    def test_fetch_then_simulate_uses_adjusted_bars(self):
        # Acceptance: a simulated fetch followed by simulate must not
        # silently use unadjusted bars.
        for name in self.MODULES:
            with self.subTest(script=name):
                self.seen_caches.clear()
                self.report_calls.clear()
                self._run_main(name, ['prog', '--fetch', '--simulate'])
                self.assertEqual(len(self.seen_caches), 1)
                cache = self.seen_caches[0]
                # The pre-split bar was halved; the split-day bar is not.
                self.assertEqual(cache['symbols']['AAA'][0][:5],
                                 ['2026-12-01', 50.0, 50.5, 49.5, 50.0])
                self.assertEqual(cache['symbols']['AAA'][1][:5],
                                 ['2026-12-02', 50.0, 51.0, 49.0, 50.0])
                # The adjusted cache verifies against the fresh raw cache.
                manifest = check_adjusted_cache(
                    self.raw_path, self.adj_path, self.manifest_path)
                self.assertEqual(manifest['splits_adjusted'], 1)
                with open(self.detected_path) as f:
                    detected = json.load(f)
                self.assertEqual(len(detected['splits_adjusted']), 1)
                self.assertEqual(len(self.report_calls), 1)

    def test_fetch_alone_leaves_consistent_cache(self):
        # The adjust runs on every fetch, not only when simulating, so a
        # later --simulate on the fetched cache passes verification.
        for name in self.MODULES:
            with self.subTest(script=name):
                self.seen_caches.clear()
                self._run_main(name, ['prog', '--fetch'])
                self.assertEqual(self.seen_caches, [])
                manifest = check_adjusted_cache(
                    self.raw_path, self.adj_path, self.manifest_path)
                self.assertEqual(manifest['splits_adjusted'], 1)

    def test_simulate_only_refuses_stale_cache(self):
        # verify_or_exit() is not bypassable: with no manifest, a plain
        # --simulate still refuses with exit 2 and never simulates.
        for name in self.MODULES:
            with self.subTest(script=name):
                self.seen_caches.clear()
                _write(self.raw_path, _raw_cache_with_split())
                _write(self.adj_path, _raw_cache_with_split())
                with self.assertRaises(SystemExit) as ctx:
                    self._run_main(name, ['prog', '--simulate'])
                self.assertEqual(ctx.exception.code, 2)
                self.assertEqual(self.seen_caches, [])

    def test_default_cache_is_adjusted(self):
        # Acceptance (issue #29): the default cache is the adjusted one
        # and the fetch target is the raw cache -- a bare --simulate must
        # never silently read unadjusted bars.
        for name in self.MODULES:
            with self.subTest(script=name):
                mod = importlib.import_module(name)
                self.assertEqual(os.path.basename(mod.CACHE),
                                 'bars_cache_2024_2026_adj.json')
                self.assertEqual(os.path.basename(mod.RAW_CACHE),
                                 'bars_cache_2024_2026.json')
                self.assertEqual(os.path.basename(mod.DETECTED),
                                 'splits_detected.json')
                self.assertTrue(os.path.basename(mod.MANIFEST).endswith(
                    '.manifest.json'))


class AdjustFunctionTestCase(unittest.TestCase):
    """adjust_splits.adjust() as a callable (issue #24 refactor)."""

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

    def test_adjust_returns_splits_and_writes_verifiable_cache(self):
        _write(self.raw_path, _raw_cache_with_split())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            splits, gaps, manifest = adjust_splits.adjust(
                self.raw_path, self.adj_path, self.detected_path,
                self.manifest_path)
        self.assertEqual(len(splits), 1)
        self.assertEqual(splits[0][:3], ('AAA', '2026-12-02', 0.5))
        self.assertEqual(gaps, [])
        self.assertEqual(manifest['splits_adjusted'], 1)
        with open(self.adj_path) as f:
            adj = json.load(f)
        self.assertEqual(adj['symbols']['AAA'][0][:5],
                         ['2026-12-01', 50.0, 50.5, 49.5, 50.0])
        self.assertEqual(
            check_adjusted_cache(self.raw_path, self.adj_path,
                                 self.manifest_path)['splits_adjusted'], 1)


if __name__ == '__main__':
    unittest.main()
