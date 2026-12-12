#!/usr/bin/env python3
"""Issue #88: verdict.py docstring names which driver/report.

Follow-up nit from the helper review of PR #87. The
`classify_cost_verdict` docstring said the #32 verdict rules live in
`backtest-issue32-costs.md:82-86` — "the report the driver appends
results to" — which is ambiguous about which driver/report: the rules
live in the #32 report, which the #32 driver
(backtest_issue32_costs.py, REPORT = backtest-issue32-costs.md)
appends to, while the #54 driver appends to the #54 report
(backtest-issue54-crypto-spread.md). The docstring now says "the #32
report" (and names the #32 driver) for precision.

Red/green: on main the ambiguous phrase is present and "#32 report"
is absent from the docstring, so these tests fail; they pass once
the docstring is fixed. Wording only — no behavior change.

Offline: no network, no orders, no live state. Run from the repo
root: python3 -m unittest discover -s tests -t .
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import verdict


class TestClassifyCostVerdictDocstring(unittest.TestCase):
    def test_docstring_names_the_issue32_report(self):
        doc = verdict.classify_cost_verdict.__doc__
        self.assertIn('backtest-issue32-costs.md:82-86', doc)
        self.assertIn('the #32 report', doc)

    def test_docstring_drops_ambiguous_driver_phrase(self):
        doc = verdict.classify_cost_verdict.__doc__
        self.assertNotIn('the report the driver appends', doc)


if __name__ == '__main__':
    unittest.main()
