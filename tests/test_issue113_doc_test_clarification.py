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

Issue #206 (PR #204 review nits): negation exemptions are scoped
to the clause containing the claim, not the whole sentence, so
"Not only the doc tests — these are 5 red/green tests" and
"test_<pre-passing> does not merely pass, it fails pre-change" no
longer slip past; the named-test checks require a pre-change
qualifier on both sides ("already passed before #109" blocks, a
bare "fails if ..." does not); and the AST existence check counts
only direct methods of TestCase classes, not any nested/helper
FunctionDef with a test_ name.

Issue #233 (PR #232 review nit 1): "not only/merely/just" within
one clause affirms the claim, so that negation no longer exempts
("does not merely pass pre-change" blocks); nits 2-3 there
(sentence-wide name attribution, name-based AST base check) stay
noted-only, conservative/near-moot as recorded on the issue.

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


_NEGATION = re.compile(r"(?:\bnot\b|\bnever\b|n't\b)")
# A claim about behaviour before PR #109's change, as opposed to a
# bare conditional ("fails if bars.db is dropped") which says
# nothing about the pre-change state.
_PRE_CHANGE = re.compile(
    r'(?:\bpre[- ]|\bprechange\b'
    r'|\b(?:before|prior to)\s+(?:pr\s+)?#109\b'
    r'|\b(?:before|prior to)\s+(?:the\s+)?(?:\S+\s+){0,3}?change\b'
    r'|\b(?:before|prior to)\s+(?:that|the)\s+pr\b'
    r'|\bwithout\s+(?:pr\s+)?#109\b'
    r'|\bwithout\s+(?:the\s+|its\s+|that\s+)?(?:\S+\s+){0,3}?change\b)')


def _clause_spans(sentence):
    """(start, end) spans split on clause boundaries.

    Commas, semicolons, colons, dashes, parentheses and "but"
    start a new clause: a negation in an earlier clause does not
    govern a claim in a later one (issue #206).
    """
    spans = []
    start = 0
    for m in re.finditer(r'[,;:—–()]|\s--?\s|\bbut\b', sentence):
        spans.append((start, m.start()))
        start = m.end()
    spans.append((start, len(sentence)))
    return spans


def _clause_at(sentence, spans, pos):
    for start, end in spans:
        if start <= pos < end or (pos == end == len(sentence)):
            return sentence[start:end], pos - start
    return sentence, pos


_AFFIRMING_QUALIFIER = re.compile(r'\s+(?:only|merely|just)\b')


def _negated_before(clause, pos):
    """True if a genuine negation precedes pos in the clause.

    "Not only/merely/just ..." affirms the claim that follows
    (it does pass/fail, and more), so a negation immediately
    followed by one of those qualifiers does not exempt
    (issue #233): "does not merely pass pre-change" and
    "not only the doc tests these are 5 red/green tests"
    both block. Any other negation ("does not pass",
    "does not actually pass") still exempts.
    """
    for m in _NEGATION.finditer(clause[:pos]):
        if not _AFFIRMING_QUALIFIER.match(clause, m.end()):
            return True
    return False


def _contradicts_red_green_scope(text):
    """True if a sentence claims more red/green scope than 2 of 5.

    Blocked forms: all five red/green or failing, an unnegated
    "5 red/green", the other three failing, a named pre-passing
    test said to fail pre-change, a named red/green test said to
    pass pre-change. Negation exempts only within the clause
    containing the claim (issue #206): "Not only the doc tests —
    these are 5 red/green tests" and "test_<pre-passing> does not
    merely pass, it fails pre-change" both block, while "not 5
    red/green tests" and "does not fail on pre-#109 main" pass.
    The named-test checks need a pre-change qualifier in the
    verb's clause, so "already passed before #109" blocks but a
    bare "fails if ..." conditional does not. The correct wording
    ("only 2 of the 5 ... fail", "the other three pass on
    pre-#109 main") must not trip it.
    """
    for s in _sentences(text):
        if re.search(r'\ball (?:5|five)\b[^.!?]*\b(?:red/green|fail)',
                     s):
            return True
        if re.search(r'\b(?:5|five) (?:new )?tests? (?:all|each) '
                     r'(?:fail|are red/green)', s):
            return True
        spans = _clause_spans(s)
        for m in re.finditer(r'\b(?:5|five) red/green\b', s):
            clause, pos = _clause_at(s, spans, m.start())
            if not _negated_before(clause, pos):
                return True
        if re.search(r'\bother three\b[^.!?]*\bfail', s):
            return True
        if re.search(r'\b(?:3|three) (?:mechanism )?tests? '
                     r'(?:also )?fail', s):
            return True
        for name in PASS_PRE_CHANGE:
            if name not in s:
                continue
            for m in re.finditer(r'\bfail\w*', s):
                clause, pos = _clause_at(s, spans, m.start())
                if (_PRE_CHANGE.search(clause)
                        and not _negated_before(clause, pos)):
                    return True
        for name in RED_GREEN:
            if name not in s:
                continue
            for m in re.finditer(r'\bpass(?:es|ed|ing)?\b', s):
                clause, pos = _clause_at(s, spans, m.start())
                if (_PRE_CHANGE.search(clause)
                        and not _negated_before(clause, pos)):
                    return True
    return False


def _testcase_method_names(text):
    """Direct method names of top-level TestCase classes only.

    A nested/helper FunctionDef, a module-level function, or a
    method of a non-TestCase class does not count as the named
    test existing (issue #206).
    """
    names = set()
    for node in ast.parse(text).body:
        if not isinstance(node, ast.ClassDef):
            continue
        bases = [b.attr if isinstance(b, ast.Attribute) else
                 b.id if isinstance(b, ast.Name) else ''
                 for b in node.bases]
        if not any(base.endswith('TestCase') for base in bases):
            continue
        for item in node.body:
            if isinstance(item, (ast.FunctionDef,
                                 ast.AsyncFunctionDef)):
                names.add(item.name)
    return names


class Issue62DocstringClarificationTestCase(unittest.TestCase):
    def test_named_tests_still_exist_in_issue62(self):
        defined = _testcase_method_names(_issue62_text())
        for name in RED_GREEN + PASS_PRE_CHANGE:
            self.assertIn(name, defined)

    def test_existence_counts_only_testcase_methods(self):
        # Issue #206 nit 3: a nested/helper def, a module-level
        # function, or a non-TestCase method named like the test
        # must not satisfy the existence check.
        name = RED_GREEN[0]
        for text in (
                'class T(unittest.TestCase):\n'
                '    def test_outer(self):\n'
                '        def %s(self):\n'
                '            pass\n' % name,
                'def %s():\n    pass\n' % name,
                'class Helper:\n'
                '    def %s(self):\n'
                '        pass\n' % name,
        ):
            with self.subTest(text=text):
                self.assertNotIn(name, _testcase_method_names(text))
        self.assertIn(
            name,
            _testcase_method_names(
                'class T(unittest.TestCase):\n'
                '    def %s(self):\n'
                '        pass\n' % name))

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
                # Issue #206 nit 1: negation in an earlier clause
                # does not exempt a later clause's claim.
                'Not only the doc tests — these are 5 red/green '
                'tests.',
                'test_copy_list_still_names_the_json_caches does '
                'not merely pass, it fails pre-change.',
                "test_copy_list_still_names_the_json_caches "
                "doesn't merely pass, it fails pre-change.",
                # Issue #206 nit 2: pre-change qualifiers other
                # than a literal "pre-" still block.
                'test_copy_list_names_bars_db already passed '
                'before #109.',
                'test_copy_list_names_bars_db passes without the '
                'copy-list change.',
                'test_bars_db_next_to_json_switches_load_to_sqlite '
                'failed before PR #109.',
                # Issue #233 nit 1: "not only/merely/just" within
                # one clause affirms the claim (it does pass/fail,
                # and more), so it must not exempt. The first two
                # are Data's PR #232 review examples verbatim.
                'test_copy_list_names_bars_db does not merely '
                'pass pre-change.',
                'Not only the doc tests these are 5 red/green '
                'tests.',
                'test_copy_list_names_bars_db does not just pass '
                'pre-change.',
                "test_copy_list_names_bars_db doesn't merely "
                'pass pre-change.',
                'test_bars_db_next_to_json_switches_load_to_sqlite '
                'does not only fail pre-change.',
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
                # Issue #206: same-clause negation still exempts,
                # and a bare conditional with no pre-change
                # qualifier is not a scope contradiction.
                'test_bars_db_next_to_json_switches_load_to_sqlite '
                'does not fail on pre-#109 main.',
                "test_bars_db_next_to_json_switches_load_to_sqlite "
                "doesn't fail on pre-#109 main.",
                'test_copy_list_names_bars_db does not pass on '
                'pre-#109 main.',
                'test_copy_list_still_names_the_json_caches fails '
                'if the JSON caches are dropped from the copy '
                'list.',
                'test_copy_list_still_names_the_json_caches, '
                'which passed pre-change, fails if the JSON '
                'caches are dropped.',
                'test_copy_list_names_bars_db passes once bars.db '
                'is in the copy list.',
                # Issue #233: only/merely/just are the affirming
                # qualifiers; another adverb after the negation
                # still negates the claim and exempts.
                'test_copy_list_names_bars_db does not actually '
                'pass on pre-#109 main.',
        ):
            with self.subTest(text=text):
                self.assertFalse(_contradicts_red_green_scope(text))


if __name__ == '__main__':
    unittest.main()
