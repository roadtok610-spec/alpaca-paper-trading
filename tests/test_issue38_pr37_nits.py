"""Issue #38: PR #37 review nits.

1. STRATEGY.md combined-set Chandelier averages misstated the CHAND-only
   figures as the combined set's (verified against a fresh D1 sim run:
   CHAND-only 222 avg -$12.75, -0.64R; CHAND-GAP-only 93 avg -$7.93,
   -0.40R; combined 315 avg -$11.33, -0.57R).
2. analyze.shell() printed a Chandelier level as if it were live.
3. exits_cmd() prunes a legacy `chand` key from position records.

Offline: shell_levels and trade.bars are stubbed, state is FakeState.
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

import analyze
import trade
from helpers import FakeState, flat_bars, stock_position

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

LEVELS = {'symbol': 'AAA', 'last': 100.0, 'entry': 100.0,
          'entry_date': '2026-12-05', 'atr14': 4.0, 'atr22': 4.0,
          'stop': 92.0, 'chandelier': 90.0, 'init_chand': 90.0,
          'qty': 2.5, 'notional': 250.0, 'score': 4}


class StrategyAveragesTestCase(unittest.TestCase):
    def test_combined_set_averages_not_chand_only(self):
        with open(os.path.join(HERE, 'STRATEGY.md')) as f:
            text = f.read()
        # The old parenthetical misattributed the CHAND-only figures
        # (avg -$12.75, ~-1.00R) to the combined 315-exit set.
        self.assertNotIn('(avg -$12.75, ~-1.00R)', text)
        self.assertIn('CHAND-only 222: avg -$12.75, -0.64R', text)
        self.assertIn('CHAND-GAP-only 93: avg -$7.93, -0.40R', text)
        self.assertIn('combined avg -$11.33, -0.57R', text)
        # Headline figures unchanged.
        self.assertIn('315 CHAND/CHAND-GAP exits totalling -$3,568.81',
                      text)
        self.assertIn('only 18 profitable', text)


class ShellPrintoutTestCase(unittest.TestCase):
    def test_no_chandelier_level_in_printout(self):
        with mock.patch.object(analyze, 'shell_levels',
                               lambda symbol, entry=None: dict(LEVELS)):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                analyze.shell('AAA')
        text = out.getvalue()
        self.assertNotIn('chandelier', text.lower())
        self.assertNotIn('init', text.lower())
        # The live levels are still shown.
        self.assertIn('stop $  92.00', text)
        self.assertIn('ATR14 $  4.00', text)


class ExitsPruneTestCase(unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.fake_state = FakeState()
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

    def test_prunes_legacy_chand_key(self):
        # stock_position() carries a legacy `chand` from before the
        # Chandelier exit was removed (issue #30).
        pos = stock_position(entry_date='2026-11-15')
        self.assertIn('chand', pos)
        self.fake_state.state['positions'] = {'AAA': pos}
        self.run_exits()
        pos = self.fake_state.state['positions']['AAA']
        self.assertNotIn('chand', pos)
        self.assertEqual(pos['hold_days'], 15)
        self.assertEqual(self.fake_state.saves, 1)

    def test_no_save_when_nothing_changed(self):
        pos = stock_position(entry_date='2026-11-15', hold_days=15)
        del pos['chand']
        self.fake_state.state['positions'] = {'AAA': pos}
        self.run_exits()
        self.assertEqual(self.fake_state.saves, 0)


if __name__ == '__main__':
    unittest.main()
