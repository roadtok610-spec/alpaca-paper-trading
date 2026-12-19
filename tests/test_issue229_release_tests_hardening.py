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


# Issue #250: a double-quoted key may spell `run` with YAML
# escapes ("\u0072un", "\x72un", ...), so each letter accepts its
# plain, \xHH, \uHHHH, and \UHHHHHHHH spellings.
def _escaped(letter):
    code = ord(letter)
    # YAML hex escapes are case-insensitive ("ru\\x6E" is `run`),
    # so hex letters accept either case.
    def ci(fmt):
        return ''.join('[%s%s]' % (c, c.upper()) if c in 'abcdef'
                       else c for c in fmt % code)
    return (r'(?:%s|\\x%s|\\u%s|\\U%s)'
            % (letter, ci('%02x'), ci('%04x'), ci('%08x')))


_RUN_KEY = (r'''(?:run|"run"|'run'|"%s%s%s")'''
            % (_escaped('r'), _escaped('u'), _escaped('n')))
# Anchored (`&a run:`), tagged (`!!str run:`), or explicit
# (`? run :`) keys — issue #250.
_KEY_PREFIX = r'''(?:\?\s+|&[^\s{}\[\],]+\s+|!!str\s+|!<[^>]+>\s+)?'''


def _flow_run_values(line):
    """Values of every `run:` key inside flow mappings on a line.

    Issue #248: `- {name: x, run: "echo ..."}` is valid YAML and
    bypassed the line-anchored scan. Only run values are
    returned, so an expression in a sibling key (e.g. env:) on
    the same line is not flagged. Issue #250: scan all flow
    steps on the line, not just the first; a run key whose value
    sits on the next line yields '' here and is resolved by
    _run_lines.
    """
    values = []
    for m in re.finditer(r'[{,]\s*%s%s\s*:\s*'
                         % (_KEY_PREFIX, _RUN_KEY), line):
        rest = line[m.end():]
        if rest[:1] in ('"', "'"):
            quote, i = rest[0], 1
            while i < len(rest):
                if quote == '"' and rest[i] == '\\':
                    i += 2
                    continue
                if rest[i] == quote:
                    if quote == "'" and rest[i + 1:i + 2] == "'":
                        i += 2
                        continue
                    values.append(rest[1:i])
                    break
                i += 1
            else:
                values.append(rest[1:])
        elif rest[:1] in (',', '}'):
            # Empty flow value (`{run: }`): nothing to scan, and
            # not a value-on-the-next-line — do not set pending.
            continue
        else:
            values.append(
                re.split(r'[,}]', rest, maxsplit=1)[0].strip())
    return values


def _run_lines(text):
    """Every shell line a `run:` step would execute.

    Covers literal (`run: |`) and folded (`run: >`) block scalars
    (with optional chomping/indent indicators, either order) plus
    single-line `run: <command>` values — issue #239: the
    block-only scan let the latter two forms bypass the
    interpolation guard. Issue #248: also quoted keys
    (`"run":`), a space before the colon (`run :`), the `>2-`
    indicator order, and flow mappings (`- {run: ...}`).
    Issue #250: also escaped quoted keys, explicit (`? run` /
    `: value`), anchored/tagged keys, flow values on the next
    line, and multiple flow steps per line. This remains a
    heuristic text scan, not a YAML parser: forms outside the
    enumerated set (e.g. merge-key-injected steps, aliases to a
    run value defined elsewhere) are the accepted boundary —
    the workflow file is reviewed as text, and any such form
    would be visible in review even if this guard missed it.
    """
    lines, in_block, run_indent = [], False, 0
    pending_explicit = pending_flow = False
    for line in text.splitlines():
        if in_block:
            if line.strip() and len(line) - len(line.lstrip()) <= run_indent:
                in_block = False
            else:
                lines.append(line)
                continue
        if pending_flow:
            # Flow run value on the next line (issue #250).
            pending_flow = False
            value = line.strip().rstrip(',}').strip()
            if len(value) >= 2 and value[0] in '"\'' \
                    and value[-1] == value[0]:
                value = value[1:-1]
            if value:
                lines.append(value)
            continue
        if pending_explicit:
            pending_explicit = False
            m = re.match(r'^\s*:\s*(.*?)\s*$', line)
            if m and m.group(1):
                lines.append(m.group(1))
                continue
        if re.match(r'^\s*(?:-\s+)?\?\s+%s\s*$' % _RUN_KEY, line):
            pending_explicit = True
            continue
        m = re.match(r'^(\s*(?:-\s+)?)%s%s\s*:\s*(.*?)\s*$'
                     % (_KEY_PREFIX, _RUN_KEY), line)
        if not m:
            for flow in _flow_run_values(line):
                if flow:
                    lines.append(flow)
                else:
                    pending_flow = True
            continue
        value = m.group(2)
        if re.match(r'^[|>](?:[+-][1-9]?|[1-9][+-]?)?\s*(#.*)?$',
                    value):
            in_block, run_indent = True, len(m.group(1))
        elif value:
            lines.append(value)
    return lines


def _job_timeout_minutes(text, job='test'):
    """timeout-minutes declared at the job's own level, or None.

    Indentation-aware (issue #239): only a direct child key of
    `jobs.<job>` counts — a step-level or other-job timeout must
    not satisfy the guard. Issue #248: the job key itself must
    sit at the jobs mapping's child indent — a nested `<job>:`
    key under another job (e.g. a matrix entry) must not count.
    """
    in_jobs = in_job = False
    job_indent = key_indent = jobs_child_indent = None
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        indent = len(line) - len(line.lstrip())
        if not in_jobs:
            in_jobs = bool(re.match(r'^jobs:\s*$', line))
            continue
        if not in_job:
            if indent == 0:
                break
            if jobs_child_indent is None:
                jobs_child_indent = indent
            if indent == jobs_child_indent and re.match(
                    r'^\s+%s:\s*$' % re.escape(job), line):
                in_job, job_indent = True, indent
            continue
        if indent <= job_indent:
            break
        if key_indent is None:
            key_indent = indent
        if indent == key_indent:
            m = re.match(r'^\s+timeout-minutes:\s*(\d+)\s*$', line)
            if m:
                return int(m.group(1))
    return None


class TestReleaseTestsHardening(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(WORKFLOW) as f:
            cls.text = f.read()

    def test_job_has_timeout(self):
        # Issue #239: pin to the test job's own level — a
        # timeout-minutes on a step or another job must not satisfy
        # this (it would keep the test green while the job timeout
        # is gone).
        minutes = _job_timeout_minutes(self.text)
        self.assertIsNotNone(minutes,
                             'no job-level timeout-minutes on test job')
        self.assertLessEqual(minutes, 30)

    def test_timeout_on_step_does_not_satisfy_job_guard(self):
        mutated = self.text.replace(
            '    timeout-minutes: 15\n', '').replace(
            '        run: |\n          set -o pipefail',
            '        timeout-minutes: 15\n'
            '        run: |\n          set -o pipefail')
        self.assertNotEqual(mutated, self.text)
        self.assertIsNone(_job_timeout_minutes(mutated))

    def test_timeout_on_other_job_does_not_satisfy_job_guard(self):
        mutated = self.text.replace(
            '    timeout-minutes: 15\n', '') + (
            '  other:\n    runs-on: ubuntu-latest\n'
            '    timeout-minutes: 15\n')
        self.assertIsNone(_job_timeout_minutes(mutated))

    def test_checkout_does_not_persist_credentials(self):
        self.assertRegex(self.text,
                         r'(?m)^\s+persist-credentials:\s*false\s*$')

    def test_no_expression_interpolation_inside_run_blocks(self):
        for line in _run_lines(self.text):
            self.assertNotIn('${{', line,
                             f'expression interpolated in run: {line}')

    def test_single_line_run_interpolation_is_caught(self):
        # Issue #239: `run: echo ${{ ... }}` bypassed the old
        # block-only scan.
        mutated = self.text + (
            '      - name: Sneaky\n'
            '        run: echo ${{ github.ref }}\n')
        bad = [l for l in _run_lines(mutated) if '${{' in l]
        self.assertTrue(bad, 'single-line run: interpolation not caught')

    def test_folded_run_interpolation_is_caught(self):
        # Issue #239: folded `run: >` form bypassed the old scan.
        mutated = self.text + (
            '      - name: Sneaky\n'
            '        run: >\n'
            '          echo ${{ github.ref }}\n')
        bad = [l for l in _run_lines(mutated) if '${{' in l]
        self.assertTrue(bad, 'folded run: interpolation not caught')

    def test_exotic_run_forms_are_caught(self):
        # Issue #248: PyYAML-valid forms that bypassed the guard —
        # `>2-` indicator order, quoted key, space before colon,
        # and a flow-mapping step.
        forms = [
            '      - name: Sneaky\n'
            '        run: >2-\n'
            '          echo ${{ github.ref }}\n',
            '      - name: Sneaky\n'
            '        "run": echo ${{ github.ref }}\n',
            "      - name: Sneaky\n"
            "        'run': echo ${{ github.ref }}\n",
            '      - name: Sneaky\n'
            '        run : echo ${{ github.ref }}\n',
            '      - {name: Sneaky, run: "echo ${{ github.ref }}"}\n',
            '      - {run: "echo ${{ github.ref }}", name: Sneaky}\n',
            '      - {run: "echo \\"hi\\" ${{ github.ref }}"}\n',
        ]
        for form in forms:
            bad = [l for l in _run_lines(self.text + form)
                   if '${{' in l]
            self.assertTrue(bad, f'run form not caught: {form!r}')

    def test_residual_run_forms_are_caught(self):
        # Issue #250: residual PyYAML-valid forms probed on PR
        # #249 — escaped double-quoted key, explicit key,
        # anchored/tagged key, flow value on the next line, and
        # two flow steps on one line (only the first was scanned).
        forms = [
            '      - name: Sneaky\n'
            '        "\\u0072un": echo ${{ github.ref }}\n',
            '      - name: Sneaky\n'
            '        ? run\n'
            '        : echo ${{ github.ref }}\n',
            '      - name: Sneaky\n'
            '        &a run: echo ${{ github.ref }}\n',
            '      - name: Sneaky\n'
            '        !!str run: echo ${{ github.ref }}\n',
            '      - {name: Sneaky, run:\n'
            '          "echo ${{ github.ref }}"}\n',
            '      - [{run: "echo ok"}, '
            '{run: "echo ${{ github.ref }}"}]\n',
            '      - name: Sneaky\n'
            '        "\\x72un": echo ${{ github.ref }}\n',
            '      - name: Sneaky\n'
            '        ? run : echo ${{ github.ref }}\n',
            '      - {&a run: "echo ${{ github.ref }}"}\n',
            '      - {!!str run: "echo ${{ github.ref }}"}\n',
            '      - name: Sneaky\n'
            '        "ru\\x6E": echo ${{ github.ref }}\n',
            '      - name: Sneaky\n'
            '        "ru\\u006E": echo ${{ github.ref }}\n',
            '      - {run: }\n'
            '      - run: echo ${{ github.ref }}\n',
        ]
        for form in forms:
            bad = [l for l in _run_lines(self.text + form)
                   if '${{' in l]
            self.assertTrue(bad, f'run form not caught: {form!r}')

    def test_flow_mapping_env_interpolation_not_flagged(self):
        # Issue #248: only the run value counts — an expression
        # in a sibling env: key on the same flow line is the
        # sanctioned pattern, not a bypass.
        mutated = self.text + (
            '      - {name: Ok, env: {REF: "${{ github.ref }}"}, '
            'run: echo "$REF"}\n')
        bad = [l for l in _run_lines(mutated) if '${{' in l]
        self.assertFalse(bad, f'env expression flagged: {bad}')

    def test_nested_test_key_does_not_satisfy_job_guard(self):
        # Issue #248: a nested `test:` under another job (matrix
        # entry) before the real test job false-positived the
        # timeout guard.
        text = (
            'jobs:\n'
            '  other:\n'
            '    strategy:\n'
            '      matrix:\n'
            '        test:\n'
            '          timeout-minutes: 15\n'
            '  test:\n'
            '    runs-on: ubuntu-latest\n')
        self.assertIsNone(_job_timeout_minutes(text))
        # The real job's own timeout still counts.
        self.assertEqual(
            _job_timeout_minutes(
                text + '    timeout-minutes: 20\n'), 20)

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
