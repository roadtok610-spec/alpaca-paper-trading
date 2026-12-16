#!/usr/bin/env python3
"""Tests for issue #195 — PR #194 review nits.

(1) Pin `now` once in both selector main()s + screen.py main(): the
selectors threaded one `now` to floor+ranking, but no main() passed
it, so production re-read the wall clock per call and a run straddling
16:00 ET close (or UTC midnight for crypto) could split early and
late symbols on different bar sets. Each main() now takes an
injectable `clock` and calls it exactly once; these tests inject an
ADVANCING fake clock (a fixed fake would pass even if each symbol
re-read the clock) across both boundaries and assert every entry
point uses the first tick for every symbol.

(2) No-completed-bars dollar ADV 0.0 was indistinguishable from a
genuine zero ADV. dollar_adv_with_reason returns (value, reason)
with reason 'no_completed_bars' vs 'zero_adv' ('ok' otherwise);
dollar_adv keeps returning the bare float for existing callers.

(3) symbol=None raised an illegible TypeError via the crypto check
and '' was silently treated as a stock; both now raise ValueError
naming the problem, at the shared split_completed_bars boundary.

Offline: synthetic bars, mocked fetches; no network, no orders.
Run from the repo root:

    python3 -m unittest discover -s tests -t .
    python3 tests/test_issue195_pin_now.py
"""
import contextlib
import datetime
import io
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import fetch_smallcap_slice as fss
import fetch_thincap_slice as fts
import screen
import trade

UTC = datetime.timezone.utc
# Friday 2026-12-11: 15:59 ET (bar in-progress) -> 16:01 ET (complete).
BEFORE_CLOSE = datetime.datetime(2026, 12, 11, 20, 59, tzinfo=UTC)
AFTER_CLOSE = datetime.datetime(2026, 12, 11, 21, 1, tzinfo=UTC)
# Same Friday: 23:59 UTC -> 00:01 UTC Saturday (crypto bar rolls).
BEFORE_UTC_MIDNIGHT = datetime.datetime(2026, 12, 11, 23, 59, tzinfo=UTC)
AFTER_UTC_MIDNIGHT = datetime.datetime(2026, 12, 12, 0, 1, tzinfo=UTC)
TODAY = datetime.date(2026, 12, 11)


class AdvancingClock:
    """Fake clock: each call returns the next tick (last repeats)."""

    def __init__(self, *ticks):
        self.ticks = list(ticks)
        self.calls = 0

    def __call__(self):
        tick = self.ticks[min(self.calls, len(self.ticks) - 1)]
        self.calls += 1
        return tick


def _bars(n, close, volume, end=TODAY - datetime.timedelta(days=1)):
    return [{'t': (end - datetime.timedelta(days=n - 1 - i)).isoformat()
             + 'T05:00:00Z',
             'o': close, 'h': close, 'l': close, 'c': close, 'v': volume}
            for i in range(n)]


def _today_bar(close, volume):
    return {'t': TODAY.isoformat() + 'T05:00:00Z', 'o': close,
            'h': close, 'l': close, 'c': close, 'v': volume}


def _run_main(module_main, argv, clock):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = module_main(argv, clock=clock)
    return rc, out.getvalue()


class TestSmallcapMainPinsNow(unittest.TestCase):
    def _run(self, clock, recent, candidates=('AAA', 'BBB')):
        with mock.patch.object(fss, 'fetch_wikipedia_tickers',
                               return_value=list(candidates)), \
             mock.patch.object(fss, 'load_universe', return_value=[]), \
             mock.patch.object(fss, 'fetch_bars', return_value=recent):
            return _run_main(fss.main, ['--select-only'], clock)

    def test_advancing_clock_across_close_uses_first_tick(self):
        # AAA completed ADV $10M beats BBB $9M; BBB's huge today bar
        # would flip the rank if a later symbol re-read the clock
        # after the close and counted today as complete.
        recent = {
            'AAA': _bars(60, 20.0, 500_000) + [_today_bar(20.0, 1_000)],
            'BBB': _bars(60, 20.0, 450_000)
                   + [_today_bar(20.0, 50_000_000)],
        }
        clock = AdvancingClock(BEFORE_CLOSE, AFTER_CLOSE)
        rc, out = self._run(clock, recent)
        self.assertEqual(rc, 0)
        self.assertEqual(clock.calls, 1)
        self.assertIn('selected: AAA, BBB', out)

    def test_advancing_clock_across_utc_midnight_uses_first_tick(self):
        seen = {}
        real = fss.select_slice

        def capture(candidates, recent_bars, now=None):
            seen['now'] = now
            return real(candidates, recent_bars, now=now)

        recent = {'AAA': _bars(60, 20.0, 500_000)}
        clock = AdvancingClock(BEFORE_UTC_MIDNIGHT, AFTER_UTC_MIDNIGHT)
        with mock.patch.object(fss, 'select_slice', capture):
            rc, _out = self._run(clock, recent, candidates=('AAA',))
        self.assertEqual(rc, 0)
        self.assertEqual(clock.calls, 1)
        self.assertEqual(seen['now'], BEFORE_UTC_MIDNIGHT)


class TestThincapMainPinsNow(unittest.TestCase):
    def _run(self, clock, recent, candidates=('AAA',)):
        spread = {'n': 1, 'median_bp': 10.0, 'q1_bp': 10.0,
                  'q3_bp': 10.0}
        with mock.patch.object(fts.fss, 'fetch_wikipedia_tickers',
                               return_value=list(candidates)), \
             mock.patch.object(fts, 'load_universe', return_value=[]), \
             mock.patch.object(fts, 'load_slice', return_value=[]), \
             mock.patch.object(fts.fss, 'fetch_bars',
                               return_value=recent), \
             mock.patch.object(fts, 'fetch_quoted_spreads',
                               return_value={}), \
             mock.patch.object(fts, 'median_read', return_value=spread), \
             mock.patch.object(fts, 'spread_read', return_value=spread):
            return _run_main(fts.main, ['--select-only'], clock)

    def test_advancing_clock_across_close_uses_first_tick(self):
        # Completed ADV $40M is in the $5-50M band; today's huge bar
        # counted complete would push AAA above the band.
        recent = {'AAA': _bars(60, 20.0, 2_000_000)
                  + [_today_bar(20.0, 50_000_000)]}
        clock = AdvancingClock(BEFORE_CLOSE, AFTER_CLOSE)
        rc, out = self._run(clock, recent)
        self.assertEqual(rc, 0)
        self.assertEqual(clock.calls, 1)
        self.assertIn('selected: AAA', out)

    def test_advancing_clock_across_utc_midnight_uses_first_tick(self):
        seen = {}
        real = fts.select_band

        def capture(candidates, recent_bars, now=None):
            seen['now'] = now
            return real(candidates, recent_bars, now=now)

        recent = {'AAA': _bars(60, 20.0, 500_000)}
        clock = AdvancingClock(BEFORE_UTC_MIDNIGHT, AFTER_UTC_MIDNIGHT)
        with mock.patch.object(fts, 'select_band', capture):
            rc, _out = self._run(clock, recent)
        self.assertEqual(rc, 0)
        self.assertEqual(clock.calls, 1)
        self.assertEqual(seen['now'], BEFORE_UTC_MIDNIGHT)


class TestScreenMainPinsNow(unittest.TestCase):
    def _run(self, clock):
        # AAA is a slice name: 20 completed bars clear the floor;
        # today's $1 bar counted complete would fail the price leg.
        stock_bars = {
            'AAA': _bars(20, 20.0, 500_000) + [_today_bar(1.0, 1_000)],
            'SPY': _bars(25, 100.0, 1_000_000),
        }
        crypto_bars = _bars(25, 100.0, 1_000)
        seen_floor, seen_score = [], []
        real_floor = screen.passes_liquidity_floor

        def floor(bars, symbol, **kw):
            seen_floor.append(kw.get('now'))
            return real_floor(bars, symbol, **kw)

        def score(bars, symbol, now=None):
            seen_score.append((symbol, now))
            return {'last': 100.0, 'ma5': 100.0, 'ma20': 100.0,
                    'ret5': 0.0, 'rsi': 50.0, 'vol': 1.0, 'range': 50.0,
                    'score': 3, 'flags': [], 'read': 'mixed'}

        with mock.patch.object(screen, 'load_universe',
                               return_value=['AAA', 'BTC/USD', 'SPY']), \
             mock.patch.object(screen, 'load_slice',
                               return_value=['AAA']), \
             mock.patch.object(screen, 'fetch_stock_bars',
                               return_value=stock_bars), \
             mock.patch.object(screen.trade, 'bars',
                               side_effect=lambda s, n: crypto_bars
                               if '/' in s else stock_bars['SPY']), \
             mock.patch.object(screen, 'passes_liquidity_floor', floor), \
             mock.patch.object(screen, 'score_symbol_bars', score):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                screen.main([], clock=clock)
        return out.getvalue(), seen_floor, seen_score

    def test_advancing_clock_across_close_uses_first_tick(self):
        clock = AdvancingClock(BEFORE_CLOSE, AFTER_CLOSE)
        out, seen_floor, seen_score = self._run(clock)
        self.assertEqual(clock.calls, 1)
        self.assertEqual(seen_floor, [BEFORE_CLOSE])
        self.assertTrue(seen_score)
        self.assertTrue(all(now == BEFORE_CLOSE
                            for _sym, now in seen_score))
        # Floor passed on the pinned pre-close split: AAA screened,
        # not listed illiquid.
        self.assertNotIn('below liquidity floor', out)

    def test_advancing_clock_across_utc_midnight_uses_first_tick(self):
        clock = AdvancingClock(BEFORE_UTC_MIDNIGHT, AFTER_UTC_MIDNIGHT)
        _out, seen_floor, seen_score = self._run(clock)
        self.assertEqual(clock.calls, 1)
        self.assertEqual(seen_floor, [BEFORE_UTC_MIDNIGHT])
        # Crypto included: its bar split is the UTC-midnight one.
        self.assertIn('BTC/USD', [sym for sym, _now in seen_score])
        self.assertTrue(all(now == BEFORE_UTC_MIDNIGHT
                            for _sym, now in seen_score))


class TestDollarAdvReason(unittest.TestCase):
    def test_genuine_zero_vs_no_completed_bars(self):
        # Completed bars exist but traded zero dollars.
        zero = _bars(60, 20.0, 0)
        value, reason = fss.dollar_adv_with_reason(
            zero, 60, 'AAA', now=BEFORE_CLOSE)
        self.assertEqual(value, 0.0)
        self.assertEqual(reason, 'zero_adv')
        # Only today's in-progress bar: nothing completed.
        value2, reason2 = fss.dollar_adv_with_reason(
            [_today_bar(20.0, 500_000)], 60, 'AAA', now=BEFORE_CLOSE)
        self.assertEqual(value2, 0.0)
        self.assertEqual(reason2, 'no_completed_bars')
        self.assertNotEqual(reason, reason2)

    def test_positive_adv_reason_ok_and_bare_float_unchanged(self):
        bars = _bars(60, 20.0, 500_000)
        value, reason = fss.dollar_adv_with_reason(
            bars, 60, 'AAA', now=BEFORE_CLOSE)
        self.assertEqual((value, reason), (10_000_000.0, 'ok'))
        self.assertEqual(
            fss.dollar_adv(bars, 60, 'AAA', now=BEFORE_CLOSE),
            10_000_000.0)
        self.assertEqual(
            fss.dollar_adv([_today_bar(20.0, 500_000)], 60, 'AAA',
                           now=BEFORE_CLOSE), 0.0)


class TestSymbolLegibility(unittest.TestCase):
    def test_none_and_empty_symbol_raise_value_error(self):
        bars = _bars(5, 20.0, 500_000)
        for bad in (None, '', '   '):
            with self.assertRaises(ValueError):
                trade.split_completed_bars(bars, bad, BEFORE_CLOSE)
            with self.assertRaises(ValueError):
                trade.bar_is_complete(bars[-1], bad, BEFORE_CLOSE)
            with self.assertRaises(ValueError):
                fss.dollar_adv(bars, 60, bad, now=BEFORE_CLOSE)
            with self.assertRaises(ValueError):
                screen.passes_liquidity_floor(bars, symbol=bad,
                                              now=BEFORE_CLOSE)

    def test_empty_bars_still_validates_symbol(self):
        with self.assertRaises(ValueError):
            trade.split_completed_bars([], None, BEFORE_CLOSE)
        self.assertEqual(
            trade.split_completed_bars([], 'AAA', BEFORE_CLOSE),
            ([], None))


if __name__ == '__main__':
    unittest.main()
