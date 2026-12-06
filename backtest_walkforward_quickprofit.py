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
                    'freshest_age_hours'])
        for row in gate_log:
            w.writerow([row[0], row[1], row[2], row[3], row[4],
                        f'{row[5]:.1f}' if row[5] is not None else ''])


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


def write_qp_report(summaries, results, base_stats):
    """Head-to-head report for the quick-profit variants."""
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
    lines.append(f'- V2 peak simultaneous positions: '
                 f'{max_open_positions(results["V2"]["events"])} '
                 f'(cash-bound, not cap-bound); V1 peak: '
                 f'{max_open_positions(results["V1"]["events"])}; '
                 f'S2 peak: '
                 f'{max_open_positions(results["S2"]["events"])}.')
    lines.append('')
    lines.append('## How to read it')
    lines.append('')
    lines.append('The profit rule changes the payoff shape, not just the '
                 'win rate. A profit exit triggers on the CLOSE, so a '
                 'name that gaps from below +5% to well above it in one '
                 'day banks the whole move: the average winning trade in '
                 'the variants is +1.52R to +1.55R at the +5% target '
                 '(V1\'s best was IT, +5.01R in four days on an earnings '
                 'gap), while the average loss is only -1.03R to -1.09R '
                 '(stops mostly cap at -1.00R; gaps through the stop are '
                 'the exception). So the breakeven win rate at +5% is '
                 'about 41%, not 50% — S1 sits almost exactly on it '
                 '(40.4% win rate, profit factor 1.00). At +3% the '
                 'average win is +1.08R to +1.16R against a -1.06R to '
                 '-1.09R loss, so breakeven is about 50% — V3/S3 clear '
                 'it (56.7% / 51.5%).')
    lines.append('')
    lines.append('The direction is unambiguous on this window: all six '
                 'variants beat both baselines. The clean comparison is '
                 'the ungated one (S1/S2/S3 vs score-only Run B, -10.73%): '
                 'the profit rule alone is worth roughly +11 to +15 '
                 'points, turning a losing system roughly breakeven to '
                 'mildly positive — still roughly in line with SPY '
                 '(-3.61%), not ahead of it. The gated variants look '
                 'better still (+6.2% to +7.3%), but that gap over the '
                 'ungated runs CANNOT be attributed to the news gate: '
                 'the gated runs were forced by cache gaps to trade a '
                 'much smaller subset (62–64 buys vs 120–145 ungated), '
                 'and a smaller, cache-determined subset can look better '
                 'by luck of the draw. In Run B the fully-cached gate '
                 'was worth about +2.8 points; the extra ~3 points here '
                 'is as likely the cache subset as the gate.')
    lines.append('')
    lines.append('The question this test answers is the DIRECTION (does '
                 'taking profit sooner help at all on this window), not '
                 'the optimal percentage — see the caveats.')
    lines.append('')
    lines.append('## News-gate coverage — the gated variants are '
                 'cache-limited')
    lines.append('')
    lines.append('The gate was answered ONLY from the precomputed table '
                 'built from news_cache_2024_2026.json. **No new news API '
                 'calls were made.** The cache holds only 39 distinct '
                 'query dates in Jun–Dec 2026, because the previous gated '
                 'runs only evaluated the gate on days they had a free '
                 'slot. The quick-profit variants free slots much faster '
                 '(every winner exits at +5%), so they ask the gate on '
                 'many days the cache never queried. A (date, symbol) the '
                 'cache never queried is UNKNOWN and was treated as a '
                 'veto.')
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
    lines.append('Consequence: the gated variant numbers are honest '
                 'lower bounds on buying activity — the true gated system '
                 'would have bought more often than these runs show, '
                 'because some vetoes are cache gaps, not missing news. '
                 'The ungated S1/S2/S3 runs are the clean read on the '
                 'profit rule itself (they depend only on cached bars). '
                 'If the gated and ungated variants agree on direction, '
                 'the conclusion is robust; if they disagree, the gate '
                 'coverage is the suspect, not the profit rule.')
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
    lines.append(f'- Reached +5% on a close during holding: '
                 f'{base_stats["p5_closed_reached"]} of '
                 f'{base_stats["n_closed"]} closed positions; of those, '
                 f'{base_stats["p5_closed_reached_then_stopped"]} later '
                 f'stopped out — they had a profit and gave it back.')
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
    lines.append('- **Gated variants are cache-limited** (see the '
                 'coverage section): unknown gate checks were vetoed, so '
                 'V1/V2/V3 bought less than the true gated system would. '
                 'The ungated S-runs are the clean comparison for the '
                 'profit rule.')
    lines.append('- **No time stop, no other change.** The variants keep '
                 'the no-time-stop behaviour of the baselines, so '
                 'positions that never reach +5% or -5% still sit. V2 '
                 'removes the position cap (as the live bot now does); '
                 'its practical limit is cash (buys leaving < $150 '
                 'virtual cash are refused).')
    lines.append('')
    text = '\n'.join(lines)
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
    write_qp_report(summaries, results, base_stats)
    log(f'trade logs: {len(QP_LOGS)} files; gate logs: '
        f'{len(QP_GATELOGS)} files')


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
