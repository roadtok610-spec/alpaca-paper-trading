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
from datetime import datetime, timezone

WATCHLIST_KEY = "config/yahoo-watchlist.json"
MAX_TICKERS = 10
_TICKER = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")


class WatchlistError(Exception):
    """Named failure: code is stable for log grep/alerting."""
    def __init__(self, message, code="watchlist_error",
                 hint=""):
        super().__init__(message)
        self.code = code
        self.hint = hint


def normalize_ticker(raw):
    ticker = (raw or "").strip().upper()
    if not _TICKER.match(ticker):
        raise WatchlistError("invalid ticker %r" % (raw,), code="invalid_ticker", hint="ticker must match ^[A-Z][A-Z0-9.-]{0,9}$ after upper-casing")
    return ticker


def parse_watchlist(body):
    """Return validated entry list; raise WatchlistError."""
    try:
        data = json.loads(body.decode("utf-8")
                          if isinstance(body, bytes) else body)
    except (ValueError, UnicodeDecodeError) as exc:
        raise WatchlistError("watchlist unparseable: %s" % exc, code="watchlist_unparseable", hint="stored object is not valid JSON; inspect/repair config/yahoo-watchlist.json in R2")
    entries = data.get("tickers") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise WatchlistError("watchlist needs tickers list", code="watchlist_schema", hint="expected {\"tickers\": [entries]}")
    if len(entries) > MAX_TICKERS:
        raise WatchlistError("watchlist over cap %d" % MAX_TICKERS, code="watchlist_over_cap", hint="stored list exceeds cap; remove entries before adding")
    seen = set()
    out = []
    for e in entries:
        if not isinstance(e, dict):
            raise WatchlistError("watchlist entry not object", code="watchlist_schema", hint="each entry must be an object with ticker/added_by/added_at/reason")
        ticker = normalize_ticker(e.get("ticker"))
        if ticker in seen:
            raise WatchlistError("duplicate ticker %s" % ticker, code="duplicate_ticker", hint="stored list has duplicates; repair before editing")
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
            raise WatchlistError("remove %s not on list" % remove, code="remove_not_on_list", hint="check spelling against the before-list printed above")
        entries = [e for e in entries
                   if e["ticker"] != remove]
        tickers.remove(remove)
    if add:
        add = normalize_ticker(add)
        if add in tickers:
            raise WatchlistError("add %s already on list" % add, code="add_already_on_list", hint="no change needed; ticker already watched")
        if len(entries) >= MAX_TICKERS:
            raise WatchlistError(
                "watchlist at cap %d; name a remove to add %s"
                % (MAX_TICKERS, add),
                code="add_at_cap_without_remove",
                hint="re-dispatch with remove=<ticker> naming "
                     "the entry to swap out")
        stamp = (now or datetime.now(timezone.utc)).strftime(
            "%Y-%m-%dT%H:%M:%SZ")
        entries.append({"ticker": add, "added_by": actor,
                        "added_at": stamp, "reason": reason})
    if not add and not remove:
        raise WatchlistError("nothing to do: give add/remove", code="nothing_to_do", hint="dispatch with add and/or remove set")
    return entries


def serialize(entries):
    return json.dumps({"tickers": entries}, indent=2,
                      sort_keys=True).encode("utf-8")


def _log(lines, line):
    print(line, flush=True)
    lines.append(line)


def _fmt_entries(entries):
    if not entries:
        return ["  (empty list)"]
    return ["  %d. %s added_by=%s added_at=%s reason=%r"
            % (i + 1, e["ticker"], e["added_by"] or "-",
               e["added_at"] or "-", e["reason"])
            for i, e in enumerate(entries)]


def _write_summary(lines):
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        print("[yahoo-watchlist] step_summary=skipped "
              "(GITHUB_STEP_SUMMARY unset)")
        return
    with open(path, "a", encoding="utf-8") as fh:
        fh.write("## Yahoo watchlist edit\n\n```text\n"
                 + "\n".join(lines) + "\n```\n")
    print("[yahoo-watchlist] step_summary=written path_set=yes")


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--add", default="")
    p.add_argument("--remove", default="")
    p.add_argument("--reason", default="")
    p.add_argument("--actor", default="primary")
    args = p.parse_args(argv)
    lines = []
    log = lambda line: _log(lines, line)  # noqa: E731
    log("[yahoo-watchlist] START key=%s cap=%d"
        % (WATCHLIST_KEY, MAX_TICKERS))
    log("[yahoo-watchlist] inputs add=%r remove=%r reason=%r "
        "actor=%r" % (args.add, args.remove, args.reason,
                      args.actor))
    from .writer import (R2StoreError, StoreObjectAbsent,
                         make_r2_store)
    try:
        # Validation decisions, each logged pass/fail+value.
        for name, raw in (("add", args.add),
                          ("remove", args.remove)):
            if raw:
                log("[yahoo-watchlist] validate %s=%r -> %s PASS"
                    % (name, raw, normalize_ticker(raw)))
            else:
                log("[yahoo-watchlist] validate %s='' "
                    "(not requested) SKIP" % name)
        if not args.reason.strip():
            raise WatchlistError(
                "reason is required for the audit trail",
                code="missing_reason",
                hint="re-dispatch with reason=<why>")
        log("[yahoo-watchlist] validate reason present PASS "
            "chars=%d" % len(args.reason))
        store = make_r2_store("write", True)
        log("[yahoo-watchlist] r2 store constructed mode=write")
        try:
            body, etag = store.get_object_with_etag(
                WATCHLIST_KEY)
            entries = parse_watchlist(body)
            log("[yahoo-watchlist] r2 read exists=yes size=%d "
                "etag=%s entries=%d cap_state=%d/%d"
                % (len(body), etag, len(entries),
                   len(entries), MAX_TICKERS))
        except StoreObjectAbsent:
            entries, etag = [], None
            log("[yahoo-watchlist] r2 read exists=no size=0 "
                "etag=None entries=0 cap_state=0/%d "
                "(first edit creates the object)"
                % MAX_TICKERS)
        log("[yahoo-watchlist] before-list:")
        for line in _fmt_entries(entries):
            log(line)
        new = apply_change(entries, add=args.add or None,
                           remove=args.remove or None,
                           actor=args.actor,
                           reason=args.reason)
        log("[yahoo-watchlist] apply_change PASS "
            "before=%d after=%d cap_state=%d/%d"
            % (len(entries), len(new), len(new),
               MAX_TICKERS))
        log("[yahoo-watchlist] after-list:")
        for line in _fmt_entries(new):
            log(line)
        payload = serialize(new)
        log("[yahoo-watchlist] r2 write attempt key=%s "
            "size=%d condition=%s etag_before=%s"
            % (WATCHLIST_KEY, len(payload),
               "if-match" if etag else "if-none-match:*",
               etag))
        result = store.put_object_if_match(
            WATCHLIST_KEY, payload, etag)
        # Read back to log the new etag and prove the write.
        body2, etag2 = store.get_object_with_etag(
            WATCHLIST_KEY)
        verify = parse_watchlist(body2)
        ok = [e["ticker"] for e in verify] == \
            [e["ticker"] for e in new]
        log("[yahoo-watchlist] r2 write PASS result=%s "
            "etag_before=%s etag_after=%s readback_size=%d "
            "readback_matches=%s"
            % (result, etag, etag2, len(body2), ok))
        if not ok:
            raise WatchlistError(
                "readback list differs from written list",
                code="readback_mismatch",
                hint="concurrent edit suspected; re-check "
                     "the list before re-dispatching")
        log("[yahoo-watchlist] SUCCESS add=%s remove=%s "
            "actor=%s now=[%s]"
            % (args.add or "-", args.remove or "-",
               args.actor,
               ",".join(e["ticker"] for e in new)))
        _write_summary(lines)
        return 0
    except WatchlistError as exc:
        log("[yahoo-watchlist] FAILURE code=%s error=%s "
            "hint=%s" % (exc.code, exc, exc.hint or "-"))
        _write_summary(lines)
        return 1
    except R2StoreError as exc:
        code = getattr(exc, "reason", "r2_error")
        hint = ("concurrent edit won the race; re-dispatch "
                "against the new list" if code ==
                "r2_etag_conflict" else
                "check R2 credentials/bucket config in "
                "Actions secrets; no partial write was made")
        log("[yahoo-watchlist] FAILURE code=%s status=%s "
            "error=%s hint=%s"
            % (code, getattr(exc, "status", None), exc, hint))
        _write_summary(lines)
        return 1
    except Exception as exc:  # named, never a bare traceback
        log("[yahoo-watchlist] FAILURE code=unexpected_%s "
            "error=%r hint=see traceback in run log; list "
            "unchanged unless r2 write PASS printed above"
            % (type(exc).__name__, exc))
        _write_summary(lines)
        raise


if __name__ == "__main__":
    sys.exit(main())
