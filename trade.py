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


def _decision_records_path():
    """JSONL decision/exit records (issue #254): beside state.json
    on the host checkout, DECISION_RECORDS_PATH overrides."""
    return os.environ.get(
        'DECISION_RECORDS_PATH',
        os.path.join(os.path.dirname(os.path.abspath(STATE)),
                     'decision_records.jsonl'))


def _emit_decision_record(build):
    """Append one decision/exit record, first-record-wins (#254).

    `build` is a zero-arg callable returning the record: construction
    happens INSIDE the guard (PR #261 review B3). Building the record
    as an argument evaluated filled_qty * filled_avg (TypeError on a
    None leg) after save_state in buy_shell — misreporting a completed
    trade — and before the pending-record delete in
    execute_pending_exit, which would retry-loop a filled exit.

    Best-effort with a loud warning: the fill is already booked in
    state.json when this runs, so a records failure must not
    misreport a completed trade as failed — but it must never fail
    silently either, or the n=300 denominator quietly shrinks.
    """
    record = None
    try:
        import decision_records
        record = build()
        return decision_records.append_record(
            _decision_records_path(), record)
    except Exception as e:
        rid = record.get('record_id') if isinstance(record, dict) \
            else None
        print(f'WARNING: decision record not written ({rid}): {e}')
        return False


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
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        # A real connectivity failure (DNS, refused, reset, read
        # timeout) is not an HTTPError: urlopen raises URLError /
        # TimeoutError. Convert to the same SystemExit channel as
        # HTTP errors so callers' ambiguous-failure handling sees it
        # instead of it crashing the run (issue #136 review). The
        # outcome of the request is unknown — for an order POST the
        # broker may or may not have accepted it.
        raise SystemExit(
            f'API {method} {url} -> connection error: {e}')


def api(path, method='GET', body=None):
    key, secret, endpoint = creds()
    return _req(endpoint + path, key, secret, method, body)


def data_api(path):
    key, secret, _ = creds()
    return _req(DATA_HOST + path, key, secret)


def _state_tmp_path(pid=None):
    """Tmp path for a save_state writer: pid-unique, beside STATE.

    Beside STATE means the same directory and filesystem, so the
    os.replace onto STATE is atomic. Pid-unique means two concurrent
    writers never share (and clobber) one fixed tmp name (issue #174).
    """
    if pid is None:
        pid = os.getpid()
    return f'{STATE}.{pid}.tmp'


def _cleanup_stale_state_tmps():
    """Best-effort removal of pid-tmp files left by dead writers.

    A tmp whose pid is still alive may belong to a concurrent writer
    mid-save, so it is left alone; readers only ever open STATE
    itself, so a leftover tmp is never mistaken for state either way.
    Cleanup failure must never block loading state, hence OSError is
    swallowed per file.
    """
    directory = os.path.dirname(STATE) or '.'
    prefix = os.path.basename(STATE) + '.'
    try:
        names = os.listdir(directory)
    except OSError:
        return
    for name in names:
        if not (name.startswith(prefix) and name.endswith('.tmp')):
            continue
        pid_text = name[len(prefix):-len('.tmp')]
        if not pid_text.isdigit():
            continue
        try:
            pid = int(pid_text)
        except ValueError:
            continue
        if pid == os.getpid():
            continue
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            pass  # dead writer: the tmp is stale
        except OverflowError:
            pass  # not a real pid: cannot be a live writer
        except OSError:
            continue  # cannot tell: leave it
        else:
            continue  # pid is alive: may be mid-save, leave it
        try:
            os.unlink(os.path.join(directory, name))
        except OSError:
            pass


def load_state():
    _cleanup_stale_state_tmps()
    with open(STATE) as f:
        return json.load(f)


def save_state(state):
    # Durable, atomic replace (issues #136/#174): state integrity is
    # load-bearing for exactly-once exit execution, so the tmp file is
    # flushed and fsynced before the replace, and the directory is
    # fsynced after it, so an OS crash or power loss cannot lose a
    # save that returned. A failure before the replace leaves the old
    # STATE intact; a directory-fsync failure propagates even though
    # STATE was replaced, so a pre-submit save never silently claims
    # durability it did not get.
    tmp = _state_tmp_path()
    with open(tmp, 'w') as f:
        json.dump(state, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, STATE)
    dir_fd = os.open(os.path.dirname(STATE) or '.', os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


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
    except (SystemExit, urllib.error.URLError, TimeoutError, OSError):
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
                tif='day', shell=None, client_order_id=None, book=True):
    # book=False (pending-exit execution, issue #136): submit and
    # report the fill WITHOUT booking it or saving state. The caller
    # books the fill and its own bookkeeping counters in one
    # save_state, so a crash cannot leave the fill booked in the
    # virtual book with the counters unrecorded (which would book
    # the same fill again on restart). A crash before that save is
    # recovered by re-reading the order by client_order_id.
    # The result's 'broker_status' is the broker's raw order status;
    # 'status' keeps the historical collapsed form ('filled' /
    # 'partially_filled' for any fill) other callers rely on. Only
    # broker_status distinguishes a confirmed terminal order
    # (canceled/expired/rejected) from a still-live one
    # (accepted/pending_cancel/partially_filled/...).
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
    if client_order_id is not None:
        # Deterministic ID (issue #136): an ambiguous retry reuses it,
        # so the broker can never accept the same exit twice.
        body['client_order_id'] = client_order_id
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
        # status IS the raw broker status here (accepted /
        # pending_cancel / rejected / canceled / ...).
        return {'id': oid, 'status': order['status'],
                'broker_status': order['status'], 'filled_qty': 0}
    if not book:
        return {'id': oid,
                'status': 'filled' if order['status'] == 'filled'
                else 'partially_filled',
                'broker_status': order['status'],
                'filled_qty': filled_qty,
                'filled_avg_price': order.get('filled_avg_price')}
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
                        'broker_status': order['status'],
                        'filled_qty': filled_qty}
        except SystemExit:
            pass
        _book_fill(state, symbol, side, filled_qty, filled_avg, shell)
        save_state(state)
        return {'id': oid, 'status': 'over_budget_unwind_failed_recorded',
                'broker_status': order['status'],
                'filled_qty': filled_qty,
                'filled_avg_price': filled_avg,
                'virtual_cash': state['cash']}
    _book_fill(state, symbol, side, filled_qty, filled_avg, shell)
    save_state(state)
    status = 'filled' if order['status'] == 'filled' else 'partially_filled'
    return {'id': oid, 'status': status,
            'broker_status': order['status'], 'filled_qty': filled_qty,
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
        # Frozen entry record (issue #254), written at fill time
        # before the outcome is known. Catalyst source/age and the
        # authorising rule-set are not visible here — recorded as
        # null (unknown), never guessed.
        # sized_notional is the pre-trade sizing decision
        # (lv['notional'], capped at $300 by the SKIP above);
        # filled_notional is what actually filled. Recording only
        # the filled figure (PR #261 review B2) made a compliant
        # sizing that filled over the cap — LDOS $303.41 —
        # inseparable from an over-cap sizing decision.
        def _build_entry_record():
            # Import inside the builder (issue #263): an import
            # failure must land in _emit_decision_record's guard,
            # not raise after save_state and misreport the fill.
            import decision_records
            return decision_records.entry_record(
                symbol, today, res['filled_qty'], filled_avg, stop,
                lv.get('score'), lv['notional'],
                filled_notional=res['filled_qty'] * filled_avg)
        _emit_decision_record(_build_entry_record)
        res['shell'] = shell
        if res['filled_qty'] is not None \
                and res['filled_qty'] * filled_avg > 300:
            res['warning'] = ('filled notional over $300 cap — fill '
                              'priced above the shell estimate')
    print(json.dumps(res, indent=2))
    return res


MARKET_CLOSE_ET_HOUR = 16  # stocks: a daily bar completes at 16:00 ET


def _bar_date(bar):
    return bar['t'][:10]


def _require_symbol(symbol):
    """Reject a missing/blank symbol legibly (issue #195): None used
    to raise TypeError from the crypto '/' check and '' was silently
    treated as a stock. Neither is reachable from current callers;
    a direct caller who forgets the symbol gets told so."""
    if not isinstance(symbol, str) or not symbol.strip():
        raise ValueError(
            f'symbol must be a non-empty string, got {symbol!r}')
    return symbol


def bar_is_complete(bar, symbol, now=None):
    """Is this daily bar complete as of `now` (aware UTC datetime)?

    A stock bar dated today is in-progress until the 16:00 ET close; a
    crypto bar dated today (UTC) is in-progress until 00:00 UTC. A bar
    dated before today is complete. A bar dated after today cannot be
    today's in-progress bar, so it counts as complete (Alpaca never
    emits one — this keeps historical fixtures usable as decision bars).
    """
    _require_symbol(symbol)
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
    _require_symbol(symbol)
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
    {symbol, action, reason, exit_px, qty, date, hold_days,
    hold_completed_date, note} (hold_days null = unknown, issue
    #254; hold_completed_date is the last completed bar's date,
    the bar hold_days counts through — date itself is the
    completed bar for TP5/TIME but the touch bar for
    STOP/HOLD, issue #263); updates maps
    symbol -> {hold_days} for shell positions whose stored state
    advances this run. Pure function — no network, no state writes.
    `now` (aware UTC datetime) pins "today" for the in-progress test;
    it defaults to the current time.
    """
    decisions, updates = [], []
    hold_completed_by_sym = {}
    for sym, pos in positions.items():
        b = bars_by_symbol.get(sym) or []
        if not b:
            hold_completed_by_sym[sym] = None
            decisions.append({'symbol': sym, 'action': 'HOLD',
                              'reason': None, 'exit_px': None,
                              'qty': pos.get('qty', 0.0), 'date': None,
                              'hold_days': pos.get('hold_days'),
                              'note': 'no bars — check manually'})
            continue
        completed, _live = split_completed_bars(b, sym, now)
        decision = completed[-1] if completed else None
        hold_completed_by_sym[sym] = (
            _bar_date(decision) if decision is not None else None)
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
                                  'hold_days': pos.get('hold_days'),
                                  'note': 'no entry recorded — check manually'})
                continue
            entry_date = pos.get('entry_date')
            crypto_hold_days = (
                sum(1 for x in completed
                    if entry_date < _bar_date(x))
                if entry_date is not None else None)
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
                                  'hold_days': crypto_hold_days,
                                  'note': 'entry day — no management'})
                continue
            if o <= stop:
                decisions.append({'symbol': sym, 'action': 'EXIT',
                                  'reason': 'STOP-GAP', 'exit_px': o,
                                  'qty': qty, 'date': touch_date,
                                  'hold_days': crypto_hold_days, 'note': ''})
            elif l <= stop:
                decisions.append({'symbol': sym, 'action': 'EXIT',
                                  'reason': 'STOP', 'exit_px': stop,
                                  'qty': qty, 'date': touch_date,
                                  'hold_days': crypto_hold_days, 'note': ''})
            elif decision is not None \
                    and decision['c'] >= entry * 1.05:
                decisions.append({'symbol': sym, 'action': 'EXIT',
                                  'reason': 'TP5',
                                  'exit_px': decision['c'],
                                  'qty': qty,
                                  'date': _bar_date(decision),
                                  'hold_days': crypto_hold_days,
                                  'note': ''})
            else:
                decisions.append({'symbol': sym, 'action': 'HOLD',
                                  'reason': None, 'exit_px': None,
                                  'qty': qty, 'date': touch_date,
                                  'hold_days': crypto_hold_days, 'note': ''})
            continue
        entry = pos.get('entry')
        entry_date = pos.get('entry_date')
        stop = pos.get('stop')
        if entry is None or entry_date is None or stop is None:
            decisions.append({'symbol': sym, 'action': 'HOLD',
                              'reason': None, 'exit_px': None,
                              'qty': qty, 'date': touch_date,
                              'hold_days': pos.get('hold_days'),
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
                              'hold_days': 0,
                              'note': 'entry day — no management'})
            continue
        hold_days = sum(1 for x in completed
                        if entry_date < _bar_date(x))
        updates.append((sym, {'hold_days': hold_days}))
        if o <= stop:
            decisions.append({'symbol': sym, 'action': 'EXIT',
                              'reason': 'STOP-ATR-GAP', 'exit_px': o,
                              'qty': qty, 'date': touch_date,
                              'hold_days': hold_days, 'note': ''})
        elif l <= stop:
            decisions.append({'symbol': sym, 'action': 'EXIT',
                              'reason': 'STOP-ATR', 'exit_px': stop,
                              'qty': qty, 'date': touch_date,
                              'hold_days': hold_days, 'note': ''})
        elif decision is not None and decision['c'] >= entry * 1.05:
            decisions.append({'symbol': sym, 'action': 'EXIT',
                              'reason': 'TP5', 'exit_px': decision['c'],
                              'qty': qty, 'date': _bar_date(decision),
                              'hold_days': hold_days, 'note': ''})
        elif decision is not None and hold_days >= 21:
            decisions.append({'symbol': sym, 'action': 'EXIT',
                              'reason': 'TIME-21',
                              'exit_px': decision['c'],
                              'qty': qty, 'date': _bar_date(decision),
                              'hold_days': hold_days, 'note': ''})
        elif decision is not None and hold_days == 10 \
                and decision['c'] <= entry:
            decisions.append({'symbol': sym, 'action': 'EXIT',
                              'reason': 'TIME-10',
                              'exit_px': decision['c'],
                              'qty': qty, 'date': _bar_date(decision),
                              'hold_days': hold_days, 'note': ''})
        else:
            decisions.append({'symbol': sym, 'action': 'HOLD',
                              'reason': None, 'exit_px': None,
                              'qty': qty, 'date': touch_date,
                              'hold_days': hold_days,
                              'note': f'hold {hold_days}d, '
                                      f'stop ${stop:.2f}'})
    for d in decisions:
        d['hold_completed_date'] = hold_completed_by_sym.get(
            d['symbol'])
    return decisions, updates


# --- Pending-exit persistence + idempotent execution (issue #136) ---
#
# A close-based exit is decided on the completed bar and executed at
# the next open, with no re-underwriting. Before this change nothing
# persisted the decision: evaluate_exits re-derived it from the last
# completed bar each run, so an API outage running past the next close
# could flip a decided EXIT back to HOLD if that close fell back below
# the trigger. Now the decision is recorded in state.json
# (state['pending_exits'][symbol]) when made and carried until it is
# executed or superseded by a newer decision made before any attempt.
#
# Execution is idempotent: each pending exit carries a deterministic
# client_order_id. Before submitting, the existing order under that ID
# is re-read — a 404 means it never reached the broker (safe to
# submit), a lookup failure means the outcome is unknown (submit
# nothing this run). A 'submitted' attempt is persisted before
# place_order is called, so a crash/connectivity failure during
# submission cannot leave an unattributed order a newer decision
# could supersede. A live order is never resubmitted or replaced: a
# new ID is minted only on a confirmed terminal status
# (canceled/expired/rejected/filled-with-remainder) — reusing the old
# one would be rejected as a duplicate and strand the exit. The exit
# order is submitted with book=False and the fill is booked together
# with booked_qty/order_booked_qty in one save_state, so no crash
# window books a fill twice; a partial fill retries only the
# remainder. An ambiguous failure (timeout/outage, including real
# URLError/TimeoutError, not just HTTP errors) keeps the same ID, so
# the retry cannot double-sell. Every attempt is logged on the record
# with a timestamp and outcome.

TERMINAL_NON_FILL = ('canceled', 'expired', 'rejected')


def _exit_client_order_id(symbol, deciding_date, reason, attempt):
    return 'exit-%s-%s-%s-%d' % (
        symbol.replace('/', '-'), deciding_date,
        (reason or 'exit').lower(), attempt)


def _pending_decision(rec):
    """The EXIT decision dict a pending-exit record stands for."""
    return {'symbol': rec['symbol'], 'action': 'EXIT',
            'reason': rec['reason'], 'exit_px': rec['exit_px'],
            'qty': rec['qty'] - rec.get('booked_qty', 0.0),
            'date': rec['deciding_date'],
            'hold_days': rec.get('hold_days'),
            'hold_completed_date': rec.get('hold_completed_date'),
            'note': 'pending exit decided %s' % rec['deciding_date']}


# Reasons decided on the last COMPLETED bar: their decision date
# is that bar. Every other reason (STOP*/HOLD) is dated by the
# touch bar, which may still be in progress (issue #263).
_COMPLETED_BAR_REASONS = ('TP5', 'TIME-21', 'TIME-10')


def _infer_hold_completed_date(date_str, reason, symbol):
    """Last completed bar date inferred from a decision/rec date
    + reason, for records predating hold_completed_date. Touch
    reasons infer the prior session (weekday for stocks, calendar
    day for crypto) — a legacy touch decision first seen after
    the close, when the touch bar was already complete, infers
    one session early; named residual, unavoidable from the
    legacy fields. Returns a date or None."""
    try:
        day = datetime.date.fromisoformat(date_str)
    except (TypeError, ValueError):
        return None
    if reason in _COMPLETED_BAR_REASONS:
        return day
    day -= datetime.timedelta(days=1)
    if '/' not in (symbol or ''):
        while day.weekday() >= 5:
            day -= datetime.timedelta(days=1)
    return day


def _hold_completed_date_of(date_str, reason, symbol, carried):
    """Carried hold_completed_date if present, else inferred."""
    try:
        return datetime.date.fromisoformat(carried)
    except (TypeError, ValueError):
        return _infer_hold_completed_date(date_str, reason, symbol)


def _deciding_day_hold_days(rec, decision):
    """Fresh hold_days rewound to the pending record's deciding
    day (issue #263). hold_days counts completed bars, so the
    rewind must run completed-bar to completed-bar: decision
    dates mix semantics (completed bar for TP5/TIME, touch bar
    for STOP/HOLD), and subtracting weekdays between them
    undercounts the ordinary TP5-decided -> next-session-HOLD
    path by one and overcounts gap-decided -> same-day-TP5.
    Both ends use the carried hold_completed_date when present
    (evaluate_exits stamps it; new pending records persist it)
    and infer it from date+reason only for legacy records.
    Elapsed is counted in weekdays for stocks (crypto bars are
    daily, so calendar days) — a market holiday inside the span
    still over-subtracts by one, named residual: no trading
    calendar is visible here. Never below zero; unparseable
    dates fall back to the fresh value."""
    hold = decision['hold_days']
    symbol = rec.get('symbol') or decision.get('symbol')
    start = _hold_completed_date_of(
        rec.get('deciding_date'), rec.get('reason'), symbol,
        rec.get('hold_completed_date'))
    end = _hold_completed_date_of(
        decision.get('date'), decision.get('reason'), symbol,
        decision.get('hold_completed_date'))
    if start is None or end is None or end <= start:
        return hold
    if '/' in (symbol or ''):
        elapsed = (end - start).days
    else:
        elapsed = 0
        day = start
        while day < end:
            day += datetime.timedelta(days=1)
            if day.weekday() < 5:
                elapsed += 1
    return max(0, hold - elapsed)


def _backfill_pending_fields(rec, decision, pos):
    """Fill #254 fields a legacy pending-exit record lacks.

    Pending records persisted before PR #261 have no hold_days /
    entry_date / entry_px / score. When such a record is KEPT (an
    attempt or booked_qty blocks supersession, or the fresh decision
    is not newer), reconcile used to discard the fresh computed
    hold_days and keep the legacy record as-is, so the exit record
    emitted at fill carried hold_days=null — unscorable, the exact
    A6 failure, for the first exits under the new code (PR #261
    review B1). Backfill only fields that are missing/None; a value
    already on the record (the deciding run's own) always wins.
    A backfilled hold_days is rewound completed-bar to
    completed-bar (_deciding_day_hold_days, issue #263), and the
    record's hold_completed_date is stamped (inferred for legacy
    records) so later reconciles need not re-infer it.
    """
    if rec.get('hold_completed_date') is None:
        inferred = _infer_hold_completed_date(
            rec.get('deciding_date'), rec.get('reason'),
            rec.get('symbol'))
        rec['hold_completed_date'] = (
            inferred.isoformat() if inferred else None)
    if rec.get('hold_days') is None \
            and decision.get('hold_days') is not None:
        rec['hold_days'] = _deciding_day_hold_days(rec, decision)
    if rec.get('entry_date') is None:
        rec['entry_date'] = pos.get('entry_date')
    if rec.get('entry_px') is None:
        rec['entry_px'] = pos.get('entry') or pos.get('avg_cost')
    if rec.get('score') is None:
        rec['score'] = pos.get('score')
    return rec


def reconcile_pending_exits(state, decisions):
    """Merge fresh evaluate_exits decisions with persisted pending
    exits, mutating state['pending_exits']. Returns the effective
    decision list. A pending exit survives a later HOLD (the outage-
    past-close case) and is superseded only by a newer EXIT decision
    made before any execution attempt. A pending exit for a symbol no
    longer held is dropped — there is nothing left to sell."""
    pending = state.setdefault('pending_exits', {})
    held = state.get('positions', {})
    for sym in list(pending):
        if sym not in held:
            del pending[sym]
    effective = []
    for d in decisions:
        sym = d['symbol']
        rec = pending.get(sym)
        if d['action'] == 'EXIT':
            if rec is None or (
                    not rec.get('attempts')
                    and not rec.get('booked_qty')
                    and (d['date'] or '') > rec['deciding_date']):
                # Entry fields ride on the pending record (#254):
                # by full-fill time _book_fill has removed the
                # position, so the exit record cannot read them
                # from state then.
                pos = held.get(sym, {})
                new_rec = {'symbol': sym, 'reason': d['reason'],
                           'deciding_date': d['date'],
                           'hold_days': d.get('hold_days'),
                           'hold_completed_date':
                               d.get('hold_completed_date'),
                           'entry_date': pos.get('entry_date'),
                           'entry_px': pos.get('entry')
                           or pos.get('avg_cost'),
                           'score': pos.get('score'),
                           'exit_px': d['exit_px'], 'qty': d['qty'],
                           'booked_qty': 0.0, 'order_booked_qty': 0.0,
                           'order_booked_value': 0.0,
                           'attempt': 0,
                           'client_order_id': _exit_client_order_id(
                               sym, d['date'], d['reason'], 0),
                           'attempts': []}
                if rec is not None:
                    # Supersession changes the fill's label, not just
                    # its price (issue #253 capture spec): carry the
                    # original booked decision so the fill can be
                    # measured against both booked prices and kept
                    # out of the as-booked gap sample. A chain of
                    # supersessions keeps the earliest original.
                    new_rec['superseded'] = rec.get('superseded') or {
                        'reason': rec['reason'],
                        'deciding_date': rec['deciding_date'],
                        'exit_px': rec['exit_px']}
                rec = new_rec
                pending[sym] = rec
            else:
                # Kept legacy record: backfill #254 fields it
                # predates from the fresh decision / position (B1).
                _backfill_pending_fields(rec, d, held.get(sym, {}))
            effective.append(_pending_decision(rec))
        elif rec is not None:
            # Decided earlier; a later bar falling back below the
            # trigger does not un-decide it.
            _backfill_pending_fields(rec, d, held.get(sym, {}))
            effective.append(_pending_decision(rec))
        else:
            effective.append(d)
    return effective


def _log_attempt(rec, outcome, now=None):
    ts = (now or datetime.datetime.now(datetime.timezone.utc))
    rec.setdefault('attempts', []).append(
        {'ts': ts.isoformat(), 'outcome': outcome,
         'client_order_id': rec['client_order_id']})


def _record_pending_exit_fill(state, rec, filled_qty, fill_px,
                              now=None):
    """Append one booked-vs-fill gap record for a pending-exit fill
    delta (issue #253). The exit was booked at the deciding close
    (rec['exit_px']) and fills at the next session's open; the
    backtests assume the booked price, so the gap is the live/
    backtest execution mismatch. Definitions per the capture spec
    frozen on the issue Dec 19, 2026: gap = fill - booked (positive
    is favourable for a sell), gap % denominator is the booked
    price, realised P&L is stated on both bases. A reason-superseded
    fill is labelled as such and also measured against the original
    booked price, so it can be excluded from the as-booked sample.
    Called before _book_fill (entry price still on the position);
    the caller persists record, booking and counters in one
    save_state, so a crash cannot record a gap without its fill or
    book a fill without its gap."""
    booked_px = rec['exit_px']
    pos = state.get('positions', {}).get(rec['symbol'], {})
    entry_px = pos.get('entry') or pos.get('avg_cost')
    gap = fill_px - booked_px
    record = {
        'ts': (now or datetime.datetime.now(
            datetime.timezone.utc)).isoformat(),
        'symbol': rec['symbol'],
        'branch': ('reason_superseded' if rec.get('superseded')
                   else 'as_booked'),
        'reason': rec['reason'],
        'deciding_date': rec['deciding_date'],
        'booked_px': booked_px,
        'fill_px': fill_px,
        'filled_qty': filled_qty,
        'gap_per_share': gap,
        'gap_pct': gap / booked_px if booked_px else None,
        'gap_total': gap * filled_qty,
        'entry_px': entry_px,
        'realised_pnl_fill_basis': (
            filled_qty * (fill_px - entry_px)
            if entry_px is not None else None),
        'realised_pnl_booked_basis': (
            filled_qty * (booked_px - entry_px)
            if entry_px is not None else None),
        'client_order_id': rec['client_order_id'],
        # Episode key (issue #263): symbol+deciding_date+reason
        # alone lets a same-day re-entry's second exit inherit the
        # first episode's tranches in _weighted_exit_fill_px.
        'entry_date': rec.get('entry_date')
        or pos.get('entry_date'),
    }
    superseded = rec.get('superseded')
    if superseded:
        sup_gap = fill_px - superseded['exit_px']
        record.update({
            'superseded_reason': superseded['reason'],
            'superseded_deciding_date': superseded['deciding_date'],
            'superseded_booked_px': superseded['exit_px'],
            'gap_vs_superseded_per_share': sup_gap,
            'gap_vs_superseded_pct': (
                sup_gap / superseded['exit_px']
                if superseded['exit_px'] else None),
            'gap_vs_superseded_total': sup_gap * filled_qty,
        })
    state.setdefault('pending_exit_fills', []).append(record)
    return record


def _find_order_by_client_id(client_order_id):
    """The broker order under this client_order_id, or None if the
    broker has never seen it (404). Other errors propagate — an
    ambiguous lookup must not be read as 'no order exists'."""
    try:
        return api('/v2/orders:by_client_order_id?client_order_id='
                   + urllib.parse.quote(client_order_id))
    except SystemExit as e:
        if '-> 404' in str(e):
            return None
        raise


def escalation_due(rec, now=None):
    """Escalation rule (issue #136): an auth/order-rejection outcome
    escalates immediately (retrying will not fix it); a connectivity
    failure still unfilled at 09:30 PT escalates then. `now` is an
    aware datetime; defaults to the current time. Rejection outcomes
    are matched by substring: they are logged as 'rejected' now, but
    records written before that carry 'partial_rejected' /
    'terminal_rejected', and those must escalate too."""
    if now is None:
        now = datetime.datetime.now(datetime.timezone.utc)
    outcomes = [a['outcome'] for a in rec.get('attempts', [])]
    if any(o.startswith('auth') or 'rejected' in o for o in outcomes):
        return True
    if any(o.startswith('ambiguous') for o in outcomes):
        pt = now.astimezone(ZoneInfo('America/Vancouver'))
        return (pt.hour, pt.minute) >= (9, 30)
    return False


# Broker statuses that confirm an order will never fill further.
# Only these allow minting a new client_order_id for a retry; any
# other status (accepted, new, partially_filled, pending_cancel,
# held, ...) means the old order may still fill, so the same ID is
# kept and the next run re-reads it instead of resubmitting.
TERMINAL_ORDER_STATUSES = TERMINAL_NON_FILL + ('filled',)


def _failure_kind(exc):
    """'auth' for a 401/403 (retrying will not fix it), else
    'ambiguous' — the request may or may not have reached the
    broker, so the deterministic client_order_id is kept and the
    next run's by-client-id re-read decides what happened."""
    msg = str(exc)
    return 'auth' if ('-> 401' in msg or '-> 403' in msg) else 'ambiguous'


def _marginal_fill_px(rec, filled_total, filled_avg):
    """Marginal price of the unbooked delta of an order re-read.

    filled_avg_price is cumulative for the order, so pricing a
    later delta at it double-counts the earlier fills' prices and
    the records stop footing to broker proceeds (PR #258 review).
    Track cumulative booked value per order and derive the delta's
    own price: (filled x avg - booked value) / unbooked. Legacy
    records with order_booked_qty > 0 but no booked-value field
    fall back to the cumulative average for that one delta; the
    caller then stores filled x avg as booked value so later
    deltas foot exactly."""
    unbooked = filled_total - rec.get('order_booked_qty', 0.0)
    booked_value = rec.get('order_booked_value')
    if booked_value is None:
        if rec.get('order_booked_qty', 0.0) > 0.0001:
            return filled_avg
        booked_value = 0.0
    return (filled_total * filled_avg - booked_value) / unbooked


def _weighted_exit_fill_px(state, rec, entry_date=None):
    """Quantity-weighted fill price across every booked tranche of
    this pending exit (#253 pending_exit_fills), or None if no
    tranche was recorded. The final tranche's price alone (PR #261
    review nit) misstates proceeds on multi-attempt partials, and
    the already_filled path passed fill_px=None outright, which
    summarize() then counted as a realised exit with no fill price.
    """
    # entry_date is part of the match when the tranche carries it
    # (issue #263): a same-day re-entry decided the same day for
    # the same reason is a different episode. Tranches recorded
    # before entry_date was stamped have none and still match on
    # symbol+deciding_date+reason — legacy ambiguity, named: if
    # such a tranche belonged to an earlier episode the weighted
    # price mixes episodes, and partial tranche coverage (early
    # tranches predating #253) is likewise unmarked in the record.
    fills = [f for f in state.get('pending_exit_fills', [])
             if f.get('symbol') == rec.get('symbol')
             and f.get('deciding_date') == rec.get('deciding_date')
             and f.get('reason') == rec.get('reason')
             and (f.get('entry_date') is None
                  or (entry_date or rec.get('entry_date')) is None
                  or f.get('entry_date')
                  == (entry_date or rec.get('entry_date')))
             and f.get('fill_px') is not None
             and f.get('filled_qty')]
    total_qty = sum(f['filled_qty'] for f in fills)
    if not total_qty:
        return None
    return sum(f['fill_px'] * f['filled_qty']
               for f in fills) / total_qty


def _emit_exit_record(state, rec, fill_px, now=None):
    """Realised-exit record on full fill (issue #254). Called
    before the pending record is deleted; position fields are read
    from state while they still exist. Construction runs inside
    _emit_decision_record's guard (B3), so a malformed legacy
    record warns loudly instead of blocking the pending delete."""
    def build():
        # Import inside the builder (issue #263): a poisoned import
        # must warn via the guard, not raise before the pending
        # record delete and retry-loop a filled exit.
        import decision_records
        pos = state.get('positions', {}).get(rec['symbol'], {})
        weighted = _weighted_exit_fill_px(
            state, rec,
            entry_date=rec.get('entry_date')
            or pos.get('entry_date'))
        return decision_records.exit_record(
            rec['symbol'],
            rec.get('entry_date') or pos.get('entry_date'),
            rec['qty'], rec['reason'], rec['deciding_date'],
            rec.get('hold_days') if rec.get('hold_days') is not None
            else pos.get('hold_days'),
            rec['exit_px'],
            weighted if weighted is not None else fill_px,
            rec.get('entry_px') or pos.get('entry')
            or pos.get('avg_cost'),
            score=rec.get('score', pos.get('score')), now=now)

    _emit_decision_record(build)


def execute_pending_exit(symbol, now=None):
    """Execute one persisted pending exit exactly once.

    Re-reads the broker order under the record's client_order_id
    before submitting anything: a 404 means the order never reached
    the broker and it is safe to submit; a lookup failure means the
    outcome is unknown, so nothing is submitted this run. A live
    order is never resubmitted and never replaced — a new ID is
    minted only on a confirmed terminal status (canceled / expired
    / rejected / filled-with-remainder). A 'submitted' attempt is
    persisted BEFORE place_order is called, so a crash or
    connectivity failure during submission leaves attribution in
    state.json and blocks supersede by a newer decision. The exit
    order is submitted with book=False: this function books the
    fill and updates booked_qty/order_booked_qty in the same
    save_state, so no crash window can book a fill twice — a crash
    before that save re-reads the order by client_order_id on the
    next run and books the delta once. Returns a result dict; the
    pending record is removed from state only when the full decided
    quantity is booked as sold. Every non-filled result carries
    'escalate' evaluated at `now`, whatever path produced it, so a
    pre-09:30 connectivity failure escalates on the first run at or
    after 09:30 PT even if that run only fails the lookup."""
    state = load_state()
    rec = state.get('pending_exits', {}).get(symbol)
    if rec is None:
        return {'symbol': symbol, 'status': 'no_pending_exit'}
    remaining = rec['qty'] - rec.get('booked_qty', 0.0)
    if remaining <= 0.0001:
        _emit_exit_record(state, rec, None, now)
        del state['pending_exits'][symbol]
        save_state(state)
        return {'symbol': symbol, 'status': 'already_filled',
                'filled_qty': rec['qty']}
    try:
        existing = _find_order_by_client_id(rec['client_order_id'])
    except (SystemExit, urllib.error.URLError, TimeoutError,
            OSError) as e:
        # Unknown whether an order exists under this ID (that is
        # different from a 404 'never sent'): submit nothing, log
        # the attempt, keep the same ID for the next re-read.
        kind = _failure_kind(e)
        _log_attempt(rec, '%s: lookup %s' % (kind, str(e)[:200]), now)
        save_state(state)
        return {'symbol': symbol, 'status': 'pending_%s' % kind,
                'filled_qty': rec.get('booked_qty', 0.0),
                'remaining_qty': remaining,
                'escalate': escalation_due(rec, now)}
    if existing is not None:
        filled = float(existing.get('filled_qty') or 0)
        # filled_qty is per-order; booked_qty is cumulative across
        # attempts, so compare against what this order already booked.
        unbooked = filled - rec.get('order_booked_qty', 0.0)
        if unbooked > 0.0001:
            if existing.get('filled_avg_price') is None:
                _log_attempt(rec, 'ambiguous: filled order re-read '
                             'without filled_avg_price', now)
                save_state(state)
                return {'symbol': symbol, 'status': 'pending_ambiguous',
                        'filled_qty': rec.get('booked_qty', 0.0),
                        'remaining_qty': remaining,
                        'escalate': escalation_due(rec, now)}
            # The original submission filled but its booking was lost
            # (e.g. timeout/crash after acceptance): book the delta
            # once. Booking and counters land in the same save_state
            # on every path below.
            marginal_px = _marginal_fill_px(
                rec, filled, float(existing['filled_avg_price']))
            _record_pending_exit_fill(state, rec, unbooked,
                                      marginal_px, now)
            _book_fill(state, symbol, 'sell', unbooked, marginal_px)
            rec['booked_qty'] = rec.get('booked_qty', 0.0) + unbooked
            rec['order_booked_qty'] = filled
            rec['order_booked_value'] = (
                filled * float(existing['filled_avg_price']))
            remaining = rec['qty'] - rec['booked_qty']
        if remaining <= 0.0001:
            _log_attempt(rec, 'filled', now)
            _emit_exit_record(
                state, rec,
                float(existing['filled_avg_price'])
                if existing.get('filled_avg_price') is not None
                else None, now)
            del state['pending_exits'][symbol]
            save_state(state)
            return {'symbol': symbol, 'status': 'filled',
                    'filled_qty': rec['qty']}
        if existing.get('status') not in TERMINAL_ORDER_STATUSES:
            _log_attempt(rec, 'live_order_exists', now)
            save_state(state)
            return {'symbol': symbol, 'status': 'pending_live_order',
                    'filled_qty': rec.get('booked_qty', 0.0),
                    'remaining_qty': remaining,
                    'escalate': escalation_due(rec, now)}
        # Confirmed terminal with a remainder: a retry under the
        # same ID would be rejected as a duplicate, so mint a new
        # one (the old ID stays in the attempts log).
        _log_attempt(rec, 'terminal_%s' % existing['status'], now)
        rec['attempt'] = rec.get('attempt', 0) + 1
        rec['order_booked_qty'] = 0.0
        rec['order_booked_value'] = 0.0
        rec['client_order_id'] = _exit_client_order_id(
            symbol, rec['deciding_date'], rec['reason'], rec['attempt'])
        save_state(state)
    # Persist the attempt BEFORE submitting: if the process dies or
    # the connection fails inside place_order, state.json already
    # records that this client_order_id may have reached the broker,
    # so the record cannot be superseded and the next run re-reads
    # by ID instead of abandoning it for a newer decision.
    _log_attempt(rec, 'submitted', now)
    save_state(state)
    try:
        res = place_order(symbol, 'sell', qty=remaining,
                          client_order_id=rec['client_order_id'],
                          book=False)
    except (SystemExit, urllib.error.URLError, TimeoutError,
            OSError) as e:
        # Ambiguous or auth submission failure: keep the record and
        # the same client_order_id so the next run's re-read decides
        # what actually happened (404 = never sent, safe to resubmit
        # under the same ID; an order = book/wait, never resubmit).
        kind = _failure_kind(e)
        state = load_state()
        rec = state['pending_exits'][symbol]
        _log_attempt(rec, '%s: %s' % (kind, str(e)[:200]), now)
        save_state(state)
        return {'symbol': symbol, 'status': 'pending_%s' % kind,
                'filled_qty': rec.get('booked_qty', 0.0),
                'remaining_qty': rec['qty']
                - rec.get('booked_qty', 0.0),
                'escalate': escalation_due(rec, now)}
    state = load_state()
    rec = state['pending_exits'][symbol]
    filled_qty = float(res.get('filled_qty') or 0)
    broker_status = res.get('broker_status', res.get('status'))
    if filled_qty > 0.0001:
        if res.get('filled_avg_price') is None:
            _log_attempt(rec, 'ambiguous: fill reported without '
                         'filled_avg_price', now)
            save_state(state)
            return {'symbol': symbol, 'status': 'pending_ambiguous',
                    'filled_qty': rec.get('booked_qty', 0.0),
                    'remaining_qty': rec['qty']
                    - rec.get('booked_qty', 0.0),
                    'escalate': escalation_due(rec, now)}
        # Book the fill and the pending counters together; the
        # save_state on every path below persists both or neither.
        _record_pending_exit_fill(state, rec, filled_qty,
                                  float(res['filled_avg_price']),
                                  now)
        _book_fill(state, symbol, 'sell', filled_qty,
                   float(res['filled_avg_price']))
        rec['booked_qty'] = rec.get('booked_qty', 0.0) + filled_qty
        rec['order_booked_qty'] = rec.get('order_booked_qty', 0.0) \
            + filled_qty
        if 'order_booked_value' in rec:
            rec['order_booked_value'] += (
                filled_qty * float(res['filled_avg_price']))
        else:
            # Legacy record: prior booked value unknown, anchor to
            # cumulative proceeds so later deltas foot.
            rec['order_booked_value'] = (
                rec['order_booked_qty']
                * float(res['filled_avg_price']))
    if rec['qty'] - rec.get('booked_qty', 0.0) <= 0.0001:
        _log_attempt(rec, 'filled', now)
        _emit_exit_record(state, rec, res.get('filled_avg_price'),
                          now)
        del state['pending_exits'][symbol]
        save_state(state)
        return {'symbol': symbol, 'status': 'filled',
                'filled_qty': rec['qty'],
                'filled_avg_price': res.get('filled_avg_price')}
    if broker_status not in TERMINAL_ORDER_STATUSES:
        # Still live at the broker (accepted / partially_filled /
        # pending_cancel after an unconfirmed cancel / unknown):
        # it may fill further, so keep the same client_order_id
        # and let the next run re-read it. Minting a new ID here
        # could double-sell alongside the live order.
        _log_attempt(rec, 'live_%s' % broker_status, now)
        save_state(state)
        return {'symbol': symbol, 'status': 'pending_live_order',
                'filled_qty': rec.get('booked_qty', 0.0),
                'remaining_qty': rec['qty']
                - rec.get('booked_qty', 0.0),
                'escalate': escalation_due(rec, now)}
    # Confirmed terminal (canceled/expired/rejected, or filled for
    # less than the decided quantity): mint a new ID and carry only
    # the unfilled remainder to the next run. A rejection is logged
    # as 'rejected' so escalation_due fires immediately.
    _log_attempt(rec, 'rejected' if broker_status == 'rejected'
                 else 'partial_%s' % broker_status, now)
    rec['attempt'] = rec.get('attempt', 0) + 1
    rec['order_booked_qty'] = 0.0
    rec['order_booked_value'] = 0.0
    rec['client_order_id'] = _exit_client_order_id(
        symbol, rec['deciding_date'], rec['reason'], rec['attempt'])
    save_state(state)
    return {'symbol': symbol, 'status': 'pending_remainder',
            'filled_qty': rec.get('booked_qty', 0.0),
            'remaining_qty': rec['qty'] - rec.get('booked_qty', 0.0),
            'escalate': escalation_due(rec, now)}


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
    # Persist decided exits before anything else (issue #136): the
    # record in state.json is what carries a close-based decision
    # through an outage past the next close, and what makes execution
    # idempotent. This happens even without --execute — recording the
    # decision when made is the point.
    pending_before = json.dumps(state.get('pending_exits', {}),
                                sort_keys=True)
    decisions = reconcile_pending_exits(state, decisions)
    changed = json.dumps(state.get('pending_exits', {}),
                         sort_keys=True) != pending_before
    for sym, upd in updates:
        pos = state['positions'].get(sym)
        if pos is None:
            continue
        if pos.get('hold_days') != upd['hold_days']:
            pos.update(upd)
            changed = True
    for pos in positions.values():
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
        # hold_days on every line (issue #254): TIME exits were
        # unscorable from the public record because it was never
        # printed. Unknown prints as such, never as 0.
        hold = d.get('hold_days')
        hold_s = f"hold_days={hold}" if hold is not None \
            else 'hold_days=unknown'
        if d['action'] == 'EXIT':
            print(f"{d['symbol']:9} EXIT {d['reason']:12} "
                  f"at ${d['exit_px']:.2f}  ({d['qty']:.4f} sh)  "
                  f"{hold_s}")
        else:
            note = f"  [{d['note']}]" if d['note'] else ''
            print(f"{d['symbol']:9} HOLD  {hold_s}{note}")
    if execute:
        for d in decisions:
            if d['action'] != 'EXIT':
                continue
            # Per-symbol isolation (issue #136 review): one symbol's
            # connectivity/API failure must not stop the remaining
            # exits from executing. execute_pending_exit handles its
            # own lookup/submit failures; this is the backstop.
            try:
                res = execute_pending_exit(d['symbol'])
            except (SystemExit, urllib.error.URLError, TimeoutError,
                    OSError) as e:
                print(json.dumps({'symbol': d['symbol'],
                                  'status': 'pending_ambiguous',
                                  'error': str(e)[:200]}))
                print(f"  ESCALATE: {d['symbol']} exit unfilled — "
                      f"see pending_exits attempts in state.json")
                continue
            print(json.dumps(res))
            if res.get('escalate'):
                print(f"  ESCALATE: {d['symbol']} exit unfilled — "
                      f"see pending_exits attempts in state.json")
            if res['status'] == 'filled' \
                    and d['reason'] in ('STOP-ATR', 'STOP-ATR-GAP'):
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
