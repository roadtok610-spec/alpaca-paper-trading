#!/usr/bin/env python3
"""Issue #80: follow-up nit from the helper review of PR #77.

The committed backtest-walkforward-2024-2026.md still carried the
pre-#35 hardcoded verdict paragraph ("four positions bought in
Jan 2024 ... plus two 2026 entries ... zero trades in all of
2025"), so the committed report did not match what the fixed
write_report() generates. The report is regenerated with
``python3 backtest_walkforward.py --simulate`` on the adjusted
cache; only the verdict paragraph changes (the trade log is
byte-identical), and it now carries the generated narrative:
6 open positions named in entry order, 5 of them trimmed once
banking $+72.25, $-145.12 realized at a 25.0% win rate, and
zero trades in 2025.

Red/green (repo convention, issue #58): against main this file
fails -- the hardcoded paragraph is still committed. It passes
once the regenerated report replaces it.

Offline: no network, no orders, no live state. Run from the repo
root: python3 -m unittest discover -s tests -t .
"""
import os
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class WalkforwardReportTestCase(unittest.TestCase):
    @unittest.skipUnless(
        os.path.exists(os.path.join(HERE, 'backtest-walkforward-2024-2026.md')),
        'backtest result artifact moved to Drive (public-repo move 2026-12-20); restore locally to run this check')
    def test_committed_report_carries_generated_verdict(self):
        with open(os.path.join(
                HERE, 'backtest-walkforward-2024-2026.md')) as f:
            text = f.read()
        section = text[text.index('## How to read the verdict'):]
        # The pre-#35 hardcoded phrasing is gone.
        self.assertNotIn('four positions bought in Jan 2024', section)
        self.assertNotIn('plus two 2026 entries', section)
        self.assertNotIn('zero trades in all of 2025', section)
        self.assertNotIn('-$145.12 realized, win rate 25%,', section)
        # The generated narrative (write_report, issue #35) is in.
        self.assertIn(
            '6 open positions (LLY, MCK, WRB, ORLY, CAH, TSCO)',
            section)
        self.assertIn('5 of them trimmed once, banking $+72.25',
                      section)
        self.assertIn('$-145.12 realized, win rate 25.0%', section)
        self.assertIn('zero trades in 2025', section)


if __name__ == '__main__':
    unittest.main()
