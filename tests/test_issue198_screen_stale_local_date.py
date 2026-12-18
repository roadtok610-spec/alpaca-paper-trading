#!/usr/bin/env python3
"""Tests for issue #198 nit 1 — screen stale-check local date.

PR #196 pinned `now` once in screen.main() and read the stale-check
date off that pinned instant as now.date(). `now` is aware UTC, so
on a local evening west of UTC that is tomorrow's date: a name
exactly 4 local days since its last bar flips stale in the evening
but not the morning. The fix reads now.astimezone().date(), the
local date, preserving the pre-#195 semantics while still reading
the single pinned instant.

These tests pin the evening boundary in America/Vancouver (UTC-7
in December 2026): 2026-12-16 03:00 UTC is 2026-12-15 20:00 local.
A last bar on 2026-12-11 is 4 local days old (not stale) but 5 UTC
days old (stale under the old reading); a last bar on 2026-12-10
is 5 local days old and must still be stale.

Follow-ups from Data's PR #200 review (recorded on issue #198):
only the local DATE is load-bearing, so the premise accepts a
UTC-8 host (older tzdata reading Vancouver as PST) as well as
UTC-7, and the crypto stale leg — which shares the same `today`
— gets its own evening-boundary tests instead of relying on the
stock leg's.

Offline: synthetic bars, mocked fetches; no network, no orders.
Run from the repo root:

    python3 -m unittest discover -s tests -t .
    python3 tests/test_issue198_screen_stale_local_date.py
"""
import contextlib
import datetime
import io
import os
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import screen

UTC = datetime.timezone.utc
# 2026-12-15 20:00 America/Vancouver (UTC-7) = 2026-12-16 03:00 UTC.
LOCAL_EVENING = datetime.datetime(2026, 12, 16, 3, 0, tzinfo=UTC)


def _bars_ending(end, n=25):
    return [{'t': (end - datetime.timedelta(days=n - 1 - i)).isoformat()
             + 'T05:00:00Z',
             'o': 20.0, 'h': 20.0, 'l': 20.0, 'c': 20.0, 'v': 500_000}
            for i in range(n)]


@unittest.skipUnless(hasattr(time, 'tzset'),
                     'needs time.tzset to pin the local timezone')
class TestScreenStaleCheckLocalDate(unittest.TestCase):
    def setUp(self):
        self._old_tz = os.environ.get('TZ')
        os.environ['TZ'] = 'America/Vancouver'
        time.tzset()
        # Guard the premise: the local DATE is what the stale
        # check reads, so that is what must hold. The offset is
        # not load-bearing — UTC-7 (BC permanent Pacific) and
        # UTC-8 (older tzdata reading Vancouver as PST) both put
        # LOCAL_EVENING on Dec 15 local, and the boundary cases
        # below mean the same thing under either. Fail loudly
        # only if the evening itself moves to a different date.
        local = LOCAL_EVENING.astimezone()
        self.assertEqual(local.date(), datetime.date(2026, 12, 15))
        self.assertIn(local.utcoffset(),
                      (datetime.timedelta(hours=-7),
                       datetime.timedelta(hours=-8)))

    def tearDown(self):
        if self._old_tz is None:
            os.environ.pop('TZ', None)
        else:
            os.environ['TZ'] = self._old_tz
        time.tzset()

    def _run(self, aaa_last_bar, crypto_last_bar=None):
        stock_bars = {
            'AAA': _bars_ending(aaa_last_bar),
            'SPY': _bars_ending(datetime.date(2026, 12, 15)),
        }
        universe = ['AAA', 'SPY']
        crypto_bars = None
        if crypto_last_bar is not None:
            universe.append('BTC/USD')
            crypto_bars = _bars_ending(crypto_last_bar)
        scored = []

        def score(bars, symbol, now=None):
            scored.append(symbol)
            return {'last': 20.0, 'ma5': 20.0, 'ma20': 20.0,
                    'ret5': 0.0, 'rsi': 50.0, 'vol': 1.0, 'range': 50.0,
                    'score': 3, 'flags': [], 'read': 'mixed'}

        def trade_bars(symbol, n):
            if symbol == 'BTC/USD':
                return crypto_bars
            return stock_bars['SPY']

        with mock.patch.object(screen, 'load_universe',
                               return_value=universe), \
             mock.patch.object(screen, 'load_slice', return_value=[]), \
             mock.patch.object(screen, 'fetch_stock_bars',
                               return_value=stock_bars), \
             mock.patch.object(screen.trade, 'bars',
                               side_effect=trade_bars), \
             mock.patch.object(screen, 'score_symbol_bars', score):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                screen.main([], clock=lambda: LOCAL_EVENING)
        return out.getvalue(), scored

    def test_exactly_four_local_days_not_stale_in_evening(self):
        # Last bar Dec 11: 4 local days before Dec 15 (not stale),
        # 5 UTC days before Dec 16 (stale under now.date()).
        out, scored = self._run(datetime.date(2026, 12, 11))
        self.assertIn('AAA', scored)
        self.assertNotIn('stale:', out)

    def test_five_local_days_still_stale_in_evening(self):
        # Last bar Dec 10: 5 local days before Dec 15 — genuinely
        # stale, the local-date reading must not widen the window.
        out, scored = self._run(datetime.date(2026, 12, 10))
        self.assertNotIn('AAA', scored)
        self.assertIn('stale: 1 (AAA)', out)

    def test_crypto_exactly_four_local_days_not_stale_in_evening(self):
        # The crypto stale leg shares `today` with the stock leg;
        # pin its evening boundary directly (PR #200 review nit)
        # instead of inferring it from the stock tests. AAA is
        # fresh here so only the crypto leg is at the boundary.
        out, scored = self._run(datetime.date(2026, 12, 15),
                                crypto_last_bar=datetime.date(2026, 12, 11))
        self.assertIn('BTC/USD', scored)
        self.assertNotIn('stale:', out)

    def test_crypto_five_local_days_still_stale_in_evening(self):
        out, scored = self._run(datetime.date(2026, 12, 15),
                                crypto_last_bar=datetime.date(2026, 12, 10))
        self.assertNotIn('BTC/USD', scored)
        self.assertIn('stale: 1 (BTC/USD)', out)

    def test_evening_boundary_same_on_utc_minus_8_host(self):
        # A host whose tzdata reads the Pacific zone as PST
        # (UTC-8 in December) puts LOCAL_EVENING at Dec 15 19:00
        # local — same local date, so the 4-day case must still
        # not be stale. This is the premise the setUp guard now
        # accepts; pin the semantics, not just the guard.
        os.environ['TZ'] = 'America/Los_Angeles'
        time.tzset()
        local = LOCAL_EVENING.astimezone()
        self.assertEqual(local.utcoffset(), datetime.timedelta(hours=-8))
        self.assertEqual(local.date(), datetime.date(2026, 12, 15))
        out, scored = self._run(datetime.date(2026, 12, 11))
        self.assertIn('AAA', scored)
        self.assertNotIn('stale:', out)


if __name__ == '__main__':
    unittest.main()
