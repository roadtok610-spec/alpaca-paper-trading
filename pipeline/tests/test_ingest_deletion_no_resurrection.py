"""Deletion protocol section 7 pin: no resurrection.

Design ``pipeline/docs/deletion-protocol-design.md`` section 7
(PR #336; Primary #pipeline ts 1798538762.205909, Pipeline
ts 1798542381.755679): deleting a body must not resurrect its
record as fresh. Dedupe keys on ``(record_id, content_hash)``
in retained decision-index / triage records, so a
deleted-body record stays ``already_curated`` and no body
read is attempted. The deletion audit log's ``record_ids``
(section 5) close the loop for humans; the audit log is not
a dedupe input -- it carries no ``content_hash``, so treating
it as one would also filter edited versions that must
resurface. If a future reader treats body absence as "not
yet curated", that is a defect against section 7; these
tests fail if it ever does. Offline: fake read-only store
only, dormant, nothing deleted or enabled here.
"""
import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest.decision_index import (  # noqa: E402
    build_index,
    build_run_entry,
    build_triage_report,
    index_key,
    serialize_index,
    serialize_triage_report,
    triage_report_key,
)
from pipeline.ingest.dedupe_actions import (  # noqa: E402
    run_dedupe_dispatch,
)
from pipeline.ingest.writer import StoreObjectAbsent  # noqa: E402

NOW = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
BODY_PREFIXES = ("bodies/", "bodies-rejected/")


def rid(n):
    return "%064x" % n


def chash(n):
    return "sha256:%064x" % (1000 + n)


def manifest(run_id, date, pairs):
    return {
        "run_id": run_id,
        "outcome": "success",
        "started_at": date + "T11:00:00Z",
        "sources": [{
            "source": "google-news-earnings-guidance",
            "record_ids": [p[0] for p in pairs],
            "content_hashes": [p[1] for p in pairs],
        }],
        "objects": [],
    }


def manifest_key(date, run_id):
    return "manifests/%sT110000Z-%s.json" % (
        date.replace("-", ""), run_id)


def deletion_completion_audit(record_id):
    """Section 5 completion record naming the deleted body."""
    body_key = "bodies/2026-12-10/%s.txt" % record_id
    return {
        "key": "manifests/deletion/2026-12-25/"
               "dispatch-1.completion.json",
        "protocol": "biweekly-body-expiry",
        "record_type": "completion",
        "dispatch_id": "dispatch-1",
        "run_date": "2026-12-25",
        "record_ids": [record_id],
        "outcomes": [{
            "key": body_key,
            "record_id": record_id,
            "outcome": "deleted_this_run",
        }],
        "deleted_this_run": 1,
        "already_absent": 0,
        "verification": {"remaining_candidates": 0},
    }


class NoBodyReadStore:
    """List/get only; any body-prefix access is a section 7
    defect and fails the test at the point of the attempt,
    not by absence from a call log checked afterwards."""

    def __init__(self, objects):
        self.objects = dict(objects)
        self.list_calls = []
        self.get_calls = []

    def _refuse_body(self, key):
        if key.startswith(BODY_PREFIXES):
            raise AssertionError(
                "dedupe attempted a body read/list: %r" % key)

    def list_page(self, prefix, continuation_token=None):
        self._refuse_body(prefix)
        self.list_calls.append(prefix)
        keys = sorted(k for k in self.objects
                      if k.startswith(prefix))
        return {
            "objects": [{
                "key": key,
                "last_modified": NOW - timedelta(minutes=10),
            } for key in keys],
            "continuation_token": None,
        }

    def get_object(self, key):
        self._refuse_body(key)
        self.get_calls.append(key)
        if key not in self.objects:
            raise StoreObjectAbsent(key)
        body = self.objects[key]
        if isinstance(body, (dict, list)):
            return json.dumps(body).encode("utf-8")
        if isinstance(body, bytes):
            return body
        return body.encode("utf-8")


def seed_objects(current_hash=None, with_decision=True):
    """rid(2) briefed 2026-12-24; its body was then deleted
    by a section 5 protocol run (audit present, body object
    absent). Current run 2026-12-25 re-fetches rid(2)."""
    if current_hash is None:
        current_hash = chash(2)
    objects = {
        manifest_key("2026-12-25", "run-now"): manifest(
            "run-now", "2026-12-25", [(rid(2), current_hash)]),
        "manifests/deletion/2026-12-25/"
        "dispatch-1.completion.json":
            deletion_completion_audit(rid(2)),
    }
    if with_decision:
        objects[manifest_key("2026-12-24", "run-prior")] = \
            manifest("run-prior", "2026-12-24",
                     [(rid(2), chash(2))])
        objects["curated/2026-12-24/run-prior/%s.txt"
                % rid(2)] = "brief body"
        # No headline rejects that run; the triage report
        # positively declares zero (absence is never zero).
        objects[triage_report_key("2026-12-24", "run-prior")] = \
            serialize_triage_report(build_triage_report(
                run_id="run-prior", date_str="2026-12-24",
                manifest_key=manifest_key(
                    "2026-12-24", "run-prior"),
                reject_ids=[], survivor_ids=[rid(2)],
                already_curated_ids=[]))
        objects[index_key("2026-12-24")] = serialize_index(
            build_index(
                date_str="2026-12-24",
                generated_at="2026-12-24T12:00:00Z",
                runs=[build_run_entry(
                    run_id="run-prior",
                    manifest_key=manifest_key(
                        "2026-12-24", "run-prior"),
                    entries=[[rid(2), chash(2), "brief"]],
                    already_curated_count=0,
                    date_str="2026-12-24")]))
    return objects


class NoResurrectionTests(unittest.TestCase):
    def dispatch(self, objects):
        store = NoBodyReadStore(objects)
        report = run_dedupe_dispatch(
            store, run_id="run-now", date_str="2026-12-25",
            now=NOW)
        return store, report

    def test_deleted_body_record_stays_already_curated(self):
        store, report = self.dispatch(seed_objects())
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(report["already_curated_ids"],
                         [rid(2)])
        self.assertEqual(report["new_ids"], [])
        self.assertEqual(report["resurfaced_ids"], [])
        self.assertTrue(report["complete"])
        self.assertEqual(report["writes_attempted"], 0)
        # No body read was attempted (the store raises on
        # one) and the audit log was not read either: the
        # retained decision alone classifies the record.
        for key in store.list_calls + store.get_calls:
            self.assertFalse(key.startswith(BODY_PREFIXES),
                             key)
            self.assertNotIn("manifests/deletion/", key)

    def test_audit_log_alone_never_marks_curated(self):
        # No retained decision: the audit naming rid(2) must
        # not filter it. The audit is a human loop-closer
        # (section 5), not a dedupe input.
        _store, report = self.dispatch(
            seed_objects(with_decision=False))
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(report["already_curated_ids"], [])
        self.assertEqual(report["new_ids"], [rid(2)])

    def test_edited_version_resurfaces_despite_deletion(self):
        # Same record_id, changed content_hash: an edited
        # article resurfaces as new even though its prior
        # body was deleted and audited.
        _store, report = self.dispatch(
            seed_objects(current_hash=chash(102)))
        self.assertEqual(report["outcome"], "success")
        self.assertEqual(report["already_curated_ids"], [])
        self.assertEqual(report["new_ids"], [rid(2)])
        self.assertEqual(report["resurfaced_ids"], [rid(2)])


if __name__ == "__main__":
    unittest.main()
