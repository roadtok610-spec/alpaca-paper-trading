#!/usr/bin/env python3
"""Unit tests for the issue #28 combined variant in
backtest_walkforward_combined.simulate (use_chand=False + stop_atr=3.0).

Synthetic bars, offline, no network, no orders: one symbol ABC flat at
$100 with a 5-point daily range (ATR 5 -> $10 stop at 2x, $15 at 3x),
then a run to $103 with an intraday high spike to $115 (close stays
below +5%, so TP5 never fires) and a fall back to $77:

  D1 (Chandelier on, stop 2x)       -> the spike ratchets the
            Chandelier to ~$98.70, above the $90 stop; the fall exits
            via CHAND on the $99 close.
  no-chand only (stop 2x)           -> no Chandelier; the fall exits
            via STOP-ATR at the $90 stop.
  stop-3x only (Chandelier on)      -> the Chandelier still binds;
            exits via CHAND, as in D1.
  V-AB combined (no Chandelier, stop 3x) -> no Chandelier to bind and
            the stop is $85; the fall exits via STOP-ATR at $85, with
            a smaller position (qty 20/15, notional $133.33 vs $200).

The combined run must be the conjunction of the two knobs, not either
one alone: it must show no CHAND exit AND the wider-stop sizing.

Run: python3 -m unittest tests.test_issue28_combined -v
"""
import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from backtest_walkforward_combined import _atr_map, _chand_map, simulate

N_BARS = 40
START = datetime.date(2024, 1, 1)
DECISION_IDX = 25  # score 5 on this day; buy at the next open


def _dates():
    return [(START + datetime.timedelta(days=i)).isoformat()
            for i in range(N_BARS)]


def _bar(d, o, h, l, c):
    return [d, o, h, l, c, 1000]


def build_pre():
    """Minimal synthetic pre dict: flat SPY, ABC flat at $100 with a
    5-point daily range (ATR 5), then a run with an intraday high spike
    to $115 (close $103) and a fall to $77."""
    dates = _dates()
    spy_bars = [_bar(d, 100.0, 100.0, 100.0, 100.0) for d in dates]
    closes = [100.0] * N_BARS
    # Entry at index 26 open ($100). Run up, spike, then fall back.
    closes[27] = 102.0
    closes[28] = 103.0   # intraday high spike to $115, close +3%
    closes[29] = 102.0
    closes[30] = 99.0
    closes[31] = 96.0
    closes[32] = 93.0
    closes[33] = 91.0
    closes[34] = 88.0
    closes[35] = 86.0
    closes[36] = 83.0
    closes[37] = 81.0
    closes[38] = 79.0
    closes[39] = 77.0
    abc_bars = [_bar(d, closes[i], closes[i] + 2.5, closes[i] - 2.5,
                     closes[i]) for i, d in enumerate(dates)]
    # Intraday spike: high $115 on the $103 close, low unchanged.
    abc_bars[28] = _bar(dates[28], 103.0, 115.0, 100.5, 103.0)
    syms = {'SPY': spy_bars, 'ABC': abc_bars}
    spy_close = {b[0]: b[4] for b in spy_bars}
    spy_open = {b[0]: b[1] for b in spy_bars}
    _closes = [b[4] for b in spy_bars]
    spy_ma5 = {dates[k]: sum(_closes[k - 4:k + 1]) / 5
               for k in range(4, len(spy_bars))}
    bar_of = {s: {b[0]: (b[1], b[2], b[3], b[4]) for b in bars}
              for s, bars in syms.items()}
    dates_of = {s: [b[0] for b in bars] for s, bars in syms.items()}
    atr14_map = {s: _atr_map(bars, 14) for s, bars in syms.items()}
    atr22_map = {s: _atr_map(bars, 22) for s, bars in syms.items()}
    chand_map = {s: _chand_map(bars, atr22_map[s])
                 for s, bars in syms.items()}
    scores = {dates[DECISION_IDX]: [('ABC', 5, 0.10)]}
    return {'symbols': syms, 'spy_close': spy_close,
            'spy_open': spy_open, 'spy_ma5': spy_ma5,
            'bar_of': bar_of, 'dates_of': dates_of,
            'atr14_map': atr14_map, 'atr22_map': atr22_map,
            'chand_map': chand_map, 'scores_by_date': scores}


def run(**kw):
    pre = build_pre()
    base = {'skip_over_cap': True, 'label': 'test-issue28'}
    base.update(kw)
    return simulate(pre, '2024-01-01', '2024-02-09', **base)


class TestCombinedVariant(unittest.TestCase):
    def test_d1_exits_via_chandelier(self):
        res = run()
        self.assertEqual(len(res['closed']), 1)
        c = res['closed'][0]
        self.assertEqual(c['reason'], 'CHAND')
        # Exit at the ratcheted Chandelier (~$98.70), above the $90 stop.
        self.assertGreater(c['exit'], 90.0)
        self.assertLess(c['exit'], 100.0)
        self.assertAlmostEqual(c['qty0'], 2.0)  # $20 risk / $10 stop

    def test_no_chand_only_exits_at_2x_stop(self):
        res = run(use_chand=False)
        self.assertEqual(len(res['closed']), 1)
        c = res['closed'][0]
        self.assertEqual(c['reason'], 'STOP-ATR')
        self.assertAlmostEqual(c['exit'], 90.0)  # 2xATR stop, unchanged
        self.assertAlmostEqual(c['qty0'], 2.0)

    def test_stop3x_only_still_exits_via_chandelier(self):
        # The wider stop alone does not remove the Chandelier: it
        # becomes the binding exit, as issue #8's V-B showed.
        res = run(stop_atr=3.0)
        self.assertEqual(len(res['closed']), 1)
        c = res['closed'][0]
        self.assertEqual(c['reason'], 'CHAND')
        self.assertGreater(c['exit'], 90.0)

    def test_combined_exits_at_wider_stop_with_smaller_position(self):
        res = run(use_chand=False, stop_atr=3.0)
        self.assertEqual(len(res['closed']), 1)
        c = res['closed'][0]
        self.assertEqual(c['reason'], 'STOP-ATR')
        self.assertAlmostEqual(c['exit'], 85.0)  # 3xATR stop: $100 - $15
        # Same $20 risk re-scaled: qty 20/15, notional $133.33 < $200.
        self.assertAlmostEqual(c['qty0'], 20.0 / 15.0)
        buys = [e for e in res['events'] if e[2] == 'BUY']
        self.assertEqual(len(buys), 1)
        self.assertAlmostEqual(buys[0][12], 100.0 * 20.0 / 15.0)
        # No Chandelier exit anywhere in the combined run.
        self.assertEqual([e for e in res['events']
                          if e[2] in ('CHAND', 'CHAND-GAP')], [])


if __name__ == '__main__':
    unittest.main(verbosity=2)
