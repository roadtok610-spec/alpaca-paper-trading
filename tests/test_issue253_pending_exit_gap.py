"""Issue #253: pending-exit booked-vs-fill gap instrumentation.

A close-based exit is booked at the deciding close and fills at the
next session's open; the gap between the two was unmeasured. Every
pending-exit fill delta now appends a record to
state['pending_exit_fills'] with the booked price, fill price, gap
$/share, gap % (denominator: booked price), gap total, and realised
P&L on both bases — per the capture spec frozen on the issue
Dec 19, 2026 (as-booked vs reason-superseded branches; non-fills
record nothing). All offline, scripted fakes.
"""
import datetime
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import trade
from helpers import FakeState, stock_position

NOW = datetime.datetime(2026, 12, 21, 15, 35,
                        tzinfo=datetime.timezone.utc)


def exit_decision(reason='TP5', date='2026-12-18', qty=3.0, px=105.28):
    return {'symbol': 'AAA', 'action': 'EXIT', 'reason': reason,
            'exit_px': px, 'qty': qty, 'date': date, 'note': ''}


class GapRecordTestCase(unittest.TestCase):
    def setUp(self):
        self.fake = FakeState({'cash': 1000.0, 'positions': {
            'AAA': stock_position()}})  # entry 100, qty 3
        trade.reconcile_pending_exits(self.fake.state,
                                      [exit_decision()])
        patches = [
            mock.patch.object(trade, 'load_state', self.fake.load),
            mock.patch.object(trade, 'save_state', self.fake.save),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def execute(self, order=None, result=None):
        def _place(symbol, side, qty=None, client_order_id=None, **kw):
            return result
        with mock.patch.object(trade, '_find_order_by_client_id',
                               lambda coid: order), \
                mock.patch.object(trade, 'place_order', _place):
            return trade.execute_pending_exit('AAA', now=NOW)

    def fills(self):
        return self.fake.state.get('pending_exit_fills', [])

    def test_clean_fill_records_gap(self):
        res = self.execute(result={'status': 'filled',
                                   'filled_qty': 3.0,
                                   'filled_avg_price': 106.0})
        self.assertEqual(res['status'], 'filled')
        self.assertEqual(len(self.fills()), 1)
        rec = self.fills()[0]
        self.assertEqual(rec['symbol'], 'AAA')
        self.assertEqual(rec['branch'], 'as_booked')
        self.assertEqual(rec['reason'], 'TP5')
        self.assertEqual(rec['deciding_date'], '2026-12-18')
        self.assertEqual(rec['booked_px'], 105.28)
        self.assertEqual(rec['fill_px'], 106.0)
        self.assertEqual(rec['filled_qty'], 3.0)
        self.assertAlmostEqual(rec['gap_per_share'], 0.72)
        self.assertAlmostEqual(rec['gap_pct'], 0.72 / 105.28)
        self.assertAlmostEqual(rec['gap_total'], 2.16)
        self.assertAlmostEqual(rec['realised_pnl_fill_basis'], 18.0)
        self.assertAlmostEqual(rec['realised_pnl_booked_basis'], 15.84)
        self.assertEqual(rec['client_order_id'],
                         'exit-AAA-2026-12-18-tp5-0')
        self.assertEqual(rec['ts'], NOW.isoformat())

    def test_negative_gap_sign(self):
        # Monday mean-reversion: fill below the booked close is a
        # negative (unfavourable for a sell) gap.
        self.execute(result={'status': 'filled', 'filled_qty': 3.0,
                             'filled_avg_price': 103.28})
        rec = self.fills()[0]
        self.assertAlmostEqual(rec['gap_per_share'], -2.0)
        self.assertAlmostEqual(rec['gap_pct'], -2.0 / 105.28)
        self.assertAlmostEqual(rec['gap_total'], -6.0)

    def test_partial_fill_records_each_delta(self):
        self.execute(result={'status': 'partially_filled',
                             'broker_status': 'canceled',
                             'filled_qty': 1.0,
                             'filled_avg_price': 106.0})
        self.assertEqual(len(self.fills()), 1)
        self.assertEqual(self.fills()[0]['filled_qty'], 1.0)
        self.execute(result={'status': 'filled', 'filled_qty': 2.0,
                             'filled_avg_price': 104.28})
        self.assertEqual(len(self.fills()), 2)
        second = self.fills()[1]
        self.assertEqual(second['filled_qty'], 2.0)
        self.assertAlmostEqual(second['gap_per_share'], -1.0)
        self.assertAlmostEqual(second['gap_total'], -2.0)

    def test_reread_fill_records_once(self):
        # Crash-recovery path: the order filled but booking was lost;
        # the re-read books the delta and records the gap once.
        order = {'status': 'filled', 'filled_qty': 3.0,
                 'filled_avg_price': 106.0}
        res = self.execute(order=order)
        self.assertEqual(res['status'], 'filled')
        self.assertEqual(len(self.fills()), 1)
        res = self.execute(order=order)
        self.assertEqual(res['status'], 'no_pending_exit')
        self.assertEqual(len(self.fills()), 1)

    def test_non_fill_records_nothing(self):
        res = self.execute(result={'status': 'rejected',
                                   'broker_status': 'rejected',
                                   'filled_qty': 0})
        self.assertEqual(res['status'], 'pending_remainder')
        self.assertEqual(self.fills(), [])

    def test_superseded_fill_measured_against_both_booked_prices(self):
        # A newer STOP decision supersedes the TP5 record before any
        # attempt: the fill is branch reason_superseded, excluded
        # from the TP5 gap sample, gaps vs both booked prices.
        trade.reconcile_pending_exits(
            self.fake.state,
            [exit_decision(reason='STOP-ATR', date='2026-12-21',
                           px=90.0)])
        rec = self.fake.state['pending_exits']['AAA']
        self.assertEqual(rec['superseded']['reason'], 'TP5')
        self.assertEqual(rec['superseded']['exit_px'], 105.28)
        self.execute(result={'status': 'filled', 'filled_qty': 3.0,
                             'filled_avg_price': 88.0})
        fill = self.fills()[0]
        self.assertEqual(fill['branch'], 'reason_superseded')
        self.assertEqual(fill['reason'], 'STOP-ATR')
        self.assertEqual(fill['booked_px'], 90.0)
        self.assertAlmostEqual(fill['gap_per_share'], -2.0)
        self.assertEqual(fill['superseded_reason'], 'TP5')
        self.assertEqual(fill['superseded_deciding_date'],
                         '2026-12-18')
        self.assertEqual(fill['superseded_booked_px'], 105.28)
        self.assertAlmostEqual(fill['gap_vs_superseded_per_share'],
                               -17.28)
        self.assertAlmostEqual(fill['gap_vs_superseded_pct'],
                               -17.28 / 105.28)
        self.assertAlmostEqual(fill['gap_vs_superseded_total'],
                               -51.84)


    def test_reread_second_delta_priced_marginally_and_foots(self):
        # PR #258 review: filled_avg_price is cumulative per order.
        # First delta 1 @ $100 booked at submission (order still
        # live); re-read at 3 filled / cumulative avg $102 means
        # the last 2 filled at ($306 - $100) / 2 = $103 marginal,
        # not $102. Records and cash must foot to $306 proceeds.
        res = self.execute(result={'status': 'partially_filled',
                                   'broker_status': 'partially_filled',
                                   'filled_qty': 1.0,
                                   'filled_avg_price': 100.0})
        self.assertEqual(res['status'], 'pending_live_order')
        order = {'status': 'filled', 'filled_qty': 3.0,
                 'filled_avg_price': 102.0}
        res = self.execute(order=order)
        self.assertEqual(res['status'], 'filled')
        self.assertEqual(len(self.fills()), 2)
        second = self.fills()[1]
        self.assertEqual(second['filled_qty'], 2.0)
        self.assertAlmostEqual(second['fill_px'], 103.0)
        proceeds = sum(f['filled_qty'] * f['fill_px']
                       for f in self.fills())
        self.assertAlmostEqual(proceeds, 306.0)
        self.assertAlmostEqual(
            sum(f['gap_total'] for f in self.fills()), -9.84)
        self.assertAlmostEqual(self.fake.state['cash'], 1306.0)

    def test_reread_legacy_record_without_booked_value_falls_back(self):
        # Legacy pending record: order_booked_qty > 0, no
        # order_booked_value field. The delta prices at the
        # cumulative average (best available) and booked value is
        # anchored to cumulative proceeds for later deltas.
        rec = self.fake.state['pending_exits']['AAA']
        rec['booked_qty'] = 1.0
        rec['order_booked_qty'] = 1.0
        del rec['order_booked_value']
        self.fake.state['positions']['AAA']['qty'] = 2.0
        order = {'status': 'partially_filled', 'filled_qty': 2.0,
                 'filled_avg_price': 102.0}
        res = self.execute(order=order)
        self.assertEqual(res['status'], 'pending_live_order')
        self.assertAlmostEqual(self.fills()[0]['fill_px'], 102.0)
        self.assertAlmostEqual(rec['order_booked_value'], 204.0)

    def test_entry_none_falls_back_to_avg_cost(self):
        self.fake.state['positions']['AAA']['entry'] = None
        self.execute(result={'status': 'filled', 'filled_qty': 3.0,
                             'filled_avg_price': 106.0})
        rec = self.fills()[0]
        self.assertEqual(rec['entry_px'], 100.0)
        self.assertAlmostEqual(rec['realised_pnl_fill_basis'], 18.0)


if __name__ == '__main__':
    unittest.main()
