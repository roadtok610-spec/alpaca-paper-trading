"""Issue #114: RELEASES.md must scope the gate's SQLite claim.

PR #109 (issue #62) added bars.db to the release gate's worktree copy
list so the gate exercises the SQLite path. But only the D1
walk-forward row (backtest_walkforward_combined.py, via load_cache())
switches to SQLite when bars.db sits next to the adjusted JSON. The
other three backtest gate rows — backtest_issue28.py,
backtest_issue31_13612w.py, backtest_issue32_costs.py — open the
adjusted JSON directly and never call load_cache(), so they stay on
the JSON path even with bars.db copied in. "The gate tests the
SQLite path" is true of the headline D1 row, not the gate as a
whole; RELEASES.md must say so, or a future reader over-trusts the
gate's SQLite coverage.

These tests guard both halves:

1. The doc half: the copy-list paragraph states the scope — only
   the D1 row switches, the issue28/31/32 rows read the JSON
   directly and never call load_cache(). The paragraph is
   whitespace-collapsed first, so rewrapping it does not break the
   guard — but the checks assert exact contiguous phrases
   (`only the D1 (combined-driver) row switches to SQLite`,
   `adjusted JSON directly`, `never call load_cache()`), so
   rewording any of those phrases does break it. That is the same
   exact-phrase family as issues #157/#160: if the wording changes
   on purpose, update this test in the same change.
2. The mechanism half: the claim is true of the code — the combined
   driver calls load_cache(), and none of the three other gate
   drivers does (each opens the adjusted cache JSON itself).
   Limit (issue #162): this half is source-text only. A
   `load_cache()` mention in a comment or string would satisfy the
   combined-driver check and fail a JSON-only driver, and an
   aliased or indirect call (e.g. `loader = load_cache; loader(...)`)
   would evade it. It is an anti-drift guard against the obvious
   edit, not proof of runtime behaviour.

Offline, source-text only. Run from the repo root:
python3 -m unittest discover -s tests -t .
"""
import os
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

JSON_ONLY_DRIVERS = ('backtest_issue28.py',
                     'backtest_issue31_13612w.py',
                     'backtest_issue32_costs.py')


def _read(name):
    with open(os.path.join(HERE, name)) as f:
        return f.read()


_PARAGRAPH_START = 'Copy the caches into the worktree first'
_PARAGRAPH_END = 'Delete the worktree when done.'


def _extract_copy_list_paragraph(flat):
    # A reworded anchor is a guard failure, not a crash: raise
    # AssertionError (a test failure with a readable message) rather
    # than letting str.index raise ValueError (a test error).
    start = flat.find(_PARAGRAPH_START)
    if start < 0:
        raise AssertionError(
            'RELEASES.md copy-list paragraph start anchor not found: '
            f'{_PARAGRAPH_START!r} — if the paragraph was reworded on '
            'purpose, update this guard in the same change')
    end = flat.find(_PARAGRAPH_END, start)
    if end < 0:
        raise AssertionError(
            'RELEASES.md copy-list paragraph end anchor not found: '
            f'{_PARAGRAPH_END!r} — if the paragraph was reworded on '
            'purpose, update this guard in the same change')
    return flat[start:end]


def _copy_list_paragraph():
    flat = ' '.join(_read('RELEASES.md').split())
    return _extract_copy_list_paragraph(flat)


class ReleasesSqliteScopeDocTestCase(unittest.TestCase):
    def test_scope_sentence_limits_sqlite_to_d1_row(self):
        para = _copy_list_paragraph()
        # Somewhere in the paragraph, "only" must qualify the D1 /
        # combined-driver row switching to SQLite.
        self.assertRegex(
            para,
            r'only the D1 \(combined-driver\) row switches to SQLite')

    def test_scope_sentence_names_json_only_rows(self):
        para = _copy_list_paragraph()
        for name in ('issue28', 'issue31', 'issue32'):
            self.assertIn(name, para)
        self.assertIn('adjusted JSON directly', para)
        self.assertIn('never call load_cache()', para)


class CopyListParagraphAnchorTestCase(unittest.TestCase):
    """Issue #162: a reworded anchor fails as an assertion, not ValueError."""

    def test_missing_start_anchor_raises_assertion_error(self):
        with self.assertRaises(AssertionError):
            _extract_copy_list_paragraph(
                'Some other text. Delete the worktree when done.')

    def test_missing_end_anchor_raises_assertion_error(self):
        with self.assertRaises(AssertionError):
            _extract_copy_list_paragraph(
                'Copy the caches into the worktree first: bars.db, '
                'then run the gate.')

    def test_extracts_between_anchors(self):
        para = _extract_copy_list_paragraph(
            'Intro. Copy the caches into the worktree first: bars.db. '
            'Delete the worktree when done. Outro.')
        self.assertEqual(
            para,
            'Copy the caches into the worktree first: bars.db. ')


class GateDriverMechanismTestCase(unittest.TestCase):
    def test_combined_driver_calls_load_cache(self):
        src = _read('backtest_walkforward_combined.py')
        self.assertRegex(src, r'\bload_cache\s*\(')

    def test_other_gate_drivers_never_call_load_cache(self):
        for name in JSON_ONLY_DRIVERS:
            with self.subTest(driver=name):
                src = _read(name)
                self.assertNotRegex(src, r'\bload_cache\s*\(')
                # They open the adjusted cache JSON themselves.
                self.assertRegex(src, r'open\(bw\.CACHE\)')
                self.assertRegex(src, r'json\.load\(')


if __name__ == '__main__':
    unittest.main()
