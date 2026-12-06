"""Loser bench: trade.record_atr_stop().

Two ATR-stop exits in one ISO calendar week bench the symbol until the
next Monday; a single stop does not bench. State is an in-memory
FakeState, so nothing here touches the live state.json.
"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import trade
from helpers import FakeState


class RecordAtrStopTestCase(unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.fake_state = FakeState()
        patches = [
            mock.patch.object(trade, 'load_state', self.fake_state.load),
            mock.patch.object(trade, 'save_state', self.fake_state.save),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_first_stop_not_benched(self):
        # 2026-12-05 is a Saturday in ISO week 2026-W49.
        rec = trade.record_atr_stop('AAA', '2026-12-05')
        self.assertEqual(rec, {'week': '2026-W49', 'stops': 1,
                               'until': None})
        self.assertEqual(self.fake_state.state['bench']['AAA'], rec)

    def test_second_stop_benches_until_monday(self):
        trade.record_atr_stop('AAA', '2026-12-05')
        rec = trade.record_atr_stop('AAA', '2026-12-05')
        self.assertEqual(rec['stops'], 2)
        self.assertEqual(rec['until'], '2026-12-07')

    def test_new_week_resets_count(self):
        trade.record_atr_stop('AAA', '2026-12-05')
        trade.record_atr_stop('AAA', '2026-12-05')
        rec = trade.record_atr_stop('AAA', '2026-12-14')
        self.assertEqual(rec, {'week': '2026-W51', 'stops': 1,
                               'until': None})

    def test_symbols_bench_independently(self):
        trade.record_atr_stop('AAA', '2026-12-05')
        trade.record_atr_stop('AAA', '2026-12-05')
        rec = trade.record_atr_stop('BBB', '2026-12-05')
        self.assertEqual(rec['stops'], 1)
        self.assertIsNone(rec['until'])
        self.assertEqual(
            self.fake_state.state['bench']['AAA']['until'], '2026-12-07')


if __name__ == '__main__':
    unittest.main()
