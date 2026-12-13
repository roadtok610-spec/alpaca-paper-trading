#!/usr/bin/env python3
"""Tests for issue #104 — PR #102 review nit: "954 of 977 candidates"
(PR body) vs "Candidates: 983" (universe_smallcap.txt header).

977 is the floor-tested subset: 983 candidates in total, minus 6 with
no usable bars; of the 977 tested, 954 passed the floor and 23 failed.
The issue-#92 report and its driver must say so, so the two numbers
do not read as a contradiction, and a re-run reproduces the report.

Offline: reads the slice header, the driver source, and the committed
report only; no network, no orders, no live state. Run from repo root:

    python3 -m unittest discover -s tests -t .
    python3 tests/test_issue104_candidate_counts.py
"""
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# The clarifying phrase both the report and the driver must carry.
PHRASE = ('23 of the 977 floor-tested candidates failed it '
          '(983 candidates in total; 6 had no usable bars and were '
          'excluded before the floor test, 954 passed)')


def read(name):
    with open(os.path.join(ROOT, name)) as f:
        return f.read()


def flat(text):
    """Collapse whitespace and string-literal quote breaks."""
    return ' '.join(text.replace("'", ' ').split())


class TestCandidateCounts(unittest.TestCase):
    def test_slice_header_arithmetic(self):
        m = re.search(r'# Candidates: (\d+); passed floor: (\d+); '
                      r'failed floor: (\d+); no usable bars: (\d+)\.',
                      read('universe_smallcap.txt'))
        self.assertIsNotNone(m, 'candidate-count header not found')
        total, passed, failed, no_bars = (int(g) for g in m.groups())
        self.assertEqual((total, passed, failed, no_bars),
                         (983, 954, 23, 6))
        # 977 = floor-tested subset; the report's denominator.
        self.assertEqual(passed + failed, 977)
        self.assertEqual(passed + failed + no_bars, total)

    def test_report_clarifies_denominator(self):
        self.assertIn(PHRASE, flat(read(
            'backtest-issue92-expanded-universe.md')))

    def test_driver_clarifies_denominator(self):
        # The driver builds the sentence from adjacent string literals;
        # normalize before comparing so a re-run reproduces the report.
        self.assertIn(PHRASE, flat(read('backtest_issue92_expanded.py')))

    def test_unclarified_wording_gone(self):
        for name in ('backtest-issue92-expanded-universe.md',
                     'backtest_issue92_expanded.py'):
            self.assertNotIn('23 of 977 candidates failed it',
                             flat(read(name)), name)


if __name__ == '__main__':
    unittest.main()
