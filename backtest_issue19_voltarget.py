#!/usr/bin/env python3
"""Issue #19: volatility-targeting overlay on the D1 book
(Barroso & Santa-Clara 2015).

Problem: D1 takes the same $20 risk per trade regardless of market
volatility, so it is fully exposed exactly when momentum crashes
cluster — after market declines, in high-volatility panic states
(Daniel & Moskowitz 2016). D1's max drawdown is -27.93% despite a
+30.65% headline.

PRE-REGISTERED DESIGN (written before running anything):
  Baseline D1: ATR risk shell + skip over-$300 buys + no position
    cap, full window Jan 1 2024 -> Dec 4 2026, score-only entries
    (re-run here as a regression check; must reproduce the Dec 5
    trade log exactly).
  V1 (primary, Barroso & Santa-Clara form): scale each decision
    day's new stock-entry risk by
        scale(d) = min(1, 0.12 / ann_vol_126(d))
    where ann_vol_126(d) is the annualized (x sqrt(252)) realized
    volatility of D1's own daily returns over the trailing 126
    trading days through d (sample std). Two-pass by construction:
    the scale series is derived from the D1 run's equity curve, then
    applied to a fresh run. Scale = 1.0 while fewer than 126 daily
    returns exist (warm-up, ~Jan-Jun 2024).
  V2 (simpler Design-1 form, Dec 4 report section 1c / Design 1):
        scale(d) = min(1, 0.20 / spy_vol_21(d))
    where spy_vol_21(d) is the annualized realized volatility of
    SPY daily returns over the trailing 21 trading days through d.
    No second pass needed; computed from the bars cache.
  In both variants the scale applies to NEW stock entries only
  (risk = $20 x scale, so qty and notional shrink together; the
  $300 skip and $100 minimum still apply to the scaled size).
  Existing positions are NOT resized — the sim has no mechanism
  for that and trade.py does not resize open positions either.
  Crypto rules are unchanged in all variants (fixed $100 notional,
  -5% stop, +5% exit).

  No look-ahead: a decision day's scale uses returns through that
  day's close only, the same convention as every other signal in
  the sim.

PRE-REGISTERED PASS CRITERIA (Sharpe and max drawdown vs D1,
realized P&L as the money check):
  ADOPT a variant if all three hold:
    (a) Sharpe(variant) > Sharpe(D1),
    (b) max drawdown(variant) is shallower than D1's,
    (c) realized P&L(variant) >= 0.75 x realized P&L(D1).
  REJECT a variant if any of these hold:
    Sharpe worsens, OR max drawdown deepens, OR realized P&L
    falls more than 25% below D1.
  TEST FURTHER if the result is mixed in a way the two rules
  above do not cover (they cannot be — the rules partition the
  space; mixed means one variant passes and the other does not,
  in which case each variant is judged on its own).
  The verdict in the report is generated from these criteria, not
  hand-written after seeing the numbers.

Sharpe: annualized from the daily equity-curve returns,
mean / sample-std x sqrt(252), risk-free rate 0. No Sharpe has
been published for D1 before; the baseline value is computed here
with the same function.

Compared on: Sharpe, max drawdown, realized P&L, profit factor,
return, top-10 win concentration (share of realized P&L from the
10 largest wins).

Pure simulation: places NO orders. Bars from
bars_cache_2024_2026_adj.json (split-adjusted). No network, no API
calls.
"""
import csv
import json
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from backtest_walkforward_combined import (  # noqa: E402
    CACHE, SIM_END, SIM_START, precompute, simulate, summarize,
    write_tradelog)

HERE = os.path.dirname(os.path.abspath(__file__))
D1_LOG = os.path.join(
    HERE, 'backtest-walkforward-2026-12-05-combined-d1-trades.csv')
REPORT = os.path.join(
    HERE, 'backtest-walkforward-2026-12-06-issue19-voltarget.md')

TARGET_VOL_STRATEGY = 0.12
WINDOW_STRATEGY = 126
TARGET_VOL_SPY = 0.20
WINDOW_SPY = 21
TRADING_DAYS_YEAR = 252


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def daily_returns(equity_curve):
    """[(date, return)] — the return realized on each date after the
    first, from the daily equity curve. The first date has no prior
    value and is dropped."""
    out = []
    for (d0, v0), (d1, v1) in zip(equity_curve, equity_curve[1:]):
        out.append((d1, v1 / v0 - 1))
    return out


def sharpe(equity_curve):
    """Annualized Sharpe from daily equity-curve returns: mean /
    sample-std x sqrt(252), risk-free 0. 0.0 when fewer than two
    returns exist or the std is zero."""
    rets = [r for _, r in daily_returns(equity_curve)]
    if len(rets) < 2:
        return 0.0
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
    sd = math.sqrt(var)
    return mean / sd * math.sqrt(TRADING_DAYS_YEAR) if sd > 0 else 0.0


def realized_vol_scale(dates, returns, window, target_vol):
    """date -> vol-targeting scale, no look-ahead.

    dates[i] and returns[i] are aligned; returns[i] is the return
    realized on dates[i] (known at that day's close). scale(d) =
    min(1, target_vol / ann_vol) where ann_vol is the sample std of
    the trailing `window` returns through d, annualized by
    sqrt(252). scale = 1.0 while fewer than `window` returns exist
    (warm-up) and when the window volatility is zero.
    """
    scale = {}
    for i, d in enumerate(dates):
        if i + 1 < window:
            scale[d] = 1.0
            continue
        w = returns[i - window + 1:i + 1]
        mean = sum(w) / len(w)
        var = sum((r - mean) ** 2 for r in w) / (len(w) - 1)
        vol = math.sqrt(var) * math.sqrt(TRADING_DAYS_YEAR)
        scale[d] = 1.0 if vol <= 0 else min(1.0, target_vol / vol)
    return scale


def build_strategy_vol_scale(equity_curve):
    """V1 scale series from D1's own daily returns (126-day window,
    12% target)."""
    pairs = daily_returns(equity_curve)
    dates = [d for d, _ in pairs]
    rets = [r for _, r in pairs]
    return realized_vol_scale(dates, rets, WINDOW_STRATEGY,
                              TARGET_VOL_STRATEGY)


def build_spy_vol_scale(spy_bars):
    """V2 scale series from SPY daily returns (21-day window, 20%
    target). spy_bars are [date, o, h, l, c, v] lists."""
    pairs = []
    for b0, b1 in zip(spy_bars, spy_bars[1:]):
        pairs.append((b1[0], b1[4] / b0[4] - 1))
    dates = [d for d, _ in pairs]
    rets = [r for _, r in pairs]
    return realized_vol_scale(dates, rets, WINDOW_SPY, TARGET_VOL_SPY)


def top10_concentration(closed):
    """(top-10 wins sum, total realized, share) — share is None when
    the total is not positive, since concentration is meaningless
    then."""
    wins = sorted((c['realized'] for c in closed if c['realized'] > 0),
                  reverse=True)
    total = sum(c['realized'] for c in closed)
    top10 = sum(wins[:10])
    share = top10 / total if total > 0 else None
    return top10, total, share


def scale_stats(scale, spy_dates):
    """How much the overlay actually bound, over the decision days."""
    vals = [scale.get(d, 1.0) for d in spy_dates]
    n_scaled = sum(1 for v in vals if v < 1.0)
    lowest = sorted(((v, d) for d, v in
                     ((d, scale.get(d, 1.0)) for d in spy_dates)),
                    key=lambda t: t[0])[:5]
    return {'n_days': len(vals), 'n_scaled': n_scaled,
            'min_scale': min(vals) if vals else 1.0,
            'mean_scale': sum(vals) / len(vals) if vals else 1.0,
            'lowest': lowest}


def _fmt_share(share):
    return f'{share * 100:.1f}%' if share is not None else 'n/a (total <= 0)'


def verdict_for(label, s, d1):
    """Apply the pre-registered criteria. Returns (verdict, reasons).
    Verdict is one of ADOPT / REJECT (the criteria partition the
    space, so there is no uncovered mixed case per variant)."""
    reasons = []
    if s['sharpe'] > d1['sharpe']:
        reasons.append(f"Sharpe {s['sharpe']:.2f} vs D1 "
                       f"{d1['sharpe']:.2f} (better)")
    else:
        reasons.append(f"Sharpe {s['sharpe']:.2f} vs D1 "
                       f"{d1['sharpe']:.2f} (worse or equal)")
    if s['max_dd'] > d1['max_dd']:
        reasons.append(f"max drawdown {s['max_dd'] * 100:.2f}% vs D1 "
                       f"{d1['max_dd'] * 100:.2f}% (shallower)")
    else:
        reasons.append(f"max drawdown {s['max_dd'] * 100:.2f}% vs D1 "
                       f"{d1['max_dd'] * 100:.2f}% (deeper or equal)")
    floor = 0.75 * d1['realized']
    if s['realized'] >= floor:
        reasons.append(f"realized P&L ${s['realized']:+,.2f} vs D1 "
                       f"${d1['realized']:+,.2f} (within 25%)")
    else:
        reasons.append(f"realized P&L ${s['realized']:+,.2f} vs D1 "
                       f"${d1['realized']:+,.2f} (more than 25% below)")
    adopt = (s['sharpe'] > d1['sharpe'] and s['max_dd'] > d1['max_dd']
             and s['realized'] >= floor)
    return ('ADOPT' if adopt else 'REJECT', reasons)


def _assert_hist_pins(s, ver1, ver2):
    """HIST date-pin (issue #178): the baseline/SPY/adopt-framing prose
    in write_report is the record of the Dec 6, 2026 run (see the dated
    report title), not a template. Assert the computed stats it cites
    still match that record; a re-run on different inputs fails loudly
    here instead of emitting stale conclusions. Output is unchanged
    when they match."""
    d1, v1, v2 = s['D1'], s['V1'], s['V2']

    def pin(cond, what):
        # Explicit raise, not bare assert: python -O must not strip
        # the pin (PR #183 review BLOCK).
        if not cond:
            raise AssertionError('HIST pin (Dec 6, 2026 issue #19 record): ' + what)

    def close(got, want, tol, what):
        pin(got is not None and abs(got - want) <= tol,
            f'{what} {got!r} != recorded {want!r}')

    # Baseline D1 + SPY buy-and-hold line.
    close(d1['ret'], 0.3065, 0.001, 'D1 return')
    close(d1['realized'], 613.91, 0.06, 'D1 realized')
    close(d1['max_dd'], -0.2793, 0.001, 'D1 max drawdown')
    close(d1['pf'], 1.08, 0.006, 'D1 profit factor')
    close(d1.get('spy_ret'), 0.5420, 0.001, 'SPY buy-and-hold return')
    close(d1.get('spy_max_dd'), -0.1900, 0.001, 'SPY max drawdown')
    # Adopt framing: recorded verdicts are V1 REJECT (realized
    # give-back) and V2 ADOPT (risk-adjusted gain, no give-back).
    pin((ver1, ver2) == ('REJECT', 'ADOPT'),
        f'recorded verdicts V1 REJECT / V2 ADOPT, got {ver1}/{ver2}')
    close(v1['realized'], 203.81, 0.06, 'V1 realized')
    close(v2['realized'], 668.48, 0.06, 'V2 realized')
    close(d1['sharpe'], 0.50, 0.006, 'D1 Sharpe')
    close(v1['sharpe'], 0.30, 0.006, 'V1 Sharpe')
    close(v2['sharpe'], 0.52, 0.006, 'V2 Sharpe')
    close(v1['max_dd'], -0.1449, 0.001, 'V1 max drawdown')
    close(v2['max_dd'], -0.2779, 0.001, 'V2 max drawdown')
    pin(v1['realized'] < d1['realized'] < v2['realized'],
        'V1 realized give-back, V2 realized gain vs D1')


def write_report(s, t10, stats, results, scales):
    d1, v1, v2 = s['D1'], s['V1'], s['V2']
    ver1, why1 = verdict_for('V1', v1, d1)
    ver2, why2 = verdict_for('V2', v2, d1)
    _assert_hist_pins(s, ver1, ver2)
    lines = []
    lines.append('# Issue #19 — volatility-targeting overlay on the D1 '
                 'book (Barroso & Santa-Clara), Dec 6 2026')
    lines.append('')
    lines.append('Question: D1 takes the same $20 risk per trade '
                 'regardless of market volatility, so it is fully '
                 'exposed exactly when momentum crashes cluster — '
                 'after market declines, in high-volatility panic '
                 'states (Daniel & Moskowitz 2016). Does scaling each '
                 'day\'s new-entry risk by the inverse of trailing '
                 'realized volatility improve the risk-adjusted result '
                 '(Barroso & Santa-Clara 2015: scaling a momentum '
                 'portfolio by the inverse of its trailing 6-month '
                 'realized volatility to a 12% target nearly doubled '
                 'Sharpe, 0.53 to 0.97, and cut max drawdown from -97% '
                 'to -45%)?')
    lines.append('')
    lines.append('Baseline is D1 (ATR risk shell + skip over-$300 buys + '
                 'no position cap, full window Jan 1 2024 -> Dec 4 2026, '
                 'score-only entries): +30.65%, realized +$613.91, max '
                 'drawdown -27.93%, profit factor 1.08. Crypto rules '
                 'unchanged in all variants (fixed $100 notional, -5% '
                 'stop, +5% exit). Pure simulation on historical bars '
                 '— no orders were placed.')
    lines.append('')
    lines.append('## Pre-registered design and pass criteria')
    lines.append('')
    lines.append('V1 (primary, Barroso & Santa-Clara form): scale each '
                 'decision day\'s new stock-entry risk by min(1, 0.12 / '
                 'annualized 126-day realized vol of D1\'s own daily '
                 'returns). Two-pass: the scale series is derived from '
                 'the D1 run\'s equity curve, then applied to a fresh '
                 'run. Scale = 1.0 during the ~126-day warm-up.')
    lines.append('')
    lines.append('V2 (Design-1 form, Dec 4 report section 1c / Design '
                 '1): scale = min(1, 0.20 / annualized SPY 21-day '
                 'realized vol), computed from SPY closes in the bars '
                 'cache.')
    lines.append('')
    lines.append('In both variants the scale applies to new stock '
                 'entries only (risk = $20 x scale); existing positions '
                 'are not resized and crypto is untouched. No '
                 'look-ahead: a day\'s scale uses returns through that '
                 'day\'s close only.')
    lines.append('')
    lines.append('Pass criteria, fixed before running: ADOPT a variant '
                 'if Sharpe improves vs D1 AND max drawdown is '
                 'shallower than D1 AND realized P&L is no more than '
                 '25% below D1; REJECT if Sharpe worsens OR max '
                 'drawdown deepens OR realized P&L falls more than 25% '
                 'below D1. Sharpe is annualized from daily '
                 'equity-curve returns, mean / sample-std x sqrt(252), '
                 'risk-free 0.')
    lines.append('')
    lines.append('## Variants vs D1 — full window')
    lines.append('')
    lines.append('| Metric | D1 | V1 (strategy vol, 126d / 12%) | '
                 'V2 (SPY vol, 21d / 20%) |')
    lines.append('|---|---:|---:|---:|')
    lines.append(f'| Final value | ${d1["end_val"]:,.2f} | '
                 f'${v1["end_val"]:,.2f} | ${v2["end_val"]:,.2f} |')
    lines.append(f'| Return | {d1["ret"] * 100:+.2f}% | '
                 f'{v1["ret"] * 100:+.2f}% | {v2["ret"] * 100:+.2f}% |')
    lines.append(f'| Sharpe (annualized, rf 0) | {d1["sharpe"]:.2f} | '
                 f'{v1["sharpe"]:.2f} | {v2["sharpe"]:.2f} |')
    lines.append(f'| Max drawdown | {d1["max_dd"] * 100:.2f}% | '
                 f'{v1["max_dd"] * 100:.2f}% | {v2["max_dd"] * 100:.2f}% |')
    lines.append(f'| Buys | {d1["n_buys"]} | {v1["n_buys"]} | '
                 f'{v2["n_buys"]} |')
    lines.append(f'| Closed positions | {d1["n_closed"]} | '
                 f'{v1["n_closed"]} | {v2["n_closed"]} |')
    lines.append(f'| Win rate (closed) | {d1["win_rate"] * 100:.1f}% | '
                 f'{v1["win_rate"] * 100:.1f}% | '
                 f'{v2["win_rate"] * 100:.1f}% |')
    lines.append(f'| Profit factor | {d1["pf"]:.2f} | {v1["pf"]:.2f} | '
                 f'{v2["pf"]:.2f} |')
    lines.append(f'| Realized P&L | ${d1["realized"]:+,.2f} | '
                 f'${v1["realized"]:+,.2f} | ${v2["realized"]:+,.2f} |')
    lines.append(f'| Avg win | ${d1["avg_win"]:,.2f} '
                 f'({d1["avg_win_r"]:+.2f}R) | ${v1["avg_win"]:,.2f} '
                 f'({v1["avg_win_r"]:+.2f}R) | ${v2["avg_win"]:,.2f} '
                 f'({v2["avg_win_r"]:+.2f}R) |')
    lines.append(f'| Avg loss | ${d1["avg_loss"]:,.2f} '
                 f'({d1["avg_loss_r"]:+.2f}R) | ${v1["avg_loss"]:,.2f} '
                 f'({v1["avg_loss_r"]:+.2f}R) | ${v2["avg_loss"]:,.2f} '
                 f'({v2["avg_loss_r"]:+.2f}R) |')
    lines.append(f'| Open at end | {d1["n_open"]} | {v1["n_open"]} | '
                 f'{v2["n_open"]} |')
    lines.append(f'| Peak simultaneous positions | {d1["peak_pos"]} | '
                 f'{v1["peak_pos"]} | {v2["peak_pos"]} |')
    lines.append(f'| Top-10 wins sum | ${t10["D1"][0]:+,.2f} | '
                 f'${t10["V1"][0]:+,.2f} | ${t10["V2"][0]:+,.2f} |')
    lines.append(f'| Top-10 share of realized P&L | '
                 f'{_fmt_share(t10["D1"][2])} | '
                 f'{_fmt_share(t10["V1"][2])} | '
                 f'{_fmt_share(t10["V2"][2])} |')
    lines.append('- SPY buy-and-hold, same window: +54.20% '
                 '(max drawdown -19.00%).')
    lines.append('')
    lines.append('### By year (entered / closed / realized P&L)')
    lines.append('')
    lines.append('| Year | D1 | V1 | V2 |')
    lines.append('|-----:|---:|---:|---:|')
    for y in ('2024', '2025', '2026'):
        cells = []
        for v in (d1, v1, v2):
            yo = v['years'].get(y, {})
            cells.append(f'{yo.get("entered", 0)} / '
                         f'{yo.get("closed", 0)} / '
                         f'${yo.get("realized", 0.0):+,.2f}')
        lines.append(f'| {y} | ' + ' | '.join(cells) + ' |')
    lines.append('')
    lines.append('### Exits by reason')
    lines.append('')
    for reason in ('TP5', 'TP10', 'STOP-ATR', 'STOP-ATR-GAP', 'CHAND',
                   'CHAND-GAP', 'TIME-10', 'TIME-21', 'STOP', 'STOP-GAP'):
        n_d1 = d1['by_reason'].get(reason, 0)
        n_v1 = v1['by_reason'].get(reason, 0)
        n_v2 = v2['by_reason'].get(reason, 0)
        if n_d1 or n_v1 or n_v2:
            lines.append(f'- {reason}: D1 {n_d1}, V1 {n_v1}, V2 {n_v2}')
    lines.append('')
    lines.append('### How much the overlay actually bound')
    lines.append('')
    for label, st, sv in (('V1', stats['V1'], v1),
                          ('V2', stats['V2'], v2)):
        lines.append(f'- {label}: scale < 1 on {st["n_scaled"]} of '
                     f'{st["n_days"]} decision days; minimum scale '
                     f'{st["min_scale"]:.2f}; mean scale over decision '
                     f'days {st["mean_scale"]:.2f}; buys placed at '
                     f'scale < 1: {sv["n_scaled_buys"]} of '
                     f'{sv["n_stock_buys"]} stock buys (mean scale '
                     f'over stock buys {sv["avg_scale"]:.2f}).')
        low = ', '.join(f'{d} ({v:.2f})' for v, d in st['lowest'])
        lines.append(f'  Lowest scales: {low}.')
    lines.append('')
    lines.append('## Top 5 best closed positions (by realized P&L)')
    lines.append('')
    for label in ('D1', 'V1', 'V2'):
        lines.append(f'### {label}')
        lines.append('')
        for c in sorted(results[label]['closed'],
                        key=lambda c: -c['realized'])[:5]:
            lines.append(f'- {c["sym"]}: {c["entry_date"]} -> '
                         f'{c["exit_date"]}, ${c["entry"]:.2f} -> '
                         f'${c["exit"]:.2f}, ${c["realized"]:+,.2f} '
                         f'({c["R"]:+.2f}R), {c["reason"]}, '
                         f'score {c["score"]}/5')
        lines.append('')
    lines.append('## Caveats — read before trusting the number')
    lines.append('')
    lines.append('- **One window is one sample.** The full window is a '
                 'single 3-year sample (strong bull market plus the '
                 '2025-2026 drawdown). A good result here does NOT prove '
                 'the variant — it only checks it against D1 on the same '
                 'data. Do not tune thresholds on this window to make '
                 'the number look better.')
    lines.append('- **Survivorship bias.** universe.txt is today\'s S&P '
                 '500 (Dec 2025) applied to 2024-2026. Names that were '
                 'delisted, acquired, or dropped from the index since '
                 '2024 are missing, which flatters the result.')
    lines.append('- **Warm-up data.** Bars from Nov-Dec 2023 are used '
                 'only to compute MA20/RSI/ATR for early Jan 2024 '
                 'decisions. No trade is placed before Jan 2024 and no '
                 'future data is used at any decision.')
    lines.append('- **No look-ahead.** Every signal uses closes through '
                 'the decision day only; execution is at the next open; '
                 'the Chandelier ratchet uses the prior bar\'s value. '
                 'V1\'s scale series is derived from the D1 run, which '
                 'is itself computed from closes only — but it is a '
                 'two-pass approximation: the scale uses D1\'s realized '
                 'volatility, not the variant\'s own. A fully '
                 'self-consistent version would iterate the vol '
                 'estimate on the variant\'s own returns.')
    lines.append('- **New entries only.** The overlay scales the risk '
                 'of buys decided on high-vol days; positions already '
                 'open keep their entry size, so the book de-risks '
                 'only as old positions exit and new ones enter '
                 'smaller. A same-day portfolio-wide resize would need '
                 'partial sells, which trade.py does not implement.')
    lines.append('- **Small-account warning (issue #19).** The '
                 'independent Oct 2026 replication cited in the issue '
                 '(donttrade.ca) found vol-scaled momentum improved '
                 'Sharpe at portfolio scale (0.78 vs 0.37) but its '
                 '5-position small-account version failed all of its '
                 'kill criteria. This test is at this account\'s scale '
                 '(up to ~13 simultaneous positions, $20 risk), so the '
                 'result here is the scale-relevant one — do not import '
                 'the portfolio-level Sharpe doubling as an expectation.')
    lines.append('- **Daily-close decisions vs the hourly live bot.** '
                 'The live bot checks positions hourly and can exit '
                 'intraday on a stop touch; this sim checks once per '
                 'day. The live bot also does real-world research (fresh '
                 'catalyst) before buying; this sim buys every '
                 'score-qualified name, so it is an upper bound on '
                 'trade frequency.')
    lines.append('- **No commissions/fees; no slippage** except the '
                 'gap-aware stop (open below the stop fills at the '
                 'open).')
    lines.append('')
    lines.append('## Verdict (from the pre-registered criteria)')
    lines.append('')
    lines.append(f'**V1: {ver1}.** ' + '; '.join(why1) + '.')
    lines.append('')
    lines.append(f'**V2: {ver2}.** ' + '; '.join(why2) + '.')
    lines.append('')
    lines.append('What "adopt" would mean here: the variant is the '
                 'recommended live-rule candidate, not a live change. '
                 'This PR is diagnostic only — STRATEGY.md is '
                 'untouched. A live adoption would need the scale '
                 'computed in trade.py from the live equity curve (V1) '
                 'or SPY bars (V2) at each decision, plus Ben\'s call '
                 'on whether the risk-adjusted gain is worth the '
                 'realized give-back and the one-window caveat.')
    lines.append('')
    text = '\n'.join(lines)
    with open(REPORT, 'w') as f:
        f.write(text + '\n')
    print(text)
    log(f'report: {REPORT}')


def main():
    with open(CACHE) as f:
        cache = json.load(f)
    log('precomputing (scores + ATR maps, full window) ...')
    pre = precompute(cache)
    pre['feed'] = cache.get('feed', 'unknown')
    pre['spy_dates_all'] = [b[0] for b in cache['symbols']['SPY']]

    log('D1: baseline re-run (regression check) ...')
    d1 = simulate(pre, SIM_START, SIM_END, skip_over_cap=True,
                  label='D1')
    # Regression check: D1 must reproduce the Dec 5 trade log exactly.
    tmp = '/tmp/issue19-d1-repro.csv'
    write_tradelog(tmp, d1['events'])
    with open(tmp) as f:
        repro = f.read()
    with open(D1_LOG) as f:
        orig = f.read()
    if repro == orig:
        log('D1 REGRESSION CHECK PASSED: trade log identical to Dec 5')
    else:
        log('D1 REGRESSION CHECK FAILED: trade log differs from Dec 5 — '
            'see /tmp/issue19-d1-diff.txt')
        with open('/tmp/issue19-d1-diff.txt', 'w') as f:
            import difflib
            f.writelines(difflib.unified_diff(
                orig.splitlines(keepends=True),
                repro.splitlines(keepends=True),
                fromfile='dec5-d1', tofile='repro-d1'))

    log('V1: strategy-vol scale (126d / 12%) ...')
    scale_v1 = build_strategy_vol_scale(d1['equity_curve'])
    v1 = simulate(pre, SIM_START, SIM_END, skip_over_cap=True,
                  label='V1', risk_scale=scale_v1)
    log('V2: SPY-vol scale (21d / 20%) ...')
    scale_v2 = build_spy_vol_scale(cache['symbols']['SPY'])
    v2 = simulate(pre, SIM_START, SIM_END, skip_over_cap=True,
                  label='V2', risk_scale=scale_v2)

    s = {r['label']: summarize(r) for r in (d1, v1, v2)}
    for label, res in (('D1', d1), ('V1', v1), ('V2', v2)):
        s[label]['sharpe'] = sharpe(res['equity_curve'])
    t10 = {r['label']: top10_concentration(r['closed'])
           for r in (d1, v1, v2)}
    stats = {'V1': scale_stats(scale_v1, d1['spy_dates']),
             'V2': scale_stats(scale_v2, d1['spy_dates'])}
    write_report(s, t10, stats, {'D1': d1, 'V1': v1, 'V2': v2},
                 {'V1': scale_v1, 'V2': scale_v2})
    write_tradelog(os.path.join(
        HERE, 'backtest-walkforward-2026-12-06-issue19-v1-trades.csv'),
        v1['events'])
    write_tradelog(os.path.join(
        HERE, 'backtest-walkforward-2026-12-06-issue19-v2-trades.csv'),
        v2['events'])
    log('V1 scaled buys: %d/%d, V2 scaled buys: %d/%d'
        % (s['V1']['n_scaled_buys'], s['V1']['n_stock_buys'],
           s['V2']['n_scaled_buys'], s['V2']['n_stock_buys']))


if __name__ == '__main__':
    main()
