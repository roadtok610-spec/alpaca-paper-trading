#!/usr/bin/env python3
"""Tests for issue #103 — PR #102 review nit: the committed issue-#92
report was hand-edited after generation (screen-runtime bullet
replaced the driver's placeholder; the issue-#101 sentence differed).

The measured screen figures are now driver inputs (CLI args whose
defaults are the Dec 10, 2026 measurement), the bullet is built by
screen_runtime_bullet(), and these tests pin the driver's output to
the committed report so a re-run reproduces it without hand edits.

Offline: reads the driver source and the committed report only; no
network, no orders, no live state. Run from the repo root:

    python3 -m unittest discover -s tests -t .
    python3 tests/test_issue103_report_reproducible.py
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import backtest_issue92_expanded as driver

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read(name):
    with open(os.path.join(ROOT, name)) as f:
        return f.read()


class TestScreenRuntimeBullet(unittest.TestCase):
    @unittest.skipUnless(
        os.path.exists(os.path.join(ROOT, 'backtest-issue92-expanded-universe.md')),
        'backtest result artifact moved to Drive (public-repo move 2026-12-20); restore locally to run this check')
    def test_default_bullet_matches_committed_report(self):
        self.assertIn(driver.screen_runtime_bullet(),
                      read('backtest-issue92-expanded-universe.md'))

    def test_measured_figures_are_parameters(self):
        # Counts must account for every symbol incl. the 2 banned
        # names (issue #144): 880 + 15 + 5 + 3 + 2 = 905.
        bullet = driver.screen_runtime_bullet(
            seconds=12.25, date='Jan 5, 2027', symbols=905, screened=880,
            no_data=15, stale=5, below_floor=3)
        self.assertIn('12.25s for the full 905-symbol screen', bullet)
        self.assertIn('(Jan 5, 2027, pre-market; 880 screened, 15 '
                      'no-data, 5 stale, 3 below the liquidity floor, '
                      '2 banned excluded)',
                      bullet)

    def test_no_placeholder_left_in_driver(self):
        self.assertNotIn('TBD', read('backtest_issue92_expanded.py'))

    @unittest.skipUnless(
        os.path.exists(os.path.join(ROOT, 'backtest-issue92-expanded-universe.md')),
        'backtest result artifact moved to Drive (public-repo move 2026-12-20); restore locally to run this check')
    def test_issue101_sentence_matches_report(self):
        sentence = 'filed as follow-up issue #101, not decided here.'
        self.assertIn(sentence,
                      read('backtest-issue92-expanded-universe.md'))
        # The driver builds the sentence from adjacent string literals;
        # normalize whitespace/quotes before comparing.
        src = read('backtest_issue92_expanded.py')
        flat = ' '.join(src.replace("'", ' ').split())
        self.assertIn(sentence, flat)


if __name__ == '__main__':
    unittest.main()
