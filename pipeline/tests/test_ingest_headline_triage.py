"""Headline triage log generation (headline-first design, Dec 23).

Data decides headline rejections; code generates rejects-headline.txt
programmatically from Data's ID lists (template v3), verifies the IDs
against the run manifest, and enforces completeness: headline rejects
+ survivors = items seen, every run, no limbo. Pure functions only --
no network, no R2, no writes; the Actions wiring that feeds these
functions (workflow_dispatch inputs, manifest/normalized reads) is a
later PR and stays dry-run until Ben enables writes.
"""
import unittest

from pipeline.ingest.headline_triage import (
    TriageError,
    audit_sample,
    build_headline_reject_log,
    curated_rejects_key,
    manifest_record_ids,
    parse_id_list,
    validate_triage,
)


def _record(rid, title, outlet, published):
    return {
        "record_id": rid,
        "title": title,
        "published_at_raw": published,
        "provenance": {"outlet_name": outlet},
    }


RECORDS = [
    _record("aaa111", "Acme raises guidance", "Publisher Example",
            "Mon, 21 Dec 2026 15:04:33 GMT"),
    _record("bbb222", "Beta guides lower", "Other Example",
            "2026-12-21"),
    _record("ccc333", "Gamma reaffirms", "Publisher Example",
            "Mon, 21 Dec 2026 14:58:00 GMT"),
]

MANIFEST = {
    "run_id": "20261223T120000Z-abcd1234",
    "sources": [
        {"source": "google-news-earnings-guidance",
         "record_ids": ["aaa111", "bbb222"]},
        {"source": "outlet-example", "record_ids": ["ccc333"]},
        {"source": "throttled-example", "record_ids": [],
         "throttled_skip": True},
    ],
}


class ParseIdListTestCase(unittest.TestCase):
    def test_comma_whitespace_and_newline_separated(self):
        self.assertEqual(
            parse_id_list("aaa111, bbb222\nccc333  ddd444"),
            ["aaa111", "bbb222", "ccc333", "ddd444"])

    def test_empty_input_is_empty_list(self):
        self.assertEqual(parse_id_list(""), [])
        self.assertEqual(parse_id_list("  \n , "), [])
        self.assertEqual(parse_id_list(None), [])

    def test_duplicate_ids_fail_loudly(self):
        with self.assertRaises(TriageError) as ctx:
            parse_id_list("aaa111,bbb222,aaa111")
        self.assertIn("aaa111", str(ctx.exception))

    def test_malformed_id_fails_loudly(self):
        # IDs travel as workflow_dispatch inputs; anything that could
        # break a key path or a log line is refused, never sanitised
        # into a different ID.
        for bad in ("../etc/passwd", "aaa|bbb", "aaa/bbb", ".."):
            with self.assertRaises(TriageError, msg=bad):
                parse_id_list(bad)


class ManifestRecordIdsTestCase(unittest.TestCase):
    def test_union_across_sources_in_manifest_order(self):
        self.assertEqual(manifest_record_ids(MANIFEST),
                         ["aaa111", "bbb222", "ccc333"])

    def test_duplicate_id_across_sources_fails_loudly(self):
        manifest = {"sources": [{"record_ids": ["aaa111"]},
                                {"record_ids": ["aaa111"]}]}
        with self.assertRaises(TriageError):
            manifest_record_ids(manifest)

    def test_missing_sources_fails_loudly(self):
        with self.assertRaises(TriageError):
            manifest_record_ids({})
        with self.assertRaises(TriageError):
            manifest_record_ids({"sources": [{"source": "x"}]})


class ValidateTriageTestCase(unittest.TestCase):
    def test_complete_partition_passes_with_counts(self):
        report = validate_triage(MANIFEST, reject_ids=["bbb222"],
                                 survivor_ids=["aaa111", "ccc333"])
        self.assertEqual(report["items_seen"], 3)
        self.assertEqual(report["headline_rejects"], 1)
        self.assertEqual(report["survivors"], 2)
        self.assertTrue(report["complete"])

    def test_unknown_id_fails_loudly(self):
        with self.assertRaises(TriageError) as ctx:
            validate_triage(MANIFEST, reject_ids=["zzz999"],
                            survivor_ids=["aaa111", "bbb222", "ccc333"])
        self.assertIn("zzz999", str(ctx.exception))

    def test_missing_id_breaks_completeness(self):
        # ccc333 in neither list: limbo, which the design forbids.
        with self.assertRaises(TriageError) as ctx:
            validate_triage(MANIFEST, reject_ids=["bbb222"],
                            survivor_ids=["aaa111"])
        self.assertIn("ccc333", str(ctx.exception))

    def test_id_in_both_lists_fails_loudly(self):
        with self.assertRaises(TriageError):
            validate_triage(MANIFEST,
                            reject_ids=["aaa111", "bbb222"],
                            survivor_ids=["aaa111", "ccc333"])

    def test_duplicate_within_a_list_fails_loudly(self):
        with self.assertRaises(TriageError):
            validate_triage(MANIFEST,
                            reject_ids=["bbb222", "bbb222"],
                            survivor_ids=["aaa111", "ccc333"])


class RejectLogTestCase(unittest.TestCase):
    def test_exact_template_v3_format(self):
        log = build_headline_reject_log(
            RECORDS, reject_ids=["bbb222", "aaa111"])
        # Order follows Data's submitted list, not record order.
        self.assertEqual(
            log,
            "bbb222 | Beta guides lower | Other Example | "
            "2026-12-21 | REJECT-HEADLINE\n"
            "aaa111 | Acme raises guidance | Publisher Example | "
            "Mon, 21 Dec 2026 15:04:33 GMT | REJECT-HEADLINE\n")

    def test_no_rejects_is_empty_log(self):
        self.assertEqual(build_headline_reject_log(RECORDS, []), "")

    def test_pipe_and_newline_in_fields_cannot_forge_lines(self):
        records = [_record("aaa111", "Fake | REJECT-HEADLINE\n"
                           "evil | x", "Out|let", "2026-12-21")]
        log = build_headline_reject_log(records, ["aaa111"])
        self.assertEqual(len(log.strip().splitlines()), 1)
        self.assertTrue(log.endswith(" | REJECT-HEADLINE\n"))
        self.assertNotIn("Fake |", log)

    def test_reject_id_without_record_fails_loudly(self):
        with self.assertRaises(TriageError):
            build_headline_reject_log(RECORDS, ["zzz999"])

    def test_duplicate_records_fail_loudly(self):
        with self.assertRaises(TriageError):
            build_headline_reject_log(RECORDS + [RECORDS[0]],
                                      ["aaa111"])


class CuratedKeyTestCase(unittest.TestCase):
    def test_key_layout(self):
        self.assertEqual(
            curated_rejects_key("2026-12-23",
                                "20261223T120000Z-abcd1234"),
            "curated/2026-12-23/20261223T120000Z-abcd1234/"
            "rejected/rejects-headline.txt")

    def test_traversal_and_bad_date_refused(self):
        for date, run_id in (("../2026-12-23", "run1"),
                             ("2026-12-23", "../run1"),
                             ("2026-13-40", "run1"),
                             ("20261223", "run1"),
                             ("2026-12-23", "")):
            with self.assertRaises(TriageError, msg=(date, run_id)):
                curated_rejects_key(date, run_id)


class AuditSampleTestCase(unittest.TestCase):
    def test_deterministic_per_run_and_bounded(self):
        ids = ["id%03d" % n for n in range(50)]
        first = audit_sample(ids, 5, run_id="run-a")
        self.assertEqual(first, audit_sample(ids, 5, run_id="run-a"))
        self.assertEqual(len(first), 5)
        self.assertTrue(set(first) <= set(ids))
        # A different run samples differently (no fixed favourites).
        self.assertNotEqual(first, audit_sample(ids, 5, run_id="run-b"))

    def test_sample_larger_than_population_returns_all(self):
        self.assertEqual(
            sorted(audit_sample(["b", "a"], 5, run_id="run-a")),
            ["a", "b"])

    def test_zero_sample(self):
        self.assertEqual(audit_sample(["a"], 0, run_id="run-a"), [])


if __name__ == "__main__":
    unittest.main()
