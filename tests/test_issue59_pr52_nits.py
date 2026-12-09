"""Issue #59: PR #52 review nit — entry-day positions keep the legacy
`chand` key one extra run.

The prune lived inside the loop over evaluate_exits() updates, and an
entry-day position returns HOLD with no update (entry-day guard), so a
position bought today was only pruned on tomorrow's run. The fix prunes
unconditionally over all positions in exits_cmd().

Offline: trade.bars is stubbed, state is FakeState.
Run from the repo root: python3 -m unittest discover -s tests -t .
"""
import contextlib
import io
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import trade
from helpers import FakeState, flat_bars, stock_position


class EntryDayPruneTestCase(unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.fake_state = FakeState()
        # Flat bars 2026-11-01..2026-11-30; the last bar is complete
        # (today is later), so its date is the touch date and an
        # entry_date of 2026-11-30 is an entry-day position.
        self.bars = flat_bars('2026-11-01', 30)
        patches = [
            mock.patch.object(trade, 'load_state', self.fake_state.load),
            mock.patch.object(trade, 'save_state', self.fake_state.save),
            mock.patch.object(trade, 'bars', lambda sym, n: self.bars),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def run_exits(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            trade.exits_cmd()
        return out.getvalue()

    def test_entry_day_position_pruned_same_run(self):
        pos = stock_position(entry_date='2026-11-30')
        self.assertIn('chand', pos)
        self.fake_state.state['positions'] = {'AAA': pos}
        text = self.run_exits()
        self.assertIn('entry day', text)
        pos = self.fake_state.state['positions']['AAA']
        self.assertNotIn('chand', pos)
        # No update for an entry-day position: hold_days untouched.
        self.assertEqual(pos['hold_days'], 0)
        self.assertEqual(self.fake_state.saves, 1)

    def test_position_with_no_bars_pruned(self):
        # A position with no bars also gets no update, so the old
        # prune-inside-the-update-loop skipped it too.
        pos = stock_position(entry_date='2026-11-15')
        self.fake_state.state['positions'] = {'AAA': pos}
        with mock.patch.object(trade, 'bars', lambda sym, n: []):
            self.run_exits()
        pos = self.fake_state.state['positions']['AAA']
        self.assertNotIn('chand', pos)
        self.assertEqual(self.fake_state.saves, 1)


if __name__ == '__main__':
    unittest.main()
