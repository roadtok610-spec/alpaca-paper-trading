#!/usr/bin/env python3
"""Issue #178 (package A): report conclusions in the #101/#92/#47/
#54 drivers must be gated on, or computed from, their inputs.

Every ungated row for these four files gets a flip test: mutated
inputs must flip or omit the recorded wording, not re-emit it.
Recorded inputs must reproduce the committed reports byte for
byte (full builder equality for #101/#92; helper lines verbatim
in the committed #47/#54 reports, whose drivers need caches this
offline suite does not have). Also the #178 item-2 verdict_for
boundaries not already covered by tests/test_issue101_thincap.py
(boundary-exact -100.00 and -0.10, DEGRADE via the PF leg alone
at band_net=0).

Offline: synthetic fixtures only; no network, no orders.
    python3 -m unittest tests.test_issue178_pkgA -v
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))

import backtest_issue101_thincap as i101
import backtest_issue47 as i47
import backtest_issue54_crypto_spread as i54
import backtest_issue92_expanded as i92

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read(name):
    with open(os.path.join(HERE, name)) as f:
        return f.read()


def summary(end, gross, cost, net, pf, wr, buys, closed, dd):
    return dict(end_val=end, realized=gross, total_cost=cost,
                realized_net=net, pf_net=pf, win_rate=wr,
                n_buys=buys, n_closed=closed, max_dd=dd)


# --- #101 verdict_for boundaries (item 2, missing cases only) ----

class TestVerdictForBoundaries(unittest.TestCase):
    def test_band_net_exactly_minus_100_is_not_degrade(self):
        # DEGRADE needs band_net < -100 (strict); at exactly
        # -100.00 with the PF leg at the HOLD boundary it is MIXED.
        self.assertEqual(i101.verdict_for(-100.00, -0.05), 'MIXED')
        self.assertEqual(i101.verdict_for(-100.00, 0.0), 'MIXED')

    def test_pf_gap_exactly_minus_010_is_not_degrade(self):
        # DEGRADE needs pf_gap < -0.10 (strict); HOLD needs
        # pf_gap >= -0.05, so (0, -0.10) is MIXED, not either.
        self.assertEqual(i101.verdict_for(0.0, -0.10), 'MIXED')
        self.assertEqual(i101.verdict_for(-100.00, -0.10), 'MIXED')

    def test_degrade_via_pf_leg_alone_at_zero_band_net(self):
        self.assertEqual(i101.verdict_for(0.0, -0.11), 'DEGRADE')
        self.assertEqual(i101.verdict_for(-100.00, -0.11), 'DEGRADE')


# --- #101 displacement_line (MUST-GATE) ----------------------------

class TestDisplacementLine178(unittest.TestCase):
    def test_recorded_figures_keep_recorded_reading(self):
        line = i101.displacement_line(700.43, -332.18, -296.13, -36.05)
        self.assertIn('Displacement dominates the headline delta',
                      line)
        self.assertIn('Widening degraded selection', line)
        self.assertIn('losing band trades', line)

    def test_sign_flip_band_up_rest_down(self):
        line = i101.displacement_line(0.0, 10.0, 20.0, -10.0)
        self.assertNotIn('Displacement dominates', line)
        self.assertNotIn('degraded', line)
        self.assertNotIn('losing band trades', line)
        self.assertIn('band trades themselves are the larger '
                      'component', line)
        self.assertIn('made money net', line)

    def test_sign_flip_band_down_rest_up(self):
        line = i101.displacement_line(0.0, -10.0, -20.0, 10.0)
        self.assertNotIn('Displacement dominates', line)
        self.assertNotIn('degraded', line)
        self.assertNotIn('losing band trades', line)
        self.assertIn('rest of the book improved', line)
        self.assertIn('lost money net', line)

    def test_partition_identity_asserted(self):
        with self.assertRaises(AssertionError):
            i101.displacement_line(0.0, 999.0, 20.0, -10.0)


# --- #101 RERUN rows ----------------------------------------------

def i101_fixtures():
    base = {('D1', 'smallcap-model'): summary(
                3250.83, 1237.28, 536.85, 700.43, 1.08, 0.509,
                1169, 1157, -0.237),
            ('V1', 'smallcap-model'): summary(
                2282.06, 280.26, 401.09, -120.83, 0.98, 0.464,
                918, 910, -0.295)}
    exp = {('D1', 'thincap-model'): summary(
               2198.77, 195.58, 527.75, -332.18, 0.96, 0.492,
               1027, 1017, -0.411),
           ('D1', 'stress-25bp'): summary(
               2198.77, 195.58, 654.25, -458.67, 0.94, 0.492,
               1027, 1017, -0.411),
           ('V1', 'thincap-model'): summary(
               2059.61, 78.71, 507.77, -429.06, 0.94, 0.472,
               992, 983, -0.226),
           ('V1', 'stress-25bp'): summary(
               2059.61, 78.71, 624.57, -545.86, 0.93, 0.472,
               992, 983, -0.226)}
    dec = {'band': dict(n=285, gross=-94.40, cost=201.73,
                        net=-296.13, wins=130, gap_loss=-333.91,
                        gap_n=27, gap_share=0.159, tp5_n=123),
           'rest': dict(n=732, gross=289.98, cost=326.02,
                        net=-36.05, wins=370, gap_loss=-1626.77,
                        gap_n=81, gap_share=0.295, tp5_n=360)}
    return base, exp, dec


class TestIssue101Rerun178(unittest.TestCase):
    @unittest.skipUnless(
        os.path.exists(os.path.join(HERE, 'backtest-issue101-thincap-slice.md')),
        'backtest result artifact moved to Drive (public-repo move 2026-12-20); restore locally to run this check')
    def test_recorded_report_byte_identical(self):
        base, exp, dec = i101_fixtures()
        lines = i101.build_report_lines(
            base, exp, dec, 'DEGRADE',
            'band-name trades net $-296.13; expanded D1 pf_net '
            '0.96 vs baseline 1.08 (gap -0.12)')
        self.assertEqual('\n'.join(lines),
                         read('backtest-issue101-thincap-slice.md'))

    def test_universe_line_recomputes(self):
        line = i101.universe_line(universe_n=90, smallcap_n=10,
                                  baseline_symbols=100, thincap_n=5,
                                  expanded_symbols=105)
        self.assertIn('90 names', line)
        self.assertIn('10-name #92 slice (100 symbols)', line)
        self.assertIn('5-name band slice', line)
        self.assertIn('105 symbols', line)
        for stale in ('521', '722', '922'):
            self.assertNotIn(stale, line)

    def test_unrecorded_slice_omits_recorded_measurement(self):
        base, exp, dec = i101_fixtures()
        report = '\n'.join(i101.build_report_lines(
            base, exp, dec, 'DEGRADE', 'why', universe_n=90,
            smallcap_n=10, baseline_symbols=100, thincap_n=5,
            expanded_symbols=105, recorded_measurement=False))
        for stale in ('20.8bp', '422 of 783', '$27.6M-$49.5M',
                      'tested top-200'):
            self.assertNotIn(stale, report)
        self.assertIn('not recorded by this driver', report)

    def test_spread_line_recomputes(self):
        line = i101.spread_measurement_line(
            band_median_bp=40.0, kept_median_bp=35.0,
            smallcap_median_bp=40.0, cs_band_bp=30.0,
            cs_smallcap_bp=30.0)
        self.assertIn('40.0bp full', line)
        self.assertIn('kept top-200 35.0bp', line)
        self.assertIn('thincap half-spread 20bp', line)
        self.assertIn('below the quoted median', line)
        for stale in ('20.8bp', '16.5bp', '~2x', '~3x'):
            self.assertNotIn(stale, line)

    def test_reading_line_flips(self):
        base, exp, dec = i101_fixtures()
        dec['band'].update(gross=500.0, gap_share=0.40)
        exp[('D1', 'thincap-model')].update(n_buys=1300,
                                            max_dd=-0.10)
        line = i101.reading_line(
            base[('D1', 'smallcap-model')],
            exp[('D1', 'thincap-model')],
            exp[('D1', 'stress-25bp')], dec, 'HOLD')
        self.assertIn('make money gross (+$500.00', line)
        self.assertIn('HIGHER than', line)
        self.assertIn('buys rise to 1,300', line)
        self.assertIn('drawdown shallows', line)
        self.assertIn('the slice ships', line)
        for stale in ('lose money gross', 'LOWER', 'no edge',
                      'does not ship', 'buys fall', 'deepens to'):
            self.assertNotIn(stale, line)

    def test_slice_character_recomputes(self):
        line = i101.slice_character_line(
            candidates=20, in_band=10, above=5, failed_floor=3,
            no_bars=2, kept_max_m=9.0, kept_min_m=6.0)
        self.assertIn('10 of 20 candidates', line)
        self.assertIn('cap does not bind', line)
        self.assertIn('$9.0M down to $6.0M/day', line)
        for stale in ('422 of 783', '$49.5M', 'what binds'):
            self.assertNotIn(stale, line)

    def test_control_line_flips(self):
        recorded = i101.control_line(1237.28, 1169)
        self.assertIn('it reproduces exactly', recorded)
        flipped = i101.control_line(0.0, 1)
        self.assertNotIn('it reproduces exactly', flipped)
        self.assertIn('does NOT reproduce exactly', flipped)
        self.assertIn('$+0.00 gross, 1 buys', flipped)

    def test_scope_recomputes(self):
        line = i101.tested_slice_scope(cap=5, adv_min_m=6.0,
                                       adv_max_m=9.0)
        self.assertIn('top 5 band names', line)
        self.assertIn('$6.0M-$9.0M/day', line)
        self.assertNotIn('27.6', line)


# --- #92 DEGRADE why (MUST-GATE) + RERUN rows ---------------------

def i92_fixtures():
    base = {('D1', 'crypto-model'): summary(
                2613.04, 613.91, 251.18, 362.72, 1.05, 0.481,
                1078, 1068, -0.279),
            ('V1', 'crypto-model'): summary(
                1832.05, -167.73, 178.88, -346.61, 0.93, 0.438,
                720, 715, -0.318)}
    exp = {('D1', 'crypto-model'): summary(
               3250.83, 1237.28, 271.18, 966.10, 1.11, 0.509,
               1169, 1157, -0.237),
           ('D1', 'smallcap-model'): summary(
               3250.83, 1237.28, 536.85, 700.43, 1.08, 0.509,
               1169, 1157, -0.237),
           ('V1', 'crypto-model'): summary(
               2282.06, 280.26, 220.94, 59.32, 1.01, 0.464,
               918, 910, -0.295),
           ('V1', 'smallcap-model'): summary(
               2282.06, 280.26, 401.09, -120.83, 0.98, 0.464,
               918, 910, -0.295)}
    dec = {'slice': dict(n=623, gross=757.52, cost=411.80,
                         net=345.72, wins=327, gap_loss=-1113.97,
                         gap_n=71, tp5_n=315),
           'old': dict(n=534, gross=479.76, cost=125.05, net=354.71,
                       wins=262, gap_loss=-1101.06, gap_n=61,
                       tp5_n=258)}
    dec_gross = {'slice': dict(gross=757.52, n=623),
                 'old': dict(gross=479.76, n=534)}
    return base, exp, dec, dec_gross


class TestIssue92DegradeWhy178(unittest.TestCase):
    def test_net_leg_only(self):
        verdict, why = i92.verdict_and_why(-150.0, 0.0, 1.05, 1.05)
        self.assertEqual(verdict, 'DEGRADE')
        self.assertIn('(< -$100)', why)
        self.assertNotIn('is more than 0.10 below', why)

    def test_pf_leg_only(self):
        verdict, why = i92.verdict_and_why(0.0, -0.20, 0.85, 1.05)
        self.assertEqual(verdict, 'DEGRADE')
        self.assertIn('is more than 0.10 below', why)
        self.assertNotIn('(< -$100)', why)

    def test_both_legs_keep_original_wording(self):
        verdict, why = i92.verdict_and_why(-150.0, -0.20, 0.85, 1.05)
        self.assertEqual(verdict, 'DEGRADE')
        self.assertIn('(< -$100) or expanded D1 pf_net 0.85 is '
                      'more than 0.10 below baseline 1.05', why)


class TestIssue92Rerun178(unittest.TestCase):
    @unittest.skipUnless(
        os.path.exists(os.path.join(HERE, 'backtest-issue92-expanded-universe.md')),
        'backtest result artifact moved to Drive (public-repo move 2026-12-20); restore locally to run this check')
    def test_recorded_report_byte_identical(self):
        base, exp, dec, dec_gross = i92_fixtures()
        verdict, why = i92.verdict_and_why(345.72, 0.03, 1.08, 1.05)
        lines = i92.build_report_lines(
            base, exp, dec, dec_gross, verdict, why,
            i92.screen_runtime_bullet())
        self.assertEqual(
            '\n'.join(lines),
            read('backtest-issue92-expanded-universe.md'))

    def test_slice_character_flips(self):
        line = i92.slice_character_line(
            adv_max_m=50.0, adv_min_m=6.0, floor_failed=400,
            passed=577)
        self.assertIn('$50.0M down to $6.0M/day', line)
        self.assertIn('binds materially', line)
        self.assertIn('400 of the 977', line)
        self.assertIn('cannot be called conservative', line)
        for stale in ('barely binds', '$558.6M', 'likely tighter'):
            self.assertNotIn(stale, line)

    def test_slice_character_measured_spread_flips(self):
        line = i92.slice_character_line(
            measured_half_spread_bp=25.0)
        self.assertIn('NOT conservative', line)
        self.assertIn('25bp half', line)
        self.assertNotIn('likely tighter', line)

    def test_bars_bullet_recomputes(self):
        line = i92.bars_bullet(gaps=(), slice_bar_counts=(100, 200, 300))
        self.assertIn('no ratio-near gaps', line)
        self.assertIn('100/200/300', line)
        for stale in ('BILL', '373/776/776', '4 ratio-near'):
            self.assertNotIn(stale, line)

    def test_builder_universe_counts_recompute(self):
        base, exp, dec, dec_gross = i92_fixtures()
        report = '\n'.join(i92.build_report_lines(
            base, exp, dec, dec_gross, 'HOLD', 'why',
            i92.screen_runtime_bullet(), universe_n=90, slice_n=5,
            expanded_symbols=100, expanded_bars=1234,
            recorded_selection=False,
            slice_bar_counts=(100, 200, 300)))
        self.assertIn('90-name universe', report)
        self.assertIn('5-name small/mid-cap slice', report)
        self.assertIn('100 symbols, 1,234 bars', report)
        for stale in ('521-name', '722 symbols', '556,695',
                      '$558.6M', 'BILL', 'deterministic'):
            self.assertNotIn(stale, report)


# --- #47 RERUN rows ------------------------------------------------

class TestIssue47Rerun178(unittest.TestCase):
    @unittest.skipUnless(
        os.path.exists(os.path.join(HERE, 'backtest-issue47-dataset.md')),
        'backtest result artifact moved to Drive (public-repo move 2026-12-20); restore locally to run this check')
    def test_overlap_recorded_and_flipped(self):
        self.assertIn(i47.overlap_clause(),
                      read('backtest-issue47-dataset.md'))
        flipped = i47.overlap_clause(overlap_days=100,
                                     max_raw_diff=0.05,
                                     max_adj_diff=0.05)
        self.assertIn('does NOT pass', flipped)
        self.assertIn('100 overlap days', flipped)
        self.assertNotIn('776', flipped)
        self.assertNotIn('agree to the cent', flipped)

    @unittest.skipUnless(
        os.path.exists(os.path.join(HERE, 'backtest-issue47-dataset.md')),
        'backtest result artifact moved to Drive (public-repo move 2026-12-20); restore locally to run this check')
    def test_exe_seam_checked_against_runs(self):
        empty = (('D1', {'closed': [], 'positions': {}}),
                 ('V-A', {'closed': [], 'positions': {}}))
        self.assertIn(i47.exe_seam_line(empty),
                      read('backtest-issue47-dataset.md'))
        spanning = (('D1', {'closed': [
            {'sym': 'EXE', 'entry_date': '2020-04-01',
             'exit_date': '2020-04-20'}], 'positions': {}}),
                    ('V-A', {'closed': [], 'positions': {}}))
        line = i47.exe_seam_line(spanning)
        self.assertIn('WAS held across the jump', line)
        self.assertIn('IS affected', line)
        self.assertNotIn('No position was held', line)
        self.assertNotIn('P&L is unaffected', line)

    @unittest.skipUnless(
        os.path.exists(os.path.join(HERE, 'backtest-issue47-dataset.md')),
        'backtest result artifact moved to Drive (public-repo move 2026-12-20); restore locally to run this check')
    def test_splits_ge_clause_gated(self):
        ge = [{'symbol': 'GE', 'date': '2021-08-02', 'ratio': 8}]
        self.assertIn(i47.splits_line(ge * 101),
                      read('backtest-issue47-dataset.md'))
        line = i47.splits_line(
            [{'symbol': 'AAA', 'date': '2024-01-02', 'ratio': 2}])
        self.assertIn('1 splits detected', line)
        self.assertNotIn('GE 1:8', line)

    @unittest.skipUnless(
        os.path.exists(os.path.join(HERE, 'backtest-issue47-dataset.md')),
        'backtest result artifact moved to Drive (public-repo move 2026-12-20); restore locally to run this check')
    def test_sqlite_line_gated_on_db_presence(self):
        self.assertIn(i47.sqlite_line(False),
                      read('backtest-issue47-dataset.md'))
        line = i47.sqlite_line(True)
        self.assertIn('exists in the worktree', line)
        self.assertNotIn('has not been built', line)


# --- #54 flagged cross-check + scope RERUN -------------------------

class TestIssue54Rerun178(unittest.TestCase):
    @unittest.skipUnless(
        os.path.exists(os.path.join(HERE, 'backtest-issue54-crypto-spread.md')),
        'backtest result artifact moved to Drive (public-repo move 2026-12-20); restore locally to run this check')
    def test_cross_check_recorded_and_flipped(self):
        self.assertIn(i54.cross_check_line(),
                      read('backtest-issue54-crypto-spread.md'))
        thin = i54.cross_check_line(half_spread_bp=0.5)
        self.assertIn('cannot be called conservative', thin)
        self.assertNotIn('0.5bp half is conservative', thin)
        wide = i54.cross_check_line(bitstamp_bp=4.0)
        self.assertIn('Not all three sit below', wide)
        self.assertNotIn('All three sit below', wide)

    @unittest.skipUnless(
        os.path.exists(os.path.join(HERE, 'backtest-issue54-crypto-spread.md')),
        'backtest result artifact moved to Drive (public-repo move 2026-12-20); restore locally to run this check')
    def test_scope_computed_from_closed(self):
        d1 = [{'kind': 'crypto', 'sym': 'BTC/USD'}] * 40 + \
             [{'kind': 'crypto', 'sym': 'ETH/USD'}] * 40
        va = [{'kind': 'crypto', 'sym': 'BTC/USD'}] * 41 + \
             [{'kind': 'crypto', 'sym': 'ETH/USD'}] * 41
        self.assertIn(i54.scope_line(d1, va),
                      read('backtest-issue54-crypto-spread.md'))
        flipped = i54.scope_line(
            [{'kind': 'crypto', 'sym': 'SOL/USD'}] * 3, [])
        self.assertIn('SOL/USD', flipped)
        self.assertIn('(3 D1 / 0 V-A', flipped)
        self.assertNotIn('only two', flipped)
        self.assertNotIn('80 D1', flipped)

    @unittest.skipUnless(
        os.path.exists(os.path.join(HERE, 'backtest-issue54-crypto-spread.md')),
        'backtest result artifact moved to Drive (public-repo move 2026-12-20); restore locally to run this check')
    def test_source_and_caveat_recompute(self):
        self.assertIn(i54.source_line(),
                      read('backtest-issue54-crypto-spread.md'))
        self.assertIn('~3.0bp half',
                      i54.source_line(aleti_full_bp=6.0,
                                      aleti_pct=0.06))
        self.assertIn(i54.caveat_line(),
                      read('backtest-issue54-crypto-spread.md'))
        self.assertIn('(5bp crypto half)', i54.caveat_line(2.5))


if __name__ == '__main__':
    unittest.main()
