"""Dynamic Yahoo watchlist (Ben direct Jan 2, 2027).

Primary controls which tickers Yahoo polls via the
yahoo-watchlist.yml workflow_dispatch; the list lives at
config/yahoo-watchlist.json in R2 (Actions holds direct R2
credentials, so no Worker allowlist change is needed).
Max 10 entries; each carries who/when/why. Add at cap without
a named remove fails closed. Writes are etag-gated.
"""
import argparse
import json
import os
import re
import sys
import urllib.request
from datetime import datetime, timezone

WATCHLIST_KEY = "config/yahoo-watchlist.json"
MAX_TICKERS = 10
_TICKER = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")


class WatchlistError(Exception):
    pass


def normalize_ticker(raw):
    ticker = (raw or "").strip().upper()
    if not _TICKER.match(ticker):
        raise WatchlistError("invalid ticker %r" % (raw,))
    return ticker


def parse_watchlist(body):
    """Return validated entry list; raise WatchlistError."""
    try:
        data = json.loads(body.decode("utf-8")
                          if isinstance(body, bytes) else body)
    except (ValueError, UnicodeDecodeError) as exc:
        raise WatchlistError("watchlist unparseable: %s" % exc)
    entries = data.get("tickers") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise WatchlistError("watchlist needs tickers list")
    if len(entries) > MAX_TICKERS:
        raise WatchlistError("watchlist over cap %d" % MAX_TICKERS)
    seen = set()
    out = []
    for e in entries:
        if not isinstance(e, dict):
            raise WatchlistError("watchlist entry not object")
        ticker = normalize_ticker(e.get("ticker"))
        if ticker in seen:
            raise WatchlistError("duplicate ticker %s" % ticker)
        seen.add(ticker)
        out.append({"ticker": ticker,
                    "added_by": str(e.get("added_by") or ""),
                    "added_at": str(e.get("added_at") or ""),
                    "reason": str(e.get("reason") or "")})
    return out


def apply_change(entries, add=None, remove=None, actor="",
                 reason="", now=None):
    entries = [dict(e) for e in entries]
    tickers = [e["ticker"] for e in entries]
    if remove:
        remove = normalize_ticker(remove)
        if remove not in tickers:
            raise WatchlistError("remove %s not on list" % remove)
        entries = [e for e in entries
                   if e["ticker"] != remove]
        tickers.remove(remove)
    if add:
        add = normalize_ticker(add)
        if add in tickers:
            raise WatchlistError("add %s already on list" % add)
        if len(entries) >= MAX_TICKERS:
            raise WatchlistError(
                "watchlist at cap %d; name a remove to add %s"
                % (MAX_TICKERS, add))
        stamp = (now or datetime.now(timezone.utc)).strftime(
            "%Y-%m-%dT%H:%M:%SZ")
        entries.append({"ticker": add, "added_by": actor,
                        "added_at": stamp, "reason": reason})
    if not add and not remove:
        raise WatchlistError("nothing to do: give add/remove")
    return entries


def serialize(entries):
    return json.dumps({"tickers": entries}, indent=2,
                      sort_keys=True).encode("utf-8")


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--add", default="")
    p.add_argument("--remove", default="")
    p.add_argument("--reason", default="")
    p.add_argument("--actor", default="primary")
    args = p.parse_args(argv)
    from .writer import (StoreObjectAbsent, make_r2_store)
    store = make_r2_store("write", True)
    try:
        body, etag = store.get_object_with_etag(WATCHLIST_KEY)
        entries = parse_watchlist(body)
    except StoreObjectAbsent:
        entries, etag = [], None
    new = apply_change(entries, add=args.add or None,
                       remove=args.remove or None,
                       actor=args.actor, reason=args.reason)
    store.put_object_if_match(WATCHLIST_KEY, serialize(new),
                              etag)
    summary = ("Yahoo watchlist: add=%s remove=%s reason=%s "
               "actor=%s now=[%s]" % (
                   args.add or "-", args.remove or "-",
                   args.reason or "-", args.actor,
                   ",".join(e["ticker"] for e in new)))
    print(summary)
    webhook = os.environ.get("SLACK_WEBHOOK_URL", "").strip()
    if webhook:
        req = urllib.request.Request(
            webhook,
            data=json.dumps({"text": summary}).encode(),
            headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=10).read()
    return 0


if __name__ == "__main__":
    sys.exit(main())
