#!/usr/bin/env python3
"""Screen the whole trading universe (universe.txt, 500+ names) in batches.

Fetches 25 daily bars per symbol via Alpaca's multi-symbol bars endpoint,
scores each with analyze.score_bars (the same score as analyze.py), and
prints a ranked table plus the top buy candidates. TSLA and NVDA are
excluded from candidates (Ben's ban — never trade them). Crypto is scored
separately via trade.bars (crypto endpoint).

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

BANNED = {'TSLA', 'NVDA'}  # Ben: share price too high / never trade
BATCH = 100


def load_universe(path):
    syms = []
    for line in open(path):
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        syms.append(line)
    return syms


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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--top', type=int, default=25)
    ap.add_argument('--min-score', type=int, default=4)
    args = ap.parse_args()

    here = os.path.dirname(os.path.abspath(__file__))
    syms = load_universe(os.path.join(here, 'universe.txt'))
    stocks = [s for s in syms if '/' not in s and s not in BANNED]
    cryptos = [s for s in syms if '/' in s]
    bars = fetch_stock_bars(stocks)

    rows, missing, stale = [], [], []
    today = datetime.date.today()
    for s in stocks:
        blist = bars.get(s) or []
        if blist:
            last_date = datetime.date.fromisoformat(blist[-1]['t'][:10])
            # Stale if the last bar is more than 4 calendar days old
            # (covers a Friday bar checked on Monday). A feed that
            # stopped 3-5 trading days ago still has >=21 bars in-window
            # and would otherwise be scored (Dec 5, 2026 review, B6).
            if (today - last_date).days > 4:
                stale.append(s)
                continue
        # Score the last 25 COMPLETED bars (issue #36): the in-progress
        # bar's partial close is not a close, and the backtest scored on
        # completed closes — same window the buy-shell uses, so the
        # screen score and the recorded score are the same number.
        sc = score_symbol_bars(blist, s)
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
        sc = score_symbol_bars(blist, c)
        if sc is None:
            missing.append(c)
        else:
            rows.append((c, sc))

    spy_bars = trade.bars('SPY', 26)
    spy = score_symbol_bars(spy_bars, 'SPY')
    counts = {n: sum(1 for _, s in rows if s['score'] == n) for n in range(6)}
    print(f'Universe: {len(syms)} symbols ({len(stocks)} stocks + '
          f'{len(cryptos)} crypto); screened {len(rows)}; '
          f'no data: {len(missing)}'
          + (f' ({", ".join(missing[:10])}'
             + ('...' if len(missing) > 10 else '') + ')' if missing else '')
          + (f'; stale: {len(stale)} ({", ".join(stale[:10])}'
             + ('...' if len(stale) > 10 else '') + ')' if stale else ''))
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
