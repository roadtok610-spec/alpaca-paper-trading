"""Issue #30: adopt V-A — remove the Chandelier exit from the live shell.

The live shell must never produce a CHAND or CHAND-GAP exit, in the
sim's exit order (gap -> touch -> TP5 -> TIME-21 -> TIME-10), and a
fresh buy-shell must record no `chand` field. A legacy position that
still carries a `chand` value is managed normally — the field is
ignored, not treated as missing shell state.

Bars run 2026-11-12..12-09, so hold_days = 8 on the last bar. `now`
is pinned to the day after the last bar in decide() (issue #70), so
the fixtures stay complete whatever day the suite runs.
"""
import contextlib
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
from helpers import FakeState, bar, flat_bars, stock_position


def _now_after(bars):
    """A `now` one day after the last fixture bar (12:00 UTC).

    evaluate_exits() treats a bar dated today as in-progress, so a
    fixture whose last bar is dated today loses its close-based exits.
    Pinning `now` to the day after the last bar keeps every fixture
    bar complete no matter which day the suite runs — the 2026-12-09
    fixtures failed on Dec 9 (hold_days 7, not 8) before this
    (issue #70).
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


class TestNoChandelierExits(unittest.TestCase):
    def decide(self, pos=None, bars=None):
        pos = pos if pos is not None else stock_position()
        bars = bars if bars is not None else bars_with_last({})
        return trade.evaluate_exits({'AAA': pos}, {'AAA': bars},
                                    now=_now_after(bars))

    def test_gap_through_old_chandelier_level_holds(self):
        # Was CHAND-GAP: open $65 is below the old ratcheted
        # Chandelier ($70) but above the $60 stop. V-A holds.
        decisions, _ = self.decide(
            pos=stock_position(chand=70.0),
            bars=bars_with_last({'o': 65.0}))
        self.assertEqual(decisions[0]['action'], 'HOLD')

    def test_touch_old_chandelier_level_holds(self):
        # Was CHAND: low $65 touches the old Chandelier ($70) but
        # stays above the $60 stop. V-A holds.
        decisions, _ = self.decide(
            pos=stock_position(chand=70.0),
            bars=bars_with_last({'l': 65.0}))
        self.assertEqual(decisions[0]['action'], 'HOLD')

    def test_fall_to_old_chandelier_then_stop_exits_at_stop(self):
        # The same position that used to exit at the Chandelier now
        # rides down to the ATR stop instead.
        decisions, _ = self.decide(
            pos=stock_position(chand=70.0),
            bars=bars_with_last({'l': 58.0}))
        d = decisions[0]
        self.assertEqual((d['action'], d['reason'], d['exit_px']),
                         ('EXIT', 'STOP-ATR', 60.0))

    def test_position_without_chand_is_managed(self):
        # A fresh V-A position carries no `chand` field at all — it
        # must not be treated as missing shell state.
        pos = stock_position()
        del pos['chand']
        decisions, updates = self.decide(
            pos=pos, bars=bars_with_last({'l': 58.0}))
        d = decisions[0]
        self.assertEqual((d['action'], d['reason'], d['exit_px']),
                         ('EXIT', 'STOP-ATR', 60.0))
        self.assertEqual(updates, [('AAA', {'hold_days': 8})])

    def test_updates_carry_hold_days_only(self):
        _, updates = self.decide(bars=bars_with_last({'c': 101.0}))
        self.assertEqual(updates, [('AAA', {'hold_days': 8})])

    def test_hold_days_stable_across_now(self):
        # Issue #70: the Dec-9 fixture failed on Dec 9 (hold_days 7)
        # because the last bar counted as in-progress once its date
        # became today. The pinned `now` keeps the count at 8 whatever
        # day the suite runs.
        bars = bars_with_last({})
        for n in (_now_after(bars),
                  datetime.datetime(2027, 12, 10, 12, 0,
                                    tzinfo=datetime.timezone.utc)):
            _, updates = trade.evaluate_exits(
                {'AAA': stock_position()}, {'AAA': bars}, now=n)
            self.assertEqual(updates, [('AAA', {'hold_days': 8})])

    def test_no_chandelier_reason_across_bar_sweep(self):
        # Sweep opens/lows/closes across the old Chandelier band:
        # no reason may ever be CHAND or CHAND-GAP.
        for o in (55.0, 65.0, 75.0, 100.0):
            for l in (55.0, 65.0, 75.0, 90.0):
                for c in (55.0, 95.0, 100.0, 106.0):
                    decisions, _ = self.decide(
                        pos=stock_position(chand=70.0),
                        bars=bars_with_last({'o': o, 'l': l, 'c': c}))
                    self.assertNotIn(decisions[0]['reason'],
                                     ('CHAND', 'CHAND-GAP'))
                    self.assertIn(decisions[0]['reason'],
                                  (None, 'STOP-ATR', 'STOP-ATR-GAP',
                                   'TP5', 'TIME-10', 'TIME-21'))


class TestBuyShellRecordsNoChandelier(unittest.TestCase):
    def test_fresh_buy_shell_has_no_chand_field(self):
        fake_state = FakeState()
        levels = {'symbol': 'AAA', 'last': 100.0, 'entry': 100.0,
                  'entry_date': '2026-12-05', 'atr14': 4.0,
                  'atr22': 4.0, 'stop': 92.0, 'chandelier': 90.0,
                  'init_chand': 90.0, 'qty': 2.5, 'notional': 250.0,
                  'score': 4}

        def fake_place(symbol, side, qty=None, notional=None,
                       limit_price=None, tif='day', shell=None):
            trade._book_fill(fake_state.state, symbol, side, qty,
                             100.0, shell)
            return {'id': 'ord-test', 'status': 'filled',
                    'filled_qty': qty, 'filled_avg_price': 100.0,
                    'virtual_cash': fake_state.state['cash']}

        with mock.patch.object(trade, 'load_state',
                               fake_state.load), \
                mock.patch.object(trade, 'save_state',
                                  fake_state.save), \
                mock.patch.object(analyze, 'shell_levels',
                                  lambda symbol, now=None: levels), \
                mock.patch.object(trade, 'check_budget',
                                  lambda *a, **k: None), \
                mock.patch.object(trade, 'place_order', fake_place):
            with contextlib.redirect_stdout(io.StringIO()):
                res = trade.buy_shell('AAA')
        pos = fake_state.state['positions']['AAA']
        self.assertNotIn('chand', pos)
        self.assertNotIn('chand', res['shell'])
        # The other D1 fields are still recorded exactly as before.
        self.assertEqual((pos['entry'], pos['entry_date'],
                          pos['stop'], pos['hold_days'],
                          pos['kind'], pos['score']),
                         (100.0, '2026-12-05', 92.0, 0, 'stock', 4))


if __name__ == '__main__':
    unittest.main()
