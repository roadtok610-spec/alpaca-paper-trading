#!/usr/bin/env python3
"""Diagnostic for issue #16: ATR-extension veto on the D1 walk-forward.

Pre-registered design (issue #16, from the Dec 4 quant report §2b and the
IJECM 2017 distance-to-MA finding): veto a stock buy when the decision-day
close is more than 2x its own 14-day ATR above the 20-day MA, or more
than 10% above the 20-day MA. The thresholds were fixed before running
anything; they are NOT tuned to this window.

Runs the D1 diagnostic from backtest_walkforward_combined.py (full window
Jan 1 2024 -> Dec 4 2026, skip over-$300 buys instead of shrinking them)
twice — once as-is, once with the veto — and compares realized P&L, win
rate, and the count of -1R losses on extended entries. Pure simulation on
cached bars; places NO orders and makes NO network calls.
"""
import csv
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from backtest_walkforward_combined import (  # noqa: E402
    CACHE, SIM_START, SIM_END, log, precompute, simulate, summarize,
    write_tradelog)

HERE = os.path.dirname(os.path.abspath(__file__))
REPORT = os.path.join(HERE, 'backtest-atr-extension-veto-2026-12-06.md')
TRADES = os.path.join(HERE, 'backtest-atr-extension-veto-2026-12-06-trades.csv')
EXTENDED = os.path.join(
    HERE, 'backtest-atr-extension-veto-2026-12-06-extended-entries.csv')

VETO_MULT = 2.0   # (close - MA20) > 2 x ATR(14)  — pre-registered
VETO_PCT = 0.10   # close > 10% above MA20        — pre-registered


def is_extended(c):
    """Was this closed stock position extended at its decision day?"""
    ext_atr = c.get('ext_atr')
    ext_pct = c.get('ext_pct')
    return ((ext_atr is not None and ext_atr > VETO_MULT)
            or (ext_pct is not None and ext_pct > VETO_PCT))


def extended_analysis(closed):
    """Outcomes of the D1 entries the veto would have blocked."""
    ext = [c for c in closed if c['kind'] == 'stock' and is_extended(c)]
    wins = [c for c in ext if c['realized'] > 0]
    losses = [c for c in ext if c['realized'] <= 0]
    # -1R losses: full stop-outs, R at or below -0.9 (R is realized / $ at
    # risk, and a stock stop-out is -1R by construction).
    full_stops = [c for c in ext if c['R'] <= -0.9]
    return {
        'n': len(ext),
        'realized': sum(c['realized'] for c in ext),
        'n_wins': len(wins),
        'n_losses': len(losses),
        'win_rate': len(wins) / len(ext) if ext else 0.0,
        'avg_r': (sum(c['R'] for c in ext) / len(ext)) if ext else 0.0,
        'n_full_stops': len(full_stops),
        'full_stop_pnl': sum(c['realized'] for c in full_stops),
        'rows': ext,
    }


def write_extended_csv(path, rows):
    with open(path, 'w', newline='') as f:
        w = csv.writer(f)
        w.writerow(['symbol', 'entry_date', 'exit_date', 'entry', 'exit',
                    'realized_pnl_usd', 'R', 'reason', 'score_at_entry',
                    'ext_atr', 'ext_pct'])
        for c in sorted(rows, key=lambda c: c['realized']):
            w.writerow([c['sym'], c['entry_date'], c['exit_date'],
                        f"{c['entry']:.4f}", f"{c['exit']:.4f}",
                        f"{c['realized']:.2f}", f"{c['R']:.2f}",
                        c['reason'], c['score'],
                        f"{c['ext_atr']:.2f}" if c.get('ext_atr') is not None else '',
                        f"{c['ext_pct'] * 100:.1f}%"
                        if c.get('ext_pct') is not None else ''])


def fmt_money(x):
    return f'${x:+,.2f}'


def _assert_hist_pins(s1, s2, ext, ext_open):
    """HIST date-pin (issue #178): the verdict/caveat prose below is the
    record of the Dec 6, 2026 run (see the dated report title), not a
    template. Assert the computed stats it cites still match that
    record; a re-run on different inputs fails loudly here instead of
    emitting stale conclusions. Output is unchanged when they match.
    The survivorship-'equally' and chasing-guard marginal-value caveats
    have no computable input in this script (no delisted universe, no
    ret5/range fields on ext rows); they are guarded only by this
    whole-record pin plus the dated header."""
    def pin(cond, what):
        # Explicit raise, not bare assert: python -O must not strip
        # the pin (PR #183 review BLOCK).
        if not cond:
            raise AssertionError('HIST pin (Dec 6, 2026 ATR-veto record): ' + what)

    def close(got, want, tol, what):
        pin(got is not None and abs(got - want) <= tol,
            f'{what} {got!r} != recorded {want!r}')

    n_open = ext_open if isinstance(ext_open, int) else len(ext_open)
    # Headline / verdict branch: REJECT (worse P&L and win rate), so the
    # ADOPT and TEST FURTHER wordings must not emit on this record.
    close(s1['realized'], 613.91, 0.06, 'D1 realized')
    close(s2['realized'], 310.67, 0.06, 'D1+veto realized')
    close(s1['win_rate'], 0.481, 0.001, 'D1 win rate')
    close(s2['win_rate'], 0.455, 0.001, 'D1+veto win rate')
    pin(s2['realized'] < s1['realized']
        and s2['win_rate'] < s1['win_rate'],
        'recorded verdict branch is REJECT, not ADOPT/TEST FURTHER')
    # Blocked entries were net losers; worst gapped -2R to -3R.
    close(ext['realized'], -203.44, 0.06, 'extended realized')
    pin(ext['realized'] < 0, 'extended entries were net losers')
    pin(ext['n_full_stops'] == 87,
        f"extended -1R stop-outs {ext['n_full_stops']} != recorded 87")
    rows = ext['rows']
    pin(bool(rows), 'extended rows present')
    close(min(c['R'] for c in rows), -3.04, 0.06, 'worst extended R')
    # Veto breadth / replacement buys did worse / buys fall by only 63.
    pin(s2['n_veto_ext'] == 21863,
        f"candidate-days vetoed {s2['n_veto_ext']} != recorded 21863")
    close((s1['realized'] - ext['realized']) - s2['realized'], 506.68,
          0.06, 'replacement-buy shortfall')
    pin(ext['n'] == 383, f"extended entries {ext['n']} != recorded 383")
    pin(n_open == 1, f'extended still open {n_open} != recorded 1')
    pin(s1['n_buys'] == 1078 and s2['n_buys'] == 1015
        and s1['n_buys'] - s2['n_buys'] == 63,
        f"buys {s1['n_buys']}->{s2['n_buys']} != recorded 1078->1015 "
        '(fall of 63, most blocked entries replaced)')
    pin(s2['n_veto_ext'] > 10 * (ext['n'] + n_open),
        'most vetoed candidate-days would never have been bought')
    # Best blocked winners +1.8R to +2.9R (heading needs real winners).
    winners = sorted((c for c in rows if c['realized'] > 0),
                     key=lambda c: -c['realized'])[:5]
    pin(len(winners) == 5, 'best-extended heading needs five winners')
    for c, want_r in zip(winners, (2.86, 2.70, 2.00, 1.83, 1.80)):
        close(c['R'], want_r, 0.06, f"best blocked winner {c['sym']} R")


def main():
    with open(CACHE) as f:
        cache = json.load(f)
    log('precomputing (scores + ATR/MA maps, full window) ...')
    pre = precompute(cache)
    pre['feed'] = cache.get('feed', 'unknown')
    pre['spy_dates_all'] = [b[0] for b in cache['symbols']['SPY']]

    log('D1 baseline: full window, skip over $300 ...')
    d1 = simulate(pre, SIM_START, SIM_END, skip_over_cap=True, label='D1')
    log('D1+veto: same, with the ATR-extension veto ...')
    veto = simulate(pre, SIM_START, SIM_END, skip_over_cap=True,
                    extension_veto=True, label='D1+veto')
    s1, s2 = summarize(d1), summarize(veto)
    ext = extended_analysis(d1['closed'])
    ext_open = [sym for sym, pos in d1['positions'].items()
                if pos['kind'] == 'stock'
                and ((pos.get('ext_atr') is not None
                      and pos['ext_atr'] > VETO_MULT)
                     or (pos.get('ext_pct') is not None
                         and pos['ext_pct'] > VETO_PCT))]

    # Recommendation from the pre-registered comparison. Decision rule,
    # fixed with the design: ADOPT only if the veto improves realized
    # P&L without hurting the win rate (and the blocked entries were net
    # losers); REJECT if it is worse on BOTH headline criteria — the
    # threshold then fails the comparison the issue pre-registered;
    # TEST FURTHER only when the headline is mixed.
    _assert_hist_pins(s1, s2, ext, ext_open)
    pnl_better = s2['realized'] > s1['realized']
    win_better = s2['win_rate'] >= s1['win_rate']
    ext_net_loser = ext['realized'] < 0
    if pnl_better and win_better and ext_net_loser:
        verdict = ('ADOPT — the veto improves realized P&L without '
                   'hurting the win rate, and the entries it blocks were '
                   'net losers in D1. Recommend wiring it into the live '
                   'buy path (as a veto in analyze.score_bars or in the '
                   'trade.py buy check) and re-testing on the next '
                   'walk-forward before it trades live.')
    elif not pnl_better and not win_better:
        verdict = ('REJECT — the pre-registered threshold fails on this '
                   'window: realized P&L is worse by '
                   f'{fmt_money(s2["realized"] - s1["realized"])} and the '
                   'win rate is worse by '
                   f'{(s2["win_rate"] - s1["win_rate"]) * 100:+.1f}pp. Do '
                   'not adopt it and do not re-tune the threshold on this '
                   'window. Note the mechanism is real, not the veto: the '
                   'extended entries the veto blocks were net losers in '
                   'D1 ('
                   f'{fmt_money(ext["realized"])}, {ext["n_full_stops"]} '
                   '-1R stop-outs), and the worst of them gapped through '
                   'their stops at -2R to -3R — the SNAP pattern. But the '
                   'veto as specified is far too broad: it fires on '
                   f'{s2["n_veto_ext"]:,} candidate-days, so it reshapes '
                   'the whole book, and the replacement buys did worse '
                   'than the blocked entries by roughly '
                   f'{fmt_money((s1["realized"] - ext["realized"]) - s2["realized"])} '
                   'relative to simply not buying them. It also gives up '
                   'the extended names that run further (best blocked '
                   'winners +1.8R to +2.9R). A narrower design — e.g. veto '
                   'only when BOTH legs fire, or a higher ATR multiple — '
                   'is a new pre-registered issue, not a tweak here.')
    else:
        verdict = ('TEST FURTHER — mixed evidence (see the table). Do not '
                   'adopt yet. Next step: run the same pre-registered '
                   'veto on the gated Jun–Dec 2026 window and on a '
                   'forward-test window before deciding; do not tune the '
                   'threshold on this window.')

    lines = []
    lines.append('# Issue #16 diagnostic — ATR-extension veto on the D1 '
                 'walk-forward (Dec 6, 2026)')
    lines.append('')
    lines.append('Pre-registered design (issue #16): veto a stock buy when '
                 'the decision-day close is more than **2x its own 14-day '
                 'ATR above the 20-day MA**, or more than **10% above the '
                 '20-day MA**. Thresholds fixed before running; not tuned '
                 'to this window. Source: the Dec 4 quant report §2b, '
                 'citing the distance-to-MA literature (IJECM 2017: '
                 'stocks far above their 20/50-day MA underperform '
                 'nearer-MA stocks over 1–2 weeks; '
                 'https://ijecm.co.uk/wp-content/uploads/2017/12/5123.pdf). '
                 'Motivation: the SNAP stop-out post-mortem '
                 '(journal/2026-12-04.md) — SNAP was bought Dec 2, 2026 '
                 'at +19.1% in 5 days, at 88% of its 5-day range, and '
                 'the 0–5 score awarded 3 of its 5 points for exactly '
                 'that run-up. The Dec 4 chasing guard (cap at 2/5 if up '
                 '>10% in 5d and above 80% of range) catches the extreme '
                 'case only; a name can be extended without tripping it.')
    lines.append('')
    lines.append('Harness: `backtest_walkforward_combined.py` D1 '
                 '(full window Jan 1, 2024 – Dec 4, 2026; skip buys whose '
                 'ATR-sized notional exceeds $300 instead of shrinking; '
                 'all other live rules as in STRATEGY.md). The veto is '
                 'measured at the decision close from data known that '
                 'day — no look-ahead. Crypto buys are unaffected (fixed '
                 '$100 / -5% / +5% rules). Pure simulation on cached '
                 'bars; no orders, no network calls.')
    lines.append('')
    lines.append('## D1 vs D1 + veto (full window)')
    lines.append('')
    lines.append('| Metric | D1 | D1 + veto | Delta |')
    lines.append('|---|---:|---:|---:|')
    lines.append(f'| Final value | ${s1["end_val"]:,.2f} | '
                 f'${s2["end_val"]:,.2f} | '
                 f'{fmt_money(s2["end_val"] - s1["end_val"])} |')
    lines.append(f'| Return | {s1["ret"] * 100:+.2f}% | '
                 f'{s2["ret"] * 100:+.2f}% | '
                 f'{(s2["ret"] - s1["ret"]) * 100:+.2f}pp |')
    lines.append(f'| Max drawdown | {s1["max_dd"] * 100:.2f}% | '
                 f'{s2["max_dd"] * 100:.2f}% | '
                 f'{(s2["max_dd"] - s1["max_dd"]) * 100:+.2f}pp |')
    lines.append(f'| Buys | {s1["n_buys"]} | {s2["n_buys"]} | '
                 f'{s2["n_buys"] - s1["n_buys"]:+d} |')
    lines.append(f'| Closed positions | {s1["n_closed"]} | '
                 f'{s2["n_closed"]} | {s2["n_closed"] - s1["n_closed"]:+d} |')
    lines.append(f'| Win rate (closed) | {s1["win_rate"] * 100:.1f}% | '
                 f'{s2["win_rate"] * 100:.1f}% | '
                 f'{(s2["win_rate"] - s1["win_rate"]) * 100:+.1f}pp |')
    lines.append(f'| Profit factor | {s1["pf"]:.2f} | {s2["pf"]:.2f} | '
                 f'{s2["pf"] - s1["pf"]:+.2f} |')
    lines.append(f'| Realized P&L | {fmt_money(s1["realized"])} | '
                 f'{fmt_money(s2["realized"])} | '
                 f'{fmt_money(s2["realized"] - s1["realized"])} |')
    lines.append(f'| Avg win | ${s1["avg_win"]:,.2f} '
                 f'({s1["avg_win_r"]:+.2f}R) | ${s2["avg_win"]:,.2f} '
                 f'({s2["avg_win_r"]:+.2f}R) | |')
    lines.append(f'| Avg loss | ${s1["avg_loss"]:,.2f} '
                 f'({s1["avg_loss_r"]:+.2f}R) | ${s2["avg_loss"]:,.2f} '
                 f'({s2["avg_loss_r"]:+.2f}R) | |')
    lines.append(f'| Candidate-days vetoed as extended | — | {s2["n_veto_ext"]} | |')
    lines.append(f'| Open at end | {s1["n_open"]} | {s2["n_open"]} | |')
    lines.append('')
    lines.append('- "Candidate-days vetoed" counts every score-qualified '
                 'candidate the veto rejected while the day\'s buy slots '
                 'were still open — most would never have been bought '
                 'anyway (max 2 buys/day). The veto actually blocked '
                 f'{ext["n"]} extended entries D1 bought (plus '
                 f'{len(ext_open)} still open at the end); the variant '
                 'replaced most of them with other names, which is why '
                 'buys fall by only 63 while the book\'s composition '
                 'changes a lot.') 
    lines.append('## What the veto would have blocked in D1')
    lines.append('')
    lines.append('Closed D1 stock positions whose decision-day close was '
                 'extended by the pre-registered definition '
                 '(ext_atr > 2.0 or ext_pct > 10%) — i.e. the entries the '
                 'veto blocks:')
    lines.append('')
    lines.append(f'- Extended closed entries: {ext["n"]} of '
                 f'{len([c for c in d1["closed"] if c["kind"] == "stock"])} '
                 f'closed stock positions')
    lines.append(f'- Their realized P&L: {fmt_money(ext["realized"])} '
                 f'(avg {ext["avg_r"]:+.2f}R per position)')
    lines.append(f'- Win rate on extended entries: '
                 f'{ext["win_rate"] * 100:.1f}% '
                 f'({ext["n_wins"]} wins / {ext["n_losses"]} losses)')
    lines.append(f'- **-1R losses (R <= -0.9, full stop-outs) among '
                 f'extended entries: {ext["n_full_stops"]}, totalling '
                 f'{fmt_money(ext["full_stop_pnl"])}**')
    lines.append(f'- Extended positions still open at the end of D1: '
                 f'{len(ext_open)}')
    lines.append('')
    lines.append('Worst extended entries in D1 (full list in '
                 '`backtest-atr-extension-veto-2026-12-06-extended-entries.csv`):')
    lines.append('')
    for c in sorted(ext['rows'], key=lambda c: c['realized'])[:5]:
        lines.append(f'- {c["sym"]}: {c["entry_date"]} -> {c["exit_date"]}, '
                     f'${c["entry"]:.2f} -> ${c["exit"]:.2f}, '
                     f'{fmt_money(c["realized"])} ({c["R"]:+.2f}R), '
                     f'{c["reason"]}, score {c["score"]}/5, '
                     f'ext {c["ext_atr"]:.2f}x ATR / '
                     f'{c["ext_pct"] * 100:.1f}% above MA20')
    lines.append('')
    if ext['rows']:
        lines.append('Best extended entries in D1 (the winners the veto '
                     'gives up):')
        lines.append('')
        for c in sorted(ext['rows'], key=lambda c: -c['realized'])[:5]:
            if c['realized'] <= 0:
                break
            lines.append(f'- {c["sym"]}: {c["entry_date"]} -> '
                         f'{c["exit_date"]}, '
                         f'{fmt_money(c["realized"])} ({c["R"]:+.2f}R), '
                         f'{c["reason"]}, score {c["score"]}/5, '
                         f'ext {c["ext_atr"]:.2f}x ATR / '
                         f'{c["ext_pct"] * 100:.1f}% above MA20')
        lines.append('')
    lines.append('## D1 + veto exits by reason')
    lines.append('')
    for reason in ('TP5', 'STOP-ATR', 'STOP-ATR-GAP', 'CHAND', 'CHAND-GAP',
                   'TIME-10', 'TIME-21', 'STOP', 'STOP-GAP'):
        n = s2['by_reason'].get(reason, 0)
        if n:
            lines.append(f'- {reason}: {n}')
    lines.append('')
    lines.append('## Verdict')
    lines.append('')
    lines.append(verdict)
    lines.append('')
    lines.append('## Caveats')
    lines.append('')
    lines.append('- One window is one sample (single 3-year window, '
                 'strong bull plus the 2025–2026 drawdown). A good result '
                 'here does not prove the veto — it only checks the '
                 'pre-registered threshold against D1 on the same data.')
    lines.append('- Survivorship bias: universe.txt is today\'s S&P 500 '
                 '(Dec 2025) applied to 2024–2026; delisted/acquired '
                 'names are missing, which flatters both variants '
                 'equally.')
    lines.append('- The veto changes which names are bought, so freed cash '
                 'can fund other buys; the headline delta is the net '
                 'effect, not just the removed extended entries\' P&L.')
    lines.append('- The Dec 4 chasing guard already caps the most extreme '
                 'runners (ret5 > 10% and range > 80%); the veto\'s '
                 'marginal value is on names extended without tripping '
                 'that guard.')
    lines.append('')
    text = '\n'.join(lines)
    with open(REPORT, 'w') as f:
        f.write(text + '\n')
    write_tradelog(TRADES, veto['events'])
    write_extended_csv(EXTENDED, ext['rows'])
    print(text)
    log(f'report: {REPORT}')
    log(f'veto trades: {TRADES}')
    log(f'extended entries: {EXTENDED}')
    log(f'D1: ${s1["end_val"]:,.2f} ({s1["ret"] * 100:+.2f}%), '
        f'{s1["n_buys"]} buys, {s1["n_closed"]} closed, '
        f'win {s1["win_rate"] * 100:.1f}%, PF {s1["pf"]:.2f}, '
        f'realized {fmt_money(s1["realized"])}')
    log(f'D1+veto: ${s2["end_val"]:,.2f} ({s2["ret"] * 100:+.2f}%), '
        f'{s2["n_buys"]} buys, {s2["n_closed"]} closed, '
        f'win {s2["win_rate"] * 100:.1f}%, PF {s2["pf"]:.2f}, '
        f'realized {fmt_money(s2["realized"])}, '
        f'vetoed {s2["n_veto_ext"]}')
    log(f'extended in D1: {ext["n"]} entries, '
        f'{fmt_money(ext["realized"])}, {ext["n_full_stops"]} -1R losses')


if __name__ == '__main__':
    main()
