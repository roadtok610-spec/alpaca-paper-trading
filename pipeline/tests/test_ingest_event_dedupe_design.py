"""Guard tests for the event-level dedupe design note.

Stage 1 is built log-only as amended by Primary's ruling
(#pipeline ts 1798826861.854229); these tests pin that the note
states the as-built status, the log-only-first staging, and the
refusal shapes. Behaviour tests live in
test_ingest_event_dedupe_stage1.py.
"""
import os
import unittest

PIPELINE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NOTE_PATH = os.path.join(PIPELINE_DIR, "docs",
                         "event-level-dedupe-design.md")
INGEST_DIR = os.path.join(PIPELINE_DIR, "ingest")


class EventDedupeDesignNoteTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(NOTE_PATH, encoding="utf-8") as fh:
            cls.note = fh.read()

    def test_note_states_as_built_status(self):
        self.assertIn("stage 1 built log-only as amended",
                      self.note)
        self.assertIn("Nothing is filtered, merged, re-ranked, "
                      "or auto-rejected", self.note)
        self.assertIn("4 double-accepted event", self.note)

    def test_note_carries_staging_and_refusals(self):
        # Log-only candidates first; suppression gated on measured
        # precision; ingest never drops records.
        self.assertIn("log-only candidates first", self.note)
        self.assertIn("event-candidate/v1", self.note)
        self.assertIn("not** a persistent event identity", self.note)
        self.assertIn("Ingest never\ndrops records at any stage",
                      self.note)
        self.assertIn("never\nauto-rejecting", self.note)
        # Exact-identity status quo named honestly.
        self.assertIn("(record_id, content_hash)", self.note)

    def test_event_candidate_code_is_stage1_only(self):
        # The rule version lives in the stage-1 core; no other
        # ingest module redefines it.
        holders = []
        for name in os.listdir(INGEST_DIR):
            if not name.endswith(".py"):
                continue
            with open(os.path.join(INGEST_DIR, name),
                      encoding="utf-8") as fh:
                if "event-candidate/v1" in fh.read():
                    holders.append(name)
        self.assertEqual(holders, ["decision_index.py"])


if __name__ == "__main__":
    unittest.main()
