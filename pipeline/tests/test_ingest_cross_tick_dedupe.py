"""Offline tests for cross-tick dedupe (QA build slice, Dec 24 2026).

Ben ruling via Primary (#pipeline ts 1798150390.912049, reassigned
to QA ts 1798150424.422599): code filters already-curated records
before headline triage, keyed by (record_id, content_hash); Data
never tracks seen IDs. Pipeline interface constraints (#pipeline
ts 1798151155.556639) are pinned here: explicit already_curated
completeness bucket, curated decisions (not prior manifests) as
the source of truth, edited versions resurface, unknown/duplicate
input fails loudly. Pure functions only -- no network, no R2.
"""
import unittest

from pipeline.ingest.cross_tick_dedupe import (
    DedupeError,
    current_record_keys,
    filter_already_curated,
    parse_curated_decision_key,
    parse_headline_reject_log,
    resolve_decision_keys,
)
from pipeline.ingest.headline_triage import TriageError, validate_triage


def record(record_id, content_hash):
    return {"record_id": record_id, "content_hash": content_hash}


CURRENT = [record("aaa111", "hash-a"), record("bbb222", "hash-b"),
           record("ccc333", "hash-c")]

MANIFEST = {"sources": [{"source": "google-news",
                         "record_ids": ["aaa111", "bbb222",
                                        "ccc333"]}]}


class FilterAlreadyCuratedTests(unittest.TestCase):
    def test_no_prior_decisions_everything_is_new(self):
        report = filter_already_curated(CURRENT, [])
        self.assertEqual(report["new_ids"],
                         ["aaa111", "bbb222", "ccc333"])
        self.assertEqual(report["already_curated_ids"], [])
        self.assertEqual(report["resurfaced_ids"], [])
        self.assertTrue(report["complete"])

    def test_exact_repeat_is_filtered(self):
        report = filter_already_curated(
            CURRENT, [("bbb222", "hash-b")])
        self.assertEqual(report["already_curated_ids"], ["bbb222"])
        self.assertEqual(report["new_ids"], ["aaa111", "ccc333"])
        self.assertEqual(report["items_seen"], 3)
        self.assertTrue(report["complete"])

    def test_edited_version_resurfaces_as_new(self):
        # Same record_id, changed hash: an edited article is a new
        # version, never filtered by the prior decision.
        report = filter_already_curated(
            CURRENT, [("bbb222", "hash-b-old")])
        self.assertEqual(report["already_curated_ids"], [])
        self.assertIn("bbb222", report["new_ids"])
        self.assertEqual(report["resurfaced_ids"], ["bbb222"])

    def test_all_repeats_leave_nothing_to_triage(self):
        report = filter_already_curated(
            CURRENT, [(r["record_id"], r["content_hash"])
                      for r in CURRENT])
        self.assertEqual(report["new_ids"], [])
        self.assertEqual(report["already_curated"], 3)
        self.assertTrue(report["complete"])

    def test_order_is_record_order_not_decision_order(self):
        report = filter_already_curated(
            CURRENT, [("ccc333", "hash-c"), ("aaa111", "hash-a")])
        self.assertEqual(report["already_curated_ids"],
                         ["aaa111", "ccc333"])
        self.assertEqual(report["new_ids"], ["bbb222"])

    def test_exact_duplicate_prior_pairs_collapse_counted(self):
        report = filter_already_curated(
            CURRENT, [("bbb222", "hash-b"), ("bbb222", "hash-b")])
        self.assertEqual(report["prior_decision_pairs"], 1)
        self.assertEqual(report["duplicate_prior_pairs"], 1)
        self.assertEqual(report["already_curated_ids"], ["bbb222"])

    def test_prior_decision_for_other_article_is_inert(self):
        report = filter_already_curated(
            CURRENT, [("zzz999", "hash-z")])
        self.assertEqual(report["new"], 3)
        self.assertEqual(report["already_curated"], 0)

    def test_duplicate_current_record_id_fails_loudly(self):
        with self.assertRaises(DedupeError):
            filter_already_curated(
                [record("aaa111", "hash-a"),
                 record("aaa111", "hash-a2")], [])

    def test_missing_content_hash_fails_loudly(self):
        with self.assertRaises(DedupeError):
            filter_already_curated([{"record_id": "aaa111"}], [])

    def test_malformed_prior_pair_fails_loudly(self):
        for bad in ["bbb222", ("bbb222",), ("bbb222", ""),
                    (None, "hash-b"), ("bad/id", "hash-b")]:
            with self.assertRaises(DedupeError, msg=repr(bad)):
                filter_already_curated(CURRENT, [bad])

    def test_bare_string_inputs_refused(self):
        with self.assertRaises(DedupeError):
            filter_already_curated("aaa111", [])
        with self.assertRaises(DedupeError):
            filter_already_curated(CURRENT, "bbb222")

    def test_sha256_prefixed_real_hash_shape_accepted(self):
        # canonical.content_hash emits "sha256:<64 hex>"; live
        # dedupe run 51893899191 failed fast on exactly this shape
        # because validation forbade the colon.
        real = "sha256:" + "b" * 64
        current = [record("a" * 64, real)]
        self.assertEqual(current_record_keys(current),
                         [("a" * 64, real)])
        report = filter_already_curated(current, [("a" * 64, real)])
        self.assertEqual(report["already_curated_ids"], ["a" * 64])
        # A changed prefixed hash is an edited version: resurfaces.
        report = filter_already_curated(
            current, [("a" * 64, "sha256:" + "c" * 64)])
        self.assertEqual(report["resurfaced_ids"], ["a" * 64])

    def test_malformed_prefixed_hash_fails_loudly(self):
        for bad in ["sha256:", "sha256:bad/hash", "md5:" + "b" * 64,
                    "sha256:a:b", ":abc"]:
            with self.assertRaises(DedupeError, msg=repr(bad)):
                filter_already_curated(
                    [record("aaa111", bad)], [])

    def test_current_record_keys_validates_shape(self):
        self.assertEqual(
            current_record_keys(CURRENT),
            [("aaa111", "hash-a"), ("bbb222", "hash-b"),
             ("ccc333", "hash-c")])
        with self.assertRaises(DedupeError):
            current_record_keys([["aaa111", "hash-a"]])


class CompletenessBucketTests(unittest.TestCase):
    def test_three_way_partition_is_complete(self):
        report = validate_triage(
            MANIFEST, reject_ids=["aaa111"], survivor_ids=["bbb222"],
            already_curated_ids=["ccc333"])
        self.assertEqual(report["items_seen"], 3)
        self.assertEqual(report["already_curated"], 1)
        self.assertTrue(report["complete"])

    def test_two_list_invariant_unchanged_by_default(self):
        report = validate_triage(
            MANIFEST, reject_ids=["aaa111"],
            survivor_ids=["bbb222", "ccc333"])
        self.assertEqual(report["already_curated"], 0)
        self.assertTrue(report["complete"])

    def test_already_curated_overlap_fails(self):
        with self.assertRaises(TriageError):
            validate_triage(
                MANIFEST, reject_ids=["aaa111"],
                survivor_ids=["bbb222"],
                already_curated_ids=["bbb222", "ccc333"])

    def test_already_curated_unknown_id_fails(self):
        with self.assertRaises(TriageError):
            validate_triage(
                MANIFEST, reject_ids=["aaa111"],
                survivor_ids=["bbb222"],
                already_curated_ids=["zzz999"])

    def test_limbo_still_fails_with_bucket_present(self):
        with self.assertRaises(TriageError):
            validate_triage(
                MANIFEST, reject_ids=["aaa111"], survivor_ids=[],
                already_curated_ids=["ccc333"])

    def test_filter_output_feeds_bucket_exactly(self):
        dedupe = filter_already_curated(
            CURRENT, [("ccc333", "hash-c")])
        report = validate_triage(
            MANIFEST, reject_ids=["aaa111"], survivor_ids=["bbb222"],
            already_curated_ids=dedupe["already_curated_ids"])
        self.assertTrue(report["complete"])


class DecisionSourceTests(unittest.TestCase):
    def test_parse_headline_reject_log(self):
        text = ("aaa111 | Some headline | Outlet | 2026-12-24 | "
                "REJECT-HEADLINE\n"
                "bbb222 | Other | Wire | 2026-12-24 | "
                "REJECT-HEADLINE\n")
        decisions = parse_headline_reject_log(
            text, run_id="20261224T120000Z-run1")
        self.assertEqual(
            [(d["record_id"], d["kind"]) for d in decisions],
            [("aaa111", "headline_reject"),
             ("bbb222", "headline_reject")])
        self.assertTrue(all(
            d["run_id"] == "20261224T120000Z-run1"
            for d in decisions))

    def test_malformed_reject_log_line_fails_loudly(self):
        with self.assertRaises(DedupeError):
            parse_headline_reject_log(
                "aaa111 | truncated\n", run_id="run1")

    def test_duplicate_reject_log_id_fails_loudly(self):
        line = "aaa111 | H | O | 2026-12-24 | REJECT-HEADLINE\n"
        with self.assertRaises(DedupeError):
            parse_headline_reject_log(line + line, run_id="run1")

    def test_parse_curated_decision_keys(self):
        brief = parse_curated_decision_key(
            "curated/2026-12-24/run1/aaa111.txt")
        self.assertEqual(
            (brief["record_id"], brief["run_id"], brief["kind"]),
            ("aaa111", "run1", "brief"))
        reject = parse_curated_decision_key(
            "curated/2026-12-24/run1/bbb222.reject.txt")
        self.assertEqual(reject["kind"], "body_reject")
        self.assertEqual(reject["record_id"], "bbb222")

    def test_reject_log_key_needs_body_read(self):
        self.assertIsNone(parse_curated_decision_key(
            "curated/2026-12-24/run1/rejects-headline.txt"))

    def test_unrecognised_curated_key_fails_loudly(self):
        for bad in ["curated/2026-12-24/run1/notes.md",
                    "curated/run1/aaa111.txt",
                    "bodies/2026-12-24/aaa111.txt",
                    "curated/2026-12-24/run1/.txt"]:
            with self.assertRaises(DedupeError, msg=bad):
                parse_curated_decision_key(bad)

    def test_resolve_joins_decision_to_its_own_run_hash(self):
        decisions = [
            {"record_id": "aaa111", "run_id": "run1",
             "kind": "brief"},
            {"record_id": "bbb222", "run_id": "run2",
             "kind": "headline_reject"},
        ]
        hashes = {"run1": {"aaa111": "hash-a"},
                  "run2": {"bbb222": "hash-b", "aaa111": "hash-a2"}}
        self.assertEqual(
            resolve_decision_keys(decisions, hashes),
            [("aaa111", "hash-a"), ("bbb222", "hash-b")])

    def test_resolve_unknown_run_or_record_fails_loudly(self):
        with self.assertRaises(DedupeError):
            resolve_decision_keys(
                [{"record_id": "aaa111", "run_id": "runX"}], {})
        with self.assertRaises(DedupeError):
            resolve_decision_keys(
                [{"record_id": "aaa111", "run_id": "run1"}],
                {"run1": {"bbb222": "hash-b"}})

    def test_skipped_tick_records_resurface(self):
        # A prior manifest with no curated decision must not filter
        # anything: hashes_by_run is lookup only, and with no
        # decisions the filter sees no prior pairs.
        pairs = resolve_decision_keys(
            [], {"run1": {"aaa111": "hash-a"}})
        report = filter_already_curated(CURRENT, pairs)
        self.assertEqual(report["new"], 3)


if __name__ == "__main__":
    unittest.main()
