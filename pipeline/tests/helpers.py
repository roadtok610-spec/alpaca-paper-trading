"""Shared test helpers.

EDGAR 8-K/6-K (Dec 25, 2026) and CNBC/Benzinga q30 (Dec 26,
2026) are enabled in the shipped registry, shadow-first, but
most fixture transports in this suite serve a
single Google News RSS file and no USER_AGENT_CONTACT is set in
the test environment -- a default-registry run would (correctly)
fail closed on the EDGAR contact preflight. Tests whose subject
is Google/cadence/throttling/kill-switch behaviour therefore run
against a google-only copy of the registry; EDGAR enablement
itself is covered in test_ingest_edgar.py with the Atom fixture
and an explicit contact environment. The shipped enabled set is
pinned in test_ingest_registry.py / test_ingest_edgar.py, so this
helper cannot silently mask an enablement change.
"""
import copy

from pipeline.ingest.registry import load_registry


def google_only_registry():
    """Shipped registry, only Google News enabled (isolation)."""
    registry = copy.deepcopy(load_registry())
    for source in registry["sources"]:
        if source["family"] != "google-news":
            source["enabled"] = False
    return registry
