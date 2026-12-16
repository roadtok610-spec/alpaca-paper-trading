#!/usr/bin/env python3
"""Issue #105: follow-up nit from the helper review of PR #102.

cost_model.py's small-cap half-spread comment cited Novy-Marx
(2019) as "small caps around 30bp one-way costs ... i.e. a ~30bp
round-trip spread, half of it (15bp) per side". That "i.e." hides
an interpretation: taken literally, a 30bp one-way cost would be
charged on each side (a 60bp round trip). The 15bp half-spread
instead reads the summary's "30bp one-way costs" figure as a
~30bp round-trip (full) spread halved to 15bp per side. The
comment must state that reading explicitly. Comment only — the
15bp value and all cost behaviour are unchanged.

Red/green (repo convention, issue #58): against main this file
fails — cost_model.py still has the bare "i.e." wording and never
says the figure is read as a round-trip spread. It passes once
the reading is stated explicitly.

Offline: no network, no orders, no live state. Run from the repo
root: python3 -m unittest discover -s tests -t .
"""
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

from cost_model import BASE_SMALLCAP_HALF_SPREAD_BPS


class NovyMarxReadingTestCase(unittest.TestCase):
    def _cost_model_text(self):
        # Normalized (issue #148): strip comment markers and
        # collapse whitespace so the asserts guard the wording,
        # not the comment's line-wrapping.
        with open(os.path.join(HERE, 'cost_model.py')) as f:
            lines = [re.sub(r'^\s*#\s?', '', line) for line in f]
        return re.sub(r'\s+', ' ', ' '.join(lines))

    def test_reading_is_stated_explicitly(self):
        text = self._cost_model_text()
        # The old wording presented the interpretation as an "i.e."
        self.assertNotIn('one-way costs vs ~20bp for large caps '
                         'since 2000, i.e. a ~30bp', text)
        # The comment now names the source figure and the reading
        # applied to it: round-trip spread, halved per side.
        self.assertIn('"30bp one-way costs" figure is read here', text)
        self.assertIn('as a ~30bp round-trip (full) spread, '
                      'halved to 15bp per side', text)
        # And it rules out the literal alternative explicitly.
        self.assertIn('not as 30bp charged on each side', text)

    def test_half_spread_value_unchanged(self):
        # Documentation fix only: the pre-registered 15bp stands.
        self.assertEqual(BASE_SMALLCAP_HALF_SPREAD_BPS, 15.0)


if __name__ == '__main__':
    unittest.main()
