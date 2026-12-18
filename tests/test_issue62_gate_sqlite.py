"""Issue #62: the release gate must test the SQLite data path.

The harness takes the SQLite path whenever bars.db (built Dec 8, 2026:
522 symbols, 402,514 rows) sits next to the adjusted JSON — true of any
checkout where the DB has been built, including the live dir, though no
live component reads bars.db (trade.py fetches live bars from the Alpaca
API; screen.py/analyze.py do not reference SQLite). The release
procedure's worktree copy list named only the JSON caches, so the
regression gate exercised the JSON path the harness never takes in
practice. The fix is a procedure change (RELEASES.md copy list), and
these tests guard both halves of it:

1. The doc half: RELEASES.md's copy list names bars.db, with the
   rationale that the gate must exercise the SQLite path.
2. The mechanism half: copying bars.db next to the adjusted JSON is
   actually what switches the gate driver to SQLite — load_cache()
   returns 'sqlite' and precompute() is identical to the JSON path.

Red/green scope (issue #113, PR #109 review nit; guard
strengthened in issue #160): only 2 of the 5 tests PR #109 added
fail without its RELEASES.md copy-list change, and they are the
red/green pair test_copy_list_names_bars_db and
test_copy_list_states_the_sqlite_path_rationale — the two doc tests
naming bars.db and its rationale. The other three pass on pre-#109
main — test_copy_list_still_names_the_json_caches,
test_bars_db_next_to_json_switches_load_to_sqlite and
test_sqlite_path_precompute_matches_json_path — because the
mechanism predates that PR: the JSON caches were already in the
copy list, and load_cache()'s sqlite preference / no-copy json
fallback is pinned by the pre-existing test_issue46_sqlite.py
(test_load_cache_prefers_sqlite_then_falls_back_to_json), not by
this file. Read "5 new tests" as 2 red/green doc guards plus 3
tests that already passed pre-change, not 5 red/green tests. The
file has since grown past those five (issue #157's wording tests),
so the counts above scope to PR #109's five, not the file's
current total.

Offline and synthetic throughout: a tiny 3-symbol cache is built in a
temp dir, so no test touches the real 22 MB cache or any live state.
Run from the repo root: python3 -m unittest discover -s tests -t .

Issue #157 (PR #155 review nit): the doc half used to pin the exact
phrases 'harness takes the SQLite path' / 'No live component reads'
and block only the exact old wording 'live bot runs on'. That fails a
synonymous reword/rewrap and passes a variant of the old claim (e.g.
'live bot is on SQLite'). The guard below is concept-level instead:
within a clause it looks for the actor (harness/driver/gate, or a
live component), the store (SQLite/bars.db) and a use-verb, with
negation deciding the live half. It is a regex concept guard, not
NLP: the synthetic variants in DocGuardWordingTestCase are the
rewordings/evasion forms it is pinned to handle, and a sufficiently
indirect paraphrase (pronouns, cross-sentence claims) can still slip
past it — the mechanism half above is what actually proves the path.
"""
import json
import os
import re
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from sqlite_cache import build_db, load_cache
import backtest_walkforward_combined as bw

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _tiny_cache():
    """3 symbols x 30 bars — enough for precompute() (>= 21 bars)."""
    import datetime
    d0 = datetime.date(2024, 1, 2)
    symbols = {}
    for sym, base, step in (('SPY', 400.0, 0.21), ('AAPL', 180.0, 0.53),
                            ('MSFT', 350.0, 0.44)):
        bars = []
        for k in range(30):
            d = (d0 + datetime.timedelta(days=k)).isoformat()
            c = base + step * k
            bars.append([d, round(c - 0.4, 4), round(c + 0.6, 4),
                         round(c - 0.9, 4), round(c, 4), 1000 + 10 * k])
        symbols[sym] = bars
    return {'feed': 'iex (default) + split-adjusted',
            'fetched_at': '2026-12-05T02:56:26.544302+00:00',
            'symbols': symbols, 'splits_adjusted': []}


def _copy_list_paragraph():
    with open(os.path.join(HERE, 'RELEASES.md')) as f:
        text = f.read()
    # The paragraph is line-wrapped in the file; collapse whitespace
    # so the markers match regardless of wrapping.
    flat = ' '.join(text.split())
    start = flat.index('Copy the caches into the worktree first')
    end = flat.index('Delete the worktree when done.', start)
    return flat[start:end]


# --- Issue #157: concept-level doc guard (see module docstring) ---

_STORE = r'(?:sqlite|bars\.db)'
_USE_VERB = (r'(?:takes?|uses?|using|reads?|reading|loads?|loading|'
             r'opens?|opening|exercises?|exercising|runs? on|'
             r'is on|depends? on|touches?|access(?:es)?|'
             r'(?:is )?(?:backed|powered) by|comes? from|sourced from)')
_NEGATION = r"(?:no|not|never|nothing|none|doesn't|does not|don't|isn't|is not)"


def _sentences(text):
    """Lowercased, backtick-free, whitespace-collapsed sentences."""
    flat = ' '.join(text.replace('`', ' ').replace('’', "'").split())
    return [s.strip().lower()
            for s in re.split(r'(?<=[.!?])\s+', flat) if s.strip()]


def _clauses(text):
    for s in _sentences(text):
        for part in re.split(r';|,?\s+but\s+|\s+—\s+|\s+–\s+', s):
            # 'and' also separates clauses (issue #199 nit 1:
            # 'No live component reads bars.db and trade.py uses
            # SQLite' must not let the negated half mask the
            # claim), but only when the left side is already a
            # complete store/verb clause — splitting a compound
            # subject ('the live bot and harness use SQLite')
            # would sever actor from verb.
            start = 0
            for m in re.finditer(r',?\s+and\s+', part):
                left = part[start:m.start()]
                if (re.search(r'\b' + _STORE + r'\b', left)
                        or re.search(r'\b' + _USE_VERB + r'\b', left)):
                    yield left
                    start = m.end()
            yield part[start:]


def _states_harness_sqlite_path(text):
    """True if a clause ties the harness/driver/gate to SQLite use.

    Actor + store + use-verb (or 'sqlite path/route') in one clause,
    in either order, so a synonymous reword still counts. A negated
    clause ('the harness does not use SQLite') does not count.
    """
    actor = r'(?:harness|combined driver|gate driver|driver|gate)'
    for s in _clauses(text):
        if not re.search(r'\b' + actor + r'\b', s):
            continue
        if not re.search(r'\b' + _STORE + r'\b', s):
            continue
        # Negation binds to the store it negates (issue #199
        # nit 3): 'the harness never uses JSON, it uses SQLite'
        # negates JSON, not SQLite, so the negated verb must
        # reach the store within a few words and without crossing
        # a comma or another store name.
        if re.search(r'\b' + _NEGATION + r'\b\s+(?:\w+ly\s+)?'
                     r'(?:' + _USE_VERB + r')\b'
                     r'(?:\s+(?!,|\bjson\b)[\w.-]+){0,3}?\s+'
                     + _STORE + r'\b', s):
            continue
        if (re.search(r'\b' + _USE_VERB + r'\b', s)
                or re.search(r'\b' + _STORE + r'\s+(?:path|route)\b', s)):
            return True
    return False


def _states_no_live_reader(text):
    """True if a clause says no live component uses the store."""
    live = r'(?:live (?:component|bot|code|system|path|trading)|trade\.py)'
    for s in _clauses(text):
        if not re.search(r'\b' + _STORE + r'\b', s):
            continue
        # 'No live component reads bars.db' / 'nothing live opens it'
        if re.search(r'\b(?:no|nothing|none)\b[^.!?]*\b' + live +
                     r'\b[^.!?]*\b' + _USE_VERB + r'\b', s):
            return True
        if re.search(r'\bnothing\b[^.!?]*\blive\b[^.!?]*\b' +
                     _USE_VERB + r'\b', s):
            return True
        # 'the live bot never touches SQLite' / 'does not read ...'
        if re.search(r'\b' + live + r'\b[^.!?]*\b' + _NEGATION +
                     r'\b[^.!?]*\b' + _USE_VERB + r'\b', s):
            return True
        # Store-first negation (issue #199 nit 2): 'SQLite is not
        # used by the live bot' / 'bars.db is never read by live
        # code' — the passive participles used/read are not in
        # _USE_VERB's active forms, so name them here.
        if re.search(r'\b' + _STORE + r'\b[^.!?]*\b' + _NEGATION +
                     r'\b[^.!?]*\b(?:used|read|opened|loaded|touched|'
                     + _USE_VERB + r')\b[^.!?]*\b' + live + r'\b', s):
            return True
    return False


def _claims_live_uses_sqlite(text):
    """True if a clause affirmatively claims a live component uses
    SQLite/bars.db — the old issue-#111 claim in any of its forms
    ('live bot runs on SQLite', 'live bot is on SQLite', 'SQLite
    powers the live bot', 'bars.db is what the live bot reads').
    Negated clauses are the correct wording, not the claim.
    """
    live = r'(?:live (?:component|bot|code|system|path|trading)|trade\.py)'
    # Clause-level, so a negated clause cannot mask an affirmative
    # claim later in the same sentence ('No live component reads
    # bars.db, but trade.py uses SQLite').
    for clause in _clauses(text):
        if not re.search(r'\b' + _STORE + r'\b', clause):
            continue
        # Iterate every match with non-greedy spans (issue #230):
        # a negated first claim must not mask a later affirmative
        # one in the same clause ('SQLite is not used by the live
        # bot, SQLite powers the live trading system' — comma
        # alone does not split clauses, and a greedy first match
        # would swallow the second claim whole). A match whose
        # span contains a negation is the correct wording, not
        # the claim; any negation-free match is the claim. This
        # replaces the old clause-level _states_no_live_reader
        # skip, which masked later claims the same way.
        live_first = re.compile(r'\b' + live + r'\b[^.!?]*?\b' +
                                _USE_VERB + r'\b[^.!?]*?\b' +
                                _STORE + r'\b')
        pos = 0
        while True:
            m = live_first.search(clause, pos)
            if not m:
                break
            # Negation may precede the actor ('No live component
            # reads bars.db', 'nothing in the live system opens
            # bars.db') — check a short lookback as well as the
            # span itself ('the live bot never touches SQLite').
            # The lookback stops at the last comma, semicolon,
            # or colon so a negation belonging to an earlier
            # claim cannot bleed into a later affirmative one
            # ('The live bot never touches SQLite, trade.py
            # uses SQLite' — PR #240 review; colon is the same
            # bleed class and _clauses does not split it).
            # It reaches 6 words so 'Nothing anywhere in the
            # whole live system opens bars.db' stays negated.
            before = re.split(r'[,;:]', clause[:m.start()])[-1]
            lookback = ' '.join(before.split()[-6:])
            if re.search(r'\b' + _NEGATION + r'\b',
                         lookback + ' ' + m.group(0)):
                # Resume just past this match's start, not its
                # end: a negated span reaching into a second
                # claim must not consume that claim.
                pos = m.start() + 1
                continue
            return True
        # Store-first forms: 'SQLite powers/back the live bot',
        # 'bars.db is what the live bot reads', 'SQLite is the
        # live bot's bar store'. A negation between store and
        # live actor makes it the correct wording, not the claim
        # (issue #199 nit 2: 'SQLite is not used by the live
        # bot'), so skip matches whose span contains one.
        store_first = re.compile(r'\b' + _STORE +
                                 r'\b[^.!?]*?\b(?:powers?|'
                                 r'backs?|serves?|is what|is)\b[^.!?]*?\b' +
                                 live + r'\b')
        pos = 0
        while True:
            m = store_first.search(clause, pos)
            if not m:
                break
            if not re.search(r'\b' + _NEGATION + r'\b', m.group(0)):
                return True
            # Same span-consumption guard as the live-first loop:
            # 'SQLite is not used, SQLite powers the live bot'
            # must still surface the second claim.
            pos = m.start() + 1
    return False


class ReleasesCopyListTestCase(unittest.TestCase):
    def test_copy_list_names_bars_db(self):
        para = _copy_list_paragraph()
        self.assertIn('bars.db', para)

    def test_copy_list_states_the_sqlite_path_rationale(self):
        para = _copy_list_paragraph()
        # The point of copying bars.db: without it the gate tests JSON
        # while the harness takes the SQLite path in any checkout where
        # bars.db has been built. If this rationale is dropped in a
        # later edit, the copy list looks like dead weight and someone
        # will "clean it up" — the rationale is the guard. The old
        # "live bot runs on SQLite" claim (issue #111) must not return
        # in any form: no live component reads bars.db. Issue #157:
        # concept-level checks, not exact phrases, so a synonymous
        # reword passes and a variant of the old claim is blocked.
        self.assertTrue(_states_harness_sqlite_path(para),
                        'copy-list rationale (harness/driver uses '
                        'SQLite) missing from RELEASES.md paragraph')
        self.assertTrue(_states_no_live_reader(para),
                        'no-live-reader statement missing from '
                        'RELEASES.md paragraph')
        self.assertFalse(_claims_live_uses_sqlite(para),
                         'RELEASES.md paragraph claims a live '
                         'component uses SQLite/bars.db')

    def test_copy_list_still_names_the_json_caches(self):
        para = _copy_list_paragraph()
        # bars.db is added, not substituted: the JSON cache stays the
        # freshness authority the drivers verify first.
        for name in ('bars_cache_2024_2026.json',
                     'bars_cache_2024_2026_adj.json',
                     'bars_cache_2024_2026_adj.manifest.json',
                     'news_cache_2024_2026.json'):
            self.assertIn(name, para)


class DocGuardWordingTestCase(unittest.TestCase):
    """Issue #157: the guard tracks concepts, not exact phrases."""

    def test_synonymous_rewordings_pass(self):
        for text in (
                # The current wording.
                'the harness takes the SQLite path in any checkout '
                'where bars.db has been built. No live component '
                'reads bars.db.',
                # Synonyms + rewrap for both halves.
                'the backtest harness reads bars.db through SQLite '
                'whenever it sits next to the JSON.\nNothing in the '
                'live system opens bars.db.',
                'without it the gate exercises the JSON route instead '
                'of the SQLite path the driver normally uses. The '
                'live bot never touches SQLite.',
                'the combined driver loads bars from SQLite. '
                'trade.py does not read bars.db.',
        ):
            with self.subTest(text=text):
                self.assertTrue(_states_harness_sqlite_path(text))
                self.assertTrue(_states_no_live_reader(text))
                self.assertFalse(_claims_live_uses_sqlite(text))

    def test_old_claim_variants_are_blocked(self):
        for text in (
                'the live bot runs on SQLite.',
                'the live bot is on SQLite.',  # the issue's example
                'live trading depends on bars.db.',
                'SQLite powers the live bot.',
                'bars.db is what the live bot reads.',
                'trade.py loads bars from bars.db.',
                'the live system is backed by SQLite.',
                "the live bot's bars come from SQLite.",
                "SQLite is the live bot's bar store.",
        ):
            with self.subTest(text=text):
                self.assertTrue(_claims_live_uses_sqlite(text))
                self.assertFalse(_states_no_live_reader(text))
        # A negated clause must not mask a later affirmative claim
        # in the same sentence.
        self.assertTrue(_claims_live_uses_sqlite(
            'No live component reads bars.db, but trade.py '
            'uses SQLite.'))

    def test_issue199_paraphrase_edges(self):
        # Nit 1: 'and' must not let a negated clause mask an
        # affirmative claim later in the same sentence.
        self.assertTrue(_claims_live_uses_sqlite(
            'No live component reads bars.db and trade.py '
            'uses SQLite.'))
        # Nit 2: store-first negation is the correct wording, not
        # the claim, and satisfies the no-live half.
        for text in ('SQLite is not used by the live bot.',
                     'bars.db is never read by live code.'):
            with self.subTest(text=text):
                self.assertTrue(_states_no_live_reader(text))
                self.assertFalse(_claims_live_uses_sqlite(text))
        # The affirmative store-first passive is still the claim.
        self.assertTrue(_claims_live_uses_sqlite(
            'SQLite is used by the live bot.'))
        # Nit 3: harness negation binds to the store it negates;
        # negating JSON does not negate a later SQLite use.
        self.assertTrue(_states_harness_sqlite_path(
            'the harness never uses JSON, it uses SQLite.'))
        self.assertFalse(_states_harness_sqlite_path(
            'the harness never uses SQLite, it uses JSON.'))

    def test_issue230_first_match_masking(self):
        # A negated store-first claim must not mask a later
        # affirmative one in the same clause: comma alone does
        # not split clauses, and the first regex match's greedy
        # span used to swallow the second claim (issue #230).
        self.assertTrue(_claims_live_uses_sqlite(
            'SQLite is not used by the live bot, SQLite powers '
            'the live trading system.'))
        # Same masking class, live-first second claim.
        self.assertTrue(_claims_live_uses_sqlite(
            'SQLite is not used by the live bot, trade.py '
            'uses SQLite.'))
        # Lookback bleed (PR #240 review): a negation in the
        # first claim must not negate a second, affirmative
        # claim after the comma.
        for text in ('The live bot never touches SQLite, '
                     'trade.py uses SQLite.',
                     'trade.py does not read bars.db, the live '
                     'bot uses SQLite.',
                     'Nothing live opens bars.db, trade.py '
                     'uses SQLite.',
                     # Span consumption: the negated store-first
                     # match reaches into the second claim.
                     'SQLite is not used, SQLite powers the '
                     'live bot.',
                     # Store-noun variant of span consumption
                     # (PR #240 re-review pin).
                     'SQLite is not the store, SQLite powers '
                     'the live bot.',
                     # Colon lookback bleed: _clauses does not
                     # split on ':', so the lookback must stop
                     # there itself.
                     'The live bot never touches SQLite: '
                     'trade.py uses SQLite.',
                     'No live component reads bars.db: '
                     'trade.py uses SQLite.',
                     'Nothing live opens bars.db: trade.py '
                     'uses SQLite.',
                     # Semicolon variant (split upstream by
                     # _clauses, pinned so it stays that way).
                     'The live bot never touches SQLite; '
                     'trade.py uses SQLite.'):
            with self.subTest(text=text):
                self.assertTrue(_claims_live_uses_sqlite(text))
        # The negated forms alone are still not the claim.
        for text in ('SQLite is not used by the live bot.',
                     'No live component reads bars.db.',
                     'Nothing in the live system opens bars.db.',
                     'Nothing anywhere in the whole live '
                     'system opens bars.db.',
                     'The live bot never touches SQLite.',
                     'trade.py does not read bars.db.'):
            with self.subTest(text=text):
                self.assertFalse(_claims_live_uses_sqlite(text))

    def test_negated_or_dropped_rationale_does_not_pass(self):
        # Negation must not satisfy the positive rationale half.
        self.assertFalse(_states_harness_sqlite_path(
            'the harness does not use SQLite.'))
        # Dropping either half fails that half.
        self.assertFalse(_states_harness_sqlite_path(
            'copy bars.db into the worktree.'))
        self.assertFalse(_states_no_live_reader(
            'the harness takes the SQLite path.'))


class WorktreeCopySwitchesPathTestCase(unittest.TestCase):
    """Simulate the gate's worktree setup: adj JSON + bars.db copied
    in, nothing else. The driver must then take the SQLite path."""

    def test_bars_db_next_to_json_switches_load_to_sqlite(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = os.path.join(tmp, 'bars_cache_2024_2026_adj.json')
            with open(cache_path, 'w') as f:
                json.dump(_tiny_cache(), f)
            db_path = os.path.join(tmp, 'bars.db')
            build_db(cache_path, db_path)
            cache, source = load_cache(cache_path)
            self.assertEqual(source, 'sqlite')
            self.assertEqual(set(cache['symbols']), {'SPY', 'AAPL', 'MSFT'})

    def test_sqlite_path_precompute_matches_json_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = os.path.join(tmp, 'bars_cache_2024_2026_adj.json')
            with open(cache_path, 'w') as f:
                json.dump(_tiny_cache(), f)
            db_path = os.path.join(tmp, 'bars.db')
            build_db(cache_path, db_path)
            from_sqlite, src = load_cache(cache_path)
            self.assertEqual(src, 'sqlite')
            os.remove(db_path)
            from_json, src = load_cache(cache_path)
            self.assertEqual(src, 'json')
        # Without bars.db the same worktree falls back to JSON and the
        # sim is identical — the gate's headline numbers are path-proof,
        # but only the bars.db copy makes the gate exercise the harness
        # path taken in practice.
        self.assertEqual(bw.precompute(from_sqlite),
                         bw.precompute(from_json))


if __name__ == '__main__':
    unittest.main()
