"""Issue #263: PR #261 residual nits.

1. `import decision_records` sat outside _emit_decision_record's
   guard in buy_shell and _emit_exit_record — a poisoned import
   raised after save_state / before the pending-record delete.
2. B1 hold_days backfill copied the fresh decision's value
   unadjusted, overstating the deciding-day hold when attempts
   span days. The rewind must run completed-bar to
   completed-bar: decision dates are the completed bar for
   TP5/TIME but the touch bar for STOP/HOLD (PR #265 review).
3. Weighted fill matching was symbol+deciding_date+reason, so a
   same-day re-entry's second exit inherited the first episode's
   tranches. Offline; records go to a tmp file.
"""
import contextlib
import datetime
import io
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import analyze
import decision_records as dr
import trade
from helpers import FakeState, stock_position

NOW = datetime.datetime(2026, 12, 19, 23, 0,
                        tzinfo=datetime.timezone.utc)


class RecordsPathTestCase(unittest.TestCase):
    def setUp(self):
        super().setUp()
        fd, self.path = tempfile.mkstemp(suffix='.jsonl')
        os.close(fd)
        os.unlink(self.path)
        self.addCleanup(lambda: os.path.exists(self.path)
                        and os.unlink(self.path))
        patcher = mock.patch.dict(
            os.environ, {'DECISION_RECORDS_PATH': self.path})
        patcher.start()
        self.addCleanup(patcher.stop)


def _legacy_state():
    return {'cash': 1000.0, 'virtual_budget': 2000,
            'positions': {'AAA': stock_position()},
            'pending_exits': {'AAA': {
                'symbol': 'AAA', 'reason': 'TP5',
                'deciding_date': '2026-12-15',
                'exit_px': 105.0, 'qty': 3.0,
                'booked_qty': 0.0, 'order_booked_qty': 0.0,
                'order_booked_value': 0.0, 'attempt': 0,
                'client_order_id': 'exit-aaa-2026-12-15-tp5-0',
                'attempts': [{'ts': 'x', 'outcome': 'submitted',
                              'client_order_id':
                                  'exit-aaa-2026-12-15-tp5-0'}]}}}


class TestPoisonedImport(RecordsPathTestCase):
    """sys.modules[...] = None makes `import decision_records`
    raise ImportError — the probe from the issue."""

    def test_exit_import_failure_does_not_block_delete(self):
        fake = FakeState(_legacy_state())
        rec = fake.state['pending_exits']['AAA']
        rec.update({'hold_days': 3, 'entry_date': '2026-12-01',
                    'entry_px': 100.0, 'score': 4,
                    'booked_qty': 3.0})
        out = io.StringIO()
        with mock.patch.object(trade, 'load_state', fake.load), \
                mock.patch.object(trade, 'save_state', fake.save), \
                mock.patch.dict(sys.modules,
                                {'decision_records': None}), \
                contextlib.redirect_stdout(out):
            res = trade.execute_pending_exit('AAA', now=NOW)
        self.assertEqual(res['status'], 'already_filled')
        self.assertNotIn('AAA', fake.state['pending_exits'])
        self.assertIn('WARNING: decision record not written',
                      out.getvalue())

    def test_buy_import_failure_does_not_misreport_trade(self):
        fake = FakeState()
        levels = {'symbol': 'AAA', 'last': 100.0, 'entry': 100.0,
                  'entry_date': '2026-12-05', 'atr14': 4.0,
                  'atr22': 4.0, 'stop': 92.0, 'chandelier': 90.0,
                  'init_chand': 90.0, 'qty': 2.5,
                  'notional': 250.0, 'score': 4}

        def fake_place(symbol, side, qty=None, notional=None,
                       limit_price=None, tif='day', shell=None):
            return {'id': 'ord-test', 'status': 'filled',
                    'filled_qty': 2.5, 'filled_avg_price': 100.0}

        out = io.StringIO()
        with mock.patch.object(trade, 'load_state', fake.load), \
                mock.patch.object(trade, 'save_state', fake.save), \
                mock.patch.object(analyze, 'shell_levels',
                                  lambda symbol, now=None: levels), \
                mock.patch.object(trade, 'check_budget',
                                  lambda *a, **k: None), \
                mock.patch.object(trade, 'place_order', fake_place), \
                mock.patch.dict(sys.modules,
                                {'decision_records': None}), \
                contextlib.redirect_stdout(out):
            res = trade.buy_shell('AAA')
        self.assertEqual(res['status'], 'filled')
        self.assertIn('WARNING: decision record not written',
                      out.getvalue())
        self.assertEqual(dr.read_records(self.path), [])


class TestBackfillHoldDays(unittest.TestCase):
    def _backfilled(self, deciding, fresh_date, fresh_hold,
                    symbol='AAA', rec_reason='TP5',
                    fresh_reason='TP5', fresh_action='EXIT',
                    fresh_completed=None, rec_completed=None):
        state = _legacy_state()
        rec = state['pending_exits']['AAA']
        rec['symbol'] = symbol
        rec['deciding_date'] = deciding
        rec['reason'] = rec_reason
        if rec_completed is not None:
            rec['hold_completed_date'] = rec_completed
        if symbol != 'AAA':
            state['positions'] = {symbol: stock_position()}
            state['pending_exits'] = {symbol: rec}
        fresh = [{'symbol': symbol, 'action': fresh_action,
                   'reason': fresh_reason, 'exit_px': 106.0,
                   'qty': 3.0, 'date': fresh_date,
                   'hold_days': fresh_hold, 'note': ''}]
        if fresh_completed is not None:
            fresh[0]['hold_completed_date'] = fresh_completed
        trade.reconcile_pending_exits(state, fresh)
        return state['pending_exits'][symbol]['hold_days']

    def test_next_day_rewound_by_one(self):
        # The issue's probe: decided 2026-12-15, fresh 2026-12-16
        # hold_days=4 -> deciding-day hold is 3, not 4.
        self.assertEqual(
            self._backfilled('2026-12-15', '2026-12-16', 4), 3)

    def test_same_day_unchanged(self):
        self.assertEqual(
            self._backfilled('2026-12-15', '2026-12-15', 4), 4)

    def test_weekend_not_counted_for_stocks(self):
        # Fri 2026-12-18 -> Mon 2026-12-21 is one trading day.
        self.assertEqual(
            self._backfilled('2026-12-18', '2026-12-21', 5), 4)

    def test_crypto_counts_calendar_days(self):
        self.assertEqual(
            self._backfilled('2026-12-18', '2026-12-21', 5,
                             symbol='BTC/USD'), 2)

    def test_tp5_decided_next_session_hold_unchanged(self):
        # PR #265 review probe A: TP5 decided Mon 2026-12-14
        # hold=9; fresh HOLD Tue is touch-dated but its hold
        # still counts through Mon, so backfill stays 9 (the
        # date-to-date rewind regressed this to 8).
        self.assertEqual(
            self._backfilled('2026-12-14', '2026-12-15', 9,
                             fresh_reason=None,
                             fresh_action='HOLD'), 9)

    def test_gap_decided_same_day_tp5_rewound_by_one(self):
        # Probe B: STOP-ATR-GAP decided on Tue's touch bar
        # hold=9 (counts through Mon); fresh TP5 completed Tue
        # hold=10. Same decision date, deciding hold is 9.
        self.assertEqual(
            self._backfilled('2026-12-15', '2026-12-15', 10,
                             rec_reason='STOP-ATR-GAP'), 9)

    def test_crypto_tp5_decided_next_day_hold_unchanged(self):
        # Probe D: crypto TP5 decided Sun hold=12; fresh HOLD
        # Mon touch, hold counts through Sun -> stays 12.
        self.assertEqual(
            self._backfilled('2026-12-13', '2026-12-14', 12,
                             symbol='BTC/USD', fresh_reason=None,
                             fresh_action='HOLD'), 12)

    def test_carried_completed_date_beats_inference(self):
        # After-close HOLD: fresh date Tue AND completed Tue,
        # hold=10; TP5 decided Mon -> 9. Inference alone (prior
        # session for HOLD) would wrongly keep 10, so the
        # carried hold_completed_date must govern.
        self.assertEqual(
            self._backfilled('2026-12-14', '2026-12-15', 10,
                             fresh_reason=None, fresh_action='HOLD',
                             fresh_completed='2026-12-15'), 9)

    def test_new_pending_record_carries_completed_date(self):
        state = {'cash': 1000.0, 'virtual_budget': 2000,
                 'positions': {'AAA': stock_position()},
                 'pending_exits': {}}
        fresh = [{'symbol': 'AAA', 'action': 'EXIT',
                  'reason': 'STOP-ATR-GAP', 'exit_px': 90.0,
                  'qty': 3.0, 'date': '2026-12-15',
                  'hold_days': 9,
                  'hold_completed_date': '2026-12-14',
                  'note': ''}]
        eff = trade.reconcile_pending_exits(state, fresh)
        rec = state['pending_exits']['AAA']
        self.assertEqual(rec['hold_completed_date'],
                         '2026-12-14')
        self.assertEqual(eff[0]['hold_completed_date'],
                         '2026-12-14')

    def test_never_below_zero(self):
        self.assertEqual(
            self._backfilled('2026-12-15', '2026-12-18', 1), 0)


class TestWeightedFillEpisode(RecordsPathTestCase):
    def _state_with_fills(self, fills):
        state = _legacy_state()
        rec = state['pending_exits']['AAA']
        rec.update({'hold_days': 3, 'entry_date': '2026-12-14',
                    'entry_px': 100.0, 'score': 4,
                    'booked_qty': 3.0})
        state['pending_exit_fills'] = fills
        return state

    def test_same_day_reentry_does_not_inherit_tranches(self):
        # First episode (entry 2026-12-01) and second episode
        # (entry 2026-12-14), same deciding_date + reason. Only
        # the second episode's tranches price this exit.
        fills = [
            {'symbol': 'AAA', 'reason': 'TP5',
             'deciding_date': '2026-12-15', 'fill_px': 90.0,
             'filled_qty': 3.0, 'entry_date': '2026-12-01'},
            {'symbol': 'AAA', 'reason': 'TP5',
             'deciding_date': '2026-12-15', 'fill_px': 104.0,
             'filled_qty': 1.0, 'entry_date': '2026-12-14'},
            {'symbol': 'AAA', 'reason': 'TP5',
             'deciding_date': '2026-12-15', 'fill_px': 106.0,
             'filled_qty': 2.0, 'entry_date': '2026-12-14'}]
        fake = FakeState(self._state_with_fills(fills))
        with mock.patch.object(trade, 'load_state', fake.load), \
                mock.patch.object(trade, 'save_state', fake.save):
            res = trade.execute_pending_exit('AAA', now=NOW)
        self.assertEqual(res['status'], 'already_filled')
        records = dr.read_records(self.path)
        self.assertEqual(len(records), 1)
        self.assertAlmostEqual(records[0]['fill_px'],
                               (104.0 + 212.0) / 3.0)

    def test_legacy_tranche_without_entry_date_still_matches(self):
        fills = [{'symbol': 'AAA', 'reason': 'TP5',
                  'deciding_date': '2026-12-15', 'fill_px': 104.0,
                  'filled_qty': 3.0}]
        state = self._state_with_fills(fills)
        rec = state['pending_exits']['AAA']
        self.assertEqual(
            trade._weighted_exit_fill_px(state, rec), 104.0)

    def test_fill_record_stamps_entry_date(self):
        state = _legacy_state()
        rec = state['pending_exits']['AAA']
        rec['entry_date'] = '2026-12-01'
        record = trade._record_pending_exit_fill(
            state, rec, 1.0, 104.0, now=NOW)
        self.assertEqual(record['entry_date'], '2026-12-01')
        # Legacy rec without entry_date falls back to the position.
        del rec['entry_date']
        record = trade._record_pending_exit_fill(
            state, rec, 1.0, 104.0, now=NOW)
        self.assertEqual(record['entry_date'], '2026-12-01')


if __name__ == '__main__':
    unittest.main()
