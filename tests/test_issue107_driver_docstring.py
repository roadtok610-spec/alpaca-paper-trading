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

Issue #193 nits (PR #192 review) fixed here:
1. String-concatenation evasion: 'universe' + '.txt' (or a bytes
   literal) passed the AST guard because only whole string constants
   were checked. The guard now constant-folds string expressions
   (concatenation, bytes, f-strings, %-formatting, str.join, and
   names bound once to a foldable value) before checking.
2. Structural pins were presence-only: any x.no_state qualified as
   the guard, the holdings_from_state result was not checked as
   used, and flags{} recorded only add_argument's first positional
   (duplicates overwrote). Now the guard operand and the state
   argument are pinned to `args`, the holdings result must feed a
   .update() call, every positional flag spelling is recorded, and
   each required flag must be registered exactly once.
3. Exact-phrase brittleness is intended (forcing function); no
   change.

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


def _fold_string(node, names):
    """Constant-fold a string expression, or return None.

    Covers str/bytes literals, `+` concatenation, f-strings whose
    interpolated values fold, %-formatting with foldable operands,
    ''.join(...) over a foldable sequence, and names bound (once,
    unambiguously) to a foldable value. Anything dynamic returns
    None — this is an evasion check for literal spellings of a
    filename, not a general evaluator.
    """
    if isinstance(node, ast.Constant):
        if isinstance(node.value, str):
            return node.value
        if isinstance(node.value, bytes):
            return node.value.decode('utf-8', 'replace')
        return None
    if isinstance(node, ast.Name):
        return names.get(node.id)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _fold_string(node.left, names)
        right = _fold_string(node.right, names)
        if left is not None and right is not None:
            return left + right
        return None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
        fmt = _fold_string(node.left, names)
        if fmt is None:
            return None
        if isinstance(node.right, ast.Tuple):
            args = [_fold_string(elt, names) for elt in node.right.elts]
        else:
            args = [_fold_string(node.right, names)]
        if any(arg is None for arg in args):
            return None
        try:
            return fmt % tuple(args)
        except (TypeError, ValueError):
            return None
    if isinstance(node, ast.JoinedStr):
        parts = []
        for value in node.values:
            if isinstance(value, ast.FormattedValue):
                if value.conversion != -1 or value.format_spec is not None:
                    return None
                folded = _fold_string(value.value, names)
            else:
                folded = _fold_string(value, names)
            if folded is None:
                return None
            parts.append(folded)
        return ''.join(parts)
    if (isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == 'join'
            and len(node.args) == 1 and not node.keywords):
        sep = _fold_string(node.func.value, names)
        seq = node.args[0]
        if sep is None or not isinstance(seq, (ast.List, ast.Tuple)):
            return None
        parts = [_fold_string(elt, names) for elt in seq.elts]
        if any(part is None for part in parts):
            return None
        return sep.join(parts)
    return None


def _bound_names(tree):
    """Names bound exactly once to a foldable string value.

    A name assigned two different foldable values (or anything
    dynamic) is dropped: resolving it could fold the wrong branch
    and either miss an evasion or false-fail clean code.
    """
    names = {}
    poisoned = set()
    for node in ast.walk(tree):
        targets = []
        value = None
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = [node.target], node.value
        for target in targets:
            if not isinstance(target, ast.Name):
                continue
            folded = _fold_string(value, {})
            if folded is None or names.get(target.id, folded) != folded:
                poisoned.add(target.id)
                names.pop(target.id, None)
            elif target.id not in poisoned:
                names[target.id] = folded
    return names


def _universe_mentions(tree):
    """Folded non-docstring string values mentioning universe.txt."""
    docstring_ids = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef,
                             ast.AsyncFunctionDef, ast.ClassDef)):
            if (node.body and isinstance(node.body[0], ast.Expr)
                    and isinstance(node.body[0].value, ast.Constant)):
                docstring_ids.add(id(node.body[0].value))
    names = _bound_names(tree)
    mentions = []
    for node in ast.walk(tree):
        if id(node) in docstring_ids:
            continue
        folded = _fold_string(node, names)
        if folded is not None and 'universe.txt' in folded:
            mentions.append(folded)
    return mentions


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
        # Issue #193 nit 1: check constant-folded values, not just
        # whole literals, so 'universe' + '.txt' or b'universe.txt'
        # cannot slip past as fragments.
        self.assertEqual(_universe_mentions(_tree('news_ingest.py')), [])

    def test_universe_guard_catches_evasion_forms(self):
        # Each snippet spells the filename without a single string
        # constant containing it (except the bytes/plain controls);
        # the pre-#193 literal-only guard passed all but the last two.
        evasions = [
            "path = 'universe' + '.txt'",
            "path = 'universe' + '.' + 'txt'",
            "path = b'universe.txt'",
            "path = b'universe' + b'.txt'",
            "path = f'universe{'.txt'}'",
            "path = '%s.txt' % 'universe'",
            "path = ''.join(['universe', '.txt'])",
            "stem = 'universe'\npath = stem + '.txt'",
            "path = 'universe.txt'",
        ]
        for src in evasions:
            with self.subTest(src=src):
                self.assertTrue(_universe_mentions(ast.parse(src)),
                                f'evasion not caught: {src!r}')

    def test_universe_guard_allows_comments_docstrings_and_prose(self):
        # Comments never reach the AST and docstrings are excluded,
        # so explaining the mechanism stays legal; unrelated strings
        # mentioning a universe (no .txt) are fine too.
        clean = [
            "# news_ingest never reads universe.txt\nx = 1",
            chr(34)*3 + 'Does not watch universe.txt.' + chr(34)*3 + '\nx = 1',
            "def f():\n    '''Not universe.txt.'''\n    return 1",
            "label = 'bounded universe slice'",
            "stem = 'universe'\nstem = 'other'\npath = stem + '.txt'",
        ]
        for src in clean:
            with self.subTest(src=src):
                self.assertEqual(_universe_mentions(ast.parse(src)), [])

    def test_ingest_cli_and_holdings_default_pinned(self):
        # Nit 2 (cont.): pin --symbols AND --watchlist, and the
        # holdings default: --state defaults to STATE_PATH and main()
        # reads holdings_from_state(args.state) unless --no-state.
        tree = _tree('news_ingest.py')
        # Issue #193 nit 2: record EVERY positional spelling (a flag
        # registered as add_argument('-s', '--symbols') must still
        # count), and keep duplicates instead of overwriting — each
        # required flag must be registered exactly once, so a second
        # registration cannot silently replace the pinned default.
        flags = {}
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == 'add_argument'):
                for arg in node.args:
                    if (isinstance(arg, ast.Constant)
                            and isinstance(arg.value, str)):
                        flags.setdefault(arg.value, []).append(node)
        for required in ('--symbols', '--watchlist', '--state'):
            self.assertIn(required, flags)
            self.assertEqual(len(flags[required]), 1,
                             f'{required} registered more than once')
        flags = {name: nodes[0] for name, nodes in flags.items()}
        state_default = next(
            (kw.value for kw in flags['--state'].keywords
             if kw.arg == 'default'), None)
        self.assertIsInstance(state_default, ast.Name)
        self.assertEqual(state_default.id, 'STATE_PATH')

        main = next(node for node in tree.body
                    if isinstance(node, ast.FunctionDef)
                    and node.name == 'main')
        # Issue #193 nit 2: pin the guard operand to args.no_state
        # specifically — any other object's .no_state does not prove
        # the CLI flag gates the holdings read.
        guarded = [
            node for node in ast.walk(main)
            if isinstance(node, ast.If)
            and isinstance(node.test, ast.UnaryOp)
            and isinstance(node.test.op, ast.Not)
            and isinstance(node.test.operand, ast.Attribute)
            and node.test.operand.attr == 'no_state'
            and isinstance(node.test.operand.value, ast.Name)
            and node.test.operand.value.id == 'args']
        self.assertTrue(guarded,
                        'main() must guard holdings on not args.no_state')
        calls = [node for node in ast.walk(guarded[0])
                 if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Name)
                 and node.func.id == 'holdings_from_state']
        self.assertTrue(calls,
                        'guarded block must call holdings_from_state')
        self.assertIsInstance(calls[0].args[0], ast.Attribute)
        self.assertEqual(calls[0].args[0].attr, 'state')
        self.assertIsInstance(calls[0].args[0].value, ast.Name)
        self.assertEqual(calls[0].args[0].value.id, 'args')
        # The result must be USED, not merely called: it has to feed
        # a .update(...) (symbols.update(holdings_from_state(...))),
        # so deleting the merge while keeping the call fails here.
        parents = {id(child): node for node in ast.walk(main)
                   for child in ast.iter_child_nodes(node)}
        parent = parents.get(id(calls[0]))
        self.assertIsInstance(parent, ast.Call,
                              'holdings result must be consumed')
        self.assertIsInstance(parent.func, ast.Attribute)
        self.assertEqual(parent.func.attr, 'update')
        self.assertIn(calls[0], parent.args)


if __name__ == '__main__':
    unittest.main()
