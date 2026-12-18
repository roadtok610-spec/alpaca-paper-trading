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


if __name__ == '__main__':
    unittest.main()
