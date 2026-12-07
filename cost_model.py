#!/usr/bin/env python3
"""Transaction-cost and slippage model for the walk-forward harness
(issue #32).

Standard retail cost model (see backtest-issue32-costs.md for sources):
per-side cost = half the typical spread + a square-root market-impact
term, impact = c x sigma x sqrt(Q / V), with sigma the daily volatility
(ATR(14) as a fraction of the fill price here), Q the shares filled and
V the average daily volume. Commission is a separate per-side term;
Alpaca paper trading charges $0, so it defaults to 0.

Gap slippage is NOT part of this model: the sim already fills gap days
at the open, so gap cost is inside the gross numbers. The model covers
spread + impact + commission only.

Pure functions, offline, no network, no orders. The harness calls
side_cost_dollars() at each fill and records the result; it does not
change fills, cash or gross realized P&L (diagnostic overlay — see
backtest_walkforward_combined.simulate's `costs` parameter).
"""
import bisect
import math
from dataclasses import dataclass

# Pre-registered base case (issue #32): half-spread 5bp per side,
# impact coefficient 0.75, commission $0 (Alpaca paper).
BASE_HALF_SPREAD_BPS = 5.0
BASE_IMPACT_C = 0.75
BASE_COMMISSION_PER_SIDE = 0.0
ADV_WINDOW_BARS = 60  # trailing trading days for average daily volume


@dataclass(frozen=True)
class CostModel:
    """One cost assumption. `multiplier` scales the whole per-side
    cost: 1.0 is the base case, 2.0 is the 2x stress variant."""
    half_spread_bps: float = BASE_HALF_SPREAD_BPS
    impact_c: float = BASE_IMPACT_C
    commission_per_side: float = BASE_COMMISSION_PER_SIDE
    multiplier: float = 1.0

    def with_multiplier(self, multiplier):
        """Same model with costs scaled by `multiplier` (stress test)."""
        return CostModel(
            half_spread_bps=self.half_spread_bps,
            impact_c=self.impact_c,
            commission_per_side=self.commission_per_side,
            multiplier=multiplier)


BASE_MODEL = CostModel()


def trailing_adv_shares(bars, dates, fill_date, window=ADV_WINDOW_BARS):
    """Average daily volume (shares) over the `window` bars strictly
    before `fill_date` — no look-ahead: the fill day's own volume is
    not known at the open and is not used. Returns 0.0 when no prior
    bar exists (the caller then charges spread only)."""
    j = bisect.bisect_left(dates, fill_date)
    vols = [b[5] for b in bars[max(0, j - window):j]]
    if not vols:
        return 0.0
    return sum(vols) / len(vols)


def side_cost_dollars(notional, shares, atr_pct, adv_shares, model):
    """Cost in dollars of one side (one fill) of a trade.

    notional: dollars filled; shares: shares filled; atr_pct: ATR(14)
    as a fraction of the fill price (sigma proxy); adv_shares:
    trailing average daily volume in shares. A missing or non-positive
    ADV (or non-positive shares / sigma) charges spread only — the
    impact term needs a volume to be defined, so it is dropped rather
    than invented.
    """
    if notional <= 0 or shares <= 0:
        return 0.0
    spread = notional * (model.half_spread_bps / 10000.0)
    impact = 0.0
    if atr_pct > 0 and adv_shares > 0:
        impact_frac = (model.impact_c * atr_pct
                       * math.sqrt(shares / adv_shares))
        impact = notional * impact_frac
    total = spread + impact + model.commission_per_side
    return total * model.multiplier
