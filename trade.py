#!/usr/bin/env python3
"""Alpaca paper trading toolkit for the hourly trading bot.

Reads credentials from ~/TOOLS.md at runtime (user-placed). Keys are never
printed, logged, or written anywhere else. Paper only: the endpoint in
TOOLS.md must be paper-api.alpaca.markets or the script refuses to run.

Virtual budget: the paper account holds $100k, but the strategy operates on
a self-imposed $2,000 budget tracked in state.json. Every filled order
updates the virtual book; orders that would exceed virtual cash are refused.

CLI:
  python3 trade.py account
  python3 trade.py clock
  python3 trade.py positions
  python3 trade.py state
  python3 trade.py bars SYMBOL [DAYS]
  python3 trade.py buy SYMBOL --qty N | --notional D [--limit P]
  python3 trade.py sell SYMBOL --qty N | --notional D [--limit P]
  python3 trade.py cancel ORDER_ID
  python3 trade.py order ORDER_ID
  python3 trade.py buy-shell SYMBOL   (D1 shell buy, rules enforced)
  python3 trade.py exits [--execute]  (D1 exit check; --execute sells)
"""
import argparse
import datetime
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

TOOLS = os.path.expanduser('~/TOOLS.md')
STATE = os.path.expanduser('~/workspace/alpaca/state.json')
PAPER_HOST = 'paper-api.alpaca.markets'
DATA_HOST = 'https://data.alpaca.markets'
BANNED = {'TSLA', 'NVDA'}  # Ben: share price too high / never trade
MAX_BUYS_PER_DAY = 2  # D1 tested max 2 buys/day (STRATEGY.md, not per run)
RESERVE = 150.0  # virtual cash floor, $ (same as check_budget)


def creds():
    try:
        text = open(TOOLS).read()
    except OSError as e:
        raise SystemExit(f'cannot read {TOOLS}: {e}')
    key_m = re.search(r'^Key:\s*(\S+)', text, re.M)
    secret_m = re.search(r'^Secret:\s*(\S+)', text, re.M)
    endpoint_m = re.search(r'^endpoint:\s*(\S+)', text, re.M)
    if not (key_m and secret_m and endpoint_m):
        raise SystemExit(
            f'{TOOLS} must have Key: / Secret: / endpoint: lines')
    key, secret = key_m.group(1), secret_m.group(1)
    endpoint = endpoint_m.group(1).rstrip('/')
    if endpoint.endswith('/v2'):
        endpoint = endpoint[:-3]
    host = urllib.parse.urlparse(endpoint).hostname
    assert host == PAPER_HOST, f'not a paper endpoint: {host}'
    return key, secret, endpoint


def _req(url, key, secret, method='GET', body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        'APCA-API-KEY-ID': key, 'APCA-API-SECRET-KEY': secret,
        'Content-Type': 'application/json',
    })
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as e:
        detail = e.read().decode()[:500]
        raise SystemExit(f'API {method} {url} -> {e.code}: {detail}')


def api(path, method='GET', body=None):
    key, secret, endpoint = creds()
    return _req(endpoint + path, key, secret, method, body)


def data_api(path):
    key, secret, _ = creds()
    return _req(DATA_HOST + path, key, secret)


def load_state():
    with open(STATE) as f:
        return json.load(f)


def save_state(state):
    tmp = STATE + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(state, f, indent=2)
    os.replace(tmp, STATE)


def bars(symbol, days=6):
    """Daily bars, most recent last. Crypto symbols use the crypto endpoint.

    Both endpoints need an explicit start date or they return nothing (or
    only the current in-progress bar) on the free data plan.
    """
    import datetime
    start = (datetime.datetime.now(datetime.timezone.utc)
             - datetime.timedelta(days=40)).strftime('%Y-%m-%dT00:00:00Z')
    if '/' in symbol:
        # Crypto trades every calendar day, so a 40-day window holds ~41
        # daily bars. The API returns bars oldest-first and `limit` caps
        # the total, so limit=30 used to return the 30 OLDEST bars and
        # the newest bar was ~10 days old (Dec 5, 2026 review). limit=100
        # covers the whole window.
        path = (f'/v1beta3/crypto/us/bars?symbols='
                f'{urllib.parse.quote(symbol)}'
                f'&timeframe=1Day&limit=100&start={start}')
        data = data_api(path)
        return data.get('bars', {}).get(symbol, [])[-days:]
    path = (f'/v2/stocks/bars?symbols={symbol}&timeframe=1Day'
            f'&limit=30&start={start}&adjustment=split')
    # adjustment=split (added Dec 4, 2026 — walk-forward sim found the live
    # bot reads RAW bars: a stock split looks like a -90% gap to the stop
    # check. Split-adjusted bars match what the broker shows for a held
    # position. Crypto has no splits and its endpoint takes no adjustment.
    data = data_api(path)
    return data.get('bars', {}).get(symbol, [])[-days:]


def snapshots(symbols):
    syms = ','.join(symbols)
    if any('/' in s for s in symbols):
        raise SystemExit('snapshots: use one asset class at a time')
    return data_api('/v2/stocks/snapshots?symbols=' + urllib.parse.quote(syms))


def _fetch_order(oid):
    return api(f'/v2/orders/{oid}')


def _cancel_quietly(oid):
    """Cancel an order, ignoring errors (e.g. it filled in the meantime)."""
    try:
        api(f'/v2/orders/{oid}', 'DELETE')
    except SystemExit:
        pass  # already filled / gone — the caller re-fetches the truth


def _wait_fill(oid, polls=15, interval=2):
    """Poll until the order reaches a terminal status, or time runs out."""
    order = _fetch_order(oid)
    for _ in range(polls):
        if order['status'] in ('filled', 'canceled', 'expired',
                               'rejected'):
            return order
        time.sleep(interval)
        order = _fetch_order(oid)
    return order


def _utc_today():
    """Today's UTC date (ISO) — the date basis of Alpaca daily bars.

    Separated so tests can stub it; crypto fills record this as
    entry_date (issue #4).
    """
    import datetime
    return datetime.datetime.now(datetime.timezone.utc).date().isoformat()


def _book_fill(state, symbol, side, filled_qty, filled_avg, shell=None):
    """Book a fill (full or partial) in the virtual book. `shell` is an
    optional dict of D1 position fields (entry_date, stop, hold_days,
    kind, score) recorded on a buy-shell fill. A crypto buy
    (shell=None, '/' symbol) records the same entry fields the shell
    does — entry_date (UTC date of the fill), entry and the fixed -5%
    stop — so evaluate_exits can apply the entry-day guard to crypto
    (issue #4)."""
    cost = filled_qty * filled_avg
    pos = state['positions'].get(symbol, {'qty': 0.0, 'avg_cost': 0.0})
    if side == 'buy':
        new_qty = pos['qty'] + filled_qty
        pos['avg_cost'] = ((pos['qty'] * pos['avg_cost'] + cost) / new_qty
                           if new_qty else 0.0)
        pos['qty'] = new_qty
        if shell is not None:
            # A new shell position replaces any legacy record for the
            # symbol (buy-shell refuses to add to a holding, so the
            # stored fields always describe this one entry).
            pos.update(shell)
            pos['entry'] = filled_avg
        elif '/' in symbol:
            # Crypto buys go through plain `buy`, not buy-shell, so
            # record the entry fields here at fill time. entry_date is
            # set only on the first buy: adding to a holding keeps the
            # original entry day (the guard is about the first entry).
            # entry/stop track the blended avg_cost, matching what
            # evaluate_exits fell back to before this change.
            if 'entry_date' not in pos:
                pos['entry_date'] = _utc_today()
            pos['entry'] = pos['avg_cost']
            pos['stop'] = pos['avg_cost'] * 0.95
            pos['kind'] = 'crypto'
        state['cash'] -= cost
    else:
        pos['qty'] -= filled_qty
        state['cash'] += cost
    if pos['qty'] <= 0.0001:
        state['positions'].pop(symbol, None)
    else:
        state['positions'][symbol] = pos
    return cost


def place_order(symbol, side, qty=None, notional=None, limit_price=None,
                tif='day', shell=None):
    if qty is not None and qty <= 0:
        raise SystemExit('qty must be > 0')
    if notional is not None and notional <= 0:
        raise SystemExit('notional must be > 0')
    body = {'symbol': symbol, 'side': side, 'type': 'limit' if limit_price
            else 'market', 'time_in_force': tif}
    if qty is not None:
        body['qty'] = qty
    if notional is not None:
        body['notional'] = notional
    if limit_price is not None:
        body['limit_price'] = limit_price
    order = api('/v2/orders', 'POST', body)
    oid = order['id']
    # Wait for a fill. If it is still open, cancel — but only after
    # re-checking the status, and never let the cancel itself crash the
    # booking: a fill that lands after the last poll must still be
    # recorded (Dec 5, 2026 review, B2/B3).
    order = _wait_fill(oid)
    if order['status'] not in ('filled', 'canceled', 'expired',
                               'rejected'):
        _cancel_quietly(oid)
        order = _fetch_order(oid)
    filled_qty = float(order.get('filled_qty') or 0)
    if filled_qty <= 0:
        return {'id': oid, 'status': order['status'], 'filled_qty': 0}
    filled_avg = float(order['filled_avg_price'])
    state = load_state()
    cost = filled_qty * filled_avg
    if side == 'buy' and cost > state['cash'] + 0.01:
        # Should not happen (checked before submit); unwind by selling.
        # Wait for the unwind fill and verify it — if it cannot be
        # placed or filled (e.g. market closed), record the position in
        # the virtual book instead of pretending the buy never happened
        # (Dec 5, 2026 review, B4). Paper and state must never diverge
        # silently.
        try:
            unwind = api('/v2/orders', 'POST',
                         {'symbol': symbol, 'side': 'sell',
                          'qty': filled_qty, 'type': 'market',
                          'time_in_force': 'day'})
            unwind = _wait_fill(unwind['id'])
            if unwind['status'] == 'filled':
                return {'id': oid, 'status': 'over_budget_unwound',
                        'filled_qty': filled_qty}
        except SystemExit:
            pass
        _book_fill(state, symbol, side, filled_qty, filled_avg, shell)
        save_state(state)
        return {'id': oid, 'status': 'over_budget_unwind_failed_recorded',
                'filled_qty': filled_qty,
                'filled_avg_price': filled_avg,
                'virtual_cash': state['cash']}
    _book_fill(state, symbol, side, filled_qty, filled_avg, shell)
    save_state(state)
    status = 'filled' if order['status'] == 'filled' else 'partially_filled'
    return {'id': oid, 'status': status, 'filled_qty': filled_qty,
            'filled_avg_price': filled_avg, 'virtual_cash': state['cash']}


def check_budget(symbol, side, qty=None, notional=None):
    """Refuse orders that would breach the $2,000 virtual budget, trade a
    banned symbol, or break the crypto size rules."""
    if side == 'buy' and symbol in BANNED:
        raise SystemExit(f'{symbol} is banned — never trade it')
    state = load_state()
    if side == 'sell':
        return
    if '/' in symbol:
        # Crypto is fractional and sized by notional only; snapshots()
        # refuses '/' symbols, and the fixed crypto rules are $50-$200.
        if qty is not None:
            raise SystemExit('crypto orders must use --notional, not --qty')
        if notional is not None and not (50 <= notional <= 200):
            raise SystemExit(
                f'crypto notional ${notional:.2f} outside $50-$200')
    if notional is not None:
        cost = notional
    else:
        try:
            snap = snapshots([symbol])
            price = snap[symbol]['latestTrade']['p']
        except (KeyError, TypeError):
            raise SystemExit(
                f'no live price for {symbol} — halted or unknown?')
        cost = qty * price
    if cost > state['cash'] - RESERVE:
        raise SystemExit(
            f'over virtual budget: cost ${cost:.2f} vs virtual cash '
            f'${state["cash"]:.2f} (keep ${RESERVE:.0f} reserve)')


def record_atr_stop(symbol, date):
    """Record an ATR-stop exit for the loser bench (2 ATR stops in one
    calendar week benches the symbol until next Monday). The sim benches
    on ATR-stop exits only — time-stop exits do not bench."""
    import datetime
    state = load_state()
    bench = state.setdefault('bench', {})
    dt = datetime.date.fromisoformat(date)
    y, w, _ = dt.isocalendar()
    week = f'{y}-W{w:02d}'
    rec = bench.get(symbol)
    if rec is None or rec.get('week') != week:
        rec = {'week': week, 'stops': 0, 'until': None}
    rec['stops'] += 1
    if rec['stops'] == 2:
        nxt = dt + datetime.timedelta(days=(7 - dt.weekday()))
        rec['until'] = nxt.isoformat()
    bench[symbol] = rec
    save_state(state)
    return rec


def buy_shell(symbol, now=None):
    """Buy one D1 shell position, enforcing the tested rules in code.

    Refuses: banned symbols, crypto (fixed rules, not the shell), symbols
    already held (one position per symbol — D1 never tested adding),
    sized notional over $300 (SKIP, never shrink) or under $100, a
    benched symbol, a third buy today (max 2 buys/day), and over-budget
    buys. On a fill, records the D1 position fields in state.json:
    entry, entry_date, stop (fixed at entry), hold_days, kind, score.
    (No Chandelier is recorded — issue #30 adopted V-A, which removed
    the Chandelier exit from the live shell.) The recorded score is the
    screen's score: shell_levels scores the last 25 completed bars, the
    same window screen.py scores (issue #36), so the decision score and
    the recorded score are one number. `now` (aware UTC datetime) pins
    "today" for the in-progress test; it defaults to the current time.
    """
    from analyze import shell_levels
    if symbol in BANNED:
        raise SystemExit(f'{symbol} is banned — never trade it')
    if '/' in symbol:
        raise SystemExit('buy-shell is for stocks; crypto uses fixed rules')
    state = load_state()
    if symbol in state.get('positions', {}):
        raise SystemExit(f'{symbol} already held — no adding to holdings')
    lv = shell_levels(symbol, now=now)
    if lv is None:
        raise SystemExit(f'{symbol}: shell levels unavailable')
    if lv['notional'] > 300:
        raise SystemExit(
            f"SKIP — sized notional ${lv['notional']:.2f} above $300 cap")
    if lv['notional'] < 100:
        raise SystemExit(
            f"below $100 floor — skip (${lv['notional']:.2f} notional)")
    bench = (state.get('bench') or {}).get(symbol)
    # `until` is None after a first ATR stop (benched only on the
    # second) — .get('until', '') returns None then, and None > str
    # raises TypeError. Coerce to '' so a 1-stop symbol is not benched.
    if bench and (bench.get('until') or '') > lv['entry_date']:
        raise SystemExit(f"{symbol} is benched until {bench['until']}")
    today = lv['entry_date']
    buys_today = state.get('buys_today') or {}
    if buys_today.get('date') != today:
        buys_today = {'date': today, 'count': 0}
    if buys_today['count'] >= MAX_BUYS_PER_DAY:
        raise SystemExit(f'max {MAX_BUYS_PER_DAY} buys/day already placed')
    check_budget(symbol, 'buy', qty=lv['qty'])
    res = place_order(symbol, 'buy', qty=lv['qty'])
    if res['status'] in ('filled', 'partially_filled',
                         'over_budget_unwind_failed_recorded'):
        # Record the D1 fields from the ACTUAL fill price (the stop is
        # fixed at entry - 2*ATR14; the pre-buy estimate used last close).
        filled_avg = res['filled_avg_price']
        stop = filled_avg - 2.0 * lv['atr14']
        shell = {'entry': filled_avg, 'entry_date': today, 'stop': stop,
                 'hold_days': 0,
                 'kind': 'stock', 'score': lv.get('score')}
        st = load_state()
        pos = st['positions'].get(symbol)
        if pos is not None:
            pos.update(shell)
            st['positions'][symbol] = pos
        buys_today['count'] += 1
        st['buys_today'] = buys_today
        save_state(st)
        res['shell'] = shell
        if res['filled_qty'] * filled_avg > 300:
            res['warning'] = ('filled notional over $300 cap — fill '
                              'priced above the shell estimate')
    print(json.dumps(res, indent=2))
    return res


MARKET_CLOSE_ET_HOUR = 16  # stocks: a daily bar completes at 16:00 ET


def _bar_date(bar):
    return bar['t'][:10]


def bar_is_complete(bar, symbol, now=None):
    """Is this daily bar complete as of `now` (aware UTC datetime)?

    A stock bar dated today is in-progress until the 16:00 ET close; a
    crypto bar dated today (UTC) is in-progress until 00:00 UTC. A bar
    dated before today is complete. A bar dated after today cannot be
    today's in-progress bar, so it counts as complete (Alpaca never
    emits one — this keeps historical fixtures usable as decision bars).
    """
    if now is None:
        now = datetime.datetime.now(datetime.timezone.utc)
    d = datetime.date.fromisoformat(_bar_date(bar))
    if '/' in symbol:
        # Crypto daily bars roll at 00:00 UTC: only today's bar is
        # in-progress (a bar dated after today counts as complete, as
        # for stocks — it cannot be today's in-progress bar).
        return d != now.date()
    et = now.astimezone(ZoneInfo('America/New_York'))
    if d != et.date():
        return True
    return et.hour >= MARKET_CLOSE_ET_HOUR


def split_completed_bars(bars, symbol, now=None):
    """Split daily bars into (completed, in_progress).

    The latest bar is in-progress while its trading day is still open;
    everything before it is complete. Returns (completed_bars,
    in_progress_bar or None). Pure — no network, no state.
    """
    if not bars:
        return [], None
    if bar_is_complete(bars[-1], symbol, now):
        return list(bars), None
    return list(bars[:-1]), bars[-1]


def evaluate_exits(positions, bars_by_symbol, now=None):
    """Decide exits for every position.

    Completed-bar policy (issue #6): a partial close is never a close.
    The gap and touch checks use the latest bar — the open is final
    once the day starts, and a low that has touched the stop is a final
    fact — so a stop touched intraday still fires the same day, on the
    same days the sim would fire it. The close-dependent checks (TP5,
    TIME-21, TIME-10) and hold_days use the last COMPLETED bar. A
    close-based exit is therefore decided at the first run after the
    close and executed at the next open; the exit price booked is the
    completed close. Stocks and crypto alike; crypto has no shell, no
    time stops, no bench, and no entry-day skip (as before).

    Exit order for stocks (issue #30, V-A adoption — the Chandelier
    exit was removed): gap -> touch -> TP5 -> TIME-21 -> TIME-10,
    mirroring backtest_walkforward_combined.py's manage step with
    use_chand=False; fixed -5% stop / +5% exit for crypto. The
    entry-day guard (no management on entry_date) applies to crypto as
    well as stocks (issue #4): a crypto bought today cannot exit the
    same day on a +5% spike or a -5% stop, matching the sim, which
    skips entry-day management for all positions. hold_days counts
    completed trading days after entry_date. A stored `chand` field on
    a legacy position is ignored — the shell no longer computes or
    ratchets one.

    Returns (decisions, updates): decisions is a list of dicts
    {symbol, action, reason, exit_px, qty, date, note}; updates maps
    symbol -> {hold_days} for shell positions whose stored state
    advances this run. Pure function — no network, no state writes.
    `now` (aware UTC datetime) pins "today" for the in-progress test;
    it defaults to the current time.
    """
    decisions, updates = [], []
    for sym, pos in positions.items():
        b = bars_by_symbol.get(sym) or []
        if not b:
            decisions.append({'symbol': sym, 'action': 'HOLD',
                              'reason': None, 'exit_px': None,
                              'qty': pos.get('qty', 0.0), 'date': None,
                              'note': 'no bars — check manually'})
            continue
        completed, _live = split_completed_bars(b, sym, now)
        decision = completed[-1] if completed else None
        touch = b[-1]
        o, l = touch['o'], touch['l']
        touch_date = _bar_date(touch)
        qty = pos.get('qty', 0.0)
        if '/' in sym:
            # Crypto: fixed rules only, no shell, no time stops, no bench.
            entry = pos.get('entry') or pos.get('avg_cost')
            stop = pos.get('stop') or (entry * 0.95 if entry else None)
            if entry is None or stop is None:
                decisions.append({'symbol': sym, 'action': 'HOLD',
                                  'reason': None, 'exit_px': None,
                                  'qty': qty, 'date': touch_date,
                                  'note': 'no entry recorded — check manually'})
                continue
            entry_date = pos.get('entry_date')
            if entry_date is not None and entry_date >= touch_date:
                # Same guard as stocks: D1 never manages a position on
                # its entry day (the buy filled at about today's open),
                # and a bar older than the entry date predates the
                # position — the fill landed just after UTC midnight,
                # before the new daily bar arrived. Legacy crypto
                # positions bought before entry_date was recorded have
                # none, so they are managed as before.
                decisions.append({'symbol': sym, 'action': 'HOLD',
                                  'reason': None, 'exit_px': None,
                                  'qty': qty, 'date': touch_date,
                                  'note': 'entry day — no management'})
                continue
            if o <= stop:
                decisions.append({'symbol': sym, 'action': 'EXIT',
                                  'reason': 'STOP-GAP', 'exit_px': o,
                                  'qty': qty, 'date': touch_date, 'note': ''})
            elif l <= stop:
                decisions.append({'symbol': sym, 'action': 'EXIT',
                                  'reason': 'STOP', 'exit_px': stop,
                                  'qty': qty, 'date': touch_date, 'note': ''})
            elif decision is not None \
                    and decision['c'] >= entry * 1.05:
                decisions.append({'symbol': sym, 'action': 'EXIT',
                                  'reason': 'TP5',
                                  'exit_px': decision['c'],
                                  'qty': qty,
                                  'date': _bar_date(decision), 'note': ''})
            else:
                decisions.append({'symbol': sym, 'action': 'HOLD',
                                  'reason': None, 'exit_px': None,
                                  'qty': qty, 'date': touch_date, 'note': ''})
            continue
        entry = pos.get('entry')
        entry_date = pos.get('entry_date')
        stop = pos.get('stop')
        if entry is None or entry_date is None or stop is None:
            decisions.append({'symbol': sym, 'action': 'HOLD',
                              'reason': None, 'exit_px': None,
                              'qty': qty, 'date': touch_date,
                              'note': 'no shell state — check manually'})
            continue
        if entry_date == touch_date:
            # D1 never manages a position on its entry day (0 sells with
            # date == entry_date in the sim) — the buy filled at about
            # today's open, so a same-day touch or TP5 would be an
            # untested exit. Skip management; the ratchet and hold_days
            # start tomorrow.
            decisions.append({'symbol': sym, 'action': 'HOLD',
                              'reason': None, 'exit_px': None,
                              'qty': qty, 'date': touch_date,
                              'note': 'entry day — no management'})
            continue
        hold_days = sum(1 for x in completed
                        if entry_date < _bar_date(x))
        updates.append((sym, {'hold_days': hold_days}))
        if o <= stop:
            decisions.append({'symbol': sym, 'action': 'EXIT',
                              'reason': 'STOP-ATR-GAP', 'exit_px': o,
                              'qty': qty, 'date': touch_date, 'note': ''})
        elif l <= stop:
            decisions.append({'symbol': sym, 'action': 'EXIT',
                              'reason': 'STOP-ATR', 'exit_px': stop,
                              'qty': qty, 'date': touch_date, 'note': ''})
        elif decision is not None and decision['c'] >= entry * 1.05:
            decisions.append({'symbol': sym, 'action': 'EXIT',
                              'reason': 'TP5', 'exit_px': decision['c'],
                              'qty': qty, 'date': _bar_date(decision),
                              'note': ''})
        elif decision is not None and hold_days >= 21:
            decisions.append({'symbol': sym, 'action': 'EXIT',
                              'reason': 'TIME-21',
                              'exit_px': decision['c'],
                              'qty': qty, 'date': _bar_date(decision),
                              'note': ''})
        elif decision is not None and hold_days == 10 \
                and decision['c'] <= entry:
            decisions.append({'symbol': sym, 'action': 'EXIT',
                              'reason': 'TIME-10',
                              'exit_px': decision['c'],
                              'qty': qty, 'date': _bar_date(decision),
                              'note': ''})
        else:
            decisions.append({'symbol': sym, 'action': 'HOLD',
                              'reason': None, 'exit_px': None,
                              'qty': qty, 'date': touch_date,
                              'note': f'hold {hold_days}d, '
                                      f'stop ${stop:.2f}'})
    return decisions, updates


def exits_cmd(execute=False):
    """Check every position against the live exit rules (V-A: no Chandelier).

    Prints one line per position (HOLD/EXIT + reason), updates the stored
    hold_days in state.json (and prunes any legacy `chand` key left from
    before the Chandelier exit was removed, issue #30, from every
    position on every run — issue #59), and — with --execute — places
    the exit sells (and records ATR-stop exits for the loser bench).
    Without --execute nothing is sold.
    """
    state = load_state()
    positions = state.get('positions', {})
    bars_by_symbol = {sym: bars(sym, 30) for sym in positions}
    decisions, updates = evaluate_exits(positions, bars_by_symbol)
    changed = False
    for sym, upd in updates:
        pos = state['positions'].get(sym)
        if pos is None:
            continue
        if pos.get('hold_days') != upd['hold_days']:
            pos.update(upd)
            changed = True
    for pos in state['positions'].values():
        if 'chand' in pos:
            # Legacy key (issues #38, #59): the stored level is inert
            # since the Chandelier exit was removed, so drop it from
            # every position on every run. Pruning only inside the
            # update loop left entry-day positions — which get no
            # update — carrying the key one extra run.
            del pos['chand']
            changed = True
    if changed:
        save_state(state)
    for d in decisions:
        if d['action'] == 'EXIT':
            print(f"{d['symbol']:9} EXIT {d['reason']:12} "
                  f"at ${d['exit_px']:.2f}  ({d['qty']:.4f} sh)")
        else:
            note = f"  [{d['note']}]" if d['note'] else ''
            print(f"{d['symbol']:9} HOLD{note}")
    if execute:
        for d in decisions:
            if d['action'] != 'EXIT':
                continue
            res = place_order(d['symbol'], 'sell', qty=d['qty'])
            print(json.dumps(res))
            if d['reason'] in ('STOP-ATR', 'STOP-ATR-GAP'):
                rec = record_atr_stop(d['symbol'], d['date'])
                print(f"  bench: {d['symbol']} {rec['stops']} ATR stop(s) "
                      f"this week"
                      + (f", benched until {rec['until']}"
                         if rec.get('until') else ''))


def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest='cmd', required=True)
    sub.add_parser('account')
    sub.add_parser('clock')
    sub.add_parser('positions')
    sub.add_parser('orders')
    sub.add_parser('state')
    bp = sub.add_parser('bars')
    bp.add_argument('symbol')
    bp.add_argument('days', nargs='?', type=int, default=6)
    for name in ('buy', 'sell'):
        op = sub.add_parser(name)
        op.add_argument('symbol')
        op.add_argument('--qty', type=float, default=None)
        op.add_argument('--notional', type=float, default=None)
        op.add_argument('--limit', type=float, default=None)
        op.add_argument('--tif', default='day')
    cp = sub.add_parser('cancel')
    cp.add_argument('order_id')
    op = sub.add_parser('order')
    op.add_argument('order_id')
    bs = sub.add_parser('buy-shell')
    bs.add_argument('symbol')
    ex = sub.add_parser('exits')
    ex.add_argument('--execute', action='store_true')
    args = p.parse_args()

    if args.cmd == 'account':
        print(json.dumps(api('/v2/account'), indent=2))
    elif args.cmd == 'clock':
        print(json.dumps(api('/v2/clock'), indent=2))
    elif args.cmd == 'positions':
        print(json.dumps(api('/v2/positions'), indent=2))
    elif args.cmd == 'orders':
        print(json.dumps(api('/v2/orders?status=open'), indent=2))
    elif args.cmd == 'state':
        print(json.dumps(load_state(), indent=2))
    elif args.cmd == 'bars':
        for b in bars(args.symbol, args.days):
            print(f"{b['t'][:10]}  o={b['o']:.2f} h={b['h']:.2f} "
                  f"l={b['l']:.2f} c={b['c']:.2f} v={b['v']}")
    elif args.cmd in ('buy', 'sell'):
        if (args.qty is None) == (args.notional is None):
            raise SystemExit('give exactly one of --qty / --notional')
        check_budget(args.symbol, args.cmd, args.qty, args.notional)
        res = place_order(args.symbol, args.cmd, args.qty, args.notional,
                          args.limit, args.tif)
        print(json.dumps(res, indent=2))
    elif args.cmd == 'cancel':
        api(f'/v2/orders/{args.order_id}', 'DELETE')
        print('canceled')
    elif args.cmd == 'order':
        print(json.dumps(api(f'/v2/orders/{args.order_id}'), indent=2))
    elif args.cmd == 'buy-shell':
        buy_shell(args.symbol)
    elif args.cmd == 'exits':
        exits_cmd(args.execute)


if __name__ == '__main__':
    main()
