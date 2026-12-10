#!/usr/bin/env python3
"""FMP Stock Grades (issue #91): the second source for analyst actions.

Problem: Alpaca News misses analyst actions (the Dec 1 Wells Fargo
SNAP note returns 0 articles for SNAP over Nov 29-Dec 3 — DATA.md),
and analyst actions are not SEC filings, so EDGAR cannot cover them
either. The Dec 4 report and research-issue9-news-gate-sources.md
evaluated the options: yfinance fails from this VM, Finnhub free has
no dated actions, Alpha Vantage news is premium-only, Tiingo News
returns 403 on the free Starter plan (verified live Dec 9, 2026).
FMP's free Basic plan ($0, 250 calls/day) includes Stock Grades and
Historical Stock Grades — per-action records with firm, date, and
previous/new grade — and is the best keyed option.

Live verification status (Dec 9, 2026): NOT verified against the live
endpoint. The FMP demo key returns 401 (retired), and a real key
needs a free FMP account (no card) — Ben's step. What IS verified:
the key read, the request shape, the in-code date filter, and the
normalization into store items (tests/test_fmp_grades.py, offline
with an injected opener). The ingest degrades gracefully without a
key or on a fetch failure (news_ingest.py), so wiring this in cannot
break the hourly digest. To enable: create a free key at
financialmodelingprep.com and add a line `FMP API Key: <key>` to
~/TOOLS.md (same pattern as the Tiingo token). Never print the key.

Limits (FMP docs, via research-issue9-news-gate-sources.md): free
Basic covers ~87 symbols (the largest names) and Historical Stock
Grades is capped at 10 responses per call — so this source may NOT
cover small names like SNAP. Whether the Wells Fargo note is captured
can only be answered with a live key; until then the gap is
documented, not closed. Grades carry a date, no intraday time, so
they are date-only items (like 8-Ks) — see news_catalyst.py for the
calendar rule (same-day fresh, earlier stale).

Usage (via news_ingest.py, which calls fetch_grades_live):
  fetch_grades_live(key, symbols, start, end, opener=None)
      -> (records, n_calls). One call per symbol; records are
      date-filtered in code to [start, end].
"""
import datetime
import json
import os
import re
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.expanduser('~/TOOLS.md')

FMP_BASE = 'https://financialmodelingprep.com'
# Historical Stock Grades, per research-issue9-news-gate-sources.md
# (FMP docs, Dec 2026). If FMP retires the v3 path, swap this one
# constant for the /stable equivalent — the record shape parsed below
# (symbol/date/gradingCompany/previousGrade/newGrade) is the same.
FMP_GRADES_PATH = '/api/v3/historical-grade'
GRADES_LIMIT = 10  # free Basic caps Historical Stock Grades at 10/call


def read_fmp_key(tools_path=TOOLS):
    """Read the FMP API key from ~/TOOLS.md (same pattern as the
    Tiingo token: a `FMP API Key:` line). Raises if missing — the
    caller must degrade gracefully, not proceed without one. Never
    print the key."""
    with open(tools_path) as f:
        text = f.read()
    m = re.search(r'^FMP API Key:\s*(\S+)', text, re.M)
    if not m:
        raise RuntimeError(
            'no FMP API key in %s (expected a `FMP API Key:` line)'
            % tools_path)
    return m.group(1)


def fetch_grades_live(key, symbols, start, end, opener=None):
    """Grade records for `symbols` over [start, end]. Returns
    (records, n_calls): one call per symbol, date-filtered in code
    (the endpoint returns the latest grades; the window is applied
    here, matching news_ingest's in-code filter). Raises on HTTP
    failure — the caller (news_ingest) catches and degrades, so a
    dead second source never kills the digest."""
    if opener is None:
        opener = urllib.request.urlopen
    records = []
    calls = 0
    for sym in sorted(symbols):
        url = ('%s%s/%s?limit=%d&apikey=%s'
               % (FMP_BASE, FMP_GRADES_PATH,
                  urllib.parse.quote(sym), GRADES_LIMIT,
                  urllib.parse.quote(key)))
        req = urllib.request.Request(url)
        with opener(req, timeout=30) as resp:
            raw = resp.read()
        calls += 1
        data = json.loads(raw) if raw.strip() else []
        for rec in data or []:
            try:
                d = datetime.date.fromisoformat(rec.get('date', ''))
            except ValueError:
                continue
            if start.date() <= d <= end.date():
                records.append(rec)
    return records, calls


def normalize_grade(sym, rec, now):
    """An FMP grade record -> a store item (kind 'analyst').

    Grades carry a date, no intraday time, so published_at is the
    grade date at 00:00 UTC and filing_date carries the date — the
    digest and the veto treat it as date-only (news_catalyst.py).
    The headline names the firm and both grades; when the grade is
    unchanged (the SNAP case: Equal Weight kept, PT raised — FMP
    grades carry no price target) it says so plainly."""
    firm = rec.get('gradingCompany') or 'unknown firm'
    prev = rec.get('previousGrade') or '?'
    new = rec.get('newGrade') or '?'
    date = rec.get('date') or ''
    if prev == new:
        headline = '%s grades %s %s (unchanged from %s)' % (
            firm, sym, new, prev)
    else:
        headline = '%s: %s %s → %s' % (firm, sym, prev, new)
    return {
        'id': 'fmp:%s:%s:%s' % (sym, date, firm),
        'kind': 'analyst',
        'analyst_action': True,
        'headline': headline,
        'summary': '',
        'url': '',
        'source': 'fmp',
        'published_at': '%sT00:00:00Z' % date,
        'filing_date': date,
        'symbols': [sym],
        'fetched_at': now.astimezone(datetime.timezone.utc).strftime(
            '%Y-%m-%dT%H:%M:%SZ'),
    }
