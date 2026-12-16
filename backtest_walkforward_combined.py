#!/usr/bin/env python3
"""Walk-forward test of the EXACT live rules in STRATEGY.md as of Dec 5 2026:
ATR risk shell (Design 1) + the +5% full exit, combined — before the live
bot first trades under them on Mon Dec 7, 07:00 PT. This combination is
untested; the two components were tested separately and this test says
whether they help or fight each other.

Variants (all from $2,000 flat):
  V1: full window Jan 1 2024 -> Dec 4 2026, score-only entries.
  V2: Jun 1 -> Dec 4 2026, news-gated entries (48h window, CACHED news
      data only — no new API calls; unknown (date, symbol) = veto).
Diagnostics (same code, isolate the two deviations from the shell test):
  D1: V1 rules but SKIP buys whose ATR-sized notional exceeds $300
      (shell-test behavior) instead of shrinking them.
  D2: V1 rules but max 6 positions (shell-test behavior) instead of
      no count cap.

Exact rules simulated (any deviation from STRATEGY.md is flagged in the
report):
- Entries: live score analyze.score_bars (chasing guard), SPY-weak buy
  bar 4 else 3, max 2 buys/day, loser bench on ATR-stop exits only
  (two ATR stops in a calendar week -> benched until next week), no
  TSLA/NVDA, one position per symbol, buys at next open.
- Stocks sizing: risk $20/trade, stop distance 2xATR(14),
  qty = $20 / stop distance. If sized notional < $100, skip. If sized
  notional > $300, shrink qty to $300/entry (live rule; D1 skips
  instead). Buys leaving < $150 cash refused. No count cap (D2: max 6).
- Stocks exits, whichever fires first (checked in this order each day):
  ATR stop at entry - 2xATR(14) fixed at entry (gap at open / touch at
  stop); Chandelier HH(22) - 3xATR(22) ratcheted up only from the prior
  bar's value, initial = min(chand level, stop); +5% full exit at the
  close; time stop day 10 if close <= entry; hard exit day 21.
- Crypto: fixed rules — $100 notional, -5% stop, +5% exit. No shell,
  no time stops, no bench on crypto stops.
- No look-ahead; signals from closes through the decision day only.
- R for a position = realized P&L / actual dollars at risk (qty *
  stop distance for stocks — under $20 for shrunk positions — $5.00
  for crypto). The shell test used a flat $20 risk for every position
  because it skipped over-cap names instead of shrinking them.

Pure simulation: places NO orders. Bars from
bars_cache_2024_2026_adj.json (split-adjusted). News gate from
news_cache_2024_2026.json only (via build_gate_table from
backtest_walkforward_quickprofit.py — same cache-only logic as the
quick-profit runs).
"""
import argparse
import bisect
import csv
import datetime
import hashlib
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import trade  # noqa: F401  (kept for parity; no API calls are made)
from analyze import score_bars
from backtest_walkforward_quickprofit import build_gate_table
from cache_freshness import verify_or_exit
from cost_model import side_cost_dollars, trailing_adv_shares
from sqlite_cache import load_cache
from verdict import compute_verdict

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, 'bars_cache_2024_2026_adj.json')
NEWS_CACHE = os.path.join(HERE, 'news_cache_2024_2026.json')
REPORT = os.path.join(HERE, 'backtest-walkforward-2026-12-05-combined.md')

START_CASH = 2000.0
POS_SIZE_CRYPTO = 100.0
RESERVE = 150.0
MAX_BUYS_PER_DAY = 2
RISK_USD = 20.0       # 1% of $2,000 equity per trade
STOP_ATR = 2.0        # stop = entry - 2 * ATR(14)
CHAND_ATR = 3.0       # chandelier = HH(22) - 3 * ATR(22), ratchet up
TIME_STOP = 10        # exit at close if no progress (close <= entry)
MAX_HOLD = 21         # hard exit at close on day 21 regardless
POS_CAP = 300.0       # live cap (Ben, Dec 5: $250-$350 range, midpoint)
MIN_NOTIONAL = 100.0  # skip if ATR-sized notional is under this
TP_PCT = 0.05         # +5% full exit at the close
BANNED = {'TSLA', 'NVDA'}
SIM_START = '2024-01-01'
SIM_END = '2026-12-04'
COV_START = '2026-06-01'


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def _atr_map(bars, n):
    """date -> ATR(n) from [date, o, h, l, c, v] bars (Wilder-style SMA of TR)."""
    trs, out = [], {}
    for i, b in enumerate(bars):
        if i == 0:
            tr = b[2] - b[3]
        else:
            tr = max(b[2] - b[3], abs(b[2] - bars[i - 1][4]),
                     abs(b[3] - bars[i - 1][4]))
        trs.append(tr)
        if i + 1 >= n:
            out[b[0]] = sum(trs[i - n + 1:i + 1]) / n
    return out


def _ma_map(bars, n):
    """date -> simple moving average of closes over the last n bars."""
    out = {}
    closes = [b[4] for b in bars]
    for i, b in enumerate(bars):
        if i + 1 >= n:
            out[b[0]] = sum(closes[i - n + 1:i + 1]) / n
    return out


def extension_vetoed(close, ma20, atr14, mult=2.0, pct=0.10):
    """ATR-extension veto (issue #16, pre-registered thresholds).

    Veto a buy when the close sits more than ``mult`` x its own 14-day
    ATR above the 20-day MA, or more than ``pct`` above the 20-day MA.
    Missing or non-positive inputs cannot be measured, so they do not
    veto — the veto only fires on a measured extension.
    """
    if close is None or ma20 is None or atr14 is None:
        return False
    if atr14 <= 0 or ma20 <= 0:
        return False
    return (close - ma20) > mult * atr14 or close > ma20 * (1 + pct)


def mom13612(closes):
    """13612W momentum score (Keller & Keuning / VAA, issue #31).

    closes: oldest->newest daily closes, decision-day close last.
    mom = 12*r1m + 4*r3m + 2*r6m + 1*r12m, simple returns over
    21/63/126/252 trading days. The 1-month return skips the most
    recent week (Jegadeesh-Titman): r1m = C[t-5]/C[t-26] - 1, a
    21-trading-day return ending 5 trading days ago, so a 1-day shock
    cannot dominate the score. Returns None when fewer than 253
    closes (252-day lookback + the decision close) or when any
    lookback price is not positive.
    """
    if len(closes) < 253:
        return None
    c_t = closes[-1]
    c_1m_end = closes[-6]    # C[t-5]
    c_1m_start = closes[-27]  # C[t-26]
    c_3m = closes[-64]       # C[t-63]
    c_6m = closes[-127]      # C[t-126]
    c_12m = closes[-253]     # C[t-252]
    if min(c_t, c_1m_end, c_1m_start, c_3m, c_6m, c_12m) <= 0:
        return None
    r1m = c_1m_end / c_1m_start - 1
    r3m = c_t / c_3m - 1
    r6m = c_t / c_6m - 1
    r12m = c_t / c_12m - 1
    return 12 * r1m + 4 * r3m + 2 * r6m + r12m


def _chand_map(bars, atr22):
    """date -> highest high(22) - 3*ATR(22)."""
    out = {}
    for i, b in enumerate(bars):
        if i + 1 >= 22 and b[0] in atr22:
            hh = max(x[2] for x in bars[i - 21:i + 1])
            out[b[0]] = hh - 3.0 * atr22[b[0]]
    return out


def precompute(cache):
    """Shared one-time work: SPY calendar/MA5, bar lookups, ATR maps,
    and the exact live score for every symbol-day in the full window."""
    syms = cache['symbols']
    spy_bars = syms['SPY']
    spy_close = {b[0]: b[4] for b in spy_bars}
    spy_open = {b[0]: b[1] for b in spy_bars}
    spy_ma5 = {}
    _closes = [b[4] for b in spy_bars]
    _dates = [b[0] for b in spy_bars]
    for k in range(4, len(spy_bars)):
        spy_ma5[_dates[k]] = sum(_closes[k - 4:k + 1]) / 5

    bar_of, dates_of = {}, {}
    for s, bars in syms.items():
        dates_of[s] = [b[0] for b in bars]
        bar_of[s] = {b[0]: (b[1], b[2], b[3], b[4]) for b in bars}

    atr14_map, atr22_map, chand_map = {}, {}, {}
    ma20_map = {}
    ma200_map = {}
    for s, bars in syms.items():
        a14 = _atr_map(bars, 14)
        a22 = _atr_map(bars, 22)
        atr14_map[s] = a14
        atr22_map[s] = a22
        chand_map[s] = _chand_map(bars, a22)
        ma20_map[s] = _ma_map(bars, 20)
        ma200_map[s] = _ma_map(bars, 200)
    log('  ATR maps built for %d symbols' % len(atr14_map))

    log('scoring all symbol-days (exact analyze.score_bars) ...')
    scores_by_date = {}
    mom_by_date = {}
    n_scored = 0
    n_mom = 0
    for s, bars in syms.items():
        if s == 'SPY':
            continue
        for k, b in enumerate(bars):
            d = b[0]
            if d < SIM_START or d > SIM_END:
                continue
            if k + 1 < 21:
                continue
            window = [{'t': x[0], 'o': x[1], 'h': x[2], 'l': x[3],
                       'c': x[4], 'v': x[5]} for x in bars[max(0, k - 24):k + 1]]
            sc = score_bars(window)
            if sc is None:
                continue
            scores_by_date.setdefault(d, []).append(
                (s, sc['score'], sc['ret5']))
            n_scored += 1
            # 13612W momentum (issue #31): needs 253 closes, so it
            # only exists once a symbol has a full year of history.
            if k + 1 >= 253:
                mcloses = [x[4] for x in bars[k - 252:k + 1]]
                mom = mom13612(mcloses)
                if mom is not None:
                    ret5m = (mcloses[-1] / mcloses[-6] - 1) * 100
                    mom_by_date.setdefault(d, []).append((s, mom, ret5m))
                    n_mom += 1
    log(f'  scored {n_scored} symbol-days')
    log(f'  13612W momentum computed for {n_mom} symbol-days')
    return {'symbols': syms, 'spy_close': spy_close, 'spy_open': spy_open,
            'spy_ma5': spy_ma5, 'bar_of': bar_of, 'dates_of': dates_of,
            'atr14_map': atr14_map, 'atr22_map': atr22_map,
            'chand_map': chand_map, 'ma20_map': ma20_map,
            'ma200_map': ma200_map,
            'scores_by_date': scores_by_date,
            'mom_by_date': mom_by_date}


def simulate(pre, sim_start, sim_end, news_gate=False, gate_table=None,
             skip_over_cap=False, max_pos=None, label='',
             stop_atr=None, use_chand=True, extension_veto=False,
             tp_mode='full5', risk_scale=None, rank_by='score',
             costs=None, max_buys_per_day=MAX_BUYS_PER_DAY,
             smallcap_symbols=None, thincap_symbols=None):
    """One walk-forward run of the combined live rules.

    skip_over_cap=True: D1 diagnostic — skip buys whose ATR-sized
    notional exceeds POS_CAP (shell-test behavior) instead of shrinking.
    max_pos=int: D2 diagnostic — cap the number of simultaneous
    positions (shell-test behavior was 6); None = no count cap (live).
    stop_atr=float: issue-8 diagnostic — ATR stop multiplier (default
    STOP_ATR = 2.0); qty is re-scaled so risk stays $20/trade.
    use_chand=False: issue-8 diagnostic — disable the Chandelier exit
    entirely (ATR stop, +5%, time stops only).
    extension_veto=True: issue #16 diagnostic — veto a stock buy when
    the decision-day close is more than 2xATR(14) above its 20-day MA
    or more than 10% above the MA (pre-registered thresholds; see
    extension_vetoed). Crypto buys are unaffected.
    tp_mode: profit-taking rule for stocks (crypto always keeps the
    fixed +5% exit):
      'full5'  — full exit at +5% at the close (live rule; default).
      'trim5'  — sell half at +5% at the close (TRIM5 event, books the
                 half's P&L), let the rest ride the Chandelier and
                 time stops. A position trims at most once.
      'full10' — full exit at +10% at the close instead of +5%.
    risk_scale: issue #19 diagnostic — optional dict date -> float
      (0 < scale <= 1) applied to the STOCK risk of buys decided on
      that date: qty = RISK_USD * scale / stop distance, so both the
      dollars at risk and the sized notional shrink by the scale.
      Crypto buys are unaffected (fixed $100 notional). A missing date
      defaults to 1.0 (no scaling). None (default) leaves the old
      behaviour exactly unchanged. The scale is a property of the
      decision day, so it must be computed from data known at that
      day's close only — no look-ahead.
    rank_by: entry ranking (issue #31 diagnostic).
      'score' (default) — the live 0-5 score, buy bar 3 (4 when SPY
      is weak), ranked by score then 5-day return. Unchanged.
      'mom13612' — replace the score ranking with the 13612W
      momentum rank: candidates are ranked by mom (descending),
      the buy bar is mom > 0, and the candidate's decision-day close
      must be above its own 200-day MA. The SPY-weak score bar does
      not apply (it gates the 0-5 score, which is not used here).
      Everything else — risk shell, exits, max buys/day (see
      max_buys_per_day), loser bench, sizing, crypto rules — is
      identical. The position and event 'score' fields carry the mom
      value in this mode.
    costs: transaction-cost model (issue #32 diagnostic, a
      cost_model.CostModel) or None (default). When given, the buy-side
      and sell-side cost of every fill is computed from fill-time data
      — ATR(14)/price as sigma, trailing-60-day ADV, filled notional
      and shares, with the spread by position kind (issue #54: crypto
      fills at the crypto half-spread) — and recorded on the closed
      position ('cost_buy', 'cost_trim', 'cost_sell', 'cost'). Costs are a DIAGNOSTIC
      OVERLAY: they change no fill, no cash balance and no gross
      realized P&L, so a cost run reproduces its control run exactly
      and the re-score (net = gross - cost) isolates the cost effect.
      None leaves the old behaviour exactly unchanged.
    max_buys_per_day: issue #44 diagnostic — cap on buys per day
      (default MAX_BUYS_PER_DAY = 2, the D1-tested value). None =
      uncapped: buy every candidate that passes the filters until cash
      (or max_pos) stops it. An int caps the day's buys at that number.
      The live bot's own cap lives in trade.py, not here.
    smallcap_symbols: issue #92 — an optional set of symbols in the
      small/mid-cap slice. When given (and costs is not None), fills
      for those symbols are charged the model's small-cap half-spread
      instead of the equity half-spread; the position kind stays
      'stock', so exits, the loser bench and the trade log are
      untouched. None (default) leaves the old behaviour exactly
      unchanged.
    thincap_symbols: issue #101 — same plumbing for the $5-50M/day
      ADV band slice, charged the model's thin-cap half-spread. A
      symbol in both sets is charged as thincap (the thinner tier
      wins). None (default) leaves behaviour unchanged.
    """
    tp_pct = TP_PCT if tp_mode != 'full10' else 0.10
    syms = pre['symbols']
    spy_bars = syms['SPY']
    spy_dates = [b[0] for b in spy_bars if sim_start <= b[0] <= sim_end]
    spy_close, spy_open, spy_ma5 = (pre['spy_close'], pre['spy_open'],
                                    pre['spy_ma5'])
    bar_of, dates_of = pre['bar_of'], pre['dates_of']
    atr14_map, chand_map = pre['atr14_map'], pre['chand_map']
    scores_by_date = pre['scores_by_date']
    stop_mult = STOP_ATR if stop_atr is None else stop_atr

    cash = START_CASH
    positions = {}   # sym -> dict(kind, qty, entry, entry_date, realized,
                     #   risk, score, stop[, chand, hold_days, atr,
                     #   shrunk, sized_notional])
    bench_until = {}  # sym -> ISO date (benched until this Monday)
    stop_counts = {}  # (sym, iso_year, iso_week) -> ATR stops this week
    events = []       # [date, sym, action, qty, price, notional,
                      #  realized_pnl, entry_date, entry_price, score, R,
                      #  shrunk, sized_notional]
    closed = []       # closed positions: dict(sym, kind, entry_date,
                      #   exit_date, entry, exit, qty0, realized, risk,
                      #   R, reason, score, chand_exit, hold_days_exit,
                      #   trimmed)
    equity_curve = []
    deployed_cost = []  # end-of-day cost basis of open positions, for the
                        # realized-first verdict (issue #18)
    last_close = {}
    peak = START_CASH
    max_dd = 0.0
    peak_pos = 0
    bench_events = 0
    cand_days = 0
    cand_total = 0
    n_shrunk = 0
    shrunk_notional = 0.0
    n_skip_small = 0   # buys skipped: sized notional < $100
    n_skip_cap = 0     # D1 only: buys skipped: sized notional > $300
    n_skip_cash = 0    # buys skipped: would leave < $150 cash
    n_veto_ext = 0     # issue #16 only: buys vetoed as ATR-extended
    n_cap_blocked = 0  # D2 only: days the 6-position cap blocked a buy
    n_scaled_buys = 0  # issue #19 only: stock buys placed at scale < 1
    n_stock_buys = 0   # issue #19 only: stock buys placed (any scale)
    scale_sum = 0.0    # issue #19 only: sum of scales over stock buys
    total_cost = 0.0   # issue #32 only: round-trip $ costs recorded
    n_cost_fallbacks = 0  # issue #32 only: fills that fell back to
                         # entry-ATR sigma or spread-only (missing ATR/ADV)

    def _fill_cost(notional_, shares_, atr_pct_, adv_, kind='stock'):
        """One side's cost in dollars (issue #32). Counts a fallback
        when sigma or ADV is missing, so the impact term is dropped
        rather than invented (see cost_model.side_cost_dollars).
        `kind` is the position kind ('stock'/'crypto', issue #54):
        crypto fills are charged the crypto half-spread."""
        nonlocal n_cost_fallbacks
        if atr_pct_ <= 0 or adv_ <= 0:
            n_cost_fallbacks += 1
        return side_cost_dollars(notional_, shares_, atr_pct_, adv_,
                                 costs, kind=kind)

    def _cost_kind(sym, kind):
        """Cost kind for a fill (issues #92/#101): a stock in the
        small/mid-cap slice is charged the small-cap half-spread, a
        stock in the thin-cap band slice the thin-cap half-spread.
        The position kind stays 'stock' — only the cost dispatch
        changes, so exits, the loser bench and the trade log are
        untouched. Crypto is never a slice symbol."""
        if kind == 'stock' and sym in (thincap_symbols or ()):
            return 'thincap'
        if kind == 'stock' and sym in (smallcap_symbols or ()):
            return 'smallcap'
        return kind
    gate_days = gate_checks = gate_passes = 0
    gate_vetoes = gate_unknowns = 0
    gate_log = []

    for i, d in enumerate(spy_dates):
        # 1. Manage open positions — exits, whichever fires first.
        for sym in list(positions):
            bar = bar_of[sym].get(d)
            if bar is None:
                continue
            o, h, l, c = bar
            last_close[sym] = c
            pos = positions[sym]
            if pos['entry_date'] == d:
                continue  # entered at today's open; not managed today
            exit_px, reason = None, None
            if pos['kind'] == 'crypto':
                # Fixed rules only: -5% stop, +5% exit. No shell, no
                # time stops, no bench on crypto stops.
                stop = pos['stop']
                if o <= stop:
                    exit_px, reason = o, 'STOP-GAP'
                elif l <= stop:
                    exit_px, reason = stop, 'STOP'
                elif c >= pos['entry'] * (1 + TP_PCT):
                    exit_px, reason = c, 'TP5'
                else:
                    continue
            else:
                pos['hold_days'] += 1
                # Ratchet the Chandelier from the prior bar's value
                # (no look-ahead) — same as the shell test. Skipped
                # when the Chandelier is disabled (issue-8 V-A).
                dl = dates_of[sym]
                j = bisect.bisect_left(dl, d)
                if use_chand and j > 0:
                    prev_ch = chand_map.get(sym, {}).get(dl[j - 1])
                    if prev_ch is not None:
                        pos['chand'] = max(pos['chand'], prev_ch)
                stop = pos['stop']
                ch = pos['chand']
                if o <= stop or o <= ch:
                    exit_px = o
                    reason = ('STOP-ATR-GAP' if o <= stop else 'CHAND-GAP')
                elif l <= stop or l <= ch:
                    exit_px = max(stop, ch)
                    reason = 'STOP-ATR' if stop >= ch else 'CHAND'
                elif (tp_mode == 'trim5'
                        and c >= pos['entry'] * (1 + TP_PCT)
                        and not pos.get('trimmed')):
                    # Trim half at +5%; the rest rides the Chandelier
                    # and time stops. Books the half's P&L now and
                    # keeps the position open at half size.
                    trim_qty = pos['qty'] / 2.0
                    trim_pnl = (c - pos['entry']) * trim_qty
                    cash += trim_qty * c
                    pos['realized'] += trim_pnl
                    if costs is not None:
                        dl_t = dates_of[sym]
                        j_t = bisect.bisect_left(dl_t, d)
                        prev_t = dl_t[j_t - 1] if j_t > 0 else None
                        atr_t = (atr14_map.get(sym, {}).get(prev_t)
                                 if prev_t is not None else None)
                        atr_pct_t = (atr_t / c if atr_t is not None
                                     and atr_t > 0
                                     else pos.get('atr_pct', 0.0))
                        adv_t = trailing_adv_shares(syms[sym], dl_t, d)
                        pos['cost_trim'] = (pos.get('cost_trim', 0.0)
                                            + _fill_cost(trim_qty * c,
                                                         trim_qty,
                                                         atr_pct_t, adv_t,
                                                         _cost_kind(
                                                             sym,
                                                             pos['kind'])))
                    pos['qty'] -= trim_qty
                    pos['trimmed'] = True
                    events.append([d, sym, 'TRIM5', trim_qty, c,
                                   trim_qty * c, trim_pnl,
                                   pos['entry_date'], pos['entry'],
                                   pos['score'],
                                   pos['realized'] / pos['risk'],
                                   pos.get('shrunk', False),
                                   pos.get('sized_notional',
                                           pos['qty'] * pos['entry'])])
                    continue
                elif tp_mode != 'trim5' and c >= pos['entry'] * (1 + tp_pct):
                    exit_px, reason = c, ('TP10' if tp_mode == 'full10'
                                           else 'TP5')
                elif pos['hold_days'] >= MAX_HOLD:
                    exit_px, reason = c, 'TIME-21'
                elif pos['hold_days'] == TIME_STOP and c <= pos['entry']:
                    exit_px, reason = c, 'TIME-10'
                else:
                    continue
            # Full exit.
            pnl = (exit_px - pos['entry']) * pos['qty']
            cash += pos['qty'] * exit_px
            pos['realized'] += pnl
            r_mult = pos['realized'] / pos['risk']
            if costs is not None:
                # Sell-side cost (issue #32): sigma is the ATR(14) of
                # the trading day BEFORE the exit (no look-ahead at
                # the open), falling back to the entry ATR% when the
                # prior bar is missing; ADV is the trailing 60-day
                # mean volume before the exit date.
                dl = dates_of[sym]
                j = bisect.bisect_left(dl, d)
                prev = dl[j - 1] if j > 0 else None
                atr_prev = (atr14_map.get(sym, {}).get(prev)
                            if prev is not None else None)
                if atr_prev is not None and atr_prev > 0:
                    atr_pct_exit = atr_prev / exit_px
                else:
                    atr_pct_exit = pos.get('atr_pct', 0.0)
                adv_exit = trailing_adv_shares(syms[sym], dl, d)
                cost_sell = _fill_cost(pos['qty'] * exit_px, pos['qty'],
                                       atr_pct_exit, adv_exit,
                                       _cost_kind(sym, pos['kind']))
            else:
                cost_sell = 0.0
            cost_total = (pos.get('cost_buy', 0.0)
                          + pos.get('cost_trim', 0.0) + cost_sell)
            total_cost += cost_total
            closed.append({'sym': sym, 'kind': pos['kind'],
                           'entry_date': pos['entry_date'],
                           'exit_date': d, 'entry': pos['entry'],
                           'exit': exit_px, 'qty0': pos['qty'],
                           'realized': pos['realized'], 'risk': pos['risk'],
                           'R': r_mult, 'reason': reason,
                           'score': pos['score'],
                           'chand_exit': pos.get('chand'),
                           'hold_days_exit': pos.get('hold_days', 0),
                           'shrunk': pos.get('shrunk', False),
                           'ext_atr': pos.get('ext_atr'),
                           'ext_pct': pos.get('ext_pct'),
                           'trimmed': pos.get('trimmed', False),
                           'cost_buy': pos.get('cost_buy', 0.0),
                           'cost_trim': pos.get('cost_trim', 0.0),
                           'cost_sell': cost_sell,
                           'cost': cost_total})
            events.append([d, sym, reason, pos['qty'], exit_px,
                           pos['qty'] * exit_px, pnl, pos['entry_date'],
                           pos['entry'], pos['score'], r_mult,
                           pos.get('shrunk', False),
                           pos.get('sized_notional', pos['qty'] * pos['entry'])])
            if (pos['kind'] == 'stock'
                    and reason in ('STOP-ATR', 'STOP-ATR-GAP')):
                y, w, _ = datetime.date.fromisoformat(d).isocalendar()
                key = (sym, y, w)
                stop_counts[key] = stop_counts.get(key, 0) + 1
                if stop_counts[key] == 2:
                    dt = datetime.date.fromisoformat(d)
                    nxt = dt + datetime.timedelta(days=(7 - dt.weekday()))
                    bench_until[sym] = nxt.isoformat()
                    bench_events += 1
            del positions[sym]

        # 2. Buy decisions at today's close, executed at the next open.
        prev = spy_dates[i - 1] if i > 0 else None
        day_chg = (spy_close[d] / spy_close[prev] - 1) if prev else 0.0
        weak = day_chg < -0.01 or spy_close[d] < spy_ma5.get(d, float('inf'))
        buy_bar = 4 if weak else 3
        if rank_by == 'mom13612':
            # Issue #31: rank by 13612W momentum, buy bar mom > 0,
            # close above the candidate's own 200-day MA. The 0-5
            # score and its SPY-weak bar play no role here.
            # Issue #40: candidate counts use the same definition as
            # the score branch — cand_total counts candidates passing
            # the buy bar (mom > 0 and close > MA200) BEFORE the
            # position/BANNED filter, and cand_days counts days with
            # any mom signal at all. (Previously both were counted
            # after every filter, so the report's "530 vs 735 days"
            # and "127,927 vs 157,001 evaluations" compared
            # different things.)
            cands = pre.get('mom_by_date', {}).get(d, [])
            ma200_map = pre.get('ma200_map', {})
            qualified = [x for x in cands
                         if x[1] > 0
                         and ma200_map.get(x[0], {}).get(d) is not None
                         and bar_of[x[0]][d][3] > ma200_map[x[0]][d]]
            cand_total += len(qualified)
            if cands:
                cand_days += 1
            cands = [x for x in qualified
                     if x[0] not in positions and x[0] not in BANNED]
            cands.sort(key=lambda x: (-x[1], -x[2]))
        else:
            cands = scores_by_date.get(d, [])
            cand_total += len([x for x in cands if x[1] >= buy_bar])
            if cands:
                cand_days += 1
            cands = [x for x in cands
                     if x[1] >= buy_bar and x[0] not in positions
                     and x[0] not in BANNED]
            cands.sort(key=lambda x: (-x[1], -x[2]))
        # 2b. News gate (variant 2 only): cache-only lookup. A (date,
        # symbol) the cache never queried is UNKNOWN and counts as a
        # veto, exactly as in the quick-profit runs. The gate is
        # evaluated when a buy is actually affordable (cash beyond the
        # $150 reserve covers at least the $100 minimum notional);
        # with no position-count cap there is no slot test.
        if news_gate and cands and cash - RESERVE >= MIN_NOTIONAL:
            gate_days += 1
            for sym, sc, ret5 in cands[:5]:
                p, n, age, known = gate_table.get(
                    (d, sym), (False, 0, None, False))
                gate_checks += 1
                if not known:
                    gate_unknowns += 1
                elif p:
                    gate_passes += 1
                else:
                    gate_vetoes += 1
                gate_log.append([d, sym, sc, p, n, age, known])
            cands = [x for x in cands
                     if gate_table.get((d, x[0]), (False, 0, None, False))[0]]
        buys = 0
        if max_pos is not None and cands and len(positions) >= max_pos:
            n_cap_blocked += 1
        for sym, sc, ret5 in cands:
            if max_buys_per_day is not None and buys >= max_buys_per_day:
                break
            if max_pos is not None and len(positions) >= max_pos:
                break
            dl = dates_of[sym]
            j = bisect.bisect_right(dl, d)
            if j >= len(dl):
                continue
            exec_date = dl[j]
            if exec_date > sim_end:
                continue
            if bench_until.get(sym, '') > exec_date:
                continue
            open_px = bar_of[sym][exec_date][0]
            if '/' in sym:
                # Crypto: fixed $100 notional, -5% stop, +5% exit.
                notional = POS_SIZE_CRYPTO
                if cash < notional + RESERVE:
                    n_skip_cash += 1
                    continue
                qty = notional / open_px
                cash -= qty * open_px
                if costs is not None:
                    atr_d = atr14_map.get(sym, {}).get(d)
                    atr_pct = (atr_d / open_px if atr_d is not None
                               and atr_d > 0 else 0.0)
                    adv = trailing_adv_shares(syms[sym], dates_of[sym],
                                              exec_date)
                    cost_buy = _fill_cost(notional, qty, atr_pct, adv,
                                          'crypto')
                else:
                    atr_pct, cost_buy = 0.0, 0.0
                positions[sym] = {'kind': 'crypto', 'qty': qty,
                                  'entry': open_px, 'entry_date': exec_date,
                                  'realized': 0.0, 'risk': 5.0, 'score': sc,
                                  'stop': open_px * 0.95,
                                  'cost_buy': cost_buy, 'atr_pct': atr_pct}
                events.append([exec_date, sym, 'BUY', qty, open_px,
                               notional, 0.0, exec_date, open_px, sc, 0.0,
                               False, notional])
                buys += 1
                continue
            atr14 = atr14_map.get(sym, {}).get(d)
            if atr14 is None or atr14 <= 0:
                continue
            # Issue #16: ATR-extension veto, measured at the decision
            # close (no look-ahead — MA20/ATR14 are known at day d).
            close_d = bar_of[sym][d][3]
            ma20_d = pre.get('ma20_map', {}).get(sym, {}).get(d)
            ext_atr = ((close_d - ma20_d) / atr14
                       if ma20_d is not None else None)
            ext_pct = ((close_d / ma20_d - 1)
                       if ma20_d is not None and ma20_d > 0 else None)
            if extension_veto and extension_vetoed(close_d, ma20_d, atr14):
                n_veto_ext += 1
                continue
            stop_dist = stop_mult * atr14
            # Issue #19: volatility-targeting overlay — scale the
            # dollars at risk for buys decided on day d. The scale
            # comes from data known at d's close only (the caller
            # builds the series); a missing date means no scaling.
            scale = risk_scale.get(d, 1.0) if risk_scale else 1.0
            qty = RISK_USD * scale / stop_dist
            sized = qty * open_px
            if sized < MIN_NOTIONAL:
                n_skip_small += 1
                continue
            shrunk = False
            if sized > POS_CAP:
                if skip_over_cap:
                    n_skip_cap += 1
                    continue
                qty = POS_CAP / open_px
                shrunk = True
            notional = qty * open_px
            if cash < notional + RESERVE:
                n_skip_cash += 1
                continue
            if shrunk:
                # Count only buys actually placed. The counter used
                # to fire per candidate evaluation (93,057 on V1)
                # instead of per buy (277). Corrected Dec 5, 2026.
                n_shrunk += 1
                shrunk_notional += sized
            cash -= notional
            n_stock_buys += 1
            if scale < 1.0:
                n_scaled_buys += 1
            scale_sum += scale
            ch0 = chand_map.get(sym, {}).get(d)
            init_stop = open_px - stop_dist
            if not use_chand:
                init_chand = float('-inf')  # Chandelier never fires
            elif ch0 is not None:
                init_chand = min(ch0, init_stop)
            else:
                init_chand = init_stop
            positions[sym] = {'kind': 'stock', 'qty': qty,
                              'entry': open_px, 'entry_date': exec_date,
                              'realized': 0.0, 'risk': qty * stop_dist,
                              'score': sc, 'stop': init_stop,
                              'chand': init_chand, 'hold_days': 0,
                              'atr': atr14, 'shrunk': shrunk,
                              'sized_notional': sized,
                              'ext_atr': ext_atr, 'ext_pct': ext_pct}
            if costs is not None:
                atr_pct = atr14 / open_px
                adv = trailing_adv_shares(syms[sym], dates_of[sym],
                                          exec_date)
                positions[sym]['cost_buy'] = _fill_cost(
                    notional, qty, atr_pct, adv,
                    _cost_kind(sym, 'stock'))
                positions[sym]['atr_pct'] = atr_pct
            events.append([exec_date, sym, 'BUY', qty, open_px, notional,
                           0.0, exec_date, open_px, sc, 0.0, shrunk, sized])
            buys += 1
        peak_pos = max(peak_pos, len(positions))

        # 3. Daily mark-to-market.
        for sym, pos in positions.items():
            bar = bar_of[sym].get(d)
            if bar is not None:
                last_close[sym] = bar[3]
        val = cash + sum(pos['qty'] * last_close.get(sym, pos['entry'])
                         for sym, pos in positions.items())
        equity_curve.append((d, val))
        # Only positions already executed count as deployed: buys
        # decided at today's close execute at the next open, so they
        # sit in `positions` with a future entry_date and must not
        # count until then (else deployment is credited a day early).
        deployed_cost.append(sum(pos['qty'] * pos['entry']
                                 for pos in positions.values()
                                 if pos['entry_date'] <= d))
        peak = max(peak, val)
        max_dd = min(max_dd, val / peak - 1)

    # Final mark: open positions at their last close.
    end_val = equity_curve[-1][1] if equity_curve else START_CASH
    spy_start_open = spy_open[spy_dates[0]]
    spy_end_close = spy_close[spy_dates[-1]]
    spy_ret = spy_end_close / spy_start_open - 1
    spy_max_dd = 0.0
    running_peak = None
    for b in spy_bars:
        if b[0] < sim_start or b[0] > sim_end:
            continue
        running_peak = b[4] if running_peak is None else max(running_peak, b[4])
        spy_max_dd = min(spy_max_dd, b[4] / running_peak - 1)

    # Coverage stats.
    usable, stale, missing = [], [], []
    for s in sorted(syms):
        if s == 'SPY':
            continue
        bars = [b for b in syms[s] if sim_start <= b[0] <= sim_end]
        if len(bars) >= 21 and bars and bars[-1][0] >= '2026-11-01':
            usable.append(s)
        elif bars:
            stale.append((s, len(bars), bars[-1][0]))
        else:
            missing.append(s)

    return {'cash': cash, 'positions': positions, 'closed': closed,
            'events': events, 'equity_curve': equity_curve,
            'deployed_cost': deployed_cost,
            'end_val': end_val, 'max_dd': max_dd, 'spy_ret': spy_ret,
            'spy_max_dd': spy_max_dd, 'bench_events': bench_events,
            'cand_days': cand_days, 'cand_total': cand_total,
            'usable': usable, 'stale': stale, 'missing': missing,
            'spy_dates': spy_dates, 'feed': pre.get('feed', 'unknown'),
            'last_close': last_close, 'peak_pos': peak_pos,
            'n_shrunk': n_shrunk, 'shrunk_notional': shrunk_notional,
            'n_skip_small': n_skip_small, 'n_skip_cap': n_skip_cap,
            'n_skip_cash': n_skip_cash,
            'n_veto_ext': n_veto_ext,
            'gate_days': gate_days, 'gate_checks': gate_checks,
            'gate_passes': gate_passes, 'gate_vetoes': gate_vetoes,
            'gate_unknowns': gate_unknowns, 'gate_log': gate_log,
            'n_cap_blocked': n_cap_blocked,
            'n_scaled_buys': n_scaled_buys,
            'n_stock_buys': n_stock_buys,
            'avg_scale': (scale_sum / n_stock_buys
                          if n_stock_buys else 1.0),
            'total_cost': total_cost,
            'n_cost_fallbacks': n_cost_fallbacks,
            'sim_start': sim_start, 'sim_end': sim_end, 'label': label}


def counterfactual_tp5(c, pre, sim_end):
    """What would the shell ALONE have done with a position that the
    combined rules exited at +5%? Replays the position from the TP5 exit
    date under shell-only exits (ATR stop, Chandelier, TIME-10, TIME-21
    — no +5% exit), starting from the exact stop / Chandelier /
    hold_days it had at the TP5 exit. Returns (reason, exit_price,
    exit_date, pnl) or ('OPEN', last_close, sim_end, unrealized_pnl)
    if it never exited by the end of the window."""
    sym = c['sym']
    entry, stop = c['entry'], None
    # Rebuild the stop from the entry and the ATR at entry: the closed
    # record does not store the stop, so recover it from the position's
    # risk and qty: risk = qty * stop_dist, stop = entry - stop_dist.
    stop_dist = c['risk'] / c['qty0'] if c['qty0'] else 0.0
    stop = entry - stop_dist
    chand = c['chand_exit']
    hold = c['hold_days_exit']
    qty = c['qty0']
    bar_of, dates_of = pre['bar_of'], pre['dates_of']
    chand_map = pre['chand_map']
    spy_dates = [d for d in pre['spy_dates_all']
                 if c['exit_date'] < d <= sim_end]
    last_c = None
    for d in spy_dates:
        bar = bar_of[sym].get(d)
        if bar is None:
            continue
        o, h, l, cl = bar
        last_c = cl
        hold += 1
        dl = dates_of[sym]
        j = bisect.bisect_left(dl, d)
        if j > 0:
            prev_ch = chand_map.get(sym, {}).get(dl[j - 1])
            if prev_ch is not None:
                chand = max(chand, prev_ch)
        if o <= stop or o <= chand:
            px = o
            reason = 'STOP-ATR-GAP' if o <= stop else 'CHAND-GAP'
            return reason, px, d, (px - entry) * qty
        if l <= stop or l <= chand:
            px = max(stop, chand)
            reason = 'STOP-ATR' if stop >= chand else 'CHAND'
            return reason, px, d, (px - entry) * qty
        if hold >= MAX_HOLD:
            return 'TIME-21', cl, d, (cl - entry) * qty
        if hold == TIME_STOP and cl <= entry:
            return 'TIME-10', cl, d, (cl - entry) * qty
    # Never exited: mark at the last close seen in-window.
    if last_c is None:
        last_c = c['exit']
    return 'OPEN', last_c, sim_end, (last_c - entry) * qty


def analyze_tp5(res, pre):
    """Counterfactual for every +5% exit: what the shell alone would
    have done with the same position. Returns aggregate stats."""
    tp5 = [c for c in res['closed']
           if c['reason'] == 'TP5' and c['kind'] == 'stock']
    rows = []
    for c in tp5:
        reason, px, dt, pnl = counterfactual_tp5(c, pre, res['sim_end'])
        rows.append({'sym': c['sym'], 'entry_date': c['entry_date'],
                     'exit_date': c['exit_date'], 'entry': c['entry'],
                     'tp5_exit': c['exit'], 'tp5_pnl': c['realized'],
                     'cf_reason': reason, 'cf_exit': px, 'cf_date': dt,
                     'cf_pnl': pnl, 'diff': pnl - c['realized'],
                     'hold_days': c['hold_days_exit']})
    actual = sum(r['tp5_pnl'] for r in rows)
    cf = sum(r['cf_pnl'] for r in rows)
    better = sum(1 for r in rows if r['diff'] > 0.01)
    worse = sum(1 for r in rows if r['diff'] < -0.01)
    same = len(rows) - better - worse
    by_reason = {}
    for r in rows:
        by_reason[r['cf_reason']] = by_reason.get(r['cf_reason'], 0) + 1
    diffs = sorted(r['diff'] for r in rows)
    med = diffs[len(diffs) // 2] if diffs else 0.0
    return {'n': len(rows), 'rows': rows, 'actual': actual, 'cf': cf,
            'better': better, 'worse': worse, 'same': same,
            'by_reason': by_reason, 'median_diff': med}


def summarize(res):
    closed = res['closed']
    events = res['events']
    # Realized-first verdict (issue #18): same computation as the
    # single-variant scripts, so the comparison tables lead with it.
    v = compute_verdict(START_CASH, res['end_val'], closed,
                        res['positions'], res['last_close'],
                        res['deployed_cost'])
    buys = [e for e in events if e[2] == 'BUY']
    sells = [e for e in events if e[2] != 'BUY']
    wins = [c for c in closed if c['realized'] > 0]
    losses = [c for c in closed if c['realized'] <= 0]
    gross_p = sum(c['realized'] for c in wins)
    gross_l = abs(sum(c['realized'] for c in losses))
    # Net-of-costs (issue #32): per-position net = gross realized -
    # round-trip cost; profit factor net uses the net wins/losses.
    net = [c['realized'] - c.get('cost', 0.0) for c in closed]
    net_wins = sum(v for v in net if v > 0)
    net_losses = abs(sum(v for v in net if v <= 0))
    by_reason = {}
    for c in closed:
        by_reason[c['reason']] = by_reason.get(c['reason'], 0) + 1
    years = {}
    for y in ('2024', '2025', '2026'):
        years[y] = {'realized': 0.0, 'closed': 0, 'entered': 0}
    for c in closed:
        y = c['exit_date'][:4]
        years.setdefault(y, {'realized': 0.0, 'closed': 0, 'entered': 0})
        years[y]['realized'] += c['realized']
        years[y]['closed'] += 1
    for e in buys:
        y = e[0][:4]
        years.setdefault(y, {'realized': 0.0, 'closed': 0, 'entered': 0})
        years[y]['entered'] += 1
    return {
        'label': res['label'], 'end_val': res['end_val'],
        'ret': res['end_val'] / START_CASH - 1,
        'realized_total': v['realized'],
        'realized_return': v['realized_return'],
        'unrealized': v['unrealized'],
        'avg_deployed': v['avg_deployed'],
        'avg_deployed_frac': v['avg_deployed_frac'],
        'days_in_market': v['days_in_market'],
        'n_days': v['n_days'],
        'days_in_market_frac': v['days_in_market_frac'],
        'max_dd': res['max_dd'], 'spy_ret': res['spy_ret'],
        'spy_max_dd': res['spy_max_dd'],
        'n_buys': len(buys), 'n_sells': len(sells),
        'n_closed': len(closed), 'n_wins': len(wins),
        'win_rate': len(wins) / len(closed) if closed else 0.0,
        'avg_win': sum(c['realized'] for c in wins) / len(wins)
        if wins else 0.0,
        'avg_loss': sum(c['realized'] for c in losses) / len(losses)
        if losses else 0.0,
        'avg_win_r': sum(c['R'] for c in wins) / len(wins) if wins else 0.0,
        'avg_loss_r': sum(c['R'] for c in losses) / len(losses)
        if losses else 0.0,
        'pf': gross_p / gross_l if gross_l else float('inf'),
        'realized': sum(c['realized'] for c in closed),
        'total_cost': sum(c.get('cost', 0.0) for c in closed),
        'realized_net': sum(net),
        'pf_net': net_wins / net_losses if net_losses else float('inf'),
        'n_cost_fallbacks': res.get('n_cost_fallbacks', 0),
        'n_open': len(res['positions']),
        'years': years, 'by_reason': by_reason,
        'bench_events': res['bench_events'],
        'cand_days': res['cand_days'], 'cand_total': res['cand_total'],
        'peak_pos': res['peak_pos'], 'n_shrunk': res['n_shrunk'],
        'shrunk_notional': res['shrunk_notional'],
        'n_skip_small': res['n_skip_small'],
        'n_skip_cap': res['n_skip_cap'], 'n_skip_cash': res['n_skip_cash'],
        'n_veto_ext': res.get('n_veto_ext', 0),
        'n_cap_blocked': res['n_cap_blocked'],
        'n_scaled_buys': res.get('n_scaled_buys', 0),
        'n_stock_buys': res.get('n_stock_buys', 0),
        'avg_scale': res.get('avg_scale', 1.0),
        'gate_days': res['gate_days'], 'gate_checks': res['gate_checks'],
        'gate_passes': res['gate_passes'],
        'gate_vetoes': res['gate_vetoes'],
        'gate_unknowns': res['gate_unknowns'],
    }


def _row(label, a, b, fmt):
    return f'| {label} | {fmt(a)} | {fmt(b)} |'


def write_tradelog(path, events):
    with open(path, 'w', newline='') as f:
        w = csv.writer(f)
        w.writerow(['date', 'symbol', 'action', 'qty', 'price', 'notional',
                    'realized_pnl_usd', 'entry_date', 'entry_price',
                    'score_at_entry', 'R', 'shrunk', 'sized_notional'])
        for e in events:
            w.writerow([e[0], e[1], e[2], f'{e[3]:.6f}', f'{e[4]:.4f}',
                        f'{e[5]:.2f}', f'{e[6]:.2f}', e[7], f'{e[8]:.4f}',
                        e[9], f'{e[10]:.2f}', e[11], f'{e[12]:.2f}'])


def write_gatelog(path, gate_log):
    with open(path, 'w', newline='') as f:
        w = csv.writer(f)
        w.writerow(['date', 'symbol', 'score', 'passed', 'n_articles',
                    'freshest_age_hours', 'known_in_cache'])
        for row in gate_log:
            w.writerow([row[0], row[1], row[2], row[3], row[4],
                        f'{row[5]:.1f}' if row[5] is not None else '',
                        row[6]])


def file_sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def cache_provenance_lines(news_day_keys, news_sha256, bars_sha256):
    """Issue #84: record which cache state produced the V2 figures.

    V2 is news-gated, so its numbers depend on the news cache state;
    a regeneration from a different (or missing) news cache gives
    different buys with no way to tell why. Pinning the day-key
    count and SHA-256 of both caches in the generated report makes
    any future divergence diagnosable from the report alone.
    """
    return [
        f'- Cache provenance (issue #84): news cache '
        f'{news_day_keys} day-keys, sha256 {news_sha256}; '
        f'adjusted bars cache sha256 {bars_sha256}. V2 figures '
        f'above reproduce only from this cache state — the '
        f'data/caches branch carries no news_cache_2024_2026.json, '
        f'so V2 cannot be regenerated from that branch alone.',
    ]


def _pin178(record, checks):
    """Issue #178 date-pin for record-only report prose.

    The prose this guards quotes the recorded Dec 2026 run; it is not
    regenerated from the current inputs. Each check is
    (name, actual, recorded, tolerance), tolerance None for exact
    values. Dollar tolerances are $0.10, not $0.01: several recorded
    prose figures already differ by a few cents from the generated
    tables (per-trade rounding in the original write-up). A re-run
    whose computed stats no longer match the recorded ones fails
    loudly here instead of emitting stale conclusions; matching
    inputs emit the prose byte-identically.
    """
    for name, actual, recorded, tol in checks:
        ok = (actual == recorded if tol is None
              else actual is not None
              and abs(actual - recorded) <= tol)
        if not ok:
            raise AssertionError(
                f'issue #178 pinned record mismatch [{record}]: '
                f'{name}={actual!r} != recorded {recorded!r} '
                f'(tolerance {tol!r}); the dated prose for this '
                f'record must be updated or removed before '
                f're-running on different inputs')


def write_report(s, tp5, d1, d2, res_v1, res_v2, cache, pre,
                 provenance=None):
    """s: dict label -> summarize(); tp5: dict label -> analyze_tp5()."""
    v1, v2 = s['V1'], s['V2']
    lines = []
    lines.append('# Walk-forward simulation — ATR risk shell + +5% full exit '
                 '(the exact live rules), Dec 5 2026')
    lines.append('')
    lines.append('The live bot was wired Dec 5, 2026 with the ATR risk '
                 'shell AND the +5% full exit together. Each was tested '
                 'separately; this combination was not. This test runs the '
                 'exact live rules in STRATEGY.md (same formulas as the '
                 'shell test, same 48h news gate as the gated runs) and '
                 'asks whether the two components help or fight each '
                 'other. Pure simulation on historical bars — no orders '
                 'were placed.')
    lines.append('')
    lines.append('## Exact rules simulated')
    lines.append('')
    lines.append('- Entries: live score (analyze.score_bars, chasing '
                 'guard), SPY-weak buy bar 4 else 3, max 2 buys/day, '
                 'loser bench on ATR-stop exits only (two ATR stops in a '
                 'calendar week -> benched until next week), no TSLA/NVDA, '
                 'one position per symbol, buys at next open.')
    lines.append('- Stocks sizing: risk $20/trade, stop distance '
                 '2xATR(14), qty = $20 / stop distance. Sized notional '
                 'under $100: skip. Sized notional over $300: SHRINK qty '
                 'to $300/entry (live rule — a deliberate deviation from '
                 'the shell test, which SKIPPED over-cap names; D1 below '
                 'measures the difference). Buys leaving < $150 cash '
                 'refused. NO cap on the number of positions (live rule — '
                 'a second deviation from the shell test\'s max 6; D2 '
                 'below measures the difference).')
    lines.append('- Stocks exits, first to fire (checked in this order '
                 'each day): ATR stop at entry - 2xATR(14) fixed at entry '
                 '(gap fills at the open, touch fills at the stop); '
                 'Chandelier HH(22) - 3xATR(22) ratcheted up only from '
                 'the prior bar\'s value, initial = min(chand level, '
                 'stop); +5% full exit at the close; time stop day 10 if '
                 'close <= entry; hard exit day 21.')
    lines.append('- Crypto: fixed rules — $100 notional, -5% stop, +5% '
                 'exit. No shell, no time stops, no bench on crypto stops.')
    lines.append('- R = realized P&L / actual dollars at risk (qty x '
                 'stop distance for stocks — under $20 for shrunk '
                 'positions — $5.00 for crypto). The shell test used a '
                 'flat $20 risk for every position because it skipped '
                 'over-cap names instead of shrinking them; R figures '
                 'here are therefore not directly comparable on shrunk '
                 'positions.')
    lines.append('- No look-ahead; signals from closes through the '
                 'decision day only; buys at next open.')
    lines.append('')
    lines.append('## Variant 1 — full window (Jan 1, 2024 to Dec 4, 2026), '
                 'score-only entries')
    lines.append('')
    # Realized-first table (issue #18). The hardcoded columns are the
    # published reports' figures, re-scored by rescore.py: baseline
    # realized is the BANKED figure (-$72.87 = closed -$145.12 + $72.25
    # of trims on the six open positions); shell-only realized -$90.57;
    # deployed/days rebuilt from the trade logs.
    lines.append('| Metric | Score-only baseline | Shell only | '
                 'Shell + +5% (V1) |')
    lines.append('|---|---:|---:|---:|')
    lines.append('| Realized P&L | $-72.87 | $-90.57 | '
                 f'${v1["realized_total"]:+,.2f} |')
    lines.append('| Realized return | -3.64% | -4.53% | '
                 f'{v1["realized_return"] * 100:+.2f}% |')
    lines.append('| Final value | $2,387.92 | $1,957.74 | '
                 f'${v1["end_val"]:,.2f} |')
    lines.append('| Total return | +19.40% | -2.11% | '
                 f'{v1["ret"] * 100:+.2f}% |')
    lines.append('| Unrealized P&L (open positions) | $+460.79 | $+48.31 | '
                 f'${v1["unrealized"]:+,.2f} |')
    lines.append('| Avg capital deployed | $818.03 (40.9%) | '
                 '$1,507.42 (75.4%) | '
                 f'${v1["avg_deployed"]:,.2f} '
                 f'({v1["avg_deployed_frac"] * 100:.1f}%) |')
    lines.append('| Days in market | 734/735 (99.9%) | 733/735 (99.7%) | '
                 f'{v1["days_in_market"]}/{v1["n_days"]} '
                 f'({v1["days_in_market_frac"] * 100:.1f}%) |')
    lines.append('| Max drawdown | -5.11% | -29.59% | '
                 f'{v1["max_dd"] * 100:.2f}% |')
    lines.append('| Buys | 26 | 395 | '
                 f'{v1["n_buys"]} |')
    lines.append('| Closed positions | 20 | 390 | '
                 f'{v1["n_closed"]} |')
    lines.append('| Win rate (closed) | 25.0% | 30.5% | '
                 f'{v1["win_rate"] * 100:.1f}% |')
    lines.append('| Profit factor | 0.19 | 0.98 | '
                 f'{v1["pf"]:.2f} |')
    lines.append('| Avg win | $7.01 (+0.56R) | $30.63 (+1.53R) | '
                 f'${v1["avg_win"]:,.2f} ({v1["avg_win_r"]:+.2f}R) |')
    lines.append('| Avg loss | $-12.01 (-1.04R) | $-13.78 (-0.69R) | '
                 f'${v1["avg_loss"]:,.2f} ({v1["avg_loss_r"]:+.2f}R) |')
    lines.append('| Open at end | 6 | 5 | '
                 f'{v1["n_open"]} |')
    lines.append('| Peak simultaneous positions | 6 | 6 | '
                 f'{v1["peak_pos"]} |')
    # Issue #178: the two prose lines below quote the recorded
    # Dec 2026 baseline/SPY figures (the labelled comparator table
    # above is untouched); pin the window and the SPY figures this
    # run does compute. The banked-figure split itself is not
    # computed by this generator.
    _pin178('combined baseline/SPY prose, Dec 2026', [
        ('SIM_START', SIM_START, '2024-01-01', None),
        ('SIM_END', SIM_END, '2026-12-04', None),
        ('v1_spy_ret', v1['spy_ret'], 0.5420, 0.0001),
        ('v1_spy_max_dd', v1['spy_max_dd'], -0.1900, 0.0001),
    ])
    lines.append('- Baseline realized P&L is the banked figure: closed '
                 'positions -$145.12 plus $+72.25 of trims banked on the '
                 'six still-open positions (see '
                 'backtest-realized-rescore-2026-12-06.md).')
    lines.append('- SPY buy-and-hold, same window: +54.20% '
                 '(max drawdown -19.00%).')
    lines.append('')
    lines.append('### V1 by year (entered / closed / realized P&L)')
    lines.append('')
    lines.append('| Year | V1 | Shell only |')
    lines.append('|-----:|---:|---:|')
    shell_years = {'2024': (138, 132, -74.85), '2025': (124, 124, 407.62),
                   '2026': (133, 134, -423.33)}
    for y in ('2024', '2025', '2026'):
        yo = v1['years'].get(y, {})
        se, sc_, sr = shell_years[y]
        lines.append(f'| {y} | {yo.get("entered", 0)} / '
                     f'{yo.get("closed", 0)} / '
                     f'${yo.get("realized", 0.0):+,.2f} | {se} / {sc_} / '
                     f'${sr:+,.2f} |')
    lines.append('')
    lines.append('### V1 exits by reason')
    lines.append('')
    for reason in ('TP5', 'STOP-ATR', 'STOP-ATR-GAP', 'CHAND', 'CHAND-GAP',
                   'TIME-10', 'TIME-21', 'STOP', 'STOP-GAP'):
        n = v1['by_reason'].get(reason, 0)
        if n:
            lines.append(f'- {reason}: {n}')
    lines.append(f'- Buys shrunk to the $300 cap: {v1["n_shrunk"]} of '
                 f'{v1["n_buys"]} buys (sized notional before shrinking '
                 f'${v1["shrunk_notional"]:,.0f} in total; the other '
                 f'{v1["n_buys"] - v1["n_shrunk"]} buys were sized under '
                 f'$300). Verified from the trade log — an earlier draft of '
                 f'this report printed 93,057 here, which was a counter '
                 f'that fired per candidate evaluation, not per buy; '
                 f'corrected Dec 5.')
    _pin178('combined V1 skip-count prose, Dec 5 2026', [
        ('v1_n_skip_small', v1['n_skip_small'], 93, None),
        ('v1_n_skip_cash', v1['n_skip_cash'], 109073, None),
        ('cash_dominates', v1['n_skip_cash'] > v1['n_skip_small'],
         True, None),
    ])
    lines.append(f'- Candidate evaluations skipped (the buy loop scans the '
                 f'ranked candidate list each day, so these count '
                 f'evaluations, not distinct buy attempts): sized notional '
                 f'< $100: {v1["n_skip_small"]}; cash (would leave < $150): '
                 f'{v1["n_skip_cash"]:,} — the cash figure is dominated by '
                 f'cash-constrained days when the loop scans the whole '
                 f'list. Same correction as the shrink count above.')
    lines.append(f'- Loser-bench triggers: {v1["bench_events"]}; days '
                 f'with a buy-bar candidate: {v1["cand_days"]}; total '
                 f'candidate signals >= buy bar: {v1["cand_total"]}')
    lines.append('')
    lines.append('## Variant 2 — coverage window (Jun 1 to Dec 4, 2026), '
                 'news-gated entries')
    lines.append('')
    lines.append('| Metric | Gated +5% only (V1, quick-profit) | '
                 'Shell + +5% gated (V2) |')
    lines.append('|---|---:|---:|')
    lines.append('| Realized P&L | $+143.78 | '
                 f'${v2["realized_total"]:+,.2f} |')
    lines.append('| Realized return | +7.19% | '
                 f'{v2["realized_return"] * 100:+.2f}% |')
    lines.append('| Final value | $2,143.00 | '
                 f'${v2["end_val"]:,.2f} |')
    lines.append('| Total return | +7.15% | '
                 f'{v2["ret"] * 100:+.2f}% |')
    lines.append('| Unrealized P&L (open positions) | $-0.78 | '
                 f'${v2["unrealized"]:+,.2f} |')
    lines.append('| Avg capital deployed | $658.40 (32.9%) | '
                 f'${v2["avg_deployed"]:,.2f} '
                 f'({v2["avg_deployed_frac"] * 100:.1f}%) |')
    lines.append('| Days in market | 121/131 (92.4%) | '
                 f'{v2["days_in_market"]}/{v2["n_days"]} '
                 f'({v2["days_in_market_frac"] * 100:.1f}%) |')
    lines.append('| Max drawdown | -5.08% | '
                 f'{v2["max_dd"] * 100:.2f}% |')
    lines.append('| Buys | 62 | '
                 f'{v2["n_buys"]} |')
    lines.append('| Closed positions | 57 | '
                 f'{v2["n_closed"]} |')
    lines.append('| Win rate (closed) | 49.1% | '
                 f'{v2["win_rate"] * 100:.1f}% |')
    lines.append('| Profit factor | 1.37 | '
                 f'{v2["pf"]:.2f} |')
    lines.append('| Avg win | $19.20 (+1.54R) | '
                 f'${v2["avg_win"]:,.2f} ({v2["avg_win_r"]:+.2f}R) |')
    lines.append('| Avg loss | $-13.58 (-1.09R) | '
                 f'${v2["avg_loss"]:,.2f} ({v2["avg_loss_r"]:+.2f}R) |')
    lines.append('| Open at end | 5 | '
                 f'{v2["n_open"]} |')
    lines.append('| Peak simultaneous positions | 6 | '
                 f'{v2["peak_pos"]} |')
    _pin178('combined gated-window SPY prose, Dec 2026', [
        ('COV_START', COV_START, '2026-06-01', None),
        ('SIM_END', SIM_END, '2026-12-04', None),
        ('v2_spy_ret', v2['spy_ret'], -0.0361, 0.0001),
        ('v2_spy_max_dd', v2['spy_max_dd'], -0.1146, 0.0001),
    ])
    lines.append('- SPY buy-and-hold, same window: -3.61% '
                 '(max drawdown -11.46%).')
    lines.append('')
    lines.append('### V2 exits by reason')
    lines.append('')
    for reason in ('TP5', 'STOP-ATR', 'STOP-ATR-GAP', 'CHAND', 'CHAND-GAP',
                   'TIME-10', 'TIME-21', 'STOP', 'STOP-GAP'):
        n = v2['by_reason'].get(reason, 0)
        if n:
            lines.append(f'- {reason}: {n}')
    lines.append(f'- Buys shrunk to the $300 cap: {v2["n_shrunk"]} of '
                 f'{v2["n_buys"]} buys (sized '
                 f'${v2["shrunk_notional"]:,.0f} before shrinking; verified '
                 f'from the trade log — the counter printed 784, which '
                 f'counted candidate evaluations). Candidate evaluations '
                 f'skipped: sized < $100: {v2["n_skip_small"]}; cash: '
                 f'{v2["n_skip_cash"]:,} (evaluations, not buy attempts — '
                 f'see the V1 note).')
    lines.append('')
    lines.append('### V2 news-gate coverage (cached data only — no new '
                 'API calls)')
    lines.append('')
    lines.append(f'- Gate days: {v2["gate_days"]}; checks: '
                 f'{v2["gate_checks"]} ({v2["gate_passes"]} passed, '
                 f'{v2["gate_vetoes"]} vetoed on known data, '
                 f'{v2["gate_unknowns"]} UNKNOWN — cache never queried '
                 f'that (date, symbol) and counted as a veto)')
    if v2['gate_checks']:
        lines.append(f'- Unknown share of checks: '
                     f'{v2["gate_unknowns"] / v2["gate_checks"] * 100:.1f}%')
    _pin178('combined V2 lower-bound prose, Dec 5 2026', [
        ('v2_gate_unknowns', v2['gate_unknowns'], 442, None),
        ('v2_gate_checks', v2['gate_checks'], 635, None),
        ('cache_gaps_exist', v2['gate_unknowns'] > 0, True, None),
    ])
    lines.append('- As in the quick-profit runs, the gated variant is a '
                 'lower bound on buying activity: the true gated system '
                 'would have bought more often, because some vetoes are '
                 'cache gaps, not missing news. The ungated V1 is the '
                 'clean read on the combination itself.')
    if provenance:
        lines.extend(cache_provenance_lines(*provenance))
    lines.append('')
    lines.append('## Diagnostics — isolating the two deviations from the '
                 'shell test (full window, score-only)')
    lines.append('')
    lines.append('| Metric | V1 (shrink, no cap) | D1 (skip over $300, '
                 'no cap) | D2 (shrink, max 6) |')
    lines.append('|---|---:|---:|---:|')
    lines.append('| Realized P&L | '
                 f'${v1["realized_total"]:+,.2f} | '
                 f'${d1["realized_total"]:+,.2f} | '
                 f'${d2["realized_total"]:+,.2f} |')
    lines.append('| Realized return | '
                 f'{v1["realized_return"] * 100:+.2f}% | '
                 f'{d1["realized_return"] * 100:+.2f}% | '
                 f'{d2["realized_return"] * 100:+.2f}% |')
    lines.append('| Final value | '
                 f'${v1["end_val"]:,.2f} | ${d1["end_val"]:,.2f} | '
                 f'${d2["end_val"]:,.2f} |')
    lines.append('| Total return | '
                 f'{v1["ret"] * 100:+.2f}% | '
                 f'{d1["ret"] * 100:+.2f}% | '
                 f'{d2["ret"] * 100:+.2f}% |')
    lines.append('| Unrealized P&L (open positions) | '
                 f'${v1["unrealized"]:+,.2f} | '
                 f'${d1["unrealized"]:+,.2f} | '
                 f'${d2["unrealized"]:+,.2f} |')
    lines.append('| Avg capital deployed | '
                 f'${v1["avg_deployed"]:,.2f} '
                 f'({v1["avg_deployed_frac"] * 100:.1f}%) | '
                 f'${d1["avg_deployed"]:,.2f} '
                 f'({d1["avg_deployed_frac"] * 100:.1f}%) | '
                 f'${d2["avg_deployed"]:,.2f} '
                 f'({d2["avg_deployed_frac"] * 100:.1f}%) |')
    lines.append('| Days in market | '
                 f'{v1["days_in_market"]}/{v1["n_days"]} '
                 f'({v1["days_in_market_frac"] * 100:.1f}%) | '
                 f'{d1["days_in_market"]}/{d1["n_days"]} '
                 f'({d1["days_in_market_frac"] * 100:.1f}%) | '
                 f'{d2["days_in_market"]}/{d2["n_days"]} '
                 f'({d2["days_in_market_frac"] * 100:.1f}%) |')
    lines.append('| Max drawdown | '
                 f'{v1["max_dd"] * 100:.2f}% | '
                 f'{d1["max_dd"] * 100:.2f}% | '
                 f'{d2["max_dd"] * 100:.2f}% |')
    lines.append('| Buys | '
                 f'{v1["n_buys"]} | {d1["n_buys"]} | {d2["n_buys"]} |')
    lines.append('| Closed | '
                 f'{v1["n_closed"]} | {d1["n_closed"]} | {d2["n_closed"]} |')
    lines.append('| Win rate | '
                 f'{v1["win_rate"] * 100:.1f}% | '
                 f'{d1["win_rate"] * 100:.1f}% | '
                 f'{d2["win_rate"] * 100:.1f}% |')
    lines.append('| Profit factor | '
                 f'{v1["pf"]:.2f} | {d1["pf"]:.2f} | {d2["pf"]:.2f} |')
    lines.append('| Peak simultaneous positions | '
                 f'{v1["peak_pos"]} | {d1["peak_pos"]} | {d2["peak_pos"]} |')
    _pin178('combined D1/D2 diagnostic prose, Dec 5 2026', [
        ('d1_n_skip_cap', d1['n_skip_cap'], 60502, None),
        ('v1_n_shrunk', v1['n_shrunk'], 277, None),
        ('d2_n_cap_blocked', d2['n_cap_blocked'], 271, None),
        ('d2_peak_pos', d2['peak_pos'], 6, None),
        ('v1_peak_pos', v1['peak_pos'], 10, None),
    ])
    lines.append(f'- D1 skipped {d1["n_skip_cap"]:,} candidate evaluations '
                 f'whose sized notional exceeded $300 (V1 shrunk '
                 f'{v1["n_shrunk"]} actual buys instead). The V1-minus-D1 '
                 f'gap is the measured effect of shrink-vs-skip.')
    lines.append(f'- D2 was blocked by the 6-position cap on '
                 f'{d2["n_cap_blocked"]} days; the V1-minus-D2 gap is the '
                 f'measured effect of the count cap. Peak positions '
                 f'confirm the cap bound: D2 peak {d2["peak_pos"]} vs V1 '
                 f'peak {v1["peak_pos"]}.)')
    lines.append('')
    lines.append('## Did +5% neuter the Chandelier, or save profits it '
                 'would have given back?')
    lines.append('')
    lines.append('Counterfactual: every stock position the combined rules '
                 'exited at +5% was replayed from its TP5 exit date under '
                 'shell-only exits (ATR stop, Chandelier, TIME-10, TIME-21 '
                 '— no +5%), starting from the exact stop / Chandelier / '
                 'hold-days it had at the TP5 exit. This is what the '
                 'shell alone would have done with the same position.')
    lines.append('')
    for label, a in (('V1 (full window)', tp5['V1']),
                     ('V2 (Jun–Dec 2026, gated)', tp5['V2'])):
        lines.append(f'### {label}')
        lines.append('')
        lines.append(f'- +5% exits (stocks): {a["n"]}')
        lines.append(f'- Actual realized from those exits: '
                     f'${a["actual"]:+,.2f}')
        lines.append(f'- Shell-only counterfactual realized from the same '
                     f'positions: ${a["cf"]:+,.2f}')
        net = a['actual'] - a['cf']
        if net >= 0:
            lines.append(f'- Net effect of the +5% exit on those positions: '
                         f'${net:+,.2f} — on these positions the +5% exit '
                         f'SAVED money vs the shell alone (the shell would '
                         f'have made ${net:,.2f} less).')
        else:
            line = (f'- Net effect of the +5% exit on those positions: '
                    f'${net:+,.2f} — on these positions the +5% exit LEFT '
                    f'money on the table vs the shell alone (the shell '
                    f'would have made ${-net:,.2f} more). But the split '
                    f'matters: it saved money on {a["worse"]} of {a["n"]} '
                    f'positions and lost on {a["better"]}')
            if label.startswith('V1'):
                # V1-specific: the losing side included the huge 2025
                # runners the Chandelier rode (verified Dec 5, 2026).
                # Issue #178: MU/SNDK figures are from the recorded
                # shell-only run, not computed here; pin the TP5
                # counterfactual stats this clause is attached to.
                _pin178('combined TP5 huge-runners clause, Dec 5 2026', [
                    ('tp5_v1_n', a['n'], 282, None),
                    ('tp5_v1_better', a['better'], 119, None),
                    ('tp5_v1_worse', a['worse'], 162, None),
                    ('tp5_v1_net', net, -344.50, 0.10),
                    ('tp5_v1_median_diff', a['median_diff'], -4.49, 0.10),
                ])
                line += (' — and the {b} included the huge runners the '
                         'Chandelier rode (in the shell-only run, MU +$156 '
                         'and SNDK +$153 were TIME-21 / CHAND exits; +5% '
                         'caps those at ~$15–25)').format(b=a['better'])
            lines.append(line + '.')
        lines.append(f'- Counterfactual better than +5%: {a["better"]} '
                     f'positions; worse: {a["worse"]}; same: {a["same"]}')
        lines.append(f'- Median per-position difference '
                     f'(counterfactual minus actual): '
                     f'${a["median_diff"]:+,.2f}')
        if a['by_reason']:
            lines.append('- What the shell alone would have done with '
                         'them: ' + ', '.join(
                             f'{r}: {n}' for r, n in
                             sorted(a['by_reason'].items())))
        lines.append('')
    lines.append('## Top 5 best V1 closed positions (by realized P&L)')
    lines.append('')
    for c in sorted(res_v1['closed'], key=lambda c: -c['realized'])[:5]:
        lines.append(f'- {c["sym"]}: {c["entry_date"]} -> {c["exit_date"]}, '
                     f'${c["entry"]:.2f} -> ${c["exit"]:.2f}, '
                     f'${c["realized"]:+,.2f} ({c["R"]:+.2f}R), '
                     f'{c["reason"]}, score {c["score"]}/5')
    lines.append('')
    lines.append('## Top 5 worst V1 closed positions (by realized P&L)')
    lines.append('')
    for c in sorted(res_v1['closed'], key=lambda c: c['realized'])[:5]:
        lines.append(f'- {c["sym"]}: {c["entry_date"]} -> {c["exit_date"]}, '
                     f'${c["entry"]:.2f} -> ${c["exit"]:.2f}, '
                     f'${c["realized"]:+,.2f} ({c["R"]:+.2f}R), '
                     f'{c["reason"]}, score {c["score"]}/5')
    lines.append('')
    lines.append('## Top 5 best V2 closed positions (by realized P&L)')
    lines.append('')
    for c in sorted(res_v2['closed'], key=lambda c: -c['realized'])[:5]:
        lines.append(f'- {c["sym"]}: {c["entry_date"]} -> {c["exit_date"]}, '
                     f'${c["entry"]:.2f} -> ${c["exit"]:.2f}, '
                     f'${c["realized"]:+,.2f} ({c["R"]:+.2f}R), '
                     f'{c["reason"]}, score {c["score"]}/5')
    lines.append('')
    lines.append('## Top 5 worst V2 closed positions (by realized P&L)')
    lines.append('')
    for c in sorted(res_v2['closed'], key=lambda c: c['realized'])[:5]:
        lines.append(f'- {c["sym"]}: {c["entry_date"]} -> {c["exit_date"]}, '
                     f'${c["entry"]:.2f} -> ${c["exit"]:.2f}, '
                     f'${c["realized"]:+,.2f} ({c["R"]:+.2f}R), '
                     f'{c["reason"]}, score {c["score"]}/5')
    lines.append('')
    lines.append('## Ending open positions (marked at last close)')
    lines.append('')
    for label, res in (('V1', res_v1), ('V2', res_v2)):
        lines.append(f'### {label}')
        lines.append('')
        if res['positions']:
            for sym, pos in sorted(res['positions'].items()):
                lc = res['last_close'].get(sym, pos['entry'])
                lines.append(f'- {sym}: {pos["qty"]:.4f} sh @ '
                             f'${pos["entry"]:.2f} entry, last ${lc:.2f}, '
                             f'value ${pos["qty"] * lc:,.2f}, realized so '
                             f'far ${pos["realized"]:+,.2f}')
        else:
            lines.append('- none')
        lines.append('')
    lines.append('## Data coverage')
    lines.append('')
    lines.append(f'- Universe: {len([s for s in cache["symbols"] if s != "SPY"])} '
                 f'symbols + SPY; usable (>=21 in-window bars, last bar >= '
                 f'Nov 1, 2026): {len(res_v1["usable"])}; stale: '
                 f'{len(res_v1["stale"])}; no bars at all: '
                 f'{len(res_v1["missing"])}; feed used: '
                 f'{res_v1["feed"]}')
    if res_v1['stale']:
        lines.append('- Stale (last bar date shown): ' + ', '.join(
            f'{s} ({n} bars, last {d})' for s, n, d in res_v1['stale'][:25])
            + (' ...' if len(res_v1['stale']) > 25 else ''))
    lines.append(f'- Trading days simulated (V1): {len(res_v1["spy_dates"])} '
                 f'({res_v1["spy_dates"][0]} to {res_v1["spy_dates"][-1]}); '
                 f'(V2): {len(res_v2["spy_dates"])} '
                 f'({res_v2["spy_dates"][0]} to {res_v2["spy_dates"][-1]})')
    lines.append('')
    lines.append('## Model assumptions (chosen where the rules were ambiguous)')
    lines.append('')
    lines.append('- Decisions once per day at the close; the live bot runs '
                 'hourly, but every signal comes from daily bars, so the '
                 'daily step is the faithful model. Buys execute at the '
                 'next bar\'s open (the live bot waits until 07:00 PT; '
                 'the open is the clean approximation).')
    lines.append('- One position per symbol at a time; the live bot can add '
                 'to a holding, the simulation does not.')
    lines.append('- Exit check order within a day: gap (open below stop / '
                 'Chandelier) -> intraday touch of stop / Chandelier -> '
                 '+5% at the close -> TIME-21 -> TIME-10. A day where the '
                 'low touches the stop but the close is up 5% exits at the '
                 'stop, not the profit target.')
    lines.append('- "SPY down >1% on the day" is measured at the decision '
                 'close (close vs prior close); "below MA5" is close vs '
                 'the 5-day moving average of closes, both known at the '
                 'decision close.')
    lines.append('- Crypto (BTC/USD, ETH/USD) is scored and traded on the '
                 'stock trading calendar at $100 notional, -5% stop, +5% '
                 'exit, executed at the next day\'s open. Crypto stops do '
                 'not bench (the bench counts ATR-stop exits only).')
    lines.append('- The news gate in V2 is evaluated when a buy is '
                 'affordable (cash beyond the $150 reserve covers at '
                 'least the $100 minimum notional); with no position-count '
                 'cap there is no slot test. Gate lookups are cache-only; '
                 'unknown (date, symbol) counts as a veto.')
    lines.append('- No commissions/fees; no slippage except the gap-aware '
                 'stop (open below the stop fills at the open).')
    lines.append('')
    lines.append('## Caveats — read before trusting the number')
    lines.append('')
    lines.append('- **One window is one sample.** The full window is a '
                 'single 3-year sample (strong bull market plus the '
                 '2025-2026 drawdown); the gated window is a single '
                 '6-month down window. A good result here does NOT prove '
                 'the combination — it only checks it against the two '
                 'components tested separately on the same data. Do not '
                 'tune thresholds on this window to make the number look '
                 'better.')
    lines.append('- **Survivorship bias.** universe.txt is today\'s S&P '
                 '500 (Dec 2025) applied to 2024-2026. Names that were '
                 'delisted, acquired, or dropped from the index since 2024 '
                 'are missing, which flatters the result.')
    lines.append('- **Warm-up data.** Bars from Nov-Dec 2023 are used only '
                 'to compute MA20/RSI/ATR for early Jan 2024 decisions. No '
                 'trade is placed before Jan 2024 and no future data is '
                 'used at any decision.')
    lines.append('- **No look-ahead.** Every signal uses closes through '
                 'the decision day only; execution is at the next open; '
                 'the Chandelier ratchet uses the prior bar\'s value; the '
                 'news gate filters articles to created_at <= decision '
                 'close.')
    lines.append('- **Daily-close decisions vs the hourly live bot.** The '
                 'live bot checks positions hourly and can exit intraday '
                 'on a stop touch; this sim checks once per day. The live '
                 'bot also does real-world research (fresh catalyst) '
                 'before buying; V1 buys every score-qualified name, so '
                 'it is an upper bound on trade frequency.')
    # Issue #178: 'only 40 query dates' is not computable from the
    # inputs here (provenance counts every news-cache day-key, not
    # the Jun-Dec 2026 subset); pin the gate stats the rest of the
    # bullet cites ('most gate checks unknown', lower bound).
    _pin178('combined V2 gate-coverage caveat, Dec 5 2026', [
        ('v2_gate_unknowns', v2['gate_unknowns'], 442, None),
        ('v2_gate_checks', v2['gate_checks'], 635, None),
        ('most_unknown', v2['gate_unknowns'] * 2 > v2['gate_checks'],
         True, None),
    ])
    lines.append('- **V2 gate coverage.** The news cache holds only 40 '
                 'query dates in Jun–Dec 2026; most gate checks in V2 are '
                 'unknown and counted as vetoes. V2 is a lower bound on '
                 'gated buying activity, not a clean read on the gate.')
    lines.append('')
    # Issue #178: the verdict below is the recorded Dec 5, 2026
    # combination test; assert every computed stat it cites.
    # Shell-only / +5%-only comparator figures are not computed here
    # and ride on the window pins above.
    _pin178('combined verdict, Dec 5 2026', [
        ('v1_ret', v1['ret'], -0.0840, 0.0001),
        ('v1_realized_total', v1['realized_total'], -167.73, 0.10),
        ('v1_pf', v1['pf'], 0.97, 0.01),
        ('v2_ret', v2['ret'], 0.0012, 0.0001),
        ('v2_realized_total', v2['realized_total'], 3.14, 0.10),
        ('v2_pf', v2['pf'], 1.01, 0.01),
        ('d1_ret', d1['ret'], 0.3065, 0.0001),
        ('d1_realized_total', d1['realized_total'], 613.91, 0.10),
        ('d1_n_wins', d1['n_wins'], 514, None),
        ('d1_avg_win', d1['avg_win'], 16.16, 0.10),
        ('d1_peak_pos', d1['peak_pos'], 13, None),
        ('d2_ret', d2['ret'], -0.0054, 0.0001),
        ('tp5_v1_n', tp5['V1']['n'], 282, None),
        ('tp5_v1_net', tp5['V1']['actual'] - tp5['V1']['cf'],
         -344.50, 0.10),
        ('tp5_v1_worse', tp5['V1']['worse'], 162, None),
        ('tp5_v1_better', tp5['V1']['better'], 119, None),
        ('tp5_v1_median_diff', tp5['V1']['median_diff'], -4.49, 0.10),
        ('tp5_v2_n', tp5['V2']['n'], 26, None),
        ('tp5_v2_net', tp5['V2']['actual'] - tp5['V2']['cf'],
         143.91, 0.10),
    ])
    lines.append('## Verdict')
    lines.append('')
    lines.append('**The combination as written in STRATEGY.md is worse than both '
                 'components separately — do not trade it live on Monday without changing '
                 'the shrink rule.**')
    lines.append('')
    lines.append('- Full window: V1 −8.40% (realized −$167.73, PF 0.97) vs shell-only '
                 '−2.11% (realized −$90.57, PF 0.98). On realized trading the combination '
                 'loses to the shell alone.')
    lines.append('- Gated window: V2 +0.12% (realized +$3.14, PF 1.01) vs +5%-only +7.15% '
                 '(realized +$143.78, PF 1.37). Adding the shell to +5% hurt on this '
                 'window.')
    lines.append('- The dominant cause is the **shrink rule**, isolated cleanly by D1: '
                 'skipping over-cap names instead of shrinking them is worth ~39 points '
                 '(D1 +30.65% vs V1 −8.40%, same rules otherwise). Mechanism: shrinking a '
                 'quiet name into a $300 position leaves it with a tight stop (2×ATR is a '
                 'small % of price for quiet names) that normal noise hits constantly, '
                 'while tying up $300 of cash for only a few dollars of risk. D1 avoids '
                 'quiet names entirely — it only trades names whose 2×ATR stop is ≥6.7% of '
                 'price — and deploys less cash per trade, holding up to 13 positions. '
                 'D1\'s gain is realized (+$613.91, spread across all three years, biggest '
                 'in 2026) and not a single-trade artifact (514 wins, avg win $16.16).')
    lines.append('- The **no-count-cap rule** is the second cause, isolated by D2: max 6 '
                 'is worth ~8 points (D2 −0.54% vs V1 −8.40%).')
    lines.append('- The **+5%-vs-Chandelier interaction is mixed and window-dependent**, '
                 'not the main story: on V1\'s 282 TP5 exits the +5% exit cost $344.50 net '
                 'vs shell-only (it saved money on 162 positions, median −$4.49 each, but '
                 'lost on the 119 that included the huge 2025 runners); on V2\'s 26 TP5 '
                 'exits it saved $143.91. So +5% neuters the Chandelier on big runners in '
                 'bull markets and saves profits in down windows.')
    lines.append('- Note the asymmetry that matters for the fix: D1 (shell + TP5 + skip + '
                 'no cap) at +30.65% is far better than shell-only (−2.11%). The '
                 'combination CAN work — but only with the skip rule, not the shrink rule. '
                 'The one-line fix is to change STRATEGY.md\'s "shrink to $300" to "skip" '
                 '(as the shell test did). The no-cap rule also costs ~8 points, but Ben '
                 'removed the cap deliberately ("it inhibits you from making good plays") '
                 '— that one is his call; the shrink fix is the urgent one.')
    lines.append('- STRATEGY.md currently says "if the test shows the combination is worse '
                 'than the shell alone, the +5% exit goes." That prescribed fix does NOT '
                 'match the evidence: the +5% exit is not the main cause (mixed, '
                 'window-dependent); the shrink rule is (~39 points). Dropping +5% while '
                 'keeping shrink would keep the losing rule. The evidence says drop '
                 '**shrink**, keep +5% and the shell, and re-test before Monday.')
    lines.append('')
    text = '\n'.join(lines)
    with open(REPORT, 'w') as f:
        f.write(text + '\n')
    print(text)
    log(f'report: {REPORT}')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--cache', default=CACHE)
    ap.add_argument('--db', default=None,
                    help='SQLite bars DB (default: bars.db next to '
                         '--cache); used when present, JSON otherwise '
                         '(issue #46)')
    args = ap.parse_args()
    # Refuse to simulate on a stale adjusted cache (issue #5). The JSON
    # cache stays the freshness authority even when bars.db is used:
    # the DB is built from this JSON, so a stale JSON means a stale DB.
    verify_or_exit(args.cache)
    cache, cache_source = load_cache(args.cache, args.db)
    log(f'bars loaded from {cache_source} '
        f'({len(cache["symbols"])} symbols)')
    log('precomputing (scores + ATR maps, full window) ...')
    pre = precompute(cache)
    pre['feed'] = cache.get('feed', 'unknown')
    pre['spy_dates_all'] = [b[0] for b in cache['symbols']['SPY']]
    log('V1: full window, score-only ...')
    v1 = simulate(pre, SIM_START, SIM_END, label='V1')
    log('D1: full window, skip over $300 (diagnostic) ...')
    d1 = simulate(pre, SIM_START, SIM_END, skip_over_cap=True, label='D1')
    log('D2: full window, max 6 positions (diagnostic) ...')
    d2 = simulate(pre, SIM_START, SIM_END, max_pos=6, label='D2')
    log('V2: Jun-Dec 2026, news-gated (cache only) ...')
    with open(NEWS_CACHE) as f:
        news_cache = json.load(f)
    log(f'news cache loaded: {len(news_cache)} day-keys (no API calls)')
    spy_dates_v2 = [b[0] for b in cache['symbols']['SPY']
                    if COV_START <= b[0] <= SIM_END]
    gate_table = build_gate_table(news_cache,
                                  list(cache['symbols'].keys()), spy_dates_v2)
    v2 = simulate(pre, COV_START, SIM_END, news_gate=True,
                  gate_table=gate_table, label='V2')
    log('counterfactual: TP5 exits vs shell-only ...')
    tp5 = {'V1': analyze_tp5(v1, pre), 'V2': analyze_tp5(v2, pre)}
    s = {r['label']: summarize(r) for r in (v1, d1, d2, v2)}
    write_report(s, tp5, s['D1'], s['D2'], v1, v2, cache, pre,
                 provenance=(len(news_cache), file_sha256(NEWS_CACHE),
                             file_sha256(args.cache)))
    write_tradelog(os.path.join(
        HERE, 'backtest-walkforward-2026-12-05-combined-v1-trades.csv'),
        v1['events'])
    write_tradelog(os.path.join(
        HERE, 'backtest-walkforward-2026-12-05-combined-v2-trades.csv'),
        v2['events'])
    write_tradelog(os.path.join(
        HERE, 'backtest-walkforward-2026-12-05-combined-d1-trades.csv'),
        d1['events'])
    write_tradelog(os.path.join(
        HERE, 'backtest-walkforward-2026-12-05-combined-d2-trades.csv'),
        d2['events'])
    write_gatelog(os.path.join(
        HERE, 'backtest-walkforward-2026-12-05-combined-v2-gate-log.csv'),
        v2['gate_log'])
    log('trade logs + gate log written')
    for label in ('V1', 'D1', 'D2', 'V2'):
        ss = s[label]
        log(f'{label}: ${ss["end_val"]:,.2f} ({ss["ret"] * 100:+.2f}%), '
            f'{ss["n_buys"]} buys, {ss["n_closed"]} closed, '
            f'win {ss["win_rate"] * 100:.1f}%, PF {ss["pf"]:.2f}, '
            f'realized ${ss["realized"]:+,.2f}, '
            f'maxDD {ss["max_dd"] * 100:.2f}%')
    log(f'TP5 counterfactual V1: {tp5["V1"]["n"]} exits, actual '
        f'${tp5["V1"]["actual"]:+,.2f} vs shell-only '
        f'${tp5["V1"]["cf"]:+,.2f}')
    log(f'TP5 counterfactual V2: {tp5["V2"]["n"]} exits, actual '
        f'${tp5["V2"]["actual"]:+,.2f} vs shell-only '
        f'${tp5["V2"]["cf"]:+,.2f}')


if __name__ == '__main__':
    main()
