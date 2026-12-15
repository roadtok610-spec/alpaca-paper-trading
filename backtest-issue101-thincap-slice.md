# Issue #101 — thin-cap second slice ($5–50M ADV band, tested top-200 at $27.6–49.5M/day) walk-forward comparison

Baseline: current universe, 521 names + the 200-name #92 slice (722 symbols). Expanded: baseline + the 200-name band slice (universe_thincap.txt), 922 symbols. Same merged cache; baseline is that cache with band names dropped, so shared bars are identical.
Window: 2024-01-01 → 2026-12-04, $2,000 flat, live V-A rules (Chandelier removed). Score-only entries — no news gate, same rationale as #92.

## Verdict: DEGRADE — slice does not ship

band-name trades net $-296.13; expanded D1 pf_net 0.96 vs baseline 1.08 (gap -0.12).

Pre-registered rule (the #92 rule, written before either run): primary read is D1 net-of-cost realized P&L and profit factor (baseline net = small-cap model; expanded net = thin-cap model). HOLD: band-name trades net >= $0 AND expanded D1 pf_net >= baseline D1 pf_net - 0.05 — the slice ships. DEGRADE: band-name trades net < -$100 OR expanded D1 pf_net < baseline D1 pf_net - 0.10 — the slice does not ship. Otherwise MIXED: report the decomposition; the slice does not ship on a mixed read.

Scope: the tested slice is the top 200 band names by dollar ADV, $27.6M-$49.5M/day — the liquid end of the $5-50M band. The $5.0M-$27.6M/day tail was not tested; extending this verdict to that tail is inference, not measurement.

## Spread measurement (before selecting, per #101)

Quoted spreads from Alpaca historical SIP quotes, 2026-12-11 18:00–18:05Z midday window, per-name median two-sided spread, median across names: band (416 of 422 names quoted) 20.8bp full (q1 12.6, q3 36.3); kept top-200 16.5bp; #92 slice calibration 12.9bp full — against the 30bp round-trip its literature 15bp half-spread implies, so repo spread assumptions run ~2x the quoted median. Rule stated before the run: half the band-median quoted full spread, rounded up to the nearest 5bp, floored at 15bp → thincap half-spread 15bp (30bp round-trip vs 20.8bp median quoted). Corwin–Schultz cross-check on recent bars read 76.1bp median full for the band and 85.8bp for the #92 slice — volatility-driven, ~3x the literature level, reported but not used to set the level. A 25bp half-spread stress variant is run below.

## D1 (skip over-cap buys — the release-gate variant)

| Run | End value | Realized (gross) | Cost | Realized (net) | PF (net) | Win rate | Buys | Closed | Max DD |
|---|---|---|---|---|---|---|---|---|---|
| Baseline, small-cap model (slice 15bp) | $3,250.83 | $+1,237.28 | $536.85 | $+700.43 | 1.08 | 50.9% | 1169 | 1157 | -23.7% |
| Expanded, thin-cap model (band 15bp) | $2,198.77 | $+195.58 | $527.75 | $-332.18 | 0.96 | 49.2% | 1027 | 1017 | -41.1% |
| Expanded, stress (band 25bp) | $2,198.77 | $+195.58 | $654.25 | $-458.67 | 0.94 | 49.2% | 1027 | 1017 | -41.1% |

## V1 (live rules — shrink over-cap buys)

| Run | End value | Realized (gross) | Cost | Realized (net) | PF (net) | Win rate | Buys | Closed | Max DD |
|---|---|---|---|---|---|---|---|---|---|
| Baseline, small-cap model | $2,282.06 | $+280.26 | $401.09 | $-120.83 | 0.98 | 46.4% | 918 | 910 | -29.5% |
| Expanded, thin-cap model | $2,059.61 | $+78.71 | $507.77 | $-429.06 | 0.94 | 47.2% | 992 | 983 | -22.6% |
| Expanded, stress (band 25bp) | $2,059.61 | $+78.71 | $624.57 | $-545.86 | 0.93 | 47.2% | 992 | 983 | -22.6% |

## Decomposition — expanded D1, thin-cap model

| Trades | n | Gross | Cost | Net | Wins | Gap-loss $ | Gap exits | Gap share of gross losses | TP5 exits |
|---|---|---|---|---|---|---|---|---|---|
| band | 285 | $-94.40 | $201.73 | $-296.13 | 130 | $-333.91 | 27 | 15.9% | 123 |
| rest | 732 | $+289.98 | $326.02 | $-36.05 | 370 | $-1,626.77 | 81 | 29.5% | 360 |

## Reading the result

The degradation is not a spread or gap story. Band trades lose money gross (-$94.40 on 285 closed before any cost), so no spread assumption rescues them; the 25bp stress only deepens the net loss. Gap-loss share on band trades (15.9% of gross losses, 27 exits) is LOWER than on the rest of the universe (29.5%, 81 exits) — the gap-risk worry that motivated measuring first is not the mechanism. The score simply has no edge on these names in this window, and band candidates also displace better trades: expanded D1 buys fall to 1,027 from 1,169 and max drawdown deepens to -41.1% from -23.7%. Per the pre-registered rule the slice does not ship: screen.py is unchanged and universe_thincap.txt is kept only as the record of the tested slice.

Displacement dominates the headline delta: expanded D1 net $-332.18 vs baseline $+700.43 is a $-1,032.61 change, of which band trades themselves are $-296.13 and the rest of the book moved from $+700.43 to $-36.05 ($-736.48). Widening degraded selection/capital allocation on the existing names, not only added losing band trades — do not file this result as band-only.

## Slice character

422 of 783 candidates fell in the $5–50M band (332 above it, 23 failed the floor, 6 no usable bars). The 200-name cap ranked by dollar ADV keeps the liquid end of the band: kept range $49.5M down to $27.6M/day, so the $5–27M tail is still untested — the cap, again, is what binds. Survivorship: constituents are the Dec 2026 Wikipedia lists backfilled over 2024–2026, same caveat as #92.

## Method notes

- Selection + spread measurement: fetch_thincap_slice.py (Wikipedia S&P 400/600, dedupe vs universe + #92 slice, $5.00/$5M floor, $5–50M band, top 200 by 60-bar dollar ADV).
- Bars: split-adjusted Alpaca 2023-11-01 → 2026-12-04 for band + #92 slice names, merged into the worktree caches; ratio-near gaps in the adjusted bars are real moves, left untouched (count in the fetch log / PR body).
- Baseline D1 gross is the #92 expanded control: compare realized/buys against backtest-issue92-expanded-universe.md (+$1,237.28 gross, 1,169 buys) — it reproduces exactly, so the re-fetched slice bars match the #92 run.
- Costs are a diagnostic overlay: they change no fill, no cash balance and no gross realized P&L.
