#!/usr/bin/env python3
"""Issue #122: follow-up nit from the helper review of PR #121.

The volatility medians cited in backtest-issue54-crypto-spread.md
(BTC 3.49% / ETH 4.91% / equities 2.40%) reproduce only when
backtest_walkforward_combined._atr_map runs over the full cache
(bars from 2023-11-01) and the result is then filtered to the
2024-01-01..2026-12-04 window. Truncating the bars to the window
first shifts the medians at the second decimal (BTC 3.47% /
ETH 4.90% / equities 2.41%). The report must state the pre-window
warmup so the citation is self-contained.

Red/green (repo convention, issue #58): against main this file
fails — the report does not mention the warmup. It passes once
the warmup clause is added next to the medians.

Offline: no network, no orders, no live state. Run from the repo
root: python3 -m unittest discover -s tests -t .
"""
import os
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class AtrWarmupNoteTestCase(unittest.TestCase):
    def test_report_states_atr_warmup(self):
        with open(os.path.join(HERE, 'backtest-issue54-crypto-spread.md')) as f:
            text = ' '.join(f.read().split())
        # The medians the warmup note belongs to are still cited.
        self.assertIn('median ATR(14)/close 3.49% (BTC) / 4.91% (ETH)', text)
        # Warmup stated: full-cache ATR, pre-window bars, cache start.
        self.assertIn('warmed up on pre-window cache bars', text)
        self.assertIn('2023-11-01', text)


if __name__ == '__main__':
    unittest.main()
