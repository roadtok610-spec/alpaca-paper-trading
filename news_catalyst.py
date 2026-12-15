#!/usr/bin/env python3
"""News processing (issue #91): freshness scoring, stale-catalyst veto,
analyst-action coverage, digest ranking.

Problem: the #90 pipeline ingests news but applies no timestamp
discipline. The Dec 2 SNAP buy rested on a day-old analyst headline
already in the price (SNAP post-mortem; Dec 4 report §0), and Alpaca
News misses analyst actions entirely (Dec 1 Wells Fargo note — DATA.md).

What this module does (stdlib only, no network, no credentials):
- Classify an item as an analyst action (rating move / price-target
  move / broker + grade words).
- Score a symbol's freshest catalyst and its news_age_hours. The
  veto keys on the freshest item of ANY kind, not the freshest
  analyst/filing item (issue #100): a fresh earnings or court-ruling
  headline is a real catalyst a stale analyst note must not veto.
  The converse trap — a fresh trivial headline laundering a stale
  analyst/filing catalyst into FRESH — is surfaced, not hidden:
  journal_line appends a NOTE naming the stale material catalyst
  whenever FRESH rests on a generic news headline while the
  freshest analyst/filing item is stale. The operator still has to
  judge whether the fresh headline itself is a real catalyst.
- Veto a catalyst older than the threshold, and log a journal-ready
  line carrying news_age_hours at decision time.
- Rank symbols by freshest catalyst, so the digest reads in minutes.

Threshold calibration (default 6h — STALE_CATALYST_HOURS):
- The Dec 4 report's band is 4-6h; 6h is the top of that band.
- The two documented live cases bound it: the META ruling was ~3.5h
  old at the Dec 9 07:04 PT run (published 2026-12-09T11:32:03Z, read
  15:04 UTC) and counts as fresh; the SNAP catalyst was ~26h old at
  the Dec 2 buy (Dec 4 report §0) and counts as stale. Any threshold
  in (3.5h, 26h) separates them; 6h sits in the report's band inside
  that interval. Pinned by test_threshold_separates_the_two_known_cases.
- Walk-forward check (no P&L gradient): joining the 2024-2026 news-gate
  log to the news-sim trades (44 exits, gate row = latest screen day
  before entry) gives avg realized P&L per exit of -$7.10 (0-6h, n=23),
  -$2.85 (6-12h, n=15), +$31.29 (12-24h, n=1), -$3.75 (24-48h, n=5).
  The freshest bucket did worst — the threshold is a PROCESS control
  (a day-old headline is already in the price; news edge decays in
  hours), not a fitted edge. Do not cite the backtest as evidence 6h
  is optimal; re-test after n>=5 vetoed trades accumulate (Dec 4
  report §3c).

Date-only items (8-K filings, FMP grades): they carry a date, no
intraday time. Rule: same-day = FRESH (intraday age unknowable, benefit
of the doubt, flagged date-only); any earlier date = STALE (at a
morning run a yesterday item is >=15h old). The SNAP case is exactly
this: a Dec 1 grade read Dec 2 is stale.

Usage:
  python3 news_catalyst.py SYMBOL [--store news_store.json]
      [--now ISO] [--veto-hours N] [--rank]
  Exit 0 = fresh catalyst, 1 = stale or no catalyst, 2 = error.
  --rank prints the ranked catalyst table for the store's symbols.
"""
import argparse
import datetime
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
STORE_PATH = os.path.join(HERE, 'news_store.json')

STALE_CATALYST_HOURS = 6

# Brokers whose name next to a grade word marks an analyst action.
FIRM_NAMES = [
    'wells fargo', 'morgan stanley', 'goldman sachs', 'jpmorgan',
    'j.p. morgan', 'bofa', 'bank of america', 'citigroup', 'citi',
    'ubs', 'barclays', 'deutsche bank', 'jefferies', 'piper sandler',
    'raymond james', 'keybanc', 'evercore', 'bernstein', 'cowen',
    'rbc capital', 'mizuho', 'truist', 'wedbush', 'needham',
    'oppenheimer', 'stifel', 'canaccord', 'wolfe research',
    'loop capital', 'susquehanna', 'bmo capital', 'td cowen', 'roth',
    'craig-hallum', 'b. riley', 'guggenheim', 'william blair',
    'd.a. davidson', 'benchmark', 'rosenblatt', 'northland',
    'lake street', 'h.c. wainwright', 'cantor fitzgerald', 'btig',
    'cormark', 'national bank', 'scotiabank', 'cibc',
]

GRADE_WORDS = [
    'price target', 'rating', 'overweight', 'underweight', 'outperform',
    'underperform', 'equal weight', 'market perform', 'sector perform',
    'buy rating', 'hold rating', 'sell rating', 'neutral rating',
]

# Rating-move phrasing that marks an analyst action on its own (no
# firm name needed): upgrade/downgrade, initiates coverage, reiterates
# a rating, a price-target move.
_RATING_MOVE_RES = [
    re.compile(r'\b(upgrad|downgrad)(e|es|ed|ing)?\b'),
    re.compile(r'\binitiat\w*\b.{0,25}\b(coverage|rating)\b'),
    re.compile(r'\breiterat\w*\b.{0,30}\b(overweight|underweight|'
               r'outperform|underperform|buy|hold|sell|neutral|'
               r'equal weight|market perform|sector perform|rating)\b'),
    re.compile(r'\bmaintain\w*\b.{0,30}\b(overweight|underweight|'
               r'outperform|underperform|buy|hold|sell|neutral|'
               r'equal weight|market perform|sector perform|rating)\b'),
    re.compile(r'\b(rais|lift|cut|lower|increas|decreas|boost|trim)\w*'
               r'\b.{0,20}\bprice target\b'),
    re.compile(r'\bprice target\b.{0,20}\b(rais|lift|cut|lower|'
               r'increas|decreas|boost|trim)\w*\b'),
    re.compile(r'\b(overweight|underweight|outperform|underperform)\b'),
]


def is_analyst_action(headline, summary=''):
    """True if the headline/summary is an analyst action: a rating move
    or price-target move, or a broker name next to a grade word.
    Company news ('raises guidance', earnings) is not an analyst
    action — 'raises' alone does not count; it needs a price target
    or a broker + grade word."""
    text = '%s %s' % (headline or '', summary or '')
    low = text.lower()
    for rx in _RATING_MOVE_RES:
        if rx.search(low):
            return True
    if any(firm in low for firm in FIRM_NAMES) and \
            any(word in low for word in GRADE_WORDS):
        return True
    return False


def parse_ts(value):
    dt = datetime.datetime.fromisoformat(value.replace('Z', '+00:00'))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt


def fmt_ts(dt):
    return dt.astimezone(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _is_date_only(item):
    # Filings and FMP grades carry a filing_date and no intraday time.
    return bool(item.get('filing_date'))


def age_hours(published, now):
    return (now - published).total_seconds() / 3600.0


def veto_status(age_h, threshold_hours=STALE_CATALYST_HOURS,
                item_date=None, now=None):
    """(status, reason) for a catalyst. age_h is None for date-only
    items, which use the calendar rule instead: same-day is FRESH,
    any earlier date is STALE."""
    if age_h is not None:
        if age_h <= threshold_hours:
            return ('FRESH', '%.1fh old, within the %.1fh veto '
                    'threshold' % (age_h, threshold_hours))
        return ('STALE', '%.1fh old, past the %.1fh veto threshold'
                % (age_h, threshold_hours))
    if item_date is None or now is None:
        return ('UNKNOWN', 'date-only item with no date to judge')
    if item_date == now.date().isoformat():
        return ('FRESH', 'date-only, published today — intraday age '
                'unknown, treated as fresh today only')
    return ('STALE', 'date-only, published %s — at a morning run a '
            'yesterday item is >=15h old' % item_date)


def freshest_catalyst(items, symbol, now):
    """(item, age_hours) for a symbol's freshest catalyst, or
    (None, None). The freshest item by published time wins regardless
    of kind — generic news included (issue #100; see module docstring
    for why analyst/filing items are not preferred). Date-only items
    return age None (their published_at is midnight UTC)."""
    mine = [it for it in items if symbol in (it.get('symbols') or [])]
    if not mine:
        return None, None
    mine.sort(key=lambda it: it.get('published_at') or '')
    best = mine[-1]
    if _is_date_only(best):
        return best, None
    try:
        return best, age_hours(parse_ts(best['published_at']), now)
    except (KeyError, TypeError, ValueError):
        return best, None


def _is_material(item):
    """Analyst/filing catalyst: an analyst or filing item, or a news
    headline that is itself an analyst action. Generic company news
    (earnings, guidance, rulings, share-price colour) is not."""
    if item.get('kind') in ('analyst', 'filing'):
        return True
    return is_analyst_action(item.get('headline'), item.get('summary'))


def _item_status(item, now, threshold_hours):
    """veto_status for one item, date-only aware."""
    if _is_date_only(item):
        return veto_status(None, threshold_hours,
                           item_date=item.get('filing_date'), now=now)
    try:
        age = age_hours(parse_ts(item['published_at']), now)
    except (KeyError, TypeError, ValueError):
        return veto_status(None, threshold_hours,
                           item_date=item.get('filing_date'), now=now)
    return veto_status(age, threshold_hours)


def _stale_material_note(symbol, items, now, threshold_hours):
    """NOTE suffix for journal_line (issue #100), or ''.

    Fires only when the freshest analyst/filing catalyst exists and
    is stale; the caller checks that the FRESH verdict itself rests
    on a generic news headline. Suppressed when ANY material item
    for the symbol is FRESH (issue #139): freshest_catalyst sorts
    date-only items by midnight UTC, so a same-day 8-K can lose to
    a stale timestamped analyst item and the NOTE would otherwise
    claim no fresh analyst/filing catalyst exists."""
    material = [it for it in items if _is_material(it)]
    if any(symbol in (it.get('symbols') or [])
           and _item_status(it, now, threshold_hours)[0] == 'FRESH'
           for it in material):
        return ''
    item, age = freshest_catalyst(material, symbol, now)
    if item is None:
        return ''
    if age is not None:
        status, _ = veto_status(age, threshold_hours)
        when = '%.1fh ago' % age
    else:
        status, _ = veto_status(
            None, threshold_hours,
            item_date=item.get('filing_date'), now=now)
        when = 'date-only %s' % item.get('filing_date')
    if status == 'FRESH':
        return ''
    return (' — NOTE: FRESH rests on a generic news headline; the '
            'freshest analyst/filing catalyst is stale ("%s", %s) — '
            'do not buy on that stale catalyst'
            % (item['headline'], when))


def rank_symbols(items, symbols, now,
                 threshold_hours=STALE_CATALYST_HOURS):
    """Rank symbols by freshest catalyst: FRESH first (youngest age
    first; same-day date-only after timestamped fresh), then STALE,
    then no catalyst. Returns [(symbol, item, age_hours, status)]."""
    ranked = []
    for idx, sym in enumerate(symbols):
        item, age = freshest_catalyst(items, sym, now)
        if item is None:
            ranked.append((2, float('inf'), idx, sym, None, None,
                           'NONE'))
            continue
        if age is not None:
            status, _ = veto_status(age, threshold_hours)
        else:
            status, _ = veto_status(
                None, threshold_hours,
                item_date=item.get('filing_date'), now=now)
        group = 0 if status == 'FRESH' else 1
        sort_age = age if age is not None else float('inf')
        ranked.append((group, sort_age, idx, sym, item, age, status))
    ranked.sort(key=lambda r: (r[0], r[1], r[2]))
    return [(sym, item, age, status)
            for (_g, _a, _i, sym, item, age, status) in ranked]


def _kind_label(item):
    return '8-K' if item.get('kind') == 'filing' else item.get('kind',
                                                              'news')


def journal_line(symbol, items, now,
                 threshold_hours=STALE_CATALYST_HOURS):
    """One journal-ready line for a symbol's catalyst at decision time,
    always carrying news_age_hours (or n/a for date-only items)."""
    item, age = freshest_catalyst(items, symbol, now)
    if item is None:
        return ('%s catalyst: no catalyst in the store — no buy on '
                'news' % symbol)
    if age is not None:
        status, _ = veto_status(age, threshold_hours)
        verdict = 'FRESH' if status == 'FRESH' else \
            'STALE, VETO: do not buy on this catalyst'
        line = ('%s catalyst: "%s" (%s, %.1fh ago, '
                'news_age_hours=%.1f) — %s'
                % (symbol, item['headline'], _kind_label(item), age,
                   age, verdict))
        if status == 'FRESH' and not _is_material(item):
            line += _stale_material_note(symbol, items, now,
                                         threshold_hours)
        return line
    status, _ = veto_status(None, threshold_hours,
                            item_date=item.get('filing_date'), now=now)
    verdict = 'FRESH' if status == 'FRESH' else \
        'STALE, VETO: do not buy on this catalyst'
    line = ('%s catalyst: "%s" (%s, date-only %s, '
            'news_age_hours=n/a) — %s'
            % (symbol, item['headline'], _kind_label(item),
               item.get('filing_date'), verdict))
    if status == 'FRESH' and not _is_material(item):
        line += _stale_material_note(symbol, items, now,
                                     threshold_hours)
    return line


def load_store(path):
    with open(path) as f:
        return json.load(f)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('symbol', nargs='?', default='',
                    help='symbol to score (ignored with --rank)')
    ap.add_argument('--store', default=STORE_PATH)
    ap.add_argument('--now', default='',
                    help='decision time (ISO, default: now UTC)')
    ap.add_argument('--veto-hours', type=float,
                    default=STALE_CATALYST_HOURS)
    ap.add_argument('--rank', action='store_true',
                    help='print the ranked catalyst table for the '
                    "store's symbols instead of one symbol's line")
    args = ap.parse_args()

    now = parse_ts(args.now) if args.now else \
        datetime.datetime.now(datetime.timezone.utc)
    try:
        store = load_store(args.store)
    except (OSError, ValueError) as e:
        print('ERROR: cannot read store %s: %s' % (args.store, e),
              file=sys.stderr)
        raise SystemExit(2) from None
    items = list(store.get('items', {}).values())

    if args.rank:
        symbols = sorted({s for it in items
                          for s in (it.get('symbols') or [])})
        for n, (sym, item, age, status) in enumerate(
                rank_symbols(items, symbols, now, args.veto_hours), 1):
            if item is None:
                print('%d. %s — no catalyst' % (n, sym))
            elif age is not None:
                print('%d. %s — "%s" (%.1fh ago) — %s'
                      % (n, sym, item['headline'], age, status))
            else:
                print('%d. %s — "%s" (date-only %s) — %s'
                      % (n, sym, item['headline'],
                         item.get('filing_date'), status))
        raise SystemExit(0)

    if not args.symbol:
        print('ERROR: give a symbol, or --rank', file=sys.stderr)
        raise SystemExit(2)
    sym = args.symbol.strip().upper()
    print(journal_line(sym, items, now, args.veto_hours))
    _item, age = freshest_catalyst(items, sym, now)
    if _item is None:
        raise SystemExit(1)
    if age is not None:
        status, _ = veto_status(age, args.veto_hours)
    else:
        status, _ = veto_status(None, args.veto_hours,
                                item_date=_item.get('filing_date'),
                                now=now)
    raise SystemExit(0 if status == 'FRESH' else 1)


if __name__ == '__main__':
    main()
