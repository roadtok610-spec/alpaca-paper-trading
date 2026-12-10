#!/usr/bin/env python3
"""Live news ingestion pipeline (issue #90).

Problem: the live code fetches no news at all; each hourly run does at
most 3 ad-hoc searches. Coverage is shallow and inconsistent across
runs. Evidence: Dec 9 META — the 07:04 run found the same-day EU
General Court ruling (T-8/24) and passed, but the 08:04 run's searches
missed it and bought (journal 2026-12-09). Dec 1 SNAP — Alpaca News
missed the Wells Fargo note that drove the buy. News edge decays in
hours, so the bottleneck is the pipeline, not the decision logic.

What this does: one scheduled ingest (hourly) pulls fresh items for
holdings + screen leaders (a bounded universe slice) from the Alpaca
News API, supplements with EDGAR 8-K filings where cheap, timestamps
each item with its published time, stores it in news_store.json next to
the bars cache, and writes news_digest.md — the hourly digest the
trading run reads instead of searching. One fetch serves all runs in
the hour; bounded API calls.

Sources:
- Alpaca News API (/v1beta1/news, data.alpaca.markets): the same feed
  the news-gate backtest uses (backtest_walkforward_news.py). One call
  covers all symbols (limit 50/page, paginated); the 48h window is
  filtered in code, not just by the API's start/end.
- EDGAR 8-K (edgar_filings.py, issue #9): per-symbol submissions call,
  cached to edgar_filings_cache.json — only symbols not yet cached cost
  a call. Crypto pairs have no 8-Ks and are skipped. Filing dates carry
  no intraday time, so the window is applied at date granularity.

API-call / cost budget (per ingest run, hourly):
- Alpaca News: 1 call per page, almost always 1 page for a slice of
  <= ~30 symbols; hard cap 500 articles. The free paper account's
  data API allows 200 req/min; one call an hour is noise.
- EDGAR: at most 1 submissions call per uncached symbol (SEC asks for
  <= 10 req/s; edgar_filings sleeps 0.12s between calls). Cached
  symbols cost 0 calls.
- No orders, no live-rule change — the digest informs the existing
  research step (STRATEGY.md). Keys come from ~/TOOLS.md via trade.py;
  nothing secret is printed or stored.

Coverage check (acceptance criterion, verified live Dec 9, 2026; see
DATA.md): the Dec 9 META ruling (EU General Court T-8/24) IS captured
by the Alpaca feed; the Dec 1 Wells Fargo SNAP note is NOT — analyst
actions are the known gap, documented in DATA.md and owned by issue
#91 (news processing / analyst-action coverage).

Usage:
  python3 news_ingest.py [--symbols A,B,C] [--watchlist FILE]
      [--state PATH | --no-state] [--start ISO] [--end ISO]
      [--store PATH] [--digest PATH] [--digest-only] [--no-edgar]
Symbols default to the holdings in state.json (next to this script).
--start/--end override the window (default: last 48h); they exist for
backfills and for the coverage check above. --digest-only regenerates
the digest from the store without fetching.
"""
import argparse
import datetime
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import edgar_filings  # noqa: E402
import trade  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
STORE_PATH = os.path.join(HERE, 'news_store.json')
DIGEST_PATH = os.path.join(HERE, 'news_digest.md')
STATE_PATH = os.path.join(HERE, 'state.json')

NEWS_WINDOW_HOURS = 48
STORE_PRUNE_DAYS = 7
NEWS_LIMIT = 50
MAX_ARTICLES = 500
DIGEST_SUMMARY_CHARS = 200


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def parse_ts(value):
    """ISO timestamp -> aware UTC datetime. Naive input is read as UTC."""
    dt = datetime.datetime.fromisoformat(value.replace('Z', '+00:00'))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt


def fmt_ts(dt):
    return dt.astimezone(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def age_hours(published, now):
    return (now - published).total_seconds() / 3600.0


# --- Live Alpaca News fetch -------------------------------------------

def _news_req(url, tries=3):
    """GET with 429 retry (sleep 30s, up to 3 tries, then abort)."""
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
                log(f'  news API 429, sleeping 30s '
                    f'(attempt {attempt + 1}/{tries})')
                time.sleep(30)
                continue
            raise SystemExit(f'news API {url} -> {e.code}: '
                             f'{e.read().decode()[:300]}')


def fetch_news_live(symbols, start, end):
    """Articles for `symbols` over [start, end]. Returns (articles, calls).

    One call covers all symbols; follows next_page_token, limit 50/page,
    hard cap 500 articles. Raises SystemExit on HTTP failure (after
    429 retries) — a failed fetch must not clobber a good digest.
    """
    articles = []
    calls = 0
    token = None
    start_s = fmt_ts(start)
    end_s = fmt_ts(end)
    while True:
        path = ('/v1beta1/news?symbols='
                + urllib.parse.quote(','.join(sorted(symbols)))
                + '&start=' + urllib.parse.quote(start_s)
                + '&end=' + urllib.parse.quote(end_s)
                + f'&limit={NEWS_LIMIT}&sort=desc')
        if token:
            path += '&page_token=' + urllib.parse.quote(token)
        data = _news_req(trade.DATA_HOST + path)
        calls += 1
        articles.extend(data.get('news', []) or [])
        token = data.get('next_page_token')
        if not token or len(articles) >= MAX_ARTICLES:
            break
        time.sleep(0.2)  # stay well under 200 req/min
    return articles, calls


# --- Normalization ------------------------------------------------------

def normalize_article(a, now):
    """An Alpaca News article -> a store item (stable id, published time)."""
    return {
        'id': 'news:%s' % a.get('id'),
        'kind': 'news',
        'headline': a.get('headline') or '(no headline)',
        'summary': a.get('summary') or '',
        'url': a.get('url') or '',
        'source': a.get('source') or '',
        'published_at': a.get('created_at') or fmt_ts(now),
        'symbols': list(a.get('symbols') or []),
        'fetched_at': fmt_ts(now),
    }


def normalize_filing(sym, filing, cik):
    """An 8-K filing -> a store item. Filing dates carry no intraday
    time, so published_at is the filing date at 00:00 UTC and the digest
    renders the date, not an age."""
    accession = filing.get('accession') or ''
    doc = filing.get('doc') or ''
    url = ('https://www.sec.gov/Archives/edgar/data/%s/%s/%s'
           % (cik, accession.replace('-', ''), doc)) if cik else ''
    return {
        'id': 'edgar:%s' % accession,
        'kind': 'filing',
        'headline': '8-K filed %s' % filing.get('date'),
        'summary': '',
        'url': url,
        'source': 'edgar',
        'published_at': '%sT00:00:00Z' % filing.get('date'),
        'filing_date': filing.get('date'),
        'symbols': [sym],
        'fetched_at': fmt_ts(datetime.datetime.now(datetime.timezone.utc)),
    }


def is_fresh(item, start, end):
    """In-window check. News uses exact timestamps; filings use date
    granularity (filing dates carry no time), matching
    edgar_filings.fresh_filings."""
    if item.get('kind') == 'filing':
        d = item.get('filing_date')
        return bool(d) and start.date() <= datetime.date.fromisoformat(d) \
            <= end.date()
    try:
        t = parse_ts(item['published_at'])
    except (KeyError, TypeError, ValueError):
        return False
    return start <= t <= end


# --- Store --------------------------------------------------------------

def load_store(path):
    if os.path.exists(path):
        with open(path) as f:
            return json.load(f)
    return {'meta': {}, 'items': {}}


def save_store(store, path):
    tmp = path + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(store, f)
    os.replace(tmp, path)


def prune_store(store, now, prune_days=STORE_PRUNE_DAYS):
    """Drop items published more than prune_days ago. Returns the number
    dropped. Pruning is by published time, so a backfilled old item does
    not linger in the store."""
    cutoff = now - datetime.timedelta(days=prune_days)
    keep = {}
    dropped = 0
    for key, item in store.get('items', {}).items():
        try:
            t = parse_ts(item['published_at'])
        except (KeyError, TypeError, ValueError):
            t = None
        if t is not None and t < cutoff:
            dropped += 1
        else:
            keep[key] = item
    store['items'] = keep
    return dropped


# --- Digest ---------------------------------------------------------------

def _digest_line(item, now):
    pub = item['published_at']
    if item.get('kind') == 'filing':
        when = '%s (date only — filings carry no intraday time)' \
            % item.get('filing_date')
        tag = '**[8-K]** '
    else:
        when = '%s (%.1fh ago)' % (pub, age_hours(parse_ts(pub), now))
        tag = ''
    line = '- %s**%s** — %s — %s' % (
        tag, item['headline'], when,
        item['source'] or 'unknown source')
    if item.get('url'):
        line += ' — %s' % item['url']
    summary = (item.get('summary') or '').strip()
    if summary:
        if len(summary) > DIGEST_SUMMARY_CHARS:
            summary = summary[:DIGEST_SUMMARY_CHARS] + '…'
        line += '\n  > %s' % summary
    return line


def write_digest(store, symbols, start, end, now, path, stats):
    """The hourly digest: per-symbol fresh items (newest first) with
    published timestamps and ages, or an explicit 'no fresh items' line
    — a symbol with nothing fresh must say so, so the reader can tell
    'checked, nothing fresh' from 'not checked'."""
    items = list(store.get('items', {}).values())
    lines = ['# News digest',
             '- Ingested: %s' % fmt_ts(now),
             '- Window: %s → %s (last %d hours)'
             % (fmt_ts(start), fmt_ts(end),
                round((end - start).total_seconds() / 3600)),
             '- Symbols: %s' % ', '.join(symbols),
             '- News API calls: %d — %d fresh items, %d new to store'
             % (stats['api_calls'], stats['fresh_items'],
                stats['new_items']),
             '- EDGAR 8-K: %d symbols checked, %d fresh filings'
             % (stats['edgar_checked'], stats['fresh_filings']),
             '- Store: %d items (pruned to last %d days)'
             % (stats['total_items'], STORE_PRUNE_DAYS),
             '- Coverage note: the Alpaca feed misses most analyst '
             'actions (issue #91) — "no fresh items" means no fresh '
             'feed/8-K item, not "no analyst news".',
             '']
    for sym in symbols:
        fresh = [it for it in items
                 if sym in (it.get('symbols') or [])
                 and is_fresh(it, start, end)]
        fresh.sort(key=lambda it: it['published_at'], reverse=True)
        if fresh:
            news_ages = [age_hours(parse_ts(it['published_at']), now)
                         for it in fresh if it.get('kind') != 'filing']
            age_note = (' (newest %.1fh ago)' % min(news_ages)) \
                if news_ages else ''
            lines.append('## %s — %d fresh item%s%s'
                         % (sym, len(fresh),
                            's' if len(fresh) != 1 else '', age_note))
            for it in fresh:
                lines.append(_digest_line(it, now))
        else:
            lines.append('## %s' % sym)
            lines.append('- No fresh items in the last %d hours '
                         '(news + 8-K checked).'
                         % round((end - start).total_seconds() / 3600))
        lines.append('')
    tmp = path + '.tmp'
    with open(tmp, 'w') as f:
        f.write('\n'.join(lines))
    os.replace(tmp, path)


# --- Ingest -----------------------------------------------------------------

def holdings_from_state(state_path=STATE_PATH):
    """Holding symbols from state.json, sorted. [] when the file is
    missing or unreadable — the ingest still runs on --symbols."""
    try:
        with open(state_path) as f:
            state = json.load(f)
        return sorted((state.get('positions') or {}).keys())
    except (OSError, ValueError) as e:
        log(f'  note: cannot read holdings from {state_path}: {e}')
        return []


def ingest(symbols, store_path=STORE_PATH, digest_path=DIGEST_PATH,
           now=None, news_fetcher=None, edgar_cache=None,
           edgar_fetcher=None, window_hours=NEWS_WINDOW_HOURS,
           start=None, end=None, digest_only=False,
           prune_days=STORE_PRUNE_DAYS, skip_edgar=False):
    """Fetch, store, digest. Returns a stats dict.

    `news_fetcher(symbols, start, end)` -> (articles, n_calls); default
    is the live Alpaca News call. `edgar_fetcher(sym, start, end,
    cache)` -> fresh filings; default is edgar_filings.fresh_filings.
    Both are injectable so tests run offline. A fetcher failure
    propagates and nothing is written — a failed fetch must not clobber
    a good digest.
    """
    now = now or datetime.datetime.now(datetime.timezone.utc)
    end = end or now
    start = start or (end - datetime.timedelta(hours=window_hours))
    symbols = sorted(set(symbols))
    store = load_store(store_path)
    stats = {'symbols': symbols, 'api_calls': 0, 'edgar_checked': 0,
             'fresh_filings': 0, 'new_items': 0, 'fresh_items': 0,
             'total_items': len(store.get('items', {}))}
    if not digest_only:
        if news_fetcher is None:
            news_fetcher = fetch_news_live
        articles, calls = news_fetcher(symbols, start, end)
        stats['api_calls'] = calls
        for a in articles:
            item = normalize_article(a, now)
            if item['id'] not in store['items']:
                stats['new_items'] += 1
            store['items'][item['id']] = item
        if not skip_edgar:
            if edgar_cache is None:
                edgar_cache = edgar_filings.load_cache()
            if edgar_fetcher is None:
                edgar_fetcher = edgar_filings.fresh_filings
            for sym in symbols:
                if '/' in sym:
                    continue  # crypto — no SEC filings
                stats['edgar_checked'] += 1
                filings = edgar_fetcher(sym, start, end, edgar_cache)
                cik = (edgar_cache.get(sym) or {}).get('cik')
                for filing in filings:
                    item = normalize_filing(sym, filing, cik)
                    if item['id'] not in store['items']:
                        stats['new_items'] += 1
                    store['items'][item['id']] = item
                    stats['fresh_filings'] += 1
        prune_store(store, now, prune_days)
        save_store(store, store_path)
    stats['total_items'] = len(store.get('items', {}))
    stats['fresh_items'] = sum(
        1 for it in store['items'].values()
        if any(s in (it.get('symbols') or []) for s in symbols)
        and is_fresh(it, start, end))
    write_digest(store, symbols, start, end, now, digest_path, stats)
    return stats


def load_watchlist(path):
    syms = []
    for line in open(path):
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        syms.append(line)
    return syms


def _parse_dt(value):
    return parse_ts(value)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--symbols', default='',
                    help='comma-separated symbols (e.g. top screen '
                    'candidates)')
    ap.add_argument('--watchlist', default='',
                    help='file with one symbol per line')
    ap.add_argument('--state', default=STATE_PATH,
                    help='state.json to read holdings from')
    ap.add_argument('--no-state', action='store_true',
                    help='do not read holdings from state.json')
    ap.add_argument('--start', default='',
                    help='window start (ISO, default: now - 48h)')
    ap.add_argument('--end', default='',
                    help='window end (ISO, default: now)')
    ap.add_argument('--store', default=STORE_PATH)
    ap.add_argument('--digest', default=DIGEST_PATH)
    ap.add_argument('--digest-only', action='store_true',
                    help='regenerate the digest from the store; do not '
                    'fetch')
    ap.add_argument('--no-edgar', action='store_true',
                    help='skip the EDGAR 8-K supplement')
    args = ap.parse_args()

    symbols = set()
    if not args.no_state:
        symbols.update(holdings_from_state(args.state))
    if args.symbols:
        symbols.update(s.strip().upper() for s in args.symbols.split(',')
                       if s.strip())
    if args.watchlist:
        symbols.update(load_watchlist(args.watchlist))
    if not symbols:
        print('ERROR: no symbols: no holdings in state.json and no '
              '--symbols/--watchlist given', file=sys.stderr)
        raise SystemExit(2)

    edgar_cache = None
    if not args.no_edgar and not args.digest_only:
        edgar_cache = edgar_filings.load_cache()
    try:
        stats = ingest(
            sorted(symbols), store_path=args.store,
            digest_path=args.digest,
            news_fetcher=None,
            edgar_cache=edgar_cache,
            edgar_fetcher=None,
            start=_parse_dt(args.start) if args.start else None,
            end=_parse_dt(args.end) if args.end else None,
            digest_only=args.digest_only,
            skip_edgar=args.no_edgar)
    except SystemExit as e:
        print(f'ERROR: news ingest failed: {e}', file=sys.stderr)
        raise SystemExit(1) from None
    if edgar_cache is not None:
        edgar_filings.save_cache(edgar_cache)
    print('ingest: %d symbols, %d news API calls, %d fresh items '
          '(%d new), %d fresh 8-Ks, %d items in store -> %s'
          % (len(stats['symbols']), stats['api_calls'],
             stats['fresh_items'], stats['new_items'],
             stats['fresh_filings'], stats['total_items'], args.digest))


if __name__ == '__main__':
    main()
