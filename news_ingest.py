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
- FMP Stock Grades (fmp_grades.py, issue #91): the second source for
  analyst actions, which Alpaca News misses (Dec 1 Wells Fargo SNAP
  note). One call per symbol (free Basic caps at 10 responses/call);
  needs a free FMP key in ~/TOOLS.md — without one the ingest logs
  'no-key' and continues on Alpaca + EDGAR alone, and a fetch failure
  degrades the same way (the supplement must never kill the digest).

Freshness processing lives in news_catalyst.py (issue #91): the digest
opens with a ranked "Freshest catalysts" section (freshest first, so
a run reads it in minutes) and the per-symbol sections follow that
order; analyst-action items carry a **[analyst]** tag. The stale
catalyst veto (6h, same-day rule for date-only items) is a procedure
rule in STRATEGY.md, surfaced per symbol by news_catalyst.py — the
digest shows the verdict, the operator applies it.

API-call / cost budget (per ingest run, hourly):
- Alpaca News: 1 call per page, almost always 1 page for a slice of
  <= ~30 symbols; hard cap 500 articles. The free paper account's
  data API allows 200 req/min; one call an hour is noise.
- EDGAR: at most 1 submissions call per uncached symbol (SEC asks for
  <= 10 req/s; edgar_filings sleeps 0.12s between calls). Cached
  symbols cost 0 calls.
- FMP grades: 1 call per equity symbol (free Basic: 250 calls/day;
  crypto pairs skipped). Only when a key is present.
- No orders, no live-rule change — the digest informs the existing
  research step (STRATEGY.md). Keys come from ~/TOOLS.md via trade.py;
  nothing secret is printed or stored.

Coverage check (acceptance criterion, verified live Dec 9, 2026; see
DATA.md): the Dec 9 META ruling (EU General Court T-8/24) IS captured
by the Alpaca feed; the Dec 1 Wells Fargo SNAP note is NOT — analyst
actions are the known gap, documented in DATA.md and owned by issue
#91 (news processing / analyst-action coverage).

Crypto coverage (issue #97, verified live Dec 12, 2026): the API
accepts the slash form (BTC/USD — quote() leaves the slash, encodes
the comma) without error, and a mixed equity+crypto query returns the
same equity articles as equity-only, so crypto symbols cannot poison
the call. But the feed carries no crypto news: BTC/USD, ETH/USD,
BTCUSD and ETHUSD each returned 0 articles over 180 days (META: 476),
and bare BTC/ETH in the feed are unrelated equities (Bluesky Digital
Assets / Eurotech), so mapping BTC/USD -> BTC would import
wrong-company news — never do it. Crypto holdings therefore always
show "no fresh items" from this pipeline; the digest says so
explicitly (coverage note) rather than letting it read as
checked-and-empty. A crypto news source, if wanted, is a new source,
not a symbol mapping.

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
import fmp_grades  # noqa: E402
import news_catalyst  # noqa: E402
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
        except urllib.error.URLError as e:
            # DNS/connect failure (issue #96): same clean exit as an
            # HTTP error, so main() reports 'ERROR: news ingest
            # failed' instead of an uncaught traceback. HTTPError is
            # a URLError subclass, so this handler must stay second.
            raise SystemExit(f'news API {url} -> network error: '
                             f'{e.reason}')


def fetch_news_live(symbols, start, end):
    """Articles for `symbols` over [start, end]. Returns (articles, calls).

    One call covers all symbols; follows next_page_token, limit 50/page,
    hard cap 500 articles. Raises SystemExit on HTTP or network
    failure (after 429 retries) — a failed fetch must not clobber a
    good digest.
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
    """An Alpaca News article -> a store item (stable id, published time).
    Analyst-action headlines are tagged (news_catalyst.py) so the
    digest can flag them whatever source they came from."""
    return {
        'id': 'news:%s' % a.get('id'),
        'kind': 'news',
        'analyst_action': news_catalyst.is_analyst_action(
            a.get('headline') or '', a.get('summary') or ''),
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
    """Load the store, falling back to an empty one (issue #98).

    Atomic writes (save_store) make corruption unlikely, but a single
    bad news_store.json must not kill every hourly ingest until someone
    deletes it by hand: unreadable, unparseable, or wrong-shaped
    content warns on stderr and starts empty — the next save
    overwrites the bad file. A missing file is the normal first run
    and stays silent."""
    if not os.path.exists(path):
        return {'meta': {}, 'items': {}}
    try:
        with open(path) as f:
            store = json.load(f)
    except (OSError, ValueError) as e:
        print('warning: cannot read news store %s (%s) — starting '
              'from an empty store' % (path, e), file=sys.stderr)
        return {'meta': {}, 'items': {}}
    if not isinstance(store, dict) \
            or not isinstance(store.get('items', {}), dict) \
            or not isinstance(store.get('meta', {}), dict):
        print('warning: news store %s has an unexpected shape — '
              'starting from an empty store' % path, file=sys.stderr)
        return {'meta': {}, 'items': {}}
    store.setdefault('meta', {})
    store.setdefault('items', {})
    return store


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
    elif item.get('kind') == 'analyst':
        when = '%s (date only — grades carry no intraday time)' \
            % item.get('filing_date')
        tag = '**[analyst]** '
    else:
        when = '%s (%.1fh ago)' % (pub, age_hours(parse_ts(pub), now))
        tag = '**[analyst]** ' if item.get('analyst_action') else ''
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


def _fmp_stats_line(stats):
    status = stats.get('fmp_status', 'no-key')
    if status == 'ok' and stats.get('digest_only'):
        return ('- FMP grades: not checked this run — %d fresh '
                'actions in store' % stats.get('fresh_grades', 0))
    if status == 'ok':
        return ('- FMP grades: %d symbols checked, %d fresh actions'
                % (stats.get('fmp_checked', 0),
                   stats.get('fresh_grades', 0)))
    if status == 'failed':
        return ('- FMP grades: fetch failed — analyst coverage off '
                'for this run')
    if status == 'skipped':
        return '- FMP grades: skipped (--no-fmp)'
    return ('- FMP grades: no key — analyst coverage off (add an FMP '
            'API key to ~/TOOLS.md; see DATA.md)')


def write_digest(store, symbols, start, end, now, path, stats):
    """The hourly digest: per-symbol fresh items (newest first) with
    published timestamps and ages, or an explicit 'no fresh items' line
    — a symbol with nothing fresh must say so, so the reader can tell
    'checked, nothing fresh' from 'not checked'.

    Opens with a ranked "Freshest catalysts" section (news_catalyst.py:
    freshest first) and orders the per-symbol sections the same way,
    so a run reads the digest in minutes instead of as a pile."""
    items = list(store.get('items', {}).values())
    ranked = news_catalyst.rank_symbols(items, symbols, now)
    if stats.get('fmp_status') == 'ok' and stats.get('digest_only'):
        coverage = ('- Coverage note: analyst actions in the store '
                    'came from FMP grades; nothing was fetched '
                    'this run.')
    elif stats.get('fmp_status') == 'ok':
        coverage = ('- Coverage note: analyst actions are covered by '
                    'FMP grades this run.')
    else:
        coverage = ('- Coverage note: the Alpaca feed misses most '
                    'analyst actions — FMP grades are OFF this run '
                    '(see line above), so "no fresh items" means no '
                    'fresh feed/8-K item, not "no analyst news".')
    crypto = [s for s in symbols if '/' in s]
    if crypto:
        # Issue #97: verified live Dec 12, 2026 — the feed has no
        # crypto coverage (0 articles in 180 days for BTC/USD and
        # ETH/USD; bare BTC/ETH are unrelated equities). Say so, so
        # a crypto holding's "no fresh items" is not read as a
        # checked-and-empty result.
        coverage += ('\n- Coverage note: the Alpaca feed has no '
                     'crypto coverage — %s will always show no '
                     'fresh items here (verified live Dec 12, '
                     '2026; see DATA.md).'
                     % ', '.join(crypto))
    digest_only = bool(stats.get('digest_only'))
    if digest_only:
        # Issue #95: label a re-render so the zero fetch counts
        # below cannot be mistaken for a fresh check that found
        # nothing.
        news_line = ('- News API calls: 0 (not checked this run) '
                     '— %d fresh items in store'
                     % stats['fresh_items'])
        edgar_line = ('- EDGAR 8-K: not checked this run — fresh '
                      'filings shown are from the store')
    else:
        news_line = ('- News API calls: %d — %d fresh items, '
                     '%d new to store'
                     % (stats['api_calls'], stats['fresh_items'],
                        stats['new_items']))
        edgar_line = ('- EDGAR 8-K: %d symbols checked, %d fresh '
                      'filings'
                      % (stats['edgar_checked'],
                         stats['fresh_filings']))
    lines = ['# News digest']
    if digest_only:
        lines.append('- Mode: Regenerated from store — no fetch '
                     'this run')
    lines += ['- %s: %s' % ('Regenerated' if digest_only
                             else 'Ingested', fmt_ts(now)),
             '- Window: %s → %s (last %d hours)'
             % (fmt_ts(start), fmt_ts(end),
                round((end - start).total_seconds() / 3600)),
             '- Symbols: %s' % ', '.join(symbols),
             news_line,
             edgar_line,
             _fmp_stats_line(stats),
             '- Store: %d items (pruned to last %d days)'
             % (stats['total_items'], STORE_PRUNE_DAYS),
             coverage,
             '',
             '## Freshest catalysts (ranked)',
             '']
    for n, (sym, item, age, status) in enumerate(ranked, 1):
        if item is None:
            # Issue #172: the ranked line carries the same coverage
            # qualification as the per-symbol section — a slash
            # (crypto) symbol was not checked, so its ranked line
            # must not read as a checked-and-empty result.
            if '/' in sym:
                lines.append(
                    '%d. %s — no catalyst in store (no crypto '
                    'coverage; nothing was checked)' % (n, sym))
            else:
                lines.append('%d. %s — no catalyst' % (n, sym))
        elif age is not None:
            lines.append('%d. %s — "%s" (%s, %.1fh ago) — %s'
                         % (n, sym, item['headline'],
                            item['kind'], age, status))
        else:
            lines.append('%d. %s — "%s" (%s, date-only %s) — %s'
                         % (n, sym, item['headline'], item['kind'],
                            item.get('filing_date'), status))
    lines.append('')
    for sym, _item, _age, _status in ranked:
        fresh = [it for it in items
                 if sym in (it.get('symbols') or [])
                 and is_fresh(it, start, end)]
        fresh.sort(key=lambda it: it['published_at'], reverse=True)
        if fresh:
            news_ages = [age_hours(parse_ts(it['published_at']), now)
                         for it in fresh if not it.get('filing_date')]
            age_note = (' (newest %.1fh ago)' % min(news_ages)) \
                if news_ages else ''
            lines.append('## %s — %d fresh item%s%s'
                         % (sym, len(fresh),
                            's' if len(fresh) != 1 else '', age_note))
            for it in fresh:
                lines.append(_digest_line(it, now))
        else:
            lines.append('## %s' % sym)
            if '/' in sym:
                # Issue #135: slash (crypto) symbols have no source
                # coverage at all — the Alpaca feed carries no
                # crypto news (#97), EDGAR skips slash symbols and
                # FMP grades are equity-only — so this line must not
                # claim anything was checked, in either mode.
                # Slash=crypto is the convention throughout this file
                # (issue #172); the universe spells class shares
                # BRK.B, so a BRK/B-form symbol would be mislabelled
                # here — inherited heuristic, named rather than
                # silently relied on.
                checked = ('no coverage for crypto symbols — the '
                           'Alpaca feed carries none and EDGAR/FMP '
                           'are equity-only, so nothing was checked')
            elif digest_only:
                checked = 'from stored items; not re-checked this run'
            else:
                checked = 'news + 8-K + grades checked'
            lines.append('- No fresh items in the last %d hours '
                         '(%s).'
                         % (round((end - start).total_seconds()
                                  / 3600), checked))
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
           prune_days=STORE_PRUNE_DAYS, skip_edgar=False,
           grades_fetcher=None, fmp_key=None, skip_fmp=False):
    """Fetch, store, digest. Returns a stats dict.

    `news_fetcher(symbols, start, end)` -> (articles, n_calls); default
    is the live Alpaca News call. `edgar_fetcher(sym, start, end,
    cache)` -> fresh filings; default is edgar_filings.fresh_filings.
    `grades_fetcher(symbols, start, end)` -> (grade records, n_calls);
    default is the live FMP call (fmp_grades.fetch_grades_live) when
    `fmp_key` is given. All three are injectable so tests run offline.
    An Alpaca/EDGAR fetcher failure propagates and nothing is written
    — a failed fetch must not clobber a good digest. An FMP failure
    instead degrades gracefully (stats fmp_status 'failed', digest
    notes it): the second source is a supplement and must never kill
    the digest. With no key and no injected fetcher, grades are off
    (fmp_status 'no-key') and the digest says so.
    """
    now = now or datetime.datetime.now(datetime.timezone.utc)
    end = end or now
    start = start or (end - datetime.timedelta(hours=window_hours))
    symbols = sorted(set(symbols))
    store = load_store(store_path)
    stats = {'symbols': symbols, 'api_calls': 0, 'edgar_checked': 0,
             'fresh_filings': 0, 'new_items': 0, 'fresh_items': 0,
             'fmp_checked': 0, 'fresh_grades': 0,
             'fmp_status': 'no-key', 'digest_only': digest_only,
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
        if not skip_fmp:
            equity = [s for s in symbols if '/' not in s]
            if grades_fetcher is None and fmp_key is not None:
                key = fmp_key

                def grades_fetcher(syms, s, e, _key=key):
                    return fmp_grades.fetch_grades_live(_key, syms, s, e)
            if grades_fetcher is not None:
                try:
                    records, _calls = grades_fetcher(
                        equity, start, end)
                    stats['fmp_checked'] = len(equity)
                    for rec in records:
                        sym = rec.get('symbol') or ''
                        item = fmp_grades.normalize_grade(
                            sym, rec, now)
                        if item['id'] not in store['items']:
                            stats['new_items'] += 1
                        store['items'][item['id']] = item
                    stats['fmp_status'] = 'ok'
                except Exception as e:
                    log('  note: FMP grades fetch failed, continuing '
                        'without analyst coverage: %s' % e)
                    stats['fmp_status'] = 'failed'
            else:
                stats['fmp_status'] = 'no-key'
        else:
            stats['fmp_status'] = 'skipped'
        prune_store(store, now, prune_days)
        save_store(store, store_path)
    stats['total_items'] = len(store.get('items', {}))
    stats['fresh_items'] = sum(
        1 for it in store['items'].values()
        if any(s in (it.get('symbols') or []) for s in symbols)
        and is_fresh(it, start, end))
    # Fresh analyst actions, counted from the store (not just this
    # run's fetch): a grade fetched an hour ago is still fresh now.
    stats['fresh_grades'] = sum(
        1 for it in store['items'].values()
        if it.get('kind') == 'analyst'
        and any(s in (it.get('symbols') or []) for s in symbols)
        and is_fresh(it, start, end))
    if digest_only and stats['fmp_status'] == 'no-key' and any(
            it.get('kind') == 'analyst'
            for it in store['items'].values()):
        # Regenerating from a store that already holds grades: the
        # source was wired, even though this run fetched nothing.
        stats['fmp_status'] = 'ok'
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
    ap.add_argument('--no-fmp', action='store_true',
                    help='skip the FMP grades supplement (issue #91)')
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
    fmp_key = None
    if not args.no_fmp and not args.digest_only:
        try:
            fmp_key = fmp_grades.read_fmp_key()
        except (OSError, RuntimeError) as e:
            log(f'  note: FMP grades off: {e}')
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
            skip_edgar=args.no_edgar,
            fmp_key=fmp_key, skip_fmp=args.no_fmp)
    except SystemExit as e:
        print(f'ERROR: news ingest failed: {e}', file=sys.stderr)
        raise SystemExit(1) from None
    if edgar_cache is not None:
        edgar_filings.save_cache(edgar_cache)
    print('ingest: %d symbols, %d news API calls, %d fresh items '
          '(%d new), %d fresh 8-Ks, %d fresh grades, %d items in store '
          '-> %s'
          % (len(stats['symbols']), stats['api_calls'],
             stats['fresh_items'], stats['new_items'],
             stats['fresh_filings'], stats['fresh_grades'],
             stats['total_items'], args.digest))


if __name__ == '__main__':
    main()
