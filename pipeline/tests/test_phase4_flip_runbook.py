"""Guard tests for the Phase 4 flip-readiness runbook.

Primary queue #pipeline ts 1798675676.594039: the runbook's
source lists must be pinned to the registry's
``storage_accepted`` flag so they cannot drift -- if a source
is enabled or Ben accepts storage for one of the excluded
five, this test fails until the runbook list is updated in
the same reviewed change. The remaining pins keep the
load-bearing flip facts (variable names/values, the Worker
recurring-write mode, kill-switch key, Dec 27 pair as a
separate Ben window) from being edited away silently.
"""
import json
import os
import re
import unittest

PIPELINE_DIR = os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))
RUNBOOK_PATH = os.path.join(PIPELINE_DIR, "docs",
                            "phase4-flip-runbook.md")
REGISTRY_PATH = os.path.join(PIPELINE_DIR, "ingest",
                             "registry.json")
README_PATH = os.path.join(PIPELINE_DIR, "README.md")


def _runbook_list(note, marker):
    match = re.search(
        r"<!-- flip-runbook:%s -->\n(.*?)\n<!-- /flip-runbook:%s -->"
        % (marker, marker), note, re.DOTALL)
    assert match, "runbook list %s missing" % marker
    return re.findall(r"^- `([^`]+)`$", match.group(1),
                      re.MULTILINE)


class Phase4FlipRunbookTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(RUNBOOK_PATH, encoding="utf-8") as fh:
            cls.note = fh.read()
        with open(REGISTRY_PATH, encoding="utf-8") as fh:
            cls.registry = json.load(fh)

    def test_source_lists_pinned_to_registry_storage_accepted(self):
        enabled = [s for s in self.registry["sources"]
                   if s.get("enabled")]
        accepted = [s["id"] for s in enabled
                    if s.get("storage_accepted") is True]
        excluded = [s["id"] for s in enabled
                    if s.get("storage_accepted") is not True]
        self.assertEqual(
            _runbook_list(self.note, "accepted-enabled"),
            accepted)
        self.assertEqual(
            _runbook_list(self.note, "excluded-enabled"),
            excluded)
        # The two lists partition the enabled set: no enabled
        # source is unlisted, none is listed twice.
        self.assertEqual(
            sorted(accepted + excluded),
            sorted(s["id"] for s in enabled))

    def test_variable_names_values_and_gates_stated(self):
        self.assertIn("1798675676.594039", self.note)
        self.assertIn("`PIPELINE_WRITES_ENABLED`", self.note)
        self.assertIn("`CURATION_WRITES_ENABLED`", self.note)
        self.assertIn("exactly `true`", self.note)
        self.assertIn("writes_not_enabled", self.note)
        self.assertIn("storage_not_accepted", self.note)
        self.assertIn("notify-and-wait", self.note)

    def test_recurring_mode_and_kill_switch_stated(self):
        # The Worker dispatches mode=write, so merging it is
        # the recurring step: the runbook must keep stating
        # that, and that curation has no recurring dispatch.
        self.assertIn('inputs: {mode: "write"}', self.note)
        self.assertIn("Curation still has no recurring dispatch",
                      self.note)
        self.assertIn("control/kill-switch.json", self.note)
        self.assertIn("kill_switch_tripped", self.note)
        self.assertIn("duplicate_guard.status", self.note)

    def test_dec27_pair_is_separate_ben_window(self):
        self.assertIn("Dec 27 pair", self.note)
        self.assertIn("own Ben-authorized curation\nwrite window",
                      self.note)
        self.assertIn("The flip does not authorize it",
                      self.note)

    def test_full_report_route_is_run_log_not_step_summary(self):
        # Data #398 nit, binding before flip execution: the step
        # summary is a capped readout, not the full report, so
        # section 5 must not name it as a verification route for
        # the full-report checks.
        self.assertIn("full report from the run log only", self.note)
        self.assertIn("capped 8 KiB", self.note)
        self.assertIn("MAX_SUMMARY_BYTES", self.note)
        self.assertNotIn("renders it into the step summary", self.note)

    def test_readme_links_runbook(self):
        with open(README_PATH, encoding="utf-8") as fh:
            readme = fh.read()
        self.assertIn("docs/phase4-flip-runbook.md", readme)


if __name__ == "__main__":
    unittest.main()
