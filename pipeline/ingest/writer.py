"""Writers: the null writer only (PR 1).

The real R2 writer is not constructed unless two independent switches
are set: a repo variable enabling writes AND an explicit write mode on
a manual dispatch. Neither exists in PR 1's merged state, so the
factory returns the null writer for every PR 1 configuration. If both
switches were ever set before a real writer exists, the factory fails
closed instead of writing or silently dry-running.

The null writer records would-be objects (keys, sizes, operation
counts) and writes nothing; writes_attempted is always 0.
"""
from .caps import CapCounter


class WritePathUnavailable(Exception):
    """Both write switches are set but no real writer exists yet."""


class NullWriter:
    """Records would-be objects; writes nothing anywhere."""

    def __init__(self, caps=None):
        self.caps = caps or CapCounter()
        self.would_be = []

    @property
    def writes_attempted(self):
        return 0

    def put(self, key, body, content_type=None):
        """Reserve the would-be operation, then record (never write)."""
        if isinstance(body, str):
            body = body.encode("utf-8")
        size = len(body)
        # Reserve-before-request: a cap hit refuses before recording.
        self.caps.reserve(class_a=1, put=1, bytes_=size)
        entry = {"key": key, "size": size, "content_type": content_type}
        self.would_be.append(entry)
        return {"key": key, "size": size, "would_be": True}


def make_writer(mode, writes_enabled, caps=None):
    """Return the writer for this run's configuration.

    PR 1 returns the null writer for every reachable configuration.
    """
    if mode == "write" and writes_enabled:
        raise WritePathUnavailable(
            "write mode + writes enabled, but no real R2 writer exists "
            "in PR 1; refusing rather than writing")
    return NullWriter(caps=caps)
