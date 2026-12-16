#!/usr/bin/env python3
"""Tests for issue #107 — driver docstring must not claim the news
pipeline watches universe.txt. Strengthened for issue #152 (PR #151
review nits).

PR #102 review nit 5: backtest_issue92_expanded.py's docstring said
the live pipeline (#90/#91) watches universe.txt, so slice names flow
into the hourly digest once the PR merges. The mechanism is wrong:
news_ingest.py never reads universe.txt — it takes holdings from
state.json by default plus --symbols/--watchlist (the hourly run
passes holdings + screen top candidates). Slice names reach the
digest only when the screen surfaces them as top candidates (or they
are held), not by being added to a universe file.

Issue #152 nits fixed here:
1. The no-claim guard rejected only two exact strings, so a rewrap
   or "watches universe.txt" would pass. The docstring contains no
   `universe.txt` at all, so assert its absence outright.
2. The ground-truth test asserted `universe.txt` appears nowhere in
   news_ingest.py source — a future explanatory comment would fail
   spuriously — and did not pin --watchlist or the holdings default.
   Now AST-based: no non-docstring string constant mentions it
   (comments are not in the AST), and the CLI flags plus the
   state.json holdings default are pinned structurally.
3. The mechanism test was substring-only. Now it pins the full
   mechanism phrases on whitespace-normalized text, so a rewrap
   cannot evade it and a stray "--symbols"/"holdings" mention
   cannot satisfy it.

Parsed via AST: importing the driver would pull in trade.py, which
these offline tests must not do.

    python3 tests/test_issue107_driver_docstring.py
"""
import ast
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _tree(name):
    with open(os.path.join(ROOT, name)) as f:
        return ast.parse(f.read())


def _module_docstring(name):
    return ast.get_docstring(_tree(name)) or ''


def _normalized(text):
    return ' '.join(text.split())


class TestDriverDocstring(unittest.TestCase):
    def test_no_universe_watch_claim(self):
        # Nit 1: absence outright, not two exact phrasings — any
        # rewrap or verb form ("watches universe.txt") fails.
        doc = _module_docstring('backtest_issue92_expanded.py')
        self.assertNotIn('universe.txt', doc)

    def test_states_actual_ingest_mechanism(self):
        # Nit 3: pin the mechanism sentences (whitespace-normalized),
        # not loose substrings anywhere in the docstring.
        doc = _normalized(
            _module_docstring('backtest_issue92_expanded.py'))
        self.assertIn('does not watch any universe file', doc)
        self.assertIn(
            'it takes holdings from state.json plus '
            '--symbols / --watchlist', doc)
        self.assertIn(
            'only when the screen surfaces them as top candidates',
            doc)

    def test_ingest_really_never_reads_universe(self):
        # Nit 2: ground truth via AST. Comments never reach the AST,
        # so an explanatory comment mentioning universe.txt is fine;
        # a code string (path, default, help text) mentioning it is
        # not. Docstrings are excluded for the same reason.
        tree = _tree('news_ingest.py')
        docstring_ids = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.FunctionDef,
                                 ast.AsyncFunctionDef, ast.ClassDef)):
                if (node.body and isinstance(node.body[0], ast.Expr)
                        and isinstance(node.body[0].value, ast.Constant)):
                    docstring_ids.add(id(node.body[0].value))
        for node in ast.walk(tree):
            if (isinstance(node, ast.Constant)
                    and isinstance(node.value, str)
                    and id(node) not in docstring_ids):
                self.assertNotIn('universe.txt', node.value)

    def test_ingest_cli_and_holdings_default_pinned(self):
        # Nit 2 (cont.): pin --symbols AND --watchlist, and the
        # holdings default: --state defaults to STATE_PATH and main()
        # reads holdings_from_state(args.state) unless --no-state.
        tree = _tree('news_ingest.py')
        flags = {}
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == 'add_argument'
                    and node.args
                    and isinstance(node.args[0], ast.Constant)):
                flags[node.args[0].value] = node
        self.assertIn('--symbols', flags)
        self.assertIn('--watchlist', flags)
        self.assertIn('--state', flags)
        state_default = next(
            (kw.value for kw in flags['--state'].keywords
             if kw.arg == 'default'), None)
        self.assertIsInstance(state_default, ast.Name)
        self.assertEqual(state_default.id, 'STATE_PATH')

        main = next(node for node in tree.body
                    if isinstance(node, ast.FunctionDef)
                    and node.name == 'main')
        guarded = [
            node for node in ast.walk(main)
            if isinstance(node, ast.If)
            and isinstance(node.test, ast.UnaryOp)
            and isinstance(node.test.op, ast.Not)
            and isinstance(node.test.operand, ast.Attribute)
            and node.test.operand.attr == 'no_state']
        self.assertTrue(guarded,
                        'main() must guard holdings on not --no-state')
        calls = [node for node in ast.walk(guarded[0])
                 if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Name)
                 and node.func.id == 'holdings_from_state']
        self.assertTrue(calls,
                        'guarded block must call holdings_from_state')
        self.assertIsInstance(calls[0].args[0], ast.Attribute)
        self.assertEqual(calls[0].args[0].attr, 'state')


if __name__ == '__main__':
    unittest.main()
