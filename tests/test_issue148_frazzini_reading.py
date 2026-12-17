#!/usr/bin/env python3
"""Issue #148: PR #147 review nits.

1. cost_model.py states the Novy-Marx reading explicitly (issue
   #105) but leaves the Frazzini et al. (2014) "~20bp realized
   one-way costs" figure un-read. The comment must say which
   reading applies: literal per-side total realized cost (not
   halved like Novy-Marx), which sits above the 15bp spread
   component alone and therefore does not corroborate 15bp as a
   conservative *total* per-side cost; impact is modelled
   separately.
2. The issue #105 guard test pins exact comment line-wrapping
   (a literal newline + '# ' in an assert). It must normalize
   whitespace/comment markers so it guards wording, not layout.

Comment/test only — no cost value or behaviour changes.

Red/green (repo convention, issue #58): against main this file
fails — the Frazzini reading is unstated and the #105 guard
still pins line-wrapping. It passes once both are fixed.

Offline: no network, no orders, no live state. Run from the repo
root: python3 -m unittest discover -s tests -t .
"""
import ast
import os
import sys
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from cost_model import BASE_SMALLCAP_HALF_SPREAD_BPS
from reading_helpers import normalized_file_text


class FrazziniReadingTestCase(unittest.TestCase):
    def test_frazzini_reading_is_stated_explicitly(self):
        text = normalized_file_text(
            os.path.join(HERE, 'cost_model.py'))
        # The reading: literal per-side, NOT halved like Novy-Marx.
        self.assertIn('Frazzini et al. (2014) is read literally, '
                      'not halved', text)
        self.assertIn('per-side total realized costs', text)
        # And its implication is stated, not left as corroboration:
        # 20bp total sits above the 15bp spread component alone.
        self.assertIn('does not corroborate 15bp as a conservative '
                      'total', text)
        self.assertIn('market impact modelled separately', text)

    def test_issue105_guard_normalizes_layout(self):
        with open(os.path.join(
                HERE, 'tests', 'test_issue105_novy_marx_reading.py')) as f:
            guard = f.read()
        # No assert may pin a literal newline + comment marker.
        self.assertNotIn(r"'not\n# as 30bp", guard)
        # Issue #189: pin the actual mechanism in code, not the
        # word 'normalized' appearing anywhere (a comment would
        # satisfy that). AST nodes cannot come from a comment:
        # the guard must import and call the shared helper.
        tree = ast.parse(guard)
        self.assertTrue(any(
            isinstance(node, ast.ImportFrom)
            and node.module == 'reading_helpers'
            and any(alias.name == 'normalized_file_text'
                    for alias in node.names)
            for node in ast.walk(tree)))
        self.assertTrue(any(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == 'normalized_file_text'
            for node in ast.walk(tree)))

    def test_half_spread_value_unchanged(self):
        self.assertEqual(BASE_SMALLCAP_HALF_SPREAD_BPS, 15.0)


if __name__ == '__main__':
    unittest.main()
