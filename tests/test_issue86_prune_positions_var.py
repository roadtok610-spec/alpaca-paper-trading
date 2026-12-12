"""Issue #86: PR #85 review nit — the unconditional `chand` prune loop
in exits_cmd() indexed state['positions'] instead of using the
already-fetched `positions` variable (positions = state.get(
'positions', {})). A state.json without a `positions` key would
KeyError in the prune loop before saving; the pre-#59 code survived
when updates was empty. Real state.json always has `positions`, so
this is cosmetic hardening, but the fetched variable is the one the
rest of the function uses.

Offline: state is FakeState, no bars are fetched (no positions).
Run from the repo root: python3 -m unittest discover -s tests -t .
"""
import contextlib
import io
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import trade
from helpers import FakeState


class PrunePositionsVarTestCase(unittest.TestCase):
    def test_exits_cmd_survives_state_without_positions_key(self):
        fake_state = FakeState({'cash': 2000.0, 'started': '2026-12-01',
                                'virtual_budget': 2000})
        with mock.patch.object(trade, 'load_state', fake_state.load), \
                mock.patch.object(trade, 'save_state', fake_state.save):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                trade.exits_cmd()  # must not KeyError
        self.assertEqual(out.getvalue(), '')
        # Nothing changed, so nothing is saved.
        self.assertEqual(fake_state.saves, 0)


if __name__ == '__main__':
    unittest.main()
