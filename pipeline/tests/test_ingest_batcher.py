"""Tests for pipeline/ingest/batcher.py — batched objects + manifest.

Batched writes are load-bearing: per-article objects would breach the
settled per-run Put cap. The manifest lists record IDs, hashes,
versions, and source objects.
"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest.batcher import (  # noqa: E402
    MAX_BATCH_BYTES,
    MAX_RECORDS_PER_BATCH,
    batch_key,
    batch_records,
    build_manifest,
    manifest_key,
)


def record(i):
    return {"record_id": "r%03d" % i, "title": "T%d" % i}


class BatchRecordsTestCase(unittest.TestCase):
    def test_single_batch_under_limits(self):
        batches = batch_records([record(i) for i in range(3)])
        self.assertEqual(len(batches), 1)
        self.assertEqual(len(batches[0]), 3)

    def test_record_count_limit_splits(self):
        batches = batch_records([record(i) for i in range(7)],
                                max_records=3)
        self.assertEqual([len(b) for b in batches], [3, 3, 1])

    def test_byte_limit_splits(self):
        big = [{"record_id": "r", "title": "x" * 1000}]
        batches = batch_records(big * 3, max_bytes=1500)
        self.assertEqual(len(batches), 3)

    def test_empty_records_no_batches(self):
        self.assertEqual(batch_records([]), [])

    def test_defaults(self):
        self.assertEqual(MAX_RECORDS_PER_BATCH, 500)
        self.assertEqual(MAX_BATCH_BYTES, 1024 * 1024)


class BatchKeyTestCase(unittest.TestCase):
    def test_raw_batch_key(self):
        self.assertEqual(
            batch_key("raw", "2026-12-21", "run-1", 1),
            "raw/2026-12-21/run-1/batch-0001.json")

    def test_normalized_batch_key(self):
        self.assertEqual(
            batch_key("normalized", "2026-12-21", "run-1", 12),
            "normalized/2026-12-21/run-1/batch-0012.json")

    def test_manifest_key_is_timestamp_prefixed(self):
        key = manifest_key("20261221T160433Z", "run-1")
        self.assertEqual(key, "manifests/20261221T160433Z-run-1.json")
        # Lexicographic order matches time order (latest-manifest lookup).
        self.assertLess(manifest_key("20261221T160433Z", "run-1"),
                        manifest_key("20261221T170433Z", "run-1"))


class BuildManifestTestCase(unittest.TestCase):
    def test_manifest_shape(self):
        manifest = build_manifest(
            run_id="run-1", started_at="2026-12-21T16:04:33Z",
            finished_at="2026-12-21T16:04:35Z", outcome="success",
            reason=None,
            sources=[{"source": "google-news", "records": 3}],
            objects=[{"key": "raw/2026-12-21/run-1/batch-0001.json",
                      "size": 10, "records": 3, "layer": "raw"}],
            cap_usage={"class_a_attempts": 1},
            writes_attempted=0, near_duplicate_hints=[],
            failures=[], registry_version="registry/v1")
        self.assertEqual(manifest["manifest_version"], "manifest/v1")
        self.assertEqual(manifest["run_id"], "run-1")
        self.assertEqual(manifest["outcome"], "success")
        self.assertEqual(manifest["objects"][0]["layer"], "raw")
        self.assertEqual(manifest["writes_attempted"], 0)
        self.assertIn("canonicalizer_version", manifest)
        self.assertIn("registry_version", manifest)
        self.assertIn("code_version", manifest)

    def test_manifest_is_json_serializable(self):
        manifest = build_manifest(
            run_id="run-1", started_at="2026-12-21T16:04:33Z",
            finished_at="2026-12-21T16:04:35Z", outcome="failed",
            reason="cap_exceeded", sources=[], objects=[],
            cap_usage={}, writes_attempted=0,
            near_duplicate_hints=[], failures=[],
            registry_version="registry/v1")
        json.dumps(manifest)  # no raise


if __name__ == "__main__":
    unittest.main()
