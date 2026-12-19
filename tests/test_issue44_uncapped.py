#!/usr/bin/env python3
"""Unit tests for the issue #44 max_buys_per_day parameter in
backtest_walkforward_combined.simulate().

Synthetic bars, offline, no network, no orders.

Four symbols score 5, 5, 4, 4 on one decision day, all flat at $100
with a 5-point daily range (ATR 5, stop $10, $20 risk -> 2 shares,
$200 notional each — under the $300 cap, cash ample for all four).
The default cap (2) must buy exactly the top two; cap 4 and
uncapped (None) must buy all four; cap 1 must buy exactly one.
The default behaviour (no parameter passed) is unchanged.

Run: python3 -m unittest tests.test_issue44_uncapped -v
"""
import datetime
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from backtest_issue44_uncapped import (
    TRADE_LOG_NAMES, compute_verdict, render_results, write_report,
    write_trade_logs)
from backtest_walkforward_combined import (
    _atr_map, _chand_map, _ma_map, simulate)

N_BARS = 40
START = datetime.date(2024, 1, 1)
DECISION_IDX = 25  # decision day; buy at the next open
DECISION_DATE = (START + datetime.timedelta(days=DECISION_IDX)).isoformat()


def _dates(n=N_BARS):
    return [(START + datetime.timedelta(days=i)).isoformat()
            for i in range(n)]


def _bar(d, o, h, l, c):
    return [d, o, h, l, c, 1000]


def build_pre():
    """Minimal synthetic pre: flat SPY; four symbols flat at $100 with
    a 5-point range (ATR 5). Scores are set by hand: S5A/S5B score 5,
    S4A/S4B score 4, all with zero 5-day return (flat — no chasing
    flag)."""
    dates = _dates()
    spy_bars = [_bar(d, 100.0, 100.0, 100.0, 100.0) for d in dates]
    syms = {'SPY': spy_bars}
    for s in ('S5A', 'S5B', 'S4A', 'S4B'):
        syms[s] = [_bar(d, 100.0, 102.5, 97.5, 100.0) for d in dates]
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
    scores = {DECISION_DATE: [('S5A', 5, 0.0), ('S5B', 5, 0.0),
                              ('S4A', 4, 0.0), ('S4B', 4, 0.0)]}
    return {'symbols': syms, 'spy_close': spy_close,
            'spy_open': spy_open, 'spy_ma5': spy_ma5,
            'bar_of': bar_of, 'dates_of': dates_of,
            'atr14_map': atr14_map, 'atr22_map': atr22_map,
            'chand_map': chand_map, 'ma20_map': ma20_map,
            'scores_by_date': scores}


def run(**kw):
    pre = build_pre()
    base = {'skip_over_cap': True, 'label': 'test-issue44'}
    base.update(kw)
    res = simulate(pre, '2024-01-01', '2024-02-09', **base)
    return [e[1] for e in res['events'] if e[2] == 'BUY']


def _states_level2_preservation_rule(doc):
    """Proximity pin for the write_report docstring (issue #164
    nit 2): whitespace-normalized, so a rewrap or rephrasing of
    the connective words does not break it, unlike the old exact
    substring. It only checks that the level-2 requirement sits
    next to 'survive regeneration' and that '### Appendix' sits
    next to 'dropped' — a proximity check, not a semantic proof;
    the behaviour asserts in the test are the ground truth.
    Windows are tight enough that a neighbouring mention cannot
    mask removal of the operative one (issue #209 nit 1): the
    immediate 'level-2' sits 27 chars before 'survive
    regeneration' and the earlier 'next level-2 heading' 70, so
    60 admits only the immediate one; the operative 'dropped'
    sits 67 chars after "'### Appendix'" and the
    stale-duplicate sentence's 'dropped' 131, so 100 admits
    only the operative one."""
    flat = ' '.join((doc or '').split())
    i = flat.find('survive regeneration')
    if i == -1:
        return False
    before = flat[max(0, i - 60):i]
    if 'level-2' not in before or "'## '" not in before:
        return False
    j = flat.find("'### Appendix'")
    if j == -1:
        return False
    return 'dropped' in flat[j:j + 100]


class TestMaxBuysPerDay(unittest.TestCase):
    def test_default_cap_buys_top_two(self):
        # No parameter passed: the D1-tested default (2) is unchanged.
        self.assertEqual(sorted(run()), ['S5A', 'S5B'])

    def test_cap_four_buys_all_four(self):
        self.assertEqual(sorted(run(max_buys_per_day=4)),
                         ['S4A', 'S4B', 'S5A', 'S5B'])

    def test_uncapped_buys_all_four(self):
        self.assertEqual(sorted(run(max_buys_per_day=None)),
                         ['S4A', 'S4B', 'S5A', 'S5B'])

    def test_cap_one_buys_exactly_one(self):
        buys = run(max_buys_per_day=1)
        self.assertEqual(len(buys), 1)
        self.assertIn(buys[0], ('S5A', 'S5B'))


class TestVerdictDrawdownBand(unittest.TestCase):
    """The drawdown band in compute_verdict: max_dd is negative, so a
    worse drawdown is a MORE NEGATIVE number and d_dd must be
    capped − uncapped (positive when worse). The original code had it
    backwards (uncapped − capped), so a 13.69pt-worse drawdown read as
    −13.69pts and passed the +3pts band (helper review of PR #45,
    Dec 7). These tests pin the direction."""

    def test_worse_drawdown_fails_the_band(self):
        # V-A numbers from the Dec 7 run: capped −25.07%, uncapped
        # −38.76% — 13.69pts worse, outside the 3pt band.
        s_va = {'realized': 1322.04, 'pf': 1.17, 'max_dd': -0.2507}
        s_unc = {'realized': 1322.04, 'pf': 1.17, 'max_dd': -0.3876}
        adopt, d_real, d_pf, d_dd = compute_verdict(s_va, s_unc)
        self.assertFalse(adopt)
        self.assertAlmostEqual(d_dd, 0.1369, places=4)

    def test_drawdown_within_band_passes(self):
        s_va = {'realized': 1322.04, 'pf': 1.17, 'max_dd': -0.2507}
        s_unc = {'realized': 1322.04, 'pf': 1.17, 'max_dd': -0.2707}
        adopt, d_real, d_pf, d_dd = compute_verdict(s_va, s_unc)
        self.assertTrue(adopt)
        self.assertAlmostEqual(d_dd, 0.02, places=4)


def _fake_rows():
    s = {'end_val': 3000.0, 'realized': 1000.0, 'pf': 1.10,
         'max_dd': -0.25, 'n_buys': 100, 'win_rate': 0.5}
    return [('D1-capped', s), ('V-A-uncapped', s)]


class TestReportWrite(unittest.TestCase):
    """write_report must replace the Results section on a re-run,
    never append a duplicate (helper re-review of PR #45, nit 1:
    the old driver appended, so a re-run left two Results sections
    and the reviewer had to strip one before comparing)."""

    def test_rerun_replaces_results_section(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'report.md')
            with open(path, 'w') as f:
                f.write('# Preamble\n\nSome design text.\n## Results\n\n'
                        'STALE MARKER — old section.\n')
            section = render_results(_fake_rows(), -482.32, -0.06, 0.1369,
                                     'REJECT — keep the cap')
            write_report(path, section)
            write_report(path, section)  # second run: must not duplicate
            with open(path) as f:
                text = f.read()
            self.assertEqual(text.count('## Results'), 1)
            self.assertNotIn('STALE MARKER', text)
            self.assertIn('# Preamble\n\nSome design text.\n', text)
            self.assertIn('**Verdict: REJECT — keep the cap.**', text)
            self.assertIn('realized Δ $-482.32', text)

    def test_appendix_after_results_is_preserved(self):
        # Issue #75 (helper review of PR #72, nit 2): the replace
        # path used to keep only existing[:idx], silently deleting
        # anything after the Results section. An appendix added
        # after Results must survive a re-run byte-for-byte.
        appendix = ('## Appendix\n\nHand-written notes that must '
                    'survive.\n')
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'report.md')
            with open(path, 'w') as f:
                f.write('# Preamble\n\nSome design text.\n## Results\n\n'
                        'STALE MARKER — old section.\n\n' + appendix)
            section = render_results(_fake_rows(), -482.32, -0.06, 0.1369,
                                     'REJECT — keep the cap')
            write_report(path, section)
            write_report(path, section)  # re-run: still preserved
            with open(path) as f:
                text = f.read()
            self.assertEqual(text.count('## Results'), 1)
            self.assertNotIn('STALE MARKER', text)
            self.assertTrue(text.endswith(appendix))
            self.assertIn('# Preamble\n\nSome design text.\n', text)

    def test_stale_duplicate_results_before_appendix_is_dropped(self):
        # A second '## Results' section (the old append bug) is not
        # an appendix: it is dropped, while a real appendix after
        # it is still preserved (issue #75).
        appendix = '## Appendix\n\nKeep me.\n'
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'report.md')
            with open(path, 'w') as f:
                f.write('# Preamble\n\n## Results\n\nOLD ONE.\n\n'
                        '## Results\n\nOLD TWO.\n\n' + appendix)
            write_report(path, render_results(
                _fake_rows(), -482.32, -0.06, 0.1369,
                'REJECT — keep the cap'))
            with open(path) as f:
                text = f.read()
            self.assertEqual(text.count('## Results'), 1)
            self.assertNotIn('OLD ONE', text)
            self.assertNotIn('OLD TWO', text)
            self.assertTrue(text.endswith(appendix))

    def test_stale_duplicate_results_after_appendix_is_dropped(self):
        # Issue #120 (helper review of PR #118): a stale duplicate
        # '## Results' located AFTER a real appendix used to be
        # preserved as part of the tail — two Results sections,
        # stable across re-runs. It is dropped; the appendix is
        # preserved, and a re-run is byte-identical.
        appendix = '## Appendix\n\nKeep me.\n'
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'report.md')
            with open(path, 'w') as f:
                f.write('# Preamble\n\n## Results\n\nOLD ONE.\n\n'
                        + appendix
                        + '\n## Results\n\nOLD TWO.\n')
            section = render_results(
                _fake_rows(), -482.32, -0.06, 0.1369,
                'REJECT — keep the cap')
            write_report(path, section)
            with open(path) as f:
                text = f.read()
            self.assertEqual(text.count('## Results'), 1)
            self.assertNotIn('OLD ONE', text)
            self.assertNotIn('OLD TWO', text)
            self.assertIn(appendix, text)
            write_report(path, section)  # re-run: stable, no regrowth
            with open(path) as f:
                self.assertEqual(f.read(), text)

    def test_stale_duplicate_between_appendices_is_dropped(self):
        # Issue #120: the duplicate can also sit between two real
        # appendix sections; both survive byte-for-byte, in order.
        first = '## Appendix\n\nFirst notes.\n'
        second = '## Notes\n\nSecond notes.\n'
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'report.md')
            with open(path, 'w') as f:
                f.write('# Preamble\n\n## Results\n\nOLD ONE.\n\n'
                        + first
                        + '\n## Results\n\nOLD TWO.\n\n'
                        + second)
            write_report(path, render_results(
                _fake_rows(), -482.32, -0.06, 0.1369,
                'REJECT — keep the cap'))
            with open(path) as f:
                text = f.read()
            self.assertEqual(text.count('## Results'), 1)
            self.assertNotIn('OLD ONE', text)
            self.assertNotIn('OLD TWO', text)
            self.assertIn(first, text)
            self.assertTrue(text.endswith(second))
            self.assertLess(text.index(first), text.index(second))

    def test_appendix_must_be_level2_heading_to_survive(self):
        # Issue #119 (helper review of PR #118): preservation starts
        # at the next level-2 heading after ## Results, so a plain
        # paragraph or a ### Appendix is part of the Results section
        # and is dropped on regeneration. The docstring must say so,
        # and the behaviour must match the documentation.
        self.assertTrue(
            _states_level2_preservation_rule(write_report.__doc__))
        # The pin survives a rewrap but fails if the level-2
        # qualification or the dropped-consequence is removed
        # (issue #164 nit 2).
        rewrapped = write_report.__doc__.replace(' ', '\n')
        self.assertTrue(_states_level2_preservation_rule(rewrapped))
        self.assertFalse(_states_level2_preservation_rule(
            write_report.__doc__.replace('level-2', 'any')))
        self.assertFalse(_states_level2_preservation_rule(
            write_report.__doc__.replace('dropped', 'kept')))
        # Issue #209 nit 1: replace-all mutations mask a
        # local-removal hole. Removing only the operative
        # 'dropped' (the stale-duplicate sentence's 'dropped'
        # remains) or only the immediate 'level-2' before
        # 'survive regeneration' (the 'next level-2 heading'
        # mention remains) must also fail the pin.
        only_operative_dropped_removed = write_report.__doc__.replace(
            'is dropped (issue #119)', 'is kept (issue #119)')
        self.assertNotEqual(only_operative_dropped_removed,
                            write_report.__doc__)
        self.assertIn('dropped', only_operative_dropped_removed)
        self.assertFalse(_states_level2_preservation_rule(
            only_operative_dropped_removed))
        only_immediate_level2_removed = write_report.__doc__.replace(
            "must use a\n    level-2 ('## ')",
            "must use a\n    any ('## ')")
        self.assertNotEqual(only_immediate_level2_removed,
                            write_report.__doc__)
        self.assertIn('level-2', only_immediate_level2_removed)
        self.assertFalse(_states_level2_preservation_rule(
            only_immediate_level2_removed))
        for tail in ('A plain paragraph after Results.\n',
                     '### Appendix\n\nLevel-3 notes.\n'):
            with tempfile.TemporaryDirectory() as d:
                path = os.path.join(d, 'report.md')
                with open(path, 'w') as f:
                    f.write('# Preamble\n\n## Results\n\nOLD.\n\n' + tail)
                write_report(path, render_results(
                    _fake_rows(), -482.32, -0.06, 0.1369,
                    'REJECT — keep the cap'))
                with open(path) as f:
                    text = f.read()
                self.assertEqual(text.count('## Results'), 1)
                # Every line of the tail must be gone, not just
                # its first: 'Level-3 notes.' surviving without
                # its heading would pass a first-line-only check
                # (issue #164 nit 1).
                for line in tail.splitlines():
                    if line.strip():
                        self.assertNotIn(line.strip(), text)

    def test_fenced_results_in_appendix_is_preserved(self):
        # Issue #166 nit 1: a '## Results' line inside a fenced
        # code block in an appendix (quoting an old report) is
        # quoted text, not a stale duplicate section, so the whole
        # appendix survives byte-for-byte and a re-run is stable.
        for fence in ('```', '~~~'):
            appendix = ('## Appendix\n\nQuoted old report:\n\n'
                        + fence + 'markdown\n## Results\n\nQUOTED.\n'
                        + fence + '\n\nAfter the quote.\n')
            with tempfile.TemporaryDirectory() as d:
                path = os.path.join(d, 'report.md')
                with open(path, 'w') as f:
                    f.write('# Preamble\n\n## Results\n\nOLD ONE.\n\n'
                            + appendix)
                section = render_results(
                    _fake_rows(), -482.32, -0.06, 0.1369,
                    'REJECT — keep the cap')
                write_report(path, section)
                with open(path) as f:
                    text = f.read()
                self.assertNotIn('OLD ONE', text)
                self.assertIn(appendix, text)
                write_report(path, section)  # re-run: stable
                with open(path) as f:
                    self.assertEqual(f.read(), text)

    def test_fenced_heading_inside_stale_duplicate_stays_dropped(self):
        # Issue #166 nit 1, converse: a fenced '## Appendix' inside
        # a stale duplicate does not resurrect part of the dropped
        # section as a kept appendix.
        appendix = '## Appendix\n\nKeep me.\n'
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'report.md')
            with open(path, 'w') as f:
                f.write('# Preamble\n\n## Results\n\nOLD ONE.\n\n'
                        + appendix
                        + '\n## Results\n\nOLD TWO.\n\n```\n'
                        '## Appendix\n\nQUOTED ONLY.\n```\n')
            write_report(path, render_results(
                _fake_rows(), -482.32, -0.06, 0.1369,
                'REJECT — keep the cap'))
            with open(path) as f:
                text = f.read()
            self.assertEqual(text.count('## Results'), 1)
            self.assertNotIn('OLD TWO', text)
            self.assertNotIn('QUOTED ONLY', text)
            self.assertIn(appendix, text)

    def test_blank_line_seam_after_dropped_duplicate(self):
        # Issue #166 nit 2: when the appendix before a dropped
        # duplicate has no trailing blank line, the next kept
        # section must not join directly after its last line.
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'report.md')
            with open(path, 'w') as f:
                f.write('# Preamble\n\n## Results\n\nOLD ONE.\n\n'
                        '## Appendix\n\nKeep me.\n'
                        '## Results\n\nOLD TWO.\n\n'
                        '## Notes\n\nSecond notes.\n')
            section = render_results(
                _fake_rows(), -482.32, -0.06, 0.1369,
                'REJECT — keep the cap')
            write_report(path, section)
            with open(path) as f:
                text = f.read()
            self.assertIn('Keep me.\n\n## Notes\n', text)
            self.assertNotIn('OLD TWO', text)
            write_report(path, section)  # re-run: no extra blank
            with open(path) as f:
                self.assertEqual(f.read(), text)

    def _write_and_read(self, initial, section=None):
        # newline='' so boundary characters (lone CR etc.) survive
        # the test's own file I/O byte-for-byte.
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'report.md')
            with open(path, 'w', newline='') as f:
                f.write(initial)
            if section is None:
                section = render_results(
                    _fake_rows(), -482.32, -0.06, 0.1369,
                    'REJECT — keep the cap')
            write_report(path, section)
            with open(path, newline='') as f:
                text = f.read()
            write_report(path, section)  # re-run must be stable
            with open(path, newline='') as f:
                self.assertEqual(f.read(), text)
            return text

    def test_fenced_results_in_preamble_is_preserved(self):
        # Issue #211 nit 1: a fenced '## Results' quote in the
        # preamble (before the real section) is quoted text, not
        # the section start — preamble survives byte-for-byte.
        preamble = ('# Preamble\n\nQuoted old report:\n\n'
                    '```markdown\n## Results\n\nQUOTED.\n```\n\n')
        text = self._write_and_read(
            preamble + '## Results\n\nOLD ONE.\n\n'
            '## Appendix\n\nKeep me.\n')
        self.assertTrue(text.startswith(preamble))
        self.assertNotIn('OLD ONE', text)
        self.assertIn('## Appendix\n\nKeep me.\n', text)
        self.assertEqual(text.count('## Results'), 2)  # quote + new

    def test_closing_fence_rules(self):
        # Issue #211 nit 1: a fence closes only on a marker of the
        # same character, at least as long as the opener, with no
        # info string. Each fake close below leaves the quoted
        # '## Results' inside the fence, so the appendix holding
        # it is preserved whole.
        cases = [
            # mismatched character does not close
            '```\n~~~\n## Results\n\nQUOTED.\n```\n',
            # shorter marker does not close a longer opener
            '````\n```\n## Results\n\nQUOTED.\n````\n',
            # a marker with an info string does not close
            '```\n```markdown\n## Results\n\nQUOTED.\n```\n',
        ]
        for quoted in cases:
            appendix = '## Appendix\n\n' + quoted + '\nAfter.\n'
            text = self._write_and_read(
                '# Preamble\n\n## Results\n\nOLD ONE.\n\n'
                + appendix)
            self.assertIn(appendix, text, quoted)
            self.assertNotIn('OLD ONE', text)

    def test_results_heading_must_match_exactly(self):
        # Issue #211 nit 2: the Results lookup is an exact
        # heading-line match — '## Results extra' and an inline
        # mention are not the Results section (the old substring
        # search treated both as one).
        preamble = ('# Preamble\n\n## Results extra\n\n'
                    'Keep extra.\n\nMention ## Results inline.\n')
        text = self._write_and_read(preamble)
        self.assertTrue(text.startswith(preamble))
        self.assertEqual(text.count('## Results'), 3)
        # After a real Results section, '## Results extra' is a
        # kept appendix section, not a stale duplicate.
        appendix = '## Results extra\n\nKeep extra.\n'
        text = self._write_and_read(
            '# Preamble\n\n## Results\n\nOLD ONE.\n\n' + appendix)
        self.assertIn(appendix, text)
        self.assertNotIn('OLD ONE', text)

    def test_only_newline_is_a_line_boundary(self):
        # Issue #211 nit 4: str.splitlines also breaks on lone CR,
        # VT, FF, NEL, LS and PS. One of those before '## Results'
        # inside a kept section must not turn it into a section
        # boundary that drops the following content.
        for ch in ('\r', '\x0b', '\x0c', '\x85', '\u2028',
                   '\u2029'):
            appendix = ('## Appendix\n\nBefore' + ch
                        + '## Results\n\nAfter the char.\n')
            text = self._write_and_read(
                '# Preamble\n\n## Results\n\nOLD ONE.\n\n'
                + appendix)
            self.assertIn(appendix, text, repr(ch))
            self.assertNotIn('OLD ONE', text)

    def test_unclosed_fence_in_preamble_does_not_grow_results(self):
        # Issue #236: an unclosed fence in the existing report
        # (hand-edited) swallows the appended Results section, so
        # the next run finds no Results heading outside a fence
        # and appends another — 2, 3, 4 sections over re-runs.
        # Decided behaviour: when appending, first close the
        # dangling fence (same character, opener's length) so the
        # appended section is a real section; CommonMark already
        # renders an unclosed fence as closing at EOF, so the
        # preamble's rendering is unchanged. A re-run then finds
        # and replaces that section instead of appending.
        for opener, closer in (('```', '```'), ('~~~python', '~~~'),
                               ('````', '````')):
            preamble = ('# Preamble\n\nQuoted code:\n\n' + opener
                        + '\nQUOTED.\n')
            text = self._write_and_read(preamble)
            self.assertTrue(
                text.startswith(preamble + closer + '\n'), opener)
            self.assertEqual(text.count('## Results'), 1, opener)
            self.assertIn('QUOTED.\n', text)

    def test_unclosed_fence_swallowing_old_results_is_stable(self):
        # Issue #236, the growth case as filed: the only
        # '## Results' in the existing report sits inside an
        # unclosed fence, so it is quoted text, not the section.
        # The first write closes the fence and appends a real
        # section after it; re-runs replace that section, so the
        # count stays at quoted + real instead of growing.
        preamble = ('# Preamble\n\n```markdown\n## Results\n\n'
                    'QUOTED OLD.\n')
        text = self._write_and_read(preamble)
        self.assertTrue(text.startswith(preamble + '```\n'))
        self.assertEqual(text.count('## Results'), 2)
        self.assertIn('QUOTED OLD.\n', text)

    def test_unclosed_fence_without_trailing_newline(self):
        # Issue #236 edge: the dangling fence's last line has no
        # trailing newline; the inserted closer must still land
        # on its own line, not join that line.
        preamble = '# Preamble\n\n```\nQUOTED.'
        text = self._write_and_read(preamble)
        self.assertTrue(text.startswith(preamble + '\n```\n'))
        self.assertEqual(text.count('## Results'), 1)

    def test_unclosed_fence_in_appendix_is_left_alone(self):
        # Issue #236 scope: an unclosed fence in an appendix
        # after a real Results section cannot swallow the new
        # section (it is inserted before the appendix), and the
        # appendix is preserved byte-for-byte — no closer is
        # inserted into hand-written tail content.
        appendix = '## Appendix\n\n```\nQUOTED, never closed.\n'
        text = self._write_and_read(
            '# Preamble\n\n## Results\n\nOLD ONE.\n\n' + appendix)
        self.assertTrue(text.endswith(appendix))
        self.assertNotIn('OLD ONE', text)
        self.assertEqual(text.count('## Results'), 1)

    def test_appends_when_no_results_section(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'report.md')
            with open(path, 'w') as f:
                f.write('# Preamble\n\nSome design text.\n')
            write_report(path, render_results(
                _fake_rows(), -482.32, -0.06, 0.1369,
                'REJECT — keep the cap'))
            with open(path) as f:
                text = f.read()
            self.assertEqual(text.count('## Results'), 1)
            self.assertTrue(text.startswith('# Preamble\n\nSome design text.\n'))


def _fake_events():
    return [('2024-01-02', 'AAA', 'BUY', 2.0, 100.0, 200.0, 0.0,
             '2024-01-02', 100.0, 5, 0.0, False, 200.0),
            ('2024-01-05', 'AAA', 'SELL', 2.0, 105.0, 210.0, 10.0,
             '2024-01-02', 100.0, 5, 0.5, False, 200.0)]


class TestTradeLogWriting(unittest.TestCase):
    """write_trade_logs must ship every log in TRADE_LOG_NAMES —
    one per variant in the results table — including the three D1
    logs that PR #45 omitted (helper re-review of PR #45, nit 2)
    and the V-A-cap4 log omitted until issue #74 (helper review of
    PR #72, nit 1)."""

    def test_all_six_variant_logs_are_in_the_shipped_list(self):
        self.assertEqual(TRADE_LOG_NAMES, (
            'backtest-issue44-d1-capped-trades.csv',
            'backtest-issue44-d1-cap4-trades.csv',
            'backtest-issue44-d1-uncapped-trades.csv',
            'backtest-issue44-va-capped-trades.csv',
            'backtest-issue44-va-cap4-trades.csv',
            'backtest-issue44-va-uncapped-trades.csv',
        ))

    def test_writes_all_six_logs(self):
        with tempfile.TemporaryDirectory() as d:
            events = _fake_events()
            write_trade_logs(d, [(name, events)
                                 for name in TRADE_LOG_NAMES])
            for name in TRADE_LOG_NAMES:
                path = os.path.join(d, name)
                self.assertTrue(os.path.exists(path), name)
                with open(path) as f:
                    lines = f.read().strip().split('\n')
                self.assertEqual(len(lines), 3)  # header + 2 events
                self.assertTrue(lines[0].startswith('date,symbol,action'))
                self.assertIn('AAA', lines[1])
                self.assertIn('SELL', lines[2])


if __name__ == '__main__':
    unittest.main(verbosity=2)
