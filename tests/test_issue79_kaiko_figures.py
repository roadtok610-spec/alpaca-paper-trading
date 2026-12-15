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


def _normalized(text):
    """Flatten wrapping so a bound figure split across lines (a
    wrapped comment, or adjacent string literals in the generator)
    still reads as one phrase."""
    text = re.sub(r"'\s*'", '', text)      # '...on ' 'Coinbase...'
    text = re.sub(r'\n#\s*', ' ', text)    # wrapped #-comment lines
    return re.sub(r'\s+', ' ', text)


class KaikoFiguresTestCase(unittest.TestCase):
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
                self.assertIn(KAIKO_LINK, text)


if __name__ == '__main__':
    unittest.main()
