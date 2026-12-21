"""Offline tests for pipeline/mock_r2.py. No network, no credentials."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.mock_r2 import (  # noqa: E402
    AuthError,
    InjectedFailure,
    MockR2,
    NoSuchKey,
    StorageClassError,
)


class RoundTripTestCase(unittest.TestCase):
    def setUp(self):
        self.r2 = MockR2()

    def test_put_get_head_delete_round_trip(self):
        self.r2.put_object("raw/2026-12-20/a.json", b'{"x": 1}',
                           content_type="application/json")
        got = self.r2.get_object("raw/2026-12-20/a.json")
        self.assertEqual(got["body"], b'{"x": 1}')
        self.assertEqual(got["size"], 8)
        head = self.r2.head_object("raw/2026-12-20/a.json")
        self.assertEqual(head["size"], 8)
        self.assertNotIn("body", head)
        self.r2.delete_object("raw/2026-12-20/a.json")
        with self.assertRaises(NoSuchKey):
            self.r2.get_object("raw/2026-12-20/a.json")

    def test_put_str_body_encodes_utf8(self):
        self.r2.put_object("k", "héllo")
        self.assertEqual(self.r2.get_object("k")["body"],
                         "héllo".encode("utf-8"))

    def test_missing_key_raises(self):
        with self.assertRaises(NoSuchKey):
            self.r2.get_object("nope")
        with self.assertRaises(NoSuchKey):
            self.r2.head_object("nope")

    def test_delete_missing_key_idempotent_and_free(self):
        self.r2.delete_object("nope")
        self.assertEqual(self.r2.class_a_attempts, 0)
        self.assertEqual(self.r2.class_b_attempts, 0)

    def test_overwrite_replaces_body_and_bytes(self):
        self.r2.put_object("k", b"12345")
        self.r2.put_object("k", b"12")
        self.assertEqual(self.r2.get_object("k")["body"], b"12")
        self.assertEqual(self.r2.stored_bytes, 2)
        self.assertEqual(self.r2.object_count, 1)


class ListPrefixTestCase(unittest.TestCase):
    def test_prefix_listing_sorted_and_scoped(self):
        r2 = MockR2()
        for key in ("raw/2026-12-20/b.json", "raw/2026-12-20/a.json",
                    "raw/2026-12-19/c.json", "normalized/x.json"):
            r2.put_object(key, b"{}")
        keys = [o["key"] for o in r2.list_objects("raw/2026-12-20/")]
        self.assertEqual(keys, ["raw/2026-12-20/a.json",
                                "raw/2026-12-20/b.json"])
        self.assertEqual(len(r2.list_objects()), 4)
        self.assertEqual(r2.list_objects("missing/"), [])


class AccountingTestCase(unittest.TestCase):
    def test_operation_counting_by_class(self):
        r2 = MockR2()
        r2.put_object("a", b"1")          # A (write)
        r2.put_object("b", b"22")         # A (write)
        r2.get_object("a")                # B (read)
        r2.head_object("a")               # B (read)
        r2.list_objects()                 # A (list)
        r2.delete_object("b")             # free
        self.assertEqual(r2.class_a_attempts, 3)
        self.assertEqual(r2.class_b_attempts, 2)

    def test_byte_accounting(self):
        r2 = MockR2()
        r2.put_object("a", b"x" * 100)
        r2.put_object("b", b"y" * 50)
        self.assertEqual(r2.stored_bytes, 150)
        r2.delete_object("a")
        self.assertEqual(r2.stored_bytes, 50)
        usage = r2.usage()
        self.assertEqual(usage["stored_bytes"], 50)
        self.assertEqual(usage["object_count"], 1)

    def test_failed_put_attempt_counts_billed(self):
        r2 = MockR2()
        r2.fail_next_puts(2)
        for _ in range(2):
            with self.assertRaises(InjectedFailure):
                r2.put_object("a", b"1")
        # Attempts-counting: post-auth failures are billed attempts,
        # and nothing was stored.
        self.assertEqual(r2.class_a_attempts, 2)
        self.assertEqual(r2.object_count, 0)
        r2.put_object("a", b"1")
        self.assertEqual(r2.class_a_attempts, 3)
        self.assertEqual(r2.object_count, 1)

    def test_auth_failure_unbilled(self):
        r2 = MockR2()
        r2.fail_next_puts_auth(1)
        with self.assertRaises(AuthError):
            r2.put_object("a", b"1")
        self.assertEqual(r2.class_a_attempts, 0)
        self.assertEqual(r2.object_count, 0)


class StorageClassTestCase(unittest.TestCase):
    def test_standard_default(self):
        r2 = MockR2()
        r2.put_object("a", b"1")
        self.assertEqual(r2.head_object("a")["storage_class"],
                         "STANDARD")

    def test_infrequent_access_rejected(self):
        r2 = MockR2()
        with self.assertRaises(StorageClassError):
            r2.put_object("a", b"1", storage_class="INFREQUENT_ACCESS")
        self.assertEqual(r2.object_count, 0)
        self.assertEqual(r2.class_a_attempts, 0)


class KillSwitchTestCase(unittest.TestCase):
    def test_absent_flag_is_clear(self):
        self.assertFalse(MockR2().kill_switch_tripped())

    def test_trip_and_clear(self):
        r2 = MockR2()
        r2.trip_kill_switch("usage at 95%", tripped_by="usage-monitor")
        self.assertTrue(r2.kill_switch_tripped())
        r2.clear_kill_switch(cleared_by="primary")
        self.assertFalse(r2.kill_switch_tripped())

    def test_unreadable_flag_fails_closed(self):
        r2 = MockR2()
        r2.set_kill_switch_unreadable(True)
        self.assertTrue(r2.kill_switch_tripped())

    def test_malformed_flag_fails_closed(self):
        r2 = MockR2()
        r2.put_object("control/kill-switch.json", b"not json")
        self.assertTrue(r2.kill_switch_tripped())

    def test_non_object_flag_fails_closed(self):
        for payload in (b"[1, 2]", b'"clear"', b"123", b"null"):
            r2 = MockR2()
            r2.put_object("control/kill-switch.json", payload)
            self.assertTrue(r2.kill_switch_tripped(), payload)


class ValidationTestCase(unittest.TestCase):
    def test_non_bytes_body_rejected_before_counting(self):
        r2 = MockR2()
        for body in (123, None):
            with self.assertRaises(TypeError):
                r2.put_object("a", body)
        self.assertEqual(r2.class_a_attempts, 0)
        self.assertEqual(r2.object_count, 0)

    def test_list_page_capped(self):
        r2 = MockR2()
        for i in range(5):
            r2.put_object("k%d" % i, b"1")
        self.assertEqual(len(r2.list_objects(max_keys=2)), 2)


class FilesystemBackingTestCase(unittest.TestCase):
    def test_persists_across_instances(self):
        with tempfile.TemporaryDirectory() as root:
            r2 = MockR2(root=root)
            r2.put_object("raw/2026-12-20/a.json", b"{}",
                          content_type="application/json")
            r2.trip_kill_switch("drill", tripped_by="test")
            again = MockR2(root=root)
            self.assertEqual(
                again.get_object("raw/2026-12-20/a.json")["body"], b"{}")
            self.assertTrue(again.kill_switch_tripped())
            again.delete_object("raw/2026-12-20/a.json")
            third = MockR2(root=root)
            with self.assertRaises(NoSuchKey):
                third.get_object("raw/2026-12-20/a.json")

    def test_key_cannot_escape_root_or_use_meta_key(self):
        with tempfile.TemporaryDirectory() as root:
            r2 = MockR2(root=root)
            with self.assertRaises(ValueError):
                r2.put_object("../escape.json", b"{}")
            with self.assertRaises(ValueError):
                r2.put_object(".mock-r2-meta.json", b"{}")
            self.assertEqual(r2.class_a_attempts, 0)
            self.assertEqual(r2.object_count, 0)


if __name__ == "__main__":
    unittest.main()
