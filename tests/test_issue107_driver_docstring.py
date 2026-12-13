#!/usr/bin/env python3
"""Tests for issue #107 — driver docstring must not claim the news
pipeline watches universe.txt.

PR #102 review nit 5: backtest_issue92_expanded.py's docstring said
the live pipeline (#90/#91) watches universe.txt, so slice names flow
into the hourly digest once the PR merges. The mechanism is wrong:
news_ingest.py never reads universe.txt — it takes holdings from
state.json by default plus --symbols/--watchlist (the hourly run
passes holdings + screen top candidates). Slice names reach the
digest only when the screen surfaces them as top candidates (or they
are held), not by being added to a universe file.

Parsed via AST: importing the driver would pull in trade.py, which
these offline tests must not do.

    python3 tests/test_issue107_driver_docstring.py
"""
import ast
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _module_docstring(name):
    with open(os.path.join(ROOT, name)) as f:
        return ast.get_docstring(ast.parse(f.read())) or ''


class TestDriverDocstring(unittest.TestCase):
    def test_no_universe_watch_claim(self):
        doc = _module_docstring('backtest_issue92_expanded.py')
        self.assertNotIn('watch\nuniverse.txt', doc)
        self.assertNotIn('watch universe.txt', doc)

    def test_states_actual_ingest_mechanism(self):
        doc = _module_docstring('backtest_issue92_expanded.py')
        self.assertIn('--symbols', doc)
        self.assertIn('holdings', doc)

    def test_ingest_really_never_reads_universe(self):
        # The corrected claim's ground truth: news_ingest.py takes
        # --symbols/--watchlist and defaults to state.json holdings;
        # universe.txt appears nowhere in it.
        with open(os.path.join(ROOT, 'news_ingest.py')) as f:
            src = f.read()
        self.assertNotIn('universe.txt', src)
        self.assertIn("'--symbols'", src)


if __name__ == '__main__':
    unittest.main()
