"""CLI entry for one ingest run.

    python3 -m pipeline.ingest.main [--mode dry-run|write]
        [--registry PATH] [--report PATH] [--fixture PATH]
        [--run-id ID] [--cadence-state PATH]

--mode defaults to dry-run. Writes are enabled only when the mode is
write AND the PIPELINE_WRITES_ENABLED repo variable is set; either
gate off is a dry run through the null writer. The variable stays
unset until Ben's Phase 3 canary go-ahead.

The workflow is dispatch-only (the Phase 2 shadow schedule was
removed after the Dec 22, 2026 shadow day), but the CLI keeps the
guard: with --event-name schedule the run is a shadow tick. It
forces dry-run with writes disabled regardless of --mode or the
repo variable, and consults the shadow guard first: outside the
pinned UTC window (--shadow-date / --shadow-not-before-utc) it exits
0 before any fetch with an outside_shadow_date evidence report.
Manual dispatch never consults the guard. --cadence-state PATH
supplies the caller-held last-attempt cadence state (cadence.py):
a missing file fails closed before any fetch (missing state is
never "never attempted") unless --seed-cadence-state is given —
the explicit operator seeding action, recorded as
operator-seeded entries for enabled slow sources so it is
distinguishable from a lost file. The updated state is written
back in a finally, even when the run raises (attempts count,
including outcome_unknown), and an unreadable/malformed file
fails closed before any fetch. The
workflow does not pass it — while R2 writes stay dormant there is
no durable cross-run store, so sources slower than the 15-minute
tick fail closed (skipped, recorded) in scheduled runs. Every
report carries
fetch_attempted unconditionally (True once a run reaches the fetch
path, False on a guard exit) so coverage denominators never depend
on event type. --fixture feeds a local
RSS file instead of the network; it is a local-dev aid only and the
workflow never passes it. Exit 0 on a successful run, 1 on failure.
The JSON report goes to stdout and, with --report, to a file.
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone

from .fetcher import Transport, UrllibTransport
from .cadence import is_slow, seed_entry
from .registry import (
    DEFAULT_REGISTRY_PATH,
    enabled_sources,
    load_registry,
)
from .run import run_ingest
from .seen_set import fetch_prior_report
from .shadow import evaluate_shadow_guard


class _FixtureTransport(Transport):
    """Serve one local RSS file for every fetch (local dev only).

    EDGAR (sec.gov) and outlet-Atom (Business Insider,
    feeds.businessinsider.com) fetches get a minimal empty Atom
    feed and Alpaca News (data.alpaca.markets) and Finnhub
    (finnhub.io) fetches an empty news page instead: the fixture
    file is RSS, and serving it to the Atom or JSON parser would
    fail the local dry run for a reason that says nothing about
    the code under test. (Business Insider is q30 phase-offset
    15, so without this the CLI fixture tests passed on :00/:30
    ticks and failed on :15/:45 ticks -- CI run 52635004194,
    Dec 29, 2026.) Zero EDGAR/Alpaca/Business Insider records
    locally is the honest fixture result; the workflow never
    passes --fixture. A test pins that every enabled source
    kind gets a parseable fixture shape, so a new enabled
    Atom/JSON host fails there first, not by tick luck.
    """

    EMPTY_ATOM = (b'<?xml version="1.0" encoding="UTF-8"?>'
                  b'<feed xmlns="http://www.w3.org/2005/Atom">'
                  b"<title>fixture</title></feed>")
    EMPTY_ALPACA_NEWS = b'{"news": [], "next_page_token": null}'
    EMPTY_FINNHUB_NEWS = b"[]"

    def __init__(self, path):
        with open(path, "rb") as fh:
            self.body = fh.read()
        self.calls = []

    def get(self, url, headers, timeout):
        self.calls.append(url)
        if "://www.sec.gov/" in url \
                or "://feeds.businessinsider.com/" in url:
            return 200, {}, self.EMPTY_ATOM
        if "://data.alpaca.markets/" in url:
            return 200, {}, self.EMPTY_ALPACA_NEWS
        if "://finnhub.io/" in url:
            return 200, {}, self.EMPTY_FINNHUB_NEWS
        return 200, {}, self.body


def _writes_enabled_from_env():
    return os.environ.get("PIPELINE_WRITES_ENABLED", "").strip().lower() \
        in ("1", "true", "yes")


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Run one news ingest tick (dry-run by default).")
    parser.add_argument("--mode", choices=("dry-run", "write"),
                        default="dry-run")
    parser.add_argument("--registry", default=DEFAULT_REGISTRY_PATH)
    parser.add_argument("--report", default=None,
                        help="Write the JSON run report to this file.")
    parser.add_argument("--fixture", default=None,
                        help="Local RSS file to fetch instead of the "
                             "network (local dev only).")
    parser.add_argument("--run-id", default=None)
    parser.add_argument("--window-key", default=None,
                        help="Duplicate-guard q15 slot "
                             "YYYYMMDDTHHMMZ; default derives "
                             "the slot containing now.")
    parser.add_argument("--force-window", action="store_true",
                        help="Explicit recorded retry past an "
                             "existing ingest claim.")
    parser.add_argument("--cadence-state", default=None,
                        help="JSON file holding last-attempt cadence "
                             "state; must exist (missing fails "
                             "closed), written back after the run.")
    parser.add_argument("--seed-cadence-state", action="store_true",
                        help="Explicit operator seeding: create the "
                             "--cadence-state file if missing and "
                             "add operator-seeded entries for "
                             "enabled slow sources with no entry.")
    parser.add_argument("--event-name", default="workflow_dispatch",
                        help="GitHub event name; 'schedule' makes "
                             "this a Phase 2 shadow tick.")
    parser.add_argument("--shadow-date", default=None,
                        help="Pinned shadow date YYYY-MM-DD (UTC); "
                             "required for scheduled ticks.")
    parser.add_argument("--shadow-not-before-utc", default=None,
                        help="Earliest fetching tick HH:MM UTC on "
                             "the shadow date.")
    args = parser.parse_args(argv)

    shadow = None
    if args.event_name == "schedule":
        # Fail closed on missing window config: a scheduled tick
        # without a pinned window must never fetch.
        if not args.shadow_date or not args.shadow_not_before_utc:
            parser.error("scheduled ticks require --shadow-date and "
                         "--shadow-not-before-utc")
        shadow = evaluate_shadow_guard(
            datetime.now(timezone.utc),
            shadow_date=args.shadow_date,
            not_before=args.shadow_not_before_utc)
        if not shadow["fetch_allowed"]:
            report = {
                "outcome": "guard_exit",
                "reason": shadow["reason"],
                "mode": "dry-run",
                "fetch_attempted": False,
                "writes_attempted": 0,
                "shadow": shadow,
            }
            text = json.dumps(report, indent=2, sort_keys=True)
            if args.report:
                with open(args.report, "w", encoding="utf-8") as fh:
                    fh.write(text + "\n")
            print(text)
            return 0

    if args.seed_cadence_state and not args.cadence_state:
        parser.error("--seed-cadence-state requires --cadence-state")
    registry = load_registry(args.registry)
    cadence_state = None
    if args.cadence_state:
        if os.path.exists(args.cadence_state):
            try:
                with open(args.cadence_state, encoding="utf-8") as fh:
                    cadence_state = json.load(fh)
            except (OSError, ValueError) as exc:
                # Fail closed: guessing cadence state burns quota.
                print(json.dumps({
                    "outcome": "failed",
                    "reason": "cadence_state_unreadable",
                    "detail": str(exc),
                    "fetch_attempted": False,
                    "writes_attempted": 0,
                }, indent=2, sort_keys=True))
                return 1
        elif args.seed_cadence_state:
            cadence_state = {}
        else:
            # Missing state is never "never attempted": a lost
            # file must not silently re-seed and poll a slow
            # source. Seeding is the explicit operator action
            # above, distinguishable in the record.
            print(json.dumps({
                "outcome": "failed",
                "reason": "cadence_state_missing",
                "detail": "--cadence-state file %r does not exist; "
                          "pass --seed-cadence-state for explicit "
                          "operator seeding" % args.cadence_state,
                "fetch_attempted": False,
                "writes_attempted": 0,
            }, indent=2, sort_keys=True))
            return 1
        if args.seed_cadence_state \
                and isinstance(cadence_state, dict):
            seeded_at = datetime.now(timezone.utc)
            for entry in enabled_sources(registry):
                if is_slow(entry) \
                        and entry["id"] not in cadence_state:
                    cadence_state[entry["id"]] = \
                        seed_entry(seeded_at)
    transport = (_FixtureTransport(args.fixture) if args.fixture
                 else UrllibTransport())
    # Previous-tick seen-set state (Primary locked bars Dec 28,
    # 2026): fetch the prior run's ingest-report artifact via
    # the Actions API (workflow grants actions: read, read-only
    # same repo; token scoped to this step's env). Any failure
    # is prior_missing with a named reason -- never a cache
    # fallback, never a tick failure. Local/fixture runs have no
    # Actions identity and seed fresh, stated in the report.
    def _env_int(name):
        try:
            return int(os.environ.get(name) or "")
        except ValueError:
            return None
    github_run_id = _env_int("GITHUB_RUN_ID")
    github_run_attempt = _env_int("GITHUB_RUN_ATTEMPT")
    prior_report, prior_missing_reason = fetch_prior_report(
        repo=os.environ.get("GITHUB_REPOSITORY"),
        token=os.environ.get("GITHUB_TOKEN"),
        current_run_id=github_run_id)
    # A scheduled shadow tick can never write, whatever --mode or
    # the repo variable say (Ben's Phase 2 gate: null writer only).
    scheduled = args.event_name == "schedule"
    try:
        report = run_ingest(
            registry=registry, transport=transport,
            mode="dry-run" if scheduled else args.mode,
            writes_enabled=(False if scheduled
                            else _writes_enabled_from_env()),
            run_id=args.run_id, cadence_state=cadence_state,
            window_key=args.window_key or None,
            force_window=args.force_window,
            # Explicit so tests can patch time.sleep instead of
            # waiting out the per-host spacing interval.
            sleep=time.sleep,
            prior_report=prior_report,
            prior_missing_reason=prior_missing_reason,
            github_run_id=github_run_id,
            github_run_attempt=github_run_attempt)
    finally:
        if args.cadence_state and cadence_state is not None:
            # Written back in a finally, even when the run raised:
            # attempts count either way (attempts-counting), and an
            # outcome_unknown attempt or an earlier source's
            # recorded attempt must reach the file or a crash loop
            # resets eligibility.
            with open(args.cadence_state, "w",
                      encoding="utf-8") as fh:
                json.dump(cadence_state, fh, indent=2,
                          sort_keys=True)
                fh.write("\n")
    report["fetch_attempted"] = True
    if shadow is not None:
        report["shadow"] = shadow
    text = json.dumps(report, indent=2, sort_keys=True)
    if args.report:
        with open(args.report, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
    print(text)
    return 0 if report["outcome"] == "success" else 1


if __name__ == "__main__":
    raise SystemExit(main())
