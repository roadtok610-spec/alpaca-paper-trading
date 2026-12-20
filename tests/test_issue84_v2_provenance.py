#!/usr/bin/env python3
"""Issue #84: committed combined report V2 section vs current caches.

The helper review of PR #81 regenerated the combined report and got
V2 at 33 buys / -0.06% vs the committed 63 buys / +0.12%, with no
way to tell which cache state produced the committed figures.
Reconciliation (Dec 11 2026): regenerating from the live caches
reproduces V2 exactly (63 buys, +0.12%, realized +$3.14; D1 also
exact at $2,613.04 / +$613.91 / 1,078 buys, trade logs
byte-identical). The data/caches branch carries no
news_cache_2024_2026.json at all, so V2 cannot be regenerated from
that branch alone — a different/absent news cache is the divergence.

Fix: write_report() now records cache provenance (news-cache
day-key count + SHA-256 of both caches) in the generated report,
and the committed report is regenerated from the live caches (only
three +1 candidate-evaluation counters move, from the #58 screen
floor alignment; every headline figure is unchanged).

Red/green (repo convention, issue #58): against main this file
fails — cache_provenance_lines does not exist and the committed
report has no provenance line. Offline: no network, no orders.
Run from the repo root: python3 -m unittest discover -s tests -t .
"""
import hashlib
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

from backtest_walkforward_combined import (  # noqa: E402
    cache_provenance_lines, file_sha256)

NEWS_SHA = ('a33b4a3033db4b918d986f3cdc0a23fbef4c37352884d32acdf8'
            'ecd80329a5bc')
BARS_SHA = ('5a6aa145157638cca111760a5b70ac4945727adebfd231ca337'
            '4399ad8683d41')


class ProvenanceTestCase(unittest.TestCase):
    def test_lines_pin_day_keys_and_hashes(self):
        lines = cache_provenance_lines(634, NEWS_SHA, BARS_SHA)
        self.assertEqual(len(lines), 1)
        self.assertIn('634 day-keys', lines[0])
        self.assertIn(NEWS_SHA, lines[0])
        self.assertIn(BARS_SHA, lines[0])
        self.assertIn('data/caches', lines[0])

    def test_file_sha256_matches_hashlib(self):
        with tempfile.NamedTemporaryFile(delete=False) as f:
            f.write(b'cache-bytes')
            path = f.name
        try:
            self.assertEqual(file_sha256(path),
                             hashlib.sha256(b'cache-bytes').hexdigest())
        finally:
            os.unlink(path)

    @unittest.skipUnless(
        os.path.exists(os.path.join(
            HERE, 'backtest-walkforward-2026-12-05-combined.md')),
        'backtest report moved to Drive (public-repo move '
        '2026-12-20); restore locally to run this check')
    def test_committed_report_carries_provenance_and_v2(self):
        with open(os.path.join(
                HERE, 'backtest-walkforward-2026-12-05-combined.md')) as f:
            text = f.read()
        # V2 figures reproduced from the live caches (issue #84).
        self.assertIn('| Buys | 62 | 63 |', text)
        self.assertIn('| Total return | +7.15% | +0.12% |', text)
        # The cache state that produced them is recorded.
        self.assertIn('Cache provenance (issue #84): news cache '
                      '634 day-keys', text)
        self.assertIn(NEWS_SHA, text)
        self.assertIn(BARS_SHA, text)


if __name__ == '__main__':
    unittest.main()
