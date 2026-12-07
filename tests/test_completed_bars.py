"""Completed-bar policy (issue #6): exits and shell levels never use a
partial close.

The gap and touch checks may use the latest (in-progress) bar — the open
is final once the day starts and a low that touched the stop is a final
fact — but TP5, TIME-10, TIME-21 and hold_days use the last COMPLETED
bar, and shell levels are computed from completed bars only. `now` is
pinned in every test so the in-progress decision is deterministic:
mid-day runs see the last bar as in-progress, after-close runs see it
as complete.

Offline: no network, no orders, no live state.json. trade.bars is
stubbed for the shell_levels tests. Run from the repo root:

    python3 -m unittest discover -s tests -t .
    python3 tests/test_completed_bars.py
"""
import datetime
import io
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import analyze
import trade

# Mid-day on 2026-12-09 (10:00 ET, market open): a bar dated 2026-12-09
# is in-progress. After the close (17:00 ET) the same bar is complete.
MIDDAY_DEC9 = datetime.datetime(2026, 12, 9, 15, 0,
                                tzinfo=datetime.timezone.utc)
AFTER_CLOSE_DEC9 = datetime.datetime(2026, 12, 9, 22, 0,
                                     tzinfo=datetime.timezone.utc)
MIDDAY_DEC11 = datetime.datetime(2026, 12, 11, 15, 0,
                                 tzinfo=datetime.timezone.utc)
AFTER_CLOSE_DEC11 = datetime.datetime(2026, 12, 11, 22, 0,
                                      tzinfo=datetime.timezone.utc)
MIDDAY_DEC22 = datetime.datetime(2026, 12, 22, 15, 0,
                                 tzinfo=datetime.timezone.utc)
AFTER_CLOSE_DEC22 = datetime.datetime(2026, 12, 22, 22, 0,
                                      tzinfo=datetime.timezone.utc)


def bar(date, o=100.0, h=110.0, l=90.0, c=100.0, v=1000):
    """One daily bar dict, as returned by trade.bars()."""
    return {'t': date + 'T00:00:00Z', 'o': o, 'h': h, 'l': l, 'c': c,
            'v': v}


def date_range(start, n):
    d0 = datetime.date.fromisoformat(start)
    return [(d0 + datetime.timedelta(days=i)).isoformat()
            for i in range(n)]


def flat_bars(start, n, **kw):
    """n consecutive daily bars, identical except for the date."""
    return [bar(d, **kw) for d in date_range(start, n)]


def stock_position(**over):
    """A D1 shell position: entry $100, stop $60, entered 2026-12-01.
    On flat bars ATR(14) = ATR(22) = $20. The `chand` field is a legacy
    value from before issue #30 removed the Chandelier exit; the shell
    ignores it."""
    pos = {'qty': 3.0, 'avg_cost': 100.0, 'entry': 100.0,
           'entry_date': '2026-12-01', 'stop': 60.0, 'chand': 50.0,
           'hold_days': 0, 'kind': 'stock', 'score': 4}
    pos.update(over)
    return pos


def bars_with_last(last, start='2026-11-12', n=28):
    """n flat bars with the last bar replaced (the in-progress bar)."""
    b = flat_bars(start, n)
    b[-1] = bar(date_range(start, n)[-1], **last)
    return b


class TestSplitCompletedBars(unittest.TestCase):
    def test_stock_in_progress_before_close(self):
        b = flat_bars('2026-11-12', 28)
        completed, live = trade.split_completed_bars(b, 'AAA', MIDDAY_DEC9)
        self.assertEqual(len(completed), 27)
        self.assertEqual(live['t'][:10], '2026-12-09')

    def test_stock_complete_after_close(self):
        b = flat_bars('2026-11-12', 28)
        completed, live = trade.split_completed_bars(
            b, 'AAA', AFTER_CLOSE_DEC9)
        self.assertEqual(len(completed), 28)
        self.assertIsNone(live)

    def test_stock_yesterday_complete_during_market_hours(self):
        b = flat_bars('2026-11-12', 27)  # ends 2026-12-08
        completed, live = trade.split_completed_bars(b, 'AAA', MIDDAY_DEC9)
        self.assertEqual(len(completed), 27)
        self.assertIsNone(live)

    def test_crypto_in_progress_until_midnight_utc(self):
        b = flat_bars('2026-12-05', 5)
        late = datetime.datetime(2026, 12, 9, 23, 30,
                                 tzinfo=datetime.timezone.utc)
        completed, live = trade.split_completed_bars(b, 'BTC/USD', late)
        self.assertEqual(len(completed), 4)
        self.assertEqual(live['t'][:10], '2026-12-09')
        after = datetime.datetime(2026, 12, 10, 0, 30,
                                  tzinfo=datetime.timezone.utc)
        completed, live = trade.split_completed_bars(b, 'BTC/USD', after)
        self.assertEqual(len(completed), 5)
        self.assertIsNone(live)

    def test_future_bar_counts_as_complete(self):
        # A bar dated after today cannot be today's in-progress bar.
        # This is what lets fixed-date fixtures act as decision bars.
        b = flat_bars('2026-11-12', 28)
        now = datetime.datetime(2026, 12, 6, 15, 0,
                                tzinfo=datetime.timezone.utc)
        completed, live = trade.split_completed_bars(b, 'AAA', now)
        self.assertEqual(len(completed), 28)
        self.assertIsNone(live)
        c = flat_bars('2026-12-05', 5)
        completed, live = trade.split_completed_bars(c, 'BTC/USD', now)
        self.assertEqual(len(completed), 5)
        self.assertIsNone(live)

    def test_empty(self):
        self.assertEqual(trade.split_completed_bars([], 'AAA'), ([], None))


class TestStockExitsCompletedBar(unittest.TestCase):
    def decide(self, pos=None, bars=None, now=MIDDAY_DEC9):
        pos = pos if pos is not None else stock_position()
        bars = bars if bars is not None else bars_with_last({})
        return trade.evaluate_exits({'AAA': pos}, {'AAA': bars}, now=now)

    def test_tp5_ignores_partial_close(self):
        # Last close $106 on the in-progress bar; the last completed
        # close is $100 — no TP5, and hold_days stops at the completed
        # bars (7, not 8).
        decisions, updates = self.decide(
            bars=bars_with_last({'c': 106.0}))
        self.assertEqual(decisions[0]['action'], 'HOLD')
        self.assertEqual(updates, [('AAA', {'hold_days': 7})])

    def test_tp5_fires_on_completed_close(self):
        decisions, updates = self.decide(
            bars=bars_with_last({'c': 106.0}), now=AFTER_CLOSE_DEC9)
        d = decisions[0]
        self.assertEqual((d['action'], d['reason'], d['exit_px'],
                          d['date']),
                         ('EXIT', 'TP5', 106.0, '2026-12-09'))
        self.assertEqual(updates[0][1]['hold_days'], 8)

    def test_gap_fires_on_in_progress_open(self):
        # The open is final once the day starts: a gap through the stop
        # fires intraday, at the open.
        decisions, _ = self.decide(
            bars=bars_with_last({'o': 55.0, 'h': 110.0, 'l': 50.0,
                                 'c': 58.0}))
        d = decisions[0]
        self.assertEqual((d['action'], d['reason'], d['exit_px'],
                          d['date']),
                         ('EXIT', 'STOP-ATR-GAP', 55.0, '2026-12-09'))

    def test_touch_fires_on_in_progress_low(self):
        # A low that has touched the stop is a final fact.
        decisions, _ = self.decide(bars=bars_with_last({'l': 58.0}))
        d = decisions[0]
        self.assertEqual((d['action'], d['reason'], d['exit_px']),
                         ('EXIT', 'STOP-ATR', 60.0))

    def test_time10_ignores_partial_close(self):
        # 30 bars ending 2026-12-11, last close $99 on the in-progress
        # bar: the decision close is 2026-12-10 ($100) at hold_days 9.
        b = bars_with_last({'c': 99.0}, n=30)
        decisions, updates = self.decide(bars=b, now=MIDDAY_DEC11)
        self.assertEqual(decisions[0]['action'], 'HOLD')
        self.assertEqual(updates[0][1]['hold_days'], 9)
        decisions, _ = self.decide(bars=b, now=AFTER_CLOSE_DEC11)
        d = decisions[0]
        self.assertEqual((d['action'], d['reason'], d['exit_px']),
                         ('EXIT', 'TIME-10', 99.0))

    def test_time21_ignores_partial_close(self):
        # 40 bars ending 2026-12-22: mid-day the decision day is Dec 21
        # (hold_days 20); after the close it is Dec 22 (hold_days 21).
        b = flat_bars('2026-11-13', 40)
        b[-1] = bar('2026-12-22', c=100.0)
        decisions, updates = self.decide(bars=b, now=MIDDAY_DEC22)
        self.assertEqual(decisions[0]['action'], 'HOLD')
        self.assertEqual(updates[0][1]['hold_days'], 20)
        decisions, _ = self.decide(bars=b, now=AFTER_CLOSE_DEC22)
        d = decisions[0]
        self.assertEqual((d['action'], d['reason'], d['exit_px']),
                         ('EXIT', 'TIME-21', 100.0))

    def test_entry_day_skip_with_in_progress_bar(self):
        decisions, updates = self.decide(
            pos=stock_position(entry_date='2026-12-09'),
            bars=bars_with_last({'o': 55.0, 'l': 50.0, 'c': 58.0}))
        d = decisions[0]
        self.assertEqual(d['action'], 'HOLD')
        self.assertEqual(d['note'], 'entry day — no management')
        self.assertEqual(updates, [])

    def test_high_bar_does_not_create_chandelier_state(self):
        # The in-progress bar's $200 high used to raise the Chandelier
        # ratchet; with the Chandelier gone (issue #30) updates carry
        # hold_days only.
        decisions, updates = self.decide(
            pos=stock_position(chand=40.0),
            bars=bars_with_last({'h': 200.0}))
        self.assertEqual(decisions[0]['action'], 'HOLD')
        self.assertEqual(updates, [('AAA', {'hold_days': 7})])


class TestCryptoExitsCompletedBar(unittest.TestCase):
    def crypto_bars(self, last):
        b = flat_bars('2026-12-05', 5, o=100.0, h=104.0, l=96.0, c=100.0)
        merged = {'o': 100.0, 'h': 104.0, 'l': 96.0, 'c': 100.0}
        merged.update(last)
        b[-1] = bar('2026-12-09', **merged)
        return b

    def decide(self, last=None, now=MIDDAY_DEC9):
        pos = {'qty': 0.5, 'avg_cost': 100.0, 'entry': 100.0,
               'entry_date': '2026-12-01', 'kind': 'crypto'}
        last = last if last is not None else {}
        return trade.evaluate_exits({'BTC/USD': pos},
                                    {'BTC/USD': self.crypto_bars(last)},
                                    now=now)

    def test_tp5_ignores_partial_close(self):
        decisions, _ = self.decide(last={'c': 106.0})
        self.assertEqual(decisions[0]['action'], 'HOLD')

    def test_tp5_fires_after_midnight_utc(self):
        after = datetime.datetime(2026, 12, 10, 0, 30,
                                  tzinfo=datetime.timezone.utc)
        decisions, _ = self.decide(last={'c': 106.0}, now=after)
        d = decisions[0]
        self.assertEqual((d['action'], d['reason'], d['exit_px'],
                          d['date']),
                         ('EXIT', 'TP5', 106.0, '2026-12-09'))

    def test_gap_fires_on_in_progress_open(self):
        decisions, _ = self.decide(last={'o': 94.0})
        d = decisions[0]
        self.assertEqual((d['action'], d['reason'], d['exit_px']),
                         ('EXIT', 'STOP-GAP', 94.0))

    def test_stop_touch_fires_on_in_progress_low(self):
        decisions, _ = self.decide(last={'l': 94.0})
        d = decisions[0]
        self.assertEqual((d['action'], d['reason'], d['exit_px']),
                         ('EXIT', 'STOP', 95.0))


class TestShellLevelsCompletedBars(unittest.TestCase):
    def levels(self, bars, now):
        with mock.patch.object(trade, 'bars', lambda s, days=30: bars):
            with io.StringIO() as buf, mock.patch('sys.stdout', buf):
                return analyze.shell_levels('AAA', now=now)

    def test_in_progress_bar_excluded(self):
        # 27 flat bars + an in-progress bar that ran to $120/$130.
        # The shell must price off the last completed close ($100):
        # ATR(14) $20, stop $60, Chandelier $50 — none of the intraday
        # run-up may leak in. entry_date is the buy day, 2026-12-09.
        b = flat_bars('2026-11-12', 27)
        b.append(bar('2026-12-09', o=100.0, h=130.0, l=90.0, c=120.0))
        lv = self.levels(b, MIDDAY_DEC9)
        self.assertEqual(lv['last'], 100.0)
        self.assertEqual(lv['entry'], 100.0)
        self.assertEqual(lv['atr14'], 20.0)
        self.assertEqual(lv['stop'], 60.0)
        self.assertEqual(lv['chandelier'], 50.0)
        self.assertEqual(lv['entry_date'], '2026-12-09')
        self.assertEqual(lv['qty'], 0.5)
        self.assertEqual(lv['notional'], 50.0)

    def test_completed_last_bar_used_after_close(self):
        b = flat_bars('2026-11-12', 27)
        b.append(bar('2026-12-09', o=100.0, h=130.0, l=90.0, c=120.0))
        lv = self.levels(b, AFTER_CLOSE_DEC9)
        self.assertEqual(lv['last'], 120.0)
        self.assertEqual(lv['entry'], 120.0)
        # ATR(14) over the 28 bars: 13 x $20 + one $40 true range.
        self.assertAlmostEqual(lv['atr14'], 300.0 / 14, places=4)
        self.assertAlmostEqual(lv['stop'], 120.0 - 600.0 / 14, places=4)
        self.assertEqual(lv['entry_date'], '2026-12-09')

    def test_too_few_completed_bars(self):
        lv = self.levels(flat_bars('2026-12-05', 5), MIDDAY_DEC9)
        self.assertIsNone(lv)


if __name__ == '__main__':
    unittest.main()
