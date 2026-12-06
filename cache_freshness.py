#!/usr/bin/env python3
"""Prove the split-adjusted bars cache was built from the current raw cache.

The backtest scripts simulate on bars_cache_2024_2026_adj.json, but
nothing used to verify that file was regenerated after the latest raw
cache fetch. A stale adjusted cache silently drops recent bars and the
sim runs on old data without complaint.

Fix (issue #5): adjust_splits.py writes a small manifest next to the
caches recording the raw cache's fetched_at + sha256 and the adjusted
cache's generated_at + sha256. The backtest scripts call
verify_or_exit() before loading the adjusted cache; it refuses to run
(exit 2, clear message) when the manifest is missing or no longer
matches the files on disk. Re-running adjust_splits.py rewrites the
manifest and clears the refusal.

The manifest is gitignored along with the caches (bars_cache_*.json),
so each machine generates its own: after checking out this change, run
`python3 adjust_splits.py` once before running any backtest.
"""
import datetime
import hashlib
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
RAW_CACHE = os.path.join(HERE, 'bars_cache_2024_2026.json')
ADJ_CACHE = os.path.join(HERE, 'bars_cache_2024_2026_adj.json')
MANIFEST = os.path.join(HERE, 'bars_cache_2024_2026_adj.manifest.json')
REGENERATE_CMD = 'python3 adjust_splits.py'


class StaleCacheError(Exception):
    """The adjusted cache cannot be shown to come from the current raw
    cache (missing/malformed manifest, or a hash mismatch)."""


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def _iso_now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _parse_iso(value):
    try:
        return datetime.datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def write_manifest(raw_path=RAW_CACHE, adj_path=ADJ_CACHE,
                   manifest_path=MANIFEST, splits_adjusted=0):
    """(Re)write the manifest for an adjusted cache just built from raw.

    Records the raw cache's fetched_at + sha256 (the source the adjusted
    cache was built from) and the adjusted cache's generated_at + sha256,
    so check_adjusted_cache() can later prove the adjusted file still
    describes the current raw file. Writes via a temp file + os.replace
    so a crash cannot leave a half-written manifest. Returns the
    manifest dict.
    """
    with open(raw_path) as f:
        raw = json.load(f)
    manifest = {
        'raw_cache': {
            'path': os.path.basename(raw_path),
            'fetched_at': raw.get('fetched_at'),
            'sha256': sha256_file(raw_path),
        },
        'adjusted_cache': {
            'path': os.path.basename(adj_path),
            'generated_at': _iso_now(),
            'sha256': sha256_file(adj_path),
        },
        'splits_adjusted': splits_adjusted,
    }
    tmp = manifest_path + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(manifest, f, indent=2)
    os.replace(tmp, manifest_path)
    return manifest


def check_adjusted_cache(raw_path=RAW_CACHE, adj_path=ADJ_CACHE,
                         manifest_path=MANIFEST):
    """Raise StaleCacheError unless the manifest proves the adjusted cache
    was generated from the current raw cache. Returns the manifest dict
    when the proof holds.

    Fails (rather than warning) on a missing or malformed manifest: with
    no provenance, freshness is unverifiable, and the failure mode the
    issue guards against is a silent sim on old data.
    """
    name = os.path.basename(manifest_path)
    if not os.path.exists(manifest_path):
        raise StaleCacheError(
            f'no manifest {name}: the adjusted cache has no provenance, '
            f'so its freshness cannot be verified. Regenerate it with '
            f'{REGENERATE_CMD}.')
    try:
        with open(manifest_path) as f:
            manifest = json.load(f)
        raw_entry = manifest['raw_cache']
        adj_entry = manifest['adjusted_cache']
        raw_sha = raw_entry['sha256']
        adj_sha = adj_entry['sha256']
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise StaleCacheError(
            f'manifest {name} is unreadable or malformed ({e}); '
            f'regenerate the cache with {REGENERATE_CMD}.') from e
    if not os.path.exists(raw_path):
        raise StaleCacheError(
            f'raw cache {os.path.basename(raw_path)} is missing; the '
            f'adjusted cache cannot be verified against it. Re-fetch the '
            f'raw cache, then regenerate the adjusted cache with '
            f'{REGENERATE_CMD}.')
    if not os.path.exists(adj_path):
        raise StaleCacheError(
            f'adjusted cache {os.path.basename(adj_path)} is missing; '
            f'regenerate it with {REGENERATE_CMD}.')
    if sha256_file(raw_path) != raw_sha:
        raise StaleCacheError(
            f'raw cache {os.path.basename(raw_path)} changed since the '
            f'adjusted cache was generated (sha256 mismatch): the raw '
            f'cache was re-fetched and the adjusted cache is stale. '
            f'Regenerate it with {REGENERATE_CMD}.')
    if sha256_file(adj_path) != adj_sha:
        raise StaleCacheError(
            f'adjusted cache {os.path.basename(adj_path)} changed since '
            f'its manifest was written (sha256 mismatch). Regenerate it '
            f'with {REGENERATE_CMD}.')
    generated_at = _parse_iso(adj_entry.get('generated_at'))
    fetched_at = _parse_iso(raw_entry.get('fetched_at'))
    if generated_at and fetched_at and generated_at < fetched_at:
        raise StaleCacheError(
            f'adjusted cache was generated at {generated_at} but the raw '
            f'cache it claims as its source was fetched later, at '
            f'{fetched_at}. Regenerate it with {REGENERATE_CMD}.')
    return manifest


def verify_adjusted_cache(cache_path, raw_path=RAW_CACHE,
                          adj_path=ADJ_CACHE, manifest_path=MANIFEST):
    """Run the freshness check when cache_path is the default adjusted
    cache. A --cache pointing elsewhere is the caller's explicit choice:
    no manifest covers it, so print a note to stderr and return None
    instead of failing the run."""
    if os.path.abspath(cache_path) != os.path.abspath(adj_path):
        print(f'note: custom cache {cache_path}; adjusted-cache freshness '
              f'check skipped (no manifest covers it)', file=sys.stderr)
        return None
    return check_adjusted_cache(raw_path, adj_path, manifest_path)


def verify_or_exit(cache_path, raw_path=RAW_CACHE, adj_path=ADJ_CACHE,
                   manifest_path=MANIFEST):
    """verify_adjusted_cache() for backtest main()s: a stale cache prints
    a clear error and exits 2 instead of simulating on old data."""
    try:
        return verify_adjusted_cache(cache_path, raw_path, adj_path,
                                     manifest_path)
    except StaleCacheError as e:
        print(f'ERROR: stale adjusted bars cache: {e}', file=sys.stderr)
        raise SystemExit(2) from None
