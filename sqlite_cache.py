#!/usr/bin/env python3
"""SQLite cache for split-adjusted historical bars (issue #46).

The JSON adjusted cache (22 MB, whole-file loads, not queryable) is the
source of truth; this module stores the same bars in a normalized SQLite
database so the backtest harness can read them without loading the whole
JSON file, and so the larger dataset from issue #47 has somewhere to go.

Schema (pre-registered in issue #46; measured Dec 7, 2026 on the live
adjusted cache — 522 symbols, 402,514 rows):
  symbols(id INTEGER PRIMARY KEY, symbol TEXT UNIQUE NOT NULL)
  bars(symbol_id INTEGER NOT NULL, date INTEGER NOT NULL /* YYYYMMDD */,
       open REAL, high REAL, low REAL, close REAL, volume INTEGER,
       source TEXT NOT NULL DEFAULT 'alpaca',
       PRIMARY KEY (symbol_id, date)) WITHOUT ROWID
  meta(key TEXT PRIMARY KEY, value TEXT)

Design notes (see DATA.md for the full write-up):
- WITHOUT ROWID with the (symbol_id, date) primary key: a per-symbol
  read is a PK-prefix scan, no second index needed. The naive schema
  (TEXT symbol + TEXT date + date index) measured 43.5 MB — BIGGER than
  the 22.4 MB JSON — so it is deliberately not used. The normalized
  schema measured 23.5 MB with no date index (28.3 MB with one); there
  is no date index because the harness reads per symbol, never by day.
- The `source` column exists from day one so issue #47's second source
  (Tiingo) can live in the same table.
- Only SPLIT-ADJUSTED bars are stored (what the backtest reads). The raw
  cache stays JSON — it is adjust_splits.py's input.
- The DB file is a working cache: gitignored, never committed.

Standard library only; offline; no orders; no live state.
"""
import datetime
import json
import os
import re
import sqlite3

HERE = os.path.dirname(os.path.abspath(__file__))
DB_NAME = 'bars.db'
DEFAULT_DB = os.path.join(HERE, DB_NAME)
DEFAULT_SOURCE = 'alpaca'

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS symbols (
    id INTEGER PRIMARY KEY,
    symbol TEXT UNIQUE NOT NULL
);
CREATE TABLE IF NOT EXISTS bars (
    symbol_id INTEGER NOT NULL,
    date INTEGER NOT NULL,
    open REAL,
    high REAL,
    low REAL,
    close REAL,
    volume INTEGER,
    source TEXT NOT NULL DEFAULT 'alpaca',
    PRIMARY KEY (symbol_id, date)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""


def date_to_int(date_str):
    """'2024-07-15' -> 20240715. Dates sort and compare as integers."""
    return int(date_str.replace('-', ''))


def int_to_date(date_int):
    """20240715 -> '2024-07-15'."""
    return '%04d-%02d-%02d' % (date_int // 10000,
                               (date_int // 100) % 100, date_int % 100)


def db_path_for(cache_path):
    """The SQLite DB lives next to its source JSON cache: bars.db."""
    return os.path.join(os.path.dirname(os.path.abspath(cache_path)),
                        DB_NAME)


def build_db(json_path, db_path, source=DEFAULT_SOURCE):
    """Build (or rebuild) the SQLite bars DB from an adjusted JSON cache.

    Idempotent: re-running deletes the previous DB and rebuilds the same
    content from the same JSON. Returns {'symbols': n, 'rows': n}.

    Symbol ids are assigned in the JSON cache's symbol order, so a load
    reproduces the cache's iteration order exactly: precompute() builds
    its per-date score lists by iterating the symbols dict, so order is
    part of the precompute input, not just cosmetic.
    """
    with open(json_path) as f:
        cache = json.load(f)
    symbols = cache['symbols']
    if os.path.exists(db_path):
        os.remove(db_path)
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(SCHEMA_SQL)
        symbol_ids = {}
        for symbol in symbols:
            cur = conn.execute('INSERT INTO symbols (symbol) VALUES (?)',
                               (symbol,))
            symbol_ids[symbol] = cur.lastrowid
        n_rows = 0
        for symbol in symbols:
            sid = symbol_ids[symbol]
            conn.executemany(
                'INSERT INTO bars (symbol_id, date, open, high, low, '
                'close, volume, source) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                [(sid, date_to_int(b[0]), b[1], b[2], b[3], b[4], b[5],
                  source) for b in symbols[symbol]])
            n_rows += len(symbols[symbol])
        meta = {
            'feed': str(cache.get('feed', 'unknown')),
            'fetched_at': str(cache.get('fetched_at', '')),
            'source': source,
            'splits_adjusted': json.dumps(cache.get('splits_adjusted', [])),
            'generated_at': datetime.datetime.now(
                datetime.timezone.utc).isoformat(),
        }
        conn.executemany('INSERT INTO meta (key, value) VALUES (?, ?)',
                         list(meta.items()))
        conn.commit()
    finally:
        conn.close()
    return {'symbols': len(symbols), 'rows': n_rows}


def load_bars(db_path):
    """Read a bars DB back into the adjusted-JSON-cache dict shape::

        {'feed': ..., 'fetched_at': ..., 'symbols': {SYM: [[date, o, h,
        l, c, v], ...]}, 'splits_adjusted': [...]}

    so every driver that reads cache['symbols'] behaves identically
    whether its bars came from JSON or SQLite. Read-only: the DB is
    never written by a load.
    """
    conn = sqlite3.connect('file:%s?mode=ro' % db_path, uri=True)
    try:
        meta = dict(conn.execute('SELECT key, value FROM meta').fetchall())
        symbols = {}
        for sid, symbol in conn.execute(
                'SELECT id, symbol FROM symbols ORDER BY id'):
            bars = [[int_to_date(d), o, h, l, c, v] for (d, o, h, l, c, v)
                    in conn.execute(
                        'SELECT date, open, high, low, close, volume '
                        'FROM bars WHERE symbol_id = ? ORDER BY date',
                        (sid,))]
            symbols[symbol] = bars
    finally:
        conn.close()
    return {
        'feed': meta.get('feed', 'unknown'),
        'fetched_at': meta.get('fetched_at', ''),
        'symbols': symbols,
        'splits_adjusted': json.loads(meta.get('splits_adjusted', '[]')),
    }


def _normalize(cache):
    """Coerce every bar's OHLC to float, in place.

    The JSON cache stores whole-number prices as ints (e.g. a 545 close)
    while a REAL column always returns floats, and Python's sum() adds
    ints exactly but floats with rounding — so the same five closes can
    sum to values a ULP apart depending on the source. Normalizing both
    paths to float makes precompute() bit-identical whichever source it
    read. Volume stays int: the INTEGER column preserves it exactly.
    """
    for bars in cache['symbols'].values():
        for b in bars:
            b[1] = float(b[1])
            b[2] = float(b[2])
            b[3] = float(b[3])
            b[4] = float(b[4])
    return cache


_FETCHED_AT_RE = re.compile(r'"fetched_at"\s*:\s*"([^"]*)"')


def _json_fetched_at(cache_path):
    """The JSON cache's fetched_at, without loading the whole file.

    Every cache writer emits {feed, fetched_at, symbols: ...}, so the
    stamp sits in the first chunk; reading only that keeps load_cache()
    from paying the 22 MB whole-file load the SQLite path exists to
    avoid. If the stamp is not in the head chunk (unexpected layout),
    fall back to a full parse rather than skipping the check.
    """
    with open(cache_path) as f:
        head = f.read(65536)
    m = _FETCHED_AT_RE.search(head)
    if m:
        return m.group(1)
    with open(cache_path) as f:
        return str(json.load(f).get('fetched_at', ''))


def _db_fetched_at(db_path):
    conn = sqlite3.connect('file:%s?mode=ro' % db_path, uri=True)
    try:
        row = conn.execute(
            "SELECT value FROM meta WHERE key = 'fetched_at'").fetchone()
    finally:
        conn.close()
    return row[0] if row else ''


def load_cache(cache_path, db_path=None):
    """Load bars for the harness: SQLite when bars.db exists, JSON
    otherwise. Returns (cache_dict, source) with source 'sqlite' or
    'json'. The JSON cache stays the freshness authority — callers still
    run cache_freshness.verify_or_exit on it first.

    Staleness guard (issue #112): when both files exist, the DB's
    meta.fetched_at must equal the JSON cache's fetched_at, or the DB
    was not built from this JSON (e.g. a stale bars.db copied alongside
    a fresh JSON) and loading it would silently simulate on bars the
    freshness check never saw. Refuse with the remedy. With no JSON
    alongside there is nothing to compare against and the DB loads as
    before.
    """
    if db_path is None:
        db_path = db_path_for(cache_path)
    if os.path.exists(db_path):
        if os.path.exists(cache_path):
            db_stamp = _db_fetched_at(db_path)
            json_stamp = _json_fetched_at(cache_path)
            if db_stamp != json_stamp:
                raise ValueError(
                    'bars.db was not built from %s: DB meta.fetched_at '
                    'is %r but the JSON cache fetched_at is %r. Rebuild '
                    'it with cache_to_sqlite.py before simulating.'
                    % (cache_path, db_stamp, json_stamp))
        return _normalize(load_bars(db_path)), 'sqlite'
    with open(cache_path) as f:
        return _normalize(json.load(f)), 'json'
