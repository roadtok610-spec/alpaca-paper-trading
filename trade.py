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
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

TOOLS = os.path.expanduser('~/TOOLS.md')
STATE = os.path.expanduser('~/workspace/alpaca/state.json')
PAPER_HOST = 'paper-api.alpaca.markets'
DATA_HOST = 'https://data.alpaca.markets'


def creds():
    text = open(TOOLS).read()
    key = re.search(r'^Key:\s*(\S+)', text, re.M).group(1)
    secret = re.search(r'^Secret:\s*(\S+)', text, re.M).group(1)
    endpoint = re.search(r'^endpoint:\s*(\S+)', text, re.M).group(1).rstrip('/')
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
        path = (f'/v1beta3/crypto/us/bars?symbols='
                f'{urllib.parse.quote(symbol)}'
                f'&timeframe=1Day&limit=30&start={start}')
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


def place_order(symbol, side, qty=None, notional=None, limit_price=None,
                tif='day'):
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
    # Wait for a fill, then update the virtual book.
    filled_qty, filled_avg = 0.0, None
    for _ in range(15):
        time.sleep(2)
        order = api(f'/v2/orders/{oid}')
        if order['status'] == 'filled':
            filled_qty = float(order['filled_qty'])
            filled_avg = float(order['filled_avg_price'])
            break
        if order['status'] in ('canceled', 'expired', 'rejected'):
            break
    else:
        api(f'/v2/orders/{oid}', 'DELETE')
        order = api(f'/v2/orders/{oid}')
    if order['status'] != 'filled':
        return {'id': oid, 'status': order['status'], 'filled_qty': 0}
    state = load_state()
    cost = filled_qty * filled_avg
    pos = state['positions'].get(symbol, {'qty': 0.0, 'avg_cost': 0.0})
    if side == 'buy':
        if cost > state['cash'] + 0.01:
            # Should not happen (checked before submit); unwind by selling.
            api('/v2/orders', 'POST', {'symbol': symbol, 'side': 'sell',
                                        'qty': filled_qty, 'type': 'market',
                                        'time_in_force': 'day'})
            return {'id': oid, 'status': 'over_budget_unwound',
                    'filled_qty': filled_qty}
        new_qty = pos['qty'] + filled_qty
        pos['avg_cost'] = ((pos['qty'] * pos['avg_cost'] + cost) / new_qty
                           if new_qty else 0.0)
        pos['qty'] = new_qty
        state['cash'] -= cost
    else:
        pos['qty'] -= filled_qty
        state['cash'] += cost
    if pos['qty'] <= 0.0001:
        state['positions'].pop(symbol, None)
    else:
        state['positions'][symbol] = pos
    save_state(state)
    return {'id': oid, 'status': 'filled', 'filled_qty': filled_qty,
            'filled_avg_price': filled_avg, 'virtual_cash': state['cash']}


def check_budget(symbol, side, qty=None, notional=None):
    """Refuse orders that would breach the $2,000 virtual budget."""
    state = load_state()
    if side == 'sell':
        return
    if notional is not None:
        cost = notional
    else:
        snap = snapshots([symbol])
        price = snap[symbol]['latestTrade']['p']
        cost = qty * price
    if cost > state['cash'] - 150:
        raise SystemExit(
            f'over virtual budget: cost ${cost:.2f} vs virtual cash '
            f'${state["cash"]:.2f} (keep $150 reserve)')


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


if __name__ == '__main__':
    main()
