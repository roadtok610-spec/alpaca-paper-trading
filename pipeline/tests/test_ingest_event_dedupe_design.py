"""Guard tests for the event-level dedupe design note.

The note is a proposal, not an implementation: these tests pin that
(a) it states the log-only-first staging and the refusal shapes, and
(b) no event-candidate machinery has leaked into the ingest code
before Data review and Primary's ruling.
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

    def test_note_states_proposal_and_no_behaviour_change(self):
        self.assertIn("proposal for Data review and Primary ruling",
                      self.note)
        self.assertIn("Nothing here\nchanges dedupe behaviour",
                      self.note)
        self.assertIn("4 double-accepted event groups", self.note)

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

    def test_no_event_candidate_code_yet(self):
        for name in os.listdir(INGEST_DIR):
            if not name.endswith(".py"):
                continue
            with open(os.path.join(INGEST_DIR, name),
                      encoding="utf-8") as fh:
                self.assertNotIn("event-candidate", fh.read(), name)


if __name__ == "__main__":
    unittest.main()
