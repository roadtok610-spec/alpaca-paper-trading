#!/usr/bin/env python3
"""Issue #189: nits from the PR #187 review.

1. test_issue105_guard_normalizes_layout pinned only the word
   'normalized' appearing somewhere in the #105 guard file -- a
   comment containing the word would satisfy it. The pin must
   check actual code (AST: an import of the shared helper and a
   call to it), which a comment cannot satisfy.
2. (Issue #221, PR #220 review nit) import+call alone is
   shadowable: a local def normalized_file_text after the import
   rebinds the name and the call never reaches the shared
   helper. The pin must also reject any rebinding of the name.
3. The comment-stripping normalization was duplicated across the
   two reading tests (#105 inline, #148 as normalized()). It is
   hoisted into tests/reading_helpers.py -- deliberately not
   tests/helpers.py, which imports trade -- and both reading
   tests use it; neither defines its own copy.

Offline: no network, no orders, no live state. Run from the repo
root: python3 -m unittest discover -s tests -t .
"""
import ast
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTS = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, TESTS)

from reading_helpers import uses_shared_normalized_file_text

READING_TESTS = ('test_issue105_novy_marx_reading.py',
                 'test_issue148_frazzini_reading.py')


def _tree(name):
    with open(os.path.join(TESTS, name)) as f:
        return ast.parse(f.read())


class NormalizedPinTestCase(unittest.TestCase):
    def test_both_reading_tests_use_shared_helper_in_code(self):
        # AST, not substring: a comment mentioning the helper (the
        # old weak pin's hole) contributes no ImportFrom/Call node.
        for name in READING_TESTS:
            with self.subTest(file=name):
                self.assertTrue(
                    uses_shared_normalized_file_text(_tree(name)),
                    '%s must import normalized_file_text from '
                    'reading_helpers, call it, and never rebind '
                    'the name (issue #221)' % name)

    def test_shadowed_helper_fails_the_pin(self):
        # Issue #221: the shadow sources below import and call
        # the name, so the old import+call pin passed them, yet
        # the call does not reach the shared helper.
        good = ('from reading_helpers import normalized_file_text\n'
                'text = normalized_file_text(path)\n')
        self.assertTrue(uses_shared_normalized_file_text(
            ast.parse(good)))
        shadows = {
            'local def': good + 'def normalized_file_text(p):\n'
                                '    return "fake"\n',
            'assignment': good + 'normalized_file_text = '
                                 'lambda p: "fake"\n',
            'parameter': good + 'def f(normalized_file_text):\n'
                                '    return normalized_file_text(p)\n',
            'reimport': good + 'from elsewhere import '
                               'normalized_file_text\n',
            'comment only': '# normalized_file_text\n'
                            'text = normalized_file_text(path)\n',
        }
        for label, src in shadows.items():
            with self.subTest(shadow=label):
                self.assertFalse(uses_shared_normalized_file_text(
                    ast.parse(src)))

    def test_no_local_normalization_copy_remains(self):
        for name in READING_TESTS:
            with self.subTest(file=name):
                defined = {node.name for node in ast.walk(_tree(name))
                           if isinstance(node, ast.FunctionDef)}
                self.assertNotIn('normalized', defined)
                self.assertNotIn('_cost_model_text', defined)

    def test_weak_word_pin_is_gone(self):
        with open(os.path.join(
                TESTS, 'test_issue148_frazzini_reading.py')) as f:
            guard = f.read()
        self.assertNotIn("assertIn('normalized', guard.lower())",
                         guard)

    def test_helper_joins_wrapped_comments(self):
        from reading_helpers import normalized_file_text
        with tempfile.NamedTemporaryFile(
                'w', suffix='.py', delete=False) as f:
            f.write('# not as 30bp\n# charged on each side\n'
                    'x = 1  # trailing\n')
            path = f.name
        self.addCleanup(os.unlink, path)
        text = normalized_file_text(path)
        # The behavioural pin the issue credits: the wrapped
        # phrase reads as one, comment markers stripped.
        self.assertIn('not as 30bp charged on each side', text)
        # Only leading markers are stripped (the old copies'
        # exact semantics): a trailing comment keeps its '#'.
        self.assertIn('x = 1 # trailing', text)


if __name__ == '__main__':
    unittest.main()
