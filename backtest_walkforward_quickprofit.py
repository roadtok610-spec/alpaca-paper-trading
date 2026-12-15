#!/usr/bin/env python3
"""Walk-forward simulation, QUICK-PROFIT variants, Jun 1 -> Dec 4 2026.

Ben's direction (Dec 4, 2026): "be less risk averse — sell when you can
make a quick profit." Interpretation, written down because it is a
judgment call: replace the "+10% trim half" rule with a FULL exit at
+5% (V1, V2) or +3% (V3). The -5% stop-loss is UNCHANGED, so "less risk
averse" here means only "takes profit sooner" — the downside rule is
exactly as risk-averse as before. Everything else is the same model as
backtest_walkforward_news.py (same window, $2,000 start, $250 positions,
chasing guard, SPY-direction check, loser bench, buys at next open,
stops at open/low/close, no look-ahead, 48h news gate), run Jun 1 ->
Dec 4 2026 from $2,000 flat.

Variants:
  V1: +5% full exit, -5% stop, news gate, max 6 positions (direct
      comparison to news-gated Run B — only the profit rule differs).
  V2: +5% full exit, -5% stop, news gate, NO position cap (matches the
      live bot, whose cap Ben removed Dec 4, 2026).
  V3: +3% full exit, -5% stop, news gate, max 6 positions.
Each variant is also run WITHOUT the news gate (S1/S2/S3) as a
sensitivity check, because the cached news data cannot answer the gate
for every (date, symbol) the variants would ask about — see
build_gate_table and the report's coverage section.

NEWS CACHE LIMITATION (measured Dec 5, 2026): the news cache holds only
39 distinct query dates in Jun-Dec 2026 (the previous gated runs only
evaluated the gate on days they had a free slot). The variants free
slots much faster (every winner exits at +5%), so they ask the gate on
many days the cache never queried. The gate is answered from a
precomputed table built ONLY from cached articles — NO new API calls
are made. A (date, symbol) the cache never queried is UNKNOWN and is
treated as a veto (fail), and the unknown count is reported per run,
so the gated variant numbers are honest lower bounds on buying
activity, not the true gated behaviour. The score-only sensitivity
runs are the clean read on the profit rule itself.

Pure simulation: places NO orders, calls no order endpoints, makes no
news API calls. Keys come from ~/TOOLS.md via trade.py; nothing secret
is printed.
"""
import argparse
import bisect
import csv
import datetime
import json
import math
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import trade
from analyze import score_bars
from cache_freshness import verify_or_exit

HERE = os.path.dirname(os.path.abspath(__file__))

START_CASH = 2000.0
POS_SIZE_STOCK = 250.0
POS_SIZE_CRYPTO = 100.0
RESERVE = 150.0
MAX_POS = 6
MAX_BUYS_PER_DAY = 2
BANNED = {'TSLA', 'NVDA'}
SIM_START = '2024-01-01'
SIM_END = '2026-12-04'
NEWS_CACHE = os.path.join(HERE, 'news_cache_2024_2026.json')
ADJ_CACHE = os.path.join(HERE, 'bars_cache_2024_2026_adj.json')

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


# --- News gate (Alpaca News API, /v1beta1/news) -------------------------
# One call per decision day at most: all top-5 candidate symbols in a
# single call, start = decision date - 2 days, end = decision date.
# Every response is cached to NEWS_CACHE so re-runs do not re-fetch.
# A candidate passes only if >= 1 article for that symbol was created
# within the 48 hours before the decision close (21:00 UTC that day) and
# not after it. Articles are filtered in code, not just by the API's
# start/end, so the 48h window is exact.

def _news_cache_load():
    if os.path.exists(NEWS_CACHE):
        with open(NEWS_CACHE) as f:
            return json.load(f)
    return {}


def _news_cache_save(cache):
    tmp = NEWS_CACHE + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(cache, f)
    os.replace(tmp, NEWS_CACHE)


def fetch_news_day(symbols, decision_date, cache):
    """Articles for `symbols` over [decision_date - 2d, decision_date].
    Returns the article list (possibly empty). Uses the on-disk cache."""
    key = decision_date + '|' + ','.join(sorted(symbols))
    if key in cache:
        return cache[key]
    start = (datetime.date.fromisoformat(decision_date)
             - datetime.timedelta(days=2)).isoformat() + 'T00:00:00Z'
    end = decision_date + 'T23:59:59Z'
    articles = []
    token = None
    while True:
        path = ('/v1beta1/news?symbols='
                + urllib.parse.quote(','.join(symbols))
                + '&start=' + urllib.parse.quote(start)
                + '&end=' + urllib.parse.quote(end)
                + '&limit=50&sort=desc')
        if token:
            path += '&page_token=' + urllib.parse.quote(token)
        data = _req(trade.DATA_HOST + path)
        articles.extend(data.get('news', []) or [])
        token = data.get('next_page_token')
        if not token or len(articles) >= 500:
            break
        time.sleep(0.2)
    cache[key] = articles
    # Write-through every 10th new key so a restart does not lose the
    # whole cache (the run saves it again at the end).
    if len(cache) % 10 == 0:
        _news_cache_save(cache)
    time.sleep(0.3)  # stay well under 200 req/min
    return articles


def gate_check(symbols, decision_date, cache):
    """Per-symbol gate outcome for the top-5 candidates on one decision
    day. Returns {sym: {'pass': bool, 'n': int, 'freshest_age_h': float
    or None}} plus the number of fresh articles found. Decision close is
    21:00 UTC on the decision date."""
    close = datetime.datetime.fromisoformat(
        decision_date + 'T21:00:00+00:00')
    window_start = close - datetime.timedelta(hours=48)
    articles = fetch_news_day(symbols, decision_date, cache)
    out = {}
    for sym in symbols:
        fresh = []
        total = 0
        for a in articles:
            if sym not in (a.get('symbols') or []):
                continue
            total += 1
            ts = a.get('created_at')
            if not ts:
                continue
            t = datetime.datetime.fromisoformat(ts.replace('Z', '+00:00'))
            if window_start <= t <= close:
                fresh.append((close - t).total_seconds() / 3600.0)
        out[sym] = {'pass': bool(fresh), 'n': total,
                    'freshest_age_h': min(fresh) if fresh else None}
    return out


def build_gate_table(news_cache, symbols, spy_dates):
    """Precompute the news gate for every (decision date, symbol) from
    cached articles ONLY — this function makes no API calls.

    For a decision date D, the gate asks: was there an article for symbol
    S created within 48h before D 21:00 UTC? That question is answerable
    from the cache ONLY if S was queried on date D itself: a cached key
    for D fetches articles over [D-2d 00:00, D 23:59], which covers the
    whole 48h window [D-2d 21:00, D 21:00]. A key for D+1 does NOT cover
    the first 21 hours of the window, and a key for D-1 does not cover
    the last 21 hours, so neither counts as coverage.

    Returns {(date, sym): (pass, n_articles, freshest_age_h, known)}.
    known=False means the cache never queried (D, S): the gate outcome
    is UNKNOWN (the sim treats it as a veto and counts it separately).
    n_articles counts articles for S in the fetched window
    [D-2d 00:00, D 23:59]; freshest_age_h is the age of the newest
    article inside the 48h window, or None.
    """
    # Which symbols were queried on each date (from cache keys).
    queried = {}
    for key in news_cache:
        d, syms = key.split('|', 1)
        queried.setdefault(d, set()).update(syms.split(','))
    # Union of all cached articles, per symbol, de-duplicated, sorted.
    # An article fetched under any key counts if its own symbols list
    # tags S — same filter gate_check applies.
    arts_by_sym = {}
    seen = set()
    for articles in news_cache.values():
        for a in articles:
            ts = a.get('created_at')
            if not ts:
                continue
            for sym in (a.get('symbols') or []):
                dedup = (sym, ts, a.get('headline', ''))
                if dedup in seen:
                    continue
                seen.add(dedup)
                t = datetime.datetime.fromisoformat(ts.replace('Z', '+00:00'))
                arts_by_sym.setdefault(sym, []).append(t)
    for sym in arts_by_sym:
        arts_by_sym[sym].sort()

    table = {}
    n_known = 0
    for d in spy_dates:
        close = datetime.datetime.fromisoformat(d + 'T21:00:00+00:00')
        window_start = close - datetime.timedelta(hours=48)
        fetch_start = datetime.datetime.fromisoformat(
            (datetime.date.fromisoformat(d) - datetime.timedelta(days=2)
             ).isoformat() + 'T00:00:00+00:00')
        fetch_end = datetime.datetime.fromisoformat(d + 'T23:59:59+00:00')
        known_syms = queried.get(d, set())
        for sym in symbols:
            if sym == 'SPY':
                continue
            if sym not in known_syms:
                table[(d, sym)] = (False, 0, None, False)
                continue
            n_known += 1
            ts_list = arts_by_sym.get(sym, [])
            i0 = bisect.bisect_left(ts_list, fetch_start)
            i1 = bisect.bisect_right(ts_list, fetch_end)
            n_total = i1 - i0
            j0 = bisect.bisect_left(ts_list, window_start)
            j1 = bisect.bisect_right(ts_list, close)
            fresh = ts_list[j0:j1]
            age = min(((close - t).total_seconds() / 3600.0
                       for t in fresh), default=None)
            table[(d, sym)] = (bool(fresh), n_total, age, True)
    log(f'gate table: {len(table)} (date, sym) entries, {n_known} known '
        f'({n_known / max(1, len(table)) * 100:.1f}%), '
        f'{len(table) - n_known} unknown')
    return table


def score_window(cache, sim_start, sim_end):
    """Score precomputation shared by all variant runs: for every
    symbol-day in the window, the exact live score from the last 25 bars
    ending that day (None if <21 bars). Returns date -> [(sym, score,
    ret5)] for candidate ranking."""
    syms = cache['symbols']
    log('scoring all symbol-days (exact analyze.score_bars) ...')
    scores_by_date = {}
    n_scored = 0
    for s, bars in syms.items():
        if s == 'SPY':
            continue
        for k, b in enumerate(bars):
            d = b[0]
            if d < sim_start or d > sim_end:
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
    return scores_by_date


def simulate(cache, news_gate=False, sim_start=SIM_START,
              sim_end=SIM_END, news_cache=None, profit_pct=0.10,
              max_pos=MAX_POS, gate_table=None, scores_by_date=None):
    syms = cache['symbols']
    spy_bars = syms['SPY']
    # SPY trading calendar inside the simulation window.
    spy_dates = [b[0] for b in spy_bars if sim_start <= b[0] <= sim_end]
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

    # Score precomputation (shared across variant runs when passed in).
    if scores_by_date is None:
        scores_by_date = score_window(cache, sim_start, sim_end)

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
    last_close = {}    # sym -> most recent close seen (mark-to-market)
    peak = START_CASH
    max_dd = 0.0
    bench_events = 0
    cand_days = 0
    cand_total = 0
    # News-gate stats (only when news_gate=True).
    gate_days = 0        # decision days the gate was evaluated
    gate_checks = 0      # candidate evaluations (<= 5 per gate day)
    gate_passes = 0      # candidates with >= 1 fresh article
    gate_vetoes = 0      # candidates with no fresh article
    gate_unknowns = 0    # checks the cache cannot answer (treated as veto)
    gate_api_calls = 0   # news API calls actually made (cache misses)
    cash_refusals = 0    # candidate buys skipped: cash < notional+reserve
    gate_log = []        # [date, sym, score, pass, n_articles,
                         #  freshest_age_h]
    if news_gate and news_cache is None and gate_table is None:
        news_cache = {}
    _news_cache_before = len(news_cache) if news_cache is not None else 0

    for i, d in enumerate(spy_dates):
        # 1. Manage open positions on today's bar (stops before profits).
        # QUICK-PROFIT RULE: a close at or above entry * (1 + profit_pct)
        # sells the WHOLE position (reason PROFIT). The old "+10% trim
        # half, rest runs" rule is gone. The -5% stop is unchanged, and
        # the stop still takes precedence on a day the position gaps down
        # through it even if the close recovers.
        for sym in list(positions):
            bar = bar_of[sym].get(d)
            if bar is None:
                continue
            o, h, l, c = bar
            last_close[sym] = c
            pos = positions[sym]
            if pos['entry_date'] == d:
                continue  # entered at today's open; not managed today
            stop = pos['entry'] * 0.95
            profit_px = pos['entry'] * (1.0 + profit_pct)
            if o <= stop:
                exit_px, reason = o, 'STOP-GAP'
            elif l <= stop:
                exit_px, reason = stop, 'STOP'
            elif c >= profit_px:
                exit_px, reason = c, 'PROFIT'
            else:
                continue
            # Full exit on the stop or the profit target.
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
            # Loser bench counts STOPS only — a profit exit is not a
            # stop and must never bench the symbol.
            if reason in ('STOP', 'STOP-GAP'):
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
        # 2b. News gate (only when enabled and a buy is actually possible):
        # check the top 5 candidates once per day; keep only those with a
        # fresh article (created within 48h before the decision close).
        # If none passes, no buy today. Max 2 buys/day is unchanged from
        # the first run, so the gate is the only variable that differs.
        # When gate_table is given, the gate is answered ONLY from the
        # precomputed table (cached articles, no API calls). A (date,
        # symbol) the cache never queried is UNKNOWN and counts as a veto.
        if news_gate and cands and len(positions) < max_pos:
            top5 = [x[0] for x in cands[:5]]
            if gate_table is not None:
                outcomes = {}
                for sym in top5:
                    entry = gate_table.get((d, sym))
                    if entry is None or not entry[3]:
                        outcomes[sym] = {'pass': False, 'n': 0,
                                         'freshest_age_h': None}
                        gate_unknowns += 1
                    else:
                        outcomes[sym] = {'pass': entry[0], 'n': entry[1],
                                         'freshest_age_h': entry[2]}
            else:
                _before = len(news_cache)
                outcomes = gate_check(top5, d, news_cache)
                if len(news_cache) > _before:
                    gate_api_calls += 1
            gate_days += 1
            for sym, sc, ret5 in cands[:5]:
                o = outcomes[sym]
                gate_checks += 1
                if o['pass']:
                    gate_passes += 1
                else:
                    gate_vetoes += 1
                gate_log.append([d, sym, sc, o['pass'], o['n'],
                                 o['freshest_age_h']])
            cands = [x for x in cands
                     if outcomes.get(x[0], {}).get('pass')]
        buys = 0
        for sym, sc, ret5 in cands:
            if buys >= MAX_BUYS_PER_DAY or len(positions) >= max_pos:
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
            is_crypto = '/' in sym
            notional = POS_SIZE_CRYPTO if is_crypto else POS_SIZE_STOCK
            if cash < notional + RESERVE:
                cash_refusals += 1
                continue
            open_px = bar_of[sym][exec_date][0]
            qty = notional / open_px
            cash -= qty * open_px
            positions[sym] = {'qty': qty, 'entry': open_px,
                              'entry_date': exec_date, 'trimmed': False,
                              'realized': 0.0, 'risk': notional * 0.05,
                              'score': sc}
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
            'end_val': end_val, 'max_dd': max_dd, 'spy_ret': spy_ret,
            'spy_max_dd': spy_max_dd, 'bench_events': bench_events,
            'cand_days': cand_days, 'cand_total': cand_total,
            'usable': usable, 'stale': stale, 'missing': missing,
            'spy_dates': spy_dates, 'feed': cache.get('feed', 'unknown'),
            'last_close': last_close,
            'gate_days': gate_days, 'gate_checks': gate_checks,
            'gate_passes': gate_passes, 'gate_vetoes': gate_vetoes,
            'gate_unknowns': gate_unknowns,
            'gate_api_calls': gate_api_calls, 'gate_log': gate_log,
            'cash_refusals': cash_refusals,
            'sim_start': sim_start, 'sim_end': sim_end}


def summarize(res):
    closed = res['closed']
    events = res['events']
    buys = [e for e in events if e[2] == 'BUY']
    sells = [e for e in events
             if e[2] in ('STOP', 'STOP-GAP', 'PROFIT', 'TRIM')]
    stops = [e for e in events if e[2] in ('STOP', 'STOP-GAP')]
    profits = [e for e in events if e[2] == 'PROFIT']
    trims = [e for e in events if e[2] == 'TRIM']
    wins = [c for c in closed if c['realized'] > 0]
    losses = [c for c in closed if c['realized'] <= 0]
    gross_p = sum(c['realized'] for c in wins)
    gross_l = abs(sum(c['realized'] for c in losses))
    years = {}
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
        'end_val': res['end_val'],
        'ret': res['end_val'] / START_CASH - 1,
        'max_dd': res['max_dd'], 'spy_ret': res['spy_ret'],
        'spy_max_dd': res['spy_max_dd'],
        'n_buys': len(buys), 'n_sells': len(sells),
        'n_stops': len(stops), 'n_profits': len(profits),
        'n_trims': len(trims),
        'n_closed': len(closed), 'n_wins': len(wins),
        'gate_days': res.get('gate_days', 0),
        'gate_checks': res.get('gate_checks', 0),
        'gate_passes': res.get('gate_passes', 0),
        'gate_vetoes': res.get('gate_vetoes', 0),
        'gate_unknowns': res.get('gate_unknowns', 0),
        'gate_api_calls': res.get('gate_api_calls', 0),
        'cash_refusals': res.get('cash_refusals', 0),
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
        'n_open': len(res['positions']),
        'years': years,
        'bench_events': res['bench_events'],
        'cand_days': res['cand_days'], 'cand_total': res['cand_total'],
    }


def write_tradelog(path, events):
    with open(path, 'w', newline='') as f:
        w = csv.writer(f)
        w.writerow(['date', 'symbol', 'action', 'qty', 'price', 'notional',
                    'realized_pnl_usd', 'entry_date', 'entry_price',
                    'score_at_entry', 'R'])
        for e in events:
            w.writerow([e[0], e[1], e[2], f'{e[3]:.6f}', f'{e[4]:.4f}',
                        f'{e[5]:.2f}', f'{e[6]:.2f}', e[7], f'{e[8]:.4f}',
                        e[9], f'{e[10]:.2f}'])


def write_gatelog(path, gate_log):
    with open(path, 'w', newline='') as f:
        w = csv.writer(f)
        w.writerow(['date', 'symbol', 'score', 'passed', 'n_articles',
                    'freshest_age_hours'])
        for row in gate_log:
            w.writerow([row[0], row[1], row[2], row[3], row[4],
                        f'{row[5]:.1f}' if row[5] is not None else ''])


QP_START = '2026-06-01'
QP_END = '2026-12-04'
QP_REPORT = os.path.join(
    HERE, 'backtest-walkforward-2026-06-01-quickprofit.md')
QP_LOGS = {
    'V1': os.path.join(HERE, 'backtest-walkforward-2026-06-01-qp-v1.csv'),
    'V2': os.path.join(HERE, 'backtest-walkforward-2026-06-01-qp-v2.csv'),
    'V3': os.path.join(HERE, 'backtest-walkforward-2026-06-01-qp-v3.csv'),
    'S1': os.path.join(HERE, 'backtest-walkforward-2026-06-01-qp-s1.csv'),
    'S2': os.path.join(HERE, 'backtest-walkforward-2026-06-01-qp-s2.csv'),
    'S3': os.path.join(HERE, 'backtest-walkforward-2026-06-01-qp-s3.csv'),
}
QP_GATELOGS = {
    'V1': os.path.join(
        HERE, 'backtest-walkforward-2026-06-01-qp-v1-gate-log.csv'),
    'V2': os.path.join(
        HERE, 'backtest-walkforward-2026-06-01-qp-v2-gate-log.csv'),
    'V3': os.path.join(
        HERE, 'backtest-walkforward-2026-06-01-qp-v3-gate-log.csv'),
}
BASE_GATED_LOG = os.path.join(
    HERE, 'backtest-walkforward-2026-06-01-news-trades.csv')
# Published baselines, news-gated Run B report (both restarted flat
# Jun 1, 2026 from $2,000; SPY -3.61% in the window, max DD -11.46%).
BASE_SCORE = {'end_val': 1785.31, 'ret': -0.1073, 'max_dd': -0.1272,
              'n_buys': 42, 'n_closed': 36, 'win_rate': 0.111, 'pf': 0.07,
              'realized': -386.38, 'avg_win': 6.90, 'avg_loss': -12.94,
              'n_open': 6, 'n_stops': 36, 'n_profits': 0, 'n_trims': None}
BASE_GATED = {'end_val': 1840.73, 'ret': -0.0796, 'max_dd': -0.0896,
              'n_buys': 35, 'n_closed': 29, 'win_rate': 0.207, 'pf': 0.13,
              'realized': -282.11, 'avg_win': 7.08, 'avg_loss': -14.11,
              'n_open': 6, 'n_stops': 29, 'n_profits': 0, 'n_trims': None}


def analyze_baseline_profit(cache, log_path):
    """What did the old trim rule leave on the table? Reconstruct every
    position in the baseline gated Run B trade log and ask, for each one,
    whether a close during its holding period reached +5% (V1's exit) or
    +3% (V3's exit) — with the sim's own precedence: on a day the low or
    the open touches the -5% stop, the stop fires first, so that day's
    close does not count as a profit exit. Returns counts and the
    'given back' dollars: for positions that reached +5% on a close and
    then stopped out, would-be profit at the first +5% close minus the
    position's actual realized P&L.
    """
    rows = list(csv.DictReader(open(log_path)))
    bar_close = {}
    bar_ohlc = {}
    for s, bars in cache['symbols'].items():
        bar_close[s] = {b[0]: b[4] for b in bars}
        bar_ohlc[s] = {b[0]: (b[1], b[2], b[3], b[4]) for b in bars}
    open_pos = {}   # sym -> position dict currently held
    closed_pos = []  # finished positions
    n_trims = 0
    for r in rows:
        sym = r['symbol']
        action = r['action']
        if action == 'BUY':
            open_pos[sym] = {'sym': sym, 'entry_date': r['date'],
                             'entry': float(r['price']),
                             'qty': float(r['qty']),
                             'notional': float(r['notional']),
                             'events': [r]}
        elif action == 'TRIM':
            n_trims += 1
            if sym in open_pos:
                open_pos[sym]['events'].append(r)
        elif action in ('STOP', 'STOP-GAP'):
            pos = open_pos.pop(sym, None)
            if pos is None:
                continue
            pos['events'].append(r)
            pos['exit_date'] = r['date']
            pos['exit_reason'] = action
            pos['realized'] = sum(float(e['realized_pnl_usd'])
                                  for e in pos['events'])
            pos['risk'] = pos['notional'] * 0.05
            pos['R'] = pos['realized'] / pos['risk']
            closed_pos.append(pos)
    # Positions still open at the end of the window.
    still_open = list(open_pos.values())

    def first_profit_close(pos, pct, end_date):
        """First close >= entry*(1+pct) strictly after entry and on or
        before end_date, on a day whose open/low did not touch the stop.
        Returns (date, close) or None."""
        stop = pos['entry'] * 0.95
        target = pos['entry'] * (1.0 + pct)
        closes = bar_close.get(pos['sym'], {})
        ohlc = bar_ohlc.get(pos['sym'], {})
        for d in sorted(closes):
            if d <= pos['entry_date'] or d > end_date:
                continue
            o, h, l, c = ohlc[d]
            if o <= stop or l <= stop:
                # Stop would have fired that day instead; under the
                # quick-profit rule the position is gone here.
                return ('STOPPED', d, c)
            if c >= target:
                return ('PROFIT', d, c)
        return (None, None, None)

    stats = {'n_closed': len(closed_pos), 'n_trims': n_trims,
             'n_open': len(still_open)}
    for pct, tag in ((0.05, 'p5'), (0.03, 'p3')):
        reached = 0
        reached_then_stopped = 0
        given_back = 0.0
        would_be_total = 0.0
        for pos in closed_pos:
            kind, d, c = first_profit_close(pos, pct, pos['exit_date'])
            if kind != 'PROFIT':
                continue
            reached += 1
            would_be = (c - pos['entry']) * pos['qty']
            would_be_total += would_be
            if pos['exit_reason'] in ('STOP', 'STOP-GAP'):
                reached_then_stopped += 1
                given_back += would_be - pos['realized']
        stats[f'{tag}_closed_reached'] = reached
        stats[f'{tag}_closed_reached_then_stopped'] = reached_then_stopped
        stats[f'{tag}_closed_given_back'] = given_back
        stats[f'{tag}_closed_would_be'] = would_be_total
        # Open positions that reached the level (would have been banked
        # and the slot freed under the quick-profit rule).
        open_reached = 0
        open_value = 0.0
        for pos in still_open:
            kind, d, c = first_profit_close(pos, pct, QP_END)
            if kind == 'PROFIT':
                open_reached += 1
                lc = bar_close[pos['sym']].get(QP_END) or c
                open_value += pos['qty'] * lc
        stats[f'{tag}_open_reached'] = open_reached
        stats[f'{tag}_open_value'] = open_value
    wins = [p for p in closed_pos if p['realized'] > 0]
    losses = [p for p in closed_pos if p['realized'] <= 0]
    stats['avg_win_r'] = (sum(p['R'] for p in wins) / len(wins)
                          if wins else 0.0)
    stats['avg_loss_r'] = (sum(p['R'] for p in losses) / len(losses)
                           if losses else 0.0)
    stats['worst_given_back'] = []
    for pos in closed_pos:
        kind, d, c = first_profit_close(pos, 0.05, pos['exit_date'])
        if kind == 'PROFIT' and pos['exit_reason'] in ('STOP', 'STOP-GAP'):
            would_be = (c - pos['entry']) * pos['qty']
            stats['worst_given_back'].append(
                (pos['sym'], pos['entry_date'], pos['exit_date'],
                 would_be, pos['realized'], would_be - pos['realized']))
    stats['worst_given_back'].sort(key=lambda x: -x[5])
    return stats


def max_open_positions(events):
    """Peak simultaneous holdings implied by an event list. Order
    matters: within a day the simulation manages (exits) positions
    BEFORE buying, so exits sort before buys on the same date —
    otherwise a same-day exit+buy is double-counted."""
    open_syms = set()
    peak = 0
    for e in sorted(events, key=lambda x: (
            x[0], 0 if x[2] in ('STOP', 'STOP-GAP', 'PROFIT') else 1)):
        if e[2] == 'BUY':
            open_syms.add(e[1])
        elif e[2] in ('STOP', 'STOP-GAP', 'PROFIT'):
            open_syms.discard(e[1])
        peak = max(peak, len(open_syms))
    return peak


def render_qp_report(summaries, results, base_stats, news_cache=None):
    """Head-to-head report text for the quick-profit variants.
    Verdict prose is computed from summaries/results/base_stats (and
    the news cache, for its distinct query dates) or emitted only
    when the condition it claims holds, so re-running on different
    inputs cannot republish the recorded conclusions."""
    v1 = summaries['V1']
    cols = [('Score-only Run B', BASE_SCORE), ('Gated Run B', BASE_GATED),
            ('V1 gated +5% cap 6', summaries['V1']),
            ('V2 gated +5% no cap', summaries['V2']),
            ('V3 gated +3% cap 6', summaries['V3']),
            ('S1 ungated +5% cap 6', summaries['S1']),
            ('S2 ungated +5% no cap', summaries['S2']),
            ('S3 ungated +3% cap 6', summaries['S3'])]

    def fmt(v, kind):
        if v is None:
            return '—'
        if kind == 'money':
            return f'${v:,.2f}'
        if kind == 'pct':
            return f'{v * 100:+.2f}%'
        if kind == 'pct0':
            return f'{v * 100:.2f}%'
        if kind == 'int':
            return f'{v}'
        if kind == 'r':
            return f'{v:+.2f}R'
        if kind == 'num':
            return f'{v:.2f}'
        return str(v)

    lines = []
    lines.append('# Walk-forward simulation — quick-profit variants, '
                 'Jun 1 to Dec 4, 2026')
    lines.append('')
    lines.append('Ben\'s direction (Dec 4, 2026): "be less risk averse — '
                 'sell when you can make a quick profit." The variant as '
                 'implemented: replace the "+10% trim half" rule with a '
                 '**full exit at +5%** (V1, V2) or **+3%** (V3). The **-5% '
                 'stop-loss is unchanged**, so "less risk averse" here '
                 'means only "takes profit sooner" — the downside rule is '
                 'exactly as risk-averse as before. Everything else is '
                 'the same model as the news-gated Run B (same window, '
                 '$2,000 start from flat, $250 positions, chasing guard, '
                 'SPY-direction check, loser bench, buys at next open, '
                 'stops at open/low/close, no look-ahead, 48h news gate). '
                 'No orders were placed.')
    lines.append('')
    lines.append('## Headline — does faster profit-taking help?')
    lines.append('')
    lines.append('| Metric | ' + ' | '.join(c[0] for c in cols) + ' |')
    lines.append('|---|' + '---:|' * len(cols))
    rows = [
        ('Final value', 'end_val', 'money'),
        ('Return', 'ret', 'pct'),
        ('Max drawdown', 'max_dd', 'pct0'),
        ('Buys', 'n_buys', 'int'),
        ('Closed positions', 'n_closed', 'int'),
        ('Profit exits (full)', 'n_profits', 'int'),
        ('Stops', 'n_stops', 'int'),
        ('Win rate (closed)', 'win_rate', 'pct0'),
        ('Profit factor', 'pf', 'num'),
        ('Realized P&L', 'realized', 'money'),
        ('Avg win', 'avg_win', 'money'),
        ('Avg win (R)', 'avg_win_r', 'r'),
        ('Avg loss', 'avg_loss', 'money'),
        ('Avg loss (R)', 'avg_loss_r', 'r'),
        ('Open at end', 'n_open', 'int'),
    ]
    # Baselines have no R averages published; fill from the baseline
    # trade-log analysis where available (gated only).
    base_r = {'Gated Run B': (base_stats['avg_win_r'],
                              base_stats['avg_loss_r'])}
    for label, key, kind in rows:
        cells = []
        for name, s in cols:
            if key in ('avg_win_r', 'avg_loss_r') and name in base_r:
                v = base_r[name][0 if key == 'avg_win_r' else 1]
                cells.append(fmt(v, kind))
            elif key in ('avg_win_r', 'avg_loss_r') and name == \
                    'Score-only Run B':
                # No trade log was kept for score-only Run B; R is
                # approximately $ / $12.50 (stock risk).
                approx = s['avg_win' if key == 'avg_win_r'
                            else 'avg_loss'] / 12.50
                cells.append(f'~{approx:+.2f}R')
            elif key == 'n_trims' and name in ('Score-only Run B',
                                               'Gated Run B'):
                cells.append('—')
            else:
                cells.append(fmt(s.get(key), kind))
        lines.append(f'| {label} | ' + ' | '.join(cells) + ' |')
    lines.append(f'- SPY buy-and-hold, same window: -3.61% '
                 f'(max drawdown -11.46%).')
    v2_peak = max_open_positions(results['V2']['events'])
    # "Cash-bound, not cap-bound" only when the run actually refused a
    # buy for cash and the peak exceeded the capped variants' cap;
    # the peak count alone proves neither.
    if (results['V2'].get('cash_refusals', 0) > 0
            and v2_peak > MAX_POS):
        v2_bound = ' (cash-bound, not cap-bound)'
    elif results['V2'].get('cash_refusals', 0) > 0:
        v2_bound = ' (cash refused some buys; peak at or under the cap)'
    else:
        v2_bound = ' (no buy was refused for cash in this run)'
    lines.append(f'- V2 peak simultaneous positions: {v2_peak}'
                 f'{v2_bound}; V1 peak: '
                 f'{max_open_positions(results["V1"]["events"])}; '
                 f'S2 peak: '
                 f'{max_open_positions(results["S2"]["events"])}.')
    lines.append('')
    lines.append('## How to read it')
    lines.append('')
    def r_range(names, key):
        vals = [summaries[n][key] for n in names]
        return min(vals), max(vals)

    def breakeven(names):
        # Highest per-variant breakeven win rate: |avg loss| divided
        # by (avg win + |avg loss|), in R.
        return max(abs(summaries[n]['avg_loss_r'])
                   / (summaries[n]['avg_win_r']
                      + abs(summaries[n]['avg_loss_r']))
                   for n in names)

    plus5_names = ('V1', 'V2', 'S1', 'S2')
    plus3_names = ('V3', 'S3')
    win5_lo, win5_hi = r_range(plus5_names, 'avg_win_r')
    loss5_lo, loss5_hi = r_range(plus5_names, 'avg_loss_r')
    win3_lo, win3_hi = r_range(plus3_names, 'avg_win_r')
    loss3_lo, loss3_hi = r_range(plus3_names, 'avg_loss_r')
    be5 = breakeven(plus5_names)
    be3 = breakeven(plus3_names)
    v1_closed = results['V1'].get('closed') or []
    if v1_closed:
        best_v1 = max(v1_closed, key=lambda c: c['R'])
        best_days = (datetime.date.fromisoformat(best_v1['exit_date'])
                     - datetime.date.fromisoformat(
                         best_v1['entry_date'])).days
        day_word = 'day' if best_days == 1 else 'days'
        day_count = {1: 'one', 2: 'two', 3: 'three', 4: 'four',
                     5: 'five', 6: 'six', 7: 'seven', 8: 'eight',
                     9: 'nine', 10: 'ten'}.get(best_days, str(best_days))
        best_text = (f" (V1's best was {best_v1['sym']}, "
                     f"{best_v1['R']:+.2f}R in {day_count} {day_word}")
        # The earnings-gap attribution is a fact about that one
        # recorded trade, not a computed quantity.
        if (best_v1['sym'], best_v1['entry_date'],
                best_v1['exit_date']) == ('IT', '2026-07-31',
                                          '2026-08-04'):
            best_text += ' on an earnings gap'
        best_text += ')'
    else:
        best_text = ''
    if abs(loss5_lo) <= 1.15:
        stop_text = (' (stops mostly cap at -1.00R; gaps through the '
                     'stop are the exception)')
    else:
        stop_text = (' (average losses run well past the -1.00R stop, '
                     'so gaps through the stop are material)')
    s1 = summaries['S1']
    if abs(s1['win_rate'] - be5) <= 0.02 and 0.95 <= s1['pf'] <= 1.05:
        s1_text = (f"S1 sits almost exactly on it "
                   f"({s1['win_rate'] * 100:.1f}% win rate, profit "
                   f"factor {s1['pf']:.2f})")
    else:
        side = 'above' if s1['win_rate'] > be5 else 'below'
        s1_text = (f"S1 sits {side} it "
                   f"({s1['win_rate'] * 100:.1f}% win rate, profit "
                   f"factor {s1['pf']:.2f})")
    v3_wr = summaries['V3']['win_rate']
    s3_wr = summaries['S3']['win_rate']
    if v3_wr > be3 and s3_wr > be3:
        plus3_verdict = (f"V3/S3 clear it ({v3_wr * 100:.1f}% / "
                         f"{s3_wr * 100:.1f}%)")
    else:
        plus3_verdict = (f"V3/S3 win rates are {v3_wr * 100:.1f}% / "
                         f"{s3_wr * 100:.1f}% against it")
    lines.append('The profit rule changes the payoff shape, not just the '
                 'win rate. A profit exit triggers on the CLOSE, so a '
                 'name that gaps from below +5% to well above it in one '
                 'day banks the whole move: the average winning trade in '
                 f'the variants is {win5_lo:+.2f}R to {win5_hi:+.2f}R '
                 f'at the +5% target{best_text}, while the average loss '
                 f'is only {loss5_hi:.2f}R to {loss5_lo:.2f}R'
                 f'{stop_text}. So the breakeven win rate at +5% is '
                 f'about {be5 * 100:.0f}%, not 50% — {s1_text}. At +3% '
                 f'the average win is {win3_lo:+.2f}R to {win3_hi:+.2f}R '
                 f'against a {loss3_hi:.2f}R to {loss3_lo:.2f}R loss, '
                 f'so breakeven is about {be3 * 100:.0f}% — '
                 f'{plus3_verdict}.')
    lines.append('')
    variant_rets = {n: summaries[n]['ret']
                    for n in ('V1', 'V2', 'V3', 'S1', 'S2', 'S3')}
    gated_rets = [variant_rets[n] for n in ('V1', 'V2', 'V3')]
    ungated_rets = [variant_rets[n] for n in ('S1', 'S2', 'S3')]
    all_beat = min(variant_rets.values()) > max(BASE_SCORE['ret'],
                                                BASE_GATED['ret'])
    worth = [(r - BASE_SCORE['ret']) * 100 for r in ungated_rets]
    worth_text = (f'roughly {math.floor(min(worth)):+d} to '
                  f'{math.ceil(max(worth)):+d} points')
    if BASE_SCORE['ret'] < 0 and all(0 <= r <= 0.05
                                     for r in ungated_rets):
        ungated_verdict = ('turning a losing system roughly breakeven '
                           'to mildly positive — still roughly in line '
                           'with SPY (-3.61%), not ahead of it')
    else:
        ungated_verdict = (f"leaving the ungated variants at "
                           f"{min(ungated_rets) * 100:+.2f}% to "
                           f"{max(ungated_rets) * 100:+.2f}%")
    gated_buys = [summaries[n]['n_buys'] for n in ('V1', 'V2', 'V3')]
    ungated_buys = [summaries[n]['n_buys'] for n in ('S1', 'S2', 'S3')]
    gate_unknowns = sum(summaries[n].get('gate_unknowns', 0)
                        for n in ('V1', 'V2', 'V3'))
    runb_gate_points = (BASE_GATED['ret'] - BASE_SCORE['ret']) * 100
    if all_beat:
        direction = ('The direction is unambiguous on this window: all '
                     'six variants beat both baselines. ')
    else:
        n_beat = sum(1 for r in variant_rets.values()
                     if r > max(BASE_SCORE['ret'], BASE_GATED['ret']))
        direction = (f'The direction is not unambiguous on this '
                     f'window: {n_beat} of the six variants beat both '
                     f'baselines (variant returns '
                     f'{min(variant_rets.values()) * 100:+.2f}% to '
                     f'{max(variant_rets.values()) * 100:+.2f}%). ')
    direction += (
        f'The clean comparison is the ungated one (S1/S2/S3 vs '
        f'score-only Run B, {BASE_SCORE["ret"] * 100:.2f}%): the '
        f'profit rule alone is worth {worth_text}, {ungated_verdict}. ')
    if min(gated_rets) > max(ungated_rets):
        direction += (f'The gated variants look better still '
                      f'({min(gated_rets) * 100:+.1f}% to '
                      f'{max(gated_rets) * 100:+.1f}%), but ')
    else:
        direction += (f'The gated variants returned '
                      f'{min(gated_rets) * 100:+.1f}% to '
                      f'{max(gated_rets) * 100:+.1f}%, and ')
    if gate_unknowns > 0:
        direction += (
            f'that gap over the ungated runs CANNOT be attributed to '
            f'the news gate: the gated runs were forced by cache gaps '
            f'to trade a much smaller subset ({min(gated_buys)}–'
            f'{max(gated_buys)} buys vs {min(ungated_buys)}–'
            f'{max(ungated_buys)} ungated), and a smaller, '
            f'cache-determined subset can look better by luck of the '
            f'draw. In Run B the fully-cached gate was worth about '
            f'{runb_gate_points:+.1f} points; the extra ~3 points here '
            f'is as likely the cache subset as the gate.')
    else:
        direction += (
            f'there were no unknown (cache-gap) gate checks in these '
            f'runs ({min(gated_buys)}–{max(gated_buys)} gated buys vs '
            f'{min(ungated_buys)}–{max(ungated_buys)} ungated), so the '
            f'cache-subset caveat does not apply here. In Run B the '
            f'fully-cached gate was worth about '
            f'{runb_gate_points:+.1f} points.')
    lines.append(direction)
    lines.append('')
    lines.append('The question this test answers is the DIRECTION (does '
                 'taking profit sooner help at all on this window), not '
                 'the optimal percentage — see the caveats.')
    lines.append('')
    if gate_unknowns > 0:
        lines.append('## News-gate coverage — the gated variants are '
                     'cache-limited')
    else:
        lines.append('## News-gate coverage')
    lines.append('')
    gate_api_calls = sum(summaries[n].get('gate_api_calls', 0)
                         for n in ('V1', 'V2', 'V3'))
    if gate_api_calls == 0:
        api_text = '**No new news API calls were made.** '
    else:
        api_text = (f'**{gate_api_calls} new news API calls were '
                    f'made.** ')
    if news_cache is not None:
        query_dates = {key.split('|', 1)[0] for key in news_cache
                       if QP_START <= key.split('|', 1)[0] <= QP_END}
        n_query_dates = len(query_dates)
        if gate_unknowns > 0:
            cache_text = (f'The cache holds only {n_query_dates} '
                          f'distinct query dates in Jun–Dec 2026, '
                          f'because the previous gated runs only '
                          f'evaluated the gate on days they had a free '
                          f'slot. The quick-profit variants free slots '
                          f'much faster (every winner exits at +5%), so '
                          f'they ask the gate on many days the cache '
                          f'never queried. ')
        else:
            cache_text = (f'The cache holds {n_query_dates} distinct '
                          f'query dates in Jun–Dec 2026, and no gate '
                          f'check in these runs fell on an unqueried '
                          f'(date, symbol). ')
    else:
        cache_text = ('The distinct query dates in the cache were not '
                      'passed to this report. ')
    lines.append('The gate was answered ONLY from the precomputed table '
                 f'built from news_cache_2024_2026.json. {api_text}'
                 f'{cache_text}A (date, symbol) the cache never '
                 'queried is UNKNOWN and was treated as a veto.')
    lines.append('')
    lines.append('| Variant | Gate days | Checks | Passed | Vetoed | '
                 'Unknown (cache gap) |')
    lines.append('|---|---:|---:|---:|---:|---:|')
    for name in ('V1', 'V2', 'V3'):
        s = summaries[name]
        lines.append(f'| {name} | {s["gate_days"]} | {s["gate_checks"]} | '
                     f'{s["gate_passes"]} | {s["gate_vetoes"]} | '
                     f'{s["gate_unknowns"]} |')
    lines.append('')
    if gate_unknowns > 0:
        consequence = ('Consequence: the gated variant numbers are '
                       'honest lower bounds on buying activity — the '
                       'true gated system would have bought more often '
                       'than these runs show, because some vetoes are '
                       'cache gaps, not missing news. ')
    else:
        consequence = ('Consequence: no gate check was unknown in '
                       'these runs, so the gated variant numbers are '
                       'not lower bounds on buying activity on cache-'
                       'gap grounds. ')
    consequence += ('The ungated S1/S2/S3 runs are the clean read on '
                    'the profit rule itself (they depend only on '
                    'cached bars). If the gated and ungated variants '
                    'agree on direction, the conclusion is robust; if '
                    'they disagree, the gate coverage is the suspect, '
                    'not the profit rule.')
    lines.append(consequence)
    lines.append('')
    lines.append('## Top 5 best V1 closed positions (by realized P&L)')
    lines.append('')
    best = sorted(results['V1']['closed'], key=lambda c: -c['realized'])[:5]
    for c in best:
        lines.append(f'- {c["sym"]}: {c["entry_date"]} -> {c["exit_date"]}, '
                     f'${c["entry"]:.2f} -> ${c["exit"]:.2f}, '
                     f'${c["realized"]:+,.2f} ({c["R"]:+.2f}R), '
                     f'{c["reason"]}, score {c["score"]}/5')
    if not best:
        lines.append('- none (no closed positions)')
    lines.append('')
    lines.append('## Top 5 worst V1 closed positions (by realized P&L)')
    lines.append('')
    worst = sorted(results['V1']['closed'], key=lambda c: c['realized'])[:5]
    for c in worst:
        lines.append(f'- {c["sym"]}: {c["entry_date"]} -> {c["exit_date"]}, '
                     f'${c["entry"]:.2f} -> ${c["exit"]:.2f}, '
                     f'${c["realized"]:+,.2f} ({c["R"]:+.2f}R), '
                     f'{c["reason"]}, score {c["score"]}/5')
    if not worst:
        lines.append('- none (no closed positions)')
    lines.append('')
    lines.append('## What the old trim rule left on the table '
                 '(baseline gated Run B, reconstructed from its trade log)')
    lines.append('')
    lines.append(f'- Closed positions in the baseline: '
                 f'{base_stats["n_closed"]}; trims at +10%: '
                 f'{base_stats["n_trims"]}; still open at Dec 4: '
                 f'{base_stats["n_open"]}.')
    gave_back = (' — they had a profit and gave it back'
                 if base_stats['p5_closed_reached_then_stopped'] > 0
                 else '')
    lines.append(f'- Reached +5% on a close during holding: '
                 f'{base_stats["p5_closed_reached"]} of '
                 f'{base_stats["n_closed"]} closed positions; of those, '
                 f'{base_stats["p5_closed_reached_then_stopped"]} later '
                 f'stopped out{gave_back}.')
    lines.append(f'- Profit given back (would-be +5% exit minus actual '
                 f'realized, summed over the positions that reached +5% '
                 f'and then stopped): '
                 f'${base_stats["p5_closed_given_back"]:+,.2f}. '
                 f'Total would-be profit at the first +5% close for those '
                 f'positions: '
                 f'${base_stats["p5_closed_would_be"]:+,.2f}.')
    lines.append(f'- Reached +3% on a close during holding: '
                 f'{base_stats["p3_closed_reached"]} closed positions; '
                 f'given back after reaching +3%: '
                 f'${base_stats["p3_closed_given_back"]:+,.2f}.')
    lines.append(f'- Still-open positions that reached +5% (would have '
                 f'been banked and the slot freed under V1): '
                 f'{base_stats["p5_open_reached"]} of '
                 f'{base_stats["n_open"]}, worth '
                 f'${base_stats["p5_open_value"]:,.2f} at Dec 4 closes; '
                 f'reached +3%: {base_stats["p3_open_reached"]}.')
    if base_stats['worst_given_back']:
        lines.append('- Largest give-backs (symbol, entered, exited, '
                     'would-be +5% profit, actual realized, given back):')
        for sym, ed, xd, wb, act, gb in base_stats['worst_given_back'][:5]:
            lines.append(f'  - {sym}: {ed} -> {xd}, would-be '
                         f'${wb:+,.2f}, actual ${act:+,.2f}, gave back '
                         f'${gb:+,.2f}')
    lines.append('')
    lines.append('## Ending open positions, V1 (marked at last close)')
    lines.append('')
    if results['V1']['positions']:
        for sym, pos in sorted(results['V1']['positions'].items()):
            lc = results['V1']['last_close'].get(sym, pos['entry'])
            lines.append(f'- {sym}: {pos["qty"]:.4f} sh @ '
                         f'${pos["entry"]:.2f} entry, last ${lc:.2f}, '
                         f'value ${pos["qty"] * lc:,.2f}, realized so far '
                         f'${pos["realized"]:+,.2f}')
    else:
        lines.append('- none')
    lines.append('')
    lines.append('## Caveats — read before trusting the number')
    lines.append('')
    lines.append('- **Threshold selection on one 6-month window.** '
                 'Testing +5% and +3% on a single Jun–Dec 2026 window '
                 'answers the DIRECTION (does faster profit-taking help '
                 'at all), not the optimal percentage. Picking the best '
                 'of two thresholds on this window and treating it as '
                 'the rule would be overfitting — the window is one '
                 'sample, and it was a down window (SPY -3.61%).')
    lines.append('- **The -5% stop was NOT changed.** "Less risk averse" '
                 'here means only "takes profit sooner." The downside '
                 'rule is exactly as before, and gap-downs through the '
                 'stop (e.g. the FDX -21% gap in the gated baseline) '
                 'still cost more than 1R.')
    lines.append('- **Survivorship bias.** universe.txt is today\'s S&P '
                 '500 applied to the past; names delisted, acquired, or '
                 'dropped from the index since 2026 are missing, which '
                 'flatters every variant equally.')
    lines.append('- **No look-ahead.** Every signal uses closes through '
                 'the decision day only; execution is at the next open; '
                 'news is filtered to created_at <= decision close '
                 '21:00 UTC, from cached articles only.')
    if gate_unknowns > 0:
        lines.append('- **Gated variants are cache-limited** (see the '
                     'coverage section): unknown gate checks were '
                     'vetoed, so V1/V2/V3 bought less than the true '
                     'gated system would. The ungated S-runs are the '
                     'clean comparison for the profit rule.')
    else:
        lines.append('- **Gated variants are not cache-limited in '
                     'this run** (see the coverage section): there '
                     'were no unknown gate checks, so the cache-gap '
                     'caveat does not apply. The ungated S-runs remain '
                     'the clean comparison for the profit rule.')
    lines.append('- **No time stop, no other change.** The variants keep '
                 'the no-time-stop behaviour of the baselines, so '
                 'positions that never reach +5% or -5% still sit. V2 '
                 'removes the position cap (as the live bot now does); '
                 'its practical limit is cash (buys leaving < '
                 f'${RESERVE:,.0f} virtual cash are refused).')
    lines.append('')
    return '\n'.join(lines)


def write_qp_report(summaries, results, base_stats, news_cache=None):
    text = render_qp_report(summaries, results, base_stats, news_cache)
    with open(QP_REPORT, 'w') as f:
        f.write(text + '\n')
    print(text)
    log(f'report: {QP_REPORT}')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--cache', default=ADJ_CACHE,
                    help='split-adjusted bars cache (default: %(default)s)')
    args = ap.parse_args()
    # Refuse to simulate on a stale adjusted cache (issue #5).
    verify_or_exit(args.cache)
    with open(args.cache) as f:
        cache = json.load(f)
    news_cache = _news_cache_load()
    log(f'news cache loaded: {len(news_cache)} day-keys '
        f'(read-only — no news API calls will be made)')
    scores = score_window(cache, QP_START, QP_END)
    spy_dates = [b[0] for b in cache['symbols']['SPY']
                 if QP_START <= b[0] <= QP_END]
    symbols = sorted(s for s in cache['symbols'] if s != 'SPY')
    gate_table = build_gate_table(news_cache, symbols, spy_dates)
    variants = [
        ('V1', dict(profit_pct=0.05, max_pos=6, news_gate=True)),
        ('V2', dict(profit_pct=0.05, max_pos=10 ** 9, news_gate=True)),
        ('V3', dict(profit_pct=0.03, max_pos=6, news_gate=True)),
        ('S1', dict(profit_pct=0.05, max_pos=6, news_gate=False)),
        ('S2', dict(profit_pct=0.05, max_pos=10 ** 9, news_gate=False)),
        ('S3', dict(profit_pct=0.03, max_pos=6, news_gate=False)),
    ]
    results = {}
    summaries = {}
    for name, kw in variants:
        log(f'{name} ...')
        res = simulate(cache, sim_start=QP_START, sim_end=QP_END,
                       scores_by_date=scores, gate_table=gate_table, **kw)
        results[name] = res
        summaries[name] = summarize(res)
        write_tradelog(QP_LOGS[name], res['events'])
        if kw['news_gate']:
            write_gatelog(QP_GATELOGS[name], res['gate_log'])
        s = summaries[name]
        log(f"  {name}: ${s['end_val']:,.2f} ({s['ret'] * 100:+.2f}%), "
            f"{s['n_buys']} buys, {s['n_closed']} closed, "
            f"win {s['win_rate'] * 100:.1f}%, PF {s['pf']:.2f}, "
            f"profit exits {s['n_profits']}, stops {s['n_stops']}, "
            f"gate unknowns {s['gate_unknowns']}")
    base_stats = analyze_baseline_profit(cache, BASE_GATED_LOG)
    log(f"baseline analysis: {base_stats['n_closed']} closed, "
        f"{base_stats['n_trims']} trims, "
        f"+5% reached {base_stats['p5_closed_reached']}, "
        f"given back ${base_stats['p5_closed_given_back']:+,.2f}")
    write_qp_report(summaries, results, base_stats, news_cache)
    log(f'trade logs: {len(QP_LOGS)} files; gate logs: '
        f'{len(QP_GATELOGS)} files')


if __name__ == '__main__':
    main()
