"""Settled per-run caps (design §7, folded in 2026-12-20) + runtime guard.

Caps are enforced in-process, pre-request, with reserve-before-request
semantics. Attempts, not successes, are counted — deliberately
conservative, since some post-auth failures bill in their class while
auth failures do not. A counter failure fails closed: no writes.

Settled values: ≤100 Class A attempts/run (authoritative, ≤100k/month),
≤80 Put attempts/run inside the Class A budget, ≤500 Class B/run,
≤50 MB written/run, 120-second in-run runtime guard.
"""
import time

CLASS_A_PER_RUN = 100
PUT_PER_RUN = 80
CLASS_B_PER_RUN = 500
BYTES_PER_RUN = 50 * 1024 * 1024
RUNTIME_SECONDS = 120


class CapExceeded(Exception):
    """A reserve would breach a settled per-run cap."""


class CounterUnavailable(Exception):
    """The cap counter cannot be read or written: fail closed."""


class RuntimeGuardExceeded(Exception):
    """The 120-second in-run runtime guard tripped."""


class CapCounter:
    """In-memory per-run attempt counter with reserve-before-request."""

    def __init__(self):
        self.class_a_attempts = 0
        self.put_attempts = 0
        self.class_b_attempts = 0
        self.bytes_written = 0
        self._broken = False

    def simulate_failure(self):
        """Failure injection: reserves start raising CounterUnavailable."""
        self._broken = True

    def reserve(self, class_a=0, put=0, class_b=0, bytes_=0):
        """Reserve attempts before the request; refuse if over a cap.

        Refusing reserves nothing, so a cap hit issues zero requests.
        """
        if self._broken:
            raise CounterUnavailable("cap counter unavailable: fail closed")
        if self.class_a_attempts + class_a > CLASS_A_PER_RUN:
            raise CapExceeded("Class A cap %d/run would be exceeded"
                              % CLASS_A_PER_RUN)
        if self.put_attempts + put > PUT_PER_RUN:
            raise CapExceeded("Put cap %d/run would be exceeded"
                              % PUT_PER_RUN)
        if self.class_b_attempts + class_b > CLASS_B_PER_RUN:
            raise CapExceeded("Class B cap %d/run would be exceeded"
                              % CLASS_B_PER_RUN)
        if self.bytes_written + bytes_ > BYTES_PER_RUN:
            raise CapExceeded("bytes cap %d/run would be exceeded"
                              % BYTES_PER_RUN)
        self.class_a_attempts += class_a
        self.put_attempts += put
        self.class_b_attempts += class_b
        self.bytes_written += bytes_

    def usage(self):
        return {
            "class_a_attempts": self.class_a_attempts,
            "put_attempts": self.put_attempts,
            "class_b_attempts": self.class_b_attempts,
            "bytes_written": self.bytes_written,
        }


class RuntimeGuard:
    """120-second in-run guard; the scheduler timeout is the backstop."""

    def __init__(self, deadline_seconds=RUNTIME_SECONDS, clock=None):
        self._clock = clock or time.monotonic
        self._deadline = self._clock() + deadline_seconds

    def check(self):
        """Raise RuntimeGuardExceeded once the deadline has passed."""
        if self._clock() >= self._deadline:
            raise RuntimeGuardExceeded(
                "in-run runtime guard (%ds) tripped" % RUNTIME_SECONDS)

    def remaining_seconds(self):
        return max(0.0, self._deadline - self._clock())
