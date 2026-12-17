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
import hashlib
import json
import os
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


def _file_sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def build_db(json_path, db_path, source=DEFAULT_SOURCE):
    """Build (or rebuild) the SQLite bars DB from an adjusted JSON cache.

    Idempotent: re-running deletes the previous DB and rebuilds the same
    content from the same JSON. Returns {'symbols': n, 'rows': n}.

    Symbol ids are assigned in the JSON cache's symbol order, so a load
    reproduces the cache's iteration order exactly: precompute() builds
    its per-date score lists by iterating the symbols dict, so order is
    part of the precompute input, not just cosmetic.
    """
    # Read once and hash the exact bytes parsed (issue #202): hashing
    # the file again after the parse would let a rewrite in between
    # stamp the new file's hash over the old bars, and the load_cache
    # guard would pass on bars it never verified.
    with open(json_path, 'rb') as f:
        raw = f.read()
    cache = json.loads(raw)
    source_sha256 = hashlib.sha256(raw).hexdigest()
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
        fetched_at = cache.get('fetched_at', '')
        meta = {
            'feed': str(cache.get('feed', 'unknown')),
            'fetched_at': fetched_at if isinstance(fetched_at, str)
            else '',
            # Provenance for the load_cache staleness guard (issue
            # #158): fetched_at alone proves the same raw fetch, not
            # the same adjusted content — adjust_splits.py preserves
            # the stamp while changing symbols/splits_adjusted.
            'source_sha256': source_sha256,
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
    conn = None
    try:
        # Connect inside the wrap (issue #202): a DB path that is a
        # directory or unreadable raises here, and it gets the same
        # rebuild remedy as a foreign/corrupt DB, not a raw sqlite
        # error.
        conn = sqlite3.connect('file:%s?mode=ro' % db_path, uri=True)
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
    except sqlite3.Error as e:
        # A foreign/corrupt bars.db (no meta/symbols/bars tables) gets
        # the same rebuild remedy as every other refusal (issue #158),
        # not a raw sqlite error.
        raise ValueError(
            'bars.db at %s is not a readable bars database (%s). '
            'Rebuild it with cache_to_sqlite.py before simulating.'
            % (db_path, e)) from e
    finally:
        if conn is not None:
            conn.close()
    # A NULL/corrupt meta.splits_adjusted is a corrupt DB, not a raw
    # TypeError/JSONDecodeError (issue #202): same rebuild remedy.
    try:
        splits_adjusted = json.loads(meta.get('splits_adjusted', '[]'))
    except (TypeError, ValueError) as e:
        raise ValueError(
            'bars.db at %s has a corrupt meta.splits_adjusted (%s). '
            'Rebuild it with cache_to_sqlite.py before simulating.'
            % (db_path, e)) from e
    if not isinstance(splits_adjusted, list):
        raise ValueError(
            'bars.db at %s has a corrupt meta.splits_adjusted '
            '(not a JSON list: %r). Rebuild it with '
            'cache_to_sqlite.py before simulating.'
            % (db_path, meta.get('splits_adjusted')))
    return {
        'feed': meta.get('feed') or 'unknown',
        'fetched_at': meta.get('fetched_at') or '',
        'symbols': symbols,
        'splits_adjusted': splits_adjusted,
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


def _scan_string(text, start):
    """(value, end_index) for the JSON string starting at text[start]
    (a quote), or (None, None) if it runs past the end of text."""
    i = start + 1
    while i < len(text):
        c = text[i]
        if c == '\\':
            i += 2
            continue
        if c == '"':
            try:
                return json.loads(text[start:i + 1]), i + 1
            except ValueError:
                return None, None
        i += 1
    return None, None


def _head_fetched_at(head):
    """The top-level fetched_at in a JSON head chunk, or None if the
    head does not settle it (key absent, or value truncated).

    Only a depth-1 key counts (issue #158): a nested "fetched_at", or
    the text inside an earlier string value, must not be mistaken for
    the cache's stamp and false-refuse a good DB. A top-level
    fetched_at with a non-string value returns '' — no usable stamp.
    """
    depth = 0
    i = 0
    while i < len(head):
        c = head[i]
        if c == '"':
            value, end = _scan_string(head, i)
            if end is None:
                return None
            if depth == 1 and value == 'fetched_at':
                j = end
                while j < len(head) and head[j] in ' \t\r\n':
                    j += 1
                if j < len(head) and head[j] == ':':
                    j += 1
                    while j < len(head) and head[j] in ' \t\r\n':
                        j += 1
                    if j >= len(head):
                        return None
                    if head[j] != '"':
                        return ''
                    stamp, stamp_end = _scan_string(head, j)
                    return stamp if stamp_end is not None else None
            i = end
            continue
        if c in '{[':
            depth += 1
        elif c in '}]':
            depth -= 1
        i += 1
    return None


def _json_fetched_at(cache_path):
    """The JSON cache's fetched_at, without loading the whole file.

    Every cache writer emits {feed, fetched_at, symbols: ...}, so the
    stamp sits in the first chunk; reading only that keeps load_cache()
    from paying the 22 MB whole-file load the SQLite path exists to
    avoid. If the stamp is not settled by the head chunk (unexpected
    layout), fall back to a full parse rather than skipping the check.
    A missing or non-string stamp returns ''.
    """
    with open(cache_path) as f:
        head = f.read(65536)
    stamp = _head_fetched_at(head)
    if stamp is not None:
        return stamp
    with open(cache_path) as f:
        stamp = json.load(f).get('fetched_at', '')
    return stamp if isinstance(stamp, str) else ''


def _db_meta(db_path):
    conn = None
    try:
        # Connect inside the wrap (issue #202), as in load_bars.
        conn = sqlite3.connect('file:%s?mode=ro' % db_path, uri=True)
        return dict(conn.execute(
            'SELECT key, value FROM meta').fetchall())
    except sqlite3.Error as e:
        # Missing meta table (foreign/corrupt bars.db): same rebuild
        # remedy as every other refusal path (issue #158).
        raise ValueError(
            'bars.db at %s is not a readable bars database (%s). '
            'Rebuild it with cache_to_sqlite.py before simulating.'
            % (db_path, e)) from e
    finally:
        if conn is not None:
            conn.close()


def load_cache(cache_path, db_path=None):
    """Load bars for the harness: SQLite when bars.db exists, JSON
    otherwise. Returns (cache_dict, source) with source 'sqlite' or
    'json'. The JSON cache stays the freshness authority — callers still
    run cache_freshness.verify_or_exit on it first.

    Staleness guard (issues #112, #158): when both files exist, the
    DB must prove it was built from this JSON, or loading it would
    silently simulate on bars the freshness check never saw (e.g. a
    stale bars.db copied alongside a fresh JSON). The proof is the
    fetched_at stamps matching AND meta.source_sha256 matching the
    JSON file's sha256 — the stamp alone proves the same raw fetch,
    not the same adjusted content, since adjust_splits.py preserves
    fetched_at while changing symbols/splits_adjusted. Empty/missing
    stamps, a missing source hash (a DB built before it was stamped),
    and any mismatch all refuse with the rebuild remedy. With no JSON
    alongside there is nothing to compare against and the DB loads as
    before.

    The hash is byte-exact (issue #202): a formatting-only JSON
    rewrite refuses and demands a rebuild. No routine writer
    reformats the bars JSON without a content change — every writer
    stamps fresh provenance or is byte-deterministic on unchanged
    input — so the only churn case is a manual reformat, and
    fail-closed stands.
    """
    if db_path is None:
        db_path = db_path_for(cache_path)
    if os.path.exists(db_path):
        if os.path.exists(cache_path):
            meta = _db_meta(db_path)
            db_stamp = meta.get('fetched_at') or ''
            json_stamp = _json_fetched_at(cache_path)
            if not db_stamp or not json_stamp:
                raise ValueError(
                    'bars.db beside %s has no usable fetched_at stamp '
                    'to check (DB meta.fetched_at is %r, JSON cache '
                    'fetched_at is %r). Rebuild it with '
                    'cache_to_sqlite.py before simulating.'
                    % (cache_path, db_stamp, json_stamp))
            if db_stamp != json_stamp:
                raise ValueError(
                    'bars.db was not built from %s: DB meta.fetched_at '
                    'is %r but the JSON cache fetched_at is %r. Rebuild '
                    'it with cache_to_sqlite.py before simulating.'
                    % (cache_path, db_stamp, json_stamp))
            db_hash = meta.get('source_sha256') or ''
            if not db_hash:
                raise ValueError(
                    'bars.db beside %s carries no source_sha256, so '
                    'it cannot prove it was built from this JSON '
                    '(fetched_at alone does not prove the same '
                    'adjusted content). Rebuild it with '
                    'cache_to_sqlite.py before simulating.'
                    % cache_path)
            json_hash = _file_sha256(cache_path)
            if db_hash != json_hash:
                raise ValueError(
                    'bars.db was not built from %s: fetched_at matches '
                    '(%r) but meta.source_sha256 is %r and the JSON '
                    'cache hashes to %r — the adjusted content '
                    'changed after the DB was built (e.g. a '
                    're-adjustment, which preserves fetched_at). '
                    'Rebuild it with cache_to_sqlite.py before '
                    'simulating.'
                    % (cache_path, json_stamp, db_hash, json_hash))
        return _normalize(load_bars(db_path)), 'sqlite'
    with open(cache_path) as f:
        return _normalize(json.load(f)), 'json'
