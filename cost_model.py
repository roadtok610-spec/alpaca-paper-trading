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

Crypto fills (kind='crypto') are charged a separate half-spread
(issue #54): BTC/USD and ETH/USD — the only crypto pairs in the book
— trade far tighter than the 5bp equity half-spread, so the crypto
value is sourced, not assumed (see BASE_CRYPTO_HALF_SPREAD_BPS).

Small/mid-cap slice fills (kind='smallcap') are charged a separate
half-spread (issue #92): the slice trades wider than the S&P 500, so
the small-cap value is sourced, not assumed (see
BASE_SMALLCAP_HALF_SPREAD_BPS). Thin-cap second-slice fills
(kind='thincap', issue #101: the $5-50M/day ADV band) likewise get
their own measured half-spread (see BASE_THINCAP_HALF_SPREAD_BPS).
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

# Crypto half-spread (issue #54, pre-registered on the issue before
# any run): 1.5bp per side for BTC/USD and ETH/USD. Source: Aleti &
# Mizrach (2021), "Bitcoin spot and futures market microstructure",
# Journal of Futures Markets — BTC/USD spot bid-ask spreads average
# 0.0298% (2.98bp full spread, ~1.5bp half) across Coinbase and
# three other settlement spot exchanges, averaged over a multi-year
# window including volatile periods.
# https://onlinelibrary.wiley.com/doi/abs/10.1002/fut.22163
# Cross-checks sit below it (Kaiko, Jun 17, 2024: BTC-USD spreads
# had fallen to 0.3bp full on Coinbase, 0.1bp on Kraken, 1.9bp on
# Bitstamp after the spot-ETF approvals;
# https://www.kaiko.com/resources/bitcoins-dwindling-volatility-signals-maturity),
# so 1.5bp half is conservative, not a calm-day quote. Earlier
# unverified sub-figures were removed per issue #79. It is NOT the
# CostModel default: the default keeps crypto at the equity spread
# so the issue #32 driver still reproduces its published numbers;
# the issue #54 driver opts in with CRYPTO_SPREAD_MODEL.
BASE_CRYPTO_HALF_SPREAD_BPS = 1.5

# Small-cap half-spread (issue #92, pre-registered on the issue before
# any run): 15bp per side for the small/mid-cap slice. Source: Novy-Marx
# (2019), effective bid-ask spreads 1975-2016 — small caps around 30bp
# vs ~20bp for large caps since 2000. Reading, stated explicitly
# (issue #105): the summary's "30bp one-way costs" figure is read here
# as a ~30bp round-trip (full) spread, halved to 15bp per side — not
# as 30bp charged on each side, which would be a 60bp round trip.
# Frazzini et al. (2014) is read literally, not halved the same
# way (issue #148): its ~20bp realized one-way costs for small
# caps vs ~10bp for large caps are per-side total realized costs.
# Read that way it does not corroborate 15bp as a conservative
# total — 20bp sits above the 15bp spread component alone, with
# market impact modelled separately in side_cost_dollars(). The
# 15bp here is the spread component only. The repo's large-cap
# base (5bp half = 10bp round-trip) already sits below Novy-Marx's
# 20bp large-cap figure (read the same way, as a round-trip figure),
# so 15bp half (30bp round-trip) for small caps is conservative on
# the same source's terms, not a calm-day quote. Summarized at
# https://mailchi.mp/verdadcap/accosting-transactions
# It is NOT the CostModel default: the default keeps small-cap fills at
# the equity spread so the issue #32 driver still reproduces its
# published numbers; the issue #92 driver opts in with
# SMALLCAP_SPREAD_MODEL, mirroring the issue #54 crypto pattern.
BASE_SMALLCAP_HALF_SPREAD_BPS = 15.0

# Thin-cap half-spread (issue #101, measured before any run, not
# assumed): 15bp per side for the $5-50M/day ADV band slice.
# Measurement (fetch_thincap_slice.py --select-only, 2026-12-12):
# quoted spreads sampled from Alpaca historical SIP quotes,
# 2026-12-11 18:00-18:05Z midday window, per-name median two-sided
# spread, median across names — band (422 names, 416 quoted)
# 20.8bp full (q1 12.6, q3 36.3); kept top-200 16.5bp; #92 slice
# calibration 12.9bp full vs the 30bp round-trip its literature
# 15bp half-spread implies, so the repo's spread assumptions run
# ~2x the quoted median. Rule stated before the walk-forward:
# half the band-median quoted full spread (10.4bp) rounded up to
# the nearest 5bp, floored at the #92 15bp -> 15bp. That is a
# 30bp round-trip against a 20.8bp median quoted spread, i.e.
# conservative on the same terms as #92; the issue #101 driver
# also runs a 25bp stress variant. Cross-check that did NOT set
# the level: Corwin-Schultz on recent bars reads 76.1bp median
# full for the band and 85.8bp for the #92 slice — volatility-
# driven, ~3x the literature level, reported in the fetch script.
# Not the CostModel default, mirroring the small-cap pattern: the
# issue #101 driver opts in with THINCAP_SPREAD_MODEL.
BASE_THINCAP_HALF_SPREAD_BPS = 15.0


@dataclass(frozen=True)
class CostModel:
    """One cost assumption. `multiplier` scales the whole per-side
    cost: 1.0 is the base case, 2.0 is the 2x stress variant.
    `crypto_half_spread_bps` is the half-spread charged on crypto
    fills (kind='crypto'); it defaults to the equity half-spread,
    which is the pre-#54 behaviour — issue #32's published numbers
    were computed with crypto at equity spreads, and the default
    keeps that driver reproducible. `smallcap_half_spread_bps` is
    the half-spread charged on small/mid-cap slice fills
    (kind='smallcap', issue #92); it likewise defaults to the equity
    half-spread, so the issue #32 driver still reproduces its
    published numbers and the issue #92 driver opts in with
    SMALLCAP_SPREAD_MODEL. `thincap_half_spread_bps` is the
    half-spread charged on thin-cap band fills (kind='thincap',
    issue #101); same default, THINCAP_SPREAD_MODEL opts in.
    Prefer with_multiplier() over setting `multiplier` directly
    for a stress variant: it bakes the factor into the component
    fields so they read as the stressed values (issue #143)."""
    half_spread_bps: float = BASE_HALF_SPREAD_BPS
    crypto_half_spread_bps: float = BASE_HALF_SPREAD_BPS
    smallcap_half_spread_bps: float = BASE_HALF_SPREAD_BPS
    thincap_half_spread_bps: float = BASE_HALF_SPREAD_BPS
    impact_c: float = BASE_IMPACT_C
    commission_per_side: float = BASE_COMMISSION_PER_SIDE
    multiplier: float = 1.0

    def with_multiplier(self, multiplier):
        """Model whose costs are `multiplier` times this model's
        (stress test).

        The scaling is baked into every component field — equity,
        crypto, small-cap and thin-cap half-spreads, impact
        coefficient and commission — and the returned model's
        `multiplier` is 1.0 (issue #143). Carrying the components
        unscaled and scaling only via the `multiplier` field left
        the fields reading base-case values on a stressed model
        (e.g. thincap_half_spread_bps pinned at 15.0 on a 2x model),
        so anything reading or copying a component field off a
        stressed model silently got the unstressed value. Baking
        the factor in makes the fields themselves the stressed
        values; resetting `multiplier` to 1.0 keeps
        side_cost_dollars() from applying the factor a second
        time, so effective costs are `multiplier` times this
        model's — bitwise exact at powers of two (including the
        published 2x stress), float-rounding (~1e-16 relative)
        otherwise (issue #180) — no component double-counted. A model built
        directly with multiplier != 1.0 is folded in the same way,
        so with_multiplier(1.0) returns an equivalent model.
        """
        factor = multiplier * self.multiplier
        return CostModel(
            half_spread_bps=self.half_spread_bps * factor,
            crypto_half_spread_bps=self.crypto_half_spread_bps * factor,
            smallcap_half_spread_bps=self.smallcap_half_spread_bps * factor,
            thincap_half_spread_bps=self.thincap_half_spread_bps * factor,
            impact_c=self.impact_c * factor,
            commission_per_side=self.commission_per_side * factor,
            multiplier=1.0)


BASE_MODEL = CostModel()

# Issue #54 model: equity fills at the 5bp half-spread, crypto fills
# at the sourced 1.5bp half-spread.
CRYPTO_SPREAD_MODEL = CostModel(
    crypto_half_spread_bps=BASE_CRYPTO_HALF_SPREAD_BPS)

# Issue #92 model: equity fills at the 5bp half-spread, crypto fills
# at the sourced 1.5bp half-spread, small/mid-cap slice fills at the
# sourced 15bp half-spread.
SMALLCAP_SPREAD_MODEL = CostModel(
    crypto_half_spread_bps=BASE_CRYPTO_HALF_SPREAD_BPS,
    smallcap_half_spread_bps=BASE_SMALLCAP_HALF_SPREAD_BPS)

# Issue #101 model: equity 5bp, crypto 1.5bp, #92 slice 15bp,
# thin-cap band slice at its measured half-spread.
THINCAP_SPREAD_MODEL = CostModel(
    crypto_half_spread_bps=BASE_CRYPTO_HALF_SPREAD_BPS,
    smallcap_half_spread_bps=BASE_SMALLCAP_HALF_SPREAD_BPS,
    thincap_half_spread_bps=BASE_THINCAP_HALF_SPREAD_BPS)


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


def side_cost_dollars(notional, shares, atr_pct, adv_shares, model,
                      kind='stock'):
    """Cost in dollars of one side (one fill) of a trade.

    notional: dollars filled; shares: shares filled; atr_pct: ATR(14)
    as a fraction of the fill price (sigma proxy); adv_shares:
    trailing average daily volume in shares. A missing or non-positive
    ADV (or non-positive shares / sigma) charges spread only — the
    impact term needs a volume to be defined, so it is dropped rather
    than invented.
    kind: 'stock', 'crypto', 'smallcap' or 'thincap' — crypto fills
    are charged the model's crypto half-spread (issue #54),
    small/mid-cap slice fills the model's small-cap half-spread
    (issue #92), thin-cap band fills the model's thin-cap
    half-spread (issue #101), equity fills the equity half-spread.
    Any other kind raises ValueError rather than silently
    mispricing the fill.
    """
    if notional <= 0 or shares <= 0:
        return 0.0
    if kind == 'crypto':
        half_spread_bps = model.crypto_half_spread_bps
    elif kind == 'smallcap':
        half_spread_bps = model.smallcap_half_spread_bps
    elif kind == 'thincap':
        half_spread_bps = model.thincap_half_spread_bps
    elif kind == 'stock':
        half_spread_bps = model.half_spread_bps
    else:
        raise ValueError(f"unknown position kind {kind!r}")
    spread = notional * (half_spread_bps / 10000.0)
    impact = 0.0
    if atr_pct > 0 and adv_shares > 0:
        impact_frac = (model.impact_c * atr_pct
                       * math.sqrt(shares / adv_shares))
        impact = notional * impact_frac
    total = spread + impact + model.commission_per_side
    return total * model.multiplier
