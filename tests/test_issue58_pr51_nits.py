"""Follow-up nits from the helper review of PR #51 (issue #58).

PR #51 aligned the screen and shell scores on the last 25 completed
bars (issue #36). The helper's review (APPROVE WITH NITS, Dec 8, 2026)
left three follow-ups:

Nit 1 — SPY weak-gate mixes windows: screen.py compares today's LIVE
close against `spy['ma5']`, the MA5 of the last 25 COMPLETED bars.
Documented, not a code change; the tests below pin the semantic so it
cannot drift silently.

Nit 2 — Screen/shell floor mismatch: the screen scored with 21-22
completed bars while the shell requires >=23 (ATR(22) needs 23).
Decision: ALIGN — the screen floor is now 23 completed bars, so a
screen score never exists for a symbol the shell refuses. The floor
lives in score_symbol_bars, not score_bars: the backtests call
score_bars directly, so their headlines are unaffected by construction.

Nit 3 — Red/green is import-level: the behavioural red for a fix must
be demonstrated against the old code. For this issue the red run is:
with main's analyze.py (no floor), test_screen_missing_below_23
fails — score_symbol_bars returns a score for 21-22 completed bars —
and passes with the fix. Recorded in the PR body.

Offline: no network, no orders, no live state.json. Run from the repo
root:

    python3 -m unittest discover -s tests -t .
    python3 tests/test_issue58_pr51_nits.py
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
from analyze import score_bars, score_symbol_bars

# Mid-day on 2026-12-09 (10:00 ET, market open): a bar dated 2026-12-09
# is in-progress. After the close (17:00 ET) the same bar is complete.
MIDDAY_DEC9 = datetime.datetime(2026, 12, 9, 15, 0,
                                tzinfo=datetime.timezone.utc)
AFTER_CLOSE_DEC9 = datetime.datetime(2026, 12, 9, 22, 0,
                                     tzinfo=datetime.timezone.utc)


def bar(date, o=100.0, h=104.0, l=96.0, c=100.0, v=1000):
    """One daily bar dict, as returned by trade.bars()."""
    return {'t': date + 'T00:00:00Z', 'o': o, 'h': h, 'l': l, 'c': c,
            'v': v}


def date_range(start, n):
    d0 = datetime.date.fromisoformat(start)
    return [(d0 + datetime.timedelta(days=i)).isoformat()
            for i in range(n)]


def flat_bars(n, start='2026-11-14'):
    return [bar(d) for d in date_range(start, n)]


def weak_gate_bars(live_close):
    """25 completed bars + one in-progress Dec 9 bar.

    Completed closes end 100, 101, 102, 103, 104, so the completed
    MA5 is exactly 102.0. The raw-window MA5 (last 5 including the
    live bar) is 102.42 for a live close of 102.1 — so a live close of
    102.1 sits BETWEEN the two MA5s: the documented semantic (live
    close vs completed-window MA5) prints no BELOW MA5 flag, while the
    raw-window semantic would flag it. A live close of 101.5 is below
    both and must flag.
    """
    dates = date_range('2026-11-14', 26)
    bars = [bar(d) for d in dates[:20]]
    for d, c in zip(dates[20:25], (100.0, 101.0, 102.0, 103.0, 104.0)):
        bars.append(bar(d, o=c, h=c + 1.0, l=c - 1.0, c=c))
    bars.append(bar(dates[25], o=live_close, h=live_close + 1.0,
                    l=live_close - 1.0, c=live_close, v=1000))
    return bars


class TestScreenFloor23(unittest.TestCase):
    def test_screen_missing_below_23_completed_bars(self):
        # The pre-fix screen scored 21-22 completed bars; the shell
        # refuses below 23. The screen must now return missing there.
        self.assertIsNone(score_symbol_bars(flat_bars(21), 'AAA',
                                            MIDDAY_DEC9))
        self.assertIsNone(score_symbol_bars(flat_bars(22), 'AAA',
                                            MIDDAY_DEC9))
        sc = score_symbol_bars(flat_bars(23), 'AAA', MIDDAY_DEC9)
        self.assertIsNotNone(sc)
        self.assertEqual(sc['score'], 0)

    def test_in_progress_bar_does_not_count_toward_floor(self):
        # 22 completed bars + one in-progress bar is still missing —
        # the partial bar is not a completed bar. Once it closes, the
        # symbol scores (the run-up bar scores 4: last > MA5, MA5 >
        # MA20, 5d +12%, vol 3.0x, range 72.7% under the CHASING cap).
        bars = flat_bars(22)
        bars.append(bar('2026-12-09', o=100.0, h=118.0, l=106.0,
                        c=112.0, v=3000))
        self.assertIsNone(score_symbol_bars(bars, 'AAA', MIDDAY_DEC9))
        sc = score_symbol_bars(bars, 'AAA', AFTER_CLOSE_DEC9)
        self.assertIsNotNone(sc)
        self.assertEqual(sc['score'], 4)

    def test_raw_scorer_still_scores_21_bars(self):
        # The floor lives in score_symbol_bars, not score_bars: the
        # raw scorer still scores 21 bars, and the backtests — which
        # call score_bars directly — are unaffected by construction.
        self.assertIsNotNone(score_bars(flat_bars(21)))


class TestWeakGateSemantic(unittest.TestCase):
    def _analyze_output(self, live_close):
        bars = weak_gate_bars(live_close)
        with mock.patch.object(trade, 'bars',
                               lambda s, days=26: bars):
            with io.StringIO() as buf, mock.patch('sys.stdout', buf):
                analyze.analyze('AAA', now=MIDDAY_DEC9)
                return buf.getvalue()

    def test_live_close_between_the_two_ma5s_does_not_flag(self):
        # Live close 102.1 is above the completed-window MA5 (102.0)
        # but below the raw-window MA5 (102.42): no BELOW MA5 flag.
        out = self._analyze_output(102.1)
        self.assertNotIn('[BELOW MA5]', out)
        self.assertIn('score', out)

    def test_live_close_below_completed_ma5_flags(self):
        # Live close 101.5 is below the completed-window MA5 (102.0):
        # the flag prints.
        out = self._analyze_output(101.5)
        self.assertIn('[BELOW MA5]', out)


if __name__ == '__main__':
    unittest.main()
