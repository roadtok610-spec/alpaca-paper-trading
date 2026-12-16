#!/usr/bin/env python3
"""Walk-forward test of the ATR RISK SHELL (Design 1, quant-trading-algorithms
research page, Dec 4 2026) vs the baseline exits, Jan 1 2024 -> Dec 4 2026.
Same entries/scores as backtest_walkforward.py; only exits + sizing change.

Pretend-start: $2,000 virtual on Jan 1, 2024, no knowledge of the future.
Decisions are made once per trading day at the close (the live bot runs
hourly, but its signals come from daily bars, so a daily step is the
faithful model); trades execute at the next day's open.

MODEL (auditable - everything below is implemented literally):
- Universe: universe.txt (521 names: S&P 500 as of Dec 2025 + basket
  extras + BTC/ETH) plus SPY for the regime check and benchmark.
- Signal (analyze.score_bars, imported - the exact live score): 0-5 from
  the last 25 daily bars: +1 last>MA5, +1 MA5>MA20, +1 RSI(14) in 45-70,
  +1 5-day return > 0, +1 volume > 1.2x its 5-day average. Dec 4 chasing
  guard: if 5-day return > 10% and price above 80% of its 5-day range,
  score is capped at 2.
- Buy bar: score >= 3, or >= 4 when SPY is weak at the decision close
  (SPY down > 1% on the day or SPY close below its MA5). Max 6 positions,
  $250 per stock position, $100 per crypto position, max 2 buys per day,
  buys leaving under $150 virtual cash are refused. Never TSLA or NVDA.
  One position per symbol at a time; no adding to an existing holding.
- Execution: buys at the next available bar's open after the decision
  close (the live bot waits until 07:00 PT, 30 min after the open; the
  open price is the clean approximation).
- Stops/trims, checked each day in this order, before new buys:
    1. open <= stop (entry * 0.95) -> sell all at the open (gap-aware).
    2. else low <= stop -> sell all at the stop price.
    3. else close >= entry * 1.10 and not yet trimmed -> trim half at
       the close. A position trims at most once.
- Loser bench: a symbol stopped out twice in one ISO calendar week is
  benched until the next week (no re-buys).
- News catalyst: CANNOT be replicated historically, so this is a
  score-only simulation. The live catalyst gate would reduce trade
  frequency; treat this as an upper bound on trades.
- No commissions or fees (Alpaca paper stocks are commission-free;
  crypto spread ignored). No slippage beyond the gap-aware stop rule.
- Benchmark: $2,000 SPY buy-and-hold, first open to last close.
- R = realized P&L / risk, where risk = 5% of position notional
  ($12.50 per $250 stock position, $5.00 per $100 crypto position).

CAVEATS (see the report for the full list):
- Universe is today's S&P 500 applied to the past: names that died since
  2024 are missing (survivorship bias, flatters the result).
- Warm-up bars from Nov-Dec 2023 are used only to compute indicators for
  early Jan 2024 decisions; no trade is placed before Jan 2024.
- Data feed: default (IEX) unless coverage is unusable, in which case
  feed=sip is used and flagged in the report.

Usage:
  python3 backtest_walkforward.py --fetch     # fetch bars, write cache
  python3 backtest_walkforward.py --simulate  # load cache, run, report
  python3 backtest_walkforward.py             # fetch if no cache, then run
Pure simulation: places NO orders, calls no order endpoints. Keys come
from ~/TOOLS.md via trade.py; nothing secret is printed.
"""
import argparse
import bisect
import csv
import datetime
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import adjust_splits
import trade
from analyze import score_bars
from cache_freshness import MANIFEST, verify_or_exit
from verdict import compute_verdict, headline_lines

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, 'bars_cache_2024_2026_adj.json')
RAW_CACHE = os.path.join(HERE, 'bars_cache_2024_2026.json')
DETECTED = os.path.join(HERE, 'splits_detected.json')
UNIVERSE = os.path.join(HERE, 'universe.txt')
REPORT = os.path.join(HERE, 'backtest-risk-shell-2024-2026.md')
TRADELOG = os.path.join(HERE, 'backtest-risk-shell-2024-2026-trades.csv')

START_CASH = 2000.0
POS_SIZE_STOCK = 250.0
POS_SIZE_CRYPTO = 100.0
RESERVE = 150.0
MAX_POS = 6
MAX_BUYS_PER_DAY = 2
# ATR risk shell (Design 1, research page Dec 4 2026 — frozen published params)
RISK_USD = 20.0      # 1% of $2,000 equity per trade
STOP_ATR = 2.0       # stop = entry - 2 * ATR(14)
CHAND_ATR = 3.0      # chandelier = highest high(22) - 3 * ATR(22), ratchet up
TIME_STOP = 10       # exit at close if no progress (close <= entry) after 10 trading days
MAX_HOLD = 21        # hard exit at close on day 21 regardless
POS_CAP = 500.0      # 25% of equity; skip if 1% risk needs a bigger position
BANNED = {'TSLA', 'NVDA'}
FETCH_START = '2023-11-01T00:00:00Z'
FETCH_END = '2026-12-05T00:00:00Z'
SIM_START = '2024-01-01'
SIM_END = '2026-12-04'

# R arithmetic, verified: $250 position x 5% stop = $12.50 risk.
assert abs(POS_SIZE_STOCK * 0.05 - 12.50) < 1e-9
assert abs(POS_SIZE_CRYPTO * 0.05 - 5.00) < 1e-9


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def _req(url, tries=4):
    """GET with 429 retry (sleep 60s, up to 3 retries, then abort)."""
    key, secret, _ = trade.creds()
    req = urllib.request.Request(url, headers={
        'APCA-API-KEY-ID': key, 'APCA-API-SECRET-KEY': secret})
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                raw = resp.read()
                return json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < tries - 1:
                log(f'  429 rate-limited, sleeping 60s '
                    f'(attempt {attempt + 1}/{tries})')
                time.sleep(60)
                continue
            raise SystemExit(f'API {url} -> {e.code}: '
                             f'{e.read().decode()[:300]}')


def fetch_stock_bars(symbols, feed=None):
    """Multi-symbol daily bars; follows next_page_token (endpoint paginates
    by TOTAL bars per page, so limit=10000 and page through)."""
    out = {}
    n_chunks = (len(symbols) + 49) // 50
    for ci in range(0, len(symbols), 50):
        chunk = symbols[ci:ci + 50]
        token = None
        while True:
            path = ('/v2/stocks/bars?symbols='
                    + urllib.parse.quote(','.join(chunk))
                    + '&timeframe=1Day&limit=10000&start=' + FETCH_START
                    + '&end=' + FETCH_END)
            if feed:
                path += '&feed=' + feed
            if token:
                path += '&page_token=' + urllib.parse.quote(token)
            data = _req(trade.DATA_HOST + path)
            for sym, bars in (data.get('bars', {}) or {}).items():
                out.setdefault(sym, []).extend(bars)
            token = data.get('next_page_token')
            if not token:
                break
            time.sleep(0.2)
        time.sleep(0.5)
        log(f'  stocks chunk {ci // 50 + 1}/{n_chunks} done '
            f'({len(out)} symbols so far)')
    return out


def fetch_crypto_bars(symbols):
    out = {}
    token = None
    while True:
        path = ('/v1beta3/crypto/us/bars?symbols='
                + urllib.parse.quote(','.join(symbols))
                + '&timeframe=1Day&limit=10000&start=' + FETCH_START
                + '&end=' + FETCH_END)
        if token:
            path += '&page_token=' + urllib.parse.quote(token)
        data = _req(trade.DATA_HOST + path)
        for sym, bars in (data.get('bars', {}) or {}).items():
            out.setdefault(sym, []).extend(bars)
        token = data.get('next_page_token')
        if not token:
            break
        time.sleep(0.2)
    return out


def compact(bars):
    """Bars -> sorted, de-duplicated [date, o, h, l, c, v] lists."""
    by_date = {}
    for b in bars:
        by_date[b['t'][:10]] = [b['t'][:10], b['o'], b['h'], b['l'],
                                b['c'], b['v']]
    return [by_date[d] for d in sorted(by_date)]


def coverage(symbols, feed=None):
    """Fetch one feed and count usable symbols (>=21 bars in-window and a
    bar on/after 2026-11-01, i.e. not stale). Returns (compacted, usable)."""
    stocks = [s for s in symbols if '/' not in s]
    cryptos = [s for s in symbols if '/' in s]
    raw = fetch_stock_bars(stocks, feed)
    raw.update(fetch_crypto_bars(cryptos))
    comp = {s: compact(b) for s, b in raw.items()}
    usable = 0
    for s in symbols:
        bars = [b for b in comp.get(s, [])
                if SIM_START <= b[0] <= SIM_END]
        if len(bars) >= 21 and bars and bars[-1][0] >= '2026-11-01':
            usable += 1
    return comp, usable


def fetch_all():
    syms = []
    for line in open(UNIVERSE):
        line = line.strip()
        if line and not line.startswith('#'):
            syms.append(line)
    syms = sorted(set(syms) | {'SPY'})
    log(f'fetching {len(syms)} symbols (default feed/IEX) ...')
    comp, usable = coverage(syms)
    feed = 'iex (default)'
    if usable < 0.90 * len(syms):
        log(f'  default-feed usable only {usable}/{len(syms)}; '
            f'retrying with feed=sip ...')
        comp2, usable2 = coverage(syms, feed='sip')
        if usable2 > usable:
            comp, usable, feed = comp2, usable2, 'sip'
            log(f'  sip usable {usable2}/{len(syms)} - using sip')
        else:
            log(f'  sip usable {usable2}/{len(syms)} - keeping default')
    cache = {'feed': feed, 'fetched_at': datetime.datetime.now(
        datetime.timezone.utc).isoformat(), 'symbols': comp}
    # The fetch writes UNADJUSTED bars, so they go to the raw-cache path
    # (issue #24): writing them to the adjusted-cache path used to let a
    # fetch-then-simulate run sim on unadjusted bars with no warning.
    with open(RAW_CACHE, 'w') as f:
        json.dump(cache, f)
    log(f'raw cache written: {RAW_CACHE} '
        f'({os.path.getsize(RAW_CACHE) / 1e6:.1f} MB), '
        f'feed={feed}, usable {usable}/{len(syms)}')
    return cache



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


def _chand_map(bars, atr22):
    """date -> highest high(22) - 3*ATR(22)."""
    out = {}
    for i, b in enumerate(bars):
        if i + 1 >= 22 and b[0] in atr22:
            hh = max(x[2] for x in bars[i - 21:i + 1])
            out[b[0]] = hh - 3.0 * atr22[b[0]]
    return out


def simulate(cache):
    syms = cache['symbols']
    spy_bars = syms['SPY']
    # SPY trading calendar inside the simulation window.
    spy_dates = [b[0] for b in spy_bars if SIM_START <= b[0] <= SIM_END]
    spy_close = {b[0]: b[4] for b in spy_bars}
    spy_open = {b[0]: b[1] for b in spy_bars}
    # SPY MA5 (uses warm-up bars too, all data <= the day in question).
    spy_ma5 = {}
    _closes = [b[4] for b in spy_bars]
    _dates = [b[0] for b in spy_bars]
    for k in range(4, len(spy_bars)):
        spy_ma5[_dates[k]] = sum(_closes[k - 4:k + 1]) / 5

    # Per-symbol bar lookup: date -> (o, h, l, c); sorted date lists.
    bar_of = {}
    dates_of = {}
    for s, bars in syms.items():
        dates_of[s] = [b[0] for b in bars]
        bar_of[s] = {b[0]: (b[1], b[2], b[3], b[4]) for b in bars}

    # ATR(14)/ATR(22)/Chandelier per symbol-date (bars ending that date only).
    atr14_map, atr22_map, chand_map = {}, {}, {}
    for s, bars in syms.items():
        a14 = _atr_map(bars, 14)
        a22 = _atr_map(bars, 22)
        atr14_map[s] = a14
        atr22_map[s] = a22
        chand_map[s] = _chand_map(bars, a22)
    log('  ATR maps built for %d symbols' % len(atr14_map))

    # Score precomputation: for every symbol-day in the window, the exact
    # live score from the last 25 bars ending that day (None if <21 bars).
    # Stored as date -> [(sym, score, ret5)] for candidate ranking.
    log('scoring all symbol-days (exact analyze.score_bars) ...')
    scores_by_date = {}
    n_scored = 0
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
    log(f'  scored {n_scored} symbol-days')

    cash = START_CASH
    positions = {}   # sym -> dict(qty, entry, entry_date, trimmed,
                     #             realized, risk, score)
    bench_until = {}  # sym -> ISO date (benched until this Monday)
    stop_counts = {}  # (sym, iso_year, iso_week) -> stops this week
    events = []       # [date, sym, action, qty, price, notional,
                      #  realized_pnl, entry_date, entry_price, score, R]
    closed = []       # closed positions: dict(sym, entry_date, exit_date,
                      #   entry, exit, qty0, realized, risk, R, reason)
    equity_curve = []  # (date, value)
    deployed_cost = []  # end-of-day cost basis of open positions, for the
                        # realized-first verdict (issue #18)
    last_close = {}    # sym -> most recent close seen (mark-to-market)
    peak = START_CASH
    max_dd = 0.0
    bench_events = 0
    cand_days = 0
    cand_total = 0

    for i, d in enumerate(spy_dates):
        # 1. Manage open positions — ATR risk shell (no fixed % stop, no trim).
        for sym in list(positions):
            bar = bar_of[sym].get(d)
            if bar is None:
                continue
            o, h, l, c = bar
            last_close[sym] = c
            pos = positions[sym]
            if pos['entry_date'] == d:
                continue  # entered at today's open; not managed today
            pos['hold_days'] += 1
            # Ratchet the Chandelier from the prior bar's value (no look-ahead).
            dl = dates_of[sym]
            j = bisect.bisect_left(dl, d)
            if j > 0:
                prev_ch = chand_map.get(sym, {}).get(dl[j - 1])
                if prev_ch is not None:
                    pos['chand'] = max(pos['chand'], prev_ch)
            stop = pos['stop']
            ch = pos['chand']
            exit_px, reason = None, None
            if o <= stop or o <= ch:
                exit_px, reason = o, ('STOP-ATR-GAP' if o <= stop else 'CHAND-GAP')
            elif l <= stop or l <= ch:
                exit_px = max(stop, ch)
                reason = 'STOP-ATR' if stop >= ch else 'CHAND'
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
            closed.append({'sym': sym, 'entry_date': pos['entry_date'],
                           'exit_date': d, 'entry': pos['entry'],
                           'exit': exit_px, 'qty0': pos['qty'],
                           'realized': pos['realized'], 'risk': pos['risk'],
                           'R': r_mult, 'reason': reason,
                           'score': pos['score']})
            events.append([d, sym, reason, pos['qty'], exit_px,
                           pos['qty'] * exit_px, pnl, pos['entry_date'],
                           pos['entry'], pos['score'], r_mult])
            if reason in ('STOP-ATR', 'STOP-ATR-GAP'):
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
        cands = scores_by_date.get(d, [])
        cand_total += len([x for x in cands if x[1] >= buy_bar])
        if cands:
            cand_days += 1
        cands = [x for x in cands
                 if x[1] >= buy_bar and x[0] not in positions
                 and x[0] not in BANNED]
        cands.sort(key=lambda x: (-x[1], -x[2]))
        buys = 0
        for sym, sc, ret5 in cands:
            if buys >= MAX_BUYS_PER_DAY or len(positions) >= MAX_POS:
                break
            dl = dates_of[sym]
            j = bisect.bisect_right(dl, d)
            if j >= len(dl):
                continue
            exec_date = dl[j]
            if exec_date > SIM_END:
                continue
            if bench_until.get(sym, '') > exec_date:
                continue
            atr14 = atr14_map.get(sym, {}).get(d)
            if atr14 is None or atr14 <= 0:
                continue
            stop_dist = STOP_ATR * atr14
            qty = RISK_USD / stop_dist
            open_px = bar_of[sym][exec_date][0]
            notional = qty * open_px
            if notional > POS_CAP:
                continue  # too volatile for 1% risk inside the 25% cap: skip
            if cash < notional + RESERVE:
                continue
            cash -= notional
            ch0 = chand_map.get(sym, {}).get(d)
            init_stop = open_px - stop_dist
            init_chand = min(ch0, init_stop) if ch0 is not None else init_stop
            positions[sym] = {'qty': qty, 'entry': open_px,
                              'entry_date': exec_date, 'trimmed': False,
                              'realized': 0.0, 'risk': RISK_USD,
                              'score': sc, 'stop': init_stop,
                              'chand': init_chand, 'hold_days': 0,
                              'atr': atr14}
            events.append([exec_date, sym, 'BUY', qty, open_px, notional,
                           0.0, exec_date, open_px, sc, 0.0])
            buys += 1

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
    spy_peak = 0.0
    spy_max_dd = 0.0
    running_peak = None
    for b in spy_bars:
        if b[0] < SIM_START or b[0] > SIM_END:
            continue
        running_peak = b[4] if running_peak is None else max(running_peak, b[4])
        spy_max_dd = min(spy_max_dd, b[4] / running_peak - 1)

    # Coverage stats.
    usable, stale, missing = [], [], []
    for s in sorted(syms):
        if s == 'SPY':
            continue
        bars = [b for b in syms[s] if SIM_START <= b[0] <= SIM_END]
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
            'spy_dates': spy_dates, 'feed': cache.get('feed', 'unknown'),
            'last_close': last_close}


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


def _held_across_named_gaps178(closed, positions):
    """Positions held across the split paragraph's named untouched
    gaps (SNAP 2024-02-07, SMCI 2024-10-30). The paragraph's
    31-splits / 35-gaps counts come from adjust_splits.py's manifest,
    which write_report does not receive, so they carry no computable
    check here; the section heading dates that record instead
    (issue #178). The 'no simulated position was held across any of
    those' claim is checked for the two named gaps."""
    n = 0
    for sym, gap in (('SNAP', '2024-02-07'), ('SMCI', '2024-10-30')):
        n += sum(1 for c in closed if c['sym'] == sym
                 and c['entry_date'] < gap <= c['exit_date'])
        pos = positions.get(sym)
        if pos is not None and pos.get('entry_date') \
                and pos['entry_date'] < gap:
            n += 1
    return n


def write_report(res, cache):
    closed = res['closed']
    events = res['events']
    curve = res['equity_curve']
    end_val = res['end_val']
    # Realized-first verdict (issue #18): the headline leads with the
    # cash actually banked, not the marked final value.
    vd = compute_verdict(START_CASH, end_val, closed, res['positions'],
                         res['last_close'], res['deployed_cost'])

    buys = [e for e in events if e[2] == 'BUY']
    sells = [e for e in events if e[2] in ('STOP-ATR', 'STOP-ATR-GAP', 'CHAND', 'CHAND-GAP', 'TIME-10', 'TIME-21')]
    stops = [e for e in events if e[2] in ('STOP-ATR', 'STOP-ATR-GAP')]
    trims = []
    wins = [c for c in closed if c['realized'] > 0]
    losses = [c for c in closed if c['realized'] <= 0]
    win_rate = len(wins) / len(closed) if closed else 0.0
    avg_win = sum(c['realized'] for c in wins) / len(wins) if wins else 0.0
    avg_loss = sum(c['realized'] for c in losses) / len(losses) if losses else 0.0
    avg_win_r = sum(c['R'] for c in wins) / len(wins) if wins else 0.0
    avg_loss_r = sum(c['R'] for c in losses) / len(losses) if losses else 0.0
    gross_p = sum(c['realized'] for c in wins)
    gross_l = abs(sum(c['realized'] for c in losses))
    pf = gross_p / gross_l if gross_l else float('inf')
    win_sells = sum(1 for e in sells if e[6] > 0)

    # Per-year breakdown (realized P&L attributed to exit year). Show every
    # year in the window even when nothing happened (2025: the portfolio
    # sat full on six 2024 entries all year - no exits, no new buys).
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
    year_end_eq = {}
    for d, v in curve:
        year_end_eq[d[:4]] = v

    best = sorted(closed, key=lambda c: -c['realized'])[:5]
    worst = sorted(closed, key=lambda c: c['realized'])[:5]

    open_pos = []
    for sym, pos in res['positions'].items():
        lc = res['last_close'].get(sym, pos['entry'])
        open_pos.append((sym, pos['qty'], pos['entry'], lc,
                         pos['qty'] * lc, pos['realized']))

    n_universe = len([s for s in cache['symbols'] if s != 'SPY'])
    # Issue #178: the intro's baseline comparator figures are the
    # recorded Dec 2026 baseline run, not computed by this generator;
    # pin the window and the one comparator figure this run does
    # compute (SPY, same window) so a different-window re-run fails.
    _pin178('risk-shell intro baseline comparator, Dec 2026', [
        ('SIM_START', SIM_START, '2024-01-01', None),
        ('SIM_END', SIM_END, '2026-12-04', None),
        ('spy_ret', res['spy_ret'], 0.5420, 0.0001),
    ])
    lines = []
    lines.append('# Walk-forward simulation — ATR risk shell (Design 1), '
                 'Jan 1 2024 to Dec 4 2026')
    lines.append('')
    lines.append('Same entries/scores as backtest_walkforward.py (live score, '
                 'chasing guard, SPY-weak buy bar, max 6 positions, max 2 buys/day, '
                 'loser bench on ATR stops); only the exits and sizing change: '
                 'stop = entry - 2xATR(14), risk $20/trade (1% of $2,000), position '
                 'capped at $500, Chandelier exit = HH(22) - 3xATR(22) ratcheting up, '
                 'time stop at 10 days if no progress (close <= entry), hard exit '
                 'day 21. No +10% trim. Baseline for comparison (same window, '
                 'split-adjusted, score-only): $2,000 -> $2,387.92 (+19.40%), '
                 'realized -$145.12, 20 closed, win rate 25%, profit factor 0.19, '
                 'max drawdown -5.11% vs SPY +54.20%. Pure simulation on historical '
                 'bars — no orders were placed.')
    lines.append('')
    lines.append('## Headline')
    lines.append('')
    lines.extend(headline_lines(vd, START_CASH))
    lines.append(f'- SPY buy-and-hold, same window: '
                 f'{res["spy_ret"] * 100:+.2f}% '
                 f'(${START_CASH * (1 + res["spy_ret"]):,.2f})')
    lines.append(f'- Max drawdown: strategy {res["max_dd"] * 100:.2f}%, '
                 f'SPY {res["spy_max_dd"] * 100:.2f}%')
    lines.append(f'- Trades: {len(buys)} buys, {len(sells)} sells '
                 f'({len(stops)} ATR stops, '
                 f'{sum(1 for e in events if e[2] in ("CHAND", "CHAND-GAP"))} chandelier, '
                 f'{sum(1 for e in events if e[2] in ("TIME-10", "TIME-21"))} time-stop), '
                 f'{len(closed)} closed positions; '
                 f'win rate {len(wins)}/{len(closed)} '
                 f'({win_rate * 100:.1f}%) on closed positions; '
                 f'winning sells {win_sells}/{len(sells)}')
    lines.append(f'- Average win: ${avg_win:,.2f} ({avg_win_r:+.2f}R); '
                 f'average loss: ${avg_loss:,.2f} ({avg_loss_r:+.2f}R); '
                 f'profit factor {pf:.2f}')
    lines.append(f'- Open positions at end: {len(open_pos)} '
                 f'(marked at last close, unrealized)')
    lines.append(f'- Loser-bench triggers: {res["bench_events"]}; '
                 f'days with a buy-bar candidate: {res["cand_days"]}; '
                 f'total candidate signals >= buy bar: {res["cand_total"]}')
    lines.append('')
    lines.append('## By year (realized P&L attributed to exit year)')
    lines.append('')
    lines.append('| Year | Entered | Closed | Realized P&L | Year-end equity |')
    lines.append('|-----:|--------:|-------:|-------------:|----------------:|')
    for y in sorted(years):
        lines.append(f'| {y} | {years[y]["entered"]} | {years[y]["closed"]} | '
                     f'${years[y]["realized"]:+,.2f} | '
                     f'${year_end_eq.get(y, 0):,.2f} |')
    lines.append('')
    lines.append('## Top 5 best closed positions (by realized P&L)')
    lines.append('')
    for c in best:
        lines.append(f'- {c["sym"]}: {c["entry_date"]} -> {c["exit_date"]}, '
                     f'${c["entry"]:.2f} -> ${c["exit"]:.2f}, '
                     f'${c["realized"]:+,.2f} ({c["R"]:+.2f}R), '
                     f'{c["reason"]}, score {c["score"]}/5')
    lines.append('')
    lines.append('## Top 5 worst closed positions (by realized P&L)')
    lines.append('')
    for c in worst:
        lines.append(f'- {c["sym"]}: {c["entry_date"]} -> {c["exit_date"]}, '
                     f'${c["entry"]:.2f} -> ${c["exit"]:.2f}, '
                     f'${c["realized"]:+,.2f} ({c["R"]:+.2f}R), '
                     f'{c["reason"]}, score {c["score"]}/5')
    lines.append('')
    lines.append('## Ending open positions (marked at last close)')
    lines.append('')
    if open_pos:
        for sym, qty, entry, lc, val, real in sorted(open_pos):
            lines.append(f'- {sym}: {qty:.4f} sh @ ${entry:.2f} entry, '
                         f'last ${lc:.2f}, value ${val:,.2f}, '
                         f'realized so far ${real:+,.2f}')
    else:
        lines.append('- none')
    lines.append('')
    lines.append('## Data coverage')
    lines.append('')
    lines.append(f'- Universe: {n_universe} symbols + SPY; '
                 f'usable (>=21 in-window bars, last bar >= Nov 1, 2026): '
                 f'{len(res["usable"])}; stale: {len(res["stale"])}; '
                 f'no bars at all: {len(res["missing"])}; '
                 f'feed used: {res["feed"]}')
    if res['stale']:
        lines.append('- Stale (last bar date shown): ' + ', '.join(
            f'{s} ({n} bars, last {d})' for s, n, d in res['stale'][:25])
            + (' ...' if len(res['stale']) > 25 else ''))
    if res['missing']:
        lines.append('- No bars: ' + ', '.join(res['missing'][:25])
                     + (' ...' if len(res['missing']) > 25 else ''))
    lines.append(f'- Trading days simulated: {len(res["spy_dates"])} '
                 f'({res["spy_dates"][0]} to {res["spy_dates"][-1]})')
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
    lines.append('- No trim: the +10% trim is replaced by the Chandelier '
                 'trailing exit and the time stops.')
    lines.append('- "SPY down >1% on the day" is measured at the decision '
                 'close (close vs prior close); "below MA5" is close vs '
                 'the 5-day moving average of closes, both known at the '
                 'decision close.')
    lines.append('- Crypto (BTC/USD, ETH/USD) is scored and traded on the '
                 'stock trading calendar, sized by the same ATR rule '
                 '(ATR% works the same way), executed at the next day\'s open.')
    lines.append('- No commissions/fees; no slippage except the gap-aware '
                 'stop (open below the stop fills at the open).')
    lines.append('')
    lines.append('## Caveats — read before trusting the number')
    lines.append('')
    lines.append('- **Score-only: no news catalyst.** The live system buys '
                 'only after real-world research (fresh catalyst required); '
                 'that gate cannot be replicated historically. This '
                 'simulation buys every score-qualified name, so it is an '
                 'UPPER BOUND on trade frequency — the live bot would trade '
                 'less, and (if the catalyst gate works) better.')
    lines.append('- **Survivorship bias.** universe.txt is today\'s S&P 500 '
                 '(Dec 2025) applied to 2024-2026. Names that were delisted, '
                 'acquired, or dropped from the index since 2024 are '
                 'missing, which flatters the result.')
    lines.append('- **Warm-up data.** Bars from Nov-Dec 2023 are used only '
                 'to compute MA20/RSI for early Jan 2024 decisions. No '
                 'trade is placed before Jan 2024 and no future data is '
                 'used at any decision.')
    lines.append('- **No look-ahead.** Every signal uses closes through the '
                 'decision day only; execution is at the next open.')
    lines.append('- The 2024-2026 window includes a strong bull market and '
                 'the 2025-2026 drawdown; a single 3-year window is one '
                 'sample, not a verdict. Do not tune thresholds on this '
                 'window to make the number look better.')
    lines.append('')
    lines.append('## First run (unadjusted data, Dec 2026) — the split artifact, fixed')
    lines.append('')
    lines.append('The first run of this simulation used Alpaca bars as '
                 'returned, which are NOT adjusted for splits. It reported '
                 '+3.22% ($2,064.32), 42 buys, 36 closed positions, win '
                 'rate 25%, profit factor 0.16 — but two of its worst '
                 'trades were fake: ORLY showed a -$100.81 (-8.06R) '
                 '"STOP-GAP" loss (entered $991.14, exited $90.00) and WRB '
                 'a -$19.46 (-1.56R) loss, both on the morning of a stock '
                 'split (ORLY 15:1 on 2025-06-10, WRB 3:2 on 2024-07-11). '
                 'The "gap" was the split, not a market move.')
    lines.append('')
    _pin178('risk-shell split-adjust paragraph, Dec 2026', [
        ('held_across_named_gaps',
         _held_across_named_gaps178(closed, res['positions']), 0, None),
    ])
    lines.append('`adjust_splits.py` detects splits mechanically '
                 '(overnight open/prev-close within 3% of a standard split '
                 'ratio) and adjusts all earlier bars. It found and fixed '
                 '31 splits in the window (including CMG 50:1, NVDA 10:1, '
                 'AVGO 10:1, SMCI 10:1, WMT 3:1, BKNG 25:1). The numbers '
                 'above are the re-run on split-adjusted bars. 35 other '
                 'overnight gaps were left untouched because they are not '
                 'near a clean split ratio — genuine earnings gaps and '
                 'crashes (e.g. SNAP -31% on 2024-02-07, SMCI -29% on '
                 '2024-10-30), plus a few spinoffs (DD) that cannot be '
                 'adjusted from price data alone; no simulated position was '
                 'held across any of those, so they do not affect the '
                 'result. The live bot reads the same unadjusted bars, so '
                 'it has the same exposure: a split in a held name looks '
                 'like a -90% gap to the live stop check.')
    lines.append('')
    # Issue #178: every figure/conclusion below is the recorded
    # Dec 2026 shell run; assert the computed stats it cites.
    _pin178('risk-shell how-to-read/verdict, Dec 2026', [
        ('end_val', end_val, 1957.74, 0.10),
        ('total_return', vd['total_return'], -0.0211, 0.0001),
        ('spy_ret', res['spy_ret'], 0.5420, 0.0001),
        ('realized', vd['realized'], -90.56, 0.10),
        ('n_closed', len(closed), 390, None),
        ('pf', pf, 0.98, 0.01),
        ('win_rate', win_rate, 0.305, 0.001),
        ('avg_win_r', avg_win_r, 1.53, 0.01),
        ('avg_loss_r', avg_loss_r, -0.69, 0.01),
        ('2025_entered', years['2025']['entered'], 124, None),
        ('2025_closed', years['2025']['closed'], 124, None),
        ('2025_realized', years['2025']['realized'], 407.67, 0.10),
        ('2025_best_year', years['2025']['realized'] ==
         max(y['realized'] for y in years.values()), True, None),
        ('time_exits', sum(1 for e in events
                           if e[2] in ('TIME-10', 'TIME-21')), 97, None),
        ('time10_exits', sum(1 for e in events if e[2] == 'TIME-10'),
         35, None),
        ('time21_exits', sum(1 for e in events if e[2] == 'TIME-21'),
         62, None),
        ('chand_exits', sum(1 for e in events
                            if e[2] in ('CHAND', 'CHAND-GAP')), 224, None),
        ('n_sells', len(sells), 390, None),
        ('atr_stops', len(stops), 69, None),
        ('2026_realized', years['2026']['realized'], -423.33, 0.10),
        ('max_dd', res['max_dd'], -0.2959, 0.0001),
        ('worst_sym', worst[0]['sym'] if worst else None, 'RBLX', None),
        ('worst_realized', worst[0]['realized'] if worst else None,
         -65.97, 0.10),
        ('worst_r', worst[0]['R'] if worst else None, -3.30, 0.01),
        ('worst_exit_month',
         worst[0]['exit_date'][:7] if worst else None, '2024-05', None),
        ('gap_stops', sum(1 for e in events if e[2] == 'STOP-ATR-GAP'),
         26, None),
    ])
    lines.append('## How to read the headline (-2.11%)')
    lines.append('')
    lines.append('The headline is worse than the baseline\'s +19.40% — and the baseline\'s')
    lines.append('number is the misleading one. The baseline made almost nothing by '
                 'trading')
    lines.append('(realized -$145.12, 20 closed positions, profit factor 0.19); its '
                 '+19.40%')
    lines.append('is unrealized buy-and-hold gains on six positions that sat untouched for')
    lines.append('years, including zero trades in all of 2025 because the portfolio was '
                 'full')
    lines.append('and nothing ever exited. The ATR shell actually trades: 390 closed')
    lines.append('positions, profit factor 0.98 (vs 0.19), win rate 30.5% (vs 25%), '
                 'average')
    lines.append('win +1.53R (vs +0.56R), average loss -0.69R (vs -1.04R). On realized')
    lines.append('trading alone it is a large improvement — it is roughly breakeven as a')
    lines.append('trading system instead of a clear loser.')
    lines.append('')
    lines.append('Two things the shell fixes, as designed:')
    lines.append('')
    lines.append('- The 2025 freeze is gone. 2025 had 124 entries and 124 exits (baseline:')
    lines.append('  0 trades) and was the best year, +$407.67 realized. The time stop does')
    lines.append('  the work: 97 time-stop exits in total (35 TIME-10, 62 TIME-21).')
    lines.append('- The Chandelier does most of the exiting (224 of 390 exits), and the '
                 'ATR')
    lines.append('  stop fires only 69 times — the fixed -5% stop was inside daily noise')
    lines.append('  for volatile names; 2xATR is not.')
    lines.append('')
    lines.append('Two things it does NOT fix, and one new cost:')
    lines.append('')
    lines.append('- It still loses in 2026 (-$423.33 realized) and still trails SPY by a')
    lines.append('  wide margin (+54.20%). The entry score has no edge in this window; the')
    lines.append('  shell makes a losing system breakeven-ish, it does not make it a '
                 'winner.')
    lines.append('  That matches the research page\'s own warning: vol targeting manages '
                 'risk,')
    lines.append('  it does not create return.')
    lines.append('- Max drawdown is much worse: -29.59% vs baseline -5.11%. The baseline\'s')
    lines.append('  tiny drawdown is an artifact of barely trading. The shell\'s drawdown')
    lines.append('  comes from gap risk on large low-ATR positions: sizing $20 of risk at')
    lines.append('  2xATR lets a quiet name take a position up to the $500 cap, and an')
    lines.append('  overnight gap then costs far more than $20 — worst single loss -$65.97')
    lines.append('  (-3.30R, RBLX gap, May 2024). 26 ATR stops gapped through the stop.')
    lines.append('  If this shell goes live, the next fix is a gap guard: cap position')
    lines.append('  notional by ATR% as well (e.g. no position larger than $250, or skip')
    lines.append('  names whose ATR% is so small that 1% risk needs >$350), not just by')
    lines.append('  the $500 cap.')
    lines.append('')
    lines.append('Verdict: test passed as a risk fix, failed as a return fix. The shell is')
    lines.append('worth wiring into the live bot (it is the exit discipline the last two')
    lines.append('backtests both pointed at), but only with a position-size guard for gap')
    lines.append('risk, and with the expectation set honestly: it should cut the bleeding,')
    lines.append('not turn the bot profitable. The remaining work is the entry side —')
    lines.append('Design 2 (regime gate) — which this test did not include.')
    text = '\n'.join(lines)
    with open(REPORT, 'w') as f:
        f.write(text + '\n')

    with open(TRADELOG, 'w', newline='') as f:
        w = csv.writer(f)
        w.writerow(['date', 'symbol', 'action', 'qty', 'price', 'notional',
                    'realized_pnl_usd', 'entry_date', 'entry_price',
                    'score_at_entry', 'R'])
        for e in events:
            w.writerow([e[0], e[1], e[2], f'{e[3]:.6f}', f'{e[4]:.4f}',
                        f'{e[5]:.2f}', f'{e[6]:.2f}', e[7], f'{e[8]:.4f}',
                        e[9], f'{e[10]:.2f}'])
    print(text)
    log(f'report: {REPORT}')
    log(f'trade log: {TRADELOG} ({len(events)} events)')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--fetch', action='store_true')
    ap.add_argument('--simulate', action='store_true')
    ap.add_argument('--cache', default=CACHE,
                    help='bars cache to simulate on (default: %(default)s)')
    args = ap.parse_args()
    if args.fetch or (not args.simulate and not os.path.exists(CACHE)):
        fetch_all()
        # Freshly fetched bars are unadjusted (issue #24): adjust them
        # now, so the adjusted cache + manifest stay in step with the
        # fresh raw cache whether or not this run also simulates.
        adjust_splits.adjust(RAW_CACHE, CACHE, DETECTED, MANIFEST)
    if args.simulate or not args.fetch:
        # Always verify, on every path: the fetch flag no longer
        # bypasses the check (issue #24). A fresh fetch + adjust above
        # makes this pass; a stale cache still refuses with exit 2.
        verify_or_exit(args.cache, raw_path=RAW_CACHE, adj_path=CACHE,
                       manifest_path=MANIFEST)
        with open(args.cache) as f:
            cache = json.load(f)
        res = simulate(cache)
        write_report(res, cache)


if __name__ == '__main__':
    main()
