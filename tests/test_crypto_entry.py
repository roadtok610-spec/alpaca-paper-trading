"""Crypto entry_date (issue #4): crypto buys record entry_date/entry/stop
at fill time, and evaluate_exits applies the entry-day guard to crypto.

Acceptance (from the issue): a crypto position bought today with a +6%
close HOLDs; the same position tomorrow EXITs TP5.

Self-contained: no dependency on the issue-#3 suite (still in review as
PR #10). Run from the repo root with the standard library only:

    python3 -m unittest discover -s tests -t .

No network, no orders, no live state.json — _book_fill works on a plain
dict, evaluate_exits is pure.
"""
import datetime
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import trade  # noqa: E402


def bar(date, o=100.0, h=110.0, l=90.0, c=100.0, v=1000):
    """One daily bar dict, as returned by trade.bars()."""
    return {'t': date + 'T00:00:00Z', 'o': o, 'h': h, 'l': l, 'c': c,
            'v': v}


def shift(date, days):
    d = datetime.date.fromisoformat(date) + datetime.timedelta(days=days)
    return d.isoformat()


def crypto_position(entry_date='2026-12-09', **over):
    """A crypto position bought at $100 (stop $95) on entry_date."""
    pos = {'qty': 0.002, 'avg_cost': 100.0, 'entry': 100.0,
           'entry_date': entry_date, 'stop': 95.0, 'kind': 'crypto'}
    pos.update(over)
    return pos


def fresh_state():
    return {'cash': 2000.0, 'positions': {}, 'started': '2026-12-01',
            'virtual_budget': 2000}


class TestCryptoBuyRecordsEntry(unittest.TestCase):
    def test_buy_records_entry_date_entry_stop(self):
        state = fresh_state()
        trade._book_fill(state, 'BTC/USD', 'buy', 0.002, 50000.0)
        pos = state['positions']['BTC/USD']
        self.assertEqual(pos['entry_date'], trade._utc_today())
        self.assertEqual(pos['entry'], 50000.0)
        self.assertEqual(pos['stop'], 47500.0)
        self.assertEqual(pos['kind'], 'crypto')
        self.assertEqual((pos['qty'], pos['avg_cost']),
                         (0.002, 50000.0))

    def test_add_keeps_original_entry_date(self):
        # First buy on 2026-12-09, second buy the next day: the guard
        # is about the first entry, so entry_date must not move, while
        # entry/stop track the blended avg_cost (as evaluate_exits
        # fell back to avg_cost before this change).
        state = fresh_state()
        with mock.patch.object(trade, '_utc_today',
                               return_value='2026-12-09'):
            trade._book_fill(state, 'ETH/USD', 'buy', 0.01, 3000.0)
        with mock.patch.object(trade, '_utc_today',
                               return_value='2026-12-10'):
            trade._book_fill(state, 'ETH/USD', 'buy', 0.01, 3200.0)
        pos = state['positions']['ETH/USD']
        self.assertEqual(pos['entry_date'], '2026-12-09')
        self.assertEqual(pos['avg_cost'], 3100.0)
        self.assertEqual(pos['entry'], 3100.0)
        self.assertEqual(pos['stop'], 2945.0)

    def test_partial_sell_keeps_entry_fields(self):
        state = fresh_state()
        trade._book_fill(state, 'BTC/USD', 'buy', 0.002, 50000.0)
        trade._book_fill(state, 'BTC/USD', 'sell', 0.001, 51000.0)
        pos = state['positions']['BTC/USD']
        self.assertEqual(pos['entry_date'], trade._utc_today())
        self.assertEqual(pos['entry'], 50000.0)
        self.assertEqual(pos['stop'], 47500.0)

    def test_stock_buy_records_no_entry_fields(self):
        # Plain stock buys (shell=None) are untouched: no entry_date,
        # entry, stop or kind — buy-shell still owns those fields.
        state = fresh_state()
        trade._book_fill(state, 'AAA', 'buy', 3.0, 100.0)
        pos = state['positions']['AAA']
        for key in ('entry_date', 'entry', 'stop', 'kind'):
            self.assertNotIn(key, pos)


class TestCryptoEntryDayGuard(unittest.TestCase):
    def decide(self, pos, last_bar):
        b = [bar(last_bar[0], o=last_bar[1], h=110.0, l=last_bar[2],
                 c=last_bar[3])]
        # Issue #64: pin `now` to the day after the fixture bar so the
        # bar is complete no matter which day the suite runs — the
        # 2026-12-09 fixtures failed on Dec 9 UTC before this.
        d = (datetime.date.fromisoformat(last_bar[0])
             + datetime.timedelta(days=1))
        now = datetime.datetime(d.year, d.month, d.day, 12, 0,
                                tzinfo=datetime.timezone.utc)
        return trade.evaluate_exits({'BTC/USD': pos}, {'BTC/USD': b},
                                    now=now)

    def test_acceptance_entry_day_holds_then_exits(self):
        # End to end through the real fill path: buy today, +6% close
        # HOLDs; the same position tomorrow EXITs TP5.
        state = fresh_state()
        trade._book_fill(state, 'BTC/USD', 'buy', 0.002, 50000.0)
        pos = state['positions']['BTC/USD']
        entry_date = pos['entry_date']
        # Today: close +6% over entry.
        decisions, _ = self.decide(
            pos, (entry_date, 50000.0, 49000.0, 53000.0))
        d = decisions[0]
        self.assertEqual(d['action'], 'HOLD')
        self.assertEqual(d['note'], 'entry day — no management')
        # Tomorrow: same +6% close exits.
        decisions, _ = self.decide(
            pos, (shift(entry_date, 1), 50000.0, 49000.0, 53000.0))
        d = decisions[0]
        self.assertEqual((d['action'], d['reason'], d['exit_px']),
                         ('EXIT', 'TP5', 53000.0))

    def test_entry_day_stop_holds(self):
        # Same-day stop touch is guarded too, not just TP5.
        decisions, _ = self.decide(
            crypto_position(),
            ('2026-12-09', 100.0, 90.0, 100.0))
        d = decisions[0]
        self.assertEqual(d['action'], 'HOLD')
        self.assertEqual(d['note'], 'entry day — no management')

    def test_entry_day_gap_holds(self):
        # Same-day gap through the stop is guarded too.
        decisions, _ = self.decide(
            crypto_position(),
            ('2026-12-09', 90.0, 85.0, 92.0))
        self.assertEqual(decisions[0]['action'], 'HOLD')

    def test_legacy_crypto_without_entry_date_still_managed(self):
        # Positions bought before entry_date was recorded keep the old
        # behaviour: a +6% close exits TP5.
        pos = crypto_position()
        del pos['entry_date']
        decisions, _ = self.decide(
            pos, ('2026-12-09', 100.0, 96.0, 106.0))
        d = decisions[0]
        self.assertEqual((d['action'], d['reason'], d['exit_px']),
                         ('EXIT', 'TP5', 106.0))

    def test_legacy_decision_is_date_robust(self):
        # Issue #64: same wall-clock independence as the TP5 test in
        # test_exits.py — a legacy position (no entry_date) must exit
        # TP5 whether `now` is just after the fixture or a year later.
        pos = crypto_position()
        del pos['entry_date']
        b = [bar('2026-12-09', o=100.0, h=110.0, l=96.0, c=106.0)]
        for day in ('2026-12-10', '2027-12-10'):
            n = datetime.datetime.fromisoformat(day).replace(
                hour=12, tzinfo=datetime.timezone.utc)
            decisions, _ = trade.evaluate_exits(
                {'BTC/USD': pos}, {'BTC/USD': b}, now=n)
            d = decisions[0]
            self.assertEqual((d['action'], d['reason'], d['exit_px']),
                             ('EXIT', 'TP5', 106.0))

    def test_bar_older_than_entry_date_holds(self):
        # Fill landed just after UTC midnight, before the new daily bar
        # arrived: the last bar predates the position, so manage
        # nothing against it.
        decisions, _ = self.decide(
            crypto_position(entry_date='2026-12-10'),
            ('2026-12-09', 100.0, 96.0, 106.0))
        d = decisions[0]
        self.assertEqual(d['action'], 'HOLD')
        self.assertEqual(d['note'], 'entry day — no management')

    def test_next_day_stop_exits(self):
        # The guard lifts the day after entry: a stop touch exits.
        decisions, _ = self.decide(
            crypto_position(),
            ('2026-12-10', 100.0, 90.0, 100.0))
        d = decisions[0]
        self.assertEqual((d['action'], d['reason'], d['exit_px']),
                         ('EXIT', 'STOP', 95.0))


if __name__ == '__main__':
    unittest.main()
