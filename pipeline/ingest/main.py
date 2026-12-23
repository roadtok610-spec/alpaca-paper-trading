"""CLI entry for one ingest run.

    python3 -m pipeline.ingest.main [--mode dry-run|write]
        [--registry PATH] [--report PATH] [--fixture PATH]
        [--run-id ID] [--cadence-state PATH]

--mode defaults to dry-run. Writes are enabled only when the mode is
write AND the PIPELINE_WRITES_ENABLED repo variable is set (it is not
set in PR 1, so every real run is a dry run).

The workflow is dispatch-only (the Phase 2 shadow schedule was
removed after the Dec 22, 2026 shadow day), but the CLI keeps the
guard: with --event-name schedule the run is a shadow tick. It
forces dry-run with writes disabled regardless of --mode or the
repo variable, and consults the shadow guard first: outside the
pinned UTC window (--shadow-date / --shadow-not-before-utc) it exits
0 before any fetch with an outside_shadow_date evidence report.
Manual dispatch never consults the guard. --cadence-state PATH
supplies the caller-held last-attempt cadence state (cadence.py):
a missing file seeds empty state explicitly, the updated state is
written back after the run even on failure (attempts count), and
an unreadable/malformed file fails closed before any fetch. The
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
from datetime import datetime, timezone

from .fetcher import Transport, UrllibTransport
from .registry import DEFAULT_REGISTRY_PATH, load_registry
from .run import run_ingest
from .shadow import evaluate_shadow_guard
from pipeline.mock_r2 import MockR2


class _FixtureTransport(Transport):
    """Serve one local RSS file for every fetch (local dev only)."""

    def __init__(self, path):
        with open(path, "rb") as fh:
            self.body = fh.read()
        self.calls = []

    def get(self, url, headers, timeout):
        self.calls.append(url)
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
    parser.add_argument("--cadence-state", default=None,
                        help="JSON file holding last-attempt cadence "
                             "state; seeded empty if missing, "
                             "written back after the run.")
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
        else:
            cadence_state = {}
    registry = load_registry(args.registry)
    transport = (_FixtureTransport(args.fixture) if args.fixture
                 else UrllibTransport())
    # A scheduled shadow tick can never write, whatever --mode or
    # the repo variable say (Ben's Phase 2 gate: null writer only).
    scheduled = args.event_name == "schedule"
    report = run_ingest(
        registry=registry, transport=transport, store=MockR2(),
        mode="dry-run" if scheduled else args.mode,
        writes_enabled=(False if scheduled
                        else _writes_enabled_from_env()),
        run_id=args.run_id, cadence_state=cadence_state)
    if args.cadence_state and cadence_state is not None:
        # Written back even when the run failed: the attempt counts
        # against cadence either way (attempts-counting).
        with open(args.cadence_state, "w", encoding="utf-8") as fh:
            json.dump(cadence_state, fh, indent=2, sort_keys=True)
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
