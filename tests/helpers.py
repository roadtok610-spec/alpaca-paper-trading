"""Shared fakes and builders for the trade.py test suite.

Everything here is offline: no network, no orders, no live state.json.
Tests replace trade.load_state / trade.save_state with FakeState and
trade.api / trade.snapshots with the fakes below, so the suite can run
anywhere with only the standard library:

    python3 -m unittest discover -s tests -t .    # from the repo root
"""
import datetime
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import trade  # noqa: E402

# Point STATE at a scratch path for the whole suite: decision-record
# emission (issue #254) writes beside STATE, and no test may write
# into the live checkout. Tests that exercise save_state itself
# patch trade.STATE explicitly (test_issue174_save_state).
import tempfile as _tempfile
trade.STATE = os.path.join(_tempfile.mkdtemp(prefix='alpaca-tests-'),
                           'state.json')


def bar(date, o=100.0, h=110.0, l=90.0, c=100.0, v=1000):
    """One daily bar dict, as returned by trade.bars()."""
    return {'t': date + 'T00:00:00Z', 'o': o, 'h': h, 'l': l, 'c': c,
            'v': v}


def date_range(start, n):
    d0 = datetime.date.fromisoformat(start)
    return [(d0 + datetime.timedelta(days=i)).isoformat()
            for i in range(n)]


def flat_bars(start, n, **kw):
    """n consecutive daily bars, identical except for the date."""
    return [bar(d, **kw) for d in date_range(start, n)]


def stock_position(**over):
    """A D1 shell position: entry $100, stop $60 (entry - 2*ATR14 with
    ATR14 = $20 on flat bars), entered 2026-12-01. The `chand` field is
    a legacy value from before issue #30 removed the Chandelier exit;
    the shell ignores it."""
    pos = {'qty': 3.0, 'avg_cost': 100.0, 'entry': 100.0,
           'entry_date': '2026-12-01', 'stop': 60.0, 'chand': 50.0,
           'hold_days': 0, 'kind': 'stock', 'score': 4}
    pos.update(over)
    return pos


class FakeState:
    """In-memory stand-in for trade.load_state / trade.save_state.

    load() always returns the same dict object, so mutations made by the
    code under test (e.g. _book_fill) are visible to later loads, exactly
    as with the real state.json round-trip.
    """

    def __init__(self, state=None):
        self.state = state if state is not None else {
            'cash': 1987.29, 'positions': {}, 'started': '2026-12-01',
            'virtual_budget': 2000}
        self.saves = 0

    def load(self):
        return self.state

    def save(self, state):
        self.saves += 1
        self.state = state


class FakeAlpaca:
    """Scripted stand-in for trade.api.

    POST /v2/orders returns ord-1, ord-2, ... in order. GET
    /v2/orders/<id> pops the next queued response for that id, so a test
    scripts the exact poll sequence _wait_fill will see. DELETE records
    the cancelled order id.
    """

    def __init__(self):
        self.posts = []
        self.deletes = []
        self.gets = {}
        self.raise_on_sell_post = False

    def api(self, path, method='GET', body=None):
        if method == 'POST' and path == '/v2/orders':
            self.posts.append(dict(body))
            if self.raise_on_sell_post and body.get('side') == 'sell':
                raise SystemExit('unwind order rejected (simulated)')
            return {'id': 'ord-%d' % len(self.posts)}
        if method == 'GET' and path.startswith('/v2/orders/'):
            oid = path.rsplit('/', 1)[-1]
            return self.gets[oid].pop(0)
        if method == 'DELETE' and path.startswith('/v2/orders/'):
            self.deletes.append(path.rsplit('/', 1)[-1])
            return {}
        raise AssertionError('unexpected api call: %s %s' % (method, path))

    def queue_get(self, oid, responses):
        self.gets[oid] = list(responses)
