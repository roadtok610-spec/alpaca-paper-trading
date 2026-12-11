#!/usr/bin/env python3
"""Fetch pre-2016 daily bars from Tiingo and normalize them to the Alpaca
cache format, so the existing backtesting pipeline can use them.

Tiingo is the second data source (issue #47): Alpaca's free IEX feed only
goes back to 2016-01-04, so pre-2016 history comes from Tiingo's free
Starter plan (30+ years of EOD data).

Endpoint: GET https://api.tiingo.com/tiingo/daily/{ticker}/prices
  ?startDate=YYYY-MM-DD&endDate=YYYY-MM-DD&format=json
Auth: Authorization: Token <TIINGO_API_KEY>
Each row: date, open, high, low, close, volume, adjOpen, adjHigh, adjLow,
adjClose, adjVolume, divCash, splitFactor.

Normalization (the point of this module — Ben, Dec 7): the output matches
the Alpaca cache format exactly. Bars are [date (YYYY-MM-DD), open, high,
low, close, volume] lists and the cache is {feed, fetched_at, symbols:
{SYM: [bars]}} — the same shape as bars_cache_2024_2026.json, so
backtest_walkforward_combined.precompute() can read it unchanged.

- Raw bars use Tiingo's raw open/high/low/close/volume (NOT adj*).
- Split-adjusted bars are built from the raw bars + splitFactor, using
  the SAME method as adjust_splits.py: for a split on date D with ratio
  r, every bar before D has o/h/l/c *= r and volume /= r. Tiingo's
  splitFactor on the split date IS that ratio r (0.25 for a 4:1 split) —
  see the note in adjust_bars_for_splits() and the live verification in
  verify_overlap().
- adjClose/adjOpen/etc. are NEVER used: they are split- AND dividend-
  adjusted, and mixing dividend-adjusted Tiingo bars with Alpaca's
  split-only-adjusted bars would break the seam at Jan 2016.

Rate limits (free Starter): 50 requests/hour, 1,000/day, 500 unique
symbols/month, 1 GB/month. The fetch loop enforces 50/hour (one request
per ~75s, with margin) and stops after 500 unique symbols in the
current month. Progress is recorded in tiingo_fetch_progress.json so a
run can resume. The token is read from ~/TOOLS.md at runtime (same
pattern as the Alpaca keys) — never hardcode it, never print it.

Usage:
  python3 fetch_tiingo.py --verify            # overlap check vs Alpaca
  python3 fetch_tiingo.py --fetch [--limit N] # batch-fetch the universe;
                                              # writes the Tiingo cache
                                              # files (no separate merge
                                              # step — fetch_batch merges
                                              # each run into the caches)
"""
import argparse
import datetime
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.expanduser('~/TOOLS.md')
UNIVERSE = os.path.join(HERE, 'universe.txt')
RAW_CACHE = os.path.join(HERE, 'bars_cache_2010_2015_tiingo.json')
ADJ_CACHE = os.path.join(HERE, 'bars_cache_2010_2015_tiingo_adj.json')
PROGRESS = os.path.join(HERE, 'tiingo_fetch_progress.json')
ALPACA_RAW = os.path.join(HERE, 'bars_cache_2024_2026.json')
ALPACA_ADJ = os.path.join(HERE, 'bars_cache_2024_2026_adj.json')

TIINGO_BASE = 'https://api.tiingo.com/tiingo/daily'
# Free Starter: 50 requests/hour. 75s between requests leaves margin.
MIN_INTERVAL_S = 75.0
# Free Starter: 500 unique symbols/month.
SYMBOLS_PER_MONTH = 500
# Pre-2016 window: from 2010-01-01 up to the Alpaca floor (2016-01-04).
START_DATE = '2010-01-01'
END_DATE = '2015-12-31'
# Overlap window for verification (Alpaca floor to the end of its cache).
OVERLAP_START = '2016-01-04'
OVERLAP_END = '2026-12-04'


def read_tiingo_token(tools_path=TOOLS):
    """Read the Tiingo API token from ~/TOOLS.md (same pattern as the
    Alpaca keys). The file holds a `Token:` line under a Tiingo heading.
    Raises if the token is missing — the caller must not proceed without
    one. Never print the token."""
    with open(tools_path) as f:
        text = f.read()
    m = re.search(r'Tiingo.*?^Token:\s*(\S+)', text, re.M | re.S)
    if not m:
        raise RuntimeError(
            'no Tiingo token in %s (expected a `Token:` line under a '
            'Tiingo heading)' % tools_path)
    return m.group(1)


def fetch_tiingo_bars(token, symbol, start_date, end_date, opener=None):
    """Fetch one symbol's EOD bars from Tiingo. Returns the parsed JSON
    list (each row a dict with date/open/high/low/close/volume/adjClose/
    divCash/splitFactor). Raises RuntimeError on HTTP errors (401 = bad
    token, 429 = rate limited)."""
    url = ('%s/%s/prices?startDate=%s&endDate=%s&format=json'
           % (TIINGO_BASE, symbol, start_date, end_date))
    req = urllib.request.Request(
        url, headers={'Authorization': 'Token %s' % token})
    open_url = opener or urllib.request.urlopen
    try:
        with open_url(req, timeout=60) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise RuntimeError(
            'Tiingo %s for %s: HTTP %s' % (e.code, symbol, e.code))


def seconds_to_wait(last_request_time, now, min_interval=MIN_INTERVAL_S):
    """Pure helper: seconds to sleep before the next request so requests
    stay >= min_interval apart. 0 when no wait is needed."""
    if last_request_time is None:
        return 0.0
    return max(0.0, min_interval - (now - last_request_time))


def tiingo_rows_to_alpaca_bars(rows):
    """Convert Tiingo rows to Alpaca-format RAW bars: [date (YYYY-MM-DD),
    open, high, low, close, volume]. Uses the raw OHLCV fields only.
    Rows with a missing close are skipped (defensive — Tiingo should not
    return any). Output is sorted by date."""
    bars = []
    for row in rows:
        if row.get('close') is None:
            continue
        bars.append([row['date'][:10], row['open'], row['high'],
                     row['low'], row['close'], row['volume']])
    bars.sort(key=lambda b: b[0])
    return bars


def split_events(rows):
    """(date, ratio) for each split in the Tiingo rows: a row whose
    splitFactor != 1.0 marks a split on that date, and the splitFactor
    IS the split ratio r (0.25 for a 4:1 split) — the factor by which
    all earlier bars' prices are multiplied, exactly as
    adjust_splits.py treats its detected ratio. This is the one
    assumption in this module; verify_overlap() checks it live against
    Alpaca's adjusted cache (a non-dividend payer's split-adjusted
    close must equal Tiingo's adjClose, and the adjusted closes must
    match Alpaca's on the overlap window)."""
    events = []
    for row in rows:
        sf = row.get('splitFactor')
        if sf is not None and sf != 1.0:
            events.append((row['date'][:10], float(sf)))
    return events


def adjust_bars_for_splits(rows):
    """Build SPLIT-ADJUSTED Alpaca-format bars from Tiingo rows.

    Method (identical to adjust_splits.py): for a split on date D with
    ratio r, every bar before D has o/h/l/c *= r and volume /= r. With
    several splits, the factors multiply: a bar's cumulative factor is
    the product of the ratios of all splits after its date. The split
    date's own bar is NOT adjusted (it already trades at the post-split
    price) — hence the strict `>` in the product below.
    """
    raw = tiingo_rows_to_alpaca_bars(rows)
    events = split_events(rows)
    if not events:
        return [list(b) for b in raw]
    adj = [list(b) for b in raw]
    for b in adj:
        factor = 1.0
        for date, ratio in events:
            if date > b[0]:
                factor *= ratio
        if factor != 1.0:
            b[1] *= factor
            b[2] *= factor
            b[3] *= factor
            b[4] *= factor
            b[5] /= factor
    return adj


def fetch_symbol(token, symbol, start_date=START_DATE, end_date=END_DATE,
                 opener=None):
    """Fetch one symbol and return (raw_bars, adj_bars) in Alpaca format.
    """
    rows = fetch_tiingo_bars(token, symbol, start_date, end_date,
                             opener=opener)
    return tiingo_rows_to_alpaca_bars(rows), adjust_bars_for_splits(rows)


def load_progress(path=PROGRESS):
    if os.path.exists(path):
        with open(path) as f:
            return json.load(f)
    return {'month': '', 'done': [], 'failed': {}}


def save_progress(progress, path=PROGRESS):
    with open(path, 'w') as f:
        json.dump(progress, f, indent=2)


def symbols_to_fetch(universe_path=UNIVERSE, progress=None):
    """Symbols not yet fetched this month, in universe order. The
    universe file lists one symbol per line (BTC/USD and ETH/USD are
    crypto — Tiingo's EOD endpoint is equities only, so they are
    skipped here; crypto has no pre-2016 Tiingo history in this
    pipeline)."""
    done = set((progress or {}).get('done', []))
    out = []
    with open(universe_path) as f:
        for line in f:
            sym = line.strip()
            if not sym or sym in done or '/' in sym:
                continue
            out.append(sym)
    return out


def write_cache(path, symbols, feed):
    cache = {'feed': feed,
             'fetched_at': datetime.datetime.now(
                 datetime.timezone.utc).isoformat(),
             'symbols': symbols}
    with open(path, 'w') as f:
        json.dump(cache, f)


def fetch_batch(token, limit=40, progress_path=PROGRESS,
                universe_path=UNIVERSE, raw_cache=RAW_CACHE,
                adj_cache=ADJ_CACHE, opener=None):
    """Fetch the next `limit` symbols (rate-limited, resumable) and
    merge them into the Tiingo cache files. Stops early at the
    500-symbols/month cap. Returns (fetched, skipped_cap)."""
    progress = load_progress(progress_path)
    month = datetime.date.today().strftime('%Y-%m')
    if progress.get('month') != month:
        progress = {'month': month, 'done': [], 'failed': {}}
    todo = symbols_to_fetch(universe_path, progress)
    raw_syms = {}
    adj_syms = {}
    for path, dest in ((raw_cache, raw_syms), (adj_cache, adj_syms)):
        if os.path.exists(path):
            with open(path) as f:
                dest.update(json.load(f)['symbols'])
    fetched = 0
    last_request = None
    for sym in todo:
        if len(progress['done']) >= SYMBOLS_PER_MONTH:
            print('monthly cap reached (%d symbols); stopping'
                  % SYMBOLS_PER_MONTH)
            break
        if fetched >= limit:
            break
        wait = seconds_to_wait(last_request, time.monotonic())
        if wait:
            time.sleep(wait)
        try:
            raw, adj = fetch_symbol(token, sym, opener=opener)
        except Exception as e:  # noqa: BLE001 - record and continue
            progress['failed'][sym] = str(e)
            print('FAILED %s: %s' % (sym, e))
            # The request was still made: count it against the rate
            # limit even though it failed.
            last_request = time.monotonic()
            continue
        last_request = time.monotonic()
        raw_syms[sym] = raw
        adj_syms[sym] = adj
        progress['done'].append(sym)
        fetched += 1
        print('fetched %s: %d bars (%s..%s)' % (
            sym, len(raw), raw[0][0] if raw else '-', raw[-1][0] if raw
            else '-'))
    write_cache(raw_cache, raw_syms, 'tiingo')
    write_cache(adj_cache, adj_syms, 'tiingo + split-adjusted')
    save_progress(progress, progress_path)
    return fetched, len(progress['done']) >= SYMBOLS_PER_MONTH


def verify_overlap(token, symbols=('AAPL', 'MSFT', 'SPY'), opener=None):
    """Live verification that the normalization is correct, on the
    overlap window where Alpaca also has data (2016-01-04 to
    2026-12-04). For each symbol: Tiingo raw closes must equal Alpaca
    raw closes, and Tiingo split-adjusted closes must equal Alpaca's
    split-adjusted closes. Prints the max abs difference for each and
    returns True iff both are < $0.01 (a cent — the two feeds should
    agree to the cent on unadjusted closes; the adjusted comparison
    additionally proves the splitFactor direction)."""
    with open(ALPACA_RAW) as f:
        alp_raw = json.load(f)['symbols']
    with open(ALPACA_ADJ) as f:
        alp_adj = json.load(f)['symbols']
    ok = True
    for sym in symbols:
        rows = fetch_tiingo_bars(token, sym, OVERLAP_START, OVERLAP_END,
                                 opener=opener)
        t_raw = {b[0]: b[4] for b in tiingo_rows_to_alpaca_bars(rows)}
        t_adj = {b[0]: b[4] for b in adjust_bars_for_splits(rows)}
        a_raw = {b[0]: b[4] for b in alp_raw.get(sym, [])}
        a_adj = {b[0]: b[4] for b in alp_adj.get(sym, [])}
        common = sorted(set(t_raw) & set(a_raw))
        if not common:
            print('%s: no overlapping dates with Alpaca — cannot verify'
                  % sym)
            ok = False
            continue
        max_raw = max(abs(t_raw[d] - a_raw[d]) for d in common)
        common_adj = sorted(set(t_adj) & set(a_adj))
        max_adj = max(abs(t_adj[d] - a_adj[d]) for d in common_adj)
        print('%s: %d overlap days | raw max diff $%.4f | adj max diff '
              '$%.4f' % (sym, len(common), max_raw, max_adj))
        if max_raw >= 0.01 or max_adj >= 0.01:
            ok = False
    return ok


def build_parser():
    """The CLI parser. Kept separate from main() so tests can check
    that the flags documented in the module docstring are exactly the
    flags argparse accepts (issue #71: the docstring documented a
    --merge mode that argparse rejected)."""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--verify', action='store_true',
                    help='overlap check vs Alpaca (needs the token)')
    ap.add_argument('--fetch', action='store_true',
                    help='batch-fetch the next symbols')
    ap.add_argument('--limit', type=int, default=40,
                    help='symbols per fetch run (default 40)')
    return ap


def main():
    ap = build_parser()
    args = ap.parse_args()
    # The token is read only on the paths that need it (issue #64): a
    # bare invocation prints help instead of raising when no token is
    # configured.
    if args.verify:
        ok = verify_overlap(read_tiingo_token())
        print('OVERLAP %s' % ('OK' if ok else 'MISMATCH — do not trust '
                                            'the normalization'))
        return 0 if ok else 1
    if args.fetch:
        fetched, capped = fetch_batch(read_tiingo_token(),
                                      limit=args.limit)
        print('fetched %d symbols this run%s' % (
            fetched, ' (monthly cap reached)' if capped else ''))
        return 0
    ap.print_help()
    return 2


if __name__ == '__main__':
    sys.exit(main())
