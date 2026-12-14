"""Issue #113: test_issue62's docstring must not overclaim red/green.

PR #109 added 5 tests in test_issue62_gate_sqlite.py, but only 2 of
them fail without that PR's RELEASES.md copy-list change (the two doc
tests naming bars.db and its rationale). The other three pass on
pre-#109 main because the mechanism predates the PR: the JSON caches
were already in the copy list, and load_cache()'s sqlite preference /
json fallback is pinned by the pre-existing test_issue46_sqlite.py.

This guard pins the clarification in test_issue62's module docstring
so the "5 new tests" claim is not misread as 5 red/green tests.
Offline; reads the test file as text only.
Run from the repo root: python3 -m unittest discover -s tests -t .
"""
import os
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _issue62_docstring():
    with open(os.path.join(HERE, 'tests',
                           'test_issue62_gate_sqlite.py')) as f:
        text = f.read()
    start = text.index('"""') + 3
    end = text.index('"""', start)
    return ' '.join(text[start:end].split())


class Issue62DocstringClarificationTestCase(unittest.TestCase):
    def test_docstring_states_only_two_of_five_are_red_green(self):
        doc = _issue62_docstring()
        self.assertIn('only 2 of the 5', doc)
        self.assertIn('red/green', doc)

    def test_docstring_credits_fallback_coverage_to_issue46(self):
        doc = _issue62_docstring()
        self.assertIn('test_issue46_sqlite.py', doc)
        self.assertIn('test_load_cache_prefers_sqlite_then_falls_back_to_json',
                      doc)


if __name__ == '__main__':
    unittest.main()
