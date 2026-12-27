"""Budget / crypto rules in trade.check_budget().

Snapshots are faked at $50/share; state is an in-memory FakeState, so
nothing here touches the network or the live state.json.
"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import trade
from helpers import FakeState


class CheckBudgetTestCase(unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.fake_state = FakeState()
        self.fake_state.state['cash'] = 1987.29
        self.snap_calls = []

        def snapshots(symbols):
            self.snap_calls.append(list(symbols))
            return {s: {'latestTrade': {'p': 50.0}} for s in symbols}

        self._load = mock.patch.object(trade, 'load_state',
                                       self.fake_state.load)
        self._save = mock.patch.object(trade, 'save_state',
                                       self.fake_state.save)
        self._snap = mock.patch.object(trade, 'snapshots', snapshots)
        self._load.start()
        self._save.start()
        self._snap.start()
        self.addCleanup(self._load.stop)
        self.addCleanup(self._save.stop)
        self.addCleanup(self._snap.stop)

    def test_formerly_banned_tsla_nvda_buys_allowed(self):
        # Ben removed the TSLA/NVDA ban Dec 27, 2026: buys pass the
        # budget check like any other name ($50 snapshot, cash covers).
        trade.check_budget('TSLA', 'buy', qty=1)
        trade.check_budget('NVDA', 'buy', qty=1)
        self.assertEqual(self.snap_calls, [['TSLA'], ['NVDA']])

    def test_formerly_banned_sell_allowed(self):
        trade.check_budget('TSLA', 'sell', qty=1)
        self.assertEqual(self.snap_calls, [])

    def test_crypto_qty_refused(self):
        with self.assertRaises(SystemExit):
            trade.check_budget('BTC/USD', 'buy', qty=0.01)

    def test_crypto_notional_bounds(self):
        with self.assertRaises(SystemExit):
            trade.check_budget('BTC/USD', 'buy', notional=49.99)
        with self.assertRaises(SystemExit):
            trade.check_budget('BTC/USD', 'buy', notional=200.01)
        trade.check_budget('BTC/USD', 'buy', notional=50.0)
        trade.check_budget('BTC/USD', 'buy', notional=200.0)
        # Crypto sized by notional needs no snapshot.
        self.assertEqual(self.snap_calls, [])

    def test_crypto_notional_over_budget(self):
        self.fake_state.state['cash'] = 100.0
        with self.assertRaises(SystemExit):
            trade.check_budget('BTC/USD', 'buy', notional=200.0)

    def test_stock_qty_within_budget(self):
        # 10 shares @ $50 = $500, well under $1,987.29 - $150 reserve.
        trade.check_budget('AAA', 'buy', qty=10)
        self.assertEqual(self.snap_calls, [['AAA']])

    def test_stock_qty_over_budget(self):
        # 40 shares @ $50 = $2,000 > $1,987.29 - $150 reserve.
        with self.assertRaises(SystemExit):
            trade.check_budget('AAA', 'buy', qty=40)

    def test_stock_missing_price_refused(self):
        with mock.patch.object(trade, 'snapshots', return_value={}):
            with self.assertRaises(SystemExit):
                trade.check_budget('AAA', 'buy', qty=1)


if __name__ == '__main__':
    unittest.main()
