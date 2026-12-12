#!/usr/bin/env python3
"""Issue #83: analyze() "not enough bars" prints the completed count.

Follow-up nit from the helper review of PR #81: analyze() printed
f"{symbol}: not enough bars ({len(b)})" where len(b) is the fetched
list length, not the completed-bar count that fell short of the
23-completed-bar floor (issue #58). A symbol with 23 fetched bars of
which the last is still in-progress has only 22 completed bars, so
"not enough bars (23)" reads as if the floor were met. The message
must print the completed count instead.

Red/green: against main the midday case prints "(23)" and fails;
it passes once analyze() prints the completed count.

Offline: no network, no orders, no live state. trade.bars is stubbed
and `now` is pinned. Run from the repo root:
python3 -m unittest discover -s tests -t .
"""
import datetime
import io
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import analyze
import trade

# Mid-day on 2026-12-09 (10:00 ET, market open): a bar dated
# 2026-12-09 is in-progress. After the close (17:00 ET) it is complete.
MIDDAY_DEC9 = datetime.datetime(2026, 12, 9, 15, 0,
                                tzinfo=datetime.timezone.utc)
AFTER_CLOSE_DEC9 = datetime.datetime(2026, 12, 9, 22, 0,
                                     tzinfo=datetime.timezone.utc)


def bar(date):
    return {'t': date + 'T00:00:00Z', 'o': 100.0, 'h': 104.0,
            'l': 96.0, 'c': 100.0, 'v': 1000}


def bars_ending_dec9(n):
    d0 = datetime.date(2026, 12, 9) - datetime.timedelta(days=n - 1)
    return [bar((d0 + datetime.timedelta(days=i)).isoformat())
            for i in range(n)]


def analyze_output(bars, now):
    with mock.patch.object(trade, 'bars', lambda s, days=26: bars):
        with io.StringIO() as buf, mock.patch('sys.stdout', buf):
            analyze.analyze('AAA', now=now)
            return buf.getvalue()


class NotEnoughBarsCountTestCase(unittest.TestCase):
    def test_in_progress_bar_not_counted(self):
        # 23 fetched, last in-progress -> 22 completed, below the
        # 23 floor. The message must say 22, not the fetched 23.
        out = analyze_output(bars_ending_dec9(23), MIDDAY_DEC9)
        self.assertIn('AAA: not enough bars (22 completed)', out)
        self.assertNotIn('(23)', out)

    def test_all_completed_below_floor(self):
        # 22 fetched, all completed after the close -> still short,
        # and the completed count is the fetched count here.
        out = analyze_output(bars_ending_dec9(22), AFTER_CLOSE_DEC9)
        self.assertIn('AAA: not enough bars (22 completed)', out)

    def test_no_bars(self):
        out = analyze_output([], MIDDAY_DEC9)
        self.assertIn('AAA: not enough bars (0 completed)', out)


if __name__ == '__main__':
    unittest.main()
