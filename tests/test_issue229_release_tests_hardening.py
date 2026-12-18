#!/usr/bin/env python3
"""Tests for issue #229 — release-tests.yml hardening nits.

Data Engineer review of PR #227: (1) no timeout-minutes, so a hung
suite runs to the 360-minute job default; (2) the summary verdict
grep takes every ^OK/^FAILED line instead of unittest's final
verdict; (3) tag/ref values are interpolated directly into run:
echo lines and checkout persists credentials by default — use env:
variables and persist-credentials: false.

Offline: reads the workflow file as text; no network, no orders.
"""
import os
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKFLOW = os.path.join(ROOT, '.github', 'workflows',
                        'release-tests.yml')


def _run_block_lines(text):
    """Lines inside `run: |` blocks (indented deeper than `run:`)."""
    lines, in_block, run_indent = [], False, 0
    for line in text.splitlines():
        m = re.match(r'^(\s*)run:\s*\|\s*$', line)
        if m:
            in_block, run_indent = True, len(m.group(1))
            continue
        if in_block:
            if line.strip() and len(line) - len(line.lstrip()) <= run_indent:
                in_block = False
            else:
                lines.append(line)
    return lines


class TestReleaseTestsHardening(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(WORKFLOW) as f:
            cls.text = f.read()

    def test_job_has_timeout(self):
        m = re.search(r'^\s+timeout-minutes:\s*(\d+)\s*$', self.text,
                      re.M)
        self.assertIsNotNone(m, 'no timeout-minutes on the test job')
        self.assertLessEqual(int(m.group(1)), 30)

    def test_checkout_does_not_persist_credentials(self):
        self.assertRegex(self.text,
                         r'(?m)^\s+persist-credentials:\s*false\s*$')

    def test_no_expression_interpolation_inside_run_blocks(self):
        for line in _run_block_lines(self.text):
            self.assertNotIn('${{', line,
                             f'expression interpolated in run: {line}')

    def test_identity_values_passed_via_env(self):
        for var in ('EVENT_NAME', 'REF_NAME', 'TAG_NAME', 'EVENT_SHA'):
            self.assertRegex(
                self.text,
                r'(?m)^\s+%s:\s*\$\{\{' % var,
                f'{var} not set from an expression in env:')

    def test_verdict_grep_pinned_to_last_line(self):
        verdict = [l for l in self.text.splitlines()
                   if 'OK|FAILED' in l]
        self.assertEqual(len(verdict), 1)
        self.assertIn('tail -n 1', verdict[0])
        # QA flag on PR #238: without `|| true`, a verdict-less or
        # missing test-output.txt aborts the summary step under
        # Actions' default `bash -eo pipefail` (grep miss + pipefail
        # + errexit on the assignment), losing the whole summary.
        self.assertIn('|| true', verdict[0])

    @unittest.skipUnless(shutil.which('bash'), 'bash required')
    def test_verdict_line_survives_pipefail_without_verdict(self):
        # Exercise the workflow's actual verdict line in the
        # runner's shell flags, not just its text.
        line = [l.strip() for l in self.text.splitlines()
                if 'OK|FAILED' in l][0]
        script = line + '; printf %s "$verdict"'
        cases = [
            (None, ''),                      # missing file
            ('Ran 3 tests\n', ''),          # verdict-less
            ('OK\nFAILED (failures=1)\n', 'FAILED (failures=1)'),
        ]
        for content, expected in cases:
            with tempfile.TemporaryDirectory() as td:
                if content is not None:
                    with open(os.path.join(td, 'test-output.txt'),
                              'w') as f:
                        f.write(content)
                r = subprocess.run(
                    ['bash', '--noprofile', '--norc', '-eo', 'pipefail',
                     '-c', script],
                    cwd=td, capture_output=True, text=True)
                self.assertEqual(r.returncode, 0,
                                 f'content={content!r} stderr={r.stderr}')
                self.assertEqual(r.stdout, expected)


if __name__ == '__main__':
    unittest.main()
