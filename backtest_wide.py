#!/usr/bin/env python3
"""Backtest the basket rules on historical daily bars (paper data only).

Simulates the STRATEGY.md daily-signal rules close-to-close:
- Score each basket stock like analyze.py (MA5/MA20 trend, RSI(14),
  5-day return, volume vs 5-day average). Buy score >= 3, max 6 positions,
  $250 each, whole shares, $150 cash reserve.
- Sell all on a 5% stop from entry; sell half on +10%; sell on score <= 1.
- Compares against $2,000 buy-and-hold SPY over the same window.

No slippage or fees (Alpaca paper is commission-free). Writes a short
report to backtest-YYYY-MM-DD.md. Keys come from ~/TOOLS.md via trade.py;
nothing secret is printed.
"""
import datetime
import json
import sys

sys.path.insert(0, __file__.rsplit('/', 1)[0])
import trade
from analyze import rsi

BASKET = ['SOXL', 'TQQQ', 'SMCI', 'MARA', 'RIOT', 'SNAP', 'NIO', 'DKNG',
          'HOOD', 'SOFI', 'INTC', 'RBLX', 'UBER', 'ARKK', 'BABA', 'XLF',
          'F', 'PLTR', 'AMD', 'MU', 'IWM', 'PFE', 'NKE', 'SBUX', 'AAL',
          'LYFT', 'DELL', 'CSCO', 'VZ', 'T', 'ABNB', 'SPXL']
START_CASH = 2000.0
POS_SIZE = 250.0
RESERVE = 150.0
MAX_POS = 6


def fetch(symbol, lookback_days=120):
    start = (datetime.datetime.now(datetime.timezone.utc)
             - datetime.timedelta(days=lookback_days)).strftime('%Y-%m-%dT00:00:00Z')
    data = trade.data_api(
        f'/v2/stocks/bars?symbols={symbol}&timeframe=1Day'
        f'&limit=200&start={start}')
    return data.get('bars', {}).get(symbol, [])


def score(closes, vols):
    if len(closes) < 21:
        return None
    last = closes[-1]
    ma5 = sum(closes[-5:]) / 5
    ma20 = sum(closes[-20:]) / 20
    ret5 = last / closes[-6] - 1
    r = rsi(closes)
    vol_ratio = vols[-1] / (sum(vols[-6:-1]) / 5) if sum(vols[-6:-1]) else 0
    s = (1 if last > ma5 else 0) + (1 if ma5 > ma20 else 0)
    s += 1 if (r is not None and 45 <= r <= 70) else 0
    s += 1 if ret5 > 0 else 0
    s += 1 if vol_ratio > 1.2 else 0
    return s, r, ret5


def main():
    hist = {}
    for sym in BASKET + ['SPY']:
        hist[sym] = fetch(sym)
        print(f'{sym}: {len(hist[sym])} bars', file=sys.stderr)
    dates = sorted({b['t'][:10] for b in hist['SPY']})
    # Forward-filled close/volume lookup per symbol.
    series = {}
    for sym, bars in hist.items():
        closes, vols = {}, {}
        last_c, last_v = None, None
        by_date = {b['t'][:10]: b for b in bars}
        for d in dates:
            if d in by_date:
                last_c, last_v = by_date[d]['c'], by_date[d]['v']
            closes[d], vols[d] = last_c, last_v
        series[sym] = (closes, vols)

    cash = START_CASH
    positions = {}  # sym -> {'qty', 'entry', 'trimmed'}
    last_stop_idx = {}  # sym -> day index of its most recent stop (cool-down)
    trades = []
    values = []
    peak = START_CASH
    max_dd = 0.0
    spy_start = series['SPY'][0][dates[0]]

    for i, d in enumerate(dates):
        if i < 20:
            continue
        # 1. Stops / trims / score sells at today's close.
        for sym in list(positions):
            c = series[sym][0][d]
            if c is None:
                continue
            pos = positions[sym]
            if c <= pos['entry'] * 0.95:
                cash += pos['qty'] * c
                trades.append((d, sym, 'STOP', pos['qty'], c,
                               (c / pos['entry'] - 1) * 100))
                last_stop_idx[sym] = i
                del positions[sym]
            elif c >= pos['entry'] * 1.10 and not pos['trimmed']:
                half = pos['qty'] // 2
                if half >= 1:
                    cash += half * c
                    pos['qty'] -= half
                    pos['trimmed'] = True
                    trades.append((d, sym, 'TRIM', half, c,
                                   (c / pos['entry'] - 1) * 100))
        # 2. Score sells.
        for sym in list(positions):
            closes = [series[sym][0][x] for x in dates[:i + 1]]
            vols = [series[sym][1][x] for x in dates[:i + 1]]
            sc = score([c for c in closes if c is not None],
                       [v for v in vols if v is not None])
            if sc and sc[0] <= 1:
                c = series[sym][0][d]
                cash += positions[sym]['qty'] * c
                trades.append((d, sym, 'SCORE-SELL', positions[sym]['qty'],
                               c, (c / positions[sym]['entry'] - 1) * 100))
                del positions[sym]
        # 3. Buys, best scores first.
        cands = []
        for sym in BASKET:
            if sym in positions:
                continue
            if sym in last_stop_idx and i - last_stop_idx[sym] <= 5:
                continue  # cool-down: don't re-buy a name just stopped out of
            closes = [series[sym][0][x] for x in dates[:i + 1]]
            vols = [series[sym][1][x] for x in dates[:i + 1]]
            closes = [c for c in closes if c is not None]
            vols = [v for v in vols if v is not None]
            sc = score(closes, vols)
            if sc and sc[0] >= 3:
                cands.append((sc[0], sc[2], sym))
        cands.sort(reverse=True)
        for _, _, sym in cands:
            if len(positions) >= MAX_POS or cash < POS_SIZE + RESERVE:
                break
            price = series[sym][0][d]
            qty = int(POS_SIZE // price)
            if qty < 1:
                continue
            cost = qty * price
            cash -= cost
            positions[sym] = {'qty': qty, 'entry': price, 'trimmed': False}
            trades.append((d, sym, 'BUY', qty, price, 0.0))
        # 4. Daily value.
        val = cash + sum(p['qty'] * series[s][0][d]
                         for s, p in positions.items()
                         if series[s][0][d] is not None)
        values.append((d, val))
        peak = max(peak, val)
        max_dd = min(max_dd, val / peak - 1)

    end_val = values[-1][1] if values else START_CASH
    spy_end = series['SPY'][0][dates[-1]]
    spy_ret = (spy_end / spy_start - 1) * 100
    strat_ret = (end_val / START_CASH - 1) * 100
    wins = sum(1 for t in trades if t[5] > 0 and t[2] in ('STOP', 'TRIM', 'SCORE-SELL'))
    closed = [t for t in trades if t[2] in ('STOP', 'TRIM', 'SCORE-SELL')]
    report = [
        f'# Backtest — basket rules (daily signals, close-to-close)',
        f'Window: {dates[20]} to {dates[-1]} ({len(dates) - 20} testable days '
        f'after 20-day warm-up; {len(dates)} trading days of data)',
        f'',
        f'Strategy return: {strat_ret:+.2f}%  (${START_CASH:.0f} -> ${end_val:.2f})',
        f'SPY buy-and-hold: {spy_ret:+.2f}% over the same window',
        f'Max drawdown: {max_dd * 100:.2f}%',
        f'Trades: {len(trades)} total ({len([t for t in trades if t[2] == "BUY"])} buys, '
        f'{len(closed)} sells); winning sells: {wins}/{len(closed)}',
        f'Ending positions: ' + (', '.join(
            f'{s} x{p["qty"]} @ ${p["entry"]:.2f}' for s, p in positions.items())
            or 'none'),
        f'',
        'Trades:',
    ]
    for t in trades:
        report.append(f'  {t[0]} {t[1]:5} {t[2]:10} {t[3]:>5.0f} @ ${t[4]:8.2f}'
                      + (f'  ({t[5]:+.1f}%)' if t[2] != 'BUY' else ''))
    text = '\n'.join(report)
    print(text)
    stamp = datetime.date.today().isoformat()
    with open(f'/home/hatch/workspace/alpaca/backtest-{stamp}.md', 'w') as f:
        f.write(text + '\n')


if __name__ == '__main__':
    main()
