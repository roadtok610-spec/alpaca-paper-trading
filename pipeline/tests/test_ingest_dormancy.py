"""Dormancy tests (plan: "dormant by construction").

Each layer that prevents Cloudflare writes is checked by a test,
not by reading the code and hoping:

- the ingest workflow is workflow_dispatch only: the Phase 2
  single-day shadow schedule was removed after the Dec 22, 2026
  shadow day (Pipeline backstop, by 17:00 UTC Dec 23), and no
  schedule or push trigger may reappear without a new Ben
  go-ahead;
- the writer factory returns the null writer whenever either
  write gate is off, and fails closed with both gates on but no
  R2 configuration;
- R2 secrets reach the ingest step only behind both gates
  (mode=write AND the PIPELINE_WRITES_ENABLED repo variable), so
  dry-run/scheduled ticks never receive write credentials; the
  real R2 client lives only in writer.py, behind those gates;
- the curation workflows (triage/deletion) wire the same R2
  secrets only behind mode=write AND their own separate
  CURATION_WRITES_ENABLED variable -- never ingest's
  PIPELINE_WRITES_ENABLED, which stays deleted/absent so the
  surfaces enable independently;
- production ingest does not pass a fresh MockR2 as its
  kill-switch store: with both gates on it must read the real
  flag through writer.py's gated guard.
- the trigger Worker name in wrangler.toml matches the deployed
  Workers Builds application, so a deploy is never silently renamed.
"""
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from pipeline.ingest.caps import CapCounter  # noqa: E402
from pipeline.ingest.writer import (  # noqa: E402
    NullWriter,
    WritePathUnavailable,
    make_writer,
)

REPO_ROOT = os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))))
WORKFLOW = os.path.join(REPO_ROOT, ".github", "workflows",
                        "pipeline-ingest.yml")
INGEST_DIR = os.path.join(REPO_ROOT, "pipeline", "ingest")


def read_workflow():
    with open(WORKFLOW, encoding="utf-8") as fh:
        return fh.read()


class WorkflowDormancyTestCase(unittest.TestCase):
    def test_workflow_exists(self):
        self.assertTrue(os.path.exists(WORKFLOW))

    def test_no_schedule_trigger_after_phase2_shadow(self):
        # Ben's Dec 21 23:30 MST go-ahead covered ONE shadow day
        # (Dec 22, 2026). The trigger-removal backstop (by 17:00
        # UTC Dec 23) takes the workflow back to dispatch-only;
        # any cron, schedule block, or leftover Phase 2 window pin
        # is drift and needs a new Ben go-ahead.
        text = read_workflow()
        crons = re.findall(r'cron:\s*"([^"]+)"', text)
        self.assertEqual(crons, [])
        for line in text.splitlines():
            self.assertIsNone(
                re.match(r"\s*schedule\s*:", line),
                "schedule trigger found: %r" % line)
        self.assertNotIn("PHASE2_SHADOW_DATE", text)
        self.assertNotIn("PHASE2_NOT_BEFORE_UTC", text)

    def test_no_push_trigger(self):
        text = read_workflow()
        for line in text.splitlines():
            self.assertIsNone(
                re.match(r"\s*push\s*:", line),
                "push trigger found: %r" % line)

    def test_workflow_dispatch_still_available(self):
        text = read_workflow()
        self.assertIn("workflow_dispatch:", text)
        self.assertIn('default: "dry-run"', text)

    def test_least_privilege_contents_read(self):
        text = read_workflow()
        self.assertIn("contents: read", text)

    def test_actions_read_widening_explicit_and_read_only(self):
        # Primary locked bars Dec 28, 2026: the seen-set prior
        # artifact fetch deliberately widens the ingest workflow
        # to actions: read (read-only, same repo). Pin it so the
        # widening is approved knowingly and never grows a write
        # scope silently; the token reaches only the ingest step
        # env, and no cache fallback exists to degrade to.
        text = read_workflow()
        self.assertIn("actions: read", text)
        self.assertNotIn("actions: write", text)
        self.assertNotIn("contents: write", text)
        self.assertIn(
            "GITHUB_TOKEN: ${{ github.token }}", text)
        self.assertIn(
            "GITHUB_RUN_ID: ${{ github.run_id }}", text)
        self.assertIn(
            "GITHUB_RUN_ATTEMPT: ${{ github.run_attempt }}",
            text)
        self.assertNotIn("actions/cache", text)

    def test_secrets_only_behind_both_write_gates(self):
        text = read_workflow()
        # The analytics token never belongs in ingest at all.
        self.assertNotIn("CLOUDFLARE_API_TOKEN", text)
        # Every WRITE-credential secrets.* reference must be on a
        # line gated by mode=write AND a truthy
        # PIPELINE_WRITES_ENABLED, so a dry-run/scheduled tick
        # receives empty write credentials. The exceptions are
        # read-side source credentials dry-run shadow ticks need:
        # USER_AGENT_CONTACT (EDGAR fair-access contact, Dec 25,
        # 2026) and the Alpaca News key pair (Dec 26, 2026;
        # source still disabled until Ben sets the secrets and
        # the flip PR lands, unset maps empty). This pin keeps
        # those four the ONLY exceptions (Finnhub read key
        # joined Dec 29, 2026 shadow enablement).
        secret_lines = [line for line in text.splitlines()
                        if "secrets." in line]
        # 4 read-side source credentials + 3 gated R2 lines on
        # the ingest step + the same 3 gated R2 lines on the
        # dedupe-into-ingest step (option B, Dec 31, 2026),
        # every R2 line behind both write gates below.
        self.assertEqual(len(secret_lines), 10)
        read_lines = [line for line in secret_lines
                      if "secrets.USER_AGENT_CONTACT" in line
                      or "secrets.ALPACA_NEWS_" in line
                      or "secrets.FINNHUB_API_KEY" in line]
        self.assertEqual(len(read_lines), 4)
        for name in ("USER_AGENT_CONTACT",
                     "ALPACA_NEWS_API_KEY_ID",
                     "ALPACA_NEWS_API_SECRET_KEY",
                     "FINNHUB_API_KEY"):
            self.assertIn(
                "%s: ${{ secrets.%s }}" % (name, name), text)
        for line in secret_lines:
            if line in read_lines:
                continue
            self.assertIn("inputs.mode == 'write'", line)
            self.assertIn("vars.PIPELINE_WRITES_ENABLED", line)
        for name in ("CLOUDFLARE_ACCOUNT_ID", "R2_ACCESS_KEY_ID",
                     "R2_SECRET_ACCESS_KEY"):
            self.assertIn("secrets.%s" % name, text)

    def test_concurrency_group_prevents_overlap(self):
        self.assertIn("concurrency:", read_workflow())
        self.assertIn("pipeline-ingest", read_workflow())


class ArtifactRetentionGuardTestCase(unittest.TestCase):
    """retention-days: 7 guard (Primary ruling #pipeline
    ts 1798736832.921669, Data measurement
    ts 1798735611.797259): every upload-artifact step in
    every workflow carries explicit retention-days: 7 plus
    the load-bearing comment -- ~136MB steady state at 7d
    vs ~1.75GB at the 90d default against the 500MB Free
    allowance. QA verifies the enumeration in the PR body;
    this test pins it so a new upload step cannot land
    without the guard."""

    def test_every_upload_step_retention_7_with_comment(self):
        workflows = os.path.join(REPO_ROOT, ".github",
                                 "workflows")
        uploads = 0
        for name in sorted(os.listdir(workflows)):
            if not name.endswith(".yml"):
                continue
            with open(os.path.join(workflows, name),
                      encoding="utf-8") as fh:
                text = fh.read()
            count = text.count("uses: actions/upload-artifact")
            uploads += count
            self.assertEqual(
                text.count("retention-days: 7\n"), count, name)
            self.assertEqual(
                text.count("retention-days: 7 is load-bearing"),
                count, name)
            for value in re.findall(r"retention-days:\s*(\S+)",
                                    text):
                self.assertEqual(value, "7", name)
        # backfill, bbc-robots-probe, close, dedupe, deletion,
        # edgar-sizing, ingest x2 (ingest + dedupe block
        # reports), press-wire-probe, triage.
        self.assertEqual(uploads, 10)


class TriageWorkflowDormancyTestCase(unittest.TestCase):
    """The headline-triage dispatch workflow (design record
    section 8) is dormant like ingest: dispatch-only, no
    schedule/push, dry-run default, R2 secrets only behind
    mode=write AND CURATION_WRITES_ENABLED (never ingest's
    variable), and inputs reach the CLI through env (never
    shell interpolation)."""

    def read(self):
        path = os.path.join(REPO_ROOT, ".github", "workflows",
                            "pipeline-triage.yml")
        with open(path, encoding="utf-8") as fh:
            return fh.read()

    def test_dispatch_only_no_schedule_no_push(self):
        text = self.read()
        self.assertIn("workflow_dispatch:", text)
        self.assertEqual(re.findall(r'cron:\s*"([^"]+)"', text), [])
        for line in text.splitlines():
            self.assertIsNone(
                re.match(r"\s*(schedule|push)\s*:", line),
                "trigger found: %r" % line)

    def test_secrets_only_behind_both_curation_gates(self):
        text = self.read()
        self.assertIn('default: "dry-run"', text)
        self.assertIn("contents: read", text)
        # The analytics token never belongs in curation either.
        self.assertNotIn("CLOUDFLARE_API_TOKEN", text)
        # Curation gates on its OWN variable; ingest's variable
        # is never referenced as a var/env here, so setting one
        # surface's variable cannot enable the other.
        self.assertNotIn("vars.PIPELINE_WRITES_ENABLED", text)
        self.assertNotIn("PIPELINE_WRITES_ENABLED:", text)
        self.assertIn(
            "CURATION_WRITES_ENABLED: "
            "${{ vars.CURATION_WRITES_ENABLED }}", text)
        # Every secrets.* reference must be on a line gated by
        # mode=write AND a truthy CURATION_WRITES_ENABLED, so a
        # dry-run/disabled dispatch receives empty credentials.
        secret_lines = [line for line in text.splitlines()
                        if "secrets." in line]
        # 3 R2 write credentials + USER_AGENT_CONTACT (EDGAR
        # fair-access contact for sec.gov scrape fetches),
        # every one gated identically below.
        self.assertEqual(len(secret_lines), 4)
        self.assertIn("secrets.USER_AGENT_CONTACT", text)
        for line in secret_lines:
            self.assertIn("inputs.mode == 'write'", line)
            self.assertIn("vars.CURATION_WRITES_ENABLED", line)
            self.assertNotIn("PIPELINE_WRITES_ENABLED", line)
        for name in ("CLOUDFLARE_ACCOUNT_ID", "R2_ACCESS_KEY_ID",
                     "R2_SECRET_ACCESS_KEY"):
            self.assertIn("secrets.%s" % name, text)

    def test_inputs_via_env_not_shell_interpolation(self):
        text = self.read()
        run_block = text.split("run: |", 1)[1]
        self.assertNotIn("${{ inputs.", run_block)
        self.assertIn("TRIAGE_RUN_ID: ${{ inputs.run_id }}", text)


class DeletionWorkflowDormancyTestCase(unittest.TestCase):
    """The body-deletion dispatch workflow (design record
    section 6) is dormant like triage: dispatch-only (scheduling
    the weekend purge is a later Ben-gated step), no
    schedule/push, dry-run default, R2 secrets only behind
    mode=write AND CURATION_WRITES_ENABLED (never ingest's
    variable), inputs via env."""

    def read(self):
        path = os.path.join(REPO_ROOT, ".github", "workflows",
                            "pipeline-deletion.yml")
        with open(path, encoding="utf-8") as fh:
            return fh.read()

    def test_dispatch_only_no_schedule_no_push(self):
        text = self.read()
        self.assertIn("workflow_dispatch:", text)
        self.assertEqual(re.findall(r'cron:\s*"([^"]+)"', text), [])
        for line in text.splitlines():
            self.assertIsNone(
                re.match(r"\s*(schedule|push)\s*:", line),
                "trigger found: %r" % line)

    def test_secrets_only_behind_both_curation_gates(self):
        text = self.read()
        self.assertIn('default: "dry-run"', text)
        self.assertIn("contents: read", text)
        # The analytics token never belongs in curation either.
        self.assertNotIn("CLOUDFLARE_API_TOKEN", text)
        # Curation gates on its OWN variable; ingest's variable
        # is never referenced as a var/env here, so setting one
        # surface's variable cannot enable the other.
        self.assertNotIn("vars.PIPELINE_WRITES_ENABLED", text)
        self.assertNotIn("PIPELINE_WRITES_ENABLED:", text)
        self.assertIn(
            "CURATION_WRITES_ENABLED: "
            "${{ vars.CURATION_WRITES_ENABLED }}", text)
        # Every secrets.* reference must be on a line gated by
        # mode=write AND a truthy CURATION_WRITES_ENABLED, so a
        # dry-run/disabled dispatch receives empty credentials.
        secret_lines = [line for line in text.splitlines()
                        if "secrets." in line]
        self.assertEqual(len(secret_lines), 3)
        for line in secret_lines:
            self.assertIn("inputs.mode == 'write'", line)
            self.assertIn("vars.CURATION_WRITES_ENABLED", line)
            self.assertNotIn("PIPELINE_WRITES_ENABLED", line)
        for name in ("CLOUDFLARE_ACCOUNT_ID", "R2_ACCESS_KEY_ID",
                     "R2_SECRET_ACCESS_KEY"):
            self.assertIn("secrets.%s" % name, text)

    def test_inputs_via_env_not_shell_interpolation(self):
        text = self.read()
        run_block = text.split("run: |", 1)[1]
        self.assertNotIn("${{ inputs.", run_block)
        self.assertIn(
            "DELETION_OPERATION: ${{ inputs.operation }}", text)


TRIGGER_WRANGLER = os.path.join(REPO_ROOT, "pipeline",
                                "trigger-worker", "wrangler.toml")


class TriggerWorkerNameTestCase(unittest.TestCase):
    def test_worker_name_matches_deployed_application(self):
        # Ben created the Workers Builds application as
        # alpaca-paper-trading-cloudflare-trigger (Dec 22, 2026);
        # the config shipped as alpaca-ingest-trigger, so the first
        # deploy overrode the name and Workers Builds offered to open
        # a PR to fix the mismatch. The name in wrangler.toml must
        # match the application name, or the next deploy overrides
        # it again.
        with open(TRIGGER_WRANGLER, encoding="utf-8") as fh:
            text = fh.read()
        names = re.findall(r'^name\s*=\s*"([^"]+)"', text, re.M)
        self.assertEqual(names,
                         ["alpaca-paper-trading-cloudflare-trigger"])

    def test_trigger_cron_still_every_15_minutes(self):
        with open(TRIGGER_WRANGLER, encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn('crons = ["*/15 * * * *"]', text)

    def test_trigger_wrangler_has_previews_block(self):
        # Workers Builds runs `wrangler preview` for non-production
        # branches, and it refuses to run without a [previews]
        # block -- the read-api Worker carries an empty one for
        # exactly this reason and its preview build on PR #288's
        # head succeeded, while the trigger Worker's first
        # non-production build (PR #288 head 29b6e78, build
        # 8685dd09) failed. The block stays empty: previews get
        # no bindings and no GITHUB_TOKEN, so a preview can never
        # dispatch anything; cron triggers run in production only.
        with open(TRIGGER_WRANGLER, encoding="utf-8") as fh:
            text = fh.read()
        self.assertRegex(text, r"(?m)^\[previews\]\s*$")


class WriterFactoryDormancyTestCase(unittest.TestCase):
    def test_either_gate_off_returns_null_writer(self):
        for mode, enabled in (("dry-run", False),
                              ("dry-run", True),
                              ("write", False)):
            writer = make_writer(mode, writes_enabled=enabled,
                                 caps=CapCounter(), environ={})
            self.assertIsInstance(writer, NullWriter)
            self.assertFalse(writer.is_real_r2_writer)
            self.assertEqual(writer.writes_attempted, 0)

    def test_both_gates_without_config_fail_closed(self):
        with self.assertRaises(WritePathUnavailable):
            make_writer("write", writes_enabled=True,
                        caps=CapCounter(), environ={})


class GatedRealWriterTestCase(unittest.TestCase):
    def test_r2_credentials_named_only_in_writer(self):
        # The real writer is the one place that names the R2
        # credential env vars; no other ingest module may, and the
        # Cloudflare analytics token belongs nowhere in ingest.
        for name in sorted(os.listdir(INGEST_DIR)):
            if not name.endswith(".py"):
                continue
            with open(os.path.join(INGEST_DIR, name),
                      encoding="utf-8") as fh:
                text = fh.read()
            self.assertNotIn("boto3", text, "boto3 in %s" % name)
            self.assertNotIn("CLOUDFLARE_API_TOKEN", text,
                             "CLOUDFLARE_API_TOKEN in %s" % name)
            if name != "writer.py":
                for token in ("R2_ACCESS_KEY", "R2_SECRET_ACCESS_KEY",
                              "CLOUDFLARE_ACCOUNT_ID"):
                    self.assertNotIn(token, text,
                                     "%s in %s" % (token, name))

    def test_production_ingest_uses_real_kill_switch_guard(self):
        with open(os.path.join(INGEST_DIR, "main.py"),
                  encoding="utf-8") as fh:
            main_text = fh.read()
        self.assertNotIn("MockR2", main_text)
        self.assertNotIn("store=", main_text)
        with open(os.path.join(INGEST_DIR, "run.py"),
                  encoding="utf-8") as fh:
            run_text = fh.read()
        self.assertIn("make_kill_switch_guard", run_text)
        self.assertNotIn("MockR2()", run_text)

    def test_network_access_only_in_fetcher_and_writer(self):
        for name in sorted(os.listdir(INGEST_DIR)):
            if not name.endswith(".py") \
                    or name in ("fetcher.py", "writer.py",
                                "seen_set.py"):
                continue
            with open(os.path.join(INGEST_DIR, name),
                      encoding="utf-8") as fh:
                text = fh.read()
            # urllib.parse (URL parsing) is fine anywhere; the
            # network half (urllib.request / urlopen) lives only
            # in fetcher.py (feed GETs), writer.py (gated R2
            # PUTs), and seen_set.py (Dec 28, 2026 locked bars:
            # read-only Actions API GETs for the prior tick's
            # report artifact, api.github.com only, auth
            # stripped on the signed-URL redirect -- pinned by
            # test_seen_set_network_is_github_api_only below).
            self.assertNotIn("urllib.request", text,
                             "urllib.request in %s" % name)
            self.assertNotIn("urlopen", text, "urlopen in %s" % name)
            self.assertNotIn("http.client", text, "http.client in %s"
                             % name)


    def test_seen_set_network_is_github_api_only(self):
        with open(os.path.join(INGEST_DIR, "seen_set.py"),
                  encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("https://api.github.com/repos/", text)
        for token in ("R2_", "CLOUDFLARE", "secrets."):
            self.assertNotIn(token, text)


if __name__ == "__main__":
    unittest.main()
