#!/usr/bin/env python3
"""Build the issue #101 second slice: the $5-50M/day ADV band.

Follow-up to #92: that slice is the 200 MOST liquid S&P MidCap 400 /
S&P SmallCap 600 names ($558.6M down to $109.3M/day dollar ADV) — the
liquid end of mid-caps, not the thin tail the niche-news thesis points
at. This script selects the next slice down the liquidity ladder.

Selection rule (stated on issue #101 / here before any fetch):
- Source: S&P MidCap 400 + S&P SmallCap 600 constituents from
  Wikipedia (same lists as #92), fetched at run time.
- Dedupe against universe.txt (521 names) and universe_smallcap.txt
  (the #92 slice, 200 names). TSLA/NVDA are already in universe.txt,
  so selection is unchanged by the Dec 27, 2026 ban removal.
- Liquidity floor (screen.passes_liquidity_floor): last completed close >=
  $5.00 and trailing-60-bar mean daily dollar volume >= $5M/day,
  on split-adjusted Alpaca bars (60-bar admission window, as #92).
- Band: trailing-60-completed-bar dollar ADV (issue #154:
  in-progress bar excluded, as in the floor) between $5M and
  $50M/day
  inclusive of the floor, exclusive above $50M. Rank band survivors
  by dollar ADV descending and keep the top SLICE_SIZE = 200 (the
  defined cap; same size as #92 so screen/news load is comparable).
  Ranking within the band means the kept names sit at the liquid end
  of the band — stated as a limitation in the report, not hidden.

Spread measurement (issue #101: "measure first", before selecting):
the 15bp small-cap half-spread from #92 was sourced for $109M+/day
names and is probably too low at $5M/day. Primary measurement:
quoted spreads sampled from Alpaca historical SIP quotes
(/v2/stocks/quotes, feed=sip) over a midday window on the last
trading day (2026-12-11 18:00-18:05Z, 13:00-13:05 ET; recent SIP
is subscription-blocked on the free plan, delayed historical SIP
is not). Per name, the median two-sided quoted spread
(ap-bp)/mid in bp; the band read is the median across names. The
cost model charges thincap fills BASE_THINCAP_HALF_SPREAD_BPS
(cost_model.py), set from that measurement by the rule stated
here before any walk-forward run: half the band-median quoted
full spread, rounded UP to the nearest 5bp, floored at the #92
small-cap 15bp. The same sample is taken for the #92 slice names
as a calibration read against their literature-based 15bp.
Cross-check: the Corwin-Schultz (2012) high-low estimator
("A Simple Way to Estimate Bid-Ask Spreads from Daily High and
Low Prices", Journal of Finance 67(2)) on recent daily bars. It
reads ~3x the literature level on the #92 slice (median 85.8bp
full vs the 30bp round-trip the 15bp half-spread implies) and
ranks the band tighter than the slice, so it is reported for the
record and does NOT set the level — volatility, not spread,
drives it at this window length.

Bars: full split-adjusted bars 2023-11-01 -> 2026-12-04 (the
existing cache window) for the band slice AND for the #92 slice
(the live caches carry only the 522-name baseline; the #92 bars
lived in that PR's worktree, so reconstructing the current
722-name universe cache needs them re-fetched). Merged into the
worktree raw + adjusted caches in place, manifest refreshed —
same mechanics and rationale as fetch_smallcap_slice.py. Ratio-near
gaps in the already-adjusted bars are real moves, listed, never
adjusted.

Usage:
    python3 fetch_thincap_slice.py [--select-only]
--select-only stops after selection + spread measurement and prints
both; it touches no cache and writes no file. Keys come from
~/TOOLS.md via trade.py; nothing secret is printed. The script
writes only worktree files; it never touches state.json or the
live checkout.
"""
import argparse
import datetime
import json
import math
import os
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fetch_smallcap_slice as fss  # noqa: E402
from cache_freshness import MANIFEST, check_adjusted_cache, write_manifest  # noqa: E402
from screen import (MIN_SLICE_DOLLAR_ADV, MIN_SLICE_PRICE,  # noqa: E402
                    load_slice, load_universe, passes_liquidity_floor)

HERE = os.path.dirname(os.path.abspath(__file__))
UNIVERSE = os.path.join(HERE, 'universe.txt')
SMALLCAP_FILE = os.path.join(HERE, 'universe_smallcap.txt')
SLICE_FILE = os.path.join(HERE, 'universe_thincap.txt')
RAW_CACHE = os.path.join(HERE, 'bars_cache_2024_2026.json')
ADJ_CACHE = os.path.join(HERE, 'bars_cache_2024_2026_adj.json')

SLICE_SIZE = 200
BAND_MIN_ADV = 5_000_000.0    # the #92 floor, inclusive
BAND_MAX_ADV = 50_000_000.0   # band top, exclusive above this
ADMISSION_ADV_WINDOW = fss.ADMISSION_ADV_WINDOW
CACHE_START = fss.CACHE_START
CACHE_END = fss.CACHE_END
RECENT_DAYS = fss.RECENT_DAYS


def log(*a):
    print(*a, flush=True)


# --- Corwin-Schultz spread estimator (pure, offline-testable) ---------

def corwin_schultz_spread(bars):
    """Mean Corwin-Schultz full-spread estimate (fraction of price).

    `bars` are Alpaca bar dicts (oldest first) with 'h'/'l'. For each
    pair of consecutive days: beta = sum of ln(H/L)^2 over the two
    days, gamma = ln(H2/L2)^2 with H2/L2 the two-day high/low,
    alpha = (sqrt(2*beta) - sqrt(beta)) / (3 - 2*sqrt(2))
            - sqrt(gamma / (3 - 2*sqrt(2))),
    spread = 2*(e^alpha - 1) / (1 + e^alpha). Negative alpha (the
    estimator's known failure mode on quiet pairs) truncates to a
    zero spread for that pair, per the paper. Returns None with
    fewer than 2 usable bars.
    """
    pairs = []
    denom = 3.0 - 2.0 * math.sqrt(2.0)
    for i in range(1, len(bars)):
        b0, b1 = bars[i - 1], bars[i]
        if min(b0['h'], b0['l'], b1['h'], b1['l']) <= 0:
            continue
        beta = (math.log(b0['h'] / b0['l']) ** 2
                + math.log(b1['h'] / b1['l']) ** 2)
        gamma = math.log(max(b0['h'], b1['h'])
                         / min(b0['l'], b1['l'])) ** 2
        alpha = ((math.sqrt(2.0 * beta) - math.sqrt(beta)) / denom
                 - math.sqrt(gamma / denom))
        if alpha <= 0:
            pairs.append(0.0)
        else:
            e = math.exp(alpha)
            pairs.append(2.0 * (e - 1.0) / (1.0 + e))
    if not pairs:
        return None
    return sum(pairs) / len(pairs)


def thincap_half_spread_bps(band_median_full_spread_bp):
    """Rule (stated before any walk-forward run): half the
    band-median quoted full spread in bp, rounded UP to the
    nearest 5bp, floored at the #92 15bp."""
    half_bps = band_median_full_spread_bp / 2.0
    return max(15.0, math.ceil(half_bps / 5.0) * 5.0)


QUOTE_START = '2026-12-11T18:00:00Z'  # last trading day, 13:00 ET
QUOTE_END = '2026-12-11T18:05:00Z'
QUOTE_CAP_PER_SYMBOL = 200


def quoted_spread_bp(quote):
    """Two-sided quoted spread in bp of mid, or None."""
    bp, ap = quote.get('bp') or 0, quote.get('ap') or 0
    if bp <= 0 or ap <= bp:
        return None
    return (ap - bp) / ((ap + bp) / 2.0) * 10000.0


def fetch_quoted_spreads(symbols, batch=50):
    """Median quoted spread (bp) per symbol from the SIP sample
    window. Batches symbols, follows pagination, caps the sample
    at QUOTE_CAP_PER_SYMBOL quotes per name (earliest in window).
    Returns {sym: median_bp} for names with any two-sided quote."""
    import urllib.parse
    import trade
    samples = {s: [] for s in symbols}
    for i in range(0, len(symbols), batch):
        chunk = symbols[i:i + batch]
        token = None
        while True:
            path = ('/v2/stocks/quotes?symbols='
                    + urllib.parse.quote(','.join(chunk))
                    + f'&start={QUOTE_START}&end={QUOTE_END}'
                    + '&limit=10000&feed=sip')
            if token:
                path += '&page_token=' + urllib.parse.quote(token)
            data = trade.data_api(path)
            for sym, qlist in (data.get('quotes', {}) or {}).items():
                if sym not in samples:
                    continue
                for q in qlist:
                    if len(samples[sym]) >= QUOTE_CAP_PER_SYMBOL:
                        break
                    v = quoted_spread_bp(q)
                    if v is not None:
                        samples[sym].append(v)
            token = data.get('next_page_token')
            if not token or all(len(samples[s]) >= QUOTE_CAP_PER_SYMBOL
                                for s in chunk):
                break
        log(f'  quoted spreads {i + len(chunk)}/{len(symbols)} symbols')
    return {s: statistics.median(v) for s, v in samples.items() if v}


def median_read(values_bp):
    """Median/quartiles summary of per-name spread values (bp)."""
    vals = sorted(values_bp)
    if not vals:
        return None
    return {'n': len(vals), 'median_bp': statistics.median(vals),
            'q1_bp': vals[len(vals) // 4],
            'q3_bp': vals[(3 * len(vals)) // 4]}


# --- Selection ---------------------------------------------------------

def select_band(candidates, recent_bars, now=None):
    """Apply floor + band, rank by dollar ADV, keep top SLICE_SIZE.

    Returns (selected, stats, band) where band is every floor-passing
    name inside $5-50M as (sym, adv) in rank order (the spread
    measurement runs on the whole band, before the cap)."""
    passed, failed_floor, no_data, above_band = [], [], [], []
    for sym in candidates:
        bars = recent_bars.get(sym) or []
        if len(bars) < ADMISSION_ADV_WINDOW:
            no_data.append(sym)
            continue
        if not passes_liquidity_floor(
                bars, min_price=MIN_SLICE_PRICE,
                min_dollar_adv=MIN_SLICE_DOLLAR_ADV,
                window=ADMISSION_ADV_WINDOW, symbol=sym, now=now):
            failed_floor.append(sym)
            continue
        adv = fss.dollar_adv(bars, ADMISSION_ADV_WINDOW, sym,
                             now=now)
        if adv > BAND_MAX_ADV:
            above_band.append(sym)
            continue
        passed.append((sym, adv))
    passed.sort(key=lambda x: -x[1])
    selected = [sym for sym, _ in passed[:SLICE_SIZE]]
    stats = {'candidates': len(candidates), 'band': len(passed),
             'failed_floor': len(failed_floor),
             'above_band': len(above_band),
             'no_data': len(no_data),
             'adv_min': passed[min(SLICE_SIZE, len(passed)) - 1][1]
             if passed else 0.0,
             'adv_max': passed[0][1] if passed else 0.0,
             'band_adv_min': passed[-1][1] if passed else 0.0}
    return selected, stats, passed


def spread_read(symbols, recent_bars):
    """Corwin-Schultz full-spread estimates for `symbols`: median and
    quartiles in bp, over names with enough bars."""
    vals = []
    for sym in symbols:
        bars = recent_bars.get(sym) or []
        if len(bars) < ADMISSION_ADV_WINDOW:
            continue
        s = corwin_schultz_spread(bars[-ADMISSION_ADV_WINDOW:])
        if s is not None:
            vals.append(s * 10000.0)
    if not vals:
        return None
    vals.sort()
    return {'n': len(vals), 'median_bp': statistics.median(vals),
            'q1_bp': vals[len(vals) // 4],
            'q3_bp': vals[(3 * len(vals)) // 4]}


# --- Cache merge + slice file ------------------------------------------

def merge_bars(new_bars, raw_path=RAW_CACHE, adj_path=ADJ_CACHE,
               manifest_path=MANIFEST):
    """Merge already-split-adjusted bars into both caches (worktree
    only), refresh the manifest. Mirrors
    fetch_smallcap_slice.merge_slice_bars with issue-101 provenance."""
    with open(raw_path) as f:
        raw = json.load(f)
    with open(adj_path) as f:
        adj = json.load(f)
    try:
        with open(manifest_path) as f:
            splits_adjusted = json.load(f).get('splits_adjusted', 0)
    except (OSError, ValueError):
        splits_adjusted = 0
    prov = {
        'issue': 101,
        'fetched_at': datetime.datetime.now(
            datetime.timezone.utc).isoformat(),
        'source': ('Alpaca /v2/stocks/bars, adjustment=split, '
                   f'{CACHE_START} -> {CACHE_END}'),
        'symbols': sorted(new_bars),
        'count': len(new_bars),
    }
    for cache in (raw, adj):
        for sym, bars in new_bars.items():
            cache['symbols'][sym] = [list(b) for b in bars]
        cache['universe_slice_added'] = prov
    with open(raw_path, 'w') as f:
        json.dump(raw, f)
    with open(adj_path, 'w') as f:
        json.dump(adj, f)
    write_manifest(raw_path, adj_path, manifest_path,
                   splits_adjusted=splits_adjusted)
    return prov


def verify_merged(adj_path, slice_syms):
    """Check the merged adjusted cache: every slice symbol present
    with sorted bars inside the cache window. A stale last bar is
    reported, not fatal — delisted/acquired names (e.g. PCRX, last
    bar 2026-11-16) legitimately stop trading inside the window,
    and the walk-forward simply never sees them after that date.
    Returns coverage stats including the stale list."""
    with open(adj_path) as f:
        cache = json.load(f)
    syms = cache['symbols']
    missing = [s for s in slice_syms if s not in syms]
    counts, stale = [], []
    for s in slice_syms:
        bars = syms.get(s) or []
        counts.append(len(bars))
        dates = [b[0] for b in bars]
        assert dates == sorted(dates), f'{s}: bars not sorted'
        assert not bars or bars[0][0] >= CACHE_START, f'{s}: early bar'
        if bars and bars[-1][0] < '2026-12-01':
            stale.append((s, bars[-1][0]))
    counts.sort()
    return {'symbols': len(syms), 'missing': missing, 'stale': stale,
            'bars_min': counts[0] if counts else 0,
            'bars_median': counts[len(counts) // 2] if counts else 0,
            'bars_max': counts[-1] if counts else 0}


def write_slice_file(symbols, stats, spread, path=SLICE_FILE):
    header = (
        '# Thin-cap second slice — issue #101\n'
        '# Source: S&P MidCap 400 + S&P SmallCap 600 constituents\n'
        '# (Wikipedia, List_of_S%26P_400_companies /\n'
        '# List_of_S%26P_600_companies), minus universe.txt, minus\n'
        '# the #92 slice (universe_smallcap.txt). Liquidity floor\n'
        '# (60-bar admission window):\n'
        '# last completed close >= $5.00, trailing-60-bar mean daily dollar\n'
        '# volume >= $5M; band: dollar ADV $5M-$50M/day. Ranked by\n'
        '# trailing-60-bar dollar ADV; top 200 kept, in rank order.\n'
        f"# Candidates: {stats['candidates']}; in band: "
        f"{stats['band']}; above band: {stats['above_band']}; "
        f"failed floor: {stats['failed_floor']}; "
        f"no usable bars: {stats['no_data']}.\n"
        f"# Kept dollar-ADV range: ${stats['adv_max']:,.0f} down to "
        f"${stats['adv_min']:,.0f}/day.\n"
        f"# Band quoted-spread read (median full spread "
        f"{spread['median_bp']:.1f}bp over {spread['n']} band names, "
        f"SIP sample; see fetch_thincap_slice.py).\n"
        '# Bars: split-adjusted Alpaca 2023-11-01 -> 2026-12-04,\n'
        '# merged into the worktree caches for the walk-forward\n'
        '# comparison (backtest-issue101-thincap-slice.md). That\n'
        '# report\'s verdict is DEGRADE, so this slice does NOT\n'
        '# ship: screen.py does not load this file. It is kept\n'
        '# only as the record of the tested slice.\n'
    )
    with open(path, 'w') as f:
        f.write(header)
        for sym in symbols:
            f.write(sym + '\n')
    return path


# --- Main ---------------------------------------------------------------

def main(argv=None, clock=None):
    ap = argparse.ArgumentParser(
        description='Build the issue #101 $5-50M ADV band slice.')
    ap.add_argument('--select-only', action='store_true',
                    help='stop after selection + spread measurement; '
                         'do not fetch full bars or touch the caches')
    args = ap.parse_args(argv)

    log('1. Wikipedia constituent lists ...')
    tickers = []
    for page in fss.WIKI_PAGES:
        got = fss.fetch_wikipedia_tickers(page)
        log(f'  {page}: {len(got)} tickers')
        tickers.extend(got)
    log(f'  total listed: {len(tickers)}')

    log('2. Dedupe against universe + #92 slice ...')
    current = set(load_universe(UNIVERSE)) | set(load_slice(SMALLCAP_FILE))
    candidates = []
    for sym in tickers:
        if sym in current or '/' in sym:
            continue
        if sym not in candidates:
            candidates.append(sym)
    log(f'  candidates after dedupe: {len(candidates)}')

    smallcap = load_slice(SMALLCAP_FILE)
    log('3. Recent bars for candidates + #92 slice (calibration) ...')
    start = (datetime.datetime.now(datetime.timezone.utc)
             - datetime.timedelta(days=RECENT_DAYS)).strftime(
                 '%Y-%m-%dT00:00:00Z')
    recent = fss.fetch_bars(candidates + smallcap, start)

    log('4. Floor + band + top %d ...' % SLICE_SIZE)
    # Pin now ONCE for the whole selection (issue #195), as in
    # fetch_smallcap_slice.main: every symbol's floor/band split uses
    # this instant even if the run straddles the 16:00 ET close.
    now = clock() if clock is not None else datetime.datetime.now(
        datetime.timezone.utc)
    selected, stats, band = select_band(candidates, recent, now=now)
    log(f"  in band: {stats['band']}; above band: "
        f"{stats['above_band']}; failed floor: "
        f"{stats['failed_floor']}; no usable bars: {stats['no_data']}")
    log(f"  kept dollar-ADV range: ${stats['adv_max']:,.0f} down to "
        f"${stats['adv_min']:,.0f}/day")
    log('  selected: ' + ', '.join(selected[:10])
        + (' ...' if len(selected) > 10 else ''))

    log('5. Spread measurement ...')
    log('  Corwin-Schultz cross-check (recent 60 bars):')
    for label, syms in (('band (all)', [s for s, _ in band]),
                        ('kept top-200', selected),
                        ('#92 slice (calibration)', smallcap)):
        r = spread_read(syms, recent)
        log(f"    {label}: n={r['n']} median full spread "
            f"{r['median_bp']:.1f}bp (q1 {r['q1_bp']:.1f}, "
            f"q3 {r['q3_bp']:.1f})")
    log(f'  Quoted spreads (SIP {QUOTE_START}..{QUOTE_END}):')
    quoted = fetch_quoted_spreads([s for s, _ in band] + smallcap)
    band_spread = median_read([quoted[s] for s, _ in band if s in quoted])
    kept_spread = median_read([quoted[s] for s in selected if s in quoted])
    small_spread = median_read([quoted[s] for s in smallcap if s in quoted])
    for label, r in (('band (all)', band_spread),
                     ('kept top-200', kept_spread),
                     ('#92 slice (calibration)', small_spread)):
        log(f"    {label}: n={r['n']} median quoted full spread "
            f"{r['median_bp']:.1f}bp (q1 {r['q1_bp']:.1f}, "
            f"q3 {r['q3_bp']:.1f})")
    half = thincap_half_spread_bps(band_spread['median_bp'])
    log(f'  rule -> thincap half-spread {half:.0f}bp')
    if args.select_only:
        log('  --select-only: stopping here.')
        return 0

    log('6. Full-window bars for band slice + #92 slice ...')
    end = (datetime.datetime.strptime(CACHE_END, '%Y-%m-%d')
           + datetime.timedelta(days=1)).strftime('%Y-%m-%dT00:00:00Z')
    full = fss.fetch_bars(selected + smallcap,
                          CACHE_START + 'T00:00:00Z', end=end)
    missing = [s for s in selected + smallcap if s not in full]
    if missing:
        raise SystemExit(f'no full bars for: {missing}')
    new_bars = {s: fss.to_cache_bars(full[s])
                for s in selected + smallcap}

    log('7. Ratio-near gap check on the adjusted bars ...')
    gaps = fss.ratio_near_gaps(new_bars)
    log(f'  ratio-near gaps (REAL moves, never adjusted): {len(gaps)}')
    for sym, d, r in gaps[:20]:
        log(f'    {sym} {d} x{r}')

    log('8. Merge into the worktree caches + refresh manifest ...')
    prov = merge_bars(new_bars)
    log(f"  merged {prov['count']} symbols; manifest refreshed")
    check_adjusted_cache()
    cov = verify_merged(ADJ_CACHE, selected + smallcap)
    log(f"  cache now holds {cov['symbols']} symbols; slice bars "
        f"min/median/max: {cov['bars_min']}/{cov['bars_median']}/"
        f"{cov['bars_max']}; missing: {cov['missing']}")
    log(f"  stale last bars (delisted/halted names, kept as-is): "
        f"{cov['stale']}")
    if cov['missing']:
        raise SystemExit(f"merged cache is missing: {cov['missing']}")

    log('9. Write the slice file ...')
    write_slice_file(selected, stats, band_spread)
    log(f'  wrote {SLICE_FILE} ({len(selected)} symbols)')
    log('Done.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
