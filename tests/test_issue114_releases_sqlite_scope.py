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
   directly and never call load_cache(). Checked by tokens in the
   whitespace-collapsed paragraph, not by an exact sentence, so
   rewording/rewrapping does not break the guard.
2. The mechanism half: the claim is true of the code — the combined
   driver calls load_cache(), and none of the three other gate
   drivers does (each opens the adjusted cache JSON itself).

Offline, source-text only. Run from the repo root:
python3 -m unittest discover -s tests -t .
"""
import os
import re
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

JSON_ONLY_DRIVERS = ('backtest_issue28.py',
                     'backtest_issue31_13612w.py',
                     'backtest_issue32_costs.py')


def _read(name):
    with open(os.path.join(HERE, name)) as f:
        return f.read()


def _copy_list_paragraph():
    flat = ' '.join(_read('RELEASES.md').split())
    start = flat.index('Copy the caches into the worktree first')
    end = flat.index('Delete the worktree when done.', start)
    return flat[start:end]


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
