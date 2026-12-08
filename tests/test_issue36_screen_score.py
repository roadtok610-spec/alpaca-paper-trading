"""Buy-time score must equal the screen score (issue #36).

The screen used to score the last 25 bars as returned, including the
in-progress bar, while buy-shell records the score from shell_levels,
which scores the last 25 COMPLETED bars (issue #6). On Dec 7, 2026 the
screen scored BIIB 4 on the strength of the in-progress Monday bar
while buy-shell recorded 2 from completed bars, so the decision score
and the recorded score disagreed. The fix: one score definition — the
screen (and analyze.py) score the last 25 completed bars, the same
window the shell uses, so the recorded score is the decision score.

The fixture reproduces the BIIB divergence in miniature: 25 flat
completed bars (score 0) plus an in-progress bar that ran up $100 ->
$112 on 3x volume, which lifts the last-25-including-live score to 4.
`now` is pinned in every test so the in-progress decision is
deterministic: mid-day runs see the last bar as in-progress, after-close
runs see it as complete.

Offline: no network, no orders, no live state.json. trade.bars,
trade.check_budget and trade.place_order are stubbed for the shell and
buy tests; state is an in-memory FakeState. Run from the repo root:

    python3 -m unittest discover -s tests -t .
    python3 tests/test_issue36_screen_score.py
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
import screen
import trade
from analyze import score_bars, score_symbol_bars
from helpers import FakeState

# Mid-day on 2026-12-09 (10:00 ET, market open): a bar dated 2026-12-09
# is in-progress. After the close (17:00 ET) the same bar is complete.
MIDDAY_DEC9 = datetime.datetime(2026, 12, 9, 15, 0,
                                tzinfo=datetime.timezone.utc)
AFTER_CLOSE_DEC9 = datetime.datetime(2026, 12, 9, 22, 0,
                                     tzinfo=datetime.timezone.utc)
LATE_DEC9 = datetime.datetime(2026, 12, 9, 23, 30,
                              tzinfo=datetime.timezone.utc)
AFTER_MIDNIGHT_DEC10 = datetime.datetime(2026, 12, 10, 0, 30,
                                         tzinfo=datetime.timezone.utc)


def bar(date, o=100.0, h=104.0, l=96.0, c=100.0, v=1000):
    """One daily bar dict, as returned by trade.bars()."""
    return {'t': date + 'T00:00:00Z', 'o': o, 'h': h, 'l': l, 'c': c,
            'v': v}


def date_range(start, n):
    d0 = datetime.date.fromisoformat(start)
    return [(d0 + datetime.timedelta(days=i)).isoformat()
            for i in range(n)]


def divergence_bars(symbol='AAA'):
    """25 flat completed bars + one in-progress bar that ran up.

    Completed window scores 0 (flat $100 closes, RSI 100, no
    components hit); the last 25 bars including the live bar score 4
    (last > MA5, MA5 > MA20, 5d +12%, vol 3.0x — range 72.7% stays
    under the 80% CHASING cap). ATR(14) on the completed bars is $8,
    so the shell sizes qty 1.25 / notional $125, inside $100-$300.
    """
    dates = date_range('2026-11-14', 26)
    bars = [bar(d) for d in dates[:25]]
    bars.append(bar(dates[25], o=100.0, h=118.0, l=106.0, c=112.0,
                    v=3000))
    return bars


class TestScreenScoreCompletedBars(unittest.TestCase):
    def test_screen_ignores_in_progress_bar(self):
        # The pre-fix screen window (last 25 bars including the live
        # one) scores 4; the screen must score the completed window: 0.
        bars = divergence_bars()
        self.assertEqual(score_bars(bars[-25:])['score'], 4)
        sc = score_symbol_bars(bars, 'AAA', MIDDAY_DEC9)
        self.assertEqual(sc['score'], 0)

    def test_screen_score_matches_shell_score(self):
        # Same fixture, same `now`: the screen's score and the shell's
        # score are the same number by construction.
        bars = divergence_bars()
        with mock.patch.object(trade, 'bars',
                               lambda s, days=30: bars):
            with io.StringIO() as buf, mock.patch('sys.stdout', buf):
                lv = analyze.shell_levels('AAA', now=MIDDAY_DEC9)
        sc = score_symbol_bars(bars, 'AAA', MIDDAY_DEC9)
        self.assertEqual(lv['score'], sc['score'])
        self.assertEqual(lv['score'], 0)
        self.assertEqual(lv['atr14'], 8.0)
        self.assertEqual(lv['notional'], 125.0)

    def test_score_follows_completed_window_after_close(self):
        # The run-up is not discarded, it waits for the close: once the
        # Dec 9 bar completes, the screen scores it — 4.
        bars = divergence_bars()
        sc = score_symbol_bars(bars, 'AAA', AFTER_CLOSE_DEC9)
        self.assertEqual(sc['score'], 4)

    def test_crypto_scores_completed_bars(self):
        # Crypto daily bars roll at 00:00 UTC: the Dec 9 bar is
        # in-progress at 23:30 UTC and complete after midnight.
        bars = divergence_bars('BTC/USD')
        sc = score_symbol_bars(bars, 'BTC/USD', LATE_DEC9)
        self.assertEqual(sc['score'], 0)
        sc = score_symbol_bars(bars, 'BTC/USD', AFTER_MIDNIGHT_DEC10)
        self.assertEqual(sc['score'], 4)

    def test_analyze_prints_completed_bar_score(self):
        bars = divergence_bars()
        with mock.patch.object(trade, 'bars',
                               lambda s, days=26: bars):
            with io.StringIO() as buf, mock.patch('sys.stdout', buf):
                analyze.analyze('AAA', now=MIDDAY_DEC9)
                midday = buf.getvalue()
            with io.StringIO() as buf, mock.patch('sys.stdout', buf):
                analyze.analyze('AAA', now=AFTER_CLOSE_DEC9)
                after_close = buf.getvalue()
        self.assertIn('score 0/5', midday)
        self.assertIn('score 4/5', after_close)


class TestSimulatedBuyRecordsScreenScore(unittest.TestCase):
    """The issue's acceptance test: a simulated buy records the screen's
    score. The fixture is engineered for the score divergence, not as a
    realistic buy candidate — buy_shell enforces sizing, not the score.
    """

    def setUp(self):
        super().setUp()
        self.fake_state = FakeState()
        self.bars = divergence_bars()
        self.place_calls = []

        def fake_place(symbol, side, qty=None, notional=None,
                       limit_price=None, tif='day', shell=None):
            self.place_calls.append((symbol, side, qty))
            trade._book_fill(self.fake_state.state, symbol, side, qty,
                             100.0, shell)
            return {'id': 'ord-test', 'status': 'filled',
                    'filled_qty': qty, 'filled_avg_price': 100.0,
                    'virtual_cash': self.fake_state.state['cash']}

        patches = [
            mock.patch.object(trade, 'load_state', self.fake_state.load),
            mock.patch.object(trade, 'save_state', self.fake_state.save),
            mock.patch.object(trade, 'bars',
                              lambda s, days=30: self.bars),
            mock.patch.object(trade, 'check_budget',
                              lambda *a, **k: None),
            mock.patch.object(trade, 'place_order', fake_place),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_recorded_score_equals_screen_score(self):
        screen_score = score_symbol_bars(self.bars, 'AAA', MIDDAY_DEC9)
        self.assertEqual(screen_score['score'], 0)
        with contextlib.redirect_stdout(io.StringIO()):
            res = trade.buy_shell('AAA', now=MIDDAY_DEC9)
        pos = self.fake_state.state['positions']['AAA']
        self.assertEqual(res['status'], 'filled')
        self.assertEqual(pos['score'], screen_score['score'])
        self.assertEqual(res['shell']['score'], screen_score['score'])
        # The rest of the shell still prices off completed bars.
        self.assertEqual(pos['entry'], 100.0)
        self.assertEqual(pos['entry_date'], '2026-12-09')
        self.assertEqual(pos['stop'], 84.0)
        self.assertEqual(pos['qty'], 1.25)
        self.assertEqual(self.fake_state.state['buys_today'],
                         {'date': '2026-12-09', 'count': 1})


if __name__ == '__main__':
    unittest.main()
