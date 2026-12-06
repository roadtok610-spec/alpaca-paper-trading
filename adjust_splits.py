#!/usr/bin/env python3
"""Detect stock splits in the (unadjusted) Alpaca bars cache and write a
split-adjusted cache.

Alpaca's bars are NOT adjusted for splits or dividends, so a split shows
up as a huge overnight gap (e.g. ORLY 15:1 on 2025-06-10: open/prev-close
0.0668). A simulation that does not adjust for splits books fake -90%
gap losses and fake +900% gains.

Detection: for each consecutive bar pair, r = open_t / close_{t-1}. If r
is within 3% of a standard split ratio (1/2, 1/3, 1/4, 1/5, 1/6, 1/10,
1/15, 1/20, 1/50, 2/3, 3/2, 2, 3, 4, 5, 10, 20), treat it as a split on
that date and multiply all earlier bars' o/h/l/c by r (volume by 1/r).
Events that are NOT near a clean ratio (earnings gaps, crashes, spinoffs,
leveraged-ETF moves, possible bad ticks) are left untouched and listed
separately for review.

WARNING (Dec 5, 2026 review): a ratio-near gap can also be a REAL crash —
a genuine -50% overnight move is indistinguishable from a 2:1 split, and
adjusting it erases a real gap loss from the sim. Cross-check every
detected split against a corporate-actions source before trusting the
adjusted cache. The detected list is written to splits_detected.json
(next to this script) so it can be reviewed and committed without the
45MB cache.

Usage: python3 adjust_splits.py
Reads bars_cache_2024_2026.json, writes bars_cache_2024_2026_adj.json
and splits_detected.json, and prints the detected splits + the untouched
gap events. Also writes bars_cache_2024_2026_adj.manifest.json recording
the raw cache's fetched_at + sha256 and the adjusted cache's generated_at
+ sha256, so the backtest scripts can refuse to simulate on a stale
adjusted cache (issue #5).
"""
import json
import os
import sys

from cache_freshness import MANIFEST, write_manifest

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, 'bars_cache_2024_2026.json')
DST = os.path.join(HERE, 'bars_cache_2024_2026_adj.json')
DETECTED = os.path.join(HERE, 'splits_detected.json')

RATIOS = [1 / 2, 1 / 3, 1 / 4, 1 / 5, 1 / 6, 1 / 10, 1 / 15, 1 / 20,
          1 / 25, 1 / 50, 2 / 3, 3 / 2, 2, 3, 4, 5, 10, 20]


def main():
    cache = json.load(open(SRC))
    splits = []   # (sym, date, ratio, err_pct)
    gaps = []     # (sym, date, r) not near a clean ratio
    for sym, bars in sorted(cache['symbols'].items()):
        for i in range(1, len(bars)):
            prev_c = bars[i - 1][4]
            if not prev_c:
                continue
            r = bars[i][1] / prev_c
            if r <= 0.75 or r >= 1.33:
                near = min(RATIOS, key=lambda x: abs(x - r) / x)
                err = abs(near - r) / near * 100
                if err < 3:
                    splits.append((sym, bars[i][0], near, err))
                else:
                    gaps.append((sym, bars[i][0], r))

    adj = {s: [list(b) for b in bars]
           for s, bars in cache['symbols'].items()}
    for sym, date, ratio, _err in splits:
        for b in adj[sym]:
            if b[0] < date:
                b[1] *= ratio
                b[2] *= ratio
                b[3] *= ratio
                b[4] *= ratio
                b[5] /= ratio

    out = dict(cache)
    out['feed'] = cache.get('feed', 'unknown') + ' + split-adjusted'
    out['splits_adjusted'] = [{'symbol': s, 'date': d, 'ratio': r,
                               'err_pct': round(e, 2)}
                              for s, d, r, e in splits]
    out['symbols'] = adj
    with open(DST, 'w') as f:
        json.dump(out, f)

    # Small standalone record of what was adjusted, so the list can be
    # reviewed and committed without the 45MB cache (Dec 5, 2026 review).
    with open(DETECTED, 'w') as f:
        json.dump({'splits_adjusted': out['splits_adjusted'],
                   'gaps_left_untouched': [{'symbol': s, 'date': d,
                                            'open_prev_close': round(r, 4)}
                                           for s, d, r in gaps]}, f,
                  indent=2)

    # Provenance manifest (issue #5): proves the adjusted cache was built
    # from the current raw cache. Backtest scripts refuse to simulate
    # when this manifest is missing or no longer matches the files.
    manifest = write_manifest(SRC, DST, MANIFEST,
                              splits_adjusted=len(splits))

    print(f'detected splits adjusted: {len(splits)}')
    for s, d, r, e in splits:
        print(f'  {s:8} {d}  x{r:.4f}  ({e:.1f}% off clean ratio)')
    print(f'gap events left untouched (not a clean split ratio): {len(gaps)}')
    for s, d, r in gaps:
        print(f'  {s:8} {d}  open/prev_close={r:.4f}')
    print(f'wrote {DST} ({os.path.getsize(DST) / 1e6:.1f} MB)')
    print(f'wrote manifest {MANIFEST} '
          f'(raw fetched_at {manifest["raw_cache"]["fetched_at"]})')


if __name__ == '__main__':
    main()
