"""Guard tests for the weekend / off-hours protocol note.

Design only (Ben rulings Dec 27, 2026 via Primary #pipeline
ts 1798400743.559619 / 1798401230.995379 / 1798401320.475089;
Data editorial draft #curation ts 1798415266.153819; Primary
rulings ts 1798416426.822409 / 1798419972.878619 /
1798423628.251929 / 1798427198.956169; QA second-check PASS
ts 1798425155.302989): these tests pin that (a) the note
carries the accepted pins -- q60 market curation with q15
ingest 24/7, three buckets partitioning the seen set, flagged
brief as the only off-hours brief vehicle with the decision
in the separate decision folder, partition.jsonl storage
with carried-forward re-evaluation, hold_overflow /
overflow_pull accounting against the 17 pool cap, fail-loud
final-sweep failure, measure-first caps/cadence/token
targets, Ben-gated enablement -- and (b) nothing is
implemented or enabled by the note: the proposed partition
object, overflow reasons, and flagged-brief suffix appear in
no workflow and no ingest code, only in the note, README,
and these tests.
"""
import os
import unittest

PIPELINE_DIR = os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))
REPO_DIR = os.path.dirname(PIPELINE_DIR)
NOTE_PATH = os.path.join(PIPELINE_DIR, "docs",
                         "off-hours-protocol-design.md")
README_PATH = os.path.join(PIPELINE_DIR, "README.md")


def _read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


class OffHoursProtocolDesignNoteTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.note = _read(NOTE_PATH)
        cls.readme = _read(README_PATH)

    def test_note_states_design_only_and_gates(self):
        self.assertIn("design only. Nothing in this note "
                      "schedules,", self.note)
        for ts in ("1798400743.559619", "1798401230.995379",
                   "1798401320.475089", "1798415266.153819",
                   "1798419972.878619", "1798425155.302989"):
            self.assertIn(ts, self.note)
        self.assertIn("Enablement is\nBen-gated with Phase 4",
                      self.note)
        self.assertIn("merging it enables\nnothing", self.note)

    def test_shape_q60_q15_clock_cadence_hypothesis(self):
        self.assertIn("Ingest stays q15 24/7", self.note)
        self.assertIn("Market-hours curation is q60",
                      self.note)
        self.assertIn("not a\n  Phase 4 / scheduled-writes "
                      "go-ahead", self.note)
        self.assertIn("flagged brief\n  (section 3) is the "
                      "only off-hours brief vehicle",
                      self.note)
        self.assertIn("unknown clock plus", self.note)
        self.assertIn("measure-first hypothesis", self.note)
        self.assertIn("completing 60-30\n  minutes before "
                      "open", self.note)

    def test_three_buckets_partition_seen_set(self):
        self.assertIn("bucket counts partition the seen set",
                      self.note)
        self.assertIn("Soft cap 5 flagged briefs", self.note)
        self.assertIn("overflow goes to hold, never to "
                      "reject", self.note)
        self.assertIn("Cap hypothesis 12", self.note)
        self.assertIn("borderline goes to\n   hold or flag, "
                      "never to reject", self.note)
        self.assertIn("starting hypotheses to measure",
                      self.note)

    def test_flagged_brief_and_decision_folder(self):
        self.assertIn("`curated/<date>/<run-id>/flagged/"
                      "<record-id>.flagged.txt`", self.note)
        self.assertIn("Primary reviews all\nflagged briefs "
                      "right before market open", self.note)
        self.assertIn("**not** recorded in the\nflagged brief",
                      self.note)
        self.assertIn("separate decision folder", self.note)
        self.assertIn("a dependency of this protocol, not "
                      "built by it", self.note)

    def test_partition_reevaluation_overflow(self):
        self.assertIn("`curated/<date>/<run-id>/"
                      "partition.jsonl`", self.note)
        self.assertIn("One Put per\nsweep", self.note)
        self.assertIn("manifest range, not wall clock",
                      self.note)
        self.assertIn("Counts split newly-seen vs\n"
                      "carried-forward", self.note)
        self.assertIn("downgrade of an\nunexpired flag/hold "
                      "to reject", self.note)
        self.assertIn("stays hold\nuntil first q60",
                      self.note)
        self.assertIn("`supersedes_record_id`", self.note)
        self.assertIn("`hold_overflow` is not clear-reject",
                      self.note)
        self.assertIn("never FIFO\neviction", self.note)

    def test_first_run_expiry_failure_modes(self):
        self.assertIn("excluded from that run's fresh count",
                      self.note)
        self.assertIn("does not resurrect as fresh",
                      self.note)
        self.assertIn("flag+hold+overflow_pull <= 17",
                      self.note)
        self.assertIn("a run-report\ncount, not a bucket "
                      "rewrite", self.note)
        self.assertIn("proceeds fresh-only but\nfails loud",
                      self.note)
        self.assertIn("Silent fresh-only is banned",
                      self.note)
        self.assertIn("second consecutive", self.note)
        self.assertIn("stops claiming off-hours\ncoverage",
                      self.note)

    def test_early_exit_token_budget_caveats(self):
        self.assertIn("exits after the count partition",
                      self.note)
        self.assertIn("720,360", self.note)
        self.assertIn("~250-270k/day vs 720-876k", self.note)
        self.assertIn("target to measure, not a claim",
                      self.note)
        self.assertIn("binding\ncap is the flagged count",
                      self.note)
        self.assertIn("run-count basis is stated when "
                      "measured", self.note)

    def test_dormancy_caps_no_durable_home(self):
        self.assertIn("no durable flag,\nhold, or partition "
                      "home", self.note)
        self.assertIn("no local-only record is treated as "
                      "durable", self.note)
        self.assertIn("100 Class A\nattempts/run, 80 Put/run, "
                      "500 Class B/run", self.note)

    def test_readme_indexes_the_note(self):
        self.assertIn("docs/off-hours-protocol-design.md",
                      self.readme)

    def test_nothing_implemented_or_enabled(self):
        needles = ("partition.jsonl", "hold_overflow",
                   "overflow_pull", ".flagged.txt")
        roots = [os.path.join(REPO_DIR, ".github",
                              "workflows"),
                 os.path.join(PIPELINE_DIR, "ingest")]
        for root in roots:
            for name in sorted(os.listdir(root)):
                path = os.path.join(root, name)
                if not os.path.isfile(path):
                    continue
                text = _read(path)
                for needle in needles:
                    self.assertNotIn(
                        needle, text,
                        "%s must not appear in %s before the "
                        "reviewed implementation slice"
                        % (needle, path))


if __name__ == "__main__":
    unittest.main()
