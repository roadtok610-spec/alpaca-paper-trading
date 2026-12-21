#!/usr/bin/env python3
"""Issue #60: follow-up nits from the helper review of PR #55.

PR #55's body claimed "the #32 verdict rules were already pre-registered
in issue #32 itself". They were not: the SURVIVES / MARGINAL /
DOES NOT SURVIVE thresholds live only in `backtest-issue32-costs.md`
lines 82-86 — the report the driver appends results to — written
before the run, but not in the issue. Issue #54 inherited the same
gap: it applied those rules without ever stating them numerically.

This PR corrects the record in three places:

1. `verdict.classify_cost_verdict` is the canonical home of the #32
   rules, so a report cannot restate them from memory. The issue #54
   driver's local `verdict()` now delegates to it.
2. The issue #54 report (and the driver that writes it) states the
   numeric rules in its Verdict section and cites the report file,
   not issue #32, as their home.
3. STRATEGY.md's pre-registration rule names the #32 case as a second
   motivating example (after #31).

Red/green (repo convention, issue #58): with main's code this file
fails at import — `classify_cost_verdict` does not exist — and the
doc tests fail against main's STRATEGY.md and issue #54 report.
The classifier tests pass once `verdict.py` carries the function;
the doc tests pass only after the STRATEGY.md and report edits.

Offline: no network, no orders, no live state. Run from the repo
root: python3 -m unittest discover -s tests -t .
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import backtest_issue54_crypto_spread as issue54
import verdict
from verdict import classify_cost_verdict

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Published nets (issue #32 report and issue #54 report). All four
# numbers are > 0 at base and at 2x, so both verdicts are SURVIVES.
ISSUE32 = (357.12, 100.34, 1078.46, 834.88)   # d1, d1_2x, va, va_2x
ISSUE54 = (362.72, 111.54, 1084.21, 846.39)   # d1, d1_2x, va, va_2x


class TestClassifyCostVerdict(unittest.TestCase):
    def test_issue54_published_numbers_survive(self):
        self.assertEqual(classify_cost_verdict(*ISSUE54), 'SURVIVES')

    def test_issue32_published_numbers_survive(self):
        self.assertEqual(classify_cost_verdict(*ISSUE32), 'SURVIVES')

    def test_marginal_when_2x_goes_nonpositive(self):
        # Base > 0 for both, D1 2x <= 0: MARGINAL, not SURVIVES.
        self.assertEqual(
            classify_cost_verdict(100.0, -5.0, 200.0, 50.0), 'MARGINAL')
        # 2x exactly 0 is <= 0, so still MARGINAL.
        self.assertEqual(
            classify_cost_verdict(100.0, 50.0, 200.0, 0.0), 'MARGINAL')

    def test_does_not_survive_when_base_goes_nonpositive(self):
        self.assertEqual(
            classify_cost_verdict(-10.0, -20.0, 200.0, 50.0),
            'DOES NOT SURVIVE')
        # Base exactly 0 is <= 0, so DOES NOT SURVIVE.
        self.assertEqual(
            classify_cost_verdict(0.0, 50.0, 200.0, 50.0),
            'DOES NOT SURVIVE')


class TestIssue54DriverDelegates(unittest.TestCase):
    def test_driver_verdict_agrees_with_classifier(self):
        # The driver's local verdict() was a second, unattributed copy
        # of the #32 rules; it now delegates to the canonical one.
        cases = (ISSUE32, ISSUE54,
                 (100.0, -5.0, 200.0, 50.0),
                 (100.0, 50.0, 200.0, 0.0),
                 (-10.0, -20.0, 200.0, 50.0),
                 (0.0, 50.0, 200.0, 50.0))
        for args in cases:
            self.assertEqual(issue54.verdict(*args),
                             classify_cost_verdict(*args), args)


class TestProvenanceDocs(unittest.TestCase):
    def _read(self, name):
        with open(os.path.join(HERE, name)) as f:
            return f.read()

    def test_strategy_pre_reg_rule_names_issue32_case(self):
        text = self._read('STRATEGY.md')
        start = text.index('Pre-registration rule')
        end = text.index('Red/green test convention')
        section = text[start:end]
        # The rule cites #31 as the motivating example; #32 is the
        # same gap and must be named there too (issue #60, nit 1).
        self.assertIn('backtest-issue32-costs.md:82-86', section)

    @unittest.skipUnless(
        os.path.exists(os.path.join(HERE, 'backtest-issue54-crypto-spread.md')),
        'backtest result artifact moved to Drive (public-repo move 2026-12-20); restore locally to run this check')
    def test_issue54_report_states_numeric_rules(self):
        text = self._read('backtest-issue54-crypto-spread.md')
        start = text.index('## Verdict')
        end = text.index('### Headline')
        section = text[start:end]
        # The old section leaned on a bare reference to issue #32,
        # which never stated the rules. It must state them.
        self.assertNotIn('against the issue #32 pre-registered rules',
                         section)
        self.assertIn('backtest-issue32-costs.md:82-86', section)
        self.assertIn('SURVIVES** if net realized P&L > 0 for both D1 '
                      'and V-A at the base case AND at the 2x stress',
                      section)
        self.assertIn('MARGINAL** if net realized P&L > 0 at the base '
                      'case but', section)
        self.assertIn('DOES NOT SURVIVE** if net realized P&L', section)
        # The verdict itself is unchanged.
        self.assertIn('**SURVIVES.** Net realized P&L at the base case: '
                      'D1 $+362.72, V-A $+1,084.21; at the 2x stress: '
                      'D1 $+111.54, V-A $+846.39.', section)

    def test_issue54_driver_no_longer_claims_issue32_rules(self):
        with open(os.path.join(
                HERE, 'backtest_issue54_crypto_spread.py')) as f:
            source = f.read()
        self.assertNotIn('rules from issue #32', source)
        self.assertNotIn('against the issue #32 pre-registered rules',
                         source)
        self.assertIn('backtest-issue32-costs.md:82-86', source)


if __name__ == '__main__':
    unittest.main()
