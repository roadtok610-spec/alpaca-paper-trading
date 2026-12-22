"""Tests for pipeline/ingest/caps.py — settled per-run caps.

Caps are enforced pre-request with reserve-before-request counting;
a counter failure fails closed. Attempts, not successes, are counted.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest.caps import (  # noqa: E402
    BYTES_PER_RUN,
    CLASS_A_PER_RUN,
    CLASS_B_PER_RUN,
    PUT_PER_RUN,
    RUNTIME_SECONDS,
    CapCounter,
    CapExceeded,
    CounterUnavailable,
    RuntimeGuard,
    RuntimeGuardExceeded,
)


class CapConstantsTestCase(unittest.TestCase):
    def test_settled_values(self):
        self.assertEqual(CLASS_A_PER_RUN, 100)
        self.assertEqual(PUT_PER_RUN, 80)
        self.assertEqual(CLASS_B_PER_RUN, 500)
        self.assertEqual(BYTES_PER_RUN, 50 * 1024 * 1024)
        self.assertEqual(RUNTIME_SECONDS, 120)


class CapCounterTestCase(unittest.TestCase):
    def test_reserve_and_usage(self):
        counter = CapCounter()
        counter.reserve(class_a=2, put=2, class_b=1, bytes_=100)
        self.assertEqual(counter.usage(), {
            "class_a_attempts": 2,
            "put_attempts": 2,
            "class_b_attempts": 1,
            "bytes_written": 100,
        })

    def test_class_a_cap_blocks_before_request(self):
        counter = CapCounter()
        counter.reserve(class_a=100)
        # The 101st attempt is refused before any request is issued.
        with self.assertRaises(CapExceeded):
            counter.reserve(class_a=1)
        self.assertEqual(counter.usage()["class_a_attempts"], 100)

    def test_put_cap_inside_class_a_budget(self):
        counter = CapCounter()
        counter.reserve(class_a=20, put=80)
        with self.assertRaises(CapExceeded):
            counter.reserve(class_a=1, put=1)

    def test_class_b_cap(self):
        counter = CapCounter()
        counter.reserve(class_b=500)
        with self.assertRaises(CapExceeded):
            counter.reserve(class_b=1)

    def test_bytes_cap(self):
        counter = CapCounter()
        counter.reserve(bytes_=BYTES_PER_RUN)
        with self.assertRaises(CapExceeded):
            counter.reserve(bytes_=1)

    def test_failed_reserve_counts_nothing(self):
        counter = CapCounter()
        counter.reserve(class_a=99)
        with self.assertRaises(CapExceeded):
            counter.reserve(class_a=2)
        self.assertEqual(counter.usage()["class_a_attempts"], 99)

    def test_counter_failure_fails_closed(self):
        counter = CapCounter()
        counter.simulate_failure()
        with self.assertRaises(CounterUnavailable):
            counter.reserve(class_a=1)
        # Nothing was reserved while the counter was broken.
        self.assertEqual(counter.usage()["class_a_attempts"], 0)


class RuntimeGuardTestCase(unittest.TestCase):
    def test_guard_passes_inside_budget(self):
        guard = RuntimeGuard(deadline_seconds=120)
        guard.check()  # no raise

    def test_guard_trips_past_deadline(self):
        guard = RuntimeGuard(deadline_seconds=0)
        with self.assertRaises(RuntimeGuardExceeded):
            guard.check()

    def test_guard_reports_remaining(self):
        guard = RuntimeGuard(deadline_seconds=120)
        self.assertGreater(guard.remaining_seconds(), 0)
        self.assertLessEqual(guard.remaining_seconds(), 120)


if __name__ == "__main__":
    unittest.main()
