#!/usr/bin/env python3
"""Issue #122, strengthened per issue #168 (PR #167 review nits).

The volatility medians cited in backtest-issue54-crypto-spread.md
(BTC 3.49% / ETH 4.91% / equities 2.40%) reproduce only when
backtest_walkforward_combined._atr_map runs over the full cache
(bars from 2023-11-01) and the result is then filtered to the
2024-01-01..2026-12-04 window. Truncating the bars to the window
first shifts the medians at the second decimal (BTC 3.47% /
ETH 4.90% / equities 2.41%). The report must state the pre-window
warmup so the citation is self-contained.

Issue #168 nits addressed here:
1. Adjacency: the warmup clause is pinned to the SAME paragraph as
   the medians citation, not merely somewhere in the file — the
   clause drifting to another paragraph (or 2023-11-01 turning up
   elsewhere) now fails.
2. The then-filtered / <=0.02pt half of the clause is pinned too,
   and the pins are looser patterns (keyword proximity, not exact
   phrases) so ordinary rewording survives while dropping the
   substance fails.

Offline: no network, no orders, no live state. Run from the repo
root: python3 -m unittest discover -s tests -t .
"""
import os
import re
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# The medians citation itself: figures are data, pinned exactly, but
# spacing/punctuation between them is not.
MEDIANS = re.compile(r'3\.49%\s*\(BTC\).{0,20}4\.91%\s*\(ETH\)')

# Substance pins for the warmup clause, as keyword-proximity patterns
# rather than exact phrases, so rewording survives (issue #168 nit 2).
CLAUSE_PINS = {
    'warmup on pre-window bars': re.compile(
        r'(warm\w*\s+up|warmup).{0,80}pre-window'
        r'|pre-window.{0,80}(warm\w*\s+up|warmup)', re.IGNORECASE),
    'cache start 2023-11-01': re.compile(r'2023-11-01'),
    'then filtered to the window': re.compile(
        r'filter\w*.{0,40}\bwindow\b', re.IGNORECASE),
    'truncation shifts medians by <=0.02pt': re.compile(
        r'truncat\w*.{0,120}(?:≤|<=)\s*0\.02\s*(?:pt|percentage points?)',
        re.IGNORECASE),
}


def paragraphs(text):
    """Whitespace-normalized paragraphs (blank-line separated)."""
    return [' '.join(p.split()) for p in re.split(r'\n\s*\n', text)]


def check_warmup_clause(text):
    """Return a list of problems; empty means the clause is pinned
    in the same paragraph as the medians citation."""
    medians_paras = [p for p in paragraphs(text) if MEDIANS.search(p)]
    if not medians_paras:
        return ['medians citation (3.49% BTC / 4.91% ETH) not found']
    problems = []
    for name, pattern in CLAUSE_PINS.items():
        if not any(pattern.search(p) for p in medians_paras):
            problems.append(
                '%s: not stated in the medians paragraph' % name)
    return problems


class AtrWarmupNoteTestCase(unittest.TestCase):
    @unittest.skipUnless(
        os.path.exists(os.path.join(HERE, 'backtest-issue54-crypto-spread.md')),
        'backtest result artifact moved to Drive (public-repo move 2026-12-20); restore locally to run this check')
    def test_report_states_atr_warmup_next_to_medians(self):
        with open(os.path.join(HERE, 'backtest-issue54-crypto-spread.md')) as f:
            problems = check_warmup_clause(f.read())
        self.assertEqual(problems, [])

    def test_clause_in_another_paragraph_fails(self):
        # The pre-#168 anywhere-in-file asserts would pass this: every
        # substring is present, but the clause has drifted away from
        # the citation it belongs to.
        text = (
            'Volatility: median ATR(14)/close 3.49% (BTC) / 4.91% (ETH).\n'
            '\n'
            'Method note: warmed up on pre-window cache bars from '
            '2023-11-01, then filtered to the window; truncating first '
            'shifts these medians by ≤0.02pt.\n')
        problems = check_warmup_clause(text)
        self.assertEqual(len(problems), len(CLAUSE_PINS))

    def test_reworded_clause_still_passes(self):
        # Same substance, different wording/order: the looser pins
        # must survive ordinary rewording.
        text = (
            'Daily volatility (median ATR(14)/close 3.49% (BTC) / '
            '4.91% (ETH); the ATR uses a pre-window warmup over the '
            'full cache starting 2023-11-01 and is filtered down to '
            'the sim window afterwards — truncating to the window '
            'first would move the medians by <= 0.02 pt).\n')
        self.assertEqual(check_warmup_clause(text), [])

    def test_dropped_shift_bound_fails(self):
        text = (
            'Daily volatility (median ATR(14)/close 3.49% (BTC) / '
            '4.91% (ETH), warmed up on pre-window cache bars from '
            '2023-11-01, then filtered to the window).\n')
        problems = check_warmup_clause(text)
        self.assertEqual(
            problems,
            ['truncation shifts medians by <=0.02pt: '
             'not stated in the medians paragraph'])


if __name__ == '__main__':
    unittest.main()
