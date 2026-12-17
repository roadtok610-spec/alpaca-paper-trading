#!/usr/bin/env python3
"""Tests for issue #143 — CostModel.with_multiplier thincap scaling.

Split from #141 item 3: with_multiplier carried
thincap_half_spread_bps unscaled (a test pinned 15.0 on a 2x model),
so a future generic multiplier stress reading or copying component
fields off a stressed model would silently under-stress thincap
names while appearing to stress the whole cost model.

The fix bakes the factor into every component field and resets
`multiplier` to 1.0, so the fields read as the stressed values and
side_cost_dollars() does not apply the factor a second time.
These tests pin both halves: the thincap component scales in the
field, and the effective thincap cost is the multiplier times base
(bitwise exact at 2x, float-rounding otherwise — issue #180; not
double-counted).

Offline, synthetic inputs only. Run from the repo root:

    python3 -m unittest discover -s tests -t .
    python3 tests/test_issue143_thincap_scaling.py
"""
import dataclasses
import math
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cost_model import (BASE_MODEL, CostModel, THINCAP_SPREAD_MODEL,
                        side_cost_dollars)

# $200 notional, 2 shares, 5% ATR, 1000 ADV — same fixture shape as
# the #101 cost-model tests. 15bp thincap half-spread + impact.
EXP_THINCAP = 200.0 * (0.0015 + 0.75 * 0.05 * math.sqrt(2.0 / 1000.0))


class TestThincapScaling(unittest.TestCase):
    def test_thincap_component_scales_in_field(self):
        model_2x = THINCAP_SPREAD_MODEL.with_multiplier(2.0)
        self.assertEqual(model_2x.thincap_half_spread_bps, 30.0)
        model_half = THINCAP_SPREAD_MODEL.with_multiplier(0.5)
        self.assertEqual(model_half.thincap_half_spread_bps, 7.5)

    def test_effective_thincap_cost_exactly_scaled_not_double(self):
        # Field scaled AND multiplier reset: effective cost is 2x
        # base. Scaling the field while keeping multiplier=2.0
        # would charge the thincap spread at 4x.
        model_2x = THINCAP_SPREAD_MODEL.with_multiplier(2.0)
        self.assertEqual(model_2x.multiplier, 1.0)
        self.assertAlmostEqual(
            side_cost_dollars(200.0, 2.0, 0.05, 1000.0, model_2x,
                              kind='thincap'),
            2.0 * EXP_THINCAP, places=6)

    def test_every_component_scales(self):
        # A generic stress must not leave any component at its
        # base-case value in the fields.
        model = CostModel(half_spread_bps=5.0, crypto_half_spread_bps=1.5,
                          smallcap_half_spread_bps=15.0,
                          thincap_half_spread_bps=15.0, impact_c=0.75,
                          commission_per_side=0.25)
        model_2x = model.with_multiplier(2.0)
        self.assertEqual(model_2x.half_spread_bps, 10.0)
        self.assertEqual(model_2x.crypto_half_spread_bps, 3.0)
        self.assertEqual(model_2x.smallcap_half_spread_bps, 30.0)
        self.assertEqual(model_2x.thincap_half_spread_bps, 30.0)
        self.assertEqual(model_2x.impact_c, 1.5)
        self.assertEqual(model_2x.commission_per_side, 0.5)
        for kind in ('stock', 'crypto', 'smallcap', 'thincap'):
            self.assertAlmostEqual(
                side_cost_dollars(200.0, 2.0, 0.05, 1000.0, model_2x,
                                  kind=kind),
                2.0 * side_cost_dollars(200.0, 2.0, 0.05, 1000.0, model,
                                        kind=kind),
                places=6, msg=kind)

    def test_every_dataclass_field_is_classified(self):
        # Issue #180: with_multiplier and test_every_component_scales
        # both hand-enumerate the component fields, so a future field
        # missed in both would slip through unscaled (the #143 shape
        # again). Pin the full field set with its classification:
        # adding a field fails here until it is classified scaled
        # (and added to with_multiplier + the scales test) or
        # unscaled (like multiplier itself).
        scaled = {'half_spread_bps', 'crypto_half_spread_bps',
                  'smallcap_half_spread_bps',
                  'thincap_half_spread_bps', 'impact_c',
                  'commission_per_side'}
        unscaled = {'multiplier'}
        fields = {f.name for f in dataclasses.fields(CostModel)}
        self.assertEqual(fields, scaled | unscaled)
        # Every scaled field actually moves under a 2x stress.
        model = CostModel(**{name: 1.0 for name in scaled})
        stressed = model.with_multiplier(2.0)
        for name in scaled:
            self.assertEqual(getattr(stressed, name), 2.0, name)
        self.assertEqual(stressed.multiplier, 1.0)

    def test_chained_multipliers_compound(self):
        model_6x = THINCAP_SPREAD_MODEL.with_multiplier(2.0) \
            .with_multiplier(3.0)
        self.assertEqual(model_6x.thincap_half_spread_bps, 90.0)
        self.assertAlmostEqual(
            side_cost_dollars(200.0, 2.0, 0.05, 1000.0, model_6x,
                              kind='thincap'),
            6.0 * EXP_THINCAP, places=6)

    def test_direct_multiplier_model_folds_in(self):
        # A model built directly with multiplier=2.0, passed
        # through with_multiplier(1.0), keeps the same effective
        # costs with the factor baked into the fields.
        direct = CostModel(thincap_half_spread_bps=15.0, multiplier=2.0)
        folded = direct.with_multiplier(1.0)
        self.assertEqual(folded.thincap_half_spread_bps, 30.0)
        self.assertEqual(folded.multiplier, 1.0)
        self.assertAlmostEqual(
            side_cost_dollars(200.0, 2.0, 0.05, 1000.0, folded,
                              kind='thincap'),
            side_cost_dollars(200.0, 2.0, 0.05, 1000.0, direct,
                              kind='thincap'),
            places=6)

    def test_base_model_unchanged(self):
        # The shared base models are frozen and untouched.
        THINCAP_SPREAD_MODEL.with_multiplier(2.0)
        self.assertEqual(THINCAP_SPREAD_MODEL.thincap_half_spread_bps, 15.0)
        self.assertEqual(BASE_MODEL.with_multiplier(1.0), BASE_MODEL)


if __name__ == '__main__':
    unittest.main()
