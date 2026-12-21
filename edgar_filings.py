#!/usr/bin/env python3
"""SEC EDGAR 8-K filings as a supplementary catalyst source for the news
gate (issue #9).

The Alpaca News API has two holes the gate inherits: no articles before
~Apr 2026, and analyst actions are often missing (the Dec 1, 2026 Wells
Fargo SNAP note is not in the feed). No free, keyless source of analyst
actions was found that works from this environment (see
research-issue9-news-gate-sources.md): yfinance times out here, Finnhub
and Alpha Vantage keep upgrade/downgrade data behind paid plans, and FMP
needs a free API key signup. EDGAR is the one source that is keyless,
official, and reaches back decades — and it is testable from here today.

What it covers: 8-K filings are company-disclosed material events
(earnings releases, guidance, M&A, executive changes, ...). An 8-K
dated within the gate window is a legitimate fresh-catalyst signal, and
unlike the news feed it exists for 2024-2025, so the full-window gated
backtest stops being a measurement of the feed's absence. What it does
NOT cover: analyst actions (no Wells Fargo note — that is not a filing),
general press, or foreign issuers (6-K, not 8-K) and ETFs/crypto, which
have no 8-Ks and simply return no filings.

Shape: the gate consumes this exactly like the news feed — per symbol,
filings with a filingDate inside the 48-hour window before the decision
close. Filing dates carry no intraday time, so the window is applied at
date granularity: a filing dated on the decision date or the day before
counts as fresh. One submissions call per symbol, cached to
edgar_filings_cache.json (gitignored) so re-runs never re-fetch.

SEC fair-access policy: <= 10 requests/second, and a declared
User-Agent. We sleep 0.12s between calls and identify the project.

No orders, no keys, no credentials. Pure read-only research data.
"""
import datetime
import json
import os
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
EDGAR_CACHE = os.path.join(HERE, 'edgar_filings_cache.json')
TICKERS_URL = 'https://www.sec.gov/files/company_tickers.json'
SUBMISSIONS_URL = 'https://data.sec.gov/submissions/CIK{cik:010d}.json'
# Contact identity comes from the environment, never a committed
# personal address (public-repo move, 2026-12-20). Set EDGAR_USER_AGENT
# to a full UA string with a contact email for SEC fair-access.
USER_AGENT = os.environ.get(
    'EDGAR_USER_AGENT', 'alpaca-paper-trading-bot/1.0 (research)')
TICKERS_TTL_DAYS = 7
# SEC asks for <= 10 req/s; 0.12s between calls stays well under it.
CALL_GAP_S = 0.12

# Gate-relevant form only. 8-K/A amendments are corrections to an earlier
# 8-K, not fresh events, so they do not count.
GATE_FORM = '8-K'

# CIKs the SEC's company_tickers.json does not list (verified Dec 6,
# 2026 via efts.sec.gov full-text search — do not guess these, verify
# them the same way before adding more). Checked before the tickers map.
CIK_OVERRIDES = {
    'WBD': 1437107,   # Warner Bros. Discovery, Inc.
    'PSKY': 2041610,  # Paramount Skydance Corp (ex-Paramount Global)
}


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def _get_json(url):
    req = urllib.request.Request(url, headers={'User-Agent': USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def load_cache():
    if os.path.exists(EDGAR_CACHE):
        with open(EDGAR_CACHE) as f:
            return json.load(f)
    return {}


def save_cache(cache):
    tmp = EDGAR_CACHE + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(cache, f)
    os.replace(tmp, EDGAR_CACHE)


def normalize_ticker(sym):
    """SEC ticker spelling for a universe symbol, or None if the symbol
    cannot have an 8-K (crypto pairs) / is not a plain ticker."""
    if '/' in sym:
        return None  # crypto (BTC/USD) — no SEC filings
    # SEC spells class shares with a slash: BRK.B -> BRK/B.
    return sym.replace('.', '/').upper()


def fetch_tickers(cache):
    """CIK lookup table {TICKER: cik}, from company_tickers.json.
    Refreshed at most once a week; stored in the cache file."""
    now = datetime.datetime.now(datetime.timezone.utc)
    fetched_at = cache.get('_tickers_fetched_at')
    tickers = cache.get('_tickers')
    if tickers and fetched_at:
        age = now - datetime.datetime.fromisoformat(fetched_at)
        if age < datetime.timedelta(days=TICKERS_TTL_DAYS):
            return tickers
    data = _get_json(TICKERS_URL)
    tickers = {}
    for entry in data.values():
        ticker = (entry.get('ticker') or '').upper()
        cik = entry.get('cik_str')
        if ticker and cik:
            tickers[ticker] = int(cik)
    cache['_tickers'] = tickers
    cache['_tickers_fetched_at'] = now.isoformat()
    return tickers


def resolve_cik(sym, cache):
    """CIK for a symbol, or None (crypto, ETF, foreign issuer, or a
    ticker the SEC map does not know). Class shares are spelled three
    ways across sources — BRK.B (universe), BRK/B (SEC map), BF-B
    (SEC map for Brown-Forman) — so try each spelling in turn."""
    if normalize_ticker(sym) is None:
        return None  # crypto (BTC/USD) — no SEC filings
    if sym in CIK_OVERRIDES:
        return CIK_OVERRIDES[sym]
    tickers = fetch_tickers(cache)
    for variant in (sym, sym.replace('.', '/'), sym.replace('.', '-')):
        cik = tickers.get(variant.upper())
        if cik:
            return cik
    return None


def fetch_filings(sym, cache):
    """8-K filings for `sym` (list of {date, accession, doc}), fetched
    once per symbol and cached. Returns [] when the symbol has no CIK
    or the fetch fails (logged, never raises — a missing supplementary
    source must not break the simulation)."""
    entry = cache.get(sym)
    if entry is not None:
        return entry.get('filings', [])
    cik = resolve_cik(sym, cache)
    filings = []
    data = None
    if cik is not None:
        try:
            time.sleep(CALL_GAP_S)
            data = _get_json(SUBMISSIONS_URL.format(cik=cik))
        except (urllib.error.HTTPError, urllib.error.URLError,
                TimeoutError, ValueError) as e:
            log(f'  EDGAR fetch failed for {sym} (CIK {cik}): {e}')
            data = None
        if data:
            recent = (data.get('filings') or {}).get('recent') or {}
            forms = recent.get('form') or []
            dates = recent.get('filingDate') or []
            accs = recent.get('accessionNumber') or []
            docs = recent.get('primaryDocument') or []
            for form, date, acc, doc in zip(forms, dates, accs, docs):
                if form == GATE_FORM and date:
                    filings.append({'date': date, 'accession': acc,
                                    'doc': doc})
            filings.sort(key=lambda f: f['date'])
    cache[sym] = {
        'cik': cik,
        'name': (data.get('name') if data else None),
        'fetched_at': datetime.datetime.now(
            datetime.timezone.utc).isoformat(),
        'filings': filings,
    }
    return filings


def fresh_filings(sym, window_start, close, cache):
    """8-K filings for `sym` dated inside [window_start, close], at date
    granularity (filing dates carry no time). Returns newest-first."""
    filings = fetch_filings(sym, cache)
    lo = window_start.date()
    hi = close.date()
    fresh = [f for f in filings
             if lo <= datetime.date.fromisoformat(f['date']) <= hi]
    return sorted(fresh, key=lambda f: f['date'], reverse=True)


def prefetch(symbols, cache):
    """Fetch (once) filings for every symbol in `symbols`. Skips symbols
    already cached. Returns (n_fetched, n_with_filings)."""
    n_fetched = 0
    n_with = 0
    for sym in sorted(set(symbols)):
        if sym in cache:
            if cache[sym].get('filings'):
                n_with += 1
            continue
        if fetch_filings(sym, cache):
            n_with += 1
        n_fetched += 1
    return n_fetched, n_with
