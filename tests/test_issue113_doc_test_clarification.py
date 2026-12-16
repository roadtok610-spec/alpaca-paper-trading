"""Issue #113: test_issue62's docstring must not overclaim red/green.

PR #109 added 5 tests in test_issue62_gate_sqlite.py, but only 2 of
them fail without that PR's RELEASES.md copy-list change (the two doc
tests naming bars.db and its rationale). The other three pass on
pre-#109 main because the mechanism predates the PR: the JSON caches
were already in the copy list, and load_cache()'s sqlite preference /
json fallback is pinned by the pre-existing test_issue46_sqlite.py.

Issue #160 (PR #159 review nit): the original guard pinned 4
substrings only. It did not pin WHICH two tests are red/green, nor
the "other three pass pre-change" half, so a future edit could keep
the pinned strings while contradicting them elsewhere in the
docstring. The guard below therefore pins, at sentence level:

- the red/green sentence names both red/green tests;
- the "other three pass" sentence names all three pre-passing tests;
- all five named tests still exist in test_issue62 (AST ground
  truth, so a rename cannot leave the docstring naming ghosts);
- no sentence contradicts the scope (all-five-red/green claims, a
  pre-passing test said to fail pre-change, a red/green test said to
  pass pre-change), with synthetic variants pinning the detector;
- the counts scope to PR #109's five, not the file's current total
  (issue #157 has since added wording tests to the same file).

It is a regex/sentence guard, not NLP: a sufficiently indirect
paraphrase (pronouns, cross-sentence claims) can still slip past it.
Offline; reads the test file as text/AST only.
Run from the repo root: python3 -m unittest discover -s tests -t .
"""
import ast
import os
import re
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

RED_GREEN = ('test_copy_list_names_bars_db',
             'test_copy_list_states_the_sqlite_path_rationale')
PASS_PRE_CHANGE = ('test_copy_list_still_names_the_json_caches',
                   'test_bars_db_next_to_json_switches_load_to_sqlite',
                   'test_sqlite_path_precompute_matches_json_path')


def _issue62_text():
    with open(os.path.join(HERE, 'tests',
                           'test_issue62_gate_sqlite.py')) as f:
        return f.read()


def _issue62_docstring():
    text = _issue62_text()
    start = text.index('"""') + 3
    end = text.index('"""', start)
    return text[start:end]


def _sentences(text):
    """Lowercased, backtick-free, whitespace-collapsed sentences."""
    flat = ' '.join(text.replace('`', ' ').replace('’', "'").split())
    return [s.strip().lower()
            for s in re.split(r'(?<=[.!?])\s+', flat) if s.strip()]


def _contradicts_red_green_scope(text):
    """True if a sentence claims more red/green scope than 2 of 5.

    Blocked forms: all five red/green or failing, an unnegated
    "5 red/green", the other three failing, a named pre-passing
    test said to fail, a named red/green test said to pass
    pre-change. The correct wording ("only 2 of the 5 ... fail",
    "not 5 red/green tests", "the other three pass on pre-#109
    main") must not trip it.
    """
    for s in _sentences(text):
        if re.search(r'\ball (?:5|five)\b[^.!?]*\b(?:red/green|fail)',
                     s):
            return True
        if re.search(r'\b(?:5|five) (?:new )?tests? (?:all|each) '
                     r'(?:fail|are red/green)', s):
            return True
        for m in re.finditer(r'\b(?:5|five) red/green\b', s):
            if not re.search(r"\b(?:not|never|n't)\b[^.!?]*$",
                             s[:m.start()]):
                return True
        if re.search(r'\bother three\b[^.!?]*\bfail', s):
            return True
        if re.search(r'\b(?:3|three) (?:mechanism )?tests? '
                     r'(?:also )?fail', s):
            return True
        for name in PASS_PRE_CHANGE:
            if name in s and re.search(r'\bfail', s) and not re.search(
                    r"\b(?:not|never|n't|does not|do not)\b[^.!?]*"
                    r'\bfail', s):
                return True
        for name in RED_GREEN:
            if (name in s and re.search(r'\bpass(?:es)?\b', s)
                    and re.search(r'\bpre[- ]', s)):
                return True
    return False


class Issue62DocstringClarificationTestCase(unittest.TestCase):
    def test_named_tests_still_exist_in_issue62(self):
        tree = ast.parse(_issue62_text())
        defined = {node.name for node in ast.walk(tree)
                   if isinstance(node, ast.FunctionDef)}
        for name in RED_GREEN + PASS_PRE_CHANGE:
            self.assertIn(name, defined)

    def test_red_green_sentence_names_both_red_green_tests(self):
        sentences = _sentences(_issue62_docstring())
        red = [s for s in sentences if 'only 2 of the 5' in s]
        self.assertEqual(len(red), 1, sentences)
        self.assertIn('red/green', red[0])
        self.assertIn('fail without', red[0])
        self.assertIn('copy-list', red[0])
        for name in RED_GREEN:
            self.assertIn(name, red[0])
        for name in PASS_PRE_CHANGE:
            self.assertNotIn(name, red[0])

    def test_other_three_sentence_names_all_pre_passing_tests(self):
        sentences = _sentences(_issue62_docstring())
        green = [s for s in sentences if 'other three pass' in s]
        self.assertEqual(len(green), 1, sentences)
        self.assertIn('pre-#109', green[0])
        for name in PASS_PRE_CHANGE:
            self.assertIn(name, green[0])
        for name in RED_GREEN:
            self.assertNotIn(name, green[0])

    def test_counts_scope_to_pr109s_five_not_current_total(self):
        doc = ' '.join(_issue62_docstring().lower().split())
        self.assertRegex(doc, r"pr #109'?s five")
        self.assertIn('since grown', doc)

    def test_docstring_does_not_contradict_the_scope(self):
        self.assertFalse(
            _contradicts_red_green_scope(_issue62_docstring()))

    def test_docstring_credits_fallback_coverage_to_issue46(self):
        doc = ' '.join(_issue62_docstring().split())
        self.assertIn('test_issue46_sqlite.py', doc)
        self.assertIn('test_load_cache_prefers_sqlite_then_falls_back_to_json',
                      doc)


class ContradictionDetectorTestCase(unittest.TestCase):
    """Issue #160: the detector blocks contradictions, allows truth."""

    def test_contradictory_variants_are_blocked(self):
        for text in (
                'All 5 tests are red/green.',
                'All five tests fail without the change.',
                'The 5 new tests all fail on pre-#109 main.',
                'These are 5 red/green tests.',
                'The other three also fail pre-change.',
                'The 3 mechanism tests fail without PR #109.',
                'test_bars_db_next_to_json_switches_load_to_sqlite '
                'fails on pre-#109 main.',
                'test_copy_list_names_bars_db passes on pre-#109 '
                'main.',
                # Keeping the pinned strings does not save a
                # contradiction elsewhere in the docstring.
                'Only 2 of the 5 tests are red/green. In fact all '
                '5 tests fail without the change.',
        ):
            with self.subTest(text=text):
                self.assertTrue(_contradicts_red_green_scope(text))

    def test_correct_wording_passes(self):
        for text in (
                'Only 2 of the 5 tests fail without the copy-list '
                'change. The other three pass on pre-#109 main.',
                'Read "5 new tests" as 2 red/green doc guards plus '
                '3 tests that already passed pre-change, not 5 '
                'red/green tests.',
                'test_sqlite_path_precompute_matches_json_path '
                'passes on pre-#109 main.',
        ):
            with self.subTest(text=text):
                self.assertFalse(_contradicts_red_green_scope(text))


if __name__ == '__main__':
    unittest.main()
