"""CLI entry for one ingest run.

    python3 -m pipeline.ingest.main [--mode dry-run|write]
        [--registry PATH] [--report PATH] [--fixture PATH]
        [--run-id ID]

--mode defaults to dry-run. Writes are enabled only when the mode is
write AND the PIPELINE_WRITES_ENABLED repo variable is set (it is not
set in PR 1, so every real run is a dry run). --fixture feeds a local
RSS file instead of the network; it is a local-dev aid only and the
workflow never passes it. Exit 0 on a successful run, 1 on failure.
The JSON report goes to stdout and, with --report, to a file.
"""
import argparse
import json
import os
import sys

from .fetcher import Transport, UrllibTransport
from .registry import DEFAULT_REGISTRY_PATH, load_registry
from .run import run_ingest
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
    args = parser.parse_args(argv)

    registry = load_registry(args.registry)
    transport = (_FixtureTransport(args.fixture) if args.fixture
                 else UrllibTransport())
    report = run_ingest(
        registry=registry, transport=transport, store=MockR2(),
        mode=args.mode,
        writes_enabled=_writes_enabled_from_env(),
        run_id=args.run_id)
    text = json.dumps(report, indent=2, sort_keys=True)
    if args.report:
        with open(args.report, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
    print(text)
    return 0 if report["outcome"] == "success" else 1


if __name__ == "__main__":
    raise SystemExit(main())
