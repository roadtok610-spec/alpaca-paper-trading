#!/usr/bin/env python3
"""Issue #141 items 1, 2, 4: the #101 thincap report record.

Item 3 (CostModel.with_multiplier thincap scaling) was split to
#143 and is deliberately not touched here.

Covers: displacement_line arithmetic on the recorded #101 figures,
build_report_lines emitting the quoted pre-registered rule, the
tested-slice scope caveat, and the displacement line from synthetic
summaries (so a driver re-run cannot silently drop them), and the
committed report carrying the same three additions.

    python3 tests/test_issue141_thincap_record.py
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
import backtest_issue101_thincap as driver

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _summary(net):
    return dict(end_val=2000.0 + net, realized=net, total_cost=0.0,
                realized_net=net, pf_net=1.0, win_rate=0.5,
                n_buys=10, n_closed=9, max_dd=-0.1)


def _dec(band_net, rest_net):
    row = dict(n=1, gross=0.0, cost=0.0, wins=0, gap_loss=0.0,
               gap_n=0, gap_share=0.0, tp5_n=0)
    return {'band': dict(row, net=band_net),
            'rest': dict(row, net=rest_net)}


class DisplacementLineTest(unittest.TestCase):
    def test_recorded_101_figures(self):
        # Baseline D1 net +700.43, expanded -332.18, band -296.13,
        # rest -36.05 (backtest-issue101-thincap-slice.md tables).
        line = driver.displacement_line(700.43, -332.18,
                                        -296.13, -36.05)
        self.assertIn('$-1,032.61', line)   # expanded - baseline
        self.assertIn('$-296.13', line)      # band trades
        self.assertIn('$-736.48', line)      # rest: -36.05 - 700.43
        self.assertIn('$+700.43', line)
        self.assertIn('$-36.05', line)

    def test_partition_identity(self):
        # band + rest = expanded, so the two components named in
        # the line must sum to the headline delta for any inputs.
        line = driver.displacement_line(100.0, 40.0, -25.0, 65.0)
        self.assertIn('$-60.00', line)       # delta
        self.assertIn('$-25.00', line)       # band
        self.assertIn('$-35.00', line)       # rest delta 65 - 100


class BuildReportLinesTest(unittest.TestCase):
    def _report(self):
        base = {('D1', 'smallcap-model'): _summary(700.43),
                ('V1', 'smallcap-model'): _summary(-120.83)}
        exp = {('D1', 'thincap-model'): _summary(-332.18),
               ('D1', 'stress-25bp'): _summary(-458.67),
               ('V1', 'thincap-model'): _summary(-429.06),
               ('V1', 'stress-25bp'): _summary(-545.86)}
        lines = driver.build_report_lines(
            base, exp, _dec(-296.13, -36.05), 'DEGRADE',
            'band-name trades net $-296.13')
        return '\n'.join(lines)

    def test_quotes_pre_registered_rule_with_thresholds(self):
        report = self._report()
        self.assertIn(driver.PRE_REGISTERED_RULE, report)
        # Thresholds in the quoted rule match verdict_for.
        self.assertEqual(driver.verdict_for(0.0, -0.05), 'HOLD')
        self.assertEqual(driver.verdict_for(-100.01, 0.0), 'DEGRADE')
        self.assertIn('- 0.05', driver.PRE_REGISTERED_RULE)
        self.assertIn('- 0.10', driver.PRE_REGISTERED_RULE)
        self.assertIn('< -$100', driver.PRE_REGISTERED_RULE)

    def test_scope_names_untested_tail_as_inference(self):
        report = self._report()
        self.assertIn(driver.TESTED_SLICE_SCOPE, report)
        self.assertIn('$27.6M-$49.5M/day', driver.TESTED_SLICE_SCOPE)
        self.assertIn('inference, not measurement',
                      driver.TESTED_SLICE_SCOPE)
        self.assertIn('tested top-200 at $27.6–49.5M/day', report)

    def test_displacement_line_from_summaries(self):
        report = self._report()
        self.assertIn(driver.displacement_line(
            700.43, -332.18, -296.13, -36.05), report)


class CommittedReportTest(unittest.TestCase):
    @unittest.skipUnless(
        os.path.exists(os.path.join(HERE, 'backtest-issue101-thincap-slice.md')),
        'backtest result artifact moved to Drive (public-repo move 2026-12-20); restore locally to run this check')
    def test_committed_report_carries_the_three_additions(self):
        with open(os.path.join(
                HERE, 'backtest-issue101-thincap-slice.md')) as f:
            report = f.read()
        self.assertIn(driver.PRE_REGISTERED_RULE, report)
        self.assertIn(driver.TESTED_SLICE_SCOPE, report)
        self.assertIn(driver.displacement_line(
            700.43, -332.18, -296.13, -36.05), report)


if __name__ == '__main__':
    unittest.main()
