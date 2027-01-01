"""Guard tests for the per-date decision index design + slice 1.

Slice 1 (Primary slicing ruling #pipeline ts 1798214721.744649):
these tests pin that (a) the note carries the cap ruling and the
Data/QA audit bar (derived cache, missing != empty, disagreement
named, kind counts preserved, q15 arithmetic
37/40/53/56 incl. nit (a)'s triage-report read, backfill and reconciliation), (b) the
curated-index prefix appears only in the pure core, retention
cover, and tests -- never in workflows or any write path before
2a -- and (c) the enabled set is unchanged.
"""
import json
import os
import unittest

PIPELINE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NOTE_PATH = os.path.join(PIPELINE_DIR, "docs",
                         "decision-index-design.md")
REGISTRY_PATH = os.path.join(PIPELINE_DIR, "ingest", "registry.json")
README_PATH = os.path.join(PIPELINE_DIR, "README.md")


class DecisionIndexDesignNoteTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(NOTE_PATH, encoding="utf-8") as fh:
            cls.note = fh.read()

    def test_note_states_slice1_and_gates(self):
        self.assertIn("slice 1 (pure core)", self.note)
        self.assertIn("1798214721.744649", self.note)
        self.assertIn("slice 2b (close-run dispatch) merged as #329",
                      self.note)
        self.assertIn("maximize-passes amendment", self.note)
        self.assertNotIn("this slice;", self.note)
        self.assertIn("Ben-authorized curation write window",
                      self.note)
        self.assertIn("Merging\nslice 2b enables nothing either",
                      self.note)
        self.assertIn("fail-loud stands with no silent narrowing",
                      self.note)
        self.assertIn("remain Ben-gated", self.note)
        self.assertIn("Merging\nslice 2a enables nothing", self.note)
        self.assertIn("triage_report_put_failed", self.note)
        # Amended pins (Primary ruling on #312): ID buckets,
        # report-alone scope, always-Put empty log / 2-Put
        # projection, existing-report already-complete guard,
        # #344 nit 1: the fresh-run_id ruling recorded, the
        # superseded deferred-binding phrase removed.
        self.assertIn("1798229244.558649", self.note)
        self.assertIn("the report alone\nproves uniqueness",
                      self.note)
        self.assertIn("2\nactual Puts even at zero rejects",
                      self.note)
        self.assertIn("valid-but-shifted = already-complete",
                      self.note)
        self.assertIn("There is no fresh-run_id-barring rule",
                      self.note)
        self.assertIn("pending-counts governs", self.note)
        self.assertNotIn("fresh-run_id-" + "barred", self.note)

    def test_note_carries_cap_arithmetic(self):
        # The merged wiring's finding the index exists to close.
        self.assertIn("R + D + 1 = 769 Class B reads against the "
                      "500/run cap", self.note)
        self.assertIn("hourly curation (193 Class B", self.note)
        # Steady state incl. 4-run/date sampled reconciliation
        # (Primary ruling ts 1798207550.343269), with margin.
        self.assertIn("**37 Class B of 500**", self.note)
        # Nit (a): one pending worst case incl. the +1 triage-
        # report read is 40, sampled worst 53; the pre-nit figure
        # must not survive anywhere in this context (QA item 4).
        self.assertIn("**40 Class B of\n500**", self.note)
        self.assertIn("**53 Class\nB of 500**", self.note)
        # #344 nit 2: combined worst (one absent-log pending
        # run + sampled worst) is 56; pending scales 2-3
        # reads/folder, so n such runs project to 53 + 3n.
        self.assertIn("**56 Class B of 500**", self.note)
        self.assertIn("53 + 3n", self.note)
        # #344 nit 3: manifest-location listing expectation
        # against the 100/run Class A cap.
        self.assertIn("at most 4 manifest-location listings",
                      self.note)
        self.assertIn("~47 Class A of 100", self.note)
        self.assertNotIn("39 Class B", self.note)
        self.assertNotIn("(39 with", self.note)
        # Backfill is one date per dispatch, never the whole window.
        self.assertIn("guard + R + D + T + 1 = 290 Class B reads",
                      self.note)
        self.assertIn("backfill is one date per dispatch", self.note)
        # The per-run-summary alternative's margin is stated, not
        # hidden.
        self.assertIn("384 + 1 = 385 Class B at q15", self.note)

    def test_note_carries_audit_bar(self):
        # Derived cache, never source of truth.
        self.assertIn("derived cache, never the source of truth",
                      self.note)
        # Missing index never reads as nothing curated yet, and is a
        # distinct reason from disagreement.
        self.assertIn("decision_index_missing", self.note)
        self.assertIn('must never read as\n  "nothing curated yet"',
                      self.note)
        self.assertIn("decision_index_disagreement", self.note)
        self.assertIn("a reason distinct from\n"
                      "  `decision_index_missing`", self.note)
        # Kind counts preserved; sampled reconciliation bounded.
        self.assertIn("counts\nby decision kind", self.note)
        self.assertIn("Sampled reconciliation", self.note)
        # Writer, atomicity, partial-write behaviour stated.
        self.assertIn("close-run step", self.note)
        self.assertIn("one Put", self.note)
        self.assertIn("There is no torn state", self.note)
        # Credential-agnostic: scope differs, format does not.
        self.assertIn("format unchanged either way", self.note)

    def test_note_answers_blockers_and_rulings(self):
        # Blocker 1: exact-cover includes already_curated, never
        # re-indexed under the closing run; triage report persisted
        # as a stated design requirement; absent-log edge handled.
        self.assertIn("headline-reject IDs +\n   brief keys + "
                      "body-reject keys + `already_curated` IDs",
                      self.note)
        self.assertIn("not** written into this run's", self.note)
        self.assertIn("curated-index/triage-reports/<date>/<run-id>.json",
                      self.note)
        self.assertIn("missing_reject_log", self.note)
        # Blocker 2: pending is a named state distinct from
        # disagreement, its headline rejects count, age bound and
        # repair path stated, first-close absent wording fixed.
        self.assertIn("decision_index_pending", self.note)
        self.assertIn("decision_index_pending_expired", self.note)
        self.assertIn("count toward dedupe", self.note)
        self.assertIn("**2 hours**", self.note)
        self.assertNotIn("absent only\n   when the listing proves",
                         self.note)
        # Rulings: explicit close, kind conflict fail-loud, sample
        # 4/date, kept long incl. retention prefix (nit e).
        self.assertIn("explicit close by Data", self.note)
        self.assertIn("**4 runs/date**", self.note)
        self.assertIn("KEPT_LONG_PREFIXES", self.note)
        # Nits b/c/d/f: backfill partial rule, reconciliation
        # covers brief/body-reject hashes, own caps ledger per
        # dispatch, real manifest key shape and ~1.6 MB size.
        self.assertIn("decision_index_backfill_incomplete", self.note)
        self.assertIn("brief/body-reject entries against the",
                      self.note)
        self.assertIn("its own** per-run `CapCounter`", self.note)
        self.assertIn("manifests/<compact-ts>-<run-id>.json",
                      self.note)
        self.assertIn("~1.6 MB", self.note)
        # Slicing ruling items 3/6: age provenance pinned to the
        # R2-adapter listing, missing age a named whole-tick fail;
        # sampling is probabilistic, not guaranteed rotation.
        self.assertIn("**R2-adapter listing** supplies age", self.note)
        self.assertIn("decision_index_pending_age_missing", self.note)
        self.assertIn("never default-young", self.note)
        self.assertIn("**probabilistic sampling**", self.note)
        self.assertIn("not guaranteed rotation", self.note)

    def test_slice4_surfaces_only(self):
        # Slice 4 guard (QA, carried from slice 1/2a/2b/3):
        # allowing curated-index in the slice surfaces does not
        # blanket-allow write paths. The prefix may appear only
        # in the pure core, retention cover, the triage
        # dispatch (report Put inside the existing curation
        # gate), the close and backfill dispatches (index Put
        # inside the same gate), the dedupe dispatch (read-only
        # index reads, slice 4), the read-api read-only
        # curated-index/ allowlist + openapi + worker tests,
        # and the decision-index/triage/close/backfill/dedupe
        # tests; every other pipeline/ code file stays clean,
        # and of the workflows only pipeline-close.yml and
        # pipeline-backfill.yml may name the prefix (in
        # comments).
        # This walk covers pipeline/ only; .github/workflows/
        # lives at the repo root and is checked separately
        # below when present.
        allowed = {
            os.path.join(PIPELINE_DIR, "ingest", "decision_index.py"),
            os.path.join(PIPELINE_DIR, "ingest", "retention.py"),
            os.path.join(PIPELINE_DIR, "ingest",
                         "triage_actions.py"),
            os.path.join(PIPELINE_DIR, "ingest",
                         "close_actions.py"),
            os.path.join(PIPELINE_DIR, "ingest",
                         "backfill_actions.py"),
            os.path.join(PIPELINE_DIR, "ingest",
                         "dedupe_actions.py"),
            os.path.join(PIPELINE_DIR, "read-api", "worker.js"),
            os.path.join(PIPELINE_DIR, "read-api", "openapi.yaml"),
            os.path.join(PIPELINE_DIR, "read-api", "tests",
                         "test_worker.mjs"),
            os.path.join(PIPELINE_DIR, "tests",
                         "test_decision_index_design.py"),
            os.path.join(PIPELINE_DIR, "tests",
                         "test_ingest_decision_index.py"),
            os.path.join(PIPELINE_DIR, "tests",
                         "test_ingest_triage_actions.py"),
            os.path.join(PIPELINE_DIR, "tests",
                         "test_ingest_close_actions.py"),
            os.path.join(PIPELINE_DIR, "tests",
                         "test_ingest_backfill_actions.py"),
            os.path.join(PIPELINE_DIR, "tests",
                         "test_ingest_dedupe_actions.py"),
            os.path.join(PIPELINE_DIR, "tests",
                         "test_ingest_r2_store.py"),
            os.path.join(PIPELINE_DIR, "tests",
                         "test_ingest_superseding_partition.py"),
            os.path.join(PIPELINE_DIR, "tests",
                         "test_ingest_scrape_results.py"),
        }
        # Read-api allowlist is the full curated-index/ prefix
        # read-only from slice 4, and the write routes keep
        # constructing curated/ keys only.
        with open(os.path.join(PIPELINE_DIR, "read-api",
                               "worker.js"),
                  encoding="utf-8") as fh:
            worker = fh.read()
        self.assertIn('"curated-index/"', worker)
        self.assertNotIn('"curated-index/triage-reports/"',
                         worker)
        for path in allowed:
            self.assertTrue(os.path.exists(path), path)
        for root, _dirs, files in os.walk(PIPELINE_DIR):
            if "docs" in root.split(os.sep):
                continue
            for name in files:
                if not name.endswith((".py", ".js", ".mjs", ".yaml",
                                      ".yml", ".toml", ".json")):
                    continue
                path = os.path.join(root, name)
                if path in allowed:
                    continue
                with open(path, encoding="utf-8",
                          errors="replace") as fh:
                    self.assertNotIn(
                        "curated-index", fh.read(),
                        "%s references curated-index outside the "
                        "slice 4 surfaces" % path)
        workflows_dir = os.path.join(
            os.path.dirname(PIPELINE_DIR), ".github", "workflows")
        if os.path.isdir(workflows_dir):
            for name in os.listdir(workflows_dir):
                if not name.endswith((".yaml", ".yml")):
                    continue
                if name in ("pipeline-close.yml",
                            "pipeline-backfill.yml"):
                    continue
                path = os.path.join(workflows_dir, name)
                with open(path, encoding="utf-8",
                          errors="replace") as fh:
                    self.assertNotIn(
                        "curated-index", fh.read(),
                        "%s references curated-index in a "
                        "workflow other than pipeline-close.yml / "
                        "pipeline-backfill.yml"
                        % path)
        with open(REGISTRY_PATH, encoding="utf-8") as fh:
            registry = json.load(fh)
        enabled = [s["id"] for s in registry["sources"]
                   if s["enabled"]]
        # EDGAR enabled Dec 25, 2026 shadow-first; slice 2a
        # itself enables nothing.
        self.assertEqual(enabled,
                         ["google-news-earnings-guidance",
                          "edgar-8k", "edgar-6k",
                          "alpaca-news", "cnbc-finance",
                          "benzinga-top-stories",
                          "business-insider-all",
                          "finnhub-general",
                          "federal-reserve-press-releases",
                          "oilprice-main",
                          "thestreet-full",
                          "zero-hedge-feed",
                          "cnbc-top-news",
                          "bbc-business"])

    def test_readme_links_the_note_and_numbers(self):
        with open(README_PATH, encoding="utf-8") as fh:
            readme = fh.read()
        self.assertIn("docs/decision-index-design.md", readme)
        self.assertIn("decision_index.py", readme)
        self.assertIn("40 one pending worst case", readme)
        self.assertIn("53 sampled worst", readme)
        self.assertIn("56 combined worst", readme)
        self.assertNotIn("fresh-run_id-" + "barred", readme)
        # Folded #341 nit: the triage module docstring carries
        # the same ruling; pin phrase-absence there too, not
        # only in the note/README.
        with open(os.path.join(PIPELINE_DIR, "ingest",
                               "triage_actions.py"),
                  encoding="utf-8") as fh:
            triage = fh.read()
        self.assertIn("There is no fresh-run_id-barring rule",
                      triage)
        self.assertNotIn("fresh-run_id-" + "barred", triage)
        self.assertNotIn("39 Class B", readme)
        self.assertNotIn("(39 with", readme)


if __name__ == "__main__":
    unittest.main()
