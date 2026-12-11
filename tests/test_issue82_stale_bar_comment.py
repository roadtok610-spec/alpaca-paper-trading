#!/usr/bin/env python3
"""Issue #82: follow-up nit from the helper review of PR #81.

screen.py's stale-feed comment said a feed that stopped 3-5 trading
days ago "still has >=21 bars in-window and would otherwise be
scored". That threshold predates the screen floor change: since
issue #58 / PR #81 the screen scores only with >=23 completed bars
(score_symbol_bars), so the comment must say 23, not 21. Comment
only, no code change. (The >=21 mentions in the backtest drivers are
the raw score_bars floor and stay correct.)

Red/green (repo convention, issue #58): against main this file
fails — screen.py still says ">=21 bars in-window". It passes once
the comment says ">=23 bars in-window".

Offline: no network, no orders, no live state. Run from the repo
root: python3 -m unittest discover -s tests -t .
"""
import os
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class StaleBarCommentTestCase(unittest.TestCase):
    def test_stale_comment_names_the_23_bar_floor(self):
        with open(os.path.join(HERE, 'screen.py')) as f:
            text = f.read()
        # The old wording named the pre-#58 floor.
        self.assertNotIn('>=21 bars in-window', text)
        # The stale-feed rationale now matches the 23-bar floor.
        self.assertIn('>=23 bars in-window', text)
        # The rest of the rationale is unchanged context.
        self.assertIn('stopped 3-5 trading days ago', text)


if __name__ == '__main__':
    unittest.main()
