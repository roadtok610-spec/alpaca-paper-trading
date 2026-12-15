"""Issue #136: pending-exit persistence + idempotent exit execution.

A close-based exit decision must survive an outage past the next
close (a later bar below the trigger does not un-decide it), and
retrying its execution must never double-sell: ambiguous failures
reuse the deterministic client_order_id, a confirmed terminal
non-fill mints a new one, and a partial fill retries only the
remainder. All offline — trade.api / trade.place_order are scripted
fakes and state is in-memory.
"""
import contextlib
import copy
import datetime
import io
import os
import sys
import unittest
import urllib.error
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import trade
from helpers import FakeState, stock_position


def exit_decision(sym='AAA', reason='TP5', date='2026-12-11', qty=3.0,
                  px=105.28):
    return {'symbol': sym, 'action': 'EXIT', 'reason': reason,
            'exit_px': px, 'qty': qty, 'date': date, 'note': ''}


def hold_decision(sym='AAA'):
    return {'symbol': sym, 'action': 'HOLD', 'reason': None,
            'exit_px': None, 'qty': 3.0, 'date': '2026-12-14',
            'note': ''}


class ReconcileTestCase(unittest.TestCase):
    def setUp(self):
        self.state = {'cash': 1000.0,
                      'positions': {'AAA': stock_position()}}

    def test_decision_is_persisted(self):
        eff = trade.reconcile_pending_exits(self.state,
                                            [exit_decision()])
        rec = self.state['pending_exits']['AAA']
        self.assertEqual(rec['reason'], 'TP5')
        self.assertEqual(rec['deciding_date'], '2026-12-11')
        self.assertEqual(rec['qty'], 3.0)
        self.assertEqual(rec['client_order_id'],
                         'exit-AAA-2026-12-11-tp5-0')
        self.assertEqual(eff[0]['action'], 'EXIT')

    def test_outage_past_close_does_not_undecide(self):
        # Decided Mon on the close; API down; Mon's next close falls
        # back below +5% so a fresh evaluation says HOLD. The pending
        # record still stands and executes Tue.
        trade.reconcile_pending_exits(self.state, [exit_decision()])
        eff = trade.reconcile_pending_exits(self.state,
                                            [hold_decision()])
        self.assertEqual(eff[0]['action'], 'EXIT')
        self.assertEqual(eff[0]['reason'], 'TP5')
        self.assertEqual(eff[0]['date'], '2026-12-11')
        self.assertIn('AAA', self.state['pending_exits'])

    def test_newer_decision_supersedes_before_any_attempt(self):
        trade.reconcile_pending_exits(self.state, [exit_decision()])
        eff = trade.reconcile_pending_exits(
            self.state,
            [exit_decision(reason='STOP-ATR', date='2026-12-14',
                           px=60.0)])
        rec = self.state['pending_exits']['AAA']
        self.assertEqual(rec['reason'], 'STOP-ATR')
        self.assertEqual(eff[0]['reason'], 'STOP-ATR')

    def test_attempted_exit_is_not_superseded(self):
        trade.reconcile_pending_exits(self.state, [exit_decision()])
        rec = self.state['pending_exits']['AAA']
        rec['attempts'].append({'ts': 'x', 'outcome': 'ambiguous',
                                'client_order_id':
                                rec['client_order_id']})
        eff = trade.reconcile_pending_exits(
            self.state,
            [exit_decision(reason='STOP-ATR', date='2026-12-14',
                           px=60.0)])
        self.assertEqual(eff[0]['reason'], 'TP5')

    def test_pending_for_unheld_symbol_is_dropped(self):
        trade.reconcile_pending_exits(self.state, [exit_decision()])
        self.state['positions'] = {}
        trade.reconcile_pending_exits(self.state, [])
        self.assertEqual(self.state['pending_exits'], {})


class ExecuteTestCase(unittest.TestCase):
    def setUp(self):
        self.fake = FakeState({'cash': 1000.0, 'positions': {
            'AAA': stock_position()}})
        trade.reconcile_pending_exits(self.fake.state,
                                      [exit_decision()])
        self.rec = self.fake.state['pending_exits']['AAA']
        self.posts = []
        patches = [
            mock.patch.object(trade, 'load_state', self.fake.load),
            mock.patch.object(trade, 'save_state', self.fake.save),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def fake_place_order(self, result=None, raises=None):
        def _place(symbol, side, qty=None, client_order_id=None,
                   **kw):
            self.posts.append({'symbol': symbol, 'side': side,
                               'qty': qty,
                               'client_order_id': client_order_id})
            if raises is not None:
                raise raises
            return result
        return _place

    def lookup(self, order):
        return mock.patch.object(
            trade, '_find_order_by_client_id',
            lambda coid: order)

    def test_clean_fill_clears_pending(self):
        with self.lookup(None), mock.patch.object(
                trade, 'place_order', self.fake_place_order(
                    {'status': 'filled', 'filled_qty': 3.0,
                     'filled_avg_price': 106.0})):
            res = trade.execute_pending_exit('AAA')
        self.assertEqual(res['status'], 'filled')
        self.assertEqual(self.posts[0]['client_order_id'],
                         'exit-AAA-2026-12-11-tp5-0')
        self.assertNotIn('AAA', self.fake.state['pending_exits'])

    def test_ambiguous_timeout_keeps_same_client_order_id(self):
        with self.lookup(None), mock.patch.object(
                trade, 'place_order', self.fake_place_order(
                    raises=SystemExit('API POST /v2/orders -> 500'))):
            res = trade.execute_pending_exit('AAA')
        self.assertEqual(res['status'], 'pending_ambiguous')
        rec = self.fake.state['pending_exits']['AAA']
        self.assertEqual(rec['client_order_id'],
                         'exit-AAA-2026-12-11-tp5-0')
        # The 'submitted' attempt is persisted BEFORE place_order, so
        # a crash during submission still leaves attribution.
        self.assertEqual([a['outcome'].split(':')[0]
                          for a in rec['attempts']],
                         ['submitted', 'ambiguous'])

    def test_retry_after_ambiguous_fill_books_once_no_resubmit(self):
        # The timed-out submission actually filled: the retry re-reads
        # by client_order_id, books the fill once, submits nothing.
        order = {'status': 'filled', 'filled_qty': 3.0,
                 'filled_avg_price': 106.0}
        with self.lookup(order), mock.patch.object(
                trade, 'place_order', self.fake_place_order()):
            res = trade.execute_pending_exit('AAA')
        self.assertEqual(res['status'], 'filled')
        self.assertEqual(self.posts, [])
        self.assertEqual(self.fake.state['positions'], {})
        self.assertAlmostEqual(self.fake.state['cash'], 1318.0)
        self.assertNotIn('AAA', self.fake.state['pending_exits'])

    def test_live_order_is_not_resubmitted(self):
        order = {'status': 'accepted', 'filled_qty': 0}
        with self.lookup(order), mock.patch.object(
                trade, 'place_order', self.fake_place_order()):
            res = trade.execute_pending_exit('AAA')
        self.assertEqual(res['status'], 'pending_live_order')
        self.assertEqual(self.posts, [])
        self.assertIn('AAA', self.fake.state['pending_exits'])

    def test_terminal_rejection_mints_new_id(self):
        order = {'status': 'rejected', 'filled_qty': 0}
        with self.lookup(order), mock.patch.object(
                trade, 'place_order', self.fake_place_order(
                    {'status': 'filled', 'filled_qty': 3.0,
                     'filled_avg_price': 106.0})):
            res = trade.execute_pending_exit('AAA')
        self.assertEqual(res['status'], 'filled')
        self.assertEqual(self.posts[0]['client_order_id'],
                         'exit-AAA-2026-12-11-tp5-1')
        self.assertEqual(self.posts[0]['qty'], 3.0)

    def test_partial_fill_retries_only_remainder(self):
        with self.lookup(None), mock.patch.object(
                trade, 'place_order', self.fake_place_order(
                    {'status': 'partially_filled',
                     'broker_status': 'canceled', 'filled_qty': 1.0,
                     'filled_avg_price': 106.0})):
            res = trade.execute_pending_exit('AAA')
        self.assertEqual(res['status'], 'pending_remainder')
        self.assertEqual(res['remaining_qty'], 2.0)
        rec = self.fake.state['pending_exits']['AAA']
        self.assertEqual(rec['booked_qty'], 1.0)
        self.assertEqual(rec['client_order_id'],
                         'exit-AAA-2026-12-11-tp5-1')
        # place_order ran with book=False; execute booked the 1-share
        # fill and the counters in the same save.
        self.assertEqual(
            self.fake.state['positions']['AAA']['qty'], 2.0)
        self.assertAlmostEqual(self.fake.state['cash'], 1106.0)
        # Next run submits only the 2-share remainder.
        with self.lookup(None), mock.patch.object(
                trade, 'place_order', self.fake_place_order(
                    {'status': 'filled', 'filled_qty': 2.0,
                     'filled_avg_price': 105.0})):
            res = trade.execute_pending_exit('AAA')
        self.assertEqual(res['status'], 'filled')
        self.assertEqual(self.posts[-1]['qty'], 2.0)
        self.assertNotIn('AAA', self.fake.state['pending_exits'])


class DiskState:
    """State fake with real disk semantics: load() returns a deep
    copy of what save() last persisted, so a simulated crash (save
    raising, or a process dying mid-execution) leaves exactly what
    was persisted — unlike FakeState's shared dict."""

    def __init__(self, state):
        self.disk = copy.deepcopy(state)
        self.saves = 0
        self.fail_on_save = None  # 1-based save number that raises

    def load(self):
        return copy.deepcopy(self.disk)

    def save(self, state):
        self.saves += 1
        if self.fail_on_save == self.saves:
            raise RuntimeError('simulated crash during save_state')
        self.disk = copy.deepcopy(state)


class CrashWindowTestCase(unittest.TestCase):
    """The exactly-once crash windows from the PR #173 BLOCK review:
    crash after submit before logging, URLError (not just HTTP
    errors) on submit and on lookup, crash after a partial fill is
    reported, and live statuses that must not mint a new ID."""

    def setUp(self):
        state = {'cash': 1000.0,
                 'positions': {'AAA': stock_position()}}
        trade.reconcile_pending_exits(state, [exit_decision()])
        self.disk = DiskState(state)
        self.posts = []
        for p in [mock.patch.object(trade, 'load_state',
                                    self.disk.load),
                  mock.patch.object(trade, 'save_state',
                                    self.disk.save)]:
            p.start()
            self.addCleanup(p.stop)

    def lookup(self, order=None, raises=None):
        def _find(coid):
            if raises is not None:
                raise raises
            return order
        return mock.patch.object(trade, '_find_order_by_client_id',
                                 _find)

    def place(self, result=None, raises=None, on_call=None):
        def _place(symbol, side, qty=None, client_order_id=None,
                   **kw):
            self.posts.append({'symbol': symbol, 'qty': qty,
                               'client_order_id': client_order_id,
                               'book': kw.get('book')})
            if on_call is not None:
                on_call()
            if raises is not None:
                raise raises
            return result
        return mock.patch.object(trade, 'place_order', _place)

    def test_submitted_attempt_persisted_before_place_order(self):
        # Crash/URLError during submission: the attempt must already
        # be on disk when place_order runs, so a newer EXIT decision
        # cannot supersede (and abandon) this client_order_id.
        seen_on_disk = []

        def capture():
            rec = self.disk.disk['pending_exits']['AAA']
            seen_on_disk.extend(a['outcome'] for a in rec['attempts'])

        with self.lookup(None), self.place(
                raises=urllib.error.URLError('timed out'),
                on_call=capture):
            res = trade.execute_pending_exit('AAA')
        self.assertEqual(seen_on_disk, ['submitted'])
        self.assertEqual(res['status'], 'pending_ambiguous')
        rec = self.disk.disk['pending_exits']['AAA']
        self.assertEqual(rec['client_order_id'],
                         'exit-AAA-2026-12-11-tp5-0')
        # A newer decision does not supersede an attempted exit.
        state = self.disk.load()
        eff = trade.reconcile_pending_exits(
            state, [exit_decision(reason='STOP-ATR',
                                  date='2026-12-14', px=60.0)])
        self.assertEqual(eff[0]['reason'], 'TP5')
        # Next run: lookup 404 = never reached the broker, so the
        # same ID is safely resubmitted (not a new one).
        with self.lookup(None), self.place(
                {'status': 'filled', 'broker_status': 'filled',
                 'filled_qty': 3.0, 'filled_avg_price': 106.0}):
            res = trade.execute_pending_exit('AAA')
        self.assertEqual(res['status'], 'filled')
        self.assertEqual(self.posts[-1]['client_order_id'],
                         'exit-AAA-2026-12-11-tp5-0')
        self.assertEqual(self.posts[-1]['book'], False)

    def test_urlerror_on_submit_is_ambiguous_not_crash(self):
        for exc in (urllib.error.URLError('Name or service not known'),
                    TimeoutError('read timed out')):
            with self.subTest(exc=type(exc).__name__):
                self.setUp()
                with self.lookup(None), self.place(raises=exc):
                    res = trade.execute_pending_exit('AAA')
                self.assertEqual(res['status'], 'pending_ambiguous')
                rec = self.disk.disk['pending_exits']['AAA']
                self.assertTrue(rec['attempts'][-1]['outcome']
                                .startswith('ambiguous'))
                self.assertEqual(rec['client_order_id'],
                                 'exit-AAA-2026-12-11-tp5-0')

    def test_urlerror_on_lookup_submits_nothing_and_escalates(self):
        # Pre-09:30 PT connectivity failure on the lookup: nothing is
        # submitted (unknown != never sent), attempt is logged, no
        # escalation yet. The first run at/after 09:30 PT escalates
        # even though it only fails the lookup again.
        before = datetime.datetime(2026, 12, 14, 16, 29,
                                   tzinfo=datetime.timezone.utc)
        at = datetime.datetime(2026, 12, 14, 16, 30,
                               tzinfo=datetime.timezone.utc)
        err = urllib.error.URLError('connection reset')
        with self.lookup(raises=err), self.place():
            res = trade.execute_pending_exit('AAA', now=before)
        self.assertEqual(res['status'], 'pending_ambiguous')
        self.assertFalse(res['escalate'])
        self.assertEqual(self.posts, [])
        with self.lookup(raises=err), self.place():
            res = trade.execute_pending_exit('AAA', now=at)
        self.assertEqual(res['status'], 'pending_ambiguous')
        self.assertTrue(res['escalate'])
        self.assertEqual(self.posts, [])
        rec = self.disk.disk['pending_exits']['AAA']
        self.assertEqual(len(rec['attempts']), 2)

    def test_auth_on_lookup_escalates_immediately(self):
        with self.lookup(raises=SystemExit('API GET x -> 401: nope')), \
                self.place():
            res = trade.execute_pending_exit('AAA')
        self.assertEqual(res['status'], 'pending_auth')
        self.assertTrue(res['escalate'])
        self.assertEqual(self.posts, [])

    def test_crash_after_partial_fill_report_books_once(self):
        # place_order (book=False) reports a 1-share partial fill on a
        # canceled order, then the process dies during the save that
        # would book it. Disk still shows booked_qty=0 and the full
        # position; the restart re-reads the canceled order by
        # client_order_id and books that 1 share exactly once.
        self.disk.fail_on_save = 2  # 1=submitted, 2=booking save
        with self.lookup(None), self.place(
                {'status': 'partially_filled',
                 'broker_status': 'canceled', 'filled_qty': 1.0,
                 'filled_avg_price': 106.0}):
            with self.assertRaises(RuntimeError):
                trade.execute_pending_exit('AAA')
        rec = self.disk.disk['pending_exits']['AAA']
        self.assertEqual(rec['booked_qty'], 0.0)
        self.assertEqual(
            self.disk.disk['positions']['AAA']['qty'], 3.0)
        self.assertAlmostEqual(self.disk.disk['cash'], 1000.0)
        self.disk.fail_on_save = None
        order = {'status': 'canceled', 'filled_qty': 1.0,
                 'filled_avg_price': 106.0}
        with self.lookup(order), self.place(
                {'status': 'filled', 'broker_status': 'filled',
                 'filled_qty': 2.0, 'filled_avg_price': 105.0}):
            res = trade.execute_pending_exit('AAA')
        self.assertEqual(res['status'], 'filled')
        # 1 @ 106 booked once + 2 @ 105 remainder; no double-book.
        self.assertAlmostEqual(self.disk.disk['cash'], 1316.0)
        self.assertEqual(self.disk.disk['positions'], {})
        self.assertEqual(self.posts[-1]['qty'], 2.0)
        self.assertEqual(self.posts[-1]['client_order_id'],
                         'exit-AAA-2026-12-11-tp5-1')

    def test_live_status_zero_fill_keeps_same_id(self):
        # accepted / pending_cancel (unconfirmed cancel) may still
        # fill: no new ID is minted, next run re-reads the same one.
        for status in ('accepted', 'pending_cancel', 'new'):
            with self.subTest(status=status):
                self.setUp()
                with self.lookup(None), self.place(
                        {'status': status, 'broker_status': status,
                         'filled_qty': 0}):
                    res = trade.execute_pending_exit('AAA')
                self.assertEqual(res['status'], 'pending_live_order')
                rec = self.disk.disk['pending_exits']['AAA']
                self.assertEqual(rec['client_order_id'],
                                 'exit-AAA-2026-12-11-tp5-0')
                self.assertEqual(rec['attempt'], 0)

    def test_live_partial_fill_books_but_keeps_same_id(self):
        # Partial fill on a still-live order: book the filled share
        # (counters in the same save), keep the ID; when the order
        # later confirms canceled at the same filled_qty, the
        # re-read books nothing more and only then mints.
        with self.lookup(None), self.place(
                {'status': 'partially_filled',
                 'broker_status': 'pending_cancel', 'filled_qty': 1.0,
                 'filled_avg_price': 106.0}):
            res = trade.execute_pending_exit('AAA')
        self.assertEqual(res['status'], 'pending_live_order')
        rec = self.disk.disk['pending_exits']['AAA']
        self.assertEqual(rec['client_order_id'],
                         'exit-AAA-2026-12-11-tp5-0')
        self.assertEqual(rec['booked_qty'], 1.0)
        self.assertEqual(rec['order_booked_qty'], 1.0)
        self.assertAlmostEqual(self.disk.disk['cash'], 1106.0)
        order = {'status': 'canceled', 'filled_qty': 1.0,
                 'filled_avg_price': 106.0}
        with self.lookup(order), self.place(
                {'status': 'filled', 'broker_status': 'filled',
                 'filled_qty': 2.0, 'filled_avg_price': 105.0}):
            res = trade.execute_pending_exit('AAA')
        self.assertEqual(res['status'], 'filled')
        self.assertAlmostEqual(self.disk.disk['cash'], 1316.0)
        self.assertEqual(self.posts[-1]['client_order_id'],
                         'exit-AAA-2026-12-11-tp5-1')

    def test_rejected_submit_escalates_and_mints(self):
        with self.lookup(None), self.place(
                {'status': 'rejected', 'broker_status': 'rejected',
                 'filled_qty': 0}):
            res = trade.execute_pending_exit('AAA')
        self.assertEqual(res['status'], 'pending_remainder')
        self.assertTrue(res['escalate'])
        rec = self.disk.disk['pending_exits']['AAA']
        self.assertIn('rejected',
                      [a['outcome'] for a in rec['attempts']])
        self.assertEqual(rec['client_order_id'],
                         'exit-AAA-2026-12-11-tp5-1')

    def test_terminal_rejected_reread_escalates(self):
        # Re-read finds the order rejected; the retry submission
        # then fails ambiguously — escalation must still be due
        # from the rejection, on a non-submit-exception outcome log.
        order = {'status': 'rejected', 'filled_qty': 0}
        with self.lookup(order), self.place(
                raises=urllib.error.URLError('timed out')):
            res = trade.execute_pending_exit('AAA')
        self.assertEqual(res['status'], 'pending_ambiguous')
        self.assertTrue(res['escalate'])


class ReqConnectivityTestCase(unittest.TestCase):
    def test_urlerror_and_timeout_become_systemexit(self):
        # Real connectivity failures are URLError/TimeoutError, not
        # HTTPError: _req must convert them to the SystemExit channel
        # callers already handle as ambiguous.
        for exc in (urllib.error.URLError('dns failed'),
                    TimeoutError('read timed out')):
            with self.subTest(exc=type(exc).__name__):
                with mock.patch('urllib.request.urlopen',
                                side_effect=exc):
                    with self.assertRaises(SystemExit) as cm:
                        trade._req('https://paper-api.example/v2/orders',
                                   'k', 's', 'POST', {})
                self.assertIn('connection error', str(cm.exception))


class ExitsCmdIsolationTestCase(unittest.TestCase):
    def test_one_symbol_failure_does_not_block_others(self):
        state = {'cash': 1000.0, 'positions': {
            'AAA': stock_position(), 'BBB': stock_position()}}
        fake = FakeState(state)
        decisions = [exit_decision('AAA'), exit_decision('BBB')]

        def find(coid):
            if coid.startswith('exit-AAA'):
                raise urllib.error.URLError('connection reset')
            return None

        def place(symbol, side, qty=None, client_order_id=None, **kw):
            return {'status': 'filled', 'broker_status': 'filled',
                    'filled_qty': qty, 'filled_avg_price': 106.0}

        out = io.StringIO()
        with mock.patch.object(trade, 'load_state', fake.load), \
                mock.patch.object(trade, 'save_state', fake.save), \
                mock.patch.object(trade, 'bars', lambda s, d: []), \
                mock.patch.object(
                    trade, 'evaluate_exits',
                    lambda pos, bars: (list(decisions), [])), \
                mock.patch.object(trade, '_find_order_by_client_id',
                                  find), \
                mock.patch.object(trade, 'place_order', place), \
                contextlib.redirect_stdout(out):
            trade.exits_cmd(execute=True)
        # AAA is still pending (lookup unknown, nothing submitted);
        # BBB executed despite AAA's failure coming first.
        self.assertIn('AAA', fake.state['pending_exits'])
        self.assertNotIn('BBB', fake.state['pending_exits'])
        self.assertNotIn('BBB', fake.state['positions'])
        self.assertIn('pending_ambiguous', out.getvalue())
        self.assertIn('"status": "filled"', out.getvalue())



class EscalationTestCase(unittest.TestCase):
    def rec(self, outcome):
        return {'attempts': [{'ts': 'x', 'outcome': outcome,
                              'client_order_id': 'c'}]}

    def test_auth_escalates_immediately(self):
        now = datetime.datetime(2026, 12, 14, 15, 0,
                                tzinfo=datetime.timezone.utc)
        self.assertTrue(trade.escalation_due(
            self.rec('auth: API -> 401'), now))

    def test_connectivity_escalates_at_0930_pt(self):
        # BC stays on permanent Pacific Time (UTC-7) year-round, so
        # 16:29 UTC = 09:29 PT and 16:30 UTC = 09:30 PT.
        before = datetime.datetime(2026, 12, 14, 16, 29,
                                   tzinfo=datetime.timezone.utc)
        at = datetime.datetime(2026, 12, 14, 16, 30,
                               tzinfo=datetime.timezone.utc)
        self.assertFalse(trade.escalation_due(
            self.rec('ambiguous: timeout'), before))
        self.assertTrue(trade.escalation_due(
            self.rec('ambiguous: timeout'), at))

    def test_rejected_outcomes_escalate_immediately(self):
        # Including the pre-fix spellings already in state.json
        # records: 'partial_rejected' / 'terminal_rejected'.
        now = datetime.datetime(2026, 12, 14, 15, 0,
                                tzinfo=datetime.timezone.utc)
        for outcome in ('rejected', 'partial_rejected',
                        'terminal_rejected'):
            with self.subTest(outcome=outcome):
                self.assertTrue(trade.escalation_due(
                    self.rec(outcome), now))

    def test_no_attempts_no_escalation(self):
        self.assertFalse(trade.escalation_due({'attempts': []}))


if __name__ == '__main__':
    unittest.main()
