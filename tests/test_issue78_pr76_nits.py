#!/usr/bin/env python3
"""Issue #78: follow-up nit from the helper review of PR #76 (issue #54).

The report's "Reading the numbers" section cited BTC/ETH median ATR
~3.1% / ~3.9% of price vs ~1% for equities. Those figures do not
reproduce from the cache. Measured over the sim window
(2024-01-01..2026-12-04) with the driver's own ATR(14) definition
(backtest_walkforward_combined._atr_map, SMA of true range):
BTC/USD median ATR(14)/close 3.49%, ETH/USD 4.91%, and the equity
universe median-of-per-symbol-medians 2.40% (520 symbols). The
report must cite that window/measure and drop the stale figures.

Red/green (repo convention, issue #58): against main this file
fails — the stale medians are still in the report. It passes once
the corrected, sourced figures replace them.

Offline: no network, no orders, no live state. Run from the repo
root: python3 -m unittest discover -s tests -t .
"""
import os
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class VolatilityMediansTestCase(unittest.TestCase):
    @unittest.skipUnless(
        os.path.exists(os.path.join(HERE, 'backtest-issue54-crypto-spread.md')),
        'backtest result artifact moved to Drive (public-repo move 2026-12-20); restore locally to run this check')
    def test_report_cites_reproducible_volatility_medians(self):
        with open(os.path.join(HERE, 'backtest-issue54-crypto-spread.md')) as f:
            text = f.read()
        # The stale, non-reproducing figures are gone.
        self.assertNotIn('median ATR ~3.1% / ~3.9%', text)
        self.assertNotIn('vs ~1% for the equities', text)
        # Corrected figures, with window and measure named.
        self.assertIn('median ATR(14)/close 3.49% (BTC) / 4.91% (ETH)', text)
        self.assertIn('2.40% for the equity universe', text)
        self.assertIn('2024-01-01..2026-12-04', text)


if __name__ == '__main__':
    unittest.main()
