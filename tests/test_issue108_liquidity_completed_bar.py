#!/usr/bin/env python3
"""Tests for issue #108 — passes_liquidity_floor reads the in-progress bar.

Helper review of PR #102, nit 6: the floor read the last fetched bar's
close, which live is the in-progress bar, so a slice name near $5.00
could flicker in/out of candidacy mid-day (and the trailing dollar-ADV
window included the partial bar's partial volume). The completed-bar
policy (issue #6) says a partial close is not a close: when the caller
passes `symbol` (and optionally `now`), the floor is evaluated on
completed bars only, via trade.split_completed_bars — the same split
score_symbol_bars uses (issue #36). Since issue #154 `symbol` is
required — the symbol-less legacy path failed silent.

Offline: synthetic bars only; no network, no orders, no live state.
Run from the repo root:

    python3 -m unittest discover -s tests -t .
    python3 tests/test_issue108_liquidity_completed_bar.py
"""
import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import screen

# Friday 2026-12-11, 10:00 ET — market open, today's bar in-progress.
NOW_OPEN = datetime.datetime(2026, 12, 11, 15, 0,
                             tzinfo=datetime.timezone.utc)
# Same day, 16:30 ET — after the close, today's bar is complete.
NOW_CLOSED = datetime.datetime(2026, 12, 11, 21, 30,
                               tzinfo=datetime.timezone.utc)
TODAY = datetime.date(2026, 12, 11)


def _bars(n, close, volume, end=TODAY - datetime.timedelta(days=1)):
    """n daily bars ending on `end` (oldest first)."""
    return [{'t': (end - datetime.timedelta(days=n - 1 - i)).isoformat()
             + 'T05:00:00Z',
             'o': close, 'h': close, 'l': close, 'c': close, 'v': volume}
            for i in range(n)]


def _today_bar(close, volume):
    return {'t': TODAY.isoformat() + 'T05:00:00Z', 'o': close,
            'h': close, 'l': close, 'c': close, 'v': volume}


class TestLiquidityFloorCompletedBars(unittest.TestCase):
    def test_in_progress_dip_below_five_does_not_flicker_out(self):
        # 20 completed bars at $20 / $10M ADV pass; today's partial bar
        # dipping to $4.99 must not knock the name out mid-day.
        bars = _bars(20, 20.0, 500_000) + [_today_bar(4.99, 10_000_000)]
        self.assertTrue(screen.passes_liquidity_floor(
            bars, symbol='AAA', now=NOW_OPEN))

    def test_in_progress_spike_above_five_does_not_flicker_in(self):
        # Completed close $4.99 fails the price floor; an intraday
        # spike to $20 is not a close and must not admit the name.
        bars = _bars(20, 4.99, 10_000_000) + [_today_bar(20.0, 500_000)]
        self.assertFalse(screen.passes_liquidity_floor(
            bars, symbol='AAA', now=NOW_OPEN))

    def test_in_progress_partial_volume_not_in_adv_window(self):
        # Completed ADV exactly $5M/day passes; today's partial bar
        # (tiny volume so far) must not drag the window below $5M.
        bars = _bars(20, 10.0, 500_000) + [_today_bar(10.0, 1_000)]
        self.assertTrue(screen.passes_liquidity_floor(
            bars, symbol='AAA', now=NOW_OPEN))

    def test_in_progress_volume_cannot_rescue_thin_adv(self):
        # Completed ADV $2M/day fails; a huge partial bar today must
        # not lift the trailing window over the floor.
        bars = _bars(20, 20.0, 100_000) + [_today_bar(20.0, 50_000_000)]
        self.assertFalse(screen.passes_liquidity_floor(
            bars, symbol='AAA', now=NOW_OPEN))

    def test_window_counts_completed_bars_only(self):
        # 19 completed + 1 in-progress is short history for a 20-bar
        # window, not a pass on 20 bars.
        bars = _bars(19, 20.0, 500_000) + [_today_bar(20.0, 500_000)]
        self.assertFalse(screen.passes_liquidity_floor(
            bars, symbol='AAA', now=NOW_OPEN))

    def test_todays_bar_counts_after_the_close(self):
        # After 16:00 ET today's bar is complete and is the last
        # close: $4.99 fails even though yesterday closed at $20.
        bars = _bars(20, 20.0, 500_000) + [_today_bar(4.99, 10_000_000)]
        self.assertFalse(screen.passes_liquidity_floor(
            bars, symbol='AAA', now=NOW_CLOSED))

    def test_no_symbol_raises_instead_of_legacy_behaviour(self):
        # Issue #154: without a symbol there is no way to tell which
        # bar is in-progress; the old path silently counted every
        # bar. Omitting it is now a TypeError, not a quiet fallback.
        bars = _bars(20, 20.0, 500_000) + [_today_bar(4.99, 10_000_000)]
        with self.assertRaises(TypeError):
            screen.passes_liquidity_floor(bars)


if __name__ == '__main__':
    unittest.main()
