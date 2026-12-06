#!/usr/bin/env python3
"""Technical snapshot for one or more symbols (standard techniques).

Prints, from the last 25 daily bars: last close, 5-day return, price vs
MA5 / MA20, RSI(14), volume vs its 5-day average, and position inside the
5-day high-low range, plus a simple 0-5 trend score and a one-line read.
Keys come from ~/TOOLS.md via trade.py; nothing secret is printed.

score_bars(bars) is shared with screen.py, which scores the whole
universe in batches. Keep the scoring identical in both places — one
function, one definition of the score.

Usage: python3 analyze.py SYMBOL [SYMBOL ...]
"""
import sys

sys.path.insert(0, __file__.rsplit('/', 1)[0])
import trade


def rsi(closes, period=14):
    if len(closes) < period + 1:
        return None
    gains, losses = [], []
    for i in range(1, len(closes)):
        d = closes[i] - closes[i - 1]
        gains.append(max(d, 0.0))
        losses.append(max(-d, 0.0))
    avg_g = sum(gains[:period]) / period
    avg_l = sum(losses[:period]) / period
    for g, l in zip(gains[period:], losses[period:]):
        avg_g = (avg_g * (period - 1) + g) / period
        avg_l = (avg_l * (period - 1) + l) / period
    if avg_l == 0:
        return 100.0
    return 100 - 100 / (1 + avg_g / avg_l)


def score_bars(b):
    """Score one symbol's daily bars. Returns a dict, or None if too few."""
    if len(b) < 21:
        return None
    closes = [x['c'] for x in b]
    vols = [x['v'] for x in b]
    last = closes[-1]
    ma5 = sum(closes[-5:]) / 5
    ma20 = sum(closes[-20:]) / 20
    ret5 = (last / closes[-6] - 1) * 100
    r = rsi(closes)
    vol_ratio = vols[-1] / (sum(vols[-6:-1]) / 5) if sum(vols[-6:-1]) else 0
    hi5 = max(x['h'] for x in b[-5:])
    lo5 = min(x['l'] for x in b[-5:])
    rng = (last - lo5) / (hi5 - lo5) * 100 if hi5 > lo5 else 50
    score = 0
    score += 1 if last > ma5 else 0
    score += 1 if ma5 > ma20 else 0
    score += 1 if 45 <= (r or 0) <= 70 else 0
    score += 1 if ret5 > 0 else 0
    score += 1 if vol_ratio > 1.2 else 0
    # Chasing guard (added Dec 4, 2026 — SNAP post-mortem): a name that has
    # already run >10% in 5 days and sits above 80% of its 5-day range is
    # being bought at the top, not on a pullback. Cap the score so it cannot
    # reach either buy bar (3 healthy market / 4 weak market).
    if ret5 > 10 and rng > 80:
        score = min(score, 2)
    flags = []
    if r is not None and r > 75:
        flags.append('OVERBOUGHT')
    if r is not None and r < 30:
        flags.append('OVERSOLD')
    if ret5 > 10:
        flags.append('PARABOLIC 5d')
    if ret5 > 10 and rng > 80:
        flags.append('CHASING')
    read = ('bullish' if score >= 4 else 'mixed' if score >= 2 else 'bearish')
    return {'last': last, 'ma5': ma5, 'ma20': ma20, 'ret5': ret5, 'rsi': r,
            'vol': vol_ratio, 'range': rng, 'score': score, 'flags': flags,
            'read': read}


def atr(bars, period=14):
    """Average True Range: Wilder-style SMA of True Range.

    Same formula as backtest_risk_shell._atr_map (the tested ATR risk
    shell, Design 1). bars are trade.bars dicts with 'h', 'l', 'c'.
    Returns None if too few bars.
    """
    if len(bars) < period + 1:
        return None
    trs = []
    for i, b in enumerate(bars):
        if i == 0:
            tr = b['h'] - b['l']
        else:
            tr = max(b['h'] - b['l'], abs(b['h'] - bars[i - 1]['c']),
                     abs(b['l'] - bars[i - 1]['c']))
        trs.append(tr)
    return sum(trs[-period:]) / period


def chandelier(bars, period=22, mult=3.0):
    """Highest high(period) - mult*ATR(period). Same as the tested shell."""
    if len(bars) < period + 1:
        return None
    a = atr(bars, period)
    if a is None:
        return None
    hh = max(x['h'] for x in bars[-period:])
    return hh - mult * a


def shell(symbol, entry=None):
    """ATR risk-shell levels for a symbol (Design 1, wired in Dec 5, 2026).

    Prints ATR(14)/ATR(22), the 2xATR stop for `entry` (default last
    close), the Chandelier level, and the $20-risk share count with the
    $300 notional cap and $100 floor. Risk $20/trade = 1% of $2,000.
    """
    b = trade.bars(symbol, 30)
    if len(b) < 23:
        print(f'{symbol}: not enough bars for the shell ({len(b)})')
        return
    last = b[-1]['c']
    entry = entry if entry is not None else last
    a14 = atr(b, 14)
    a22 = atr(b, 22)
    ch = chandelier(b)
    stop = entry - 2.0 * a14
    init_chand = min(ch, stop)
    qty = 20.0 / (2.0 * a14)
    notional = qty * entry
    if notional > 300:
        note = 'SKIP — sized above $300 cap (do not shrink)'
    elif notional < 100:
        note = 'below $100 floor — skip'
    else:
        note = 'within $100-$300'
    print(f'{symbol:9} last ${last:>10.2f}  ATR14 ${a14:>6.2f}  ATR22 ${a22:>6.2f}  '
          f'stop ${stop:>7.2f}  chandelier ${ch:>7.2f} (init ${init_chand:>7.2f})  '
          f'risk $20 -> {qty:>6.1f} sh, ${notional:>7.2f} notional ({note})')


def analyze(symbol):
    b = trade.bars(symbol, 25)
    s = score_bars(b)
    if s is None:
        print(f'{symbol}: not enough bars ({len(b)})')
        return
    print(f'{symbol:9} ${s["last"]:>10.2f}  5d {s["ret5"]:+6.1f}%  MA5 {s["last"] / s["ma5"] - 1:+5.1%}  '
          f'MA20 {s["last"] / s["ma20"] - 1:+5.1%}  RSI {s["rsi"]:4.1f}  vol {s["vol"]:4.1f}x  '
          f'range {s["range"]:4.0f}%  score {s["score"]}/5 {s["read"]}'
          + (f"  [{' '.join(s['flags'])}]" if s['flags'] else ''))


if __name__ == '__main__':
    if len(sys.argv) < 2:
        sys.exit('usage: analyze.py SYMBOL [SYMBOL ...] | analyze.py shell SYMBOL [ENTRY]')
    if sys.argv[1] == 'shell':
        if len(sys.argv) < 3:
            sys.exit('usage: analyze.py shell SYMBOL [ENTRY]')
        entry = float(sys.argv[3]) if len(sys.argv) > 3 else None
        shell(sys.argv[2], entry)
    else:
        for sym in sys.argv[1:]:
            analyze(sym)
