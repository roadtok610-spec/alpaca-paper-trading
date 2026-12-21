#!/usr/bin/env python3
"""Issue #79: follow-up nit from the helper review of PR #76 (issue #54).

The crypto-spread cross-checks cited two sub-figures -- a Coinbase
BTC-USD average of ~0.09bp full and a 30-day ETH/USD reading of
0.52bp full -- that were the primary's own measurements with no
retained source, plus a "below 1bp full" claim covering Bitstamp.
They are replaced by Kaiko's own published reading (Jun 17, 2024):
BTC-USD spreads had fallen to 0.3bp on Coinbase, 0.1bp on Kraken
and 1.9bp on Bitstamp, with a link. All three still sit below the
Aleti & Mizrach 2.98bp-full average, so the 1.5bp half-spread
conservatism argument is unchanged; only its sourcing is fixed.
The report, its generator script and the cost_model.py comment
must all carry the sourced version, since the report is
regenerated from the script.

Red/green (repo convention, issue #58): against main this file
fails -- the unverified figures are still cited. It passes once
the sourced Kaiko figures replace them everywhere.

Issue #170 (nits from the PR #169 review): the generator leg was
maskable -- its module docstring carries the bound phrases, so
swapping figures only in the generated copy still passed. The
generator must now carry each bound figure at least twice
(docstring + generated line) and no file may carry a wrong
figure/exchange binding. The normalizer also flattens indented
wrapped comments, joins double-quoted literal adjacency, and no
longer joins a phrase split across a paragraph (blank-line)
boundary.

Offline: no network, no orders, no live state. Run from the repo
root: python3 -m unittest discover -s tests -t .
"""
import os
import re
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILES = ('backtest-issue54-crypto-spread.md',
         'backtest_issue54_crypto_spread.py',
         'cost_model.py')
KAIKO_LINK = ('https://www.kaiko.com/resources/'
              'bitcoins-dwindling-volatility-signals-maturity')
# Issue #124: each figure bound to its exchange, so swapping two
# figures between exchanges in prose fails this test instead of
# passing on bare figure presence.
BOUND_FIGURES = ('0.3bp full on Coinbase',
                 '0.1bp on Kraken',
                 '1.9bp on Bitstamp')
# Issue #170: every figure/exchange pairing that is NOT the Kaiko
# reading, with and without 'full', so a swap in any one copy
# (e.g. only the generator's emitted line, masked by its
# docstring) fails instead of passing on the surviving copy.
_FIGURE_BY_EXCHANGE = {'Coinbase': '0.3bp', 'Kraken': '0.1bp',
                       'Bitstamp': '1.9bp'}
WRONG_BINDINGS = tuple(
    '%s%s on %s' % (figure, full, exchange)
    for exchange, correct in _FIGURE_BY_EXCHANGE.items()
    for figure in _FIGURE_BY_EXCHANGE.values() if figure != correct
    for full in ('', ' full'))


def _normalized(text):
    """Flatten wrapping so a bound figure split across lines (a
    wrapped comment, or adjacent string literals in the generator)
    still reads as one phrase -- but not across a paragraph
    boundary (issue #170): a blank line, or a comment-only line,
    breaks the phrase instead of joining it to the next sentence.
    """
    # Protect paragraph breaks before any joining substitution.
    # \r? on both newlines (issue #217): CRLF blank/comment-only
    # lines break the phrase just like LF ones.
    text = re.sub(r'\r?\n[ \t]*(?:#[ \t]*)?\r?\n', '\x00', text)
    text = re.sub(r"""(['"])\s*\1""", '', text)  # '...on ' 'Coinbase...'
    text = re.sub(r'\n[ \t]*#[ \t]*', ' ', text)  # wrapped comments
    return re.sub(r'\s+', ' ', text)


class KaikoFiguresTestCase(unittest.TestCase):
    @unittest.skipUnless(
        all(os.path.exists(os.path.join(HERE, name)) for name in FILES),
        'backtest result artifact moved to Drive (public-repo move 2026-12-20); restore locally to run this check')
    def test_cross_checks_cite_sourced_kaiko_figures(self):
        for name in FILES:
            with open(os.path.join(HERE, name)) as f:
                text = f.read()
            with self.subTest(file=name):
                # The unverified sub-figures and the over-broad
                # below-1bp claim are gone.
                self.assertNotIn('0.09bp', text)
                self.assertNotIn('0.52bp', text)
                self.assertNotIn('below 1bp full', text)
                # Sourced Kaiko figures, each bound to its
                # exchange (issue #124), with the link.
                flat = _normalized(text)
                for bound in BOUND_FIGURES:
                    self.assertIn(bound, flat)
                # Issue #170: no swapped binding anywhere, and
                # the generator carries each bound figure in both
                # its docstring and its generated line, so neither
                # copy can mask a swap in the other.
                for wrong in WRONG_BINDINGS:
                    self.assertNotIn(wrong, flat)
                if name == 'backtest_issue54_crypto_spread.py':
                    for bound in BOUND_FIGURES:
                        self.assertGreaterEqual(flat.count(bound), 2,
                                                bound)
                self.assertIn(KAIKO_LINK, text)

    def test_normalizer_flattens_wrapping(self):
        # Indented wrapped comment (issue #170 nit 2).
        self.assertIn('0.3bp full on Coinbase', _normalized(
            '# spreads had fallen to 0.3bp full on\n'
            '    # Coinbase, per Kaiko'))
        # Adjacent literals, single- and double-quoted (nit 1).
        self.assertIn('0.3bp full on Coinbase', _normalized(
            "'had fallen to 0.3bp full on '\n'Coinbase and'"))
        self.assertIn('0.3bp full on Coinbase', _normalized(
            '"had fallen to 0.3bp full on "\n"Coinbase and"'))

    def test_normalizer_does_not_join_across_paragraphs(self):
        # Issue #170 nit 3: a blank line (or comment-only line)
        # between the figure and the exchange is not wrapping.
        self.assertNotIn('0.3bp full on Coinbase', _normalized(
            'spreads had fallen to 0.3bp full on\n\nCoinbase'))
        self.assertNotIn('0.3bp full on Coinbase', _normalized(
            '# spreads had fallen to 0.3bp full on\n#\n# Coinbase'))
        # Issue #217: same protection under CRLF line endings --
        # a CRLF blank line or CRLF comment-only line must not
        # join across the paragraph either.
        self.assertNotIn('0.3bp full on Coinbase', _normalized(
            'spreads had fallen to 0.3bp full on\r\n\r\nCoinbase'))
        self.assertNotIn('0.3bp full on Coinbase', _normalized(
            '# spreads had fallen to 0.3bp full on\r\n#\r\n'
            '# Coinbase'))


if __name__ == '__main__':
    unittest.main()
