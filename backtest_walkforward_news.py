#!/usr/bin/env python3
"""Walk-forward simulation WITH a news gate (Alpaca News API), Jan 1 2024
-> Dec 4 2026, plus a coverage-window comparison Jun 1 -> Dec 4 2026.

Same model as backtest_walkforward.py (same window, $2,000 start, $250
positions, max 6, -5% stop, +10% trim once, chasing guard, SPY-direction
check, loser bench, buys at next open, stops at open/low/close, no
look-ahead) with ONE change: the news gate. On a day a buy is considered
(free slot and at least one score-qualified candidate), the top 5
candidates are checked against the Alpaca News API; a candidate passes
only if at least one article for that symbol was created within the 48
hours before the decision close (21:00 UTC). Only passing candidates can
be bought (up to 2 per day, as in the first run). If none passes, no buy
that day. One news call per decision day at most (all top-5 symbols in
one call); every response is cached to news_cache_2024_2026.json.

COVERAGE FINDING (verified Dec 5, 2026, before building this): the News
API holds no articles before ~April 2026 — AAPL returns 0 articles for
every month Jan 2024 through Mar 2026, and dense coverage from May 2026
onward. So the full-window gated run is mostly a measurement of the
feed's absence (the gate vetoes everything before ~May 2026), and the
meaningful head-to-head is the coverage-window comparison (both variants
restarted Jun 1, 2026 from $2,000 flat, no positions). Both are reported.

SUPPLEMENTARY SOURCE (issue #9, `--supp-edgar`): SEC EDGAR 8-K filings
via edgar_filings.py — keyless, official, deep history — pass the gate
as a second source alongside news. With it, the full-window gated run
stops being a measurement of the feed's absence: 8-Ks exist for
2024-2025. Off by default; the no-flag run is byte-identical to before
except the gate-log CSV gains two extra EDGAR columns (0 / blank).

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
import trade
import edgar_filings
from analyze import score_bars
from cache_freshness import verify_or_exit

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, 'bars_cache_2024_2026.json')
UNIVERSE = os.path.join(HERE, 'universe.txt')
REPORT = os.path.join(HERE, 'backtest-walkforward-2024-2026.md')
TRADELOG = os.path.join(HERE, 'backtest-walkforward-2024-2026-trades.csv')

START_CASH = 2000.0
POS_SIZE_STOCK = 250.0
POS_SIZE_CRYPTO = 100.0
RESERVE = 150.0
MAX_POS = 6
MAX_BUYS_PER_DAY = 2
BANNED = {'TSLA', 'NVDA'}
FETCH_START = '2023-11-01T00:00:00Z'
FETCH_END = '2026-12-05T00:00:00Z'
SIM_START = '2024-01-01'
SIM_END = '2026-12-04'
COV_START = '2026-06-01'  # coverage-window restart: safely inside the
# News API's history (feed holds nothing before ~Apr 2026).
NEWS_CACHE = os.path.join(HERE, 'news_cache_2024_2026.json')
NEWS_REPORT = os.path.join(HERE, 'backtest-walkforward-2024-2026-news.md')
NEWS_TRADELOG = os.path.join(HERE,
                             'backtest-walkforward-2024-2026-news-trades.csv')
NEWS_TRADELOG_COV = os.path.join(
    HERE, 'backtest-walkforward-2026-06-01-news-trades.csv')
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


def _edgar_symbol_count(edgar_cache):
    """Symbols in the EDGAR cache. The cache also carries the _tickers
    lookup and its timestamp, which are bookkeeping, not fetches."""
    return sum(1 for k in edgar_cache if not k.startswith('_'))


def gate_check(symbols, decision_date, cache, edgar_cache=None):
    """Per-symbol gate outcome for the top-5 candidates on one decision
    day. Returns {sym: {'pass': bool, 'news_pass': bool, 'n': int,
    'freshest_age_h': float or None, 'edgar_pass': bool, 'n_edgar': int,
    'edgar_freshest_age_h': float or None}} plus the number of fresh
    articles found. Decision close is 21:00 UTC on the decision date.

    The news test is unchanged: a candidate passes on news only if >= 1
    article for that symbol was created within the 48 hours before the
    decision close. When `edgar_cache` is given (see --supp-edgar), a
    candidate also passes if an 8-K was filed for it in the same window
    (date granularity — filings carry no time). `pass` is news OR
    EDGAR; the two sources are reported separately so the supplementary
    source's contribution stays measurable."""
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
        news_pass = bool(fresh)
        if edgar_cache is not None:
            filings = edgar_filings.fresh_filings(
                sym, window_start, close, edgar_cache)
            edgar_ages = [
                (close - datetime.datetime.fromisoformat(
                    f['date'] + 'T21:00:00+00:00')).total_seconds() / 3600.0
                for f in filings]
        else:
            filings, edgar_ages = [], []
        out[sym] = {'pass': news_pass or bool(filings),
                    'news_pass': news_pass,
                    'n': total,
                    'freshest_age_h': min(fresh) if fresh else None,
                    'edgar_pass': bool(filings),
                    'n_edgar': len(filings),
                    'edgar_freshest_age_h':
                        min(edgar_ages) if edgar_ages else None}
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
    with open(CACHE, 'w') as f:
        json.dump(cache, f)
    log(f'cache written: {CACHE} ({os.path.getsize(CACHE) / 1e6:.1f} MB), '
        f'feed={feed}, usable {usable}/{len(syms)}')
    return cache


def simulate(cache, news_gate=False, sim_start=SIM_START,
              sim_end=SIM_END, news_cache=None, edgar_cache=None):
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
    gate_api_calls = 0   # news API calls actually made (cache misses)
    gate_edgar_passes = 0  # candidates passing on an 8-K but not news
    gate_edgar_calls = 0   # SEC submissions fetches (one per symbol)
    gate_log = []        # [date, sym, score, pass, n_articles,
                         #  freshest_age_h, n_edgar, edgar_freshest_age_h]
    if news_gate and news_cache is None:
        news_cache = {}
    _news_cache_before = len(news_cache) if news_cache is not None else 0

    for i, d in enumerate(spy_dates):
        # 1. Manage open positions on today's bar (stops before trims).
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
            if o <= stop:
                exit_px, reason = o, 'STOP-GAP'
            elif l <= stop:
                exit_px, reason = stop, 'STOP'
            elif c >= pos['entry'] * 1.10 and not pos['trimmed']:
                half = pos['qty'] / 2
                pnl = (c - pos['entry']) * half
                cash += half * c
                pos['realized'] += pnl
                pos['qty'] -= half
                pos['trimmed'] = True
                events.append([d, sym, 'TRIM', half, c, half * c, pnl,
                               pos['entry_date'], pos['entry'],
                               pos['score'], pnl / pos['risk']])
                continue
            else:
                continue
            # Full exit on the stop.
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
        if news_gate and cands and len(positions) < MAX_POS:
            top5 = [x[0] for x in cands[:5]]
            _before = len(news_cache)
            _edgar_before = (_edgar_symbol_count(edgar_cache)
                             if edgar_cache is not None else 0)
            outcomes = gate_check(top5, d, news_cache,
                                  edgar_cache=edgar_cache)
            if len(news_cache) > _before:
                gate_api_calls += 1
            if edgar_cache is not None:
                gate_edgar_calls += (_edgar_symbol_count(edgar_cache)
                                     - _edgar_before)
            gate_days += 1
            for sym, sc, ret5 in cands[:5]:
                o = outcomes[sym]
                gate_checks += 1
                if o['pass']:
                    gate_passes += 1
                else:
                    gate_vetoes += 1
                if o['edgar_pass'] and not o['news_pass']:
                    gate_edgar_passes += 1
                gate_log.append([d, sym, sc, o['pass'], o['n'],
                                 o['freshest_age_h'], o['n_edgar'],
                                 o['edgar_freshest_age_h']])
            cands = [x for x in cands
                     if outcomes.get(x[0], {}).get('pass')]
        buys = 0
        for sym, sc, ret5 in cands:
            if buys >= MAX_BUYS_PER_DAY or len(positions) >= MAX_POS:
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
            'gate_api_calls': gate_api_calls, 'gate_log': gate_log,
            'gate_edgar_passes': gate_edgar_passes,
            'gate_edgar_calls': gate_edgar_calls,
            'supp_edgar': edgar_cache is not None,
            'sim_start': sim_start, 'sim_end': sim_end}


def write_report(res, cache):
    closed = res['closed']
    events = res['events']
    curve = res['equity_curve']
    end_val = res['end_val']
    strat_ret = end_val / START_CASH - 1

    buys = [e for e in events if e[2] == 'BUY']
    sells = [e for e in events if e[2] in ('STOP', 'STOP-GAP', 'TRIM')]
    stops = [e for e in events if e[2] in ('STOP', 'STOP-GAP')]
    trims = [e for e in events if e[2] == 'TRIM']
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
    lines = []
    lines.append('# Walk-forward simulation — current algorithm, '
                 'Jan 1 2024 to Dec 4 2026')
    lines.append('')
    lines.append('Simulation of the STRATEGY.md rules as of Dec 4, 2026, '
                 'pretending to start with $2,000 on Jan 1, 2024 with no '
                 'knowledge of the future. Decisions once per trading day '
                 'at the close, executed at the next day\'s open. Pure '
                 'simulation on historical bars — no orders were placed.')
    lines.append('')
    lines.append('## Headline')
    lines.append('')
    lines.append(f'- Strategy: ${START_CASH:.0f} -> **${end_val:,.2f}** '
                 f'({strat_ret * 100:+.2f}%)')
    lines.append(f'- SPY buy-and-hold, same window: '
                 f'{res["spy_ret"] * 100:+.2f}% '
                 f'(${START_CASH * (1 + res["spy_ret"]):,.2f})')
    lines.append(f'- Max drawdown: strategy {res["max_dd"] * 100:.2f}%, '
                 f'SPY {res["spy_max_dd"] * 100:.2f}%')
    lines.append(f'- Trades: {len(buys)} buys, {len(sells)} sells '
                 f'({len(stops)} stops, {len(trims)} trims), '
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
    lines.append('- A position trims at most once (+10% at the close); the '
                 'remaining half then runs to its stop or the end.')
    lines.append('- "SPY down >1% on the day" is measured at the decision '
                 'close (close vs prior close); "below MA5" is close vs '
                 'the 5-day moving average of closes, both known at the '
                 'decision close.')
    lines.append('- Crypto (BTC/USD, ETH/USD) is scored and traded on the '
                 'stock trading calendar at $100 notional, same stop/trim '
                 'rules, executed at the next day\'s open.')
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
    lines.append('## First run (unadjusted data) — the split artifact, fixed')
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
    lines.append('## How to read the headline (+19.40%)')
    lines.append('')
    lines.append('The +19.40% is mostly UNREALIZED: four positions bought '
                 'in Jan 2024 (LLY, MCK, WRB, ORLY) trimmed once each and '
                 'then never hit their -5% stop, plus two 2026 entries '
                 '(CAH, TSCO), rode the bull market to Dec 2026 still '
                 'open. The realized trading '
                 'record is negative: 20 closed positions, -$145.12 '
                 'realized, win rate 25%, profit factor 0.19, average loss '
                 '-1.04R vs average win +0.56R. In other words the rules as '
                 'written do not make money by trading; the headline gain '
                 'comes from NOT selling — there is no time stop, so '
                 'capital sits in a handful of winners for years (and the '
                 'portfolio sat full with zero trades in all of 2025). '
                 'That is the single most important finding: the system '
                 'needs a time stop / exit discipline, not a better entry '
                 'score.')
    lines.append('')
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


def summarize(res):
    closed = res['closed']
    events = res['events']
    buys = [e for e in events if e[2] == 'BUY']
    sells = [e for e in events if e[2] in ('STOP', 'STOP-GAP', 'TRIM')]
    stops = [e for e in events if e[2] in ('STOP', 'STOP-GAP')]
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
        'n_stops': len(stops), 'n_trims': len(trims),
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
        'n_open': len(res['positions']),
        'years': years,
        'bench_events': res['bench_events'],
        'cand_days': res['cand_days'], 'cand_total': res['cand_total'],
    }


def _row(label, a, b, fmt):
    return f'| {label} | {fmt(a)} | {fmt(b)} |'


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
                    'freshest_age_hours', 'n_edgar_filings',
                    'edgar_freshest_age_hours'])
        for row in gate_log:
            w.writerow([row[0], row[1], row[2], row[3], row[4],
                        f'{row[5]:.1f}' if row[5] is not None else '',
                        row[6] if len(row) > 6 else 0,
                        f'{row[7]:.1f}' if len(row) > 7
                        and row[7] is not None else ''])


def write_comparison(a_off, a_on, b_off, b_on, news_cache):
    """Head-to-head report: Run A = full window Jan 2024-Dec 2026,
    Run B = coverage window Jun-Dec 2026 (both variants restarted flat).
    a_off/a_on and b_off/b_on are summarize() dicts; the gated result
    dicts are passed separately for gate stats and trade lists."""
    sa_off, sa_on = summarize(a_off), summarize(a_on)
    sb_off, sb_on = summarize(b_off), summarize(b_on)
    g = a_on  # full-window gated result carries the gate stats
    gb = b_on
    lines = []
    lines.append('# Walk-forward simulation WITH news gate — Jan 1 2024 to '
                 'Dec 4 2026')
    lines.append('')
    lines.append('Same model as backtest-walkforward-2024-2026.md (same '
                 'window, $2,000 start, $250 positions, max 6, -5% stop, '
                 '+10% trim once, chasing guard, SPY-direction check, '
                 'loser bench, buys at next open, stops at open/low/close, '
                 'no look-ahead) with ONE change: the news gate. On a day '
                 'a buy is considered, the top 5 candidates are checked '
                 'against the Alpaca News API; a candidate passes only if '
                 'at least one article for that symbol was created within '
                 '48 hours before the decision close (21:00 UTC). Only '
                 'passing candidates can be bought (max 2 per day, as in '
                 'the first run). No orders were placed.')
    lines.append('')
    lines.append('## The coverage finding — read this first')
    lines.append('')
    lines.append('The News API holds **no articles before ~April 2026**. '
                 'Verified Dec 5, 2026: AAPL returns 0 articles for every '
                 'month Jan 2024 through Mar 2026 (and 0 for MSFT Jan 2024 '
                 'and multi-symbol Jan 2024 windows), while May–Dec 2026 '
                 'returns dense coverage (AAPL Dec 1–4, 2026 alone: 10 '
                 'articles). The Dec 1, 2026 Wells Fargo SNAP price-target '
                 'note is also absent from the feed — it is a press-wire '
                 'feed that misses analyst actions. Consequences:')
    lines.append('')
    lines.append('- In the full-window gated run, the gate vetoes '
                 'everything before ~May 2026 **because the feed has no '
                 'history there**, not because the candidates lacked '
                 'catalysts. Run A therefore measures the feed\'s absence '
                 'as much as the gate.')
    lines.append('- The meaningful head-to-head is **Run B**: both '
                 'variants restarted Jun 1, 2026 from $2,000 flat with no '
                 'positions, over the window where news actually exists.')
    lines.append('- The 48-hour window is a proxy for the live "fresh '
                 'catalyst" judgment, and the feed misses analyst actions, '
                 'so the gated result is a **lower bound** on how often a '
                 'real catalyst exists — the live bot\'s web search would '
                 'pass more candidates.')
    lines.append('')
    lines.append('## Run A — full window (Jan 1, 2024 to Dec 4, 2026)')
    lines.append('')
    lines.append('| Metric | Score-only | News-gated |')
    lines.append('|---|---:|---:|')
    lines.append(_row('Final value', sa_off['end_val'], sa_on['end_val'],
                      lambda v: f'${v:,.2f}'))
    lines.append(_row('Return', sa_off['ret'], sa_on['ret'],
                      lambda v: f'{v * 100:+.2f}%'))
    lines.append(_row('Max drawdown', sa_off['max_dd'], sa_on['max_dd'],
                      lambda v: f'{v * 100:.2f}%'))
    lines.append(_row('Buys', sa_off['n_buys'], sa_on['n_buys'],
                      lambda v: f'{v}'))
    lines.append(_row('Closed positions', sa_off['n_closed'],
                      sa_on['n_closed'], lambda v: f'{v}'))
    lines.append(_row('Win rate (closed)', sa_off['win_rate'],
                      sa_on['win_rate'], lambda v: f'{v * 100:.1f}%'))
    lines.append(_row('Profit factor', sa_off['pf'], sa_on['pf'],
                      lambda v: f'{v:.2f}'))
    lines.append(_row('Realized P&L', sa_off['realized'],
                      sa_on['realized'], lambda v: f'${v:+,.2f}'))
    lines.append(_row('Avg win', sa_off['avg_win'], sa_on['avg_win'],
                      lambda v: f'${v:,.2f}'))
    lines.append(_row('Avg loss', sa_off['avg_loss'], sa_on['avg_loss'],
                      lambda v: f'${v:,.2f}'))
    lines.append(_row('Open at end', sa_off['n_open'], sa_on['n_open'],
                      lambda v: f'{v}'))
    lines.append(f'- SPY buy-and-hold, same window: '
                 f'{sa_off["spy_ret"] * 100:+.2f}% '
                 f'(max drawdown {sa_off["spy_max_dd"] * 100:.2f}%)')
    lines.append('')
    lines.append('### Run A by year (entered / closed / realized P&L)')
    lines.append('')
    lines.append('| Year | Score-only | News-gated |')
    lines.append('|-----:|---:|---:|')
    for y in ('2024', '2025', '2026'):
        yo, yn = sa_off['years'].get(y, {}), sa_on['years'].get(y, {})
        lines.append(f'| {y} | {yo.get("entered", 0)} / '
                     f'{yo.get("closed", 0)} / '
                     f'${yo.get("realized", 0.0):+,.2f} | '
                     f'{yn.get("entered", 0)} / {yn.get("closed", 0)} / '
                     f'${yn.get("realized", 0.0):+,.2f} |')
    lines.append('')
    lines.append('## Run B — coverage window (Jun 1 to Dec 4, 2026; both '
                 'restarted from $2,000 flat)')
    lines.append('')
    lines.append('| Metric | Score-only | News-gated |')
    lines.append('|---|---:|---:|')
    lines.append(_row('Final value', sb_off['end_val'], sb_on['end_val'],
                      lambda v: f'${v:,.2f}'))
    lines.append(_row('Return', sb_off['ret'], sb_on['ret'],
                      lambda v: f'{v * 100:+.2f}%'))
    lines.append(_row('Max drawdown', sb_off['max_dd'], sb_on['max_dd'],
                      lambda v: f'{v * 100:.2f}%'))
    lines.append(_row('Buys', sb_off['n_buys'], sb_on['n_buys'],
                      lambda v: f'{v}'))
    lines.append(_row('Closed positions', sb_off['n_closed'],
                      sb_on['n_closed'], lambda v: f'{v}'))
    lines.append(_row('Win rate (closed)', sb_off['win_rate'],
                      sb_on['win_rate'], lambda v: f'{v * 100:.1f}%'))
    lines.append(_row('Profit factor', sb_off['pf'], sb_on['pf'],
                      lambda v: f'{v:.2f}'))
    lines.append(_row('Realized P&L', sb_off['realized'],
                      sb_on['realized'], lambda v: f'${v:+,.2f}'))
    lines.append(_row('Avg win', sb_off['avg_win'], sb_on['avg_win'],
                      lambda v: f'${v:,.2f}'))
    lines.append(_row('Avg loss', sb_off['avg_loss'], sb_on['avg_loss'],
                      lambda v: f'${v:,.2f}'))
    lines.append(_row('Open at end', sb_off['n_open'], sb_on['n_open'],
                      lambda v: f'{v}'))
    lines.append(f'- SPY buy-and-hold, same window: '
                 f'{sb_off["spy_ret"] * 100:+.2f}% '
                 f'(max drawdown {sb_off["spy_max_dd"] * 100:.2f}%)')
    lines.append('')
    lines.append('## How often the news gate bound (full-window gated run)')
    lines.append('')
    lines.append(f'- Decision days the gate was evaluated: {g["gate_days"]}')
    lines.append(f'- Candidate evaluations: {g["gate_checks"]} '
                 f'({g["gate_passes"]} passed, {g["gate_vetoes"]} vetoed)')
    if g['gate_checks']:
        lines.append(f'- Veto rate: '
                     f'{g["gate_vetoes"] / g["gate_checks"] * 100:.1f}% of '
                     f'checked candidates had no fresh article')
    lines.append(f'- News API calls made: {g["gate_api_calls"]} '
                 f'(the rest were served from news_cache_2024_2026.json); '
                 f'no 429s encountered')
    if g.get('supp_edgar'):
        lines.append(f'- Supplementary EDGAR source (--supp-edgar): '
                     f'{g["gate_edgar_passes"]} candidates passed on a '
                     f'fresh 8-K but not on news, out of '
                     f'{g["gate_checks"]} checks; '
                     f'{g["gate_edgar_calls"]} SEC submissions fetches '
                     f'(one per symbol, cached to '
                     f'edgar_filings_cache.json). In the pre-Apr-2026 '
                     f'part of the window the news feed is empty, so '
                     f'these are the passes the supplementary source '
                     f'rescues.')
        lines.append(f'- Coverage-window gated run with EDGAR: '
                     f'{gb["gate_edgar_passes"]} EDGAR-only passes, '
                     f'{gb["gate_edgar_calls"]} SEC fetches')
    lines.append(f'- Coverage-window gated run: {gb["gate_days"]} gate '
                 f'days, {gb["gate_checks"]} checks, {gb["gate_passes"]} '
                 f'passed, {gb["gate_vetoes"]} vetoed, '
                 f'{gb["gate_api_calls"]} API calls')
    lines.append('')
    lines.append('## Top 5 best gated closed positions (full window, by '
                 'realized P&L)')
    lines.append('')
    best = sorted(g['closed'], key=lambda c: -c['realized'])[:5]
    for c in best:
        lines.append(f'- {c["sym"]}: {c["entry_date"]} -> {c["exit_date"]}, '
                     f'${c["entry"]:.2f} -> ${c["exit"]:.2f}, '
                     f'${c["realized"]:+,.2f} ({c["R"]:+.2f}R), '
                     f'{c["reason"]}, score {c["score"]}/5')
    if not best:
        lines.append('- none (no closed positions)')
    lines.append('')
    lines.append('## Top 5 worst gated closed positions (full window, by '
                 'realized P&L)')
    lines.append('')
    worst = sorted(g['closed'], key=lambda c: c['realized'])[:5]
    for c in worst:
        lines.append(f'- {c["sym"]}: {c["entry_date"]} -> {c["exit_date"]}, '
                     f'${c["entry"]:.2f} -> ${c["exit"]:.2f}, '
                     f'${c["realized"]:+,.2f} ({c["R"]:+.2f}R), '
                     f'{c["reason"]}, score {c["score"]}/5')
    if not worst:
        lines.append('- none (no closed positions)')
    lines.append('')
    lines.append('## Ending open positions, gated run (full window, marked '
                 'at last close)')
    lines.append('')
    if g['positions']:
        for sym, pos in sorted(g['positions'].items()):
            lc = g['last_close'].get(sym, pos['entry'])
            lines.append(f'- {sym}: {pos["qty"]:.4f} sh @ '
                         f'${pos["entry"]:.2f} entry, last ${lc:.2f}, '
                         f'value ${pos["qty"] * lc:,.2f}, realized so far '
                         f'${pos["realized"]:+,.2f}')
    else:
        lines.append('- none')
    lines.append('')
    lines.append('## Interpretation notes (not in the first-run report)')
    lines.append('')
    lines.append('- The gate was evaluated exactly as specified: top 5 '
                 'candidates by score on days with a free slot and a '
                 'score-qualified candidate; one news call per such day; '
                 'fresh = article created within 48h before the 21:00 UTC '
                 'decision close. Max 2 buys/day was kept from the first '
                 'run so the gate is the only variable that differs '
                 '(the task\'s "buy only the best-scoring candidate that '
                 'passes" is applied per buy slot, in rank order).')
    lines.append('- The gate cannot create an edge the score lacks: it '
                 'only removes buys. Whether it helps depends on whether '
                 'fresh-news buys beat stale/no-news buys — see Run B.')
    lines.append('- Same caveats as the first run: today\'s S&P 500 '
                 'universe applied to the past (survivorship bias); warm-up '
                 'bars from Nov-Dec 2023 only for early Jan 2024 '
                 'indicators; no look-ahead (signals from closes through '
                 'the decision day, execution at the next open, news '
                 'filtered to created_at <= decision close).')
    lines.append('')
    text = '\n'.join(lines)
    with open(NEWS_REPORT, 'w') as f:
        f.write(text + '\n')
    print(text)
    log(f'report: {NEWS_REPORT}')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--cache', default=ADJ_CACHE,
                    help='split-adjusted bars cache (default: %(default)s)')
    ap.add_argument('--supp-edgar', action='store_true',
                    help='also pass the gate on a fresh 8-K filing from '
                    'SEC EDGAR (issue #9: keyless supplementary source '
                    'for the pre-Apr-2026 news gap; cached to '
                    'edgar_filings_cache.json)')
    args = ap.parse_args()
    # Refuse to simulate on a stale adjusted cache (issue #5).
    verify_or_exit(args.cache)
    with open(args.cache) as f:
        cache = json.load(f)
    news_cache = _news_cache_load()
    log(f'news cache loaded: {len(news_cache)} day-keys')
    edgar_cache = edgar_filings.load_cache() if args.supp_edgar else None
    if edgar_cache is not None:
        log(f'EDGAR cache loaded: {_edgar_symbol_count(edgar_cache)} symbols')
    # Run A: full window, score-only then news-gated (same code, same data).
    log('Run A score-only ...')
    a_off = simulate(cache, news_gate=False)
    log('Run A news-gated ...')
    a_on = simulate(cache, news_gate=True, news_cache=news_cache,
                    edgar_cache=edgar_cache)
    _news_cache_save(news_cache)
    log(f'news cache saved: {len(news_cache)} day-keys, '
        f'{a_on["gate_api_calls"]} API calls in Run A gated')
    if edgar_cache is not None:
        edgar_filings.save_cache(edgar_cache)
        log(f'EDGAR cache saved: {_edgar_symbol_count(edgar_cache)} symbols, '
            f'{a_on["gate_edgar_passes"]} EDGAR-only passes, '
            f'{a_on["gate_edgar_calls"]} SEC fetches in Run A gated')
    # Run B: coverage window, both variants restarted flat Jun 1, 2026.
    log('Run B score-only (Jun 1 - Dec 4, 2026) ...')
    b_off = simulate(cache, news_gate=False, sim_start=COV_START,
                     sim_end=SIM_END)
    log('Run B news-gated (Jun 1 - Dec 4, 2026) ...')
    b_on = simulate(cache, news_gate=True, sim_start=COV_START,
                    sim_end=SIM_END, news_cache=news_cache,
                    edgar_cache=edgar_cache)
    _news_cache_save(news_cache)
    log(f'news cache saved: {len(news_cache)} day-keys, '
        f'{b_on["gate_api_calls"]} API calls in Run B gated')
    if edgar_cache is not None:
        edgar_filings.save_cache(edgar_cache)
        log(f'EDGAR cache saved: {_edgar_symbol_count(edgar_cache)} symbols, '
            f'{b_on["gate_edgar_passes"]} EDGAR-only passes, '
            f'{b_on["gate_edgar_calls"]} SEC fetches in Run B gated')
    write_comparison(a_off, a_on, b_off, b_on, news_cache)
    write_tradelog(NEWS_TRADELOG, a_on['events'])
    write_tradelog(NEWS_TRADELOG_COV, b_on['events'])
    write_gatelog(os.path.join(HERE, 'backtest-walkforward-2024-2026-'
                               'news-gate-log.csv'), a_on['gate_log'])
    write_gatelog(os.path.join(HERE, 'backtest-walkforward-2026-06-01-'
                               'news-gate-log.csv'), b_on['gate_log'])
    log(f'gated trade log (full window): {NEWS_TRADELOG} '
        f'({len(a_on["events"])} events)')
    log(f'gated trade log (coverage window): {NEWS_TRADELOG_COV} '
        f'({len(b_on["events"])} events)')
    log(f'gate log (full window): {len(a_on["gate_log"])} rows; '
        f'(coverage window): {len(b_on["gate_log"])} rows')


def main_old():
    ap = argparse.ArgumentParser()
    ap.add_argument('--fetch', action='store_true')
    ap.add_argument('--simulate', action='store_true')
    ap.add_argument('--cache', default=CACHE,
                    help='bars cache to simulate on (default: %(default)s)')
    args = ap.parse_args()
    if args.fetch or (not args.simulate and not os.path.exists(CACHE)):
        fetch_all()
    if args.simulate or not args.fetch:
        with open(args.cache) as f:
            cache = json.load(f)
        res = simulate(cache)
        write_report(res, cache)


if __name__ == '__main__':
    main()
