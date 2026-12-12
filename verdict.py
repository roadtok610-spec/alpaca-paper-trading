#!/usr/bin/env python3
"""Realized-first verdicts for backtest reports (issue #18).

Every backtest report used to lead with final value ($2,000 -> $X), which
marks open positions at their last close — so a system that never sells
looks like a winner. The Jan 2024–Dec 2026 score-only baseline's +19.40%
headline was mostly unrealized: four Jan-2024 positions rode the bull
market to Dec 2026 still open, while the realized trading record was
negative (-$145.12 on 20 closed positions).

This module is the shared harness all backtest scripts use, so every
report leads with the same figures computed the same way:

  compute_verdict(...)   — one verdict dict from a simulation result
  headline_lines(...)    — the realized-first markdown block for a report
  rescore_trades_csv(...) — the same verdict rebuilt from a trades CSV,
    for re-scoring runs whose simulation is not re-executed

Definitions (all dollars, all from the same run):
  realized_closed — P&L of fully closed positions (trims included)
  banked_open     — trim P&L already banked on still-open positions
  realized        — realized_closed + banked_open: cash actually banked
  unrealized      — sum over open positions of qty * (last close - entry)
  final value     — start cash + realized + unrealized (identity; the
                    residual is reported so a broken run is visible)
  avg deployed    — mean end-of-day cost basis of open positions, as a
                    fraction of starting cash (what fraction of the window
                    the cash was actually working). A buy counts from its
                    execution date, not the decision date: the simulate
                    loops record only positions with entry_date <= the
                    day, and the CSV rebuild applies events on their
                    date — so the two series agree exactly.
  days in market  — trading days with any position open

Stdlib only, no network, no orders, no live state.
"""

EXIT_ACTIONS = frozenset({
    'STOP', 'STOP-GAP', 'STOP-ATR', 'STOP-ATR-GAP', 'CHAND', 'CHAND-GAP',
    'TIME-10', 'TIME-21', 'TP5', 'PROFIT',
})
TRIM_ACTIONS = frozenset({'TRIM'})


def _money(x):
    return f'${x:,.2f}'


def _signed(x):
    return f'${x:+,.2f}'


def compute_verdict(start_cash, end_val, closed, open_positions, last_close,
                    deployed_cost):
    """Verdict dict from a simulation result.

    closed: iterable of dicts with 'realized' (each closed position's
        total realized P&L, trims included).
    open_positions: mapping sym -> dict with 'qty', 'entry', 'realized'
        (trim P&L banked so far, 0.0 when the rules have no trims).
    last_close: mapping sym -> most recent close (mark-to-market).
    deployed_cost: sequence of end-of-day cost-basis floats, one per
        trading day, in order (same point in the day as the equity mark).
    """
    closed = list(closed)
    realized_closed = sum(c['realized'] for c in closed)
    banked_open = sum(p['realized'] for p in open_positions.values())
    realized = realized_closed + banked_open
    unrealized = sum(
        p['qty'] * (last_close.get(sym, p['entry']) - p['entry'])
        for sym, p in open_positions.items())
    n_days = len(deployed_cost)
    avg_deployed = (sum(deployed_cost) / n_days) if n_days else 0.0
    days_in_market = sum(1 for v in deployed_cost if v > 0)
    return {
        'start_cash': start_cash,
        'end_val': end_val,
        'final_value': end_val,
        'total_return': end_val / start_cash - 1,
        'realized_closed': realized_closed,
        'banked_open': banked_open,
        'realized': realized,
        'realized_return': realized / start_cash,
        'unrealized': unrealized,
        'unrealized_return': unrealized / start_cash,
        'n_closed': len(closed),
        'n_open': len(open_positions),
        'avg_deployed': avg_deployed,
        'avg_deployed_frac': avg_deployed / start_cash if start_cash else 0.0,
        'days_in_market': days_in_market,
        'n_days': n_days,
        'days_in_market_frac': days_in_market / n_days if n_days else 0.0,
        # Identity check: final - start == realized + unrealized. Should
        # be ~0 (float dust); a large residual means the run's books
        # don't balance and the report must not be trusted.
        'residual': (end_val - start_cash) - (realized + unrealized),
    }


def headline_lines(v, start_cash):
    """Markdown lines for a realized-first headline block.

    Leads with realized P&L and realized return; final value is secondary
    with the unrealized portion broken out; then capital deployed.
    """
    lines = []
    n = v['n_closed']
    detail = (f'{_signed(v["realized_closed"])} from {n} closed '
              f'position{"s" if n != 1 else ""}')
    if v['banked_open']:
        detail += (f'; {_signed(v["banked_open"])} banked from trims on '
                   f'still-open positions')
    lines.append(
        f'- Realized P&L: **{_signed(v["realized"])}** '
        f'({v["realized_return"] * 100:+.2f}% on '
        f'{_money(start_cash)}) — cash actually banked by trading: '
        f'{detail}')
    if v['n_open']:
        lines.append(
            f'- Final value: {_money(v["final_value"])} '
            f'({v["total_return"] * 100:+.2f}%), of which '
            f'{_signed(v["unrealized"])} unrealized in {v["n_open"]} open '
            f'position{"s" if v["n_open"] != 1 else ""} '
            f'(marked at last close)')
    else:
        lines.append(
            f'- Final value: {_money(v["final_value"])} '
            f'({v["total_return"] * 100:+.2f}%), fully realized '
            f'(no open positions)')
    lines.append(
        f'- Capital deployed: on average {_money(v["avg_deployed"])} '
        f'({v["avg_deployed_frac"] * 100:.1f}% of '
        f'{_money(start_cash)}) working; positions open '
        f'{v["days_in_market"]}/{v["n_days"]} trading days '
        f'({v["days_in_market_frac"] * 100:.1f}%)')
    return lines


def rescore_trades_csv(path, start_cash, end_val, trading_days):
    """Rebuild a verdict from a trades CSV plus the trading calendar.

    The CSV is the trade log a backtest script wrote (columns: date,
    symbol, action, qty, price, notional, realized_pnl_usd, entry_date,
    entry_price, ...). No simulation is re-run: realized P&L is the sum
    of realized_pnl_usd over non-BUY events (exit legs plus trims), and
    the deployed series is rebuilt from the event stream at cost basis.

    trading_days: sorted list of trading-day date strings covering the
    run's window (e.g. the SPY dates from the bars cache). End-of-day
    cost basis is recorded after each day's events, the same point the
    live simulate() marks to market.

    Unrealized comes from the identity final - start == realized +
    unrealized, because the CSV carries no last closes for open
    positions; residual is therefore 0.0 by construction here.
    """
    import csv

    with open(path, newline='') as f:
        rows = list(csv.DictReader(f))
    events_by_date = {}
    for r in rows:
        events_by_date.setdefault(r['date'], []).append(r)

    open_pos = {}   # sym -> {'qty', 'entry', 'realized'}
    closed_realized = {}  # (sym, entry_date) -> total realized P&L
    n_buys = 0
    realized = 0.0
    for r in rows:
        action = r['action']
        if action == 'BUY':
            n_buys += 1
            open_pos[r['symbol']] = {
                'qty': float(r['qty']),
                'entry': float(r['entry_price']),
                'realized': 0.0,
            }
            continue
        pnl = float(r['realized_pnl_usd'])
        realized += pnl
        key = (r['symbol'], r['entry_date'])
        if action in TRIM_ACTIONS:
            pos = open_pos.get(r['symbol'])
            if pos is not None:
                trim_qty = float(r['qty'])
                pos['qty'] -= trim_qty
                pos['realized'] += pnl
        elif action in EXIT_ACTIONS:
            pos = open_pos.pop(r['symbol'], None)
            total = pnl + (pos['realized'] if pos else 0.0)
            closed_realized[key] = total
        # An action outside BUY / TRIM / EXIT_ACTIONS is not a known
        # close: its P&L is counted in `realized` above but in neither
        # split, so the guard below raises instead of misreporting.

    banked_open = sum(p['realized'] for p in open_pos.values())
    realized_closed = sum(closed_realized.values())
    # realized (sum of all non-BUY event P&L) must equal the split sum;
    # a mismatch means the log is malformed (e.g. a trim with no open
    # position), so fail loudly instead of misreporting.
    realized_split = realized_closed + banked_open
    if abs(realized - realized_split) > 0.01:
        raise ValueError(
            f'{path}: event P&L sum ${realized:+.2f} != closed + banked '
            f'${realized_split:+.2f}; log is malformed')
    unrealized = (end_val - start_cash) - realized_split
    wins = sum(1 for x in closed_realized.values() if x > 0)

    deployed_cost = []
    # Rebuild cost basis day by day; events apply on their date, in file
    # order, before the end-of-day reading.
    live = {}  # sym -> cost
    pending = sorted(events_by_date)
    pi = 0
    for d in trading_days:
        while pi < len(pending) and pending[pi] <= d:
            for r in events_by_date[pending[pi]]:
                if r['action'] == 'BUY':
                    live[r['symbol']] = float(r['notional'])
                elif r['action'] in TRIM_ACTIONS:
                    if r['symbol'] in live:
                        live[r['symbol']] -= (
                            float(r['qty']) * float(r['entry_price']))
                elif r['action'] in EXIT_ACTIONS:
                    live.pop(r['symbol'], None)
            pi += 1
        deployed_cost.append(sum(live.values()))

    n_days = len(trading_days)
    avg_deployed = (sum(deployed_cost) / n_days) if n_days else 0.0
    days_in_market = sum(1 for x in deployed_cost if x > 0)
    return {
        'start_cash': start_cash,
        'end_val': end_val,
        'final_value': end_val,
        'total_return': end_val / start_cash - 1,
        'realized_closed': realized_closed,
        'banked_open': banked_open,
        'realized': realized_split,
        'realized_return': realized_split / start_cash,
        'unrealized': unrealized,
        'unrealized_return': unrealized / start_cash,
        'n_closed': len(closed_realized),
        'n_open': len(open_pos),
        'n_buys': n_buys,
        'wins': wins,
        'win_rate': wins / len(closed_realized) if closed_realized else 0.0,
        'avg_deployed': avg_deployed,
        'avg_deployed_frac': avg_deployed / start_cash if start_cash else 0.0,
        'days_in_market': days_in_market,
        'n_days': n_days,
        'days_in_market_frac': days_in_market / n_days if n_days else 0.0,
        'residual': 0.0,
    }


def classify_cost_verdict(d1_base, d1_2x, va_base, va_2x):
    """SURVIVES / MARGINAL / DOES NOT SURVIVE for a cost re-score.

    The issue #32 verdict rules, verbatim from
    `backtest-issue32-costs.md:82-86` — the #32 report, which the
    #32 driver appends results to. Issue #32 itself never stated
    these thresholds (the gap issue #60 corrects: PR #55's body
    claimed they had been pre-registered in issue #32 itself). This
    function is their canonical home, so a later report cannot
    restate them from memory:
    call it instead of copying the thresholds into a driver.

    - SURVIVES if net realized P&L > 0 for both D1 and V-A at the
      base case AND at the 2x stress.
    - MARGINAL if net realized P&L > 0 at the base case but <= 0 at
      the 2x stress for either variant.
    - DOES NOT SURVIVE if net realized P&L <= 0 at the base case
      for either variant.

    Arguments are net realized P&L in dollars: D1 base, D1 2x stress,
    V-A base, V-A 2x stress. Exactly 0 counts as <= 0.
    """
    if d1_base <= 0 or va_base <= 0:
        return 'DOES NOT SURVIVE'
    if d1_2x <= 0 or va_2x <= 0:
        return 'MARGINAL'
    return 'SURVIVES'
