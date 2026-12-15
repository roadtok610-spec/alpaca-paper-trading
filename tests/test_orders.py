"""Order handling: trade.place_order() and trade._book_fill().

trade.api is replaced by a scripted FakeAlpaca (helpers.py) and state
by an in-memory FakeState, so no order ever reaches the broker and no
live state.json is touched. time.sleep is stubbed so _wait_fill's poll
loop runs instantly.
"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import trade
from helpers import FakeAlpaca, FakeState


class PlaceOrderTestCase(unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.fake_state = FakeState()
        self.alpaca = FakeAlpaca()
        patches = [
            mock.patch.object(trade, 'load_state', self.fake_state.load),
            mock.patch.object(trade, 'save_state', self.fake_state.save),
            mock.patch.object(trade, 'api', self.alpaca.api),
            mock.patch('time.sleep'),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_full_fill_buy(self):
        self.alpaca.queue_get('ord-1', [
            {'status': 'filled', 'filled_qty': 2,
             'filled_avg_price': 50.0}])
        res = trade.place_order('AAA', 'buy', qty=2)
        self.assertEqual(res['status'], 'filled')
        self.assertEqual(res['filled_qty'], 2)
        self.assertEqual(res['filled_avg_price'], 50.0)
        self.assertAlmostEqual(res['virtual_cash'], 1887.29)
        pos = self.fake_state.state['positions']['AAA']
        self.assertEqual((pos['qty'], pos['avg_cost']), (2.0, 50.0))
        self.assertAlmostEqual(self.fake_state.state['cash'], 1887.29)

    def test_partial_fill_books_after_cancel(self):
        # The order never reaches a terminal status while polling, so
        # place_order cancels it — but the partial fill that landed in
        # the meantime must still be booked (Dec 5 review, B2/B3).
        self.alpaca.queue_get('ord-1', [
            {'status': 'partially_filled', 'filled_qty': 1,
             'filled_avg_price': 50.0}] * 16
            + [{'status': 'canceled', 'filled_qty': 1,
                'filled_avg_price': 50.0}])
        res = trade.place_order('AAA', 'buy', qty=2)
        self.assertEqual(res['status'], 'partially_filled')
        self.assertEqual(res['filled_qty'], 1)
        self.assertEqual(self.alpaca.deletes, ['ord-1'])
        pos = self.fake_state.state['positions']['AAA']
        self.assertEqual((pos['qty'], pos['avg_cost']), (1.0, 50.0))
        self.assertAlmostEqual(self.fake_state.state['cash'], 1937.29)

    def test_zero_fill_books_nothing(self):
        self.alpaca.queue_get('ord-1', [
            {'status': 'canceled', 'filled_qty': 0}])
        res = trade.place_order('AAA', 'buy', qty=2)
        self.assertEqual(res, {'id': 'ord-1', 'status': 'canceled',
                               'broker_status': 'canceled',
                               'filled_qty': 0})
        self.assertEqual(self.fake_state.state['positions'], {})
        self.assertAlmostEqual(self.fake_state.state['cash'], 1987.29)
        self.assertEqual(self.fake_state.saves, 0)

    def test_over_budget_unwind_filled(self):
        # Fill costs $200 against $100 virtual cash: unwind by selling.
        self.fake_state.state['cash'] = 100.0
        self.alpaca.queue_get('ord-1', [
            {'status': 'filled', 'filled_qty': 2,
             'filled_avg_price': 100.0}])
        self.alpaca.queue_get('ord-2', [
            {'status': 'filled', 'filled_qty': 2,
             'filled_avg_price': 100.0}])
        res = trade.place_order('AAA', 'buy', qty=2)
        self.assertEqual(res['status'], 'over_budget_unwound')
        self.assertEqual(res['filled_qty'], 2)
        self.assertEqual(self.alpaca.posts[1]['side'], 'sell')
        self.assertEqual(self.alpaca.posts[1]['qty'], 2)
        self.assertEqual(self.fake_state.state['positions'], {})
        self.assertAlmostEqual(self.fake_state.state['cash'], 100.0)

    def test_over_budget_unwind_failed_still_recorded(self):
        # The unwind sell cannot be placed: record the position in the
        # virtual book instead of pretending the buy never happened
        # (Dec 5 review, B4). Paper and state must never diverge.
        self.fake_state.state['cash'] = 100.0
        self.alpaca.raise_on_sell_post = True
        self.alpaca.queue_get('ord-1', [
            {'status': 'filled', 'filled_qty': 2,
             'filled_avg_price': 100.0}])
        res = trade.place_order('AAA', 'buy', qty=2)
        self.assertEqual(res['status'],
                         'over_budget_unwind_failed_recorded')
        pos = self.fake_state.state['positions']['AAA']
        self.assertEqual((pos['qty'], pos['avg_cost']), (2.0, 100.0))
        self.assertAlmostEqual(self.fake_state.state['cash'], -100.0)

    def test_book_false_reports_fill_without_booking(self):
        # Pending-exit execution (issue #136): the caller books the
        # fill with its own counters in one save, so place_order must
        # not book or save anything itself.
        self.fake_state.state['positions'] = {
            'AAA': {'qty': 5.0, 'avg_cost': 50.0}}
        self.alpaca.queue_get('ord-1', [
            {'status': 'filled', 'filled_qty': 2,
             'filled_avg_price': 60.0}])
        res = trade.place_order('AAA', 'sell', qty=2, book=False,
                                client_order_id='exit-AAA-x-0')
        self.assertEqual(res['status'], 'filled')
        self.assertEqual(res['broker_status'], 'filled')
        self.assertEqual(res['filled_qty'], 2)
        self.assertEqual(self.alpaca.posts[0]['client_order_id'],
                         'exit-AAA-x-0')
        self.assertEqual(self.fake_state.state['positions']['AAA']
                         ['qty'], 5.0)
        self.assertEqual(self.fake_state.saves, 0)

    def test_book_false_live_partial_reports_raw_broker_status(self):
        # A partial fill whose cancel is unconfirmed (pending_cancel)
        # is still live at the broker: 'status' keeps the historical
        # collapsed form, 'broker_status' must say pending_cancel so
        # the exit path does not mint a new client_order_id.
        self.alpaca.queue_get('ord-1', [
            {'status': 'partially_filled', 'filled_qty': 1,
             'filled_avg_price': 50.0}] * 16
            + [{'status': 'pending_cancel', 'filled_qty': 1,
                'filled_avg_price': 50.0}])
        res = trade.place_order('AAA', 'sell', qty=2, book=False)
        self.assertEqual(res['status'], 'partially_filled')
        self.assertEqual(res['broker_status'], 'pending_cancel')
        self.assertEqual(res['filled_qty'], 1)
        self.assertEqual(self.fake_state.saves, 0)

    def test_invalid_qty_or_notional(self):
        with self.assertRaises(SystemExit):
            trade.place_order('AAA', 'buy', qty=0)
        with self.assertRaises(SystemExit):
            trade.place_order('AAA', 'buy', qty=-1)
        with self.assertRaises(SystemExit):
            trade.place_order('AAA', 'buy', notional=0)
        self.assertEqual(self.alpaca.posts, [])

    def test_sell_booking(self):
        self.fake_state.state['positions'] = {
            'AAA': {'qty': 5.0, 'avg_cost': 50.0}}
        self.fake_state.state['cash'] = 900.0
        self.alpaca.queue_get('ord-1', [
            {'status': 'filled', 'filled_qty': 2,
             'filled_avg_price': 60.0}])
        res = trade.place_order('AAA', 'sell', qty=2)
        self.assertEqual(res['status'], 'filled')
        pos = self.fake_state.state['positions']['AAA']
        self.assertEqual((pos['qty'], pos['avg_cost']), (3.0, 50.0))
        self.assertAlmostEqual(self.fake_state.state['cash'], 1020.0)

    def test_sell_to_zero_removes_position(self):
        self.fake_state.state['positions'] = {
            'AAA': {'qty': 5.0, 'avg_cost': 50.0}}
        self.fake_state.state['cash'] = 900.0
        self.alpaca.queue_get('ord-1', [
            {'status': 'filled', 'filled_qty': 5,
             'filled_avg_price': 60.0}])
        trade.place_order('AAA', 'sell', qty=5)
        self.assertEqual(self.fake_state.state['positions'], {})
        self.assertAlmostEqual(self.fake_state.state['cash'], 1200.0)


class BookFillTestCase(unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.state = {'cash': 1000.0, 'positions': {}}

    def test_buy_new_position(self):
        trade._book_fill(self.state, 'AAA', 'buy', 2, 50.0)
        self.assertAlmostEqual(self.state['cash'], 900.0)
        self.assertEqual(self.state['positions']['AAA'],
                         {'qty': 2.0, 'avg_cost': 50.0})

    def test_buy_adds_weighted_average(self):
        self.state['positions'] = {'AAA': {'qty': 2.0, 'avg_cost': 50.0}}
        trade._book_fill(self.state, 'AAA', 'buy', 2, 60.0)
        pos = self.state['positions']['AAA']
        self.assertEqual((pos['qty'], pos['avg_cost']), (4.0, 55.0))
        self.assertAlmostEqual(self.state['cash'], 880.0)

    def test_buy_with_shell_records_fields(self):
        shell = {'entry': 100.0, 'entry_date': '2026-12-05', 'stop': 92.0,
                 'hold_days': 0, 'kind': 'stock', 'score': 4}
        trade._book_fill(self.state, 'AAA', 'buy', 2, 100.0, shell)
        pos = self.state['positions']['AAA']
        self.assertEqual(pos['stop'], 92.0)
        self.assertEqual(pos['entry_date'], '2026-12-05')
        self.assertEqual(pos['qty'], 2.0)

    def test_sell_partial_keeps_avg_cost(self):
        self.state['positions'] = {'AAA': {'qty': 5.0, 'avg_cost': 50.0}}
        trade._book_fill(self.state, 'AAA', 'sell', 2, 60.0)
        pos = self.state['positions']['AAA']
        self.assertEqual((pos['qty'], pos['avg_cost']), (3.0, 50.0))
        self.assertAlmostEqual(self.state['cash'], 1120.0)

    def test_sell_to_zero_removes_position(self):
        self.state['positions'] = {'AAA': {'qty': 2.0, 'avg_cost': 50.0}}
        trade._book_fill(self.state, 'AAA', 'sell', 2, 60.0)
        self.assertEqual(self.state['positions'], {})
        self.assertAlmostEqual(self.state['cash'], 1120.0)


if __name__ == '__main__':
    unittest.main()
