#!/usr/bin/env python3
"""Screen the whole trading universe (universe.txt, 500+ names, plus the
issue #92 small/mid-cap slice in universe_smallcap.txt) in batches.

Fetches 25 daily bars per symbol via Alpaca's multi-symbol bars endpoint,
scores each with analyze.score_bars (the same score as analyze.py), and
prints a ranked table plus the top buy candidates. No ticker
exclusions (Ben, Dec 27, 2026: TSLA/NVDA ban removed; this universe
list is interim candidate discovery, not an eligibility gate — article
briefs on any in-scope name are eligible at decision time). Crypto is scored
separately via trade.bars (crypto endpoint).

Slice names (universe_smallcap.txt) are admitted conditionally: a slice
name must pass the liquidity floor (passes_liquidity_floor) on the bars
just fetched, or it is listed as illiquid and is not a candidate that
run. S&P 500 names keep their current treatment — index membership is
their liquidity screen.

This is only the numbers pass. The hourly run must then do real research
on the top candidates (see STRATEGY.md): what the company does, why it
is moving, whether the catalyst is fresh — numbers alone never buy.

Usage: python3 screen.py [--top N] [--min-score N]
Keys come from ~/TOOLS.md via trade.py; nothing secret is printed.
"""
import argparse
import datetime
import os
import sys
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import trade
from analyze import score_symbol_bars

BATCH = 100

# Liquidity floor for the issue #92 small/mid-cap slice (stated on the
# issue before any name was admitted): last completed close >= $5.00
# (issue #108 — the in-progress bar is not a close) and trailing
# mean daily dollar volume >= $5M/day. The dollar-ADV window is 20 bars
# here because the screen fetches ~25 bars per symbol; the admission
# check in fetch_smallcap_slice.py uses the same function with a 60-bar
# window, matching the cost model's ADV convention (issue #32). The $5M
# floor is about tradeability and stop fills, not our own impact — a
# $300 position is 0.006% of a $5M day.
MIN_SLICE_PRICE = 5.0
MIN_SLICE_DOLLAR_ADV = 5_000_000.0
SLICE_ADV_WINDOW = 20
SLICE_FILE = 'universe_smallcap.txt'


def load_universe(path):
    syms = []
    for line in open(path):
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        syms.append(line)
    return syms


def load_slice(path):
    """Small/mid-cap slice symbols (issue #92). [] when the file is
    absent, so an older checkout without the slice still screens."""
    if not os.path.exists(path):
        return []
    return load_universe(path)


def passes_liquidity_floor(bars, symbol, min_price=MIN_SLICE_PRICE,
                           min_dollar_adv=MIN_SLICE_DOLLAR_ADV,
                           window=SLICE_ADV_WINDOW, now=None):
    """True when `bars` (Alpaca bar dicts, oldest first) clear the
    slice liquidity floor: at least `window` bars, last close >=
    `min_price`, and trailing-`window`-bar mean daily dollar volume
    (volume x close per bar) >= `min_dollar_adv`. A name with too
    little history fails rather than passing on a short window.

    Completed bars only (issue #108): the in-progress bar is dropped
    first (trade.split_completed_bars, the issue #6/#36 policy) —
    live, the last fetched bar is today's partial bar, and reading
    its partial close let a name near $5.00 flicker in/out of
    candidacy mid-day, with its partial volume likewise dragging
    the dollar-ADV window. `now` (aware UTC datetime) pins "today"
    for the in-progress test. `symbol` is required (issue #154):
    without it there is no way to tell which bar is in-progress,
    and the old symbol-less path silently kept the pre-#108
    all-bars behaviour for any future caller that forgot it."""
    bars, _live = trade.split_completed_bars(bars, symbol, now)
    if len(bars) < window:
        return False
    if bars[-1]['c'] < min_price:
        return False
    recent = bars[-window:]
    dollar_adv = sum(b['v'] * b['c'] for b in recent) / len(recent)
    return dollar_adv >= min_dollar_adv


def fetch_stock_bars(symbols):
    """Multi-symbol daily bars, 25 most recent per symbol.

    NOTE: the bars endpoint paginates by TOTAL bars per page — limit=30
    returns ~30 bars across all symbols, not 30 per symbol. Use a large
    limit and follow next_page_token until exhausted.
    """
    start = (datetime.datetime.now(datetime.timezone.utc)
             - datetime.timedelta(days=40)).strftime('%Y-%m-%dT00:00:00Z')
    out = {}
    for i in range(0, len(symbols), BATCH):
        chunk = symbols[i:i + BATCH]
        token = None
        while True:
            path = ('/v2/stocks/bars?symbols='
                    + urllib.parse.quote(','.join(chunk))
                    + '&timeframe=1Day&limit=10000&start=' + start
                    + '&adjustment=split')  # split-adjusted (Dec 4, 2026 —
                    # raw bars make a stock split look like a -90% gap)
            if token:
                path += '&page_token=' + urllib.parse.quote(token)
            data = trade.data_api(path)
            for sym, b in (data.get('bars', {}) or {}).items():
                out.setdefault(sym, []).extend(b)
            token = data.get('next_page_token')
            if not token:
                break
    return out


def fmt(sym, s):
    flags = f"  [{' '.join(s['flags'])}]" if s['flags'] else ''
    return (f'{sym:9} ${s["last"]:>10.2f}  5d {s["ret5"]:+6.1f}%  '
            f'RSI {s["rsi"]:4.1f}  vol {s["vol"]:4.1f}x  '
            f'range {s["range"]:4.0f}%  score {s["score"]}/5 {s["read"]}{flags}')


def main(argv=None, clock=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('--top', type=int, default=25)
    ap.add_argument('--min-score', type=int, default=4)
    args = ap.parse_args(argv)
    # Pin now ONCE for the whole screen (issue #195): the liquidity
    # floor and every score split completed bars on this instant, so
    # a run straddling the 16:00 ET close (stocks) or UTC midnight
    # (crypto) cannot split early and late symbols on different bar
    # sets. `clock` is injectable so tests can advance it across
    # both boundaries.
    now = clock() if clock is not None else datetime.datetime.now(
        datetime.timezone.utc)

    here = os.path.dirname(os.path.abspath(__file__))
    syms = load_universe(os.path.join(here, 'universe.txt'))
    slice_syms = load_slice(os.path.join(here, SLICE_FILE))
    syms = syms + [s for s in slice_syms if s not in syms]
    slice_set = set(slice_syms)
    stocks = [s for s in syms if '/' not in s]
    cryptos = [s for s in syms if '/' in s]
    bars = fetch_stock_bars(stocks)

    rows, missing, stale, illiquid = [], [], [], []
    # Stale check reads the same pinned instant (issue #195), not a
    # second wall-clock read, but as the LOCAL date (issue #198):
    # now is aware UTC, so now.date() is tomorrow's date on a local
    # evening west of UTC and a name exactly 4 local days since its
    # last bar would flip stale in the evening but not the morning.
    # astimezone() preserves the pre-#195 local-date semantics.
    # It reads the HOST's local zone, so this is Ben's Pacific
    # date only while the host zone is set to it (BC permanent
    # UTC-7); on a host set elsewhere the stale date follows the
    # host, not Ben (issue #198, PR #200 review nit).
    today = now.astimezone().date()
    for s in stocks:
        blist = bars.get(s) or []
        if blist:
            last_date = datetime.date.fromisoformat(blist[-1]['t'][:10])
            # Stale if the last bar is more than 4 calendar days old
            # (covers a Friday bar checked on Monday). A feed that
            # stopped 3-5 trading days ago still has >=23 bars in-window
            # and would otherwise be scored (Dec 5, 2026 review, B6).
            if (today - last_date).days > 4:
                stale.append(s)
                continue
        # Slice names are admitted conditionally (issue #92): a name
        # whose liquidity has decayed below the floor is not scored
        # as a candidate this run. S&P 500 names are not floor-checked.
        if s in slice_set and not passes_liquidity_floor(
                blist, symbol=s, now=now):
            illiquid.append(s)
            continue
        # Score the last 25 COMPLETED bars (issue #36): the in-progress
        # bar's partial close is not a close, and the backtest scored on
        # completed closes — same window the buy-shell uses, so the
        # screen score and the recorded score are the same number.
        sc = score_symbol_bars(blist, s, now)
        if sc is None:
            missing.append(s)
        else:
            rows.append((s, sc))
    for c in cryptos:
        blist = trade.bars(c, 26)
        if blist:
            last_date = datetime.date.fromisoformat(blist[-1]['t'][:10])
            if (today - last_date).days > 4:
                stale.append(c)
                continue
        sc = score_symbol_bars(blist, c, now)
        if sc is None:
            missing.append(c)
        else:
            rows.append((c, sc))

    spy_bars = trade.bars('SPY', 26)
    spy = score_symbol_bars(spy_bars, 'SPY', now)
    counts = {n: sum(1 for _, s in rows if s['score'] == n) for n in range(6)}
    print(f'Universe: {len(syms)} symbols ({len(stocks)} stocks + '
          f'{len(cryptos)} crypto, incl. {len(slice_set)} small/mid-cap '
          f'slice); screened {len(rows)}; '
          f'no data: {len(missing)}'
          + (f' ({", ".join(missing[:10])}'
             + ('...' if len(missing) > 10 else '') + ')' if missing else '')
          + (f'; stale: {len(stale)} ({", ".join(stale[:10])}'
             + ('...' if len(stale) > 10 else '') + ')' if stale else '')
          + (f'; below liquidity floor: {len(illiquid)} '
             f'({", ".join(illiquid[:10])}'
             + ('...' if len(illiquid) > 10 else '') + ')'
             if illiquid else ''))
    if spy:
        spy_closes = [x['c'] for x in spy_bars]
        day_chg = (spy_closes[-1] / spy_closes[-2] - 1) * 100 \
            if len(spy_closes) >= 2 else 0.0
        # Weak-gate semantic (issue #58, nit 1): the LIVE close — the
        # in-progress bar's partial close — against the MA5 of the last
        # 25 COMPLETED bars. A today's-move readout, not a close-based
        # statistic: it can flip intraday, and it is deliberately not
        # the raw-window MA5 (which would include the partial bar).
        below_ma5 = spy_closes[-1] < spy['ma5']
        weak = day_chg < -1.0 or below_ma5
        print(f'SPY: ${spy["last"]:.2f}  day {day_chg:+.1f}%  '
              f'5d {spy["ret5"]:+.1f}%  '
              f'score {spy["score"]}/5 {spy["read"]}'
              + ('  (SPY weak — buys need 4+, not 3)' if weak else ''))
    print('Score counts: ' + '  '.join(f'{n}: {counts[n]}' for n in range(5, -1, -1)))

    rows.sort(key=lambda r: (-r[1]['score'], -r[1]['ret5']))
    print(f'\nTop {args.top} by score:')
    for sym, s in rows[:args.top]:
        print(fmt(sym, s))

    cands = [(s, sc) for s, sc in rows
             if sc['score'] >= args.min_score and 'CHASING' not in sc['flags']]
    print(f'\nBuy candidates (score >= {args.min_score}, not CHASING): '
          f'{len(cands)}')
    for sym, s in cands[:5]:
        print('  RESEARCH: ' + fmt(sym, s))
    if not cands:
        print('  none — hold, do not force a trade.')


if __name__ == '__main__':
    main()
