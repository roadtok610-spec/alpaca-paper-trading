"""buy-shell refusals and state recording in trade.buy_shell().

analyze.shell_levels is stubbed (it would otherwise hit the network),
trade.check_budget and trade.place_order are stubbed with recorders,
and state is an in-memory FakeState. The fake place_order books the
fill through the real _book_fill, as the real one does.
"""
import contextlib
import io
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import analyze
import trade
from helpers import FakeState, stock_position

LEVELS = {'symbol': 'AAA', 'last': 100.0, 'entry': 100.0,
          'entry_date': '2026-12-05', 'atr14': 4.0, 'atr22': 4.0,
          'stop': 92.0, 'chandelier': 90.0, 'init_chand': 90.0,
          'qty': 2.5, 'notional': 250.0, 'score': 4}


class BuyShellTestCase(unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.fake_state = FakeState()
        self.levels = dict(LEVELS)
        self.place_calls = []
        self.budget_calls = []
        self.fill_price = 100.0
        self.fill_status = 'filled'

        def fake_place(symbol, side, qty=None, notional=None,
                       limit_price=None, tif='day', shell=None):
            self.place_calls.append((symbol, side, qty))
            trade._book_fill(self.fake_state.state, symbol, side, qty,
                             self.fill_price, shell)
            return {'id': 'ord-test', 'status': self.fill_status,
                    'filled_qty': qty, 'filled_avg_price': self.fill_price,
                    'virtual_cash': self.fake_state.state['cash']}

        def fake_budget(symbol, side, qty=None, notional=None):
            self.budget_calls.append((symbol, side, qty))

        patches = [
            mock.patch.object(trade, 'load_state', self.fake_state.load),
            mock.patch.object(trade, 'save_state', self.fake_state.save),
            mock.patch.object(analyze, 'shell_levels',
                              lambda symbol, now=None: self.levels),
            mock.patch.object(trade, 'check_budget', fake_budget),
            mock.patch.object(trade, 'place_order', fake_place),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def buy(self):
        with contextlib.redirect_stdout(io.StringIO()):
            return trade.buy_shell('AAA')

    def test_formerly_banned_tsla_not_refused_for_ticker(self):
        # Ben removed the TSLA/NVDA ban Dec 27, 2026: TSLA reaches the
        # same shell checks as any name (here: already-held refusal
        # proves it was not refused for its ticker).
        self.fake_state.state['positions'] = {'TSLA': stock_position()}
        with self.assertRaises(SystemExit) as ctx:
            trade.buy_shell('TSLA')
        self.assertIn('already held', str(ctx.exception))
        self.assertEqual(self.place_calls, [])

    def test_crypto_refused(self):
        with self.assertRaises(SystemExit):
            trade.buy_shell('BTC/USD')
        self.assertEqual(self.place_calls, [])

    def test_already_held_refused(self):
        self.fake_state.state['positions'] = {'AAA': stock_position()}
        with self.assertRaises(SystemExit):
            trade.buy_shell('AAA')
        self.assertEqual(self.place_calls, [])

    def test_levels_unavailable_refused(self):
        # shell_levels returns None on zero ATR(14) or too few bars.
        self.levels = None
        with self.assertRaises(SystemExit):
            trade.buy_shell('AAA')
        self.assertEqual(self.place_calls, [])

    def test_notional_over_cap_skipped_not_shrunk(self):
        self.levels['notional'] = 350.0
        with self.assertRaises(SystemExit):
            trade.buy_shell('AAA')
        self.assertEqual(self.place_calls, [])

    def test_notional_under_floor_skipped(self):
        self.levels['notional'] = 90.0
        with self.assertRaises(SystemExit):
            trade.buy_shell('AAA')
        self.assertEqual(self.place_calls, [])

    def test_benched_after_two_stops(self):
        self.fake_state.state['bench'] = {
            'AAA': {'week': '2026-W49', 'stops': 2,
                    'until': '2026-12-07'}}
        with self.assertRaises(SystemExit):
            trade.buy_shell('AAA')
        self.assertEqual(self.place_calls, [])

    def test_one_stop_not_benched(self):
        # `until` is None after a first ATR stop — not a bench.
        self.fake_state.state['bench'] = {
            'AAA': {'week': '2026-W49', 'stops': 1, 'until': None}}
        self.buy()
        self.assertEqual(len(self.place_calls), 1)

    def test_max_two_buys_per_day(self):
        self.fake_state.state['buys_today'] = {'date': '2026-12-05',
                                               'count': 2}
        with self.assertRaises(SystemExit):
            trade.buy_shell('AAA')
        self.assertEqual(self.place_calls, [])

    def test_success_records_shell_fields(self):
        res = self.buy()
        self.assertEqual(res['status'], 'filled')
        self.assertEqual(self.budget_calls, [('AAA', 'buy', 2.5)])
        pos = self.fake_state.state['positions']['AAA']
        # Stop is fixed at the ACTUAL fill price minus 2x ATR(14).
        # No Chandelier is recorded (issue #30: V-A adoption removed it).
        self.assertEqual(pos['entry'], 100.0)
        self.assertEqual(pos['entry_date'], '2026-12-05')
        self.assertEqual(pos['stop'], 92.0)
        self.assertNotIn('chand', pos)
        self.assertEqual(pos['hold_days'], 0)
        self.assertEqual(pos['kind'], 'stock')
        self.assertEqual(pos['score'], 4)
        self.assertEqual(pos['qty'], 2.5)
        self.assertEqual(self.fake_state.state['buys_today'],
                         {'date': '2026-12-05', 'count': 1})
        self.assertAlmostEqual(self.fake_state.state['cash'], 1737.29)
        self.assertEqual(res['shell']['stop'], 92.0)

    def test_over_cap_fill_warns(self):
        # Fill priced above the estimate: notional $325 > $300 cap.
        self.fill_price = 130.0
        res = self.buy()
        self.assertIn('warning', res)
        self.assertIn('$300 cap', res['warning'])

    def test_partial_fill_still_records_shell(self):
        self.fill_status = 'partially_filled'
        res = self.buy()
        self.assertEqual(res['status'], 'partially_filled')
        pos = self.fake_state.state['positions']['AAA']
        self.assertEqual(pos['entry'], 100.0)
        self.assertEqual(pos['stop'], 92.0)
        self.assertEqual(pos['hold_days'], 0)


if __name__ == '__main__':
    unittest.main()
