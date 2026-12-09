"""PR #34 review nits, follow-up (issue #35).

1. --cache help text states the non-default cache bypasses the
   manifest/provenance freshness check.
2. The file header comment documents R as position-level while the
   trade log's realized_pnl_usd column is per-leg.
3. The "How to read the verdict" narrative is generated from the run's
   results instead of quoting hard numbers from the Dec 2026 run.

Everything here is offline and synthetic: write_report is called with a
hand-built result whose numbers deliberately differ from the Dec 2026
run, so a hardcoded narrative would fail the assertions. Run from the
repo root with the standard library only:

    python3 -m unittest discover -s tests -t .
"""
import io
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import backtest_walkforward as bw


def _fake_res(with_open=True):
    """A synthetic simulate() result, deliberately unlike Dec 2026.

    Closed: 3 positions, realized -$200.00, win rate 1/3, PF 0.20.
    Open (when with_open): DDD (trimmed once, +$30 banked) and EEE.
    End value $2,100.00 (+5.00%) when open, $1,800.00 (-10.00%) when
    fully realized.
    """
    closed = [
        {'sym': 'AAA', 'entry_date': '2025-01-15',
         'exit_date': '2026-03-02', 'entry': 100.0, 'exit': 120.0,
         'qty0': 2.5, 'realized': 50.0, 'risk': 12.5, 'R': 4.0,
         'reason': 'STOP', 'score': 4},
        {'sym': 'BBB', 'entry_date': '2025-01-15',
         'exit_date': '2026-03-02', 'entry': 100.0, 'exit': 60.0,
         'qty0': 2.5, 'realized': -100.0, 'risk': 12.5, 'R': -8.0,
         'reason': 'STOP', 'score': 4},
        {'sym': 'CCC', 'entry_date': '2025-01-15',
         'exit_date': '2026-03-02', 'entry': 100.0, 'exit': 40.0,
         'qty0': 2.5, 'realized': -150.0, 'risk': 12.5, 'R': -12.0,
         'reason': 'STOP-GAP', 'score': 3},
    ]
    events = [
        ['2025-01-15', 'AAA', 'BUY', 2.5, 100.0, 250.0, 0.0,
         '2025-01-15', 100.0, 4, 0.0],
        ['2025-01-15', 'BBB', 'BUY', 2.5, 100.0, 250.0, 0.0,
         '2025-01-15', 100.0, 4, 0.0],
        ['2025-01-15', 'CCC', 'BUY', 2.5, 100.0, 250.0, 0.0,
         '2025-01-15', 100.0, 3, 0.0],
        ['2026-03-02', 'AAA', 'STOP', 2.5, 120.0, 300.0, 50.0,
         '2025-01-15', 100.0, 4, 4.0],
        ['2026-03-02', 'BBB', 'STOP', 2.5, 60.0, 150.0, -100.0,
         '2025-01-15', 100.0, 4, -8.0],
        ['2026-03-02', 'CCC', 'STOP-GAP', 2.5, 40.0, 100.0, -150.0,
         '2025-01-15', 100.0, 3, -12.0],
    ]
    positions = {}
    last_close = {}
    end_val = 1800.0
    if with_open:
        positions = {
            'DDD': {'qty': 1.25, 'entry': 100.0,
                    'entry_date': '2025-06-02', 'trimmed': True,
                    'realized': 30.0, 'risk': 12.5, 'score': 4},
            'EEE': {'qty': 2.5, 'entry': 50.0,
                    'entry_date': '2025-06-02', 'trimmed': False,
                    'realized': 0.0, 'risk': 12.5, 'score': 3},
        }
        last_close = {'DDD': 306.0, 'EEE': 55.0}
        end_val = 2100.0
        events += [
            ['2025-06-02', 'DDD', 'BUY', 2.5, 100.0, 250.0, 0.0,
             '2025-06-02', 100.0, 4, 0.0],
            ['2025-06-02', 'EEE', 'BUY', 2.5, 50.0, 125.0, 0.0,
             '2025-06-02', 50.0, 3, 0.0],
            ['2025-07-01', 'DDD', 'TRIM', 1.25, 124.0, 155.0, 30.0,
             '2025-06-02', 100.0, 4, 2.4],
        ]
    res = {
        'cash': 1800.0, 'positions': positions, 'closed': closed,
        'events': events,
        'equity_curve': [('2025-01-15', 2000.0),
                         ('2025-06-02', 2000.0),
                         ('2026-03-02', end_val),
                         ('2026-12-04', end_val)],
        'deployed_cost': [250.0, 750.0, 375.0, 375.0],
        'end_val': end_val, 'max_dd': -0.02, 'spy_ret': 0.10,
        'spy_max_dd': -0.05, 'bench_events': 0, 'cand_days': 10,
        'cand_total': 40, 'usable': ['AAA', 'BBB', 'CCC', 'DDD', 'EEE'],
        'stale': [], 'missing': [],
        'spy_dates': ['2025-01-15', '2025-06-02', '2026-03-02',
                      '2026-12-04'],
        'feed': 'iex (default)', 'last_close': last_close,
    }
    cache = {'symbols': {'SPY': [], 'AAA': [], 'BBB': [], 'CCC': [],
                         'DDD': [], 'EEE': []}}
    return res, cache


# Hard numbers / tickers from the Dec 2026 run that the old narrative
# quoted. None of them may appear in a narrative generated from a
# different run's results.
STALE_STRINGS = ('+19.40%', '20 closed positions', '-$145.12', 'LLY',
                 'MCK', 'WRB', 'ORLY', 'CAH', 'TSCO', 'four positions',
                 'two 2026 entries', 'zero trades in all of 2025')


class Issue35TestCase(unittest.TestCase):
    def _report_text(self, with_open):
        res, cache = _fake_res(with_open)
        return self._report_text_res(res, cache)

    def _report_text_res(self, res, cache):
        with tempfile.TemporaryDirectory() as tmp:
            report = os.path.join(tmp, 'report.md')
            tradelog = os.path.join(tmp, 'trades.csv')
            old_report, old_log = bw.REPORT, bw.TRADELOG
            bw.REPORT, bw.TRADELOG = report, tradelog
            try:
                out = io.StringIO()
                old_stdout = sys.stdout
                sys.stdout = out
                try:
                    bw.write_report(res, cache)
                finally:
                    sys.stdout = old_stdout
            finally:
                bw.REPORT, bw.TRADELOG = old_report, old_log
            with open(report) as f:
                return f.read()

    @staticmethod
    def _verdict_section(text):
        start = text.index('## How to read the verdict')
        return text[start:]

    def test_cache_help_mentions_bypass(self):
        script = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            'backtest_walkforward.py')
        proc = subprocess.run(
            [sys.executable, script, '--help'],
            capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0)
        cache_help = proc.stdout[proc.stdout.index('--cache'):]
        self.assertIn('bypass', cache_help.lower())
        self.assertIn('manifest', cache_help.lower())

    def test_r_column_documented_in_header(self):
        doc = bw.__doc__ or ''
        self.assertIn('position-level', doc)
        self.assertIn('per-leg', doc)
        self.assertIn('realized_pnl_usd', doc)

    def test_verdict_narrative_generated_from_results(self):
        section = self._verdict_section(self._report_text(True))
        # Every figure comes from the synthetic run, not Dec 2026.
        for expected in ('+5.00%', '3 closed positions', '$-200.00',
                         '33.3%', 'profit factor 0.20', '-10.00R',
                         '+4.00R', 'DDD, EEE', '1 of them trimmed once',
                         'banking $+30.00', 'zero trades in 2024'):
            self.assertIn(expected, section)
        for stale in STALE_STRINGS:
            self.assertNotIn(stale, section)

    def test_verdict_narrative_fully_realized_branch(self):
        section = self._verdict_section(self._report_text(False))
        self.assertIn('fully realized', section)
        self.assertIn('no positions remain open', section)
        self.assertNotIn('UNREALIZED', section)
        # Issue #57: the old fallback branch contradicted the paragraph
        # it sat in — the headline IS the realized record here, and no
        # capital sits in open positions because none are open.
        self.assertIn('agree', section)
        self.assertIn('lose money by trading', section)
        self.assertNotIn('diverge', section)
        self.assertNotIn('capital sits in open positions', section)
        for stale in STALE_STRINGS:
            self.assertNotIn(stale, section)

    def test_verdict_narrative_fully_realized_positive_branch(self):
        res, cache = _fake_res(False)
        # Flip the closed legs positive: realized +$300.00, end value
        # $2,300.00 (+15.00%) — the positive fully-realized case.
        for c, realized in zip(res['closed'], (50.0, 100.0, 150.0)):
            c['realized'] = realized
            c['R'] = abs(c['R'])
        for e, realized in zip(
                [e for e in res['events']
                 if e[2] in ('STOP', 'STOP-GAP')],
                (50.0, 100.0, 150.0)):
            e[6] = realized
        res['end_val'] = 2300.0
        res['cash'] = 2300.0
        res['equity_curve'] = [(d, 2300.0 if v == 1800.0 else v)
                                for d, v in res['equity_curve']]
        section = self._verdict_section(self._report_text_res(res, cache))
        self.assertIn('fully realized', section)
        self.assertIn('no positions remain open', section)
        self.assertNotIn('UNREALIZED', section)
        self.assertIn('agree', section)
        self.assertIn('make money by trading', section)
        self.assertNotIn('diverge', section)
        self.assertNotIn('capital sits in open positions', section)
        for stale in STALE_STRINGS:
            self.assertNotIn(stale, section)


if __name__ == '__main__':
    unittest.main()
