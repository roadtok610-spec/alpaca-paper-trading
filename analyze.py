#!/usr/bin/env python3
"""Technical snapshot for one or more symbols (standard techniques).

Prints, from the last 25 daily bars: last close, 5-day return, price vs
MA5 / MA20, RSI(14), volume vs its 5-day average, and position inside the
5-day high-low range, plus a simple 0-5 trend score and a one-line read.
Keys come from ~/TOOLS.md via trade.py; nothing secret is printed.

score_bars(bars) is shared with screen.py, which scores the whole
universe in batches. Keep the scoring identical in both places — one
function, one definition of the score: the last 25 COMPLETED daily
bars (score_symbol_bars, issue #36). The in-progress bar's partial
close is not a close, and the backtest scored on completed closes, so
scoring it would let the screen and the shell disagree about the same
symbol (Dec 7, 2026: the screen scored BIIB 4 on the in-progress
Monday bar while buy-shell recorded 2 from completed bars).

Usage: python3 analyze.py SYMBOL [SYMBOL ...]
"""
import datetime
import sys
from zoneinfo import ZoneInfo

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


def score_symbol_bars(bars, symbol, now=None):
    """Score one symbol on its last 25 COMPLETED daily bars (issue #36).

    The screen used to score the last 25 bars as returned, including
    the in-progress bar — so its score could differ from the
    buy-shell's, which scores completed bars only (issue #6,
    completed-bar policy). On Dec 7, 2026 the screen scored BIIB 4 on
    the strength of the in-progress Monday bar while buy-shell recorded
    2 from completed bars, so the decision score and the recorded score
    disagreed and any later analysis filtering on recorded score would
    misclassify the trade. The score is a close-based statistic and the
    backtest scored on completed closes, so the screen scores the same
    completed-bar window the shell does: one score definition, and the
    score recorded on a buy is the score the buy was decided on. Exactly
    25 bars: RSI is Wilder-smoothed from the window start, so a longer
    window scores the same symbol differently (Dec 5, 2026 review, B5).
    Returns None below 23 completed bars (issue #58) — the shell's
    floor, so the screen never scores a symbol the shell cannot size.
    `now` (aware UTC datetime) pins "today" for the in-progress test; it
    defaults to the current time.
    """
    completed, _live = trade.split_completed_bars(bars, symbol, now)
    # Floor (issue #58): 23 completed bars, the shell's floor — the
    # shell needs 23 for ATR(22), so a screen score on 21-22 completed
    # bars would be a dead candidate the shell refuses. The floor lives
    # here, not in score_bars: the backtests call score_bars directly,
    # so their headlines are unaffected by construction.
    if len(completed) < 23:
        return None
    return score_bars(completed[-25:])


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


def shell_levels(symbol, entry=None, now=None):
    """ATR risk-shell levels for a symbol (Design 1, wired in Dec 5, 2026).

    Levels are computed from the last COMPLETED daily bars only (issue
    #6): the in-progress bar's partial close would make the entry
    estimate, the ATRs and the score drift through the day, and D1
    scored on completed closes. entry_date is the actual buy day (the
    current trading day in America/New_York), not a bar date — the buy
    fills today, while the last completed bar is yesterday's. `now`
    (aware UTC datetime) pins "today"; it defaults to the current time.

    Returns a dict with atr14/atr22, stop, chandelier, init_chand, qty,
    notional, entry, entry_date (the buy day) and the 0-5 score (scored
    on the last 25 completed bars, same as the backtest), or None if
    there are not enough completed bars or ATR(14) is 0. The
    chandelier/init_chand keys are diagnostic only — the Chandelier
    exit was removed Dec 7, 2026 (issue #30) — and are no longer
    printed as live levels (issue #38). Risk $20/trade
    = 1% of $2,000. The $300 cap is a SKIP, never a shrink; under $100
    is a skip. One computation of the shell — trade.py buy-shell uses
    this, so the live buy and this printout can never disagree.
    """
    if now is None:
        now = datetime.datetime.now(datetime.timezone.utc)
    b = trade.bars(symbol, 30)
    completed, _live = trade.split_completed_bars(b, symbol, now)
    if len(completed) < 23:
        print(f'{symbol}: not enough completed bars for the shell '
              f'({len(completed)})')
        return None
    last = completed[-1]['c']
    entry = entry if entry is not None else last
    a14 = atr(completed, 14)
    a22 = atr(completed, 22)
    if a14 is None or a14 <= 0:
        print(f'{symbol}: ATR(14) is {a14} — cannot size a stop')
        return None
    ch = chandelier(completed)
    stop = entry - 2.0 * a14
    init_chand = min(ch, stop)
    qty = 20.0 / (2.0 * a14)
    notional = qty * entry
    sc = score_bars(completed[-25:])
    entry_date = now.astimezone(
        ZoneInfo('America/New_York')).date().isoformat()
    return {'symbol': symbol, 'last': last, 'entry': entry,
            'entry_date': entry_date, 'atr14': a14, 'atr22': a22,
            'stop': stop, 'chandelier': ch, 'init_chand': init_chand,
            'qty': qty, 'notional': notional,
            'score': sc['score'] if sc else None}


def shell(symbol, entry=None):
    """Print the ATR risk-shell levels for a symbol (see shell_levels)."""
    lv = shell_levels(symbol, entry)
    if lv is None:
        return
    if lv['notional'] > 300:
        note = 'SKIP — sized above $300 cap (do not shrink)'
    elif lv['notional'] < 100:
        note = 'below $100 floor — skip'
    else:
        note = 'within $100-$300'
    print(f"{lv['symbol']:9} last ${lv['last']:>10.2f}  "
          f"ATR14 ${lv['atr14']:>6.2f}  ATR22 ${lv['atr22']:>6.2f}  "
          f"stop ${lv['stop']:>7.2f}  "
          f"risk $20 -> {lv['qty']:>6.1f} sh, ${lv['notional']:>7.2f} "
          f"notional ({note})")


def analyze(symbol, now=None):
    b = trade.bars(symbol, 26)
    # The score is on completed bars only (issue #36) — same window the
    # screen and the shell use. The day change and below-MA5 below still
    # use the latest (possibly in-progress) close: they are today's-move
    # readouts, not close-based statistics. `now` pins "today" for the
    # in-progress test; it defaults to the current time.
    s = score_symbol_bars(b, symbol, now)
    if s is None:
        # Print the completed count that fell short of the floor, not
        # the fetched count (issue #83): with the last bar in-progress
        # the fetched count can read as if the floor were met.
        completed, _live = trade.split_completed_bars(b, symbol, now)
        print(f'{symbol}: not enough bars ({len(completed)} completed)')
        return
    closes = [x['c'] for x in b]
    # Day change + below-MA5 are the SPY gate's two inputs (STRATEGY.md:
    # SPY down >1% on the day or below MA5 -> new buys need score 4+).
    # They are printed for every symbol so the operator has the readout
    # instead of eyeballing it (Dec 5, 2026 review, L8).
    day_chg = (closes[-1] / closes[-2] - 1) * 100 if len(closes) >= 2 \
        else 0.0
    below_ma5 = 'BELOW MA5' if closes[-1] < s['ma5'] else ''
    print(f'{symbol:9} ${s["last"]:>10.2f}  day {day_chg:+5.1f}%  '
          f'5d {s["ret5"]:+6.1f}%  MA5 {s["last"] / s["ma5"] - 1:+5.1%}  '
          f'MA20 {s["last"] / s["ma20"] - 1:+5.1%}  RSI {s["rsi"]:4.1f}  vol {s["vol"]:4.1f}x  '
          f'range {s["range"]:4.0f}%  score {s["score"]}/5 {s["read"]}'
          + (f"  [{' '.join(s['flags'])}]" if s['flags'] else '')
          + (f'  [{below_ma5}]' if below_ma5 else ''))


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
