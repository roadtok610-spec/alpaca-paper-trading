"""Transport-detail slice: scrape-results/v2.

Primary assignment #pipeline ts 1798769158.791019 (Data
evidence ts 1798768019.116779, QA concur ts
1798768573.668359): persist bounded sanitized exception
class + truncated message on transport_error, no
headers/credentials, no EDGAR retry. Legacy v1 objects
still parse, never upgraded. Offline only.
"""
import copy
import json
import unittest
from datetime import datetime, timezone

from pipeline.ingest.decision_index import (
    DecisionIndexError, build_scrape_results,
    parse_scrape_results, serialize_scrape_results,
    triage_report_key)
from pipeline.ingest.scraper import scrape_survivors
from pipeline.tests.test_ingest_scraper import (
    FakeTransport, ok_routes, survivor)

NOW = datetime(2027, 1, 1, 0, 0, tzinfo=timezone.utc)
DATE = "2027-01-01"
RUN = "20270101T000000Z-abcdef12"
MANIFEST_KEY = "manifests/20270101T000000Z-%s.json" % RUN


def rid(n):
    return "%064x" % n


def scrape_one(route):
    routes = ok_routes()
    routes["https://example.com/story"] = route
    report = scrape_survivors(
        [survivor(article_id=rid(2))], FakeTransport(routes),
        now=NOW)
    return report["results"][0]


def build(results):
    return build_scrape_results(
        run_id=RUN, date_str=DATE, manifest_key=MANIFEST_KEY,
        partition_version=0,
        triage_report_key=triage_report_key(DATE, RUN),
        scrape={"target_scraped": 12,
                "stop_reason": "pool_exhausted",
                "results": results})


def failed_entry(**overrides):
    entry = {
        "article_id": rid(2), "rank": 1, "tranche": 1,
        "status": "failed", "reason": "transport_error",
        "outlet": "Example News",
        "final_url": "https://example.com/story",
        "transport_error_class": "builtins.TimeoutError",
        "transport_error_message": "timed out",
    }
    entry.update(overrides)
    return entry


class ScraperDetailTestCase(unittest.TestCase):
    def test_exception_class_and_message_recorded(self):
        result = scrape_one(TimeoutError("read timed out"))
        self.assertEqual(result["reason"], "transport_error")
        self.assertEqual(result["transport_error_class"],
                         "builtins.TimeoutError")
        self.assertEqual(result["transport_error_message"],
                         "read timed out")
        self.assertEqual(result["final_url"],
                         "https://example.com/story")

    def test_message_sanitized_and_truncated(self):
        secret = "s3cr3t-value"
        exc = ConnectionError(
            "reset\nAuthorization: Bearer %s api_key=%s "
            "https://user:pass@example.com/x %s"
            % (secret, secret, "x" * 500))
        result = scrape_one(exc)
        message = result["transport_error_message"]
        self.assertNotIn(secret, message)
        self.assertNotIn("user:pass", message)
        self.assertNotIn("\n", message)
        self.assertLessEqual(len(message), 300)

    def test_block_credential_shapes_redacted(self):
        # Data/QA BLOCK shapes on PR #416 (#prs ts
        # 1798789568.629289 / 1798790202.087389): Basic
        # scheme + credential, quoted keys/values, and
        # every Cookie pair -- not just the first.
        shapes = [
            "Authorization: Basic %s",
            "{'Authorization': 'Basic %s'}",
            '{"api_key": "%s"}',
            "{'api_key': '%s'}",
            "{'Cookie': 'session=%s'}",
            "Cookie: session=%s; theme=other-value retrying",
            "Cookie: a=first-value; b=%s",
        ]
        for shape in shapes:
            secret = "s3cr3t-shape-value"
            with self.subTest(shape=shape):
                result = scrape_one(
                    ConnectionError(shape % secret))
                message = result["transport_error_message"]
                self.assertNotIn(secret, message)
                self.assertNotIn("other-value", message)
                self.assertNotIn("first-value", message)
                self.assertIn("[redacted]", message)
        # Text after the cookie pairs survives redaction.
        result = scrape_one(ConnectionError(
            "Cookie: a=first-value; b=second-value retrying"))
        self.assertIn("retrying",
                      result["transport_error_message"])

    def test_class_name_truncation_never_ends_on_dot(self):
        # 99-char module + "." lands exactly on the
        # 100-char bound; the validator rejects a
        # trailing-dot class name.
        cls = type("Boom", (Exception,),
                   {"__module__": "a" * 99})
        result = scrape_one(cls("boom"))
        name = result["transport_error_class"]
        self.assertEqual(name, "a" * 99)
        self.assertFalse(name.endswith("."))

    def test_empty_message_is_explicit_null(self):
        result = scrape_one(TimeoutError())
        self.assertEqual(result["transport_error_class"],
                         "builtins.TimeoutError")
        self.assertIsNone(result["transport_error_message"])

    def test_non_integer_status_named(self):
        result = scrape_one(("200", {}, b""))
        self.assertEqual(result["reason"], "transport_error")
        self.assertIn("NonIntegerStatus",
                      result["transport_error_class"])
        self.assertIn("str", result["transport_error_message"])


class ScrapeResultsV2TestCase(unittest.TestCase):
    def test_build_v2_carries_detail_and_nulls_elsewhere(self):
        scraped = {
            "article_id": rid(3), "rank": 2, "tranche": 1,
            "status": "scraped", "reason": None,
            "outlet": "Outlet",
            "final_url": "https://example.com/a3",
            "key": "bodies/%s/%s.txt" % (DATE, rid(3)),
            "size": 100, "extracted_chars": 500,
            "fetched_at": "2027-01-01T00:00:00Z",
            "extractor": "test",
        }
        obj = build([failed_entry(), scraped])
        self.assertEqual(obj["schema"], "scrape-results/v2")
        first, second = obj["results"]
        self.assertEqual(first["transport_error_class"],
                         "builtins.TimeoutError")
        self.assertEqual(first["transport_error_message"],
                         "timed out")
        self.assertIsNone(second["transport_error_class"])
        self.assertIsNone(second["transport_error_message"])
        parsed = parse_scrape_results(
            serialize_scrape_results(obj))
        self.assertEqual(parsed, obj)

    def test_detail_only_on_transport_error(self):
        obj = build([failed_entry()])
        for mutate in (
                lambda e: e.update(reason="http_500"),
                lambda e: e.update(
                    transport_error_class=None),
                lambda e: e.update(
                    transport_error_class="not a class"),
                lambda e: e.update(
                    transport_error_message="x" * 301),
                lambda e: e.update(
                    transport_error_message="two\nlines")):
            stored = copy.deepcopy(obj)
            mutate(stored["results"][0])
            with self.assertRaises(DecisionIndexError):
                parse_scrape_results(stored)

    def test_legacy_v1_parses_never_upgraded(self):
        obj = build([failed_entry()])
        legacy = copy.deepcopy(obj)
        legacy["schema"] = "scrape-results/v1"
        for entry in legacy["results"]:
            del entry["transport_error_class"]
            del entry["transport_error_message"]
        parsed = parse_scrape_results(legacy)
        self.assertEqual(parsed["schema"], "scrape-results/v1")
        reserialized = json.loads(
            serialize_scrape_results(parsed))
        self.assertEqual(reserialized["schema"],
                         "scrape-results/v1")
        self.assertNotIn("transport_error_class",
                         reserialized["results"][0])
        # A v1 object smuggling detail is corrupt, not v2.
        smuggled = copy.deepcopy(legacy)
        smuggled["results"][0]["transport_error_class"] = \
            "builtins.TimeoutError"
        with self.assertRaises(DecisionIndexError):
            parse_scrape_results(smuggled)


if __name__ == "__main__":
    unittest.main()
