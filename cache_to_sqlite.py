#!/usr/bin/env python3
"""Build bars.db from the split-adjusted JSON cache (issue #46).

    python3 cache_to_sqlite.py [--cache bars_cache_2024_2026_adj.json]
                               [--db bars.db]

Idempotent: re-running rebuilds the same DB from the same JSON. The DB
is a working cache (gitignored, never committed); the JSON cache stays
the source of truth and the freshness authority. Standard library only;
offline; reads the JSON cache, writes only the DB file.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from sqlite_cache import DEFAULT_DB, build_db, db_path_for  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CACHE = os.path.join(HERE, 'bars_cache_2024_2026_adj.json')


def main(argv=None):
    ap = argparse.ArgumentParser(
        description='Build the SQLite bars cache from the adjusted JSON '
                    'cache (issue #46).')
    ap.add_argument('--cache', default=DEFAULT_CACHE,
                    help='adjusted JSON cache (default: %(default)s)')
    ap.add_argument('--db', default=None,
                    help='SQLite DB to write (default: bars.db next to '
                         '--cache)')
    args = ap.parse_args(argv)
    db_path = args.db or db_path_for(args.cache)
    stats = build_db(args.cache, db_path)
    size_mb = os.path.getsize(db_path) / (1024 * 1024)
    print(f'wrote {db_path}: {stats["symbols"]} symbols, '
          f'{stats["rows"]:,} rows, {size_mb:.1f} MB')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
