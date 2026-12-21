#!/usr/bin/env python3
"""Tests for issue #104 — PR #102 review nit: "954 of 977 candidates"
(PR body) vs "Candidates: 983" (universe_smallcap.txt header).
(Those three figures are as recorded when #104 was filed, issue
#185; the assertions below derive the current counts from the
header, so a regenerated universe does not need this docstring
edited — only its historical context dated.)

The floor-tested subset is the total candidate count minus those with
no usable bars. The issue-#92 report and its driver must spell out that
denominator, so the tested count and the total do not read as a
contradiction, and a re-run reproduces the report.

The expected counts and clarifying phrase are derived from the slice
header (issue #146), not pinned to one snapshot: regenerating the
universe with different counts passes as long as the header, report,
and driver are updated consistently.

Offline: reads the slice header, the driver source, and the committed
report only; no network, no orders, no live state. Run from repo root:

    python3 -m unittest discover -s tests -t .
    python3 tests/test_issue104_candidate_counts.py
"""
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def parse_counts(header_text):
    """(total, passed, failed, no_bars) from the slice header."""
    m = re.search(r'# Candidates: (\d+); passed floor: (\d+); '
                  r'failed floor: (\d+); no usable bars: (\d+)\.',
                  header_text)
    if m is None:
        raise AssertionError('candidate-count header not found')
    return tuple(int(g) for g in m.groups())


def clarifying_phrase(total, passed, failed, no_bars):
    """The denominator sentence both the report and driver must carry,
    built from the header counts so it tracks a regenerated universe."""
    return (f'{failed} of the {passed + failed} floor-tested '
            f'candidates failed it; {total} candidates in total, '
            f'{no_bars} had no usable bars and were excluded before '
            f'the floor test, {passed} passed')


def read(name):
    with open(os.path.join(ROOT, name)) as f:
        return f.read()


def flat(text):
    """Collapse whitespace and string-literal quote breaks.

    Both quote characters are stripped (issue #146): the driver builds
    the sentence from adjacent literals, and a formatter flipping them
    between single and double quotes must not break the comparison.
    Accepted side effect (issue #185): an apostrophe inside a word is
    also stripped, so a contraction flattens to two words ("don't" ->
    "don t"); harmless for the denominator phrase, pinned by test.
    """
    return ' '.join(text.replace("'", ' ').replace('"', ' ').split())


class TestCandidateCounts(unittest.TestCase):
    def phrase(self):
        return clarifying_phrase(*parse_counts(
            read('universe_smallcap.txt')))

    def test_slice_header_arithmetic(self):
        total, passed, failed, no_bars = parse_counts(
            read('universe_smallcap.txt'))
        # Relationships, not a pinned snapshot: the floor-tested subset
        # (passed + failed, the report's denominator) plus the no-bars
        # exclusions must account for every candidate.
        self.assertEqual(passed + failed + no_bars, total)
        self.assertGreater(passed + failed, 0)
        self.assertGreaterEqual(min(passed, failed, no_bars), 0)

    def test_phrase_derives_from_counts(self):
        # Synthetic counts: the phrase follows the header, so a
        # regenerated universe only needs header/report/driver kept
        # consistent, not this test edited.
        self.assertEqual(
            clarifying_phrase(100, 80, 15, 5),
            '15 of the 95 floor-tested candidates failed it; '
            '100 candidates in total, 5 had no usable bars and were '
            'excluded before the floor test, 80 passed')

    def test_flat_strips_both_quote_styles(self):
        self.assertEqual(flat("\"23 of the \" '977 floor-tested'"),
                         '23 of the 977 floor-tested')

    def test_parse_counts_rejects_malformed_or_missing_header(self):
        # Issue #185: only the real header was exercised; a missing,
        # malformed, or field-reordered header must raise, not
        # silently parse the wrong numbers.
        for bad in ('# no counts here',
                    '# Candidates: 983; passed floor: 954.',
                    '# passed floor: 954; Candidates: 983; '
                    'failed floor: 23; no usable bars: 6.',
                    '# Candidates: x; passed floor: 954; '
                    'failed floor: 23; no usable bars: 6.'):
            with self.assertRaises(AssertionError, msg=bad):
                parse_counts(bad)

    def test_flat_contraction_behaviour_pinned(self):
        # Issue #185: accepted behaviour, pinned so a change is a
        # deliberate one.
        self.assertEqual(flat("don't"), 'don t')

    @unittest.skipUnless(
        os.path.exists(os.path.join(ROOT, 'backtest-issue92-expanded-universe.md')),
        'backtest result artifact moved to Drive (public-repo move 2026-12-20); restore locally to run this check')
    def test_report_clarifies_denominator(self):
        self.assertIn(self.phrase(), flat(read(
            'backtest-issue92-expanded-universe.md')))

    def test_driver_clarifies_denominator(self):
        # The driver builds the sentence from adjacent string literals;
        # normalize before comparing so a re-run reproduces the report.
        self.assertIn(self.phrase(), flat(read(
            'backtest_issue92_expanded.py')))

    @unittest.skipUnless(
        os.path.exists(os.path.join(ROOT, 'backtest-issue92-expanded-universe.md')),
        'backtest result artifact moved to Drive (public-repo move 2026-12-20); restore locally to run this check')
    def test_unclarified_wording_gone(self):
        _total, passed, failed, _no_bars = parse_counts(
            read('universe_smallcap.txt'))
        bare = f'{failed} of {passed + failed} candidates failed it'
        for name in ('backtest-issue92-expanded-universe.md',
                     'backtest_issue92_expanded.py'):
            self.assertNotIn(bare, flat(read(name)), name)


if __name__ == '__main__':
    unittest.main()
