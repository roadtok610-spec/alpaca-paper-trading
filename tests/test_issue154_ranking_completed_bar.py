#!/usr/bin/env python3
"""Tests for issue #154 — PR #153 review nits.

Two nits from the issue #108 fix: (1) the ranking dollar_adv in
fetch_smallcap_slice (and the band ADV in fetch_thincap_slice, which
reuses it) still included the in-progress bar, so slice selection
stayed time-of-day dependent intraday even though the liquidity
floor used completed bars; (2) the symbol-less legacy path in
screen.passes_liquidity_floor failed silent — a future caller
omitting `symbol` kept in-progress-bar behaviour with no signal.

Fix: dollar_adv takes a required `symbol` (and optional `now`) and
averages completed bars only; select_slice / select_band thread
`now` through floor and ranking alike; passes_liquidity_floor's
`symbol` is required, so omitting it raises TypeError.

Offline: synthetic bars only; no network, no orders, no live state.
Run from the repo root:

    python3 -m unittest discover -s tests -t .
    python3 tests/test_issue154_ranking_completed_bar.py
"""
import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import fetch_smallcap_slice as fss
import fetch_thincap_slice as fts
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


class TestDollarAdvCompletedBars(unittest.TestCase):
    def test_in_progress_bar_excluded_from_ranking_adv(self):
        # 60 completed bars at $10M/day; a huge partial bar today
        # must not lift the ranking ADV intraday.
        bars = _bars(60, 20.0, 500_000) + [_today_bar(20.0, 50_000_000)]
        self.assertAlmostEqual(
            fss.dollar_adv(bars, 60, 'AAA', now=NOW_OPEN), 10_000_000.0)

    def test_tiny_partial_bar_does_not_drag_ranking_adv(self):
        # Early-session partial volume must not drag the ADV down.
        bars = _bars(60, 20.0, 500_000) + [_today_bar(20.0, 1_000)]
        self.assertAlmostEqual(
            fss.dollar_adv(bars, 60, 'AAA', now=NOW_OPEN), 10_000_000.0)

    def test_todays_bar_counts_after_the_close(self):
        # After 16:00 ET today's bar is complete and enters the
        # window: 59 x $10M + 1 x $20M over 60 bars.
        bars = _bars(60, 20.0, 500_000) + [_today_bar(20.0, 1_000_000)]
        self.assertAlmostEqual(
            fss.dollar_adv(bars, 60, 'AAA', now=NOW_CLOSED),
            (59 * 10_000_000 + 20_000_000) / 60)

    def test_no_completed_bars_is_zero(self):
        self.assertEqual(
            fss.dollar_adv([_today_bar(20.0, 500_000)], 60, 'AAA',
                           now=NOW_OPEN), 0.0)

    def test_symbol_is_required(self):
        with self.assertRaises(TypeError):
            fss.dollar_adv(_bars(60, 20.0, 500_000), 60)


class TestSelectionRankingCompletedBars(unittest.TestCase):
    def test_select_slice_rank_not_flipped_by_partial_bar(self):
        # AAA completed ADV $10M/day beats BBB's $9M/day; BBB's huge
        # in-progress bar would flip the rank if it counted.
        recent = {
            'AAA': _bars(60, 20.0, 500_000) + [_today_bar(20.0, 1_000)],
            'BBB': _bars(60, 20.0, 450_000)
                   + [_today_bar(20.0, 50_000_000)],
        }
        selected, stats = fss.select_slice(['AAA', 'BBB'], recent,
                                           now=NOW_OPEN)
        self.assertEqual(selected, ['AAA', 'BBB'])
        self.assertAlmostEqual(stats['adv_max'], 10_000_000.0)

    def test_select_band_not_pushed_above_band_by_partial_bar(self):
        # Completed ADV $40M/day is inside the $5-50M band; a huge
        # partial bar today must not push the name above the band.
        recent = {
            'AAA': _bars(60, 20.0, 2_000_000)
                   + [_today_bar(20.0, 50_000_000)],
        }
        selected, stats, band = fts.select_band(['AAA'], recent,
                                                now=NOW_OPEN)
        self.assertEqual(selected, ['AAA'])
        self.assertEqual(stats['above_band'], 0)
        self.assertAlmostEqual(band[0][1], 40_000_000.0)


class TestSymbolRequired(unittest.TestCase):
    def test_floor_without_symbol_raises(self):
        with self.assertRaises(TypeError):
            screen.passes_liquidity_floor(_bars(20, 20.0, 500_000))


if __name__ == '__main__':
    unittest.main()
