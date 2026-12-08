#!/usr/bin/env python3
"""Unit tests for the issue #31 13612W momentum ranking in
backtest_walkforward_combined (mom13612 + simulate rank_by='mom13612').

Synthetic bars, offline, no network, no orders.

mom13612:
  - Hand-computed weights: mom = 12*r1m + 4*r3m + 2*r6m + 1*r12m.
  - The 1-month return skips the most recent week (Jegadeesh-Titman):
    changing a close inside the skipped week (t-1) must not move mom;
    changing C[t-5] must.
  - Returns None below 253 closes or on a non-positive lookback price.

simulate rank_by='mom13612':
  - Three symbols on one decision day. HI has mom +0.5 and closes
    above its MA200; BELOW has the highest mom (+0.8) but closes
    below its MA200; LO has mom -0.3. The 0-5 scores say the opposite
    (LO 5, BELOW 5, HI 3), so a score-ranked run would buy LO/BELOW.
  - The mom run must buy HI only — BELOW is excluded by the MA200
    rule, LO by the mom > 0 buy bar — and must record mom in the
    buy event. The score run on the same pre must buy LO, not HI,
    proving the ranking was actually replaced.

Run: python3 -m unittest tests.test_issue31_13612w -v
"""
import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from backtest_walkforward_combined import (
    _atr_map, _chand_map, _ma_map, mom13612, simulate)

N_BARS = 40
START = datetime.date(2024, 1, 1)
DECISION_IDX = 25  # decision day; buy at the next open
DECISION_DATE = (START + datetime.timedelta(days=DECISION_IDX)).isoformat()
# Second decision day (idx 26): the day-1 buy executes at this day's
# open, so it is HELD when this day's decisions are made. That is what
# separates pre-filter counting (issue #40) from post-filter counting:
# a held candidate still counts as an evaluation on day 2.
DECISION_IDX2 = 26
DECISION_DATE2 = (START + datetime.timedelta(days=DECISION_IDX2)).isoformat()


def _dates(n=N_BARS):
    return [(START + datetime.timedelta(days=i)).isoformat()
            for i in range(n)]


def _bar(d, o, h, l, c):
    return [d, o, h, l, c, 1000]


def _mom_series():
    """253 closes, all 100 except the five lookback points, so each
    return is known exactly:
      r12m = 100/90 - 1, r6m = 100/95 - 1, r3m = 100/98 - 1,
      r1m = 99/97 - 1 (C[t-5]/C[t-26], skipping the last week)."""
    closes = [100.0] * 253
    closes[0] = 90.0     # C[t-252]
    closes[126] = 95.0   # C[t-126]
    closes[189] = 98.0   # C[t-63]
    closes[226] = 97.0   # C[t-26]
    closes[247] = 99.0   # C[t-5]
    return closes


class TestMom13612(unittest.TestCase):
    def test_hand_computed_weights(self):
        mom = mom13612(_mom_series())
        # 12*(99/97-1) + 4*(100/98-1) + 2*(100/95-1) + (100/90-1)
        #   = 0.24742268 + 0.08163265 + 0.10526316 + 0.11111111
        self.assertAlmostEqual(mom, 0.54542960, places=5)

    def test_flat_series_is_zero(self):
        self.assertAlmostEqual(mom13612([100.0] * 253), 0.0, places=9)

    def test_each_weight_in_isolation(self):
        # One return at a time = +100% (price doubled over that window).
        base = [100.0] * 253
        s = list(base)
        s[0] = 50.0    # r12m = 1.0 -> mom = 1*1.0
        self.assertAlmostEqual(mom13612(s), 1.0, places=9)
        s = list(base)
        s[126] = 50.0  # r6m = 1.0 -> mom = 2*1.0
        self.assertAlmostEqual(mom13612(s), 2.0, places=9)
        s = list(base)
        s[189] = 50.0  # r3m = 1.0 -> mom = 4*1.0
        self.assertAlmostEqual(mom13612(s), 4.0, places=9)
        s = list(base)
        s[226] = 50.0  # r1m = C[t-5]/C[t-26] - 1 = 100/50 - 1 = 1.0
        self.assertAlmostEqual(mom13612(s), 12.0, places=9)

    def test_skip_week_ignores_last_week_closes(self):
        base = _mom_series()
        m0 = mom13612(base)
        # A close inside the skipped week (t-1) must not move mom:
        # r1m ends at C[t-5] and the other returns use C[t] only.
        s = list(base)
        s[251] = 130.0  # C[t-1]
        self.assertAlmostEqual(mom13612(s), m0, places=9)
        # ... but moving C[t-5] itself must move it.
        s = list(base)
        s[247] = 110.0  # C[t-5]: 99 -> 110
        self.assertNotAlmostEqual(mom13612(s), m0, places=6)
        # And the decision close still matters (via r3m/r6m/r12m).
        s = list(base)
        s[252] = 120.0  # C[t]
        self.assertNotAlmostEqual(mom13612(s), m0, places=6)

    def test_too_short_returns_none(self):
        self.assertIsNone(mom13612([100.0] * 252))
        self.assertIsNone(mom13612([100.0] * 100))

    def test_nonpositive_lookback_returns_none(self):
        s = _mom_series()
        s[0] = 0.0
        self.assertIsNone(mom13612(s))
        s = _mom_series()
        s[247] = 0.0
        self.assertIsNone(mom13612(s))


def build_pre():
    """Minimal synthetic pre: flat SPY; HI/BELOW/LO flat at their
    decision closes with a 5-point daily range (ATR 5). The mom and
    MA200 maps are set by hand so the test controls exactly which
    rule each symbol passes or fails."""
    dates = _dates()
    spy_bars = [_bar(d, 100.0, 100.0, 100.0, 100.0) for d in dates]
    closes = {'HI': 130.0, 'BELOW': 110.0, 'LO': 50.0}
    syms = {'SPY': spy_bars}
    for s, c in closes.items():
        syms[s] = [_bar(d, c, c + 2.5, c - 2.5, c) for d in dates]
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
    ma20_map = {s: _ma_map(bars, 20) for s, bars in syms.items()}
    # Scores say the opposite of mom: LO and BELOW score 5, HI 3.
    # Day 2: only LO is scored (5) — it is held by then in score mode
    # (bought day 1), so it must still count: cand_total counts
    # score >= buy bar BEFORE the position filter (issue #40).
    scores = {DECISION_DATE: [('LO', 5, 1.0), ('BELOW', 5, 0.5),
                              ('HI', 3, 0.2)],
              DECISION_DATE2: [('LO', 5, 1.0)]}
    # Day 2: HI still has mom +0.5 and closes above its MA200, but it
    # is held by then in mom mode (bought day 1), so it must still
    # count: cand_total counts qualified candidates BEFORE the
    # position/BANNED filter, and cand_days counts any day with a mom
    # signal at all (issue #40).
    mom_by_date = {DECISION_DATE: [('HI', 0.5, 1.0),
                                   ('BELOW', 0.8, 1.0),
                                   ('LO', -0.3, 1.0)],
                   DECISION_DATE2: [('HI', 0.5, 1.0),
                                    ('LO', -0.3, 1.0)]}
    # HI closes above its MA200; BELOW closes below its MA200.
    ma200_map = {s: {DECISION_DATE: v, DECISION_DATE2: v} for s, v in
                 (('HI', 100.0), ('BELOW', 200.0), ('LO', 40.0))}
    return {'symbols': syms, 'spy_close': spy_close,
            'spy_open': spy_open, 'spy_ma5': spy_ma5,
            'bar_of': bar_of, 'dates_of': dates_of,
            'atr14_map': atr14_map, 'atr22_map': atr22_map,
            'chand_map': chand_map, 'ma20_map': ma20_map,
            'ma200_map': ma200_map, 'scores_by_date': scores,
            'mom_by_date': mom_by_date}


def run(**kw):
    pre = build_pre()
    base = {'skip_over_cap': True, 'label': 'test-issue31'}
    base.update(kw)
    return simulate(pre, '2024-01-01', '2024-02-09', **base)


class TestMomRanking(unittest.TestCase):
    def test_mom_mode_buys_hi_only(self):
        res = run(rank_by='mom13612')
        buys = [e for e in res['events'] if e[2] == 'BUY']
        self.assertEqual([e[1] for e in buys], ['HI'])
        # The buy event records the mom value, not a 0-5 score.
        self.assertAlmostEqual(buys[0][9], 0.5)
        # Sizing is the D1 shell: $20 risk / $10 stop = 2 shares.
        self.assertAlmostEqual(buys[0][3], 2.0)
        self.assertAlmostEqual(buys[0][4], 130.0)  # next open

    def test_mom_mode_excludes_below_ma200_and_negative_mom(self):
        res = run(rank_by='mom13612')
        syms = [e[1] for e in res['events'] if e[2] == 'BUY']
        self.assertNotIn('BELOW', syms)  # highest mom, below MA200
        self.assertNotIn('LO', syms)     # mom < 0

    def test_score_mode_on_same_pre_buys_lo_not_hi(self):
        # Control: the default ranking buys by score, so the same
        # pre must produce a different buy set — the ranking was
        # actually replaced, not relabelled.
        res = run()
        syms = [e[1] for e in res['events'] if e[2] == 'BUY']
        self.assertIn('LO', syms)
        self.assertNotIn('HI', syms)


class TestCandidateCounts(unittest.TestCase):
    """Issue #40: cand_total / cand_days use the same definition in
    both branches — counted BEFORE the position/BANNED filter, on
    every day the branch has candidates to evaluate. The old mom
    branch counted after every filter, so a held candidate vanished
    from both counters."""

    def test_mom_counts_qualified_before_position_filter(self):
        res = run(rank_by='mom13612')
        # Day 1: 1 qualified (HI; BELOW fails MA200, LO fails mom>0).
        # Day 2: HI is held (bought day 1) but still qualified, so it
        # still counts — 1 more. Old code counted 1 total.
        self.assertEqual(res['cand_total'], 2)
        # Day 2 has mom signals (HI, LO) even though nothing new is
        # buyable, so it counts as a candidate day too. Old code: 1.
        self.assertEqual(res['cand_days'], 2)

    def test_score_counts_scored_before_position_filter(self):
        res = run()
        # Day 1: LO 5, BELOW 5, HI 3 — all >= buy bar 3. Day 2: LO 5,
        # held since day 1 but still scored, so still counted.
        self.assertEqual(res['cand_total'], 4)
        self.assertEqual(res['cand_days'], 2)


if __name__ == '__main__':
    unittest.main(verbosity=2)
