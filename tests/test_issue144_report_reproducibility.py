#!/usr/bin/env python3
"""Tests for issue #144 — follow-ups from the PR #142 review.

1. The measured screen figures had two sources of truth (the
   screen_runtime_bullet() signature and the argparse defaults), and
   the tests pinned only the function defaults: changing an argparse
   default alone would make a plain re-run diverge from the committed
   report with all tests green.
2. The bullet's conclusions ("the 200 extra names cost nothing
   measurable", "All 200 slice names returned fresh bars...") were
   baked in while the figures were parameters, so a fresh measurement
   would still emit the Dec 10, 2026 conclusions.
3. The counts did not add up: 706 screened + 11 no-data + 2 stale +
   0 below-floor = 719, not 721. The missing 2 are the banned names
   (TSLA/NVDA, excluded by screen.py before scoring) — the bullet
   must say so, and inconsistent counts must be rejected.

Offline: reads the driver and the committed report only; no network,
no orders, no live state. Run from the repo root:

    python3 -m unittest discover -s tests -t .
    python3 tests/test_issue144_report_reproducibility.py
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


class TestSingleSourceDefaults(unittest.TestCase):
    def test_argparse_defaults_fall_through_to_function_defaults(self):
        # A plain re-run (no CLI overrides) must emit exactly the
        # default bullet the committed report carries — there is no
        # second copy of the figures in the argparse defaults.
        args = driver.parse_args([])
        self.assertEqual(driver.screen_bullet_from_args(args),
                         driver.screen_runtime_bullet())
        self.assertIn(driver.screen_bullet_from_args(args),
                      read('backtest-issue92-expanded-universe.md'))

    def test_cli_overrides_reach_the_bullet(self):
        args = driver.parse_args([
            '--screen-runtime-seconds', '12.25',
            '--screen-date', 'Jan 5, 2027',
            '--screen-symbols', '905', '--screen-screened', '880',
            '--screen-no-data', '15', '--screen-stale', '5',
            '--screen-below-floor', '3', '--screen-banned', '2'])
        bullet = driver.screen_bullet_from_args(args)
        self.assertIn('12.25s for the full 905-symbol screen', bullet)
        self.assertIn('880 screened', bullet)


class TestBakedConclusions(unittest.TestCase):
    def test_default_bullet_keeps_dec10_conclusions(self):
        bullet = driver.screen_runtime_bullet()
        self.assertIn('the 200 extra names cost nothing measurable',
                      bullet)
        self.assertIn('All 200 slice names returned fresh bars and '
                      'passed the floor live.', bullet)

    def test_fresh_figures_do_not_emit_dec10_conclusions(self):
        bullet = driver.screen_runtime_bullet(
            seconds=30.0, date='Jan 5, 2027', symbols=905, screened=880,
            no_data=15, stale=5, below_floor=3, banned=2)
        self.assertNotIn('cost nothing measurable', bullet)
        self.assertNotIn('All 200 slice names', bullet)


class TestCountConsistency(unittest.TestCase):
    def test_default_counts_account_for_banned_names(self):
        # 706 + 11 + 2 + 0 + 2 banned (TSLA/NVDA) = 721.
        bullet = driver.screen_runtime_bullet()
        self.assertIn('2 banned excluded', bullet)

    def test_inconsistent_counts_rejected(self):
        with self.assertRaises(ValueError):
            driver.screen_runtime_bullet(
                symbols=721, screened=706, no_data=11, stale=2,
                below_floor=0, banned=0)


if __name__ == '__main__':
    unittest.main()
