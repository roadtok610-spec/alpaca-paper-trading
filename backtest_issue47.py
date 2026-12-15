#!/usr/bin/env python3
"""Issue #47 Phase 1: extend the Alpaca bars cache to the 2016 floor.

CORRECTED FLOOR (Dec 8, 2026 — supersedes the Dec 7 finding): the
Alpaca free (default/IEX) feed goes back to 2016-01-04, NOT 2020-07-27.
Verified live Dec 8: SPY/AAPL/MSFT each return 1,258 bars for
2016-01-01..2020-12-31 starting 2016-01-04, 252 bars in 2016, and 0
bars in 2015. The Dec 7 '111 bars from Jul 27' measurement was wrong
(how it went wrong is unknown — it is not reproduced by a direct bars
query). The old 'history to 2016' claim was right after all. Alpaca
alone therefore extends the window from 3y to ~11y, no new key; Tiingo
(Phase 2) is now needed only for pre-2016 data, not 2010-2020. The
3-year cache (Jan 2024-Dec 2026) covered a single regime cycle, which
is part of why the DSR/PBO check (issue #20) found no evidence beyond
chance. This script fetches the full Alpaca window, split-adjusts it,
and runs the D1 and V-A simulations on the extended window.

Phase 2 (Tiingo pre-2016) lives in fetch_tiingo.py; its overlap check
(`python3 fetch_tiingo.py --verify`) must pass before any Tiingo bars
are trusted. The Tiingo batch backfill is rate-limited (50/hour,
500 symbols/month) and spans ~2 months, so it is a separate, resumable
process — not part of this script.

Usage:
  python3 backtest_issue47.py --fetch     # Alpaca 2016-01-01..2026-12-05
                                            # -> bars_cache_2016_2026.json
                                            # + split-adjusted + manifest
  python3 backtest_issue47.py --simulate  # reproduce D1/V-A on the
                                            # 2024-2026 slice (asserts
                                            # the published numbers),
                                            # then run the full
                                            # 2016-2026 window; writes
                                            # backtest-issue47-dataset.md
  python3 backtest_issue47.py --repair    # re-fetch a symbol the
                                            # chunked fetch dropped
                                            # (DOW, Dec 8) and re-adjust
  python3 backtest_issue47.py             # fetch if no cache, then run

Pure simulation: places NO orders, calls no order endpoints. The fetch
uses the Alpaca paper keys from ~/TOOLS.md via trade.py. The 2016
cache files are gitignored working data (like the 2024 cache); the
report and this script are the committed artifacts. The SQLite build
for the 2016 cache (`python3 cache_to_sqlite.py --cache
bars_cache_2016_2026_adj.json`) runs after this branch rebases onto
main (the SQLite layer is PR #56, which this branch predates).
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import adjust_splits  # noqa: E402
import backtest_walkforward as wf  # noqa: E402
import backtest_walkforward_combined as bw  # noqa: E402
from cache_freshness import verify_or_exit  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
RAW_CACHE = os.path.join(HERE, 'bars_cache_2016_2026.json')
ADJ_CACHE = os.path.join(HERE, 'bars_cache_2016_2026_adj.json')
MANIFEST = os.path.join(HERE, 'bars_cache_2016_2026_adj.manifest.json')
DETECTED = os.path.join(HERE, 'splits_detected_2016_2026.json')
REPORT = os.path.join(HERE, 'backtest-issue47-dataset.md')
TRADELOG_D1 = os.path.join(HERE, 'backtest-issue47-d1-2016-2026-trades.csv')
TRADELOG_VA = os.path.join(HERE, 'backtest-issue47-va-2016-2026-trades.csv')

# Alpaca floor (corrected Dec 8, verified live): first bar 2016-01-04.
# Fetch from Jan 1 so the warm-up bars exist; the sim starts at the floor.
FETCH_START = '2016-01-01T00:00:00Z'
FETCH_END = '2026-12-05T00:00:00Z'
FULL_START = '2016-01-04'
FULL_END = '2026-12-04'
SLICE_START = '2024-01-01'
SLICE_END = '2026-12-04'

# Published numbers (issues #8/#28) — the 2024-2026 slice of the new
# cache must reproduce these exactly, or the new cache is not a
# superset of the old one and the full-window run is invalid.
D1_END = 2613.04
D1_REALIZED = 613.91
D1_BUYS = 1078
VA_END = 3298.14
VA_REALIZED = 1322.04
VA_BUYS = 1029


def cache_stats(cache):
    """(n_symbols, first_date, last_date, total_rows) for a loaded cache
    dict. Pure helper, unit-tested."""
    syms = cache['symbols']
    first, last, rows = None, None, 0
    for bars in syms.values():
        rows += len(bars)
        if bars:
            d0, d1 = bars[0][0], bars[-1][0]
            first = d0 if first is None or d0 < first else first
            last = d1 if last is None or d1 > last else last
    return len(syms), first, last, rows


def summary_row(label, s):
    """One markdown table row for a summarized run. Pure helper."""
    return ('| %s | $%.2f | $%+.2f | %.2f | %.2f%% | %d | %.1f%% |' % (
        label, s['end_val'], s['realized'], s['pf'],
        s['max_dd'] * 100, s['n_buys'], s['win_rate'] * 100))


def by_year_lines(res):
    """Markdown lines for realized P&L by exit year. Pure helper."""
    years = {}
    for c in res['closed']:
        y = c['exit_date'][:4]
        years.setdefault(y, {'realized': 0.0, 'closed': 0})
        years[y]['realized'] += c['realized']
        years[y]['closed'] += 1
    out = ['| Year | Closed | Realized P&L |',
           '|---|---:|---:|']
    for y in sorted(years):
        out.append('| %s | %d | $%+.2f |' % (
            y, years[y]['closed'], years[y]['realized']))
    return out


# Issue #178: report conclusions below are built from their inputs
# (the actual trade logs, the detected-splits record, the overlap
# check figures) instead of asserting the recorded outcome.

def overlap_clause(symbols=('AAPL', 'MSFT', 'SPY'),
                   overlap_days=776, max_raw_diff=None,
                   max_adj_diff=None):
    """Tiingo/Alpaca overlap-verification clause. Defaults are the
    recorded live check (fetch_tiingo.py --verify, which needs the
    Tiingo token and so is not re-run by simulate()); pass a fresh
    check's figures and the passes/agree-to-the-cent wording is
    recomputed against verify_overlap's $0.01 threshold. A diff of
    None means the recorded pass (both diffs under a cent)."""
    if isinstance(overlap_days, dict):
        days = [overlap_days[s] for s in symbols]
    else:
        days = [overlap_days] * len(symbols)
    if len(set(days)) == 1:
        days_clause = '%d overlap days each' % days[0]
    else:
        days_clause = ', '.join(
            '%s %d overlap days' % (s, d)
            for s, d in zip(symbols, days))
    diffs = [d for d in (max_raw_diff, max_adj_diff)
             if d is not None]
    if days and min(days) > 0 and all(d < 0.01 for d in diffs):
        return ('overlap verification passes (%s, %s, raw and '
                'adjusted closes agree to the cent)'
                % ('/'.join(symbols), days_clause))
    return ('overlap verification does NOT pass (%s, %s, max raw '
            'diff %s, max adjusted diff %s — at or above the $0.01 '
            'cent threshold, or no overlap)'
            % ('/'.join(symbols), days_clause,
               ('$%.4f' % max_raw_diff)
               if max_raw_diff is not None else 'unrecorded',
               ('$%.4f' % max_adj_diff)
               if max_adj_diff is not None else 'unrecorded'))


def exe_seam_line(runs, seam_date='2020-04-15'):
    """Ticker-reuse limitation bullet, with the held-across-the-
    jump claim checked against the actual runs (issue #178).
    runs is an iterable of (label, simulate-result) pairs; a
    position counts as held across the seam when it was entered
    before seam_date and exited on/after it (or is still open)."""
    spanning = []
    for label, res in runs:
        for c in res.get('closed', []):
            if (c['sym'] == 'EXE'
                    and c['entry_date'] < seam_date <= c['exit_date']):
                spanning.append('%s %s→%s' % (label, c['entry_date'],
                                              c['exit_date']))
        pos = res.get('positions', {}).get('EXE')
        if pos is not None and pos['entry_date'] < seam_date:
            spanning.append('%s %s→open' % (label,
                                            pos['entry_date']))
    head = ('- Ticker reuse: EXE stitches two different companies '
            '— ~$0.15 penny-stock bars (100M+ volume) before Apr '
            '15, 2020, then ~$19 after a 147x overnight jump, plus '
            'zero-volume flat $11.85 bars Feb 1-9, 2021. ')
    tail = (' — but any symbol-level analysis on EXE, or on other '
            'reused tickers, must treat the seam as a break, not a '
            'price move.')
    if not spanning:
        return (head + 'No position was held across the jump in '
                'either run (checked in the trade logs), so '
                'realized P&L is unaffected' + tail)
    return (head + 'A position WAS held across the jump (checked '
            'in the trade logs: %s), so realized P&L IS affected '
            'by the seam and the EXE contribution must not be '
            'trusted' % ', '.join(spanning) + tail)


def splits_line(splits):
    """Split-adjustments bullet; the GE parenthetical is emitted
    only when that split is in the detected record."""
    ge = any(s.get('symbol') == 'GE' and s.get('date') == '2021-08-02'
             and s.get('ratio') == 8 for s in splits)
    if ge:
        return ('- %d splits detected and adjusted (including GE '
                '1:8 reverse split 2021-08-02 — the ratio list '
                'gained 8 and 1/8 for this cache; see '
                '`adjust_splits.py`).' % len(splits))
    return ('- %d splits detected and adjusted (see '
            '`adjust_splits.py`).' % len(splits))


def sqlite_line(db_exists):
    """SQLite limitation bullet, gated on whether bars.db is
    actually present (its presence alone does not prove it was
    built from the 2016 cache)."""
    if not db_exists:
        return ('- SQLite: the 2016 cache has not been built into '
                '`bars.db` yet — that step runs after this branch '
                'rebases onto main (PR #56 layer): `python3 '
                'cache_to_sqlite.py --cache '
                'bars_cache_2016_2026_adj.json`. The JSON cache is '
                'the source of truth and is cheap to re-fetch from '
                'Alpaca.')
    return ('- SQLite: `bars.db` exists in the worktree; whether '
            'it was built from the 2016 cache is not checked by '
            'this script — rebuild it with `python3 '
            'cache_to_sqlite.py --cache '
            'bars_cache_2016_2026_adj.json` if it predates that '
            'cache. The JSON cache is the source of truth and is '
            'cheap to re-fetch from Alpaca.')


def universe_symbols(universe_path=None):
    """Universe symbols, in the same form as backtest_walkforward's
    fetch (one per line, comments skipped, plus SPY). Pure helper."""
    path = universe_path or os.path.join(HERE, 'universe.txt')
    syms = []
    with open(path) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith('#'):
                syms.append(line)
    return sorted(set(syms) | {'SPY'})


def repair_missing(raw_cache_path, fetch_stock_bars=None,
                   fetch_crypto_bars=None):
    """Re-fetch any universe symbol absent from the raw cache and merge
    it in. The multi-symbol bars endpoint silently dropped DOW on the
    2016 fetch (its chunk returned 519 of 520 stocks); a single-symbol
    query returns DOW's full 2,747 bars, so the loss is in the chunked
    request, not the data. Returns the repaired symbols (empty when
    nothing was missing). Raises RuntimeError if a symbol is still
    missing afterwards — a silent hole in the cache must never reach a
    simulation."""
    # The injected fetch functions read these module globals for the
    # window; set them here (not just in fetch()) so --repair fetches
    # the full window too. (Dec 8: the first --repair ran with the
    # walkforward defaults 2023-11-01.. and merged a truncated DOW.)
    wf.FETCH_START = FETCH_START
    wf.FETCH_END = FETCH_END
    with open(raw_cache_path) as f:
        cache = json.load(f)
    syms = universe_symbols()
    missing = [s for s in syms if s not in cache['symbols']]
    if not missing:
        return []
    fetch_stock_bars = fetch_stock_bars or wf.fetch_stock_bars
    fetch_crypto_bars = fetch_crypto_bars or wf.fetch_crypto_bars
    stocks = [s for s in missing if '/' not in s]
    cryptos = [s for s in missing if '/' in s]
    repaired = {}
    if stocks:
        repaired.update(fetch_stock_bars(stocks))
    if cryptos:
        repaired.update(fetch_crypto_bars(cryptos))
    for s, bars in repaired.items():
        cache['symbols'][s] = wf.compact(bars)
    still = [s for s in syms if s not in cache['symbols']]
    if still:
        raise RuntimeError(
            'symbols still missing after repair: %s' % ', '.join(still))
    with open(raw_cache_path, 'w') as f:
        json.dump(cache, f)
    return sorted(repaired)


def adjust():
    """Split-adjust the raw cache (writes the adjusted cache, the
    detected-splits record, and the provenance manifest)."""
    splits, gaps, _manifest = adjust_splits.adjust(
        src=RAW_CACHE, dst=ADJ_CACHE, detected=DETECTED,
        manifest_path=MANIFEST)
    wf.log('adjusted: %d splits, %d untouched gap events'
           % (len(splits), len(gaps)))
    for sym, date, ratio, err in splits:
        wf.log('  SPLIT %s %s x%.4g (%.1f%% off clean ratio)'
               % (sym, date, ratio, err))
    for sym, date, r in gaps:
        wf.log('  GAP (untouched) %s %s r=%.4f' % (sym, date, r))


def fetch():
    """Fetch the full Alpaca window and split-adjust it."""
    wf.FETCH_START = FETCH_START
    wf.FETCH_END = FETCH_END
    wf.RAW_CACHE = RAW_CACHE
    wf.log('fetching Alpaca bars %s..%s ...' % (FETCH_START, FETCH_END))
    wf.fetch_all()
    repaired = repair_missing(RAW_CACHE)
    if repaired:
        wf.log('repaired missing symbols (chunked fetch dropped them): %s'
               % ', '.join(repaired))
    wf.log('split-adjusting ...')
    adjust()


def simulate(overlap=None):
    """Reproduce D1/V-A on the 2024-2026 slice, then run the full
    2016-2026 window. Returns the report lines. overlap, when
    given, is a dict of fresh fetch_tiingo --verify figures for
    overlap_clause(); the default is the recorded check."""
    verify_or_exit(ADJ_CACHE, raw_path=RAW_CACHE, adj_path=ADJ_CACHE,
                   manifest_path=MANIFEST)
    with open(ADJ_CACHE) as f:
        cache = json.load(f)
    n_syms, first, last, rows = cache_stats(cache)
    bw.log('2016 cache: %d symbols, %s..%s, %d rows'
           % (n_syms, first, last, rows))

    # One precompute over the full window serves both runs: simulate()
    # takes its own sim_start/sim_end, and the score maps cover every
    # day in the precompute window.
    bw.SIM_START = FULL_START
    bw.SIM_END = FULL_END
    bw.log('precomputing (scores, ATR maps) over %s..%s ...'
           % (FULL_START, FULL_END))
    pre = bw.precompute(cache)

    bw.log('D1 baseline on the 2024-2026 slice (reproduction check) ...')
    d1_slice = bw.simulate(pre, SLICE_START, SLICE_END,
                           skip_over_cap=True, label='D1')
    s_d1 = bw.summarize(d1_slice)
    assert abs(s_d1['end_val'] - D1_END) < 0.05, \
        'D1 slice end $%.2f != published $%.2f' % (s_d1['end_val'], D1_END)
    assert abs(s_d1['realized'] - D1_REALIZED) < 1.0, \
        'D1 slice realized $%.2f != published $%.2f' % (
            s_d1['realized'], D1_REALIZED)
    assert s_d1['n_buys'] == D1_BUYS, \
        'D1 slice buys %d != published %d' % (s_d1['n_buys'], D1_BUYS)
    bw.log('D1 slice reproduced: end $%.2f, realized $%.2f, %d buys — OK'
           % (s_d1['end_val'], s_d1['realized'], s_d1['n_buys']))

    bw.log('V-A on the 2024-2026 slice (reproduction check) ...')
    va_slice = bw.simulate(pre, SLICE_START, SLICE_END,
                           skip_over_cap=True, label='V-A no-chand',
                           use_chand=False)
    s_va = bw.summarize(va_slice)
    assert abs(s_va['end_val'] - VA_END) < 0.05, \
        'V-A slice end $%.2f != published $%.2f' % (s_va['end_val'], VA_END)
    assert abs(s_va['realized'] - VA_REALIZED) < 1.0, \
        'V-A slice realized $%.2f != published $%.2f' % (
            s_va['realized'], VA_REALIZED)
    assert s_va['n_buys'] == VA_BUYS, \
        'V-A slice buys %d != published %d' % (s_va['n_buys'], VA_BUYS)
    bw.log('V-A slice reproduced: end $%.2f, realized $%.2f, %d buys — OK'
           % (s_va['end_val'], s_va['realized'], s_va['n_buys']))

    bw.log('D1 on the full window %s..%s ...' % (FULL_START, FULL_END))
    d1_full = bw.simulate(pre, FULL_START, FULL_END,
                          skip_over_cap=True, label='D1')
    s_d1f = bw.summarize(d1_full)
    bw.log('D1 full: end $%.2f, realized $%.2f, %d buys'
           % (s_d1f['end_val'], s_d1f['realized'], s_d1f['n_buys']))

    bw.log('V-A on the full window %s..%s ...' % (FULL_START, FULL_END))
    va_full = bw.simulate(pre, FULL_START, FULL_END,
                          skip_over_cap=True, label='V-A no-chand',
                          use_chand=False)
    s_vaf = bw.summarize(va_full)
    bw.log('V-A full: end $%.2f, realized $%.2f, %d buys'
           % (s_vaf['end_val'], s_vaf['realized'], s_vaf['n_buys']))

    bw.write_tradelog(TRADELOG_D1, d1_full['events'])
    bw.write_tradelog(TRADELOG_VA, va_full['events'])

    lines = []
    lines.append('# Issue #47 Phase 1: Alpaca cache extended to Jan 2016')
    lines.append('')
    lines.append('Alpaca free (default/IEX) history floor is 2016-01-04 '
                 '(corrected Dec 8, 2026 — the Dec 7 finding of 2020-07-27 '
                 'was wrong; SPY/AAPL/MSFT each return 1,258 bars for '
                 '2016-2020 starting 2016-01-04, 0 bars in 2015). The '
                 '3-year cache (Jan 2024-Dec 2026) covered a single regime '
                 'cycle; this extends the window to ~11 years. Phase 2 '
                 '(Tiingo pre-2016) is separate: '
                 'see fetch_tiingo.py; '
                 + overlap_clause(**(overlap or {})) + '.')
    lines.append('')
    lines.append('## Cache')
    lines.append('')
    lines.append('- Raw: `bars_cache_2016_2026.json` (Alpaca fetch '
                 '%s..%s, feed recorded in the file)' % (
                     FETCH_START, FETCH_END))
    lines.append('- Adjusted: `bars_cache_2016_2026_adj.json` '
                 '(split-adjusted by `adjust_splits.py`, manifest '
                 '`bars_cache_2016_2026_adj.manifest.json`)')
    lines.append('- Symbols: %d; date range %s..%s; %d bars total'
                 % (n_syms, first, last, rows))
    lines.append('- The 2024-2026 slice reproduces the published D1 and '
                 'V-A numbers exactly (asserted in this script before '
                 'any full-window result is trusted): D1 end $%.2f, '
                 'realized $%.2f, %d buys; V-A end $%.2f, realized '
                 '$%.2f, %d buys.' % (
                     s_d1['end_val'], s_d1['realized'], s_d1['n_buys'],
                     s_va['end_val'], s_va['realized'], s_va['n_buys']))
    lines.append('')
    lines.append('## Split adjustments')
    lines.append('')
    with open(DETECTED) as f:
        detected = json.load(f)
    gaps = detected['gaps_left_untouched']
    lines.append(splits_line(detected['splits_adjusted']))
    lines.append('- %d overnight gap events left untouched (not within 3%% '
                 'of a clean split ratio).' % len(gaps))
    extreme = [g for g in gaps
               if g['open_prev_close'] < 0.3 or g['open_prev_close'] > 3.0]
    if extreme:
        lines.append('')
        lines.append('Most extreme untouched gaps — review items, not '
                     'necessarily errors (spinoffs and real crashes look '
                     'the same as missed splits; the corporate-actions '
                     'cross-check is issue #2):')
        lines.append('')
        lines.append('| Symbol | Date | Open / prev close |')
        lines.append('|---|---|---:|')
        for g in sorted(extreme, key=lambda x: x['date']):
            lines.append('| %s | %s | %.4f |' % (
                g['symbol'], g['date'], g['open_prev_close']))
    lines.append('')
    lines.append('## Full-window results (%s..%s, score-only, no news gate)'
                 % (FULL_START, FULL_END))
    lines.append('')
    lines.append('Same rules as the D1/V-A runs on the 3-year window — '
                 'the harness is unchanged; only the cache and the sim '
                 'window differ. V-A is D1 with the Chandelier exit '
                 'removed (adopted Dec 7, issue #30).')
    lines.append('')
    lines.append('| System | End value | Realized P&L | Profit factor | '
                 'Max DD | Buys | Win rate |')
    lines.append('|---|---:|---:|---:|---:|---:|---:|')
    lines.append(summary_row('D1', s_d1f))
    lines.append(summary_row('V-A (no Chandelier)', s_vaf))
    lines.append('')
    lines.append(('How to read this comparison: the full-window run starts '
                 'in 2016 with $2,000, so its 2024-2026 trades are NOT the '
                 'same trades as the 3-year run (path dependence — '
                 'different cash and open positions by 2024). Do not '
                 'expect the by-year 2024-2026 rows below to sum to the '
                 'published 3-year realized P&L; the slice reproduction '
                 'above is the validity check, not the by-year sums. What '
                 'the full window does test is whether the V-A adoption '
                 '(decided Dec 7 on the 3-year window, where V-A beat D1 '
                 'by +$%.0f realized) still holds over eleven years and '
                 'three more regimes. If the gap narrows or reverses '
                 'here, the adoption is not confirmed by the longer '
                 'window — it is a 3-year-window result.')
                 % (VA_REALIZED - D1_REALIZED))
    lines.append('')
    lines.append('### D1 by exit year')
    lines.append('')
    lines.extend(by_year_lines(d1_full))
    lines.append('')
    lines.append('### V-A by exit year')
    lines.append('')
    lines.extend(by_year_lines(va_full))
    lines.append('')
    lines.append('Trade logs: `%s`, `%s`.' % (
        os.path.basename(TRADELOG_D1), os.path.basename(TRADELOG_VA)))
    lines.append('')
    lines.append('## Limitations (read before trusting the 11y numbers)')
    lines.append('')
    lines.append('- Score-only: the news gate cannot be replayed before '
                 '~Apr 2026 (Alpaca News history), so this is an upper '
                 'bound on trade frequency, as with the 3-year runs.')
    lines.append('- Survivorship bias: the universe is the CURRENT S&P '
                 '500 (plus the basket extras) applied to the past; names '
                 'that died since 2016 are missing, which flatters the '
                 'result.')
    lines.append('- The 2020-2022 stretch includes the COVID crash and '
                 'recovery and the 2022 bear market — regimes the 3-year '
                 'window never saw. A system that looks good on 2024-2026 '
                 'and bad here has not earned a live-rule change.')
    lines.append('- Early-window scores need 25 bars of history: no '
                 'position can be entered before early Feb 2016 even '
                 'though the window opens Jan 4.')
    lines.append(exe_seam_line((('D1', d1_full),
                                ('V-A', va_full))))
    lines.append(sqlite_line(
        os.path.exists(os.path.join(HERE, 'bars.db'))))
    lines.append('')
    return lines


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--fetch', action='store_true',
                    help='fetch the Alpaca 2016-2026 window and '
                         'split-adjust it')
    ap.add_argument('--simulate', action='store_true',
                    help='reproduce the 2024-2026 slice, run the full '
                         'window, write the report')
    ap.add_argument('--repair', action='store_true',
                    help='re-fetch any universe symbol missing from the '
                         'raw cache and rebuild the adjusted cache')
    args = ap.parse_args(argv)
    if args.repair:
        repaired = repair_missing(RAW_CACHE)
        wf.log('repaired missing symbols: %s'
               % (', '.join(repaired) if repaired else '(none)'))
        adjust()
        return 0
    if args.fetch:
        fetch()
    if args.simulate or (not args.fetch and not args.simulate):
        if not args.fetch and not os.path.exists(ADJ_CACHE):
            fetch()
        lines = simulate()
        with open(REPORT, 'w') as f:
            f.write('\n'.join(lines) + '\n')
        print('wrote %s' % REPORT)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
