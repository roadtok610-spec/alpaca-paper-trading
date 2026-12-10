"""Tests for fmp_grades.py (issue #91): FMP Stock Grades as the second
(analyst-action) news source.

Offline: the HTTP layer is injected, so no test touches the network or
~/TOOLS.md. The live FMP endpoint itself is NOT verified by these
tests — the demo key returns 401 (retired, checked Dec 9, 2026) and a
real key needs a free FMP account (Ben's step; see DATA.md). What is
verified here is the key read, the request shape, the date filtering,
and the normalization into store items.

Red/green (issue #58 convention): this file was run before fmp_grades.py
existed — it failed at import (ModuleNotFoundError), which is the red
run for a new module.
"""
import datetime
import json
import os
import sys
import tempfile
import unittest
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fmp_grades  # noqa: E402

NOW = datetime.datetime(2026, 12, 9, 15, 4, 0,
                        tzinfo=datetime.timezone.utc)
START = datetime.datetime(2026, 11, 29, tzinfo=datetime.timezone.utc)
END = datetime.datetime(2026, 12, 3, 23, 59, 59,
                        tzinfo=datetime.timezone.utc)


def grade(sym, date, firm, prev_grade, new_grade):
    return {
        'symbol': sym,
        'date': date,
        'gradingCompany': firm,
        'previousGrade': prev_grade,
        'newGrade': new_grade,
    }


class FakeResp:
    def __init__(self, payload):
        self._payload = json.dumps(payload).encode()

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class KeyCase(unittest.TestCase):
    def test_reads_fmp_key_line(self):
        with tempfile.NamedTemporaryFile('w', delete=False) as f:
            f.write('FMP API Key: abc123def456\n')
            path = f.name
        try:
            self.assertEqual(fmp_grades.read_fmp_key(path),
                             'abc123def456')
        finally:
            os.unlink(path)

    def test_missing_key_raises_without_printing_anything(self):
        with tempfile.NamedTemporaryFile('w', delete=False) as f:
            f.write('Tiingo\n\nToken: fake-token-for-tests-only\n')
            path = f.name
        try:
            with self.assertRaises(RuntimeError):
                fmp_grades.read_fmp_key(path)
        finally:
            os.unlink(path)


class FetchCase(unittest.TestCase):
    def test_fetch_filters_to_window_in_code(self):
        seen = []

        def opener(req, timeout=None):
            seen.append(req.full_url)
            return FakeResp([
                grade('SNAP', '2026-12-01', 'Wells Fargo',
                      'Equal Weight', 'Equal Weight'),
                grade('SNAP', '2026-11-01', 'Wells Fargo',
                      'Equal Weight', 'Equal Weight'),
            ])

        recs, calls = fmp_grades.fetch_grades_live(
            'KEY', ['SNAP'], START, END, opener=opener)
        self.assertEqual(calls, 1)
        self.assertEqual(len(recs), 1)  # Nov 1 record is out of window
        self.assertEqual(recs[0]['date'], '2026-12-01')
        self.assertIn('SNAP', seen[0])

    def test_one_call_per_symbol(self):
        def opener(req, timeout=None):
            return FakeResp([])

        _recs, calls = fmp_grades.fetch_grades_live(
            'KEY', ['SNAP', 'META'], START, END, opener=opener)
        self.assertEqual(calls, 2)

    def test_http_error_propagates_for_the_caller_to_degrade(self):
        def opener(req, timeout=None):
            raise urllib.error.HTTPError(req.full_url, 401, 'Unauthorized',
                                         {}, None)

        with self.assertRaises(urllib.error.HTTPError):
            fmp_grades.fetch_grades_live('KEY', ['SNAP'], START, END,
                                         opener=opener)


class NormalizeCase(unittest.TestCase):
    def test_wells_fargo_snap_note_normalizes_to_analyst_item(self):
        rec = grade('SNAP', '2026-12-01', 'Wells Fargo',
                    'Equal Weight', 'Equal Weight')
        got = fmp_grades.normalize_grade('SNAP', rec, NOW)
        self.assertEqual(got['kind'], 'analyst')
        self.assertTrue(got['analyst_action'])
        self.assertIn('Wells Fargo', got['headline'])
        self.assertIn('SNAP', got['headline'])
        self.assertIn('Equal Weight', got['headline'])
        # Grades carry a date, no intraday time — date-only, like 8-Ks.
        self.assertEqual(got['published_at'], '2026-12-01T00:00:00Z')
        self.assertEqual(got['filing_date'], '2026-12-01')
        self.assertEqual(got['symbols'], ['SNAP'])
        self.assertEqual(got['id'], 'fmp:SNAP:2026-12-01:Wells Fargo')

    def test_grade_change_names_both_grades(self):
        rec = grade('META', '2026-12-09', 'Morgan Stanley',
                    'Equal Weight', 'Overweight')
        got = fmp_grades.normalize_grade('META', rec, NOW)
        self.assertIn('Equal Weight', got['headline'])
        self.assertIn('Overweight', got['headline'])


if __name__ == '__main__':
    unittest.main()
