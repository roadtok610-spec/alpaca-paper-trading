#!/usr/bin/env python3
"""Build the issue #92 small/mid-cap universe slice and fetch its bars.

Selection rule (pre-registered on issue #92 before any fetch):
- Source: S&P MidCap 400 + S&P SmallCap 600 constituents from Wikipedia
  (List_of_S%26P_400_companies, List_of_S%26P_600_companies), fetched
  2026-12-10. Index membership is itself a liquidity/market-cap screen
  (S&P requires a minimum market cap and liquidity for inclusion), which
  is the issue's market-cap floor, inherited rather than re-measured —
  Alpaca bars carry no market-cap field.
- Dedupe against universe.txt (521 names) and the BANNED set (TSLA,
  NVDA — never traded); crypto cannot appear in these lists.
- Liquidity floor (screen.passes_liquidity_floor): last completed close >= $5.00
  and trailing-60-bar mean daily dollar volume >= $5M/day, on
  split-adjusted Alpaca bars. The 60-bar window matches the cost
  model's ADV convention (issue #32); the live screen enforces the
  same floor with a 20-bar window (screen.SLICE_ADV_WINDOW) because it
  fetches ~25 bars.
- Rank survivors by trailing-60-completed-bar dollar ADV
  (issue #154: the in-progress bar is excluded, as in the floor),
  keep the top
  SLICE_SIZE = 200, in rank order.
- Fetch full split-adjusted bars 2023-11-01 -> 2026-12-04 (the existing
  cache window) for the slice and merge them into the raw and adjusted
  caches in place. The bars are fetched with adjustment=split, so the
  raw copy is already adjusted for these names and
  adjust_splits.py's ratio detector must find nothing to change in
  them — any ratio-near gap in the fetched bars is a REAL gap, listed
  in the run output, never adjusted. The new names must live in the
  RAW cache too: a future adjust_splits.py re-run regenerates the
  adjusted cache from raw, and names present only in the adjusted
  cache would be dropped silently.
- The manifest is refreshed (write_manifest) so verify_or_exit keeps
  proving the adjusted cache came from the current raw cache.

Usage:
    python3 fetch_smallcap_slice.py [--select-only]
Keys come from ~/TOOLS.md via trade.py; nothing secret is printed.
The script writes only worktree files (universe_smallcap.txt, the two
cache JSONs, the manifest); it never touches state.json or the live
checkout. --select-only stops after the selection and prints it.
"""
import argparse
import datetime
import json
import os
import re
import sys
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import trade  # noqa: E402
from adjust_splits import RATIOS  # noqa: E402
from cache_freshness import (MANIFEST, check_adjusted_cache,  # noqa: E402
                             write_manifest)
from screen import (BANNED, MIN_SLICE_DOLLAR_ADV,  # noqa: E402
                    MIN_SLICE_PRICE, load_universe,
                    passes_liquidity_floor)

HERE = os.path.dirname(os.path.abspath(__file__))
UNIVERSE = os.path.join(HERE, 'universe.txt')
SLICE_FILE = os.path.join(HERE, 'universe_smallcap.txt')
RAW_CACHE = os.path.join(HERE, 'bars_cache_2024_2026.json')
ADJ_CACHE = os.path.join(HERE, 'bars_cache_2024_2026_adj.json')

WIKI_PAGES = ['List_of_S%26P_400_companies', 'List_of_S%26P_600_companies']
WIKI_URL = ('https://en.wikipedia.org/api/rest_v1/page/html/%s')
USER_AGENT = 'alpaca-paper-trading research script (issue #92)'

SLICE_SIZE = 200
ADMISSION_ADV_WINDOW = 60  # bars, matches the cost-model ADV window
CACHE_START = '2023-11-01'
CACHE_END = '2026-12-04'  # last bar date in the existing cache
RECENT_DAYS = 120  # window for the admission-bars fetch


def log(*a):
    print(*a, flush=True)


def strip_footnotes(ticker):
    """Drop Wikipedia footnote markers (e.g. 'TXCP[35]' -> 'TXCP')."""
    return re.sub(r'\[\d+\]', '', ticker).strip()


# --- Wikipedia constituent lists (pure, offline-testable) ------------

from html.parser import HTMLParser  # noqa: E402


class ConstituentTableParser(HTMLParser):
    """First-column text of each row of the first wikitable on a page.

    The S&P 400/600 list pages put the constituents in the first
    wikitable (400/603 rows + header); later tables are index changes.
    The header row uses <th>, so data rows are exactly the rows whose
    first cell is a <td>."""

    def __init__(self):
        super().__init__()
        self.tables = 0
        self.in_table = False
        self.in_row = False
        self.cell_idx = -1
        self.in_first_td = False
        self.buf = []
        self.tickers = []

    def handle_starttag(self, tag, attrs):
        d = dict(attrs)
        if (tag == 'table' and 'wikitable' in d.get('class', '')
                and self.tables == 0):
            self.tables = 1
            self.in_table = True
        if not self.in_table:
            return
        if tag == 'tr':
            self.in_row = True
            self.cell_idx = -1
        if tag in ('td', 'th') and self.in_row:
            self.cell_idx += 1
            if tag == 'td' and self.cell_idx == 0:
                self.in_first_td = True
                self.buf = []

    def handle_endtag(self, tag):
        if tag == 'table' and self.in_table:
            self.in_table = False
        if tag == 'tr':
            self.in_row = False
        if tag == 'td' and self.in_first_td:
            self.in_first_td = False
            t = strip_footnotes(''.join(self.buf))
            if t:
                self.tickers.append(t)

    def handle_data(self, data):
        if self.in_first_td:
            self.buf.append(data)


def parse_constituent_tickers(html):
    """Tickers from the first wikitable of a Wikipedia list page."""
    p = ConstituentTableParser()
    p.feed(html)
    return p.tickers


def fetch_wikipedia_tickers(page):
    """Tickers for one Wikipedia list page (network)."""
    url = WIKI_URL % page
    req = urllib.request.Request(url, headers={'User-Agent': USER_AGENT})
    with urllib.request.urlopen(req, timeout=60) as resp:
        html = resp.read().decode('utf-8', 'replace')
    tickers = parse_constituent_tickers(html)
    if not tickers:
        raise SystemExit(f'no tickers parsed from {page}')
    return tickers


# --- Alpaca bars (network, via trade.data_api) -----------------------

def fetch_bars(symbols, start, end=None, batch=100):
    """Split-adjusted daily bars for `symbols` over [start, end).

    Returns {sym: [bar dicts]} sorted oldest first. The bars endpoint
    paginates by TOTAL bars per page, so follow next_page_token until
    exhausted (same pattern as screen.fetch_stock_bars)."""
    out = {}
    for i in range(0, len(symbols), batch):
        chunk = symbols[i:i + batch]
        token = None
        while True:
            path = ('/v2/stocks/bars?symbols='
                    + urllib.parse.quote(','.join(chunk))
                    + '&timeframe=1Day&limit=10000&start=' + start
                    + '&adjustment=split')
            if end:
                path += '&end=' + end
            if token:
                path += '&page_token=' + urllib.parse.quote(token)
            data = trade.data_api(path)
            for sym, blist in (data.get('bars', {}) or {}).items():
                out.setdefault(sym, []).extend(blist)
            token = data.get('next_page_token')
            if not token:
                break
        log(f'  fetched {i + len(chunk)}/{len(symbols)} symbols')
    for sym in out:
        out[sym].sort(key=lambda b: b['t'])
    return out


def to_cache_bars(api_bars):
    """API bar dicts -> cache rows [date, o, h, l, c, v]."""
    return [[b['t'][:10], b['o'], b['h'], b['l'], b['c'], b['v']]
            for b in api_bars]


def dollar_adv_with_reason(api_bars, window, symbol, now=None):
    """(dollar_adv, reason) — reason distinguishes the two 0.0s
    (issue #195): 'no_completed_bars' when no completed bar exists
    (stale/empty feed or only today's in-progress bar) vs 'zero_adv'
    when completed bars exist but traded zero dollars; 'ok'
    otherwise. A reason string, not a sentinel float, so the numeric
    value stays a plain ADV. Selector callers never see the
    no-completed-bars case (the floor rejects first); direct callers
    use this to tell illiquidity from a dead feed."""
    completed, _live = trade.split_completed_bars(api_bars, symbol, now)
    recent = completed[-window:]
    if not recent:
        return 0.0, 'no_completed_bars'
    value = sum(b['v'] * b['c'] for b in recent) / len(recent)
    return value, ('zero_adv' if value == 0.0 else 'ok')


def dollar_adv(api_bars, window, symbol, now=None):
    """Trailing-`window`-completed-bar mean daily dollar volume
    (v x c). Completed bars only (issue #154): ranking on the
    in-progress bar made slice selection time-of-day dependent
    intraday — a name's partial volume grows through the session —
    even though the liquidity floor already used completed bars
    (issue #108). `symbol` is required for the same reason as in
    screen.passes_liquidity_floor; `now` pins "today" for tests.
    0.0 when no completed bar exists — indistinguishable from a
    genuine zero ADV; use dollar_adv_with_reason when the
    distinction matters (issue #195)."""
    return dollar_adv_with_reason(api_bars, window, symbol, now)[0]


# --- Selection --------------------------------------------------------

def select_slice(candidates, recent_bars, now=None):
    """Apply the floor, rank by dollar ADV, keep the top SLICE_SIZE.

    Returns (selected, stats) with stats counting floor failures and
    names with no usable bars."""
    passed, failed_floor, no_data = [], [], []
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
        passed.append((sym, dollar_adv(bars, ADMISSION_ADV_WINDOW,
                                       sym, now=now)))
    passed.sort(key=lambda x: -x[1])
    selected = [sym for sym, _ in passed[:SLICE_SIZE]]
    stats = {'candidates': len(candidates), 'passed': len(passed),
             'failed_floor': len(failed_floor),
             'no_data': len(no_data),
             'adv_min': passed[SLICE_SIZE - 1][1] if len(passed) >= SLICE_SIZE
             else (passed[-1][1] if passed else 0.0),
             'adv_max': passed[0][1] if passed else 0.0}
    return selected, stats


def ratio_near_gaps(cache_bars):
    """Ratio-near overnight gaps in ALREADY-ADJUSTED bars.

    A gap with open/prev-close within 3% of a standard split ratio
    would be "detected" as a split by adjust_splits.py — but these
    bars were fetched with adjustment=split, so Alpaca already applied
    the real corporate action and any such gap is a REAL move, never
    a split to adjust. Returns [(sym, date, ratio)] for the record."""
    gaps = []
    for sym, bars in sorted(cache_bars.items()):
        for i in range(1, len(bars)):
            prev_c = bars[i - 1][4]
            if not prev_c:
                continue
            r = bars[i][1] / prev_c
            if r <= 0.75 or r >= 1.33:
                near = min(RATIOS, key=lambda x: abs(x - r) / x)
                if abs(near - r) / near * 100 < 3:
                    gaps.append((sym, bars[i][0], round(near, 4)))
    return gaps


# --- Cache merge + slice file ----------------------------------------

def merge_slice_bars(new_bars, raw_path=RAW_CACHE, adj_path=ADJ_CACHE,
                     manifest_path=MANIFEST):
    """Merge new (already split-adjusted) bars into both caches.

    Identical bars go into the raw and adjusted caches — see the module
    docstring for why the raw cache must carry them too. Refreshes the
    provenance manifest, preserving its splits_adjusted count (no new
    splits are introduced: the bars arrive adjusted). Returns the
    provenance dict written to both caches."""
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
        'issue': 92,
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
    with sorted bars spanning the cache window. Returns coverage stats."""
    with open(adj_path) as f:
        cache = json.load(f)
    syms = cache['symbols']
    missing = [s for s in slice_syms if s not in syms]
    counts = []
    for s in slice_syms:
        bars = syms.get(s) or []
        counts.append(len(bars))
        dates = [b[0] for b in bars]
        assert dates == sorted(dates), f'{s}: bars not sorted'
        assert not bars or bars[0][0] >= CACHE_START, f'{s}: early bar'
        assert not bars or bars[-1][0] >= '2026-12-01', \
            f'{s}: last bar {bars[-1][0] if bars else None} is stale'
    counts.sort()
    return {'symbols': len(syms), 'missing': missing,
            'bars_min': counts[0] if counts else 0,
            'bars_median': counts[len(counts) // 2] if counts else 0,
            'bars_max': counts[-1] if counts else 0}


def write_slice_file(symbols, stats, path=SLICE_FILE):
    """Write universe_smallcap.txt: documented header + rank order."""
    header = (
        '# Small/mid-cap slice — issue #92 (added 2026-12-10)\n'
        '# Source: S&P MidCap 400 + S&P SmallCap 600 constituents\n'
        '# (Wikipedia, List_of_S%26P_400_companies /\n'
        '# List_of_S%26P_600_companies, fetched 2026-12-10), minus the\n'
        '# 521 names already in universe.txt, minus BANNED (TSLA, NVDA).\n'
        '# Liquidity floor (screen.passes_liquidity_floor, 60-bar\n'
        '# admission window): last completed close >= $5.00, trailing-60-bar mean\n'
        '# daily dollar volume >= $5M. Ranked by trailing-60-bar dollar\n'
        '# ADV; top 200 kept, in rank order.\n'
        f"# Candidates: {stats['candidates']}; passed floor: "
        f"{stats['passed']}; failed floor: {stats['failed_floor']}; "
        f"no usable bars: {stats['no_data']}.\n"
        f"# Kept dollar-ADV range: ${stats['adv_max']:,.0f} down to "
        f"${stats['adv_min']:,.0f}/day.\n"
        '# Bars: split-adjusted Alpaca 2023-11-01 -> 2026-12-04, merged\n'
        '# into bars_cache_2024_2026.json + bars_cache_2024_2026_adj.json\n'
        '# (the raw copy is already adjusted for these names; see\n'
        '# fetch_smallcap_slice.py). The live screen enforces the same\n'
        '# floor with a 20-bar window and drops names that fall below it.\n'
    )
    with open(path, 'w') as f:
        f.write(header)
        for sym in symbols:
            f.write(sym + '\n')
    return path


# --- Main -------------------------------------------------------------

def main(argv=None, clock=None):
    ap = argparse.ArgumentParser(
        description='Build the issue #92 small/mid-cap slice.')
    ap.add_argument('--select-only', action='store_true',
                    help='stop after the selection; do not fetch full '
                         'bars or touch the caches')
    args = ap.parse_args(argv)

    log('1. Wikipedia constituent lists ...')
    tickers = []
    for page in WIKI_PAGES:
        got = fetch_wikipedia_tickers(page)
        log(f'  {page}: {len(got)} tickers')
        tickers.extend(got)
    log(f'  total listed: {len(tickers)}')

    log('2. Dedupe against the current universe ...')
    current = set(load_universe(UNIVERSE))
    candidates = []
    for sym in tickers:
        if sym in current or sym in BANNED or '/' in sym:
            continue
        if sym not in candidates:
            candidates.append(sym)
    log(f'  candidates after dedupe: {len(candidates)} '
        f'(dropped {len(tickers) - len(candidates)} already-held/banned)')

    log('3. Recent bars for the admission floor ...')
    start = (datetime.datetime.now(datetime.timezone.utc)
             - datetime.timedelta(days=RECENT_DAYS)).strftime(
                 '%Y-%m-%dT00:00:00Z')
    recent = fetch_bars(candidates, start)

    log('4. Floor + rank + top %d ...' % SLICE_SIZE)
    # Pin now ONCE for the whole selection (issue #195): floor and
    # ranking split completed bars on this instant for every symbol,
    # so a run straddling the 16:00 ET close cannot split early and
    # late symbols on different bar sets. `clock` is injectable so
    # tests can advance it across the boundary.
    now = clock() if clock is not None else datetime.datetime.now(
        datetime.timezone.utc)
    selected, stats = select_slice(candidates, recent, now=now)
    log(f"  passed floor: {stats['passed']}; failed: "
        f"{stats['failed_floor']}; no usable bars: {stats['no_data']}")
    log(f"  kept dollar-ADV range: ${stats['adv_max']:,.0f} down to "
        f"${stats['adv_min']:,.0f}/day")
    log('  selected: ' + ', '.join(selected[:10]) + (' ...' if len(selected) > 10 else ''))
    if args.select_only:
        log('  --select-only: stopping here.')
        return 0

    log('5. Full-window bars for the slice ...')
    end = (datetime.datetime.strptime(CACHE_END, '%Y-%m-%d')
           + datetime.timedelta(days=1)).strftime('%Y-%m-%dT00:00:00Z')
    full = fetch_bars(selected, CACHE_START + 'T00:00:00Z', end=end)
    missing_full = [s for s in selected if s not in full]
    if missing_full:
        raise SystemExit(f'no full bars for: {missing_full}')
    new_bars = {s: to_cache_bars(full[s]) for s in selected}

    log('6. Ratio-near gap check on the adjusted bars ...')
    gaps = ratio_near_gaps(new_bars)
    log(f'  ratio-near gaps (REAL moves, never adjusted): {len(gaps)}')
    for sym, d, r in gaps[:20]:
        log(f'    {sym} {d} x{r}')

    log('7. Merge into the caches + refresh the manifest ...')
    prov = merge_slice_bars(new_bars)
    log(f"  merged {prov['count']} symbols; manifest refreshed")

    log('8. Verify the merged cache ...')
    check_adjusted_cache()
    cov = verify_merged(ADJ_CACHE, selected)
    log(f"  cache now holds {cov['symbols']} symbols; slice bars "
        f"min/median/max: {cov['bars_min']}/{cov['bars_median']}/"
        f"{cov['bars_max']}; missing: {cov['missing']}")
    if cov['missing']:
        raise SystemExit(f"merged cache is missing: {cov['missing']}")

    log('9. Write the slice file ...')
    write_slice_file(selected, stats)
    log(f'  wrote {SLICE_FILE} ({len(selected)} symbols)')
    log('Done.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
