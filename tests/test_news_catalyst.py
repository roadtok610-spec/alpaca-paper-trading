"""Tests for news_catalyst.py (issue #91): news processing — freshness
scoring, stale-catalyst veto, analyst-action coverage, digest ranking.

Offline: everything here runs on in-memory store items; no network, no
credentials, no ~/TOOLS.md.

Red/green (issue #58 convention): this file was run before
news_catalyst.py existed — it failed at import (ModuleNotFoundError),
which is the red run for a new module. The threshold calibration
(META ~3.5h fresh, SNAP ~26h stale, default 6h) is pinned by
test_threshold_separates_the_two_known_cases below; the walk-forward
join behind the calibration is recorded in DATA.md (no P&L gradient
by age bucket, n=44 exits — the threshold is a process control from
the Dec 4 report's 4-6h band, not a fitted edge).
"""
import datetime
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import news_catalyst  # noqa: E402

NOW = datetime.datetime(2026, 12, 9, 15, 4, 0,
                        tzinfo=datetime.timezone.utc)


def _iso(dt):
    return dt.strftime('%Y-%m-%dT%H:%M:%SZ')


def item(sym, headline, age_h, kind='news', source='reuters'):
    return {
        'id': 'news:%s-%s' % (sym, headline[:8]),
        'kind': kind,
        'headline': headline,
        'summary': '',
        'url': 'https://example.com/x',
        'source': source,
        'published_at': _iso(NOW - datetime.timedelta(hours=age_h)),
        'symbols': [sym],
        'fetched_at': _iso(NOW),
    }


def date_only_item(sym, headline, date, kind='analyst'):
    return {
        'id': 'fmp:%s:%s' % (sym, date),
        'kind': kind,
        'headline': headline,
        'summary': '',
        'url': '',
        'source': 'fmp',
        'published_at': '%sT00:00:00Z' % date,
        'filing_date': date,
        'symbols': [sym],
        'fetched_at': _iso(NOW),
    }


class ClassifierCase(unittest.TestCase):
    def test_wells_fargo_pt_raise_is_analyst_action(self):
        self.assertTrue(news_catalyst.is_analyst_action(
            'Wells Fargo raises Snap price target to $7 from $6',
            'Equal Weight kept; subscription-revenue momentum cited.'))
        self.assertTrue(news_catalyst.is_analyst_action(
            'Wells Fargo raises PT $6→$7 (Equal Weight kept)', ''))

    def test_rating_moves_are_analyst_actions(self):
        self.assertTrue(news_catalyst.is_analyst_action(
            'Morgan Stanley downgrades XYZ to Underweight', ''))
        self.assertTrue(news_catalyst.is_analyst_action(
            'Goldman Sachs initiates coverage on ABC with Buy rating',
            ''))
        self.assertTrue(news_catalyst.is_analyst_action(
            'JPMorgan reiterates Overweight on META', ''))
        self.assertTrue(news_catalyst.is_analyst_action(
            'BofA lifts price target on NVDA to $250', ''))
        # Live case, Dec 9, 2026: the Alpaca feed DOES carry some
        # analyst actions (fiscal.ai) — this one was missed by the
        # first version of the classifier (no 'maintain' pattern, no
        # Guggenheim in the firm list) and caught by the live check.
        self.assertTrue(news_catalyst.is_analyst_action(
            'Guggenheim Maintains Hold Rating on Snap Inc.', ''))
        self.assertTrue(news_catalyst.is_analyst_action(
            'Guggenheim analyst maintains hold rating',
            'a $5.50 price target on Snap Inc. shares.'))

    def test_company_news_is_not_an_analyst_action(self):
        self.assertFalse(news_catalyst.is_analyst_action(
            'Meta Q3 earnings beat, revenue up 22%', ''))
        self.assertFalse(news_catalyst.is_analyst_action(
            'Company raises full-year guidance', ''))
        self.assertFalse(news_catalyst.is_analyst_action(
            'Analyst expects strong holiday sales', ''))
        self.assertFalse(news_catalyst.is_analyst_action('', ''))
        self.assertFalse(news_catalyst.is_analyst_action(
            'Snap jumps 8% after earnings', ''))
        # 'Maintains' without a rating word is company news, not an
        # analyst action.
        self.assertFalse(news_catalyst.is_analyst_action(
            'Company maintains its quarterly dividend', ''))


class VetoCase(unittest.TestCase):
    def test_threshold_separates_the_two_known_cases(self):
        # META ruling: published 2026-12-09T11:32:03Z, read at the
        # 07:04 PT run (15:04 UTC) — ~3.5h old, fresh.
        # SNAP: Wells Fargo note Dec 1, read at the Dec 2 07:04 PT
        # buy — ~26h old (Dec 4 report §0), stale.
        self.assertEqual(news_catalyst.STALE_CATALYST_HOURS, 6)
        status, _ = news_catalyst.veto_status(3.5)
        self.assertEqual(status, 'FRESH')
        status, _ = news_catalyst.veto_status(26.0)
        self.assertEqual(status, 'STALE')

    def test_boundary_is_inclusive(self):
        self.assertEqual(news_catalyst.veto_status(5.9)[0], 'FRESH')
        self.assertEqual(news_catalyst.veto_status(6.0)[0], 'FRESH')
        self.assertEqual(news_catalyst.veto_status(6.1)[0], 'STALE')

    def test_custom_threshold_is_honored(self):
        self.assertEqual(
            news_catalyst.veto_status(5.0, threshold_hours=4)[0],
            'STALE')
        self.assertEqual(
            news_catalyst.veto_status(5.0, threshold_hours=12)[0],
            'FRESH')

    def test_date_only_items_use_the_calendar_rule(self):
        # Same-day date-only catalyst: fresh (age unknowable intraday).
        status, _ = news_catalyst.veto_status(
            None, item_date='2026-12-09', now=NOW)
        self.assertEqual(status, 'FRESH')
        # Yesterday's date-only catalyst: >=15h old at a morning run.
        status, _ = news_catalyst.veto_status(
            None, item_date='2026-12-08', now=NOW)
        self.assertEqual(status, 'STALE')


class FreshestCase(unittest.TestCase):
    def test_newest_item_wins_regardless_of_kind(self):
        items = [
            item('META', 'Old analyst note', 20),
            item('META', 'EU court ruling', 2),
            item('META', 'Older headline', 30),
        ]
        got, age = news_catalyst.freshest_catalyst(items, 'META', NOW)
        self.assertEqual(got['headline'], 'EU court ruling')
        self.assertAlmostEqual(age, 2.0)

    def test_no_items_returns_none(self):
        got, age = news_catalyst.freshest_catalyst([], 'META', NOW)
        self.assertIsNone(got)
        self.assertIsNone(age)

    def test_other_symbols_are_ignored(self):
        items = [item('SNAP', 'Snap headline', 1)]
        got, age = news_catalyst.freshest_catalyst(items, 'META', NOW)
        self.assertIsNone(got)

    def test_date_only_item_returns_no_age(self):
        items = [date_only_item(
            'SNAP', 'Wells Fargo grades SNAP Equal Weight',
            '2026-12-09')]
        got, age = news_catalyst.freshest_catalyst(items, 'SNAP', NOW)
        self.assertEqual(got['headline'],
                         'Wells Fargo grades SNAP Equal Weight')
        self.assertIsNone(age)


class RankCase(unittest.TestCase):
    def test_ranking_fresh_first_then_date_only_stale_none(self):
        items = [
            item('STALE', 'Yesterday headline', 30),
            item('FRESH2', 'Two hours ago', 2),
            item('FRESH1', 'Thirty minutes ago', 0.5),
            date_only_item('DATE', 'Wells Fargo grades DATE Equal Weight',
                           '2026-12-09'),
        ]
        ranked = news_catalyst.rank_symbols(
            items, ['STALE', 'FRESH2', 'FRESH1', 'DATE', 'NONE'], NOW)
        self.assertEqual([r[0] for r in ranked],
                         ['FRESH1', 'FRESH2', 'DATE', 'STALE', 'NONE'])
        self.assertEqual(ranked[0][3], 'FRESH')
        self.assertEqual(ranked[2][3], 'FRESH')  # same-day date-only
        self.assertEqual(ranked[3][3], 'STALE')
        self.assertIsNone(ranked[4][1])  # no catalyst at all


class JournalLineCase(unittest.TestCase):
    def test_line_carries_news_age_hours_and_verdict(self):
        items = [item('META', 'EU court ruling', 2)]
        line = news_catalyst.journal_line('META', items, NOW)
        self.assertIn('news_age_hours=2.0', line)
        self.assertIn('FRESH', line)
        self.assertIn('EU court ruling', line)

    def test_stale_line_says_veto(self):
        items = [item('SNAP', 'Day-old headline', 26)]
        line = news_catalyst.journal_line('SNAP', items, NOW)
        self.assertIn('news_age_hours=26.0', line)
        self.assertIn('STALE', line)
        self.assertIn('VETO', line)

    def test_no_catalyst_line_says_so(self):
        line = news_catalyst.journal_line('META', [], NOW)
        self.assertIn('no catalyst', line.lower())

    def test_fresh_generic_over_stale_analyst_warns(self):
        # Issue #100: a fresh trivial headline must not silently
        # launder a stale analyst catalyst into a FRESH verdict. The
        # verdict still keys on the freshest item of any kind (a fresh
        # earnings/ruling headline is a real catalyst a stale note
        # must not veto), but the journal line names the trap.
        items = [
            item('SNAP', 'Wells Fargo raises Snap price target to $7',
                 26),
            item('SNAP', 'Snap shares edge higher in early trade', 1),
        ]
        line = news_catalyst.journal_line('SNAP', items, NOW)
        self.assertIn('FRESH', line)
        self.assertIn('generic news', line)
        self.assertIn('freshest analyst/filing catalyst is stale',
                      line)
        self.assertIn('Wells Fargo raises Snap price target', line)

    def test_fresh_generic_over_stale_date_only_filing_warns(self):
        items = [
            date_only_item('XYZ', 'XYZ files 8-K', '2026-12-08',
                           kind='filing'),
            item('XYZ', 'XYZ shares edge higher in early trade', 1),
        ]
        line = news_catalyst.journal_line('XYZ', items, NOW)
        self.assertIn('freshest analyst/filing catalyst is stale',
                      line)
        self.assertIn('2026-12-08', line)

    def test_no_warning_when_material_catalyst_is_also_fresh(self):
        items = [
            item('META', 'JPMorgan reiterates Overweight on META', 3),
            item('META', 'EU court ruling', 2),
        ]
        line = news_catalyst.journal_line('META', items, NOW)
        self.assertIn('FRESH', line)
        self.assertNotIn('generic news', line)

    def test_no_warning_when_fresh_item_is_analyst_action(self):
        items = [
            date_only_item('SNAP', 'Old grade', '2026-12-08'),
            item('SNAP', 'Wells Fargo raises Snap price target to $7',
                 1),
        ]
        line = news_catalyst.journal_line('SNAP', items, NOW)
        self.assertIn('FRESH', line)
        self.assertNotIn('generic news', line)

    def test_no_warning_when_fresh_date_only_filing_coexists(self):
        # Issue #139: freshest_catalyst sorts date-only items by
        # midnight UTC, so today's 8-K loses to a 14h-old timestamped
        # analyst item and the NOTE false-positived, claiming the
        # freshest analyst/filing catalyst is stale even though a
        # fresh (same-day) filing exists. Suppress the NOTE when any
        # material item is FRESH.
        items = [
            date_only_item('XYZ', 'XYZ files 8-K', '2026-12-09',
                           kind='filing'),
            item('XYZ', 'Wells Fargo raises XYZ price target', 14),
            item('XYZ', 'XYZ shares edge higher in early trade', 1),
        ]
        line = news_catalyst.journal_line('XYZ', items, NOW)
        self.assertIn('FRESH', line)
        self.assertNotIn('NOTE', line)
        self.assertNotIn('generic news', line)

    def test_date_only_line_names_the_date(self):
        items = [date_only_item(
            'SNAP', 'Wells Fargo grades SNAP Equal Weight',
            '2026-12-09')]
        line = news_catalyst.journal_line('SNAP', items, NOW)
        self.assertIn('2026-12-09', line)
        self.assertIn('date-only', line)


class CliCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = os.path.join(self.tmp.name, 'news_store.json')
        with open(self.store, 'w') as f:
            json.dump({'meta': {}, 'items': {
                'news:m1': item('META', 'EU court ruling', 2),
                'news:s1': item('SNAP', 'Day-old headline', 26),
            }}, f)

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, argv):
        import io
        from contextlib import redirect_stdout
        old = sys.argv
        sys.argv = ['news_catalyst.py'] + argv
        try:
            buf = io.StringIO()
            try:
                with redirect_stdout(buf):
                    news_catalyst.main()
                code = 0
            except SystemExit as e:
                code = e.code
            return code, buf.getvalue()
        finally:
            sys.argv = old

    def test_cli_fresh_exits_zero(self):
        code, out = self.run_cli(['META', '--store', self.store,
                                  '--now', '2026-12-09T15:04:00Z'])
        self.assertEqual(code, 0)
        self.assertIn('news_age_hours=2.0', out)

    def test_cli_stale_exits_one(self):
        code, out = self.run_cli(['SNAP', '--store', self.store,
                                  '--now', '2026-12-09T15:04:00Z'])
        self.assertEqual(code, 1)
        self.assertIn('STALE', out)


if __name__ == '__main__':
    unittest.main()
