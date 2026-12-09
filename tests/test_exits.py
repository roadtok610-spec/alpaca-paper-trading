"""Exit decisions: evaluate_exits() in trade.py.

Fixture: flat bars (o=100, h=110, l=90, c=100) so ATR(14) = ATR(22) =
$20. The position entered 2026-12-01 at $100 with stop $60. Bars run
2026-11-12..12-09 unless a test says otherwise, so hold_days = 8 on
the last bar. `now` is pinned to the day after the last bar in every
decide() helper (issue #64), so the fixtures stay complete whatever
day the suite runs. Positions may still carry a legacy `chand` field from
before issue #30 removed the Chandelier exit; the shell ignores it.
"""
import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import trade
from helpers import bar, date_range, flat_bars, stock_position


def _now_after(bars):
    """A `now` one day after the last fixture bar (12:00 UTC).

    evaluate_exits() treats a bar dated today as in-progress, so a
    fixture whose last bar is dated today loses its close-based exits.
    Pinning `now` to the day after the last bar keeps every fixture
    bar complete no matter which day the suite runs — the 2026-12-09
    fixtures failed on Dec 9 UTC before this (issue #64).
    """
    last = bars[-1]['t'][:10]
    d = datetime.date.fromisoformat(last) + datetime.timedelta(days=1)
    return datetime.datetime(d.year, d.month, d.day, 12, 0,
                             tzinfo=datetime.timezone.utc)


def bars_with_last(last):
    """28 flat bars 2026-11-12..12-09 with the last bar replaced."""
    b = flat_bars('2026-11-12', 28)
    b[-1] = bar('2026-12-09', **last)
    return b


class TestStockExits(unittest.TestCase):
    def decide(self, pos=None, bars=None):
        pos = pos if pos is not None else stock_position()
        bars = bars if bars is not None else bars_with_last({})
        return trade.evaluate_exits({'AAA': pos}, {'AAA': bars},
                                    now=_now_after(bars))

    def test_hold_updates_hold_days_only(self):
        decisions, updates = self.decide(bars=bars_with_last({'c': 101.0}))
        self.assertEqual(decisions[0]['action'], 'HOLD')
        self.assertEqual(updates, [('AAA', {'hold_days': 8})])
        self.assertIn('hold 8d', decisions[0]['note'])

    def test_gap_through_stop(self):
        decisions, _ = self.decide(
            bars=bars_with_last({'o': 55.0, 'h': 110.0, 'l': 50.0,
                                 'c': 58.0}))
        d = decisions[0]
        self.assertEqual((d['action'], d['reason'], d['exit_px']),
                         ('EXIT', 'STOP-ATR-GAP', 55.0))

    def test_gap_through_old_chandelier_level_holds(self):
        # Issue #30: the Chandelier is gone — an open below the old
        # ratcheted Chandelier ($70) but above the $60 stop holds now.
        decisions, _ = self.decide(
            pos=stock_position(chand=70.0),
            bars=bars_with_last({'o': 65.0}))
        d = decisions[0]
        self.assertEqual(d['action'], 'HOLD')

    def test_touch_stop(self):
        decisions, _ = self.decide(bars=bars_with_last({'l': 58.0}))
        d = decisions[0]
        self.assertEqual((d['action'], d['reason'], d['exit_px']),
                         ('EXIT', 'STOP-ATR', 60.0))

    def test_touch_old_chandelier_level_holds(self):
        # Issue #30: the Chandelier is gone — a low touching the old
        # level ($70) but staying above the $60 stop holds now.
        decisions, _ = self.decide(
            pos=stock_position(chand=70.0),
            bars=bars_with_last({'l': 65.0}))
        d = decisions[0]
        self.assertEqual(d['action'], 'HOLD')

    def test_take_profit_5pct(self):
        decisions, _ = self.decide(bars=bars_with_last({'c': 106.0}))
        d = decisions[0]
        self.assertEqual((d['action'], d['reason'], d['exit_px']),
                         ('EXIT', 'TP5', 106.0))

    def test_tp5_beats_time21(self):
        # 40 bars ending 2026-12-22: hold_days = 21, close +6%.
        b = flat_bars('2026-11-13', 40)
        b[-1] = bar('2026-12-22', c=106.0)
        decisions, _ = self.decide(bars=b)
        self.assertEqual(decisions[0]['reason'], 'TP5')

    def test_time21(self):
        b = flat_bars('2026-11-13', 40)
        b[-1] = bar('2026-12-22', c=100.0)
        decisions, updates = self.decide(bars=b)
        d = decisions[0]
        self.assertEqual((d['action'], d['reason'], d['exit_px']),
                         ('EXIT', 'TIME-21', 100.0))
        self.assertEqual(updates[0][1]['hold_days'], 21)

    def test_time10_flat_or_down(self):
        # 30 bars ending 2026-12-11: hold_days = 10, close below entry.
        b = flat_bars('2026-11-12', 30)
        b[-1] = bar('2026-12-11', c=99.0)
        decisions, _ = self.decide(bars=b)
        d = decisions[0]
        self.assertEqual((d['action'], d['reason'], d['exit_px']),
                         ('EXIT', 'TIME-10', 99.0))

    def test_time10_not_when_up(self):
        b = flat_bars('2026-11-12', 30)
        b[-1] = bar('2026-12-11', c=101.0)
        decisions, _ = self.decide(bars=b)
        self.assertEqual(decisions[0]['action'], 'HOLD')

    def test_entry_day_skip(self):
        # Same-day gap would exit — but D1 never manages on entry day.
        decisions, updates = self.decide(
            pos=stock_position(entry_date='2026-12-09'),
            bars=bars_with_last({'o': 55.0, 'l': 50.0, 'c': 58.0}))
        d = decisions[0]
        self.assertEqual(d['action'], 'HOLD')
        self.assertEqual(d['note'], 'entry day — no management')
        self.assertEqual(updates, [])

    def test_last_bar_high_does_not_exit(self):
        # The last bar's $200 high used to raise the Chandelier
        # ratchet; with the Chandelier gone (issue #30) it must not
        # exit the position, and updates carry no chand value.
        decisions, updates = self.decide(
            pos=stock_position(chand=40.0),
            bars=bars_with_last({'h': 200.0}))
        self.assertEqual(decisions[0]['action'], 'HOLD')
        self.assertEqual(updates, [('AAA', {'hold_days': 8})])

    def test_no_bars(self):
        decisions, _ = trade.evaluate_exits({'AAA': stock_position()},
                                            {'AAA': []})
        d = decisions[0]
        self.assertEqual(d['action'], 'HOLD')
        self.assertIn('no bars', d['note'])

    def test_no_shell_state(self):
        pos = {'qty': 3.0, 'avg_cost': 100.0}
        decisions, _ = trade.evaluate_exits({'AAA': pos},
                                            {'AAA': bars_with_last({})})
        d = decisions[0]
        self.assertEqual(d['action'], 'HOLD')
        self.assertIn('no shell state', d['note'])


def crypto_pos(**over):
    pos = {'qty': 0.5, 'avg_cost': 100.0, 'entry': 100.0,
           'entry_date': '2026-12-01', 'kind': 'crypto'}
    pos.update(over)
    return pos


def crypto_bars(last):
    # Base bars sit inside the $95 stop / $105 TP5 band (o=100, h=104,
    # l=96, c=100), so only the overridden fields can trigger an exit.
    b = flat_bars('2026-12-05', 5, o=100.0, h=104.0, l=96.0, c=100.0)
    merged = {'o': 100.0, 'h': 104.0, 'l': 96.0, 'c': 100.0}
    merged.update(last)
    b[-1] = bar('2026-12-09', **merged)
    return b


class TestCryptoExits(unittest.TestCase):
    def decide(self, pos=None, last=None):
        pos = pos if pos is not None else crypto_pos()
        last = last if last is not None else {}
        bars = crypto_bars(last)
        return trade.evaluate_exits({'BTC/USD': pos},
                                    {'BTC/USD': bars},
                                    now=_now_after(bars))

    def test_stop_gap(self):
        # No explicit stop recorded: default stop is entry * 0.95.
        decisions, _ = self.decide(last={'o': 94.0})
        d = decisions[0]
        self.assertEqual((d['action'], d['reason'], d['exit_px']),
                         ('EXIT', 'STOP-GAP', 94.0))

    def test_stop_touch(self):
        decisions, _ = self.decide(last={'l': 94.0})
        d = decisions[0]
        self.assertEqual((d['action'], d['reason'], d['exit_px']),
                         ('EXIT', 'STOP', 95.0))

    def test_explicit_stop_used(self):
        decisions, _ = self.decide(pos=crypto_pos(stop=90.0),
                                   last={'o': 92.0, 'l': 89.0})
        d = decisions[0]
        self.assertEqual((d['action'], d['reason'], d['exit_px']),
                         ('EXIT', 'STOP', 90.0))

    def test_take_profit_5pct(self):
        decisions, _ = self.decide(last={'c': 106.0})
        d = decisions[0]
        self.assertEqual((d['action'], d['reason'], d['exit_px']),
                         ('EXIT', 'TP5', 106.0))

    def test_take_profit_decision_is_date_robust(self):
        # Issue #64: this fixture failed on Dec 9 UTC because the last
        # bar was in-progress that day. The decision must not depend
        # on the wall clock — same exit for a `now` just after the
        # fixture and a year later.
        pos, bars = crypto_pos(), crypto_bars({'c': 106.0})
        for day in ('2026-12-10', '2027-12-10'):
            n = datetime.datetime.fromisoformat(day).replace(
                hour=12, tzinfo=datetime.timezone.utc)
            decisions, _ = trade.evaluate_exits(
                {'BTC/USD': pos}, {'BTC/USD': bars}, now=n)
            d = decisions[0]
            self.assertEqual((d['action'], d['reason'], d['exit_px']),
                             ('EXIT', 'TP5', 106.0))

    def test_hold(self):
        decisions, _ = self.decide()
        self.assertEqual(decisions[0]['action'], 'HOLD')

    def test_entry_day_skip_for_crypto(self):
        # Issue #4: crypto now records entry_date and the entry-day
        # guard applies — a gap on entry day HOLDs instead of exiting.
        decisions, _ = self.decide(pos=crypto_pos(entry_date='2026-12-09'),
                                   last={'o': 94.0})
        d = decisions[0]
        self.assertEqual(d['action'], 'HOLD')
        self.assertEqual(d['note'], 'entry day — no management')

    def test_no_entry_recorded(self):
        decisions, _ = self.decide(pos={'qty': 0.5})
        d = decisions[0]
        self.assertEqual(d['action'], 'HOLD')
        self.assertIn('no entry recorded', d['note'])


if __name__ == '__main__':
    unittest.main()
