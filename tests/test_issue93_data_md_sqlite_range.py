#!/usr/bin/env python3
"""Issue #93: DATA.md SQLite full-load range covers all measurements.

Follow-up nit from the helper review of PR #89. DATA.md said
`load_cache` measures "~1.5-2.0 s" from SQLite, but the helper
measured 1.11-1.15 s across three runs on this VM (author: 1.47 s;
Dec 8: 1.99 s), so the stated range read slightly high. The range
is widened to "~1.1-2.0 s" to cover all three measurements. The
sentence's point is unchanged: SQLite is the slower path for full
loads (JSON 0.88-0.93 s throughout).

Red/green: on main the old "~1.5-2.0 s" range is present and the
widened range is absent, so these tests fail; they pass once
DATA.md is fixed. Wording only -- no behavior change.

Offline: no network, no orders, no live state. Run from the repo
root: python3 -m unittest discover -s tests -t .
"""
import os
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class TestDataMdSqliteFullLoadRange(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(os.path.join(HERE, 'DATA.md')) as f:
            cls.text = f.read()

    def test_sqlite_range_covers_all_measurements(self):
        # Helper 1.11-1.15 s, author 1.47 s, Dec 8 1.99 s.
        self.assertIn('~1.1\u20132.0 s from SQLite', self.text)
        self.assertNotIn('~1.5\u20132.0 s from SQLite', self.text)

    def test_json_comparison_unchanged(self):
        # The point of the sentence -- SQLite slower than JSON for
        # full loads -- must survive the widening.
        self.assertIn('~0.9 s from JSON', self.text)
        self.assertIn('SQLite is currently the slower', self.text)


if __name__ == '__main__':
    unittest.main()
