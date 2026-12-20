"""Issue #254: machine-readable decision/exit records + hold_days.

Pins: entry/exit record schema (incl. the LDOS over-cap case and
manifest run_id+attempt refs), first-record-wins append, the
realised-exit counter (backfilled/censored excluded but reported),
hold_days on evaluate_exits decisions and exits_cmd output, and
emission from buy_shell / execute_pending_exit. Offline; records
go to a tmp file via DECISION_RECORDS_PATH.
"""
import contextlib
import datetime
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import analyze
import decision_records as dr
import trade
from helpers import FakeState, flat_bars, stock_position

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


class TestBuilders(RecordsPathTestCase):
    def test_entry_record_fields_and_over_cap(self):
        # LDOS case (B2): sized compliantly under the $300 cap,
        # filled $303.41 over it. Both figures are recorded and
        # over_cap keys on the filled one, so the sizing decision
        # stays separable from the fill.
        rec = dr.entry_record('LDOS', '2026-12-15', 1.0, 303.41,
                              290.0, 4, 290.0,
                              filled_notional=303.41, now=NOW)
        self.assertTrue(rec['over_cap'])
        self.assertEqual(rec['sized_notional'], 290.0)
        self.assertEqual(rec['filled_notional'], 303.41)
        self.assertEqual(rec['cap'], 300.0)
        self.assertEqual(rec['record_id'], 'entry-LDOS-2026-12-15')
        self.assertEqual(rec['status'], 'filled')
        self.assertIsNone(rec['catalyst']['source'])
        self.assertIsNone(rec['rule_set'])
        self.assertEqual(rec['manifest_refs'], [])
        self.assertFalse(rec['backfilled'])

    def test_entry_at_cap_not_over(self):
        rec = dr.entry_record('AAA', '2026-12-15', 3.0, 100.0,
                              92.0, 4, 300.0,
                              filled_notional=300.0, now=NOW)
        self.assertFalse(rec['over_cap'])
        # Sized over, filled under: over_cap follows the fill.
        rec = dr.entry_record('AAA', '2026-12-15', 3.0, 99.0,
                              92.0, 4, 301.0,
                              filled_notional=297.0, now=NOW)
        self.assertFalse(rec['over_cap'])

    def test_exit_record_fields(self):
        rec = dr.exit_record('AAA', '2026-12-01', 3.0, 'TIME-10',
                             '2026-12-15', 10, 99.0, 98.5, 100.0,
                             score=4, now=NOW)
        self.assertEqual(rec['hold_days'], 10)
        self.assertEqual(rec['booked_px'], 99.0)
        self.assertEqual(rec['fill_px'], 98.5)
        self.assertEqual(rec['record_id'],
                         'exit-AAA-2026-12-01-2026-12-15-time-10')

    def test_manifest_ref_requires_attempt(self):
        with self.assertRaises(ValueError):
            dr.entry_record('AAA', '2026-12-15', 1.0, 100.0, 92.0,
                            4, 100.0,
                            manifest_refs=[{'run_id': 'r1'}])
        rec = dr.entry_record(
            'AAA', '2026-12-15', 1.0, 100.0, 92.0, 4, 100.0,
            manifest_refs=[{'run_id': 'r1', 'attempt': 2}])
        self.assertEqual(rec['manifest_refs'],
                         [{'run_id': 'r1', 'attempt': 2}])


class TestAppendAndCounter(RecordsPathTestCase):
    def _exit(self, sym, reason='TP5', **kw):
        return dr.exit_record(sym, '2026-12-01', 1.0, reason,
                              '2026-12-15', 10, 105.0, 105.0,
                              100.0, now=NOW, **kw)

    def test_append_first_record_wins(self):
        rec = self._exit('AAA')
        self.assertTrue(dr.append_record(self.path, rec))
        self.assertFalse(dr.append_record(self.path, rec))
        self.assertEqual(len(dr.read_records(self.path)), 1)

    def test_counter_by_reason_and_exclusions(self):
        dr.append_record(self.path, dr.entry_record(
            'AAA', '2026-12-01', 1.0, 100.0, 92.0, 4, 100.0,
            now=NOW))
        dr.append_record(self.path, self._exit('AAA', 'TP5'))
        dr.append_record(self.path, self._exit('BBB', 'TIME-10'))
        dr.append_record(self.path, self._exit(
            'CCC', 'TIME-21', backfilled=True))
        dr.append_record(self.path, self._exit(
            'DDD', 'STOP-ATR', censored=True))
        summary = dr.summarize(dr.read_records(self.path))
        self.assertEqual(summary['entries'], 1)
        self.assertEqual(summary['realised_exits'], 2)
        self.assertEqual(summary['exits_by_reason'],
                         {'TIME-10': 1, 'TP5': 1})
        self.assertEqual(summary['backfilled_exits_excluded'], 1)
        self.assertEqual(summary['censored_exits_excluded'], 1)
        self.assertEqual(summary['interim_bar'], 130)
        self.assertEqual(summary['verdict_bar'], 300)
        self.assertFalse(summary['verdict_reached'])

    def test_counter_missing_file_is_zero(self):
        summary = dr.summarize(dr.read_records(self.path))
        self.assertEqual(summary['realised_exits'], 0)

    def test_counter_unknown_fill_excluded_but_reported(self):
        # Filled exit with fill_px null (legacy already_filled
        # path): not scoreable, excluded from realised, reported.
        rec = self._exit('AAA')
        rec['fill_px'] = None
        dr.append_record(self.path, rec)
        summary = dr.summarize(dr.read_records(self.path))
        self.assertEqual(summary['realised_exits'], 0)
        self.assertEqual(summary['unknown_fill_exits_excluded'], 1)

    def test_validate_rejects_wrong_types(self):
        rec = self._exit('AAA')
        rec['qty'] = '1.0'
        with self.assertRaises(ValueError):
            dr.validate(rec)
        rec = self._exit('AAA')
        rec['hold_days'] = 10.5
        with self.assertRaises(ValueError):
            dr.validate(rec)

    def test_malformed_line_raises_with_lineno(self):
        with open(self.path, 'w') as f:
            f.write('{"not": "a record"}\n')
        with self.assertRaises(ValueError) as ctx:
            dr.read_records(self.path)
        self.assertIn(':1:', str(ctx.exception))


class TestHoldDaysPrinted(RecordsPathTestCase):
    def test_time10_decision_carries_hold_days(self):
        pos = stock_position(entry_date='2026-12-01')
        bars = flat_bars('2026-12-01', 11, c=99.0)
        decisions, _ = trade.evaluate_exits(
            {'AAA': pos}, {'AAA': bars},
            now=datetime.datetime(2026, 12, 12, 0, 0,
                                  tzinfo=datetime.timezone.utc))
        self.assertEqual(decisions[0]['reason'], 'TIME-10')
        self.assertEqual(decisions[0]['hold_days'], 10)

    def test_exits_cmd_prints_hold_days(self):
        fake = FakeState({'cash': 1000.0, 'virtual_budget': 2000,
                          'positions': {'AAA': stock_position()}})
        bars = flat_bars('2026-12-01', 6)
        out = io.StringIO()
        with mock.patch.object(trade, 'load_state', fake.load), \
                mock.patch.object(trade, 'save_state', fake.save), \
                mock.patch.object(trade, 'bars',
                                  lambda sym, days=30: bars), \
                contextlib.redirect_stdout(out):
            trade.exits_cmd()
        self.assertIn('hold_days=5', out.getvalue())

    def test_exits_cmd_prints_unknown_not_zero(self):
        pos = stock_position()
        del pos['entry_date']
        del pos['hold_days']
        fake = FakeState({'cash': 1000.0, 'virtual_budget': 2000,
                          'positions': {'AAA': pos}})
        bars = flat_bars('2026-12-01', 6)
        out = io.StringIO()
        with mock.patch.object(trade, 'load_state', fake.load), \
                mock.patch.object(trade, 'save_state', fake.save), \
                mock.patch.object(trade, 'bars',
                                  lambda sym, days=30: bars), \
                contextlib.redirect_stdout(out):
            trade.exits_cmd()
        self.assertIn('hold_days=unknown', out.getvalue())


class TestEmission(RecordsPathTestCase):
    def test_buy_shell_emits_entry_record(self):
        fake = FakeState()
        levels = {'symbol': 'AAA', 'last': 100.0, 'entry': 100.0,
                  'entry_date': '2026-12-05', 'atr14': 4.0,
                  'atr22': 4.0, 'stop': 92.0, 'chandelier': 90.0,
                  'init_chand': 90.0, 'qty': 2.5,
                  'notional': 250.0, 'score': 4}

        def fake_place(symbol, side, qty=None, notional=None,
                       limit_price=None, tif='day', shell=None):
            # Fill priced above the $100 sizing estimate (B2):
            # sized 250.0, filled 2.5 * 101.0 = 252.5.
            trade._book_fill(fake.state, symbol, side, qty, 101.0,
                             shell)
            return {'id': 'ord-test', 'status': 'filled',
                    'filled_qty': qty, 'filled_avg_price': 101.0,
                    'virtual_cash': fake.state['cash']}

        with mock.patch.object(trade, 'load_state', fake.load), \
                mock.patch.object(trade, 'save_state', fake.save), \
                mock.patch.object(analyze, 'shell_levels',
                                  lambda symbol, now=None: levels), \
                mock.patch.object(trade, 'check_budget',
                                  lambda *a, **k: None), \
                mock.patch.object(trade, 'place_order', fake_place), \
                contextlib.redirect_stdout(io.StringIO()):
            trade.buy_shell('AAA')
        records = dr.read_records(self.path)
        self.assertEqual(len(records), 1)
        rec = records[0]
        self.assertEqual(rec['record_type'], 'entry')
        self.assertEqual(rec['symbol'], 'AAA')
        self.assertEqual(rec['score'], 4)
        self.assertEqual(rec['sized_notional'], 250.0)
        self.assertEqual(rec['filled_notional'], 252.5)
        self.assertFalse(rec['over_cap'])
        self.assertEqual(rec['stop'], 93.0)

    def test_execute_pending_exit_emits_exit_record(self):
        fake = FakeState({'cash': 1000.0, 'virtual_budget': 2000,
                          'positions': {'AAA': stock_position()},
                          'pending_exits': {'AAA': {
                              'symbol': 'AAA', 'reason': 'TIME-10',
                              'deciding_date': '2026-12-15',
                              'hold_days': 10, 'exit_px': 99.0,
                              'entry_date': '2026-12-01',
                              'entry_px': 100.0, 'score': 4,
                              'qty': 3.0, 'booked_qty': 0.0,
                              'order_booked_qty': 0.0,
                              'order_booked_value': 0.0,
                              'attempt': 0,
                              'client_order_id':
                                  'exit-aaa-2026-12-15-time-10-0',
                              'attempts': []}}})

        def fake_place(symbol, side, qty=None, notional=None,
                       limit_price=None, tif='day', shell=None,
                       client_order_id=None, book=True):
            return {'status': 'filled', 'broker_status': 'filled',
                    'filled_qty': qty, 'filled_avg_price': 98.5}

        with mock.patch.object(trade, 'load_state', fake.load), \
                mock.patch.object(trade, 'save_state', fake.save), \
                mock.patch.object(
                    trade, '_find_order_by_client_id',
                    lambda cid: None), \
                mock.patch.object(trade, 'place_order', fake_place):
            res = trade.execute_pending_exit('AAA', now=NOW)
        self.assertEqual(res['status'], 'filled')
        records = dr.read_records(self.path)
        self.assertEqual(len(records), 1)
        rec = records[0]
        self.assertEqual(rec['record_type'], 'exit')
        self.assertEqual(rec['reason'], 'TIME-10')
        self.assertEqual(rec['hold_days'], 10)
        self.assertEqual(rec['booked_px'], 99.0)
        self.assertEqual(rec['fill_px'], 98.5)
        self.assertEqual(rec['entry_date'], '2026-12-01')
        summary = dr.summarize(records)
        self.assertEqual(summary['realised_exits'], 1)
        self.assertEqual(summary['exits_by_reason'],
                         {'TIME-10': 1})


class TestReviewBlockers(RecordsPathTestCase):
    """PR #261 Data review B1/B2/B3 + fill-price nits."""

    def _legacy_state(self):
        # Pending record persisted before #261: no hold_days /
        # entry fields, and an attempt already logged so it cannot
        # be superseded by the fresh decision.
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

    def test_b1_legacy_pending_backfilled_on_reconcile(self):
        state = self._legacy_state()
        fresh = [{'symbol': 'AAA', 'action': 'EXIT',
                  'reason': 'TP5', 'exit_px': 106.0, 'qty': 3.0,
                  'date': '2026-12-16', 'hold_days': 4,
                  'note': ''}]
        effective = trade.reconcile_pending_exits(state, fresh)
        rec = state['pending_exits']['AAA']
        # Fresh hold_days=4 is dated 2026-12-16; rewound to the
        # 2026-12-15 deciding day it is 3 (issue #263).
        self.assertEqual(rec['hold_days'], 3)
        self.assertEqual(rec['entry_date'], '2026-12-01')
        self.assertEqual(rec['entry_px'], 100.0)
        self.assertEqual(rec['score'], 4)
        self.assertEqual(effective[0]['hold_days'], 3)
        # The booked decision itself is untouched.
        self.assertEqual(rec['deciding_date'], '2026-12-15')
        self.assertEqual(rec['exit_px'], 105.0)

    def test_b1_backfill_never_overwrites_recorded_value(self):
        state = self._legacy_state()
        state['pending_exits']['AAA']['hold_days'] = 3
        fresh = [{'symbol': 'AAA', 'action': 'HOLD', 'reason': '',
                  'exit_px': 104.0, 'qty': 3.0,
                  'date': '2026-12-16', 'hold_days': 4,
                  'note': ''}]
        trade.reconcile_pending_exits(state, fresh)
        self.assertEqual(
            state['pending_exits']['AAA']['hold_days'], 3)

    def test_b3_buy_records_failure_does_not_misreport_trade(self):
        # filled_qty None: entry_record construction would raise
        # TypeError (None * filled_avg). Inside the guard (B3) it
        # warns loudly and the completed buy still returns.
        fake = FakeState()
        levels = {'symbol': 'AAA', 'last': 100.0, 'entry': 100.0,
                  'entry_date': '2026-12-05', 'atr14': 4.0,
                  'atr22': 4.0, 'stop': 92.0, 'chandelier': 90.0,
                  'init_chand': 90.0, 'qty': 2.5,
                  'notional': 250.0, 'score': 4}

        def fake_place(symbol, side, qty=None, notional=None,
                       limit_price=None, tif='day', shell=None):
            return {'id': 'ord-test', 'status': 'filled',
                    'filled_qty': None, 'filled_avg_price': 100.0}

        out = io.StringIO()
        with mock.patch.object(trade, 'load_state', fake.load), \
                mock.patch.object(trade, 'save_state', fake.save), \
                mock.patch.object(analyze, 'shell_levels',
                                  lambda symbol, now=None: levels), \
                mock.patch.object(trade, 'check_budget',
                                  lambda *a, **k: None), \
                mock.patch.object(trade, 'place_order', fake_place), \
                contextlib.redirect_stdout(out):
            res = trade.buy_shell('AAA')
        self.assertEqual(res['status'], 'filled')
        self.assertIn('WARNING: decision record not written',
                      out.getvalue())
        self.assertEqual(dr.read_records(self.path), [])

    def test_b3_exit_records_failure_does_not_block_delete(self):
        # Legacy record missing 'reason': exit_record construction
        # raises KeyError; the filled pending record must still be
        # deleted, not retry-looped.
        fake = FakeState(self._legacy_state())
        rec = fake.state['pending_exits']['AAA']
        del rec['reason']
        rec['booked_qty'] = 3.0
        out = io.StringIO()
        with mock.patch.object(trade, 'load_state', fake.load), \
                mock.patch.object(trade, 'save_state', fake.save), \
                contextlib.redirect_stdout(out):
            res = trade.execute_pending_exit('AAA', now=NOW)
        self.assertEqual(res['status'], 'already_filled')
        self.assertNotIn('AAA', fake.state['pending_exits'])
        self.assertIn('WARNING: decision record not written',
                      out.getvalue())

    def test_already_filled_fill_px_from_recorded_tranches(self):
        # already_filled used to emit fill_px=None (counted as a
        # realised exit with no fill price). The weighted tranche
        # price from pending_exit_fills is the fill price.
        fake = FakeState(self._legacy_state())
        rec = fake.state['pending_exits']['AAA']
        rec.update({'hold_days': 4, 'entry_date': '2026-12-01',
                    'entry_px': 100.0, 'score': 4,
                    'booked_qty': 3.0})
        fake.state['pending_exit_fills'] = [
            {'symbol': 'AAA', 'reason': 'TP5',
             'deciding_date': '2026-12-15', 'fill_px': 104.0,
             'filled_qty': 1.0},
            {'symbol': 'AAA', 'reason': 'TP5',
             'deciding_date': '2026-12-15', 'fill_px': 106.0,
             'filled_qty': 2.0}]
        with mock.patch.object(trade, 'load_state', fake.load), \
                mock.patch.object(trade, 'save_state', fake.save):
            res = trade.execute_pending_exit('AAA', now=NOW)
        self.assertEqual(res['status'], 'already_filled')
        records = dr.read_records(self.path)
        self.assertEqual(len(records), 1)
        self.assertAlmostEqual(records[0]['fill_px'],
                               (104.0 + 212.0) / 3.0)
        self.assertEqual(records[0]['hold_days'], 4)
        summary = dr.summarize(records)
        self.assertEqual(summary['realised_exits'], 1)


if __name__ == '__main__':
    unittest.main()
